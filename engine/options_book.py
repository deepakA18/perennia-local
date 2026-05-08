"""
Options book -- position lifecycle management.

The central orchestrator that wires together:
  - core/ for valuation and margin
  - exchange/ via hedge_engine for execution
  - engine.state for persistence and account balances
  - risk_engine for account-state validation
  - quote_engine for quote-side execution marks

Ported from backend/src/engine/options-book.ts.
All state access uses async engine.state module functions.
"""

from __future__ import annotations

import logging
import time
from typing import Any

import engine.state as state
from core.everlasting import everlasting_price, everlasting_price_and_greeks
from core.margin import compute_position_margin
from core.types import DEFAULT_FUNDING_PERIOD, DEFAULT_RISK_FREE_RATE, OptionType
from engine.accounting import cash_delta_close, cash_delta_open, realized_pnl_for_record
from engine.state import AccountMarginState, StaleStateError

logger = logging.getLogger(__name__)


class TradeError(ValueError):
    """Structured trading error so routes can map to HTTP semantics."""

    def __init__(self, detail: str, code: str, status_code: int = 400):
        super().__init__(detail)
        self.detail = detail
        self.code = code
        self.status_code = status_code


class OptionsBook:
    """Manages the full lifecycle of option positions."""

    def __init__(
        self,
        hedge_engine: Any | None,
        risk_engine: Any,
        quote_engine: Any,
        r: float = DEFAULT_RISK_FREE_RATE,
        f: float = DEFAULT_FUNDING_PERIOD,
    ):
        self.hedge_engine = hedge_engine
        self.risk_engine = risk_engine
        self.quote_engine = quote_engine
        self.r = r
        self.f = f

    # ── helpers ──

    def _position_sign(self, is_long: bool) -> float:
        return 1.0 if is_long else -1.0

    def _current_sigma(self, strike: float, spot: float) -> float:
        return self.quote_engine.vol_surface.get_vol(strike, spot)

    def _current_margin_requirement(
        self, *, is_long: bool, mark: float, size: float,
        strike: float, option_type: str, spot: float, sigma: float,
    ) -> float:
        """Capital-tied margin for a position.

        Long: current_mark × size — capital embedded in the position. Updates
              as the mark moves (unlike the buggy pre-fix version which used
              entry_mark and never re-marked).
        Short: SPAN-derived initial margin (unchanged).
        """
        if is_long:
            return max(mark * abs(size), 0.0)
        return compute_position_margin(
            S=spot,
            K=strike,
            sigma=sigma,
            size=size,
            option_type=OptionType(option_type),
            is_long=is_long,
            r=self.r,
            f=self.f,
        ).initial_margin

    # ── open ──

    async def open_position(
        self,
        user: str,
        asset: str,
        strike: float,
        option_type: str,
        is_long: bool,
        size: float,
        spot: float,
        sigma: float,
        execution_mark: float | None = None,
        reserved_margin_credit: float = 0.0,
    ) -> dict[str, Any]:
        """Open a new option position."""
        await state.ensure_account(user)
        otype = OptionType(option_type)

        fair_mark, greeks = everlasting_price_and_greeks(
            S=spot, K=strike, sigma=sigma, r=self.r, f=self.f, option_type=otype,
        )
        entry_mark = fair_mark if execution_mark is None else max(float(execution_mark), 0.0)

        margin_result = compute_position_margin(
            S=spot, K=strike, sigma=sigma, size=size,
            option_type=otype, is_long=is_long, r=self.r, f=self.f,
        )
        margin_required = margin_result.initial_margin
        if is_long:
            margin_required = max(margin_required, entry_mark * abs(size))

        # Risk validation  (Bug #15 fix: re-read account for version check)
        account = await state.get_account_if_exists(user)
        if not account:
            raise TradeError("Account not found", "account_not_found", 404)

        ok, reason = await self.risk_engine.validate_new_position(
            user=user,
            size=size,
            margin_required=margin_required,
            reserved_margin_credit=reserved_margin_credit,
        )
        if not ok:
            if reason == "trading_halted":
                reasons = ", ".join(r.value for r in self.risk_engine.halt_reasons) or "unknown"
                raise TradeError(f"Trading halted: {reasons}", reason, 409)
            if reason == "close_only_freeze":
                raise TradeError("Account is in close-only freeze", reason, 409)
            if reason == "maintenance_breach":
                raise TradeError("Account is under maintenance/liquidation restrictions", reason, 409)
            raise TradeError(reason, "validation_failed", 400)

        # H6: Pre-emptive protocol-wide capacity check (OI / net delta).
        # Was previously events-only in check_all() — now blocks new opens.
        sign = 1.0 if is_long else -1.0
        expected_delta = greeks.delta * size * sign
        cap_ok, cap_reason = await self.risk_engine.check_capacity_for_new_position(
            asset=asset, size=size, expected_delta=expected_delta,
        )
        if not cap_ok:
            raise TradeError(f"Capacity breach: {cap_reason}", cap_reason, 409)

        # Cash flow on open: long debits premium, short credits premium.
        cash_delta = cash_delta_open(
            is_long=is_long, entry_mark=entry_mark, size=size,
        )

        # Create position atomically with account version check
        # Prevents concurrent opens from both passing margin validation
        pos = await state.create_position_atomic(
            {
                "user": user,
                "asset": asset,
                "strike": strike,
                "option_type": option_type,
                "is_long": is_long,
                "size": size,
                "entry_mark": entry_mark,
                "entry_spot": spot,
                "entry_iv": sigma,
                "current_mark": fair_mark,
                "current_spot": spot,
                "margin_locked": margin_required,
                "delta": greeks.delta,
                "gamma": greeks.gamma,
                "theta": greeks.theta,
                "vega": greeks.vega,
            },
            account.version,
            cash_delta=cash_delta,
        )

        logger.info(
            "Opened position %s: %s.. %s %.6f %s %s K=%.2f fair=$%.4f entry=$%.4f",
            pos.id,
            user[:8],
            "long" if is_long else "short",
            size,
            asset,
            option_type,
            strike,
            fair_mark,
            entry_mark,
        )

        # Update quote engine inventory so the spread widens when the
        # protocol accumulates one-sided exposure. Read fresh net
        # inventory from DB (self-healing across restarts; cheap SQL
        # aggregation). Without this call, k_inventory in the spread
        # formula was silently dead — see audit fix.
        try:
            net = await state.net_inventory_at_strike(asset, strike, option_type)
            self.quote_engine.update_inventory(asset, strike, option_type, net)
        except Exception as e:
            logger.warning("Failed to update quote inventory after open: %s", e)

        # Hedge handled by 5s rebalance loop -- no inline call

        return {
            "position": {
                "id": pos.id,
                "user": pos.user,
                "asset": pos.asset,
                "strike": pos.strike,
                "option_type": pos.option_type,
                "is_long": pos.is_long,
                "size": pos.size,
                "entry_mark": pos.entry_mark,
                "entry_spot": pos.entry_spot,
                "current_mark": pos.current_mark,
                "margin_locked": pos.margin_locked,
                "status": pos.status,
            },
            "margin_locked": margin_required,
            "hedge_order": None,
            "fair_mark": round(fair_mark, 6),
            "execution_mark": round(entry_mark, 6),
            "slippage_bps": (
                round(((entry_mark - fair_mark) / fair_mark) * 10_000, 4)
                if fair_mark > 0
                else 0.0
            ),
            "greeks": {
                "delta": greeks.delta,
                "gamma": greeks.gamma,
                "theta": greeks.theta,
                "vega": greeks.vega,
            },
        }

    # ── close ──

    async def close_position(
        self,
        position_id: str,
        spot: float,
        sigma: float | None = None,
        execution_mark: float | None = None,
        close_size: float | None = None,
        *,
        liquidated: bool = False,
        reason: str = "user_close",
    ) -> dict[str, Any]:
        """Close or reduce an option position."""
        pos = await state.get_position(position_id)
        if pos is None:
            raise TradeError(f"Position {position_id} not found", "position_not_found", 404)
        if pos.status != "open":
            raise TradeError(f"Position {position_id} already closed", "position_closed", 400)

        final_result: dict[str, Any] | None = None

        async def _close_attempt() -> None:
            nonlocal final_result

            fresh_pos = await state.get_position(position_id)
            if not fresh_pos or fresh_pos.status != "open":
                raise TradeError(f"Position {position_id} already closed", "position_closed", 400)
            fresh_account = await state.get_account_if_exists(fresh_pos.user)
            if not fresh_account:
                raise TradeError("Account not found", "account_not_found", 404)

            current_size = fresh_pos.size
            size_to_close = (
                current_size
                if close_size is None
                else min(max(close_size, 0.0), current_size)
            )

            if size_to_close <= 0:
                raise TradeError("Close size must be positive", "invalid_close_size", 400)

            effective_sigma = sigma if sigma is not None else fresh_pos.entry_iv

            exit_mark = execution_mark
            if exit_mark is None:
                otype = OptionType(fresh_pos.option_type)
                quote = self.quote_engine.quote(
                    fresh_pos.asset, fresh_pos.strike, spot, otype, round_prices=False,
                )
                exit_mark = quote.bid if fresh_pos.is_long else quote.ask

                # Symmetric hedge-cost pass-through (audit fix 5).
                # Opens charge effective_ask = ask + hedge_cost; closes
                # must symmetrically pay effective_bid = bid - hedge_cost
                # (longs) or charge effective_ask = ask + hedge_cost
                # (shorts). Without this, the protocol absorbs the
                # perp-unwind cost on every close, eating into spread
                # revenue. The close hedge is the reverse of the open
                # hedge — opening a long call took protocol-long-perp,
                # closing it sells perp — so the cost-estimate
                # delta_amount negates the open's sign convention.
                if self.hedge_engine is not None and size_to_close > 0:
                    sign_factor = 1.0 if fresh_pos.is_long else -1.0
                    close_delta_amount = (
                        -sign_factor * fresh_pos.delta * size_to_close
                    )
                    try:
                        hedge_estimate = await self.hedge_engine.estimate_hedge_cost(
                            fresh_pos.asset, close_delta_amount,
                        )
                        if hedge_estimate.get("available"):
                            hedge_per_unit = (
                                hedge_estimate["total_cost"] / size_to_close
                            )
                            if fresh_pos.is_long:
                                # User selling back → receives bid - cost
                                exit_mark = max(0.0, exit_mark - hedge_per_unit)
                            else:
                                # User buying back → pays ask + cost
                                exit_mark = exit_mark + hedge_per_unit
                    except Exception as e:
                        logger.warning(
                            "Hedge cost estimate failed; closing at raw quote: %s",
                            e,
                        )

            sign = self._position_sign(fresh_pos.is_long)
            close_fraction = min(1.0, size_to_close / max(current_size, 1e-12))

            # Bug #18 fix: clamp funding share to total accumulated
            raw_funding_share = fresh_pos.accumulated_funding * close_fraction
            if fresh_pos.accumulated_funding >= 0:
                funding_share = min(raw_funding_share, fresh_pos.accumulated_funding)
            else:
                funding_share = max(raw_funding_share, fresh_pos.accumulated_funding)

            mark_pnl = sign * (exit_mark - fresh_pos.entry_mark) * size_to_close
            # cash_delta: actual cash that hits the user's balance (full sale
            # proceeds minus funding owed). realized_pnl: the trader-visible
            # P&L recorded for events/UI (= mark_pnl − funding). They differ
            # by sign × entry × size, exactly offsetting the open-time debit.
            cash_delta = cash_delta_close(
                is_long=fresh_pos.is_long, exit_mark=exit_mark,
                size_to_close=size_to_close, funding_share=funding_share,
            )
            realized_pnl = realized_pnl_for_record(
                is_long=fresh_pos.is_long, exit_mark=exit_mark,
                entry_mark=fresh_pos.entry_mark,
                size_to_close=size_to_close, funding_share=funding_share,
            )
            margin_before = fresh_pos.margin_locked

            if size_to_close >= current_size - 1e-10:
                # Full close -- atomic
                total_realized = fresh_pos.realized_pnl + realized_pnl
                await state.close_position_atomic_full(
                    position_id,
                    fresh_pos.version,
                    fresh_pos.user,
                    fresh_account.version,
                    cash_delta,
                    total_realized,
                    liquidated,
                )
                margin_released = margin_before
                remaining_size = 0.0
            else:
                # Partial close -- atomic
                remaining_size = max(0.0, current_size - size_to_close)  # Bug #17 fix

                repriced = everlasting_price(
                    S=spot,
                    K=fresh_pos.strike,
                    sigma=effective_sigma,
                    r=self.r,
                    f=self.f,
                    option_type=OptionType(fresh_pos.option_type),
                )
                new_margin = self._current_margin_requirement(
                    is_long=fresh_pos.is_long,
                    mark=repriced,
                    size=remaining_size,
                    strike=fresh_pos.strike,
                    option_type=fresh_pos.option_type,
                    spot=spot,
                    sigma=effective_sigma,
                )

                await state.partial_close_position_atomic(
                    position_id,
                    fresh_pos.version,
                    fresh_pos.user,
                    fresh_account.version,
                    cash_delta,
                    {
                        "size": remaining_size,
                        "accumulated_funding": fresh_pos.accumulated_funding - funding_share,
                        "realized_pnl": fresh_pos.realized_pnl + realized_pnl,
                        "current_spot": spot,
                        "current_mark": repriced,
                        "margin_locked": new_margin,
                    },
                )
                margin_released = max(0.0, margin_before - new_margin)

            # Hedge unwind size for the inline rebalance below. Derivation:
            # state.net_delta is sum(sign × delta × size) over open
            # positions, and the hedge engine targets perp = net_delta.
            # When this position closes, net_delta drops by
            # (sign × delta × size_to_close), so the perp must drop by
            # the same amount. unwind_hedge convention: size > 0 → SELL
            # perp (decrease), size < 0 → BUY perp (increase), so:
            #     unwind_size = sign × delta × size_to_close
            sign_factor = 1.0 if fresh_pos.is_long else -1.0
            unwind_size = sign_factor * fresh_pos.delta * size_to_close

            final_result = {
                "closed_size": size_to_close,
                "remaining_size": remaining_size,
                "exit_mark": exit_mark,
                "mark_pnl": mark_pnl,
                "funding_paid": funding_share,
                "realized_pnl": realized_pnl,
                "margin_released": margin_released,
                "asset": fresh_pos.asset,
                "unwind_size": unwind_size,
            }

        await state.with_optimistic_retry(_close_attempt)

        r = final_result  # type: ignore[assignment]
        assert r is not None

        logger.info(
            "%s position %s by %.6f at $%.4f: pnl=$%.4f",
            "Liquidated" if liquidated else "Closed",
            position_id,
            r["closed_size"],
            r["exit_mark"],
            r["realized_pnl"],
        )

        # Bug #12 fix: clear mark samples for fully closed position.
        # The cleanup is a memory hint (TWAP samples for funding settle),
        # not correctness — closing a position with stale samples around
        # is fine. But silently swallowing means a recurring failure
        # leaks memory invisibly; log so operators can see it.
        if r["remaining_size"] == 0:
            key = f"{position_id}:{pos.strike}:{pos.option_type}"
            try:
                state.clear_mark_samples(key, time.time() + 86400)
            except Exception as e:
                logger.warning(
                    "Failed to clear mark samples for closed %s: %s",
                    position_id, e,
                )

        # Update quote engine inventory after a close (mirror of open).
        try:
            net = await state.net_inventory_at_strike(
                pos.asset, pos.strike, pos.option_type,
            )
            self.quote_engine.update_inventory(
                pos.asset, pos.strike, pos.option_type, net,
            )
        except Exception as e:
            logger.warning("Failed to update quote inventory after close: %s", e)

        # Inline hedge unwind. Without this, the protocol holds naked
        # exposure equal to the closed position's delta until the next
        # _hedge_loop tick (~1s after audit fix 4b). With this, the
        # exposure window collapses to ~500ms (just the perp-order
        # latency). If the unwind fails (Pacifica down, hedge halt
        # armed), the periodic rebalance loop is the fallback — we do
        # NOT fail the close. unwind_hedge already handles tiny sizes
        # internally, but we skip the call entirely to avoid acquiring
        # the per-symbol asyncio lock for a no-op.
        hedge_unwound = False
        if self.hedge_engine is not None and abs(r["unwind_size"]) > 1e-10:
            try:
                unwind_result = await self.hedge_engine.unwind_hedge(
                    r["asset"], r["unwind_size"],
                )
                hedge_unwound = unwind_result is not None
            except Exception as e:
                logger.warning(
                    "Inline hedge unwind failed for %s; rebalance loop will catch up: %s",
                    position_id, e,
                )

        return {
            "position_id": position_id,
            "closed_size": round(r["closed_size"], 8),
            "remaining_size": round(r["remaining_size"], 8),
            "exit_mark": round(r["exit_mark"], 6),
            "mark_pnl": round(r["mark_pnl"], 6),
            "funding_paid": round(r["funding_paid"], 6),
            "realized_pnl": round(r["realized_pnl"], 6),
            "margin_released": round(r["margin_released"], 6),
            "hedge_unwound": hedge_unwound,
            "liquidated": liquidated,
            "reason": reason,
        }

    # ── marks ──

    def compute_live_mark_and_greeks(
        self, pos: Any, spot: float | None,
    ) -> tuple[float, Any] | None:
        """Recompute mark + greeks for a position at the given spot, WITHOUT
        persisting. Used by the WS broadcast loop to push live PnL/greeks
        between mark-loop ticks (which run every 5s for funding TWAP /
        risk persistence). Returns None on bad input or compute failure
        — caller should fall back to the position's stored values.
        """
        if spot is None or spot <= 0:
            return None
        try:
            ot = OptionType(pos.option_type)
            sigma = self._current_sigma(pos.strike, spot)
            mark, greeks = everlasting_price_and_greeks(
                S=spot, K=pos.strike, sigma=sigma, r=self.r, f=self.f, option_type=ot,
            )
            return mark, greeks
        except Exception:
            return None

    async def update_marks(self, spot_prices: dict[str, float]) -> None:
        """Recompute marks + greeks for all open positions.

        Also records mark TWAP samples for funding settlement.
        Uses version-checked updates to avoid stomping concurrent changes.

        Audit fix: margin_locked is intentionally NOT written here — that
        field is owned by RiskEngine.refresh_account_state, which writes
        the portfolio-margin apportioned share. Previously update_marks
        wrote naked per-position margin, then refresh re-wrote it; the
        in-between window left margin_locked at the wrong value for any
        reader (get_withdrawable, validate_new_position, etc.).
        """
        positions = await state.get_open_positions()
        for pos in positions:
            spot = spot_prices.get(pos.asset)
            if spot is None or spot <= 0:
                continue

            try:
                otype = OptionType(pos.option_type)
                sigma = self._current_sigma(pos.strike, spot)
                price, greeks = everlasting_price_and_greeks(
                    S=spot, K=pos.strike, sigma=sigma, r=self.r, f=self.f, option_type=otype,
                )

                # Version-checked update (Bug: prevents stomping concurrent changes).
                # Note: no margin_locked here — see docstring.
                await state.update_position_with_version(pos.id, pos.version, {
                    "current_mark": price,
                    "current_spot": spot,
                    "delta": greeks.delta,
                    "gamma": greeks.gamma,
                    "theta": greeks.theta,
                    "vega": greeks.vega,
                })

                # Record mark TWAP sample for funding settlement
                key = f"{pos.id}:{pos.strike}:{pos.option_type}"
                state.record_mark_sample(key, time.time(), price)
            except StaleStateError:
                continue  # position modified concurrently -- skip, next cycle catches it
            except Exception as e:
                logger.warning("Failed to update marks for %s: %s", pos.id, e)

    # ── queries ──

    async def get_position_detail(self, position_id: str) -> dict[str, Any] | None:
        pos = await state.get_position(position_id)
        if pos is None:
            return None

        funding_history = await state.get_funding_history(position_id)
        sign = 1.0 if pos.is_long else -1.0

        return {
            "id": pos.id,
            "user": pos.user,
            "asset": pos.asset,
            "strike": pos.strike,
            "option_type": pos.option_type,
            "is_long": pos.is_long,
            "size": pos.size,
            "entry_mark": pos.entry_mark,
            "entry_spot": pos.entry_spot,
            "current_mark": pos.current_mark,
            "current_spot": pos.current_spot,
            "margin_locked": pos.margin_locked,
            "accumulated_funding": pos.accumulated_funding,
            "delta": pos.delta,
            "gamma": pos.gamma,
            "theta": pos.theta,
            "vega": pos.vega,
            "unrealized_pnl": sign * (pos.current_mark - pos.entry_mark) * pos.size,
            "net_pnl": sign * (pos.current_mark - pos.entry_mark) * pos.size - pos.accumulated_funding,
            "status": pos.status,
            "opened_at": pos.opened_at,
            "realized_pnl": pos.realized_pnl,
            "funding_history": [
                {
                    "mark_twap": e.mark_twap,
                    "payoff": e.payoff,
                    "rate": e.funding_rate,
                    "payment": e.payment,
                    "settled_at": e.settled_at,
                }
                for e in funding_history
            ],
        }

    async def get_all_positions(self, user: str | None = None) -> list[dict[str, Any]]:
        filters: dict[str, Any] = {}
        if user:
            filters["user"] = user
        positions = await state.get_open_positions(**filters)
        result = []
        for pos in positions:
            sign = 1.0 if pos.is_long else -1.0
            result.append({
                "id": pos.id,
                "user": pos.user,
                "asset": pos.asset,
                "strike": pos.strike,
                "option_type": pos.option_type,
                "is_long": pos.is_long,
                "size": pos.size,
                "entry_mark": pos.entry_mark,
                "current_mark": pos.current_mark,
                "current_spot": pos.current_spot,
                "margin_locked": pos.margin_locked,
                "accumulated_funding": pos.accumulated_funding,
                "unrealized_pnl": sign * (pos.current_mark - pos.entry_mark) * pos.size,
                "net_pnl": sign * (pos.current_mark - pos.entry_mark) * pos.size - pos.accumulated_funding,
                "status": pos.status,
                "delta": pos.delta,
                "gamma": pos.gamma,
                "theta": pos.theta,
                "vega": pos.vega,
                "opened_at": pos.opened_at,
            })
        return result

    # ── liquidations ──

    async def process_pending_liquidations(
        self,
        spot_prices: dict[str, float],
    ) -> list[dict[str, Any]]:
        """Execute pending liquidations when fresh market data is available."""
        results: list[dict[str, Any]] = []
        users = await state.users_with_open_positions()

        for user in users:
            account = await state.get_account(user)
            if not account or not account.pending_liquidation or account.liquidation_in_progress:
                continue
            if account.margin_state not in {
                AccountMarginState.PARTIAL_LIQUIDATION,
                AccountMarginState.FULL_LIQUIDATION_PENDING,
            }:
                continue

            # Check all assets have fresh data
            positions = await state.get_open_positions(user=user)
            assets = {pos.asset for pos in positions}
            all_fresh = all(
                spot_prices.get(a) is not None and spot_prices[a] > 0
                for a in assets
            )
            if not all_fresh:
                continue

            await self.risk_engine.set_liquidation_in_progress(user, True)
            try:
                if account.margin_state == AccountMarginState.FULL_LIQUIDATION_PENDING:
                    # Full liquidation: close all positions. Each close is
                    # wrapped so one bad position doesn't abort the rest —
                    # next risk-loop tick will retry whatever didn't close.
                    for pos in positions:
                        spot = spot_prices.get(pos.asset)
                        if spot is None or spot <= 0:
                            continue
                        try:
                            result = await self.close_position(
                                position_id=pos.id,
                                spot=spot,
                                liquidated=True,
                                reason="full_liquidation",
                            )
                            results.append(result)
                        except TradeError as e:
                            logger.warning(
                                "[Liquidation] full close failed for %s (user %s): %s — continuing",
                                pos.id, user[:8], e.detail,
                            )
                        except Exception as e:
                            logger.error(
                                "[Liquidation] unexpected error closing %s (user %s): %s — continuing",
                                pos.id, user[:8], e,
                            )

                    # Handle deficit atomically (Bug #5 fix)
                    equity = await state.account_equity(user)
                    if equity < 0:
                        deficit = -equity
                        await state.handle_liquidation_deficit_atomic(user, deficit)
                    await self.risk_engine.mark_account_liquidated(user)
                else:
                    # Partial liquidation: close positions until margin state restored
                    # Bug #1 + #4 fix: sort by margin, check margin state not equity threshold
                    sorted_positions = sorted(positions, key=lambda p: p.margin_locked, reverse=True)
                    for pos in sorted_positions:
                        # Refresh FIRST -- get consistent state after previous close
                        await self.risk_engine.refresh_account_state(user, spot_prices)
                        fresh_account = await state.get_account(user)

                        # Check margin state, not equity threshold (Bug #4 fix)
                        if fresh_account and fresh_account.margin_state == AccountMarginState.NORMAL:
                            break

                        spot = spot_prices.get(pos.asset)
                        if spot is None or spot <= 0:
                            continue
                        try:
                            result = await self.close_position(
                                position_id=pos.id,
                                spot=spot,
                                liquidated=True,
                                reason="partial_liquidation",
                            )
                            results.append(result)
                        except TradeError as e:
                            logger.warning(
                                "[Liquidation] partial close failed for %s (user %s): %s — continuing",
                                pos.id, user[:8], e.detail,
                            )
                        except Exception as e:
                            logger.error(
                                "[Liquidation] unexpected error closing %s (user %s): %s — continuing",
                                pos.id, user[:8], e,
                            )

                    # Final refresh after loop
                    await self.risk_engine.refresh_account_state(user, spot_prices)
            finally:
                await self.risk_engine.set_liquidation_in_progress(user, False)

        return results

    # ── greeks ──

    async def get_portfolio_greeks(
        self, user: str | None = None, asset: str | None = None,
    ) -> dict[str, Any]:
        filters: dict[str, Any] = {}
        if user:
            filters["user"] = user
        if asset:
            filters["asset"] = asset
        positions = await state.get_open_positions(**filters)

        net_delta = 0.0
        net_gamma = 0.0
        net_theta = 0.0
        net_vega = 0.0

        for pos in positions:
            sign = self._position_sign(pos.is_long)
            net_delta += sign * pos.delta * pos.size
            net_gamma += sign * pos.gamma * pos.size
            net_theta += sign * pos.theta * pos.size
            net_vega += sign * pos.vega * pos.size

        return {
            "net_delta": round(net_delta, 6),
            "net_gamma": round(net_gamma, 8),
            "net_theta": round(net_theta, 4),
            "net_vega": round(net_vega, 4),
            "position_count": len(positions),
        }
