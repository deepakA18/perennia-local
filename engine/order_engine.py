"""
Order engine — order submission, fill settlement, evaluation, expiration.

Port of backend/src/engine/order-engine.ts.
Supports: market, limit, stop, stop_limit orders.
Durations: GTC, IOC, FOK, Day.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

from engine import state
from engine.hedge_engine import HedgeEngine
from engine.options_book import OptionsBook, TradeError
from engine.quote_engine import OptionQuote, QuoteEngine
from engine.risk_engine import RiskEngine

logger = logging.getLogger(__name__)

EPSILON = 1e-8


def _utc_now_naive() -> datetime:
    """Current UTC time as a naive datetime — matches the TIMESTAMP
    WITHOUT TIME ZONE columns the engine writes to. See `_next_utc_midnight`
    docstring for the full rationale.
    """
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _next_utc_midnight() -> datetime:
    """Return the next UTC midnight after the current moment, as a naive
    datetime. The DB columns this feeds (`expires_at`, `triggered_at`)
    are TIMESTAMP WITHOUT TIME ZONE — handing asyncpg a tz-aware value
    raises DataError. We treat all stored timestamps as implicit UTC,
    matching the convention used elsewhere by `func.now()`.

    Uses timedelta so month-end days (31st), year-end (Dec 31), and leap
    years all wrap correctly.
    """
    now = datetime.now(timezone.utc)
    today_midnight = datetime(now.year, now.month, now.day)
    return today_midnight + timedelta(days=1)


@dataclass
class OrderInput:
    user: str
    asset: str
    strike: float
    option_type: str  # "call" | "put"
    is_long: bool
    size: float
    order_type: str  # "market" | "limit" | "stop" | "stop_limit"
    duration: str = "GTC"  # "GTC" | "IOC" | "FOK" | "Day"
    limit_price: float | None = None
    stop_price: float | None = None

    def validate(self) -> None:
        if self.order_type in ("limit", "stop_limit") and self.limit_price is None:
            raise TradeError("limitPrice is required for limit and stop_limit orders", "invalid_request", 400)
        if self.order_type in ("stop", "stop_limit") and self.stop_price is None:
            raise TradeError("stopPrice is required for stop and stop_limit orders", "invalid_request", 400)
        if self.size <= 0:
            raise TradeError("size must be positive", "invalid_request", 400)
        if self.strike <= 0:
            raise TradeError("strike must be positive", "invalid_request", 400)


class OrderEngine:
    def __init__(
        self,
        options_book: OptionsBook,
        quote_engine: QuoteEngine,
        risk_engine: RiskEngine,
        hedge_engine: HedgeEngine | None,
        get_fresh_spot: Callable[[str, float], float | None],
        get_spot_prices: Callable[[], dict[str, float]],
        get_vol: Callable[[str], float | None],
        quote_ttl_sec: float = 10.0,
    ) -> None:
        self.options_book = options_book
        self.quote_engine = quote_engine
        self.risk_engine = risk_engine
        self.hedge_engine = hedge_engine
        self.get_fresh_spot = get_fresh_spot
        self.get_spot_prices = get_spot_prices
        self.get_vol = get_vol
        self.quote_ttl_sec = quote_ttl_sec
        # Per-user lock for atomic multi-leg strategy submission.
        # Held across precheck + every leg's submit_order so that no other
        # request from the same user (concurrent tab, retry, bot) can race
        # in and consume the margin / OI / hedge depth that precheck just
        # validated. Other users' submissions still progress in parallel.
        self._user_strategy_locks: dict[str, asyncio.Lock] = {}

    def _user_lock(self, user: str) -> asyncio.Lock:
        lock = self._user_strategy_locks.get(user)
        if lock is None:
            lock = asyncio.Lock()
            self._user_strategy_locks[user] = lock
        return lock

    def _margin_per_unit(self, is_long: bool, quote: OptionQuote, execution_price: float) -> float:
        """Per-unit margin reservation, side-specific.

        Audit fix: previously used quote.margin_required for both sides,
        which is the long-side number (entry-premium floor) — under-
        reserves short orders. Short positions need SPAN-derived margin,
        which is now exposed as margin_required_short.

        getattr fallback handles quote-like objects that pre-date the
        split (mostly test fakes) — they route to the back-compat
        margin_required field, preserving the old behavior. Production
        OptionQuote always has the new fields populated.
        """
        if is_long:
            # Long floor: at least cover the premium they'd pay.
            long_margin = getattr(quote, "margin_required_long", quote.margin_required)
            return max(long_margin, execution_price)
        return getattr(quote, "margin_required_short", quote.margin_required)

    def _remaining_size(self, order: Any) -> float:
        return max(0, order.size - order.filled_size)

    def _order_expires_at(self, duration: str) -> datetime | None:
        return _next_utc_midnight() if duration == "Day" else None

    async def _get_live_quote(
        self, asset: str, strike: float, option_type: str,
    ) -> dict[str, Any] | None:
        spot = self.get_fresh_spot(asset, self.quote_ttl_sec)
        if spot is None:
            return None
        vol = self.get_vol(asset)
        if vol is None:
            return None
        from core.types import OptionType as OT
        ot = OT(option_type)
        quote = self.quote_engine.quote(asset, strike, spot, ot)
        return {"spot": spot, "vol": vol, "quote": quote}

    async def _get_effective_price(
        self, asset: str, is_long: bool, size: float, quote: OptionQuote,
    ) -> dict[str, Any]:
        delta_amount = (1 if is_long else -1) * quote.greeks.delta * size
        if self.hedge_engine:
            hedge_estimate = await self.hedge_engine.estimate_hedge_cost(asset, delta_amount)
        else:
            hedge_estimate = {"available": True, "total_cost": 0, "slippage_cost": 0, "fee_cost": 0}

        hedge_per_unit = (
            hedge_estimate["total_cost"] / size
            if hedge_estimate["available"] and size > EPSILON
            else 0
        )
        effective_ask = quote.ask + hedge_per_unit
        effective_bid = max(0, quote.bid - hedge_per_unit)

        return {
            "hedge_estimate": hedge_estimate,
            "hedge_per_unit": hedge_per_unit,
            "effective_ask": effective_ask,
            "effective_bid": effective_bid,
            "marketable_against_limit": lambda lp: lp >= effective_ask if is_long else lp <= effective_bid,
            "execution_price": lambda: effective_ask if is_long else effective_bid,
        }

    async def _settle_fill(
        self,
        order_id: str,
        order_like: Any,
        ctx: dict[str, Any],
    ) -> Any:
        fill_margin = max(0, self._margin_per_unit(order_like.is_long, ctx["quote"], ctx["execution_price"]) * ctx["fill_size"])
        reserved_margin_credit = max(0, min(order_like.margin_reserved, fill_margin))

        result = await self.options_book.open_position(
            user=order_like.user,
            asset=order_like.asset,
            strike=order_like.strike,
            option_type=order_like.option_type,
            is_long=order_like.is_long,
            size=ctx["fill_size"],
            spot=ctx["spot"],
            sigma=ctx["vol"],
            execution_mark=ctx["execution_price"],
            reserved_margin_credit=reserved_margin_credit,
        )

        position_id = result.get("position", {}).get("id") if isinstance(result.get("position"), dict) else None

        next_filled_size = order_like.filled_size + ctx["fill_size"]
        remaining_size = max(0, order_like.size - next_filled_size)
        remaining_margin = max(0, order_like.margin_reserved - reserved_margin_credit)

        final_status = ctx.get("final_status")
        if final_status is None:
            if remaining_size <= EPSILON:
                final_status = state.OptionsOrderStatus.FILLED
            elif ctx.get("keep_order_open"):
                final_status = state.OptionsOrderStatus.PARTIALLY_FILLED
            else:
                final_status = state.OptionsOrderStatus.CANCELLED

        # Atomic fill insert + order status update. Replaces two separate
        # commits (state.add_order_fill, state.update_order) — closes the
        # failure boundary where a fill could land but the order's status
        # update could fail in between, leaving an inconsistent row.
        return await state.record_fill_and_update_order_atomic(
            fill_data={
                "order_id": order_id,
                "position_id": position_id,
                "fill_size": ctx["fill_size"],
                "fill_price": ctx["execution_price"],
                "hedge_cost": ctx.get("hedge_cost_total", 0),
            },
            order_id=order_id,
            order_update={
                "filled_size": next_filled_size,
                "margin_reserved": 0 if remaining_size <= EPSILON else remaining_margin,
                "status": final_status,
                "last_error": ctx.get("last_error"),
                "rejection_reason": ctx.get("rejection_reason"),
            },
        )

    async def _reject_order(self, order_id: str, message: str) -> Any:
        return await state.update_order(order_id, {
            "status": state.OptionsOrderStatus.REJECTED,
            "margin_reserved": 0,
            "last_error": message,
            "rejection_reason": message,
        })

    async def submit_order(self, raw_input: OrderInput) -> Any:
        raw_input.validate()
        input = raw_input

        live = await self._get_live_quote(input.asset, input.strike, input.option_type)
        if not live:
            raise TradeError("Live market data unavailable or stale", "stale_market_data", 503)

        await self.risk_engine.refresh_account_state(input.user, self.get_spot_prices())

        # Compute effective price once at submission. effective_ask / effective_bid
        # include hedge cost, so margin reservation for market orders covers the
        # all-in price the user actually pays — previously this used raw quote
        # ask/bid and under-reserved by the hedge cost on long market orders.
        # Limit orders keep limit_price as the reference because limit_price is
        # already the user's hard ceiling (they pay min(effective_ask, limit_price)
        # at fill time, never more than limit_price).
        # Cached and reused by the market / FOK / IOC / GTC settle paths below.
        effective = await self._get_effective_price(
            input.asset, input.is_long, input.size, live["quote"],
        )

        execution_reference = (
            input.limit_price
            if input.order_type in ("limit", "stop_limit") and input.limit_price is not None
            else (effective["effective_ask"] if input.is_long else effective["effective_bid"])
        )
        margin_reserved = self._margin_per_unit(input.is_long, live["quote"], execution_reference) * input.size

        # Pre-trade gates (audit fix): validate per-user limits and protocol
        # capacity BEFORE creating the order row. Without these, OI/delta
        # caps and the fund-health-driven scaled limits silently don't
        # apply to order acceptance — defeats the dynamic-limit work.
        # Halted-mode rejection moves from "create + REJECTED row" to a
        # raised TradeError; protocol-level halt logs cover audit, and the
        # user sees the same error.
        ok, reason = await self.risk_engine.validate_new_position(
            user=input.user,
            size=input.size,
            margin_required=margin_reserved,
        )
        if not ok:
            status = 503 if reason == "trading_halted" else 400
            raise TradeError(reason, reason, status)

        expected_delta = (
            (1.0 if input.is_long else -1.0) * live["quote"].greeks.delta * input.size
        )
        ok, reason = await self.risk_engine.check_capacity_for_new_position(
            asset=input.asset, size=input.size, expected_delta=expected_delta,
        )
        if not ok:
            raise TradeError(reason, reason, 503)

        order = await state.create_order({
            "user": input.user,
            "asset": input.asset,
            "strike": input.strike,
            "option_type": input.option_type,
            "is_long": input.is_long,
            "size": input.size,
            "limit_price": input.limit_price,
            "stop_price": input.stop_price,
            "order_type": input.order_type,
            "duration": input.duration,
            "status": (
                state.OptionsOrderStatus.CREATED
                if input.order_type in ("stop", "stop_limit")
                else state.OptionsOrderStatus.OPEN
            ),
            "margin_reserved": margin_reserved,
            "expires_at": self._order_expires_at(input.duration),
        })

        # Stop/stop-limit: just queue, don't fill yet
        if input.order_type in ("stop", "stop_limit"):
            return await state.get_order(order.id)

        # Market order: fill immediately
        if input.order_type == "market":
            if self.risk_engine.is_halted:
                reasons = ", ".join(r.value for r in self.risk_engine.halt_reasons) or "unknown"
                return await self._reject_order(order.id, f"Trading halted: {reasons}")
            # H8: market orders must check hedge availability (was: skipped).
            if not effective["hedge_estimate"]["available"]:
                return await self._reject_order(order.id, "Hedge unavailable")
            try:
                return await self._settle_fill(order.id, order, {
                    "spot": live["spot"],
                    "vol": live["vol"],
                    "quote": live["quote"],
                    "execution_price": effective["execution_price"](),
                    "fill_size": input.size,
                    "hedge_cost_total": effective["hedge_estimate"]["total_cost"],
                })
            except Exception as e:
                return await self._reject_order(order.id, str(e))

        # Limit order: check if immediately marketable. Use the cached
        # `effective` from the submission-time computation above.
        quote_size = live["quote"].ask_size if input.is_long else live["quote"].bid_size
        marketable = effective["hedge_estimate"]["available"] and effective["marketable_against_limit"](input.limit_price)
        fill_size = min(input.size, quote_size) if marketable else 0

        # FOK: must fill entirely or reject
        if input.duration == "FOK":
            if not marketable or fill_size + EPSILON < input.size:
                return await self._reject_order(order.id, "FOK order could not be fully filled at the limit price")
            # Defense-in-depth halt check: validate_new_position already
            # rejects on halt at the top, but halt could arm in the small
            # window between that check and here.
            if self.risk_engine.is_halted:
                reasons = ", ".join(r.value for r in self.risk_engine.halt_reasons) or "unknown"
                return await self._reject_order(order.id, f"Trading halted: {reasons}")
            try:
                filled = await self._settle_fill(order.id, order, {
                    "spot": live["spot"], "vol": live["vol"], "quote": live["quote"],
                    "execution_price": effective["execution_price"](),
                    "fill_size": input.size,
                    "hedge_cost_total": effective["hedge_estimate"]["total_cost"],
                })
            except Exception as e:
                return await self._reject_order(order.id, str(e))
            return filled

        # IOC: fill what's available, cancel rest
        if input.duration == "IOC":
            if fill_size <= EPSILON:
                return await state.update_order(order.id, {
                    "status": state.OptionsOrderStatus.CANCELLED,
                    "margin_reserved": 0,
                    "last_error": "IOC order was not marketable",
                })
            # Defense-in-depth halt check (see FOK rationale above).
            if self.risk_engine.is_halted:
                reasons = ", ".join(r.value for r in self.risk_engine.halt_reasons) or "unknown"
                return await self._reject_order(order.id, f"Trading halted: {reasons}")
            try:
                filled = await self._settle_fill(order.id, order, {
                    "spot": live["spot"], "vol": live["vol"], "quote": live["quote"],
                    "execution_price": effective["execution_price"](),
                    "fill_size": fill_size,
                    "hedge_cost_total": effective["hedge_estimate"]["total_cost"] * (fill_size / input.size),
                    "keep_order_open": False,
                })
            except Exception as e:
                return await self._reject_order(order.id, str(e))
            return filled

        # GTC/Day limit: fill partial if marketable, rest stays open
        if marketable and not self.risk_engine.is_halted and fill_size > EPSILON:
            try:
                filled = await self._settle_fill(order.id, order, {
                    "spot": live["spot"], "vol": live["vol"], "quote": live["quote"],
                    "execution_price": effective["execution_price"](),
                    "fill_size": fill_size,
                    "hedge_cost_total": effective["hedge_estimate"]["total_cost"] * (fill_size / input.size),
                    "keep_order_open": fill_size + EPSILON < input.size,
                })
            except Exception as e:
                return await self._reject_order(order.id, str(e))
            return filled

        # Not marketable — leave as resting order
        return await state.get_order(order.id)

    async def submit_strategy(
        self, user: str, legs: list[OrderInput],
    ) -> list[Any]:
        """Atomic multi-leg submit. All legs accepted or none, no orphans.

        Holds a per-user `asyncio.Lock` across the entire precheck +
        per-leg submit span. Closes the TOCTOU window that frontend-
        sequenced legs cannot: with the legs going out as separate POSTs,
        another request from the same user (concurrent tab, retry) could
        consume capacity between precheck and submit. Under the lock, the
        user's own state is frozen for the duration of the strategy.

        Cross-user races (someone else eats global OI / hedge depth in the
        same window) are still possible — global state is not lock-coverable
        without serializing the whole exchange. The per-leg gates inside
        submit_order re-validate and any leg that trips them gets rejected;
        we then close the legs that already filled so the user ends up
        all-or-nothing. The rollback closes are real market-out trades
        (charging the spread on each leg), which is acceptable since the
        lock makes this path rare.
        """
        if not legs:
            raise TradeError("strategy must include at least one leg", "no_legs", 400)

        for leg in legs:
            leg.validate()
            if leg.user != user:
                raise TradeError(
                    f"leg user mismatch: expected {user}, got {leg.user}",
                    "user_mismatch", 400,
                )

        async with self._user_lock(user):
            precheck = await self.precheck_batch(user, legs)
            if not precheck.get("ok"):
                reason = precheck.get("reason") or "precheck failed"
                raise TradeError(reason, "strategy_precheck_failed", 400)

            submitted: list[Any] = []
            try:
                for leg in legs:
                    order = await self.submit_order(leg)
                    if order is None:
                        raise TradeError(
                            f"leg returned no order (asset={leg.asset} strike={leg.strike})",
                            "leg_empty_response", 500,
                        )
                    if getattr(order, "status", None) == state.OptionsOrderStatus.REJECTED:
                        reason = (
                            getattr(order, "rejection_reason", None)
                            or getattr(order, "last_error", None)
                            or "leg rejected"
                        )
                        raise TradeError(
                            f"leg rejected ({leg.asset} {leg.strike}{leg.option_type}): {reason}",
                            "strategy_leg_rejected", 409,
                        )
                    submitted.append(order)
                return submitted
            except Exception:
                # Roll back already-filled legs to honor all-or-nothing.
                # close_position only acts on positions that actually opened
                # (market / IOC / FOK fills); resting limit orders had no
                # position created and are cancelled instead.
                await self._rollback_submitted_legs(submitted)
                raise

    async def close_all_positions(
        self,
        user: str,
        position_ids: list[str] | None = None,
    ) -> list[dict[str, Any]]:
        """Close every open position for a user (or a specified subset).

        Best-effort, NOT all-or-nothing: a failed close doesn't create
        an orphan — the position simply stays open — so closing whatever
        we can is strictly better than failing the whole batch. Per-
        position results are returned so the UI can summarize partial
        success.

        Shares the per-user `_user_lock` with submit_strategy so a close-
        all clicked while a strategy submit is in flight serializes —
        each operation sees a consistent account snapshot.

        Per-asset staleness is enforced: a position whose asset has no
        fresh spot is skipped with status="failed" / reason="stale spot"
        rather than closed at a potentially-bad mark.
        """
        async with self._user_lock(user):
            positions = await state.get_open_positions(user=user)
            if position_ids is not None:
                wanted = set(position_ids)
                positions = [p for p in positions if p.id in wanted]

            results: list[dict[str, Any]] = []
            for pos in positions:
                spot = self.get_fresh_spot(pos.asset, self.quote_ttl_sec)
                if spot is None:
                    results.append({
                        "position_id": pos.id,
                        "status": "failed",
                        "reason": f"stale spot for {pos.asset}",
                    })
                    continue
                try:
                    await self.options_book.close_position(
                        position_id=pos.id,
                        spot=spot,
                        reason="close_all",
                    )
                    results.append({"position_id": pos.id, "status": "closed"})
                except TradeError as exc:
                    results.append({
                        "position_id": pos.id,
                        "status": "failed",
                        "reason": exc.detail,
                    })
                except Exception as exc:
                    logger.exception("close_all: unexpected failure on %s", pos.id)
                    results.append({
                        "position_id": pos.id,
                        "status": "failed",
                        "reason": str(exc) or "unknown error",
                    })
            return results

    async def _rollback_submitted_legs(self, submitted: list[Any]) -> None:
        """Close positions for filled legs; cancel any resting leg rows.

        Best-effort: a rollback failure on one leg must not stop us from
        attempting the others, and is logged for ops to investigate.
        """
        for order in submitted:
            order_id = getattr(order, "id", None)
            if order_id is None:
                continue
            try:
                fills = await state.get_order_fills(order_id)
            except AttributeError:
                fills = []
            position_ids = [
                f.position_id for f in (fills or [])
                if getattr(f, "position_id", None)
            ]

            if not position_ids:
                try:
                    await state.update_order(order_id, {
                        "status": state.OptionsOrderStatus.CANCELLED,
                        "margin_reserved": 0,
                        "last_error": "strategy rolled back",
                    })
                except Exception:
                    logger.exception("Rollback: cancel of resting order %s failed", order_id)
                continue

            for position_id in position_ids:
                try:
                    spot = self.get_fresh_spot(order.asset, self.quote_ttl_sec)
                    if spot is None:
                        logger.error(
                            "Rollback: no fresh spot for %s; position %s left open",
                            order.asset, position_id,
                        )
                        continue
                    await self.options_book.close_position(
                        position_id=position_id,
                        spot=spot,
                        reason="strategy_rollback",
                    )
                except Exception:
                    logger.exception(
                        "Rollback: close of position %s for order %s failed",
                        position_id, order_id,
                    )

    async def precheck_batch(
        self, user: str, legs: list[OrderInput],
    ) -> dict[str, Any]:
        """Combined pre-trade check for a multi-leg strategy.

        The single-leg `submit_order` path runs margin / OI / delta /
        position-count gates per leg. Submitted sequentially, leg N+1
        sees state already mutated by leg N — so a strategy that needs
        $X combined can have leg 1 fill (taking the user under the
        threshold) and leg 2 reject. Frontend rollback can't undo a
        filled leg, leaving an orphan position.

        This precheck runs all four gates against the COMBINED post-
        state of all legs at once. Frontend calls it before submitting
        any leg; if it fails, no leg is submitted.

        Returns ok=False with a human-readable reason on the first gate
        that fails. Not a transaction — `submit_order` still runs the
        per-leg gates as a safety net for anything that races (vol
        refresh, halt fires, account state shifts).
        """
        if not legs:
            return {"ok": False, "reason": "no_legs",
                    "total_margin_required": 0.0, "free_margin": 0.0}

        for leg in legs:
            leg.validate()

        if self.risk_engine.is_halted:
            return {"ok": False, "reason": "trading_halted",
                    "total_margin_required": 0.0, "free_margin": 0.0}

        await self.risk_engine.refresh_account_state(user, self.get_spot_prices())

        from engine.state import AccountMarginState

        account = await state.get_account(user)
        if not account:
            return {"ok": False, "reason": "account_not_found",
                    "total_margin_required": 0.0, "free_margin": 0.0}

        if account.margin_state == AccountMarginState.CLOSE_ONLY:
            return {"ok": False, "reason": "close_only_freeze",
                    "total_margin_required": 0.0, "free_margin": 0.0}
        if account.margin_state in {
            AccountMarginState.PARTIAL_LIQUIDATION,
            AccountMarginState.FULL_LIQUIDATION_PENDING,
            AccountMarginState.LIQUIDATED,
        }:
            return {"ok": False, "reason": "maintenance_breach",
                    "total_margin_required": 0.0, "free_margin": 0.0}

        max_size = self.risk_engine.effective_max_size_per_position
        total_margin = 0.0
        total_size = 0.0
        delta_by_asset: dict[str, float] = {}

        for leg in legs:
            if leg.size > max_size:
                return {
                    "ok": False,
                    "reason": f"Size {leg.size} exceeds max {max_size}",
                    "total_margin_required": 0.0, "free_margin": 0.0,
                }

            live = await self._get_live_quote(leg.asset, leg.strike, leg.option_type)
            if not live:
                return {
                    "ok": False,
                    "reason": f"Live market data unavailable for {leg.asset} {leg.strike}{leg.option_type}",
                    "total_margin_required": 0.0, "free_margin": 0.0,
                }

            effective = await self._get_effective_price(
                leg.asset, leg.is_long, leg.size, live["quote"],
            )
            execution_reference = (
                leg.limit_price
                if leg.order_type in ("limit", "stop_limit") and leg.limit_price is not None
                else (effective["effective_ask"] if leg.is_long else effective["effective_bid"])
            )
            leg_margin = self._margin_per_unit(
                leg.is_long, live["quote"], execution_reference,
            ) * leg.size
            total_margin += leg_margin
            total_size += leg.size

            leg_delta = (1.0 if leg.is_long else -1.0) * live["quote"].greeks.delta * leg.size
            delta_by_asset[leg.asset] = delta_by_asset.get(leg.asset, 0.0) + leg_delta

        # Hedge-depth gate. The single-leg submit path checks hedge availability
        # via _get_effective_price; mirror it here so a strategy that would arm
        # the hedge_failure circuit breaker is rejected pre-trade rather than
        # filling some legs, failing others, and tripping a 60s global halt.
        # Pass only the first hedge tick's worth — the engine TWAPs the rest,
        # so requiring full incremental depth upfront would be overly strict.
        if self.hedge_engine is not None:
            max_per_tick = self.hedge_engine.config.max_order_size
            for hedge_asset, delta_add in delta_by_asset.items():
                if abs(delta_add) <= 1e-12:
                    continue
                first_tick = min(abs(delta_add), max_per_tick)
                signed = first_tick if delta_add > 0 else -first_tick
                est = await self.hedge_engine.estimate_hedge_cost(
                    hedge_asset, signed,
                )
                if not est.get("available"):
                    return {
                        "ok": False,
                        "reason": (
                            f"Insufficient {hedge_asset} perp liquidity to "
                            f"hedge this order. Reduce size or try a "
                            f"different asset."
                        ),
                        "total_margin_required": 0.0,
                        "free_margin": 0.0,
                    }

        equity = await state.account_equity(user)
        position_margin = await state.total_margin_locked(user=user)
        order_margin_reserved = await state.total_order_margin_reserved(user)
        free_margin = equity - position_margin - order_margin_reserved

        if total_margin > free_margin:
            return {
                "ok": False,
                "reason": (
                    f"Insufficient margin for combined strategy: need "
                    f"${total_margin:.2f}, have ${free_margin:.2f}"
                ),
                "total_margin_required": total_margin,
                "free_margin": free_margin,
            }

        count = await state.position_count(user=user)
        if count + len(legs) > self.risk_engine.config.max_positions_per_user:
            return {
                "ok": False,
                "reason": (
                    f"Adding {len(legs)} legs would exceed max positions "
                    f"({self.risk_engine.config.max_positions_per_user}); have {count}"
                ),
                "total_margin_required": total_margin,
                "free_margin": free_margin,
            }

        all_positions = await state.get_open_positions()
        new_total_oi = sum(p.size for p in all_positions) + total_size
        if new_total_oi > self.risk_engine.effective_max_total_oi:
            return {
                "ok": False,
                "reason": "oi_breach",
                "total_margin_required": total_margin,
                "free_margin": free_margin,
            }

        for asset, delta_add in delta_by_asset.items():
            current = await state.net_delta(asset)
            if abs(current + delta_add) > self.risk_engine.effective_max_portfolio_delta:
                return {
                    "ok": False,
                    "reason": "delta_breach",
                    "total_margin_required": total_margin,
                    "free_margin": free_margin,
                }

        return {
            "ok": True,
            "reason": None,
            "total_margin_required": total_margin,
            "free_margin": free_margin,
        }

    async def evaluate_open_orders(self) -> list[Any]:
        if self.risk_engine.is_halted:
            return []

        orders = await state.get_open_orders()
        limit_orders = [
            o for o in orders
            if o.order_type == "limit" or (o.order_type == "stop_limit" and o.triggered_at is not None)
        ]

        results = []
        hedge_assets: set[str] = set()

        for order in limit_orders:
            remaining = self._remaining_size(order)
            if remaining <= EPSILON:
                continue

            live = await self._get_live_quote(order.asset, order.strike, order.option_type)
            if not live:
                continue

            effective = await self._get_effective_price(order.asset, order.is_long, remaining, live["quote"])
            if not effective["hedge_estimate"]["available"] or order.limit_price is None:
                continue
            if not effective["marketable_against_limit"](order.limit_price):
                continue

            quote_size = live["quote"].ask_size if order.is_long else live["quote"].bid_size
            fill_size = min(remaining, quote_size)
            if fill_size <= EPSILON:
                continue

            try:
                updated = await self._settle_fill(order.id, order, {
                    "spot": live["spot"], "vol": live["vol"], "quote": live["quote"],
                    "execution_price": effective["execution_price"](),
                    "fill_size": fill_size,
                    "hedge_cost_total": effective["hedge_estimate"]["total_cost"] * (fill_size / remaining),
                    "keep_order_open": fill_size + EPSILON < remaining,
                })
                results.append(updated)
                hedge_assets.add(order.asset)
            except TradeError as e:
                results.append(await self._reject_order(order.id, e.detail))
            except Exception:
                raise

        for asset in hedge_assets:
            if self.hedge_engine:
                await self.hedge_engine.check_and_rebalance(asset)

        return results

    async def evaluate_stop_orders(self) -> list[Any]:
        if self.risk_engine.is_halted:
            return []

        orders = await state.get_open_orders()
        stop_orders = [
            o for o in orders
            if o.order_type in ("stop", "stop_limit") and o.status == state.OptionsOrderStatus.CREATED
        ]

        results = []
        hedge_assets: set[str] = set()

        for order in stop_orders:
            if order.stop_price is None:
                continue
            remaining = self._remaining_size(order)
            if remaining <= EPSILON:
                continue

            live = await self._get_live_quote(order.asset, order.strike, order.option_type)
            if not live:
                continue

            trigger_mark = live["quote"].mid
            triggered = trigger_mark >= order.stop_price if order.is_long else trigger_mark <= order.stop_price
            if not triggered:
                continue

            # Stop market: fill immediately at market — through the same
            # hedge-availability gate as every other fill path. Without
            # this, a stop cascade during a vol spike fills hedge-less,
            # leaving the protocol with unhedgeable delta.
            if order.order_type == "stop":
                effective = await self._get_effective_price(
                    order.asset, order.is_long, remaining, live["quote"],
                )
                if not effective["hedge_estimate"]["available"]:
                    results.append(
                        await self._reject_order(order.id, "Hedge unavailable")
                    )
                    continue
                try:
                    updated = await self._settle_fill(order.id, order, {
                        "spot": live["spot"], "vol": live["vol"], "quote": live["quote"],
                        "execution_price": effective["execution_price"](),
                        "fill_size": remaining,
                        "hedge_cost_total": effective["hedge_estimate"]["total_cost"],
                        "final_status": state.OptionsOrderStatus.FILLED,
                    })
                    await state.update_order(order.id, {"triggered_at": _utc_now_naive()})
                    results.append(updated)
                    hedge_assets.add(order.asset)
                except TradeError as e:
                    results.append(await self._reject_order(order.id, e.detail))
                except Exception:
                    raise
                continue

            # Stop-limit: trigger, then evaluate as limit
            triggered_order = await state.update_order(order.id, {
                "status": state.OptionsOrderStatus.OPEN,
                "triggered_at": _utc_now_naive(),
            })
            results.append(triggered_order)

            effective = await self._get_effective_price(order.asset, order.is_long, remaining, live["quote"])
            if not effective["hedge_estimate"]["available"] or order.limit_price is None:
                continue
            if not effective["marketable_against_limit"](order.limit_price):
                continue

            quote_size = live["quote"].ask_size if order.is_long else live["quote"].bid_size
            fill_size = min(remaining, quote_size)
            if fill_size <= EPSILON:
                continue

            try:
                updated = await self._settle_fill(order.id, order, {
                    "spot": live["spot"], "vol": live["vol"], "quote": live["quote"],
                    "execution_price": effective["execution_price"](),
                    "fill_size": fill_size,
                    "hedge_cost_total": effective["hedge_estimate"]["total_cost"] * (fill_size / remaining),
                    "keep_order_open": fill_size + EPSILON < remaining,
                })
                results.append(updated)
                hedge_assets.add(order.asset)
            except TradeError as e:
                results.append(await self._reject_order(order.id, e.detail))
            except Exception:
                raise

        for asset in hedge_assets:
            if self.hedge_engine:
                await self.hedge_engine.check_and_rebalance(asset)

        return results

    async def expire_orders(self) -> list[Any]:
        expired = await state.get_expired_orders()
        results = []
        for order in expired:
            results.append(await state.update_order(order.id, {
                "status": state.OptionsOrderStatus.EXPIRED,
                "margin_reserved": 0,
                "last_error": "Order expired",
            }))
        return results

    async def cancel_order(self, id: str) -> Any:
        order = await state.get_order(id)
        if not order:
            raise TradeError("Order not found", "order_not_found", 404)
        if order.status in (
            state.OptionsOrderStatus.CANCELLED,
            state.OptionsOrderStatus.FILLED,
            state.OptionsOrderStatus.EXPIRED,
            state.OptionsOrderStatus.REJECTED,
        ):
            return order
        return await state.cancel_order(id, "Cancelled by user")

    async def cancel_all_for_user(self, user: str) -> list[Any]:
        orders = await state.get_open_orders(user=user)
        cancelled = []
        for order in orders:
            cancelled.append(await state.cancel_order(order.id, "Cancelled during liquidation"))
        return cancelled
