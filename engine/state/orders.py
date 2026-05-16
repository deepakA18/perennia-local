"""Order CRUD and fill recording.

Orders flow: created → open → partially_filled → filled / cancelled /
expired / rejected. `record_fill_and_update_order_atomic` is the only
writer that transitions an order through a partial/full fill; it locks
both the order row and the fill row in one transaction.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import func, select, update

from db.models import OptionsOrder, OrderFill

from ._enums import OptionsOrderStatus
from ._session import _get_session

__all__ = [
    "create_order",
    "get_order",
    "get_orders",
    "get_open_orders",
    "update_order",
    "cancel_order",
    "record_fill_and_update_order_atomic",
    "get_expired_orders",
    "total_order_margin_reserved",
]


async def create_order(data: dict[str, Any]) -> OptionsOrder:
    # Lazy import: engine.state.accounts imports total_order_margin_reserved
    # from this module at top level, so a top-level `from .accounts import
    # ensure_account` would create a circular import. Function-scope import
    # defers resolution until call time.
    from .accounts import ensure_account

    await ensure_account(data["user"])
    async with await _get_session() as session:
        order = OptionsOrder(**data)
        session.add(order)
        await session.commit()
        await session.refresh(order)
        return order


async def get_order(id: str) -> OptionsOrder | None:
    async with await _get_session() as session:
        return await session.get(OptionsOrder, id)


async def get_orders(
    user: str | None = None,
    status: str | list[str] | None = None,
    asset: str | None = None,
    limit: int | None = None,
) -> list[OptionsOrder]:
    async with await _get_session() as session:
        stmt = select(OptionsOrder)
        if user:
            stmt = stmt.where(OptionsOrder.user == user)
        if isinstance(status, list):
            stmt = stmt.where(OptionsOrder.status.in_(status))
        elif status:
            stmt = stmt.where(OptionsOrder.status == status)
        if asset:
            stmt = stmt.where(OptionsOrder.asset == asset)
        stmt = stmt.order_by(OptionsOrder.created_at.desc())
        if limit:
            stmt = stmt.limit(limit)
        result = await session.execute(stmt)
        return list(result.scalars().all())


async def get_open_orders(
    user: str | None = None, asset: str | None = None,
) -> list[OptionsOrder]:
    return await get_orders(
        user=user, asset=asset,
        status=[OptionsOrderStatus.CREATED, OptionsOrderStatus.OPEN, OptionsOrderStatus.PARTIALLY_FILLED],
    )


async def update_order(id: str, data: dict[str, Any]) -> OptionsOrder:
    async with await _get_session() as session:
        order = await session.get(OptionsOrder, id)
        if not order:
            raise ValueError(f"Order {id} not found")
        for key, value in data.items():
            setattr(order, key, value)
        await session.commit()
        await session.refresh(order)
        return order


async def cancel_order(id: str, reason: str | None = None) -> OptionsOrder:
    return await update_order(id, {
        "status": OptionsOrderStatus.CANCELLED,
        "margin_reserved": 0,
        "last_error": reason,
    })


async def record_fill_and_update_order_atomic(
    *,
    fill_data: dict[str, Any],
    order_id: str,
    order_update: dict[str, Any],
) -> OptionsOrder:
    """Atomic insert OrderFill + update OptionsOrder in one transaction.

    Closes one of the failure boundaries inside OrderEngine._settle_fill.
    Previously the fill insert and order status update were two separate
    commits; if the second failed after the first, an OrderFill row could
    exist for an order whose status hadn't been advanced (or vice versa).

    The remaining gap is between options_book.open_position (which has its
    own atomic Position+cash transaction) and this function. That gap is
    rarer and recoverable manually via the OrderFill / Position pairing —
    closing it would require coordinating sessions across layers.

    Returns the updated OptionsOrder. Raises ValueError if the order_id
    doesn't exist (matches update_order's contract).
    """
    async with await _get_session() as session:
        async with session.begin():
            session.add(OrderFill(**fill_data))
            result = await session.execute(
                update(OptionsOrder)
                .where(OptionsOrder.id == order_id)
                .values(**order_update)
            )
            if result.rowcount == 0:
                raise ValueError(f"Order {order_id} not found")
        order_row = (
            await session.execute(
                select(OptionsOrder).where(OptionsOrder.id == order_id)
            )
        ).scalar_one()
        return order_row


async def get_expired_orders(now: datetime | None = None) -> list[OptionsOrder]:
    now = now or datetime.utcnow()
    async with await _get_session() as session:
        stmt = (
            select(OptionsOrder)
            .where(
                OptionsOrder.status.in_([
                    OptionsOrderStatus.CREATED,
                    OptionsOrderStatus.OPEN,
                    OptionsOrderStatus.PARTIALLY_FILLED,
                ]),
                OptionsOrder.expires_at <= now,
            )
            .order_by(OptionsOrder.created_at.asc())
        )
        result = await session.execute(stmt)
        return list(result.scalars().all())


async def total_order_margin_reserved(user: str | None = None) -> float:
    async with await _get_session() as session:
        stmt = select(func.coalesce(func.sum(OptionsOrder.margin_reserved), 0)).where(
            OptionsOrder.status.in_([
                OptionsOrderStatus.CREATED,
                OptionsOrderStatus.OPEN,
                OptionsOrderStatus.PARTIALLY_FILLED,
            ])
        )
        if user:
            stmt = stmt.where(OptionsOrder.user == user)
        result = await session.execute(stmt)
        return float(result.scalar() or 0)
