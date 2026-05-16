"""Cross-position queries and mutations.

Operations that read or write the *population* of open positions across
all accounts: funding settlement, hedge order recording, net portfolio
greeks per asset, total margin locked, OI/volume aggregations, and
strike-level inventory queries.

This module is read-heavy. The only writer is `settle_funding_atomic`
(which writes `funding_events`) and `add_hedge_order` (which writes
`hedge_orders`); both are append-only.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import case, func, select, update

from db.models import FundingEvent, HedgeOrder, OptionPosition

from ._enums import PositionStatus
from ._session import StaleStateError, _get_session

__all__ = [
    "settle_funding_atomic",
    "get_funding_history",
    "add_hedge_order",
    "net_delta",
    "net_gamma",
    "net_vega",
    "net_inventory_at_strike",
    "total_margin_locked",
    "position_count",
    "users_with_open_positions",
    "get_open_position_assets",
    "get_oi_by_strike",
    "get_volume_24h_by_strike",
]


# Note: `_signed_greek_sum` is private (leading underscore), used only
# by net_delta/net_gamma/net_vega within this module. NOT in __all__.


# ── Funding events ──

async def settle_funding_atomic(
    *,
    position_id: str,
    expected_version: int,
    position_update: dict[str, Any],
    event_data: dict[str, Any],
) -> str:
    """Atomically apply funding update + event log in a single transaction.

    Position version-checked update + funding event insert. Rolls back if
    either fails. Returns the new event's id.
    """
    async with await _get_session() as session:
        async with session.begin():
            result = await session.execute(
                update(OptionPosition)
                .where(
                    OptionPosition.id == position_id,
                    OptionPosition.version == expected_version,
                    OptionPosition.status == PositionStatus.OPEN,
                )
                .values(**position_update, version=OptionPosition.version + 1)
            )
            if result.rowcount == 0:
                raise StaleStateError("OptionPosition", position_id)

            event = FundingEvent(**event_data)
            session.add(event)
        await session.refresh(event)
        return event.id


async def get_funding_history(position_id: str | None = None) -> list[FundingEvent]:
    async with await _get_session() as session:
        stmt = select(FundingEvent).order_by(FundingEvent.settled_at.desc())
        if position_id:
            stmt = stmt.where(FundingEvent.position_id == position_id)
        result = await session.execute(stmt)
        return list(result.scalars().all())


# ── Hedge orders ──

async def add_hedge_order(data: dict[str, Any]) -> HedgeOrder:
    async with await _get_session() as session:
        order = HedgeOrder(**data)
        session.add(order)
        await session.commit()
        await session.refresh(order)
        return order


# ── Aggregate queries ──

def _signed_greek_sum(greek_col):
    """Build a SQL expression for Σ (sign × greek × size) over open positions
    on the asset. Sign comes from is_long via a CASE WHEN — keeps the sum
    in SQL instead of hydrating every position into Python."""
    sign = case((OptionPosition.is_long.is_(True), 1.0), else_=-1.0)
    return func.coalesce(func.sum(sign * greek_col * OptionPosition.size), 0.0)


async def net_delta(asset: str) -> float:
    async with await _get_session() as session:
        result = await session.execute(
            select(_signed_greek_sum(OptionPosition.delta))
            .where(
                OptionPosition.status == PositionStatus.OPEN,
                OptionPosition.asset == asset,
            )
        )
        return float(result.scalar() or 0.0)


async def net_gamma(asset: str) -> float:
    async with await _get_session() as session:
        result = await session.execute(
            select(_signed_greek_sum(OptionPosition.gamma))
            .where(
                OptionPosition.status == PositionStatus.OPEN,
                OptionPosition.asset == asset,
            )
        )
        return float(result.scalar() or 0.0)


async def net_vega(asset: str) -> float:
    async with await _get_session() as session:
        result = await session.execute(
            select(_signed_greek_sum(OptionPosition.vega))
            .where(
                OptionPosition.status == PositionStatus.OPEN,
                OptionPosition.asset == asset,
            )
        )
        return float(result.scalar() or 0.0)


async def net_inventory_at_strike(
    asset: str, strike: float, option_type: str,
) -> float:
    """Protocol's net signed inventory at one (asset, strike, option_type).

    Convention: protocol is the counterparty, so a user's long is the
    protocol's short. Returns:
      positive → users are net short → protocol is net long
      negative → users are net long  → protocol is net short

    Used by quote_engine to widen spreads when the protocol accumulates
    one-sided exposure. Re-read fresh after every open/close so the
    computation is self-healing across process restarts.
    """
    async with await _get_session() as session:
        # Sign convention: user-long → protocol-short → -1; user-short → protocol-long → +1
        sign = case((OptionPosition.is_long.is_(True), -1.0), else_=1.0)
        stmt = select(
            func.coalesce(func.sum(sign * OptionPosition.size), 0.0)
        ).where(
            OptionPosition.status == PositionStatus.OPEN,
            OptionPosition.asset == asset,
            OptionPosition.strike == strike,
            OptionPosition.option_type == option_type,
        )
        result = await session.execute(stmt)
        return float(result.scalar() or 0.0)


async def total_margin_locked(user: str | None = None) -> float:
    async with await _get_session() as session:
        stmt = select(
            func.coalesce(func.sum(OptionPosition.margin_locked), 0.0)
        ).where(OptionPosition.status == PositionStatus.OPEN)
        if user:
            stmt = stmt.where(OptionPosition.user == user)
        result = await session.execute(stmt)
        return float(result.scalar() or 0.0)


async def position_count(user: str | None = None) -> int:
    async with await _get_session() as session:
        stmt = select(func.count()).select_from(OptionPosition).where(
            OptionPosition.status == PositionStatus.OPEN,
        )
        if user:
            stmt = stmt.where(OptionPosition.user == user)
        result = await session.execute(stmt)
        return result.scalar() or 0


async def users_with_open_positions() -> list[str]:
    async with await _get_session() as session:
        stmt = (
            select(OptionPosition.user)
            .where(OptionPosition.status == PositionStatus.OPEN)
            .distinct()
        )
        result = await session.execute(stmt)
        return sorted(result.scalars().all())


async def get_open_position_assets() -> list[str]:
    async with await _get_session() as session:
        stmt = (
            select(OptionPosition.asset)
            .where(OptionPosition.status == PositionStatus.OPEN)
            .distinct()
        )
        result = await session.execute(stmt)
        return sorted(result.scalars().all())


async def get_oi_by_strike(asset: str) -> dict[str, float]:
    async with await _get_session() as session:
        stmt = (
            select(
                OptionPosition.strike,
                OptionPosition.option_type,
                func.sum(OptionPosition.size),
            )
            .where(OptionPosition.status == PositionStatus.OPEN, OptionPosition.asset == asset)
            .group_by(OptionPosition.strike, OptionPosition.option_type)
        )
        result = await session.execute(stmt)
        return {
            f"{row[0]}:{row[1]}": float(row[2] or 0)
            for row in result.all()
        }


async def get_volume_24h_by_strike(asset: str) -> dict[str, float]:
    since_dt = datetime.utcnow() - timedelta(hours=24)
    volumes: dict[str, float] = {}

    async with await _get_session() as session:
        # Opens in last 24h
        stmt = (
            select(
                OptionPosition.strike,
                OptionPosition.option_type,
                func.sum(OptionPosition.size),
            )
            .where(OptionPosition.asset == asset, OptionPosition.opened_at >= since_dt)
            .group_by(OptionPosition.strike, OptionPosition.option_type)
        )
        for row in (await session.execute(stmt)).all():
            key = f"{row[0]}:{row[1]}"
            volumes[key] = volumes.get(key, 0) + float(row[2] or 0)

        # Closes in last 24h
        stmt = (
            select(
                OptionPosition.strike,
                OptionPosition.option_type,
                func.sum(OptionPosition.size),
            )
            .where(
                OptionPosition.asset == asset,
                OptionPosition.status.in_([PositionStatus.CLOSED, PositionStatus.LIQUIDATED]),
                OptionPosition.closed_at >= since_dt,
            )
            .group_by(OptionPosition.strike, OptionPosition.option_type)
        )
        for row in (await session.execute(stmt)).all():
            key = f"{row[0]}:{row[1]}"
            volumes[key] = volumes.get(key, 0) + float(row[2] or 0)

    return volumes
