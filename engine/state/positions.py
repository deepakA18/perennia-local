"""Position CRUD: create, read, update (version-checked), close, partial close.

All writers that mutate `option_positions` rows go through this module.
Optimistic-locking is enforced via `version` columns; see `_session.py`.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import select, update

from db.events import publish_user_change
from db.models import AccountState, OptionPosition

from ._enums import PositionStatus
from ._session import StaleStateError, _get_session

__all__ = [
    "get_position",
    "get_open_positions",
    "create_position_atomic",
    "update_position_with_version",
    "close_position_atomic_full",
    "partial_close_position_atomic",
    "get_closed_positions",
]


async def get_position(id: str) -> OptionPosition | None:
    async with await _get_session() as session:
        return await session.get(OptionPosition, id)


async def get_open_positions(
    user: str | None = None, asset: str | None = None,
) -> list[OptionPosition]:
    async with await _get_session() as session:
        stmt = select(OptionPosition).where(OptionPosition.status == PositionStatus.OPEN)
        if user:
            stmt = stmt.where(OptionPosition.user == user)
        if asset:
            stmt = stmt.where(OptionPosition.asset == asset)
        result = await session.execute(stmt)
        return list(result.scalars().all())


async def create_position_atomic(
    data: dict[str, Any],
    account_version: int,
    cash_delta: float = 0.0,
) -> OptionPosition:
    """Create position with account version check. Apply cash_delta to account
    in the same transaction (negative = debit, positive = credit).

    cash_delta defaults to 0.0 to preserve back-compat for any caller that
    doesn't yet pass it; the production caller in options_book.py will be
    updated in Task 3 to pass the correct value.
    """
    async with await _get_session() as session:
        async with session.begin():
            # Version-checked account update + cash mutation in one statement
            result = await session.execute(
                update(AccountState)
                .where(AccountState.user == data["user"], AccountState.version == account_version)
                .values(
                    cash_balance=AccountState.cash_balance + cash_delta,
                    version=AccountState.version + 1,
                )
            )
            if result.rowcount == 0:
                raise StaleStateError("AccountState", data["user"])

            pos = OptionPosition(**data)
            session.add(pos)
        await session.refresh(pos)
        await publish_user_change(
            pos.user, "position_opened",
            {"position_id": pos.id, "asset": pos.asset, "strike": pos.strike,
             "option_type": pos.option_type, "is_long": pos.is_long, "size": pos.size},
        )
        return pos


async def update_position_with_version(
    id: str, expected_version: int, data: dict[str, Any],
) -> None:
    """Version-checked position update. Throws StaleStateError on mismatch."""
    async with await _get_session() as session:
        result = await session.execute(
            update(OptionPosition)
            .where(
                OptionPosition.id == id,
                OptionPosition.version == expected_version,
                OptionPosition.status == PositionStatus.OPEN,
            )
            .values(**data, version=OptionPosition.version + 1)
        )
        await session.commit()
        if result.rowcount == 0:
            raise StaleStateError("OptionPosition", id)


# ── Atomic close operations ──

async def close_position_atomic_full(
    position_id: str,
    expected_version: int,
    user: str,
    account_version: int,
    cash_delta: float,
    total_realized_pnl: float,
    liquidated: bool,
) -> None:
    """Atomically close position and apply cash_delta in a single transaction.

    cash_delta = sign × exit_mark × size − funding_share  (the cash that hits
    the user's balance — full sale proceeds for long, full buyback cost for
    short, less funding owed).

    total_realized_pnl is the P&L number recorded on the position.realized_pnl
    column for events/UI/PnL reporting (= sign × (exit − entry) × size − funding).
    These two numbers differ by sign × entry × size, which exactly offsets the
    open-time cash debit/credit.
    """
    async with await _get_session() as session:
        async with session.begin():
            # Version-checked position close
            result = await session.execute(
                update(OptionPosition)
                .where(
                    OptionPosition.id == position_id,
                    OptionPosition.version == expected_version,
                    OptionPosition.status == PositionStatus.OPEN,
                )
                .values(
                    status=PositionStatus.LIQUIDATED if liquidated else PositionStatus.CLOSED,
                    closed_at=datetime.utcnow(),
                    realized_pnl=total_realized_pnl,
                    version=OptionPosition.version + 1,
                )
            )
            if result.rowcount == 0:
                raise StaleStateError("OptionPosition", position_id)

            # Version-checked cash credit using the new cash_delta semantic
            acc_result = await session.execute(
                update(AccountState)
                .where(AccountState.user == user, AccountState.version == account_version)
                .values(
                    cash_balance=AccountState.cash_balance + cash_delta,
                    version=AccountState.version + 1,
                )
            )
            if acc_result.rowcount == 0:
                raise StaleStateError("AccountState", user)
    await publish_user_change(
        user, "position_closed",
        {"position_id": position_id, "liquidated": liquidated,
         "realized_pnl": total_realized_pnl, "cash_delta": cash_delta},
    )


async def partial_close_position_atomic(
    position_id: str,
    expected_version: int,
    user: str,
    account_version: int,
    cash_delta: float,
    position_update: dict[str, Any],
) -> None:
    """Atomically update position and apply cash_delta for partial close.

    cash_delta semantics: sign × exit_mark × size_closed − funding_share.
    The position_update dict still records the new size, accumulated_funding,
    realized_pnl (cumulative on the position), current_spot, current_mark,
    margin_locked.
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

            acc_result = await session.execute(
                update(AccountState)
                .where(AccountState.user == user, AccountState.version == account_version)
                .values(
                    cash_balance=AccountState.cash_balance + cash_delta,
                    version=AccountState.version + 1,
                )
            )
            if acc_result.rowcount == 0:
                raise StaleStateError("AccountState", user)
    await publish_user_change(
        user, "position_partial_close",
        {"position_id": position_id, "cash_delta": cash_delta},
    )


async def get_closed_positions(
    user: str | None = None, asset: str | None = None, limit: int = 50,
) -> list[OptionPosition]:
    async with await _get_session() as session:
        stmt = (
            select(OptionPosition)
            .where(OptionPosition.status.in_([PositionStatus.CLOSED, PositionStatus.LIQUIDATED]))
            .order_by(OptionPosition.closed_at.desc())
            .limit(limit)
        )
        if user:
            stmt = stmt.where(OptionPosition.user == user)
        if asset:
            stmt = stmt.where(OptionPosition.asset == asset)
        result = await session.execute(stmt)
        return list(result.scalars().all())
