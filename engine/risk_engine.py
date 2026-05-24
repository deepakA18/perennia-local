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
from collections.abc import Callable
from dataclasses import dataclass, field
from enum import Enum
from typing import Any

import engine.state as state
from core.margin import compute_position_margin, compute_spread_margin
from core.types import (
    DEFAULT_FUNDING_PERIOD,
    DEFAULT_RISK_FREE_RATE,
    Leg,
    OptionType,
    Side,
)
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
    HEDGE_FAILURE = "hedge_failure"
    FUND_HEALTH_DEGRADED = "fund_health_degraded"
    FUND_HEALTH_RECOVERED = "fund_health_recovered"
    STALE_EXTERNAL_VOL = "stale_external_vol"
    STALE_EXTERNAL_VOL_RECOVERED = "stale_external_vol_recovered"


class HaltReason(str, Enum):
    VOL_SPIKE = "vol_spike"
    STALE_DATA = "stale_data"
    HEDGE_FAILURE = "hedge_failure"


class FundHealthState(str, Enum):
    """Insurance-fund-health state. Drives dynamic risk-limit scaling.

    Transitions use hysteresis (different tighten vs release thresholds)
    to prevent oscillation when the ratio hovers at a boundary. See
    RiskConfig for thresholds. Recovery steps through one band at a
    time (CRITICAL → WARNING → HEALTHY) — degradation can skip on a
    fast crash (HEALTHY → CRITICAL directly).
    """
    HEALTHY = "healthy"
    WARNING = "warning"
    CRITICAL = "critical"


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

    # Hedge-failure circuit breaker. After N consecutive hedge-order
    # failures on any symbol (Pacifica liquidity dry-up, market_order
    # rejection, zero-fill response), arm a global halt for `cooldown`
    # seconds. Halt blocks new orders + further hedge attempts so naked
    # exposure can't keep accumulating. Cooldown is short so recovery
    # auto-resumes; counters reset on the next successful fill.
    hedge_failure_threshold: int = 3
    hedge_failure_cooldown: float = 60.0

    # Insurance-fund-linked dynamic risk limits.
    # Ratio = insurance_fund / total_margin_locked. When ratio drops below
    # a tighten threshold, risk limits scale down to bound new exposure
    # while the fund recovers. Hysteresis: 2-percentage-point buffer
    # between tighten and release prevents flicker at the boundary.
    # All four scaled params (max_total_oi, max_portfolio_delta,
    # max_size_per_position, vol_spike_multiplier) multiply through by
    # the same scale — see _fund_health_scale.
    # NOTE: scaling vol_spike_multiplier × 0.25 in CRITICAL gives ~0.75x
    # of base (3.0) → check trips on most market conditions, effectively
    # arming a soft halt. Intentional per the spec ("aggressive
    # tightening / full halt if extra safe").
    fund_warning_tighten_ratio: float = 0.10
    fund_warning_release_ratio: float = 0.12
    fund_critical_tighten_ratio: float = 0.05
    fund_critical_release_ratio: float = 0.07
    fund_warning_scale: float = 0.5
    fund_critical_scale: float = 0.25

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
        get_vol_for_asset: Callable[[str], float | None] | None = None,
    ):
        self.config = config or RiskConfig()
        self.r = r
        self.f = f
        # Forward-looking vol per asset, used as the single sigma in
        # portfolio-margin computation. When None, we fall back to a
        # size-weighted average of positions' entry IVs (legacy behavior).
        # Production wiring is Components.get_vol via api/deps.py.
        self._get_vol_for_asset = get_vol_for_asset
        self._risk_events: list[RiskEvent] = []
        self._vol_halt_until: float = 0.0
        self._stale_data_halt_until: float = 0.0
        self._hedge_failure_halt_until: float = 0.0
        # Per-symbol consecutive hedge failure count. Reset on successful
        # fill. Crosses hedge_failure_threshold → halt armed.
        self._hedge_failure_counts: dict[str, int] = {}
        self._last_ewma_vol: float = 0.60
        # Insurance-fund health drives dynamic risk-limit scaling.
        self._fund_health: FundHealthState = FundHealthState.HEALTHY
        # Tracks which assets currently have stale external IV. Diff
        # against the next call's set to log warnings on transitions.
        self._stale_external_vol_assets: set[str] = set()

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

    def _sigma_for_asset(self, asset: str, positions: list[Any]) -> float:
        """Pick the single sigma for portfolio margin on this asset.

        Forward-looking IV via injected callback when available (this is
        the production path — Components.get_vol). Falls back to a size-
        weighted average of positions' entry IVs so unit tests that don't
        wire the callback still produce sensible numbers.
        """
        if self._get_vol_for_asset is not None:
            v = self._get_vol_for_asset(asset)
            if v and v > 0:
                return v
        total_size = sum(abs(p.size) for p in positions)
        if total_size <= 0:
            return 0.60
        weighted = sum((p.entry_iv or 0.60) * abs(p.size) for p in positions)
        return weighted / total_size

    async def _compute_portfolio_margin_for_asset(
        self,
        positions: list[Any],
        spot: float,
        sigma: float,
    ) -> tuple[float, float, float, dict[str, float]]:
        """Portfolio margin for one (user, asset) group.

        Treats all positions on the asset as a single defined-risk portfolio
        — max-loss across the SPAN scenario grid + vol shocks instead of
        summing naked margins. Returns aggregate (initial, maintenance,
        liquidation) plus a per-position apportionment of `margin_locked`
        that is guaranteed to sum to total_initial.

        Apportionment formula (sum invariant load-bearing for
        state.get_withdrawable):
            longs_lock        = Σ entry_mark · |size| over long legs
            total_initial     = max(spread_margin, longs_lock)
            shorts_lock_total = total_initial - longs_lock  ≥ 0
            each long  → entry_mark · |size|             # what they paid
            each short → shorts_lock_total · (its naked margin / Σ naked)

        For an all-long user this reduces to today's premium-locked
        behavior. For a single naked short it reduces to the SPAN result
        (modulo the per-position 5% notional floor, intentionally dropped
        in the portfolio path — see receiving-code-review discussion).
        """
        per_pos: dict[str, float] = {}

        if not positions:
            return 0.0, 0.0, 0.0, per_pos

        # Spot fallback: oracle dead → use today's per-position naked-style
        # fallback. No portfolio benefit, but invariants intact.
        if spot <= 0:
            total = 0.0
            for p in positions:
                v = max(p.entry_mark * abs(p.size), 0.01 * abs(p.size))
                per_pos[p.id] = v
                total += v
            return (
                total,
                total * self.config.maintenance_margin_ratio,
                total * self.config.liquidation_margin_ratio,
                per_pos,
            )

        longs = [p for p in positions if p.is_long]
        shorts = [p for p in positions if not p.is_long]

        legs = [
            Leg(
                strike=p.strike,
                option_type=OptionType(p.option_type),
                side=Side.LONG if p.is_long else Side.SHORT,
                size=abs(p.size),
            )
            for p in positions
        ]

        try:
            spread_result = compute_spread_margin(
                S=spot, sigma=sigma, legs=legs, r=self.r, f=self.f,
            )
            spread_margin = spread_result.initial_margin
        except Exception:
            # Defensive — if spread computation blows up, fall back to a
            # sum of per-position naked margins so we never under-margin.
            spread_margin = sum(
                p.entry_mark * abs(p.size) for p in positions
            )

        longs_lock = sum(p.entry_mark * abs(p.size) for p in longs)
        total_initial = max(spread_margin, longs_lock)
        shorts_lock_total = max(0.0, total_initial - longs_lock)

        for p in longs:
            per_pos[p.id] = max(p.entry_mark * abs(p.size), 0.0)

        if shorts:
            naked: list[float] = []
            for p in shorts:
                try:
                    mr = compute_position_margin(
                        S=spot, K=p.strike, sigma=sigma, size=p.size,
                        option_type=OptionType(p.option_type),
                        is_long=False, r=self.r, f=self.f,
                    )
                    naked.append(mr.initial_margin)
                except Exception:
                    naked.append(p.entry_mark * abs(p.size))
            total_naked = sum(naked)
            if total_naked > 0:
                for p, n in zip(shorts, naked, strict=True):
                    per_pos[p.id] = shorts_lock_total * (n / total_naked)
            else:
                # Degenerate: split evenly.
                even = shorts_lock_total / len(shorts)
                for p in shorts:
                    per_pos[p.id] = even

        # Per-position floor (legacy 1c/unit floor for non-zero margin).
        for p in positions:
            per_pos[p.id] = max(per_pos[p.id], 0.01 * abs(p.size))

        # Re-derive total to preserve the sum invariant after flooring.
        total_initial = sum(per_pos.values())
        return (
            total_initial,
            total_initial * self.config.maintenance_margin_ratio,
            total_initial * self.config.liquidation_margin_ratio,
            per_pos,
        )

    async def refresh_account_state(
        self,
        user: str,
        spot_prices: dict[str, float],
    ) -> list[RiskEvent]:
        """Single-user entry point. For loop callers, prefer
        `refresh_all_account_states` which bulk-loads in three queries
        instead of four-per-user."""
        account = await state.get_account(user)
        if not account:
            return []
        positions = await state.get_open_positions(user=user)
        order_margin_reserved = await state.total_order_margin_reserved(user)
        return await self._apply_account_state(
            user=user,
            account=account,
            positions=positions,
            order_margin_reserved=order_margin_reserved,
            spot_prices=spot_prices,
        )

    async def _apply_account_state(
        self,
        *,
        user: str,
        account: Any,
        positions: list[Any],
        order_margin_reserved: float,
        spot_prices: dict[str, float],
    ) -> list[RiskEvent]:
        """Pure compute + per-user writes given preloaded inputs.

        Extracted from refresh_account_state so the bulk path can call this
        with already-batched data. All DB reads that depended only on
        `user` have been hoisted up; the only reads that remain are the
        ones that need the latest committed state (equity recompute)."""
        previous_state = account.margin_state
        events: list[RiskEvent] = []

        if not positions:
            # Inline equity = cash + Σ(signed mark · size) − Σ funding.
            # With no open positions the position term is 0, so equity is
            # exactly cash_balance.
            equity = float(account.cash_balance)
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

        # Group positions by asset; each (user, asset) becomes one
        # portfolio-margin computation. Positions whose asset has no spot
        # are skipped — same as before — to avoid mis-pricing under bad
        # oracle state.
        by_asset: dict[str, list[Any]] = {}
        for pos in positions:
            spot = spot_prices.get(pos.asset)
            if not spot or spot <= 0:
                logger.warning(
                    "[RiskEngine] Missing spot price for %s, position %s excluded from margin calc",
                    pos.asset, pos.id,
                )
                continue
            by_asset.setdefault(pos.asset, []).append(pos)

        for asset, group in by_asset.items():
            spot = spot_prices[asset]
            sigma = self._sigma_for_asset(asset, group)
            g_init, g_maint, g_liq, per_pos_margin = (
                await self._compute_portfolio_margin_for_asset(group, spot, sigma)
            )
            # Version-checked write of per-position margin_locked. If a
            # position was concurrently closed/partially-closed since we
            # read the group, the version mismatch raises and we skip
            # the write — the next risk-loop tick will recompute against
            # the fresh state. Retrying here would just write a value
            # derived from now-stale group data, so skip is correct.
            pos_by_id = {p.id: p for p in group}
            for pid, m in per_pos_margin.items():
                pos = pos_by_id.get(pid)
                if pos is None:
                    continue
                try:
                    await state.update_position_with_version(
                        pos.id, pos.version, {"margin_locked": m},
                    )
                except state.StaleStateError:
                    logger.debug(
                        "[RiskEngine] margin_locked write skipped (stale): %s — next tick will catch up",
                        pos.id,
                    )
            initial_required += g_init
            maintenance_required += g_maint
            liquidation_required += g_liq

        initial_required += order_margin_reserved
        maintenance_required += order_margin_reserved * self.config.maintenance_margin_ratio
        liquidation_required += order_margin_reserved * self.config.liquidation_margin_ratio

        # Inline equity using the same formula as state.account_equity but
        # against the positions we already have in memory — saves two DB
        # hits per user per risk-loop tick.
        equity, _ = state._equity_components(
            cash_balance=float(account.cash_balance),
            positions=positions,
        )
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

    async def refresh_all_account_states(
        self,
        spot_prices: dict[str, float],
    ) -> list[RiskEvent]:
        """Bulk variant of `refresh_account_state` covering every user with
        an open position. Three reads total — open positions, accounts,
        order-margin sums — instead of four reads per user. Writes still go
        per-user/per-position because they need optimistic-concurrency
        version checks; reads were the hot path.
        """
        events: list[RiskEvent] = []

        # 1. Bulk: every open position in one query.
        all_positions = await state.get_open_positions()
        if not all_positions:
            return events

        # 2. Group in Python — no I/O.
        positions_by_user: dict[str, list[Any]] = {}
        for p in all_positions:
            positions_by_user.setdefault(p.user, []).append(p)

        users = list(positions_by_user.keys())

        # 3. Bulk: AccountState rows for these users.
        accounts = await state.get_accounts_by_users(users)

        # 4. Bulk: order-margin sums grouped by user.
        order_margins = await state.total_order_margin_reserved_by_users(users)

        # 5. Per-user compute + per-user writes (writes need version checks).
        for user in users:
            account = accounts.get(user)
            if account is None:
                # Account row missing — fall back to single-user path which
                # calls ensure_account. Rare; only happens if a position
                # exists without its parent account row (legacy data).
                events.extend(await self.refresh_account_state(user, spot_prices))
                continue
            events.extend(await self._apply_account_state(
                user=user,
                account=account,
                positions=positions_by_user[user],
                order_margin_reserved=order_margins.get(user, 0.0),
                spot_prices=spot_prices,
            ))
        return events

    async def check_all(self, spot_prices: dict[str, float]) -> list[RiskEvent]:
        """Run all account and portfolio-level risk checks."""
        events: list[RiskEvent] = []
        events.extend(await self.refresh_all_account_states(spot_prices))

        for asset in spot_prices:
            nd = await state.net_delta(asset)
            if abs(nd) > self.effective_max_portfolio_delta:
                events.append(
                    self._make_event(
                        RiskAlert.MAX_DELTA_BREACH,
                        f"{asset} net delta {nd:.4f} exceeds max",
                        details={"asset": asset, "net_delta": nd},
                    )
                )

        all_positions = await state.get_open_positions()
        total_oi = sum(p.size for p in all_positions)
        if total_oi > self.effective_max_total_oi:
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

        if current_5min_vol > ewma_vol * self.effective_vol_spike_multiplier:
            self._vol_halt_until = time.time() + self.config.vol_spike_cooldown
            self._make_event(
                RiskAlert.VOL_SPIKE,
                f"VOL SPIKE: 5min={current_5min_vol * 100:.1f}%",
            )
            return True

        return time.time() < self._vol_halt_until

    @property
    def is_halted(self) -> bool:
        return time.time() < max(
            self._vol_halt_until,
            self._stale_data_halt_until,
            self._hedge_failure_halt_until,
        )

    @property
    def halt_reasons(self) -> list[HaltReason]:
        now = time.time()
        reasons: list[HaltReason] = []
        if now < self._vol_halt_until:
            reasons.append(HaltReason.VOL_SPIKE)
        if now < self._stale_data_halt_until:
            reasons.append(HaltReason.STALE_DATA)
        if now < self._hedge_failure_halt_until:
            reasons.append(HaltReason.HEDGE_FAILURE)
        return reasons

    def arm_stale_data_halt(self, *, cooldown: float) -> None:
        """Re-arm the stale-data halt deadline. Called by the watcher loop each
        tick where any asset is observed stale. The deadline expires `cooldown`
        seconds after the last call — so a fresh tick (no call) lets it lapse.
        """
        self._stale_data_halt_until = time.time() + cooldown

    def report_hedge_outcome(self, symbol: str, *, success: bool) -> None:
        """Hedge engine reports every order attempt here.

        Success → reset that symbol's failure counter.
        Failure → increment; if any symbol crosses hedge_failure_threshold,
        arm a global halt for hedge_failure_cooldown seconds.

        Halt is global (not per-symbol) because Pacifica liquidity issues
        usually affect all symbols, and naked exposure on one asset is
        a protocol-level solvency concern. Counter is per-symbol so a
        single bad asset doesn't permanently arm the halt — once the
        offending symbol fills successfully, its counter resets.
        """
        if success:
            self._hedge_failure_counts[symbol] = 0
            return

        count = self._hedge_failure_counts.get(symbol, 0) + 1
        self._hedge_failure_counts[symbol] = count

        if count >= self.config.hedge_failure_threshold:
            self._hedge_failure_halt_until = time.time() + self.config.hedge_failure_cooldown
            self._make_event(
                RiskAlert.HEDGE_FAILURE,
                f"Hedge failure halt armed: {symbol} failed {count}× consecutively",
                details={
                    "symbol": symbol,
                    "consecutive_failures": count,
                    "cooldown_seconds": self.config.hedge_failure_cooldown,
                },
            )
            logger.error(
                "[RiskEngine] Hedge halt armed for %.0fs after %d consecutive failures on %s",
                self.config.hedge_failure_cooldown, count, symbol,
            )

    # ── Insurance-fund-linked dynamic risk limits ──

    @property
    def fund_health(self) -> FundHealthState:
        return self._fund_health

    def _fund_health_scale(self) -> float:
        if self._fund_health == FundHealthState.CRITICAL:
            return self.config.fund_critical_scale
        if self._fund_health == FundHealthState.WARNING:
            return self.config.fund_warning_scale
        return 1.0

    @property
    def effective_max_total_oi(self) -> float:
        return self.config.max_total_oi * self._fund_health_scale()

    @property
    def effective_max_portfolio_delta(self) -> float:
        return self.config.max_portfolio_delta * self._fund_health_scale()

    @property
    def effective_max_size_per_position(self) -> float:
        return self.config.max_size_per_position * self._fund_health_scale()

    @property
    def effective_vol_spike_multiplier(self) -> float:
        return self.config.vol_spike_multiplier * self._fund_health_scale()

    def update_fund_health(
        self,
        *,
        insurance_fund: float,
        total_margin_locked: float,
    ) -> FundHealthState:
        """Re-evaluate fund-health state. Hysteresis: tighten and release
        thresholds differ to prevent flicker at the boundary.

        - HEALTHY → WARNING when ratio < fund_warning_tighten_ratio (10%)
        - HEALTHY → CRITICAL when ratio < fund_critical_tighten_ratio (5%)
          (skips WARNING on a fast crash — protective)
        - WARNING → CRITICAL when ratio < fund_critical_tighten_ratio
        - WARNING → HEALTHY when ratio ≥ fund_warning_release_ratio (12%)
        - CRITICAL → WARNING when ratio ≥ fund_critical_release_ratio (7%)
          (recovery steps through bands one at a time — cautious)

        With no exposure (total_margin_locked = 0), state is HEALTHY by
        construction — there's nothing for the fund to fail to cover.
        """
        if total_margin_locked <= 0:
            return self._set_fund_health(FundHealthState.HEALTHY)

        ratio = max(0.0, insurance_fund) / total_margin_locked
        cur = self._fund_health
        cfg = self.config

        if cur == FundHealthState.HEALTHY:
            if ratio < cfg.fund_critical_tighten_ratio:
                return self._set_fund_health(FundHealthState.CRITICAL)
            if ratio < cfg.fund_warning_tighten_ratio:
                return self._set_fund_health(FundHealthState.WARNING)
            return cur

        if cur == FundHealthState.WARNING:
            if ratio < cfg.fund_critical_tighten_ratio:
                return self._set_fund_health(FundHealthState.CRITICAL)
            if ratio >= cfg.fund_warning_release_ratio:
                return self._set_fund_health(FundHealthState.HEALTHY)
            return cur

        # CRITICAL — recovery is one band at a time.
        if ratio >= cfg.fund_critical_release_ratio:
            return self._set_fund_health(FundHealthState.WARNING)
        return cur

    def _set_fund_health(self, new: FundHealthState) -> FundHealthState:
        if new == self._fund_health:
            return new
        old = self._fund_health
        self._fund_health = new
        if new == FundHealthState.HEALTHY:
            alert = RiskAlert.FUND_HEALTH_RECOVERED
            log_fn = logger.info
        else:
            alert = RiskAlert.FUND_HEALTH_DEGRADED
            log_fn = logger.warning
        msg = f"Insurance-fund health: {old.value} → {new.value}"
        self._make_event(alert, msg, details={"from": old.value, "to": new.value})
        log_fn(
            "[RiskEngine] %s (scale=%.2f)", msg, self._fund_health_scale(),
        )
        return new

    async def update_fund_health_state(self) -> FundHealthState:
        """Convenience wrapper that pulls insurance_fund and total margin
        from the state module. Called once per risk-loop tick."""
        insurance = await state.get_insurance_fund_balance()
        total_margin = await state.total_margin_locked()
        return self.update_fund_health(
            insurance_fund=insurance, total_margin_locked=total_margin,
        )

    # ── Stale external-IV visibility ──

    def update_stale_external_state(self, stale_assets: list[str]) -> None:
        """Track which assets have stale external IV. Logs a warning when
        an asset newly goes stale, info when it recovers. Set is exposed
        via get_risk_summary so operators can see it without log scraping.

        Caller is the risk loop; it computes `stale_assets` from the
        per-asset VolSurface staleness check.
        """
        new_stale = set(stale_assets)
        newly_stale = new_stale - self._stale_external_vol_assets
        recovered = self._stale_external_vol_assets - new_stale

        for asset in sorted(newly_stale):
            self._make_event(
                RiskAlert.STALE_EXTERNAL_VOL,
                f"External IV stale for {asset}; falling back to internal model",
                details={"asset": asset},
            )
            logger.warning("[RiskEngine] External IV stale for %s", asset)

        for asset in sorted(recovered):
            self._make_event(
                RiskAlert.STALE_EXTERNAL_VOL_RECOVERED,
                f"External IV fresh again for {asset}",
                details={"asset": asset},
            )
            logger.info("[RiskEngine] External IV fresh again for %s", asset)

        self._stale_external_vol_assets = new_stale

    @property
    def stale_external_vol_assets(self) -> list[str]:
        return sorted(self._stale_external_vol_assets)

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

        if size > self.effective_max_size_per_position:
            return False, (
                f"Size {size} exceeds max {self.effective_max_size_per_position}"
            )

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
        if new_total_oi > self.effective_max_total_oi:
            return False, "oi_breach"

        current_net_delta = await state.net_delta(asset)
        new_net_delta = current_net_delta + expected_delta
        if abs(new_net_delta) > self.effective_max_portfolio_delta:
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
        fund_ratio = (
            insurance_balance / total_margin if total_margin > 0 else None
        )
        scale = self._fund_health_scale()

        return {
            "total_positions": len(open_positions),
            "total_oi": total_oi,
            "total_margin_locked": total_margin,
            "order_margin_reserved": order_margin_reserved,
            "is_halted": self.is_halted,
            "halt_reasons": [r.value for r in self.halt_reasons],
            "halt_remaining_seconds": max(
                0.0,
                max(
                    self._vol_halt_until,
                    self._stale_data_halt_until,
                    self._hedge_failure_halt_until,
                ) - time.time(),
            ),
            "recent_risk_events": len(self._risk_events),
            "insurance_fund_balance": round(insurance_balance, 6),
            "fund_health": self._fund_health.value,
            "fund_ratio": round(fund_ratio, 6) if fund_ratio is not None else None,
            "risk_limit_scale": scale,
            "effective_max_total_oi": self.effective_max_total_oi,
            "effective_max_portfolio_delta": self.effective_max_portfolio_delta,
            "effective_max_size_per_position": self.effective_max_size_per_position,
            "effective_vol_spike_multiplier": self.effective_vol_spike_multiplier,
            "stale_external_vol_assets": self.stale_external_vol_assets,
        }
