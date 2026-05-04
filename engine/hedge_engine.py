"""
Hedge engine -- delta aggregation -> Pacifica perp orders.

The critical loop:
  1. Aggregate net delta across all open option positions
  2. Compare to current Pacifica perp exposure
  3. If |deficit| > threshold -> fire hedge order
  4. TWAP for large rebalances (split into smaller orders)

All hedge orders include builder_code for protocol revenue.

Ported from backend/src/engine/hedge-engine.ts.
All state access uses async engine.state module functions.
"""

from __future__ import annotations

import asyncio
import logging
import math
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Callable

import engine.state as state
from exchange.client import PacificaClient
from exchange.types import OrderSide

if TYPE_CHECKING:
    from engine.risk_engine import RiskEngine

logger = logging.getLogger(__name__)

PACIFICA_TAKER_FEE_RATE = 0.0005


@dataclass
class HedgeConfig:
    """Hedge engine configuration."""

    # minimum delta deficit to trigger a hedge (in base asset units)
    threshold: float = 0.005  # 0.005 BTC

    # minimum hedge deficit in USD notional before rebalancing
    threshold_usd: float = 250.0

    # absolute floor in base units when gamma tightening is active
    min_threshold: float = 0.0005

    # max single hedge order size (TWAP splits above this)
    max_order_size: float = 1.0  # 1 BTC

    # slippage tolerance for market orders
    slippage_pct: str = "0.5"  # 0.5%

    # minimum interval between hedge orders (prevent spam)
    min_interval_seconds: float = 2.0

    # prefer ALO limit orders for maker fee? (slower but cheaper)
    prefer_limit: bool = False

    # how far from mid to place limit orders (in ticks)
    limit_offset_bps: float = 5.0  # 5 bps from mid

    # spot move assumption used to tighten delta hedges for high gamma books
    gamma_scalp_spot_move_pct: float = 0.01


class HedgeEngine:
    """
    Maintains delta-neutral exposure by hedging via Pacifica perps.

    The protocol's option book generates net delta. The hedge engine
    offsets that delta with perp positions on Pacifica. Revenue comes
    from the spread between option bid/ask, not from directional exposure.
    """

    def __init__(
        self,
        client: PacificaClient,
        config: HedgeConfig | None = None,
        get_spot_price: Callable[[str], float | None] | None = None,
        get_lot_size: Callable[[str], float | None] | None = None,
        get_min_order_notional_usd: Callable[[str], float | None] | None = None,
        risk_engine: "RiskEngine | None" = None,
    ):
        self.client = client
        self.config = config or HedgeConfig()
        self._last_hedge_ts: dict[str, float] = {}  # symbol -> timestamp
        self._get_spot_price = get_spot_price
        self._get_lot_size = get_lot_size
        self._get_min_order_notional_usd = get_min_order_notional_usd
        # Optional: when provided, every hedge order outcome is reported so
        # the risk engine can arm a circuit-breaker halt after repeated
        # failures. Threshold/cooldown live in RiskConfig.
        self._risk_engine = risk_engine
        # Per-symbol asyncio.Lock around the perp-position read-modify-write
        # in check_and_rebalance and unwind_hedge. Without this, a tick that
        # yields on `await client.create_market_order` can race with an
        # unwind triggered by a position close on the same symbol — both
        # read the same `current_hedge`, both submit orders, the second
        # write loses the first's update. Locking serializes per-symbol
        # only, so BTC and ETH hedging stay parallel.
        self._symbol_locks: dict[str, asyncio.Lock] = {}

    def _lock_for(self, symbol: str) -> asyncio.Lock:
        """Lazy-create the lock for a symbol on first access."""
        lock = self._symbol_locks.get(symbol)
        if lock is None:
            lock = asyncio.Lock()
            self._symbol_locks[symbol] = lock
        return lock

    def _report(self, symbol: str, *, success: bool) -> None:
        if self._risk_engine is None:
            return
        self._risk_engine.report_hedge_outcome(symbol, success=success)

    def _snap_to_lot(self, symbol: str, size: float) -> float:
        """Floor size to the exchange's lot_size. No-op when lot info is missing."""
        if self._get_lot_size is None:
            return size
        lot = self._get_lot_size(symbol)
        if not lot or lot <= 0:
            return size
        return math.floor(size / lot) * lot

    def _below_min_notional(self, symbol: str, size: float, spot: float | None) -> bool:
        """True if size * spot is below the exchange's min_order_size (USD)."""
        if self._get_min_order_notional_usd is None or spot is None or spot <= 0:
            return False
        min_notional = self._get_min_order_notional_usd(symbol)
        if not min_notional:
            return False
        return size * spot < min_notional

    def _get_dynamic_threshold(self, spot: float | None, net_gamma: float) -> float:
        safe_spot = spot if spot is not None and spot > 0 else None
        base_threshold = (
            max(self.config.threshold, self.config.threshold_usd / safe_spot)
            if safe_spot is not None
            else self.config.threshold
        )

        if not safe_spot or abs(net_gamma) <= 1e-12:
            return base_threshold

        # Delta drift is approximately gamma * dS. Larger gamma means we should
        # rebalance on a tighter delta band for the same assumed spot move.
        gamma_shock_delta = abs(net_gamma) * safe_spot * self.config.gamma_scalp_spot_move_pct
        tightening_factor = 1 + gamma_shock_delta / max(base_threshold, 1e-12)
        return max(self.config.min_threshold, base_threshold / tightening_factor)

    def _estimate_average_fill(
        self, levels: list[Any], amount: float,
    ) -> dict[str, float]:
        if amount <= 0 or not levels:
            return {"best_price": 0, "avg_price": 0, "filled_amount": 0, "unfilled_amount": amount}

        remaining = amount
        notional = 0.0
        filled_amount = 0.0

        for level in levels:
            if remaining <= 1e-12:
                break
            take = min(remaining, max(level.size, 0))
            if take <= 0:
                continue
            notional += take * level.price
            filled_amount += take
            remaining -= take

        if filled_amount <= 1e-12:
            return {
                "best_price": levels[0].price if levels else 0,
                "avg_price": 0,
                "filled_amount": 0,
                "unfilled_amount": amount,
            }

        return {
            "best_price": levels[0].price if levels else 0,
            "avg_price": notional / filled_amount,
            "filled_amount": filled_amount,
            "unfilled_amount": max(0, remaining),
        }

    async def estimate_hedge_cost(self, symbol: str, delta_amount: float) -> dict[str, Any]:
        size = abs(delta_amount)
        if size <= 1e-12:
            return {
                "available": True,
                "side": OrderSide.BID if delta_amount >= 0 else OrderSide.ASK,
                "size": 0,
                "best_price": 0,
                "avg_price": 0,
                "slippage_cost": 0,
                "fee_cost": 0,
                "total_cost": 0,
            }

        try:
            book = await self.client.get_orderbook(symbol)
            side = OrderSide.BID if delta_amount >= 0 else OrderSide.ASK
            levels = book.asks if side == OrderSide.BID else book.bids
            estimate = self._estimate_average_fill(levels, size)
            if estimate["filled_amount"] <= 1e-12 or estimate["unfilled_amount"] > 1e-9:
                return {
                    "available": False,
                    "side": side,
                    "size": size,
                    "best_price": estimate["best_price"],
                    "avg_price": estimate["avg_price"],
                    "slippage_cost": 0,
                    "fee_cost": 0,
                    "total_cost": 0,
                }

            slippage_cost = max(0, abs(estimate["avg_price"] - estimate["best_price"]) * estimate["filled_amount"])
            fee_cost = estimate["avg_price"] * estimate["filled_amount"] * PACIFICA_TAKER_FEE_RATE
            return {
                "available": True,
                "side": side,
                "size": size,
                "best_price": estimate["best_price"],
                "avg_price": estimate["avg_price"],
                "slippage_cost": slippage_cost,
                "fee_cost": fee_cost,
                "total_cost": slippage_cost + fee_cost,
            }
        except Exception as e:
            logger.warning("Failed to estimate hedge cost for %s: %s", symbol, e)
            return {
                "available": False,
                "side": OrderSide.BID if delta_amount >= 0 else OrderSide.ASK,
                "size": size,
                "best_price": 0,
                "avg_price": 0,
                "slippage_cost": 0,
                "fee_cost": 0,
                "total_cost": 0,
            }

    async def check_and_rebalance(self, symbol: str = "BTC") -> Any | None:
        """Core hedge loop. Call this on every price tick.

        Serializes per-symbol via self._lock_for(symbol) to prevent the
        perp-position read-modify-write race with concurrent unwind_hedge
        calls (both functions read state.get_perp_position, await an order
        fill, then write state.update_perp_position — without the lock
        the second writer overwrites the first).

        Returns the hedge order if one was placed, None if no action needed.
        """
        async with self._lock_for(symbol):
            return await self._check_and_rebalance_locked(symbol)

    async def _check_and_rebalance_locked(self, symbol: str) -> Any | None:
        """Body of check_and_rebalance — caller MUST hold _lock_for(symbol).

        Reads state.get_perp_position and writes state.update_perp_position
        across an `await` on the exchange order, so the locked context is
        load-bearing for correctness, not just for rate-limiting.
        """
        now = time.time()
        last = self._last_hedge_ts.get(symbol, 0.0)
        if now - last < self.config.min_interval_seconds:
            return None

        # 1. target delta = net option delta (what we SHOULD be hedging)
        target_delta = await state.net_delta(symbol)
        net_gamma = await state.net_gamma(symbol)
        spot = self._get_spot_price(symbol) if self._get_spot_price else None

        # 2. current hedge = Pacifica perp position (what we HAVE)
        current_hedge = state.get_perp_position(symbol)

        # 3. deficit = target - current
        deficit = target_delta - current_hedge
        threshold = self._get_dynamic_threshold(spot, net_gamma)

        # 4. check threshold
        if abs(deficit) < threshold:
            return None

        logger.info(
            "Hedge rebalance: %s target_d=%.6f current=%.6f deficit=%.6f G=%.8f threshold=%.6f",
            symbol, target_delta, current_hedge, deficit, net_gamma, threshold,
        )

        # 5. cap order size (TWAP: only hedge up to max_order_size per tick)
        order_size = min(abs(deficit), self.config.max_order_size)
        side = OrderSide.BID if deficit > 0 else OrderSide.ASK

        # 5a. snap to exchange lot_size and skip if below min notional
        snapped = self._snap_to_lot(symbol, order_size)
        if snapped <= 0:
            return None
        if self._below_min_notional(symbol, snapped, spot):
            logger.debug(
                "Hedge skipped: %s %.8f ≈ $%.2f below min notional",
                symbol, snapped, snapped * (spot or 0),
            )
            return None
        order_size = snapped

        # 6. execute
        try:
            result = await self.client.create_market_order(
                symbol=symbol,
                amount=f"{order_size:.6f}",
                side=side,
                slippage_percent=self.config.slippage_pct,
                reduce_only=False,
            )

            # Bug #7 fix: verify fill -- no assumptions
            # Pacifica returns `filled` as a string (e.g. "0.005000")
            raw_filled = result.get("filled", "0")
            try:
                filled_amount = float(str(raw_filled))
            except (ValueError, TypeError):
                filled_amount = 0.0

            if filled_amount <= 0:
                logger.error("Hedge order not filled: %s", result)
                await state.add_hedge_order({
                    "symbol": symbol,
                    "side": side.value if hasattr(side, "value") else side,
                    "amount": order_size,
                    "order_type": "market",
                    "status": "failed",
                    "pacifica_order_id": str(result.get("order_id")) if result.get("order_id") is not None else None,
                })
                self._report(symbol, success=False)
                return None

            hedge_order = await state.add_hedge_order({
                "symbol": symbol,
                "side": side.value if hasattr(side, "value") else side,
                "amount": filled_amount,
                "order_type": "market",
                "status": "filled",
                "price": float(str(result["price"])) if result.get("price") is not None else None,
                "pacifica_order_id": str(result.get("order_id")) if result.get("order_id") is not None else None,
            })

            signed_delta = filled_amount if side == OrderSide.BID else -filled_amount
            state.update_perp_position(symbol, current_hedge + signed_delta)
            self._last_hedge_ts[symbol] = now
            self._report(symbol, success=True)

            logger.info(
                "Hedge filled: %s %.6f %s -> perp position now %.6f",
                side.value if hasattr(side, "value") else side,
                filled_amount,
                symbol,
                current_hedge + signed_delta,
            )

            # Bug G fix: reconcile with exchange to catch drift (log but don't throw)
            try:
                await self.sync_perp_position(symbol)
            except Exception as e:
                logger.error("Hedge sync failed after fill (will retry next cycle): %s", e)

            return hedge_order

        except Exception as e:
            logger.error("Hedge order failed: %s", e)
            self._report(symbol, success=False)
            return await state.add_hedge_order({
                "symbol": symbol,
                "side": side.value if hasattr(side, "value") else side,
                "amount": order_size,
                "order_type": "market",
                "status": "failed",
            })

    async def unwind_hedge(self, symbol: str, size: float) -> Any | None:
        """Unwind a specific amount of hedge when an option position closes.

        Serializes per-symbol via self._lock_for(symbol). Without the lock,
        a concurrent check_and_rebalance can produce a lost-update on
        state.update_perp_position (see check_and_rebalance docstring).

        size > 0 -> close long perp (sell)
        size < 0 -> close short perp (buy)
        """
        if abs(size) < 1e-10:
            return None
        async with self._lock_for(symbol):
            return await self._unwind_hedge_locked(symbol, size)

    async def _unwind_hedge_locked(self, symbol: str, size: float) -> Any | None:
        """Body of unwind_hedge — caller MUST hold _lock_for(symbol)."""

        side = OrderSide.ASK if size > 0 else OrderSide.BID
        order_size = self._snap_to_lot(symbol, abs(size))
        if order_size <= 0:
            return None

        try:
            result = await self.client.create_market_order(
                symbol=symbol,
                amount=f"{order_size:.6f}",
                side=side,
                slippage_percent=self.config.slippage_pct,
                reduce_only=True,
            )

            # Bug #7 fix: verify fill
            raw_filled = result.get("filled", "0")
            try:
                filled_amount = float(str(raw_filled))
            except (ValueError, TypeError):
                filled_amount = 0.0

            if filled_amount <= 0:
                logger.error("Hedge unwind not filled: %s", result)
                await state.add_hedge_order({
                    "symbol": symbol,
                    "side": side.value if hasattr(side, "value") else side,
                    "amount": order_size,
                    "order_type": "market",
                    "status": "failed",
                    "pacifica_order_id": str(result.get("order_id")) if result.get("order_id") is not None else None,
                })
                self._report(symbol, success=False)
                try:
                    await self.sync_perp_position(symbol)
                except Exception:
                    pass
                return None

            current = state.get_perp_position(symbol)
            delta = -filled_amount if size > 0 else filled_amount
            state.update_perp_position(symbol, current + delta)

            hedge_order = await state.add_hedge_order({
                "symbol": symbol,
                "side": side.value if hasattr(side, "value") else side,
                "amount": filled_amount,
                "order_type": "market",
                "status": "filled",
                "pacifica_order_id": str(result.get("order_id")) if result.get("order_id") is not None else None,
            })
            self._report(symbol, success=True)

            logger.info(
                "Hedge unwound: %s %.6f %s",
                side.value if hasattr(side, "value") else side,
                filled_amount,
                symbol,
            )
            try:
                await self.sync_perp_position(symbol)
            except Exception as e:
                logger.error("Unwind sync failed (will retry next cycle): %s", e)

            return hedge_order

        except Exception as e:
            logger.error("Hedge unwind failed: %s", e)
            self._report(symbol, success=False)
            try:
                await self.sync_perp_position(symbol)
            except Exception:
                pass
            return None

    async def sync_perp_position(self, symbol: str) -> None:
        """
        Sync hedge state from Pacifica (in case of drift).
        Call periodically or on reconnect.
        """
        try:
            positions = await self.client.get_positions()
            for pos in positions:
                if pos.symbol == symbol:
                    size = float(pos.size)
                    if pos.side == "short" or (hasattr(pos.side, "value") and pos.side.value == "short"):
                        size = -size
                    state.update_perp_position(symbol, size)
                    logger.info("Synced perp position: %s = %.6f", symbol, size)
                    return
            # no position found
            state.update_perp_position(symbol, 0.0)
        except Exception as e:
            logger.error("Failed to sync perp position: %s", e)

    async def get_hedge_status(self, symbol: str = "BTC") -> dict[str, Any]:
        """Current hedge status for monitoring."""
        target = await state.net_delta(symbol)
        net_gamma = await state.net_gamma(symbol)
        current = state.get_perp_position(symbol)
        deficit = target - current
        spot = self._get_spot_price(symbol) if self._get_spot_price else None
        threshold = self._get_dynamic_threshold(spot, net_gamma)
        gamma_shock_delta = (
            abs(net_gamma) * spot * self.config.gamma_scalp_spot_move_pct
            if spot is not None and spot > 0
            else 0.0
        )
        return {
            "symbol": symbol,
            "target_delta": round(target, 6),
            "net_gamma": round(net_gamma, 8),
            "current_hedge": round(current, 6),
            "deficit": round(deficit, 6),
            "is_balanced": abs(deficit) < threshold,
            "threshold": round(threshold, 6),
            "gamma_shock_delta": round(gamma_shock_delta, 6),
        }
