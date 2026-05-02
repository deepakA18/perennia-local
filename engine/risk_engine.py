"""
Risk engine -- account margin monitoring, liquidation states, and circuit breakers.

Runs continuously:
  - Update account-level margin state from live positions
  - Trigger close-only freeze, partial liquidation, or full liquidation pending
  - Enforce portfolio delta, OI, and volatility-spike halts

Ported from backend/src/engine/risk-engine.ts.
All state access uses async engine.state module functions.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from enum import Enum
from typing import Any

import engine.state as state
from core.margin import compute_position_margin
from core.types import DEFAULT_FUNDING_PERIOD, DEFAULT_RISK_FREE_RATE, OptionType
from engine.state import AccountMarginState

logger = logging.getLogger(__name__)


class RiskAlert(str, Enum):
    CLOSE_ONLY_FREEZE = "close_only_freeze"
    PARTIAL_LIQUIDATION = "partial_liquidation"
    FULL_LIQUIDATION_PENDING = "full_liquidation_pending"
    MAX_DELTA_BREACH = "max_delta_breach"
    VOL_SPIKE = "vol_spike"
    MAX_OI_BREACH = "max_oi_breach"
    MARGIN_RESTORED = "margin_restored"


class HaltReason(str, Enum):
    VOL_SPIKE = "vol_spike"
    STALE_DATA = "stale_data"


@dataclass
class RiskEvent:
    alert: RiskAlert
    message: str
    timestamp: float
    user: str | None = None
    position_id: str | None = None
    details: dict[str, Any] = field(default_factory=dict)


@dataclass
class RiskConfig:
    # margin thresholds (Bug fix: TS uses 0.50 and 0.15)
    maintenance_margin_ratio: float = 0.50
    liquidation_margin_ratio: float = 0.15
    partial_restore_buffer: float = 1.05

    # circuit breakers
    max_portfolio_delta: float = 10.0
    max_total_oi: float = 100.0
    vol_spike_multiplier: float = 3.0
    vol_spike_cooldown: float = 300.0

    # position limits
    max_positions_per_user: int = 20
    max_size_per_position: float = 10.0


class RiskEngine:
    """Continuous risk monitoring for the options protocol."""

    def __init__(
        self,
        config: RiskConfig | None = None,
        r: float = DEFAULT_RISK_FREE_RATE,
        f: float = DEFAULT_FUNDING_PERIOD,
    ):
        self.config = config or RiskConfig()
        self.r = r
        self.f = f
        self._risk_events: list[RiskEvent] = []
        self._vol_halt_until: float = 0.0
        self._stale_data_halt_until: float = 0.0
        self._last_ewma_vol: float = 0.60

    def _make_event(
        self,
        alert: RiskAlert,
        message: str,
        *,
        user: str | None = None,
        position_id: str | None = None,
        details: dict[str, Any] | None = None,
    ) -> RiskEvent:
        event = RiskEvent(
            alert=alert,
            message=message,
            timestamp=time.time(),
            user=user,
            position_id=position_id,
            details=details or {},
        )
        self._risk_events.append(event)
        return event

    async def position_margin_levels(
        self,
        pos: Any,
        spot: float,
    ) -> tuple[float, float, float]:
        """Compute margin levels for a position.

        Returns (initial_margin, maintenance_margin, liquidation_threshold).
        """
        # Bug F fix: guard against zero/negative spot
        if spot <= 0:
            fallback = max(pos.entry_mark * abs(pos.size), 0.01 * abs(pos.size))
            return (
                fallback,
                fallback * self.config.maintenance_margin_ratio,
                fallback * self.config.liquidation_margin_ratio,
            )

        sigma = pos.entry_iv or 0.60

        if pos.is_long:
            initial_margin = max(pos.entry_mark * abs(pos.size), 0.0)
        else:
            try:
                margin_result = compute_position_margin(
                    S=spot,
                    K=pos.strike,
                    sigma=sigma,
                    size=pos.size,
                    option_type=OptionType(pos.option_type),
                    is_long=pos.is_long,
                    r=self.r,
                    f=self.f,
                )
                initial_margin = margin_result.initial_margin
            except Exception:
                initial_margin = max(pos.entry_mark * abs(pos.size), 0.0)

        # Margin floor: ensure margin is never zero (Bug fix from TS)
        initial_margin = max(initial_margin, 0.01 * abs(pos.size))

        maintenance_margin = initial_margin * self.config.maintenance_margin_ratio
        liquidation_threshold = initial_margin * self.config.liquidation_margin_ratio
        return initial_margin, maintenance_margin, liquidation_threshold

    async def refresh_account_state(
        self,
        user: str,
        spot_prices: dict[str, float],
    ) -> list[RiskEvent]:
        account = await state.get_account(user)
        if not account:
            return []

        positions = await state.get_open_positions(user=user)
        previous_state = account.margin_state
        events: list[RiskEvent] = []
        order_margin_reserved = await state.total_order_margin_reserved(user)

        if not positions:
            equity = await state.account_equity(user)
            maintenance_required = order_margin_reserved * self.config.maintenance_margin_ratio
            liquidation_required = order_margin_reserved * self.config.liquidation_margin_ratio
            deficit = max(0.0, order_margin_reserved - equity)
            next_state = AccountMarginState.NORMAL
            if order_margin_reserved > 0 and equity < order_margin_reserved:
                next_state = AccountMarginState.CLOSE_ONLY

            try:
                await state.update_account_state_with_version(user, account.version, {
                    "equity": equity,
                    "initial_margin_required": order_margin_reserved,
                    "maintenance_margin_required": maintenance_required,
                    "liquidation_threshold": liquidation_required,
                    "margin_call_at": None if next_state == AccountMarginState.NORMAL else (account.margin_call_at or time.time()),
                    "deficit": deficit,
                    "pending_liquidation": False,
                    "pending_liquidation_reason": None,
                    "liquidation_in_progress": False,
                    "margin_state": next_state,
                })
            except state.StaleStateError:
                logger.warning("refresh_account_state: stale version for %s; skipping", user)
                return events

            if previous_state != next_state and next_state == AccountMarginState.NORMAL:
                events.append(
                    self._make_event(
                        RiskAlert.MARGIN_RESTORED,
                        f"Account {user[:8]} restored",
                        user=user,
                    )
                )
            return events

        initial_required = 0.0
        maintenance_required = 0.0
        liquidation_required = 0.0

        for pos in positions:
            spot = spot_prices.get(pos.asset)
            if not spot or spot <= 0:
                logger.warning(
                    "[RiskEngine] Missing spot price for %s, position %s excluded from margin calc",
                    pos.asset, pos.id,
                )
                continue
            initial_margin, maintenance_margin, liquidation_threshold = (
                await self.position_margin_levels(pos, spot)
            )
            await state.update_position(pos.id, {"margin_locked": initial_margin})
            initial_required += initial_margin
            maintenance_required += maintenance_margin
            liquidation_required += liquidation_threshold

        initial_required += order_margin_reserved
        maintenance_required += order_margin_reserved * self.config.maintenance_margin_ratio
        liquidation_required += order_margin_reserved * self.config.liquidation_margin_ratio

        equity = await state.account_equity(user)
        deficit = max(0.0, initial_required - equity)

        new_state = AccountMarginState.NORMAL
        pending_reason: str | None = None

        if initial_required > 0 and equity < liquidation_required:
            new_state = AccountMarginState.FULL_LIQUIDATION_PENDING
            pending_reason = "liquidation_threshold_breach"
        elif initial_required > 0 and equity < maintenance_required:
            new_state = AccountMarginState.PARTIAL_LIQUIDATION
            pending_reason = "maintenance_margin_breach"
        elif initial_required > 0 and equity < initial_required:
            new_state = AccountMarginState.CLOSE_ONLY

        pending_liq = new_state in {
            AccountMarginState.PARTIAL_LIQUIDATION,
            AccountMarginState.FULL_LIQUIDATION_PENDING,
        }

        margin_call_at: Any
        if new_state != AccountMarginState.NORMAL and not account.margin_call_at:
            margin_call_at = time.time()
        elif new_state == AccountMarginState.NORMAL:
            margin_call_at = None
        else:
            margin_call_at = account.margin_call_at

        try:
            await state.update_account_state_with_version(user, account.version, {
                "equity": equity,
                "initial_margin_required": initial_required,
                "maintenance_margin_required": maintenance_required,
                "liquidation_threshold": liquidation_required,
                "deficit": deficit,
                "margin_state": new_state,
                "pending_liquidation": pending_liq,
                "pending_liquidation_reason": pending_reason,
                "margin_call_at": margin_call_at,
            })
        except state.StaleStateError:
            logger.warning("refresh_account_state: stale version for %s; skipping", user)
            return events

        if new_state == previous_state:
            return events

        # Emit events for state transitions
        if new_state == AccountMarginState.CLOSE_ONLY:
            await state.record_account_event(
                user=user,
                event_type="margin_call",
                message="Equity below initial margin: close-only",
                amount=deficit,
                details={
                    "equity": equity,
                    "initial_margin_required": initial_required,
                },
            )
            events.append(
                self._make_event(
                    RiskAlert.CLOSE_ONLY_FREEZE,
                    f"Account {user[:8]} entered close-only",
                    user=user,
                    details={"equity": equity, "initial_margin_required": initial_required},
                )
            )
        elif new_state == AccountMarginState.PARTIAL_LIQUIDATION:
            await state.record_account_event(
                user=user,
                event_type="partial_liquidation_pending",
                message="Below maintenance margin",
                amount=max(0.0, maintenance_required - equity),
            )
            events.append(
                self._make_event(
                    RiskAlert.PARTIAL_LIQUIDATION,
                    f"Account {user[:8]} below maintenance",
                    user=user,
                    details={"equity": equity, "maintenance_margin_required": maintenance_required},
                )
            )
        elif new_state == AccountMarginState.FULL_LIQUIDATION_PENDING:
            await state.record_account_event(
                user=user,
                event_type="full_liquidation_pending",
                message="Below liquidation threshold",
                amount=max(0.0, liquidation_required - equity),
            )
            events.append(
                self._make_event(
                    RiskAlert.FULL_LIQUIDATION_PENDING,
                    f"Account {user[:8]} below liquidation threshold",
                    user=user,
                    details={"equity": equity, "liquidation_threshold": liquidation_required},
                )
            )
        elif previous_state != AccountMarginState.NORMAL:
            await state.record_account_event(
                user=user,
                event_type="margin_restored",
                message="Returned to normal",
                details={"equity": equity},
            )
            events.append(
                self._make_event(
                    RiskAlert.MARGIN_RESTORED,
                    f"Account {user[:8]} restored",
                    user=user,
                )
            )

        return events

    async def check_all(self, spot_prices: dict[str, float]) -> list[RiskEvent]:
        """Run all account and portfolio-level risk checks."""
        events: list[RiskEvent] = []
        users = await state.users_with_open_positions()

        for user in users:
            events.extend(await self.refresh_account_state(user, spot_prices))

        for asset in spot_prices:
            nd = await state.net_delta(asset)
            if abs(nd) > self.config.max_portfolio_delta:
                events.append(
                    self._make_event(
                        RiskAlert.MAX_DELTA_BREACH,
                        f"{asset} net delta {nd:.4f} exceeds max",
                        details={"asset": asset, "net_delta": nd},
                    )
                )

        all_positions = await state.get_open_positions()
        total_oi = sum(p.size for p in all_positions)
        if total_oi > self.config.max_total_oi:
            events.append(
                self._make_event(
                    RiskAlert.MAX_OI_BREACH,
                    f"Total OI {total_oi:.2f} exceeds max",
                    details={"total_oi": total_oi},
                )
            )

        return events

    def check_vol_spike(self, current_5min_vol: float, ewma_vol: float) -> bool:
        """Check for vol spike. Returns True if trading should be halted."""
        self._last_ewma_vol = ewma_vol

        if current_5min_vol > ewma_vol * self.config.vol_spike_multiplier:
            self._vol_halt_until = time.time() + self.config.vol_spike_cooldown
            self._make_event(
                RiskAlert.VOL_SPIKE,
                f"VOL SPIKE: 5min={current_5min_vol * 100:.1f}%",
            )
            return True

        return time.time() < self._vol_halt_until

    @property
    def is_halted(self) -> bool:
        return time.time() < max(self._vol_halt_until, self._stale_data_halt_until)

    @property
    def halt_reasons(self) -> list[HaltReason]:
        now = time.time()
        reasons: list[HaltReason] = []
        if now < self._vol_halt_until:
            reasons.append(HaltReason.VOL_SPIKE)
        if now < self._stale_data_halt_until:
            reasons.append(HaltReason.STALE_DATA)
        return reasons

    def arm_stale_data_halt(self, *, cooldown: float) -> None:
        """Re-arm the stale-data halt deadline. Called by the watcher loop each
        tick where any asset is observed stale. The deadline expires `cooldown`
        seconds after the last call — so a fresh tick (no call) lets it lapse.
        """
        self._stale_data_halt_until = time.time() + cooldown

    async def validate_new_position(
        self,
        user: str,
        size: float,
        margin_required: float,
        reserved_margin_credit: float = 0.0,
    ) -> tuple[bool, str]:
        """Validate whether a new position can be opened."""
        if self.is_halted:
            return False, "trading_halted"

        if size > self.config.max_size_per_position:
            return False, f"Size {size} exceeds max {self.config.max_size_per_position}"

        count = await state.position_count(user=user)
        if count >= self.config.max_positions_per_user:
            return False, f"Max positions ({self.config.max_positions_per_user}) reached"

        account = await state.get_account(user)
        if not account:
            return False, "account_not_found"

        if account.margin_state == AccountMarginState.CLOSE_ONLY:
            return False, "close_only_freeze"
        if account.margin_state in {
            AccountMarginState.PARTIAL_LIQUIDATION,
            AccountMarginState.FULL_LIQUIDATION_PENDING,
            AccountMarginState.LIQUIDATED,
        }:
            return False, "maintenance_breach"

        equity = await state.account_equity(user)
        position_margin = await state.total_margin_locked(user=user)
        order_margin_reserved = await state.total_order_margin_reserved(user)
        credit = max(0.0, reserved_margin_credit)
        current_required = position_margin + order_margin_reserved - credit
        if current_required + margin_required > equity:
            return False, (
                f"Insufficient margin: need ${margin_required:.2f}, "
                f"available ${equity - current_required:.2f}"
            )

        return True, "ok"

    async def check_capacity_for_new_position(
        self, *, asset: str, size: float, expected_delta: float,
    ) -> tuple[bool, str]:
        """Reject if the new position would push protocol-wide OI or net delta
        past the configured limits. Pre-emptive (was: events-only after-the-fact).

        Returns (True, "ok") or (False, reason) where reason is "oi_breach" or
        "delta_breach". Caller maps these to a user-visible TradeError.
        """
        all_positions = await state.get_open_positions()
        new_total_oi = sum(p.size for p in all_positions) + abs(size)
        if new_total_oi > self.config.max_total_oi:
            return False, "oi_breach"

        current_net_delta = await state.net_delta(asset)
        new_net_delta = current_net_delta + expected_delta
        if abs(new_net_delta) > self.config.max_portfolio_delta:
            return False, "delta_breach"

        return True, "ok"

    async def set_liquidation_in_progress(self, user: str, in_progress: bool) -> None:
        async def _do_update():
            account = await state.get_account(user)
            if not account:
                return
            await state.update_account_state_with_version(
                user, account.version, {"liquidation_in_progress": in_progress},
            )
        await state.with_optimistic_retry(_do_update)

    async def mark_account_liquidated(self, user: str, remaining_deficit: float = 0.0) -> None:
        async def _do_update():
            account = await state.get_account(user)
            if not account:
                return
            await state.update_account_state_with_version(user, account.version, {
                "margin_state": AccountMarginState.LIQUIDATED,
                "pending_liquidation": False,
                "pending_liquidation_reason": None,
                "liquidation_in_progress": False,
                "deficit": max(0.0, remaining_deficit),
            })
        await state.with_optimistic_retry(_do_update)
        await state.record_account_event(
            user=user,
            event_type="full_liquidation",
            message="Account fully liquidated",
            amount=max(0.0, remaining_deficit),
        )

    async def get_risk_summary(self) -> dict[str, Any]:
        open_positions = await state.get_open_positions()
        total_oi = sum(p.size for p in open_positions)
        total_margin = await state.total_margin_locked()
        order_margin_reserved = await state.total_order_margin_reserved()
        insurance_balance = await state.get_insurance_fund_balance()

        return {
            "total_positions": len(open_positions),
            "total_oi": total_oi,
            "total_margin_locked": total_margin,
            "order_margin_reserved": order_margin_reserved,
            "is_halted": self.is_halted,
            "halt_reasons": [r.value for r in self.halt_reasons],
            "halt_remaining_seconds": max(
                0.0,
                max(self._vol_halt_until, self._stale_data_halt_until) - time.time(),
            ),
            "recent_risk_events": len(self._risk_events),
            "insurance_fund_balance": round(insurance_balance, 6),
        }
