"""
Funding engine -- hourly funding settlement aligned with Pacifica's cycle.

Every hour:
  1. Compute mark TWAP over the past hour (sampled every 5s)
  2. Compute payoff = max(S-K, 0) for calls, max(K-S, 0) for puts
  3. funding_rate = (mark_twap - payoff) / 24
  4. Debit longs, credit shorts
  5. Record FundingEvent

Ported from backend/src/engine/funding-engine.ts.
All state access uses async engine.state module functions.
"""

from __future__ import annotations

import logging
import time
from datetime import datetime, timezone
from typing import Any

import engine.state as state
from core.everlasting import everlasting_price
from core.types import (
    DEFAULT_FUNDING_PERIOD,
    DEFAULT_RISK_FREE_RATE,
    FUNDING_PERIODS_PER_DAY,
    OptionType,
)
from engine.state import StaleStateError

logger = logging.getLogger(__name__)


class FundingEngine:
    """Hourly funding settlement for everlasting options."""

    def __init__(
        self,
        r: float = DEFAULT_RISK_FREE_RATE,
        f: float = DEFAULT_FUNDING_PERIOD,
        mark_stale_after_seconds: float = 60.0,
    ):
        self.r = r
        self.f = f
        self.mark_stale_after_seconds = mark_stale_after_seconds
        self._last_settlement_ts: float = 0.0

    async def record_mark(
        self,
        position_id: str,
        asset: str,
        strike: float,
        option_type: str,
        spot: float,
        vol: float,
    ) -> None:
        """Record a mark price sample for TWAP accumulation."""
        try:
            mark = everlasting_price(
                S=spot,
                K=strike,
                sigma=vol,
                r=self.r,
                f=self.f,
                option_type=OptionType(option_type),
            )
            key = f"{position_id}:{strike}:{option_type}"
            state.record_mark_sample(key, time.time(), mark)
        except Exception as e:
            logger.warning("Failed to record mark for %s: %s", position_id, e)

    async def settle_all(
        self,
        spot_prices: dict[str, float],
    ) -> list[dict[str, Any]]:
        """Settle funding for all open positions."""
        events: list[dict[str, Any]] = []
        now = time.time()
        open_positions = await state.get_open_positions()

        for pos in open_positions:
            event = await self._settle_position(pos, spot_prices, now)
            if event:
                events.append(event)

        if not open_positions or events:
            self._last_settlement_ts = now

        if events:
            total_payment = sum(e["payment"] for e in events)
            logger.info(
                "Funding settled: %s positions, total=$%.2f",
                len(events),
                total_payment,
            )

        return events

    async def _settle_position(
        self,
        pos: Any,
        spot_prices: dict[str, float],
        now: float,
    ) -> dict[str, Any] | None:
        spot = spot_prices.get(pos.asset)
        if spot is None or spot <= 0:
            return None

        key = f"{pos.id}:{pos.strike}:{pos.option_type}"
        samples = state.get_mark_samples(key)
        if not samples:
            return None

        latest_ts = samples[-1][0]
        if now - latest_ts > self.mark_stale_after_seconds:
            logger.warning("Skipping funding for %s: stale mark samples", pos.id)
            return None

        mark_twap = state.get_mark_twap(key, window_seconds=3600.0)
        if mark_twap is None:
            return None

        if pos.option_type == "call":
            payoff = max(spot - pos.strike, 0.0)
        else:
            payoff = max(pos.strike - spot, 0.0)

        rate = (mark_twap - payoff) / FUNDING_PERIODS_PER_DAY

        # funding_payment: positive = user pays if long
        raw_payment = rate * pos.size
        payment = raw_payment if pos.is_long else -raw_payment

        # Bug #8 fix: re-read position to get fresh state and version
        fresh_pos = await state.get_position(pos.id)
        if not fresh_pos or fresh_pos.status != "open":
            return None  # position closed since loop started -- skip

        # Bug B fix: version-checked update + funding event in one try block
        # If the version check passes, the position was open -- event is valid
        try:
            await state.update_position_with_version(fresh_pos.id, fresh_pos.version, {
                "accumulated_funding": fresh_pos.accumulated_funding + payment,
                "last_funding_ts": datetime.now(timezone.utc),
            })

            # Event write only after successful version-checked update
            event = await state.add_funding_event({
                "position_id": pos.id,
                "asset": pos.asset,
                "strike": pos.strike,
                "option_type": pos.option_type,
                "mark_twap": round(mark_twap, 4),
                "spot_at_settlement": spot,
                "payoff": round(payoff, 4),
                "funding_rate": round(rate, 6),
                "payment": round(payment, 4),
            })
            event_id = event.id
        except StaleStateError:
            logger.warning("Funding skipped for %s: concurrent modification", pos.id)
            return None

        state.clear_mark_samples(key, before=now - 7200.0)

        return {
            "id": event_id,
            "position_id": pos.id,
            "mark_twap": mark_twap,
            "payoff": payoff,
            "funding_rate": rate,
            "payment": payment,
        }

    async def projected_funding(
        self,
        position_id: str,
        spot: float,
        vol: float,
    ) -> float:
        """Project the next funding payment for a position."""
        pos = await state.get_position(position_id)
        if not pos:
            return 0.0

        mark = everlasting_price(
            S=spot,
            K=pos.strike,
            sigma=vol,
            r=self.r,
            f=self.f,
            option_type=OptionType(pos.option_type),
        )

        payoff = (
            max(spot - pos.strike, 0.0)
            if pos.option_type == "call"
            else max(pos.strike - spot, 0.0)
        )

        rate = (mark - payoff) / FUNDING_PERIODS_PER_DAY
        raw_payment = rate * pos.size
        return raw_payment if pos.is_long else -raw_payment

    @property
    def seconds_until_next_settlement(self) -> float:
        if self._last_settlement_ts == 0:
            return 0.0
        elapsed = time.time() - self._last_settlement_ts
        return max(0.0, 3600.0 - elapsed)

    @property
    def next_settlement_ts(self) -> float:
        if self._last_settlement_ts == 0:
            return time.time()
        return self._last_settlement_ts + 3600.0
