"""
Engine state management — SQLAlchemy-backed persistent state.

Port of backend/src/engine/state.ts. Uses async SQLAlchemy sessions
against the same PostgreSQL database as the TS backend.

Mark TWAP samples and perp positions still use Redis for speed.
"""

from __future__ import annotations

import time
from datetime import datetime, timedelta
from enum import Enum
from typing import Any

from sqlalchemy import case, func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from db.models import (
    AccountEvent,
    AccountState,
    FundingEvent,
    HedgeOrder,
    InsuranceDraw,
    InsuranceFund,
    OptionPosition,
    OptionsOrder,
    OrderFill,
    ProcessedDeposit,
    SocializedLossEvent,
)
from db.session import get_session_factory

# ── Enums (kept for backward compatibility with engine modules) ──

class PositionStatus(str, Enum):
    OPEN = "open"
    CLOSED = "closed"
    LIQUIDATED = "liquidated"


class AccountMarginState(str, Enum):
    NORMAL = "normal"
    CLOSE_ONLY = "close_only"
    PARTIAL_LIQUIDATION = "partial_liquidation"
    FULL_LIQUIDATION_PENDING = "full_liquidation_pending"
    LIQUIDATED = "liquidated"


class OptionsOrderStatus(str, Enum):
    CREATED = "created"
    OPEN = "open"
    PARTIALLY_FILLED = "partially_filled"
    FILLED = "filled"
    CANCELLED = "cancelled"
    EXPIRED = "expired"
    REJECTED = "rejected"


# ── Optimistic locking ──

class StaleStateError(Exception):
    def __init__(self, entity: str, id: str) -> None:
        super().__init__(f"Stale {entity} {id}: concurrent modification detected")
        self.entity = entity
        self.id = id


async def with_optimistic_retry(fn, max_retries: int = 3):
    """Retry fn() up to max_retries times on StaleStateError."""
    for attempt in range(max_retries + 1):
        try:
            return await fn()
        except StaleStateError:
            if attempt >= max_retries:
                raise
            continue
    raise RuntimeError("with_optimistic_retry: unreachable")


async def _get_session() -> AsyncSession:
    """Get a new async session from the factory."""
    factory = get_session_factory()
    return factory()


# ── Position queries ──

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


# ── Order queries ──

async def create_order(data: dict[str, Any]) -> OptionsOrder:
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


# ── Account state ──

async def ensure_account(user: str) -> AccountState:
    async with await _get_session() as session:
        stmt = select(AccountState).where(AccountState.user == user)
        result = await session.execute(stmt)
        existing = result.scalar_one_or_none()
        if existing:
            return existing
        try:
            account = AccountState(user=user, cash_balance=0)
            session.add(account)
            await session.commit()
            await session.refresh(account)
            return account
        except IntegrityError:
            await session.rollback()
            result = await session.execute(stmt)
            found = result.scalar_one_or_none()
            if found:
                return found
            raise


async def get_account(user: str) -> AccountState | None:
    """Return the account, creating it if missing. Single round trip via
    ensure_account (was: ensure_account + a redundant re-select). Type
    stays Optional for back-compat with callers that defensively None-check
    even though ensure_account now guarantees a row.
    """
    return await ensure_account(user)


async def get_account_if_exists(user: str) -> AccountState | None:
    async with await _get_session() as session:
        result = await session.execute(
            select(AccountState).where(AccountState.user == user)
        )
        return result.scalar_one_or_none()


async def update_account_state_with_version(
    user: str, expected_version: int, data: dict[str, Any],
) -> None:
    """Version-checked account update. Raises StaleStateError on mismatch.

    Caller wraps in with_optimistic_retry if retry-on-stale is desired.
    """
    async with await _get_session() as session:
        result = await session.execute(
            update(AccountState)
            .where(AccountState.user == user, AccountState.version == expected_version)
            .values(**data, version=AccountState.version + 1)
        )
        await session.commit()
        if result.rowcount == 0:
            raise StaleStateError("AccountState", user)


def _equity_components(
    *,
    cash_balance: float,
    positions: list[OptionPosition],
) -> tuple[float, float]:
    """Pure helper: derive (equity, total_margin_locked) from cash + positions.

    Used by both `account_equity` (own session, single-snapshot read) and
    the locked-tx body of `withdraw` (must read inside the same tx as the
    cash mutation). Centralizing the formula here prevents the two paths
    from drifting out of sync as the equity definition evolves.
    """
    from engine.accounting import position_value_signed

    open_contribution = 0.0
    margin_locked = 0.0
    for pos in positions:
        value = position_value_signed(
            is_long=pos.is_long, current_mark=pos.current_mark, size=pos.size,
        )
        open_contribution += value - pos.accumulated_funding
        margin_locked += pos.margin_locked
    return cash_balance + open_contribution, margin_locked


async def account_equity(user: str) -> float:
    """Total equity = cash_balance + Σ sign × current_mark × size − Σ accumulated_funding.

    After the bug-#2 fix, entry premium is debited/credited at open (in cash_balance),
    so the position-value contribution to equity is the signed mark value, not the
    mark-to-market gain.
    """
    account = await get_account(user)
    if not account:
        return 0.0
    positions = await get_open_positions(user=user)
    equity, _ = _equity_components(
        cash_balance=account.cash_balance, positions=positions,
    )
    return equity


async def apply_realized_pnl(user: str, amount: float) -> float:
    """Atomic cash mutation. Bumps version so concurrent version-checked
    readers detect the change — without this, an in-flight refresh of
    margin state could overwrite based on stale cash_balance.
    """
    async with await _get_session() as session:
        result = await session.execute(
            update(AccountState)
            .where(AccountState.user == user)
            .values(
                cash_balance=AccountState.cash_balance + amount,
                version=AccountState.version + 1,
            )
            .returning(AccountState.cash_balance)
        )
        await session.commit()
        return float(result.scalar_one())


async def deposit(user: str, amount: float) -> None:
    if amount <= 0:
        raise ValueError("Deposit amount must be positive")
    await ensure_account(user)
    await apply_realized_pnl(user, amount)
    await record_account_event(user, "deposit", f"Deposited ${amount:.6f}", amount)


async def credit_verified_deposit_atomic(
    *,
    tx_signature: str,
    user: str,
    amount: float,
    mint: str,
    sender: str | None,
) -> bool:
    """Atomic on-chain deposit credit with idempotency.

    Inserts a ProcessedDeposit row keyed on tx_signature, credits cash,
    and writes the audit event — all in one transaction. Returns True
    if newly processed, False if a row with this tx_signature already
    exists (replay / retry).

    Replaces the prior non-atomic flow:
      1. Check in-memory `_processed_tx_signatures` set
      2. Call state.deposit (which credits then logs)
      3. Add to in-memory set

    The old flow had three failure modes: (a) process restart wiped the
    set → same tx claimable twice; (b) multi-worker drift → each worker
    had its own set; (c) crash between credit and set-add → idempotency
    record missed. The new function eliminates all three by using DB-
    level uniqueness on tx_signature inside a single tx.
    """
    if amount <= 0:
        raise ValueError("Deposit amount must be positive")
    await ensure_account(user)

    async with await _get_session() as session:
        try:
            async with session.begin():
                session.add(ProcessedDeposit(
                    tx_signature=tx_signature,
                    user=user,
                    amount=amount,
                    mint=mint,
                    sender=sender,
                ))
                # Cash credit + version bump (matches apply_realized_pnl semantics).
                await session.execute(
                    update(AccountState)
                    .where(AccountState.user == user)
                    .values(
                        cash_balance=AccountState.cash_balance + amount,
                        version=AccountState.version + 1,
                    )
                )
                # Event log includes tx_signature for audit reconciliation.
                session.add(AccountEvent(
                    user=user,
                    event_type="deposit",
                    message=f"Deposited ${amount:.6f}",
                    amount=amount,
                    details={
                        "mint": mint,
                        "tx_signature": tx_signature,
                        "sender": sender,
                    },
                ))
            return True
        except IntegrityError:
            # tx_signature already exists — caller is retrying a credited
            # deposit. The session.begin() block has rolled back; nothing
            # was credited this call.
            return False


async def withdraw(user: str, amount: float) -> None:
    """Atomic withdrawal: check withdrawable >= amount and apply the cash
    debit in a single transaction with the account row locked.

    Closes a money-loss race: previously withdrawable was read without a
    lock, then cash was debited separately — two concurrent withdraws
    could both pass the check on the same balance and both apply, paying
    out 2× withdrawable. The SELECT FOR UPDATE here serializes any
    concurrent writers on this account, including the deposit path
    (which goes through apply_realized_pnl → plain UPDATE that takes
    the same row-level exclusive lock).

    Margin and equity are recomputed inside the transaction so a fill
    that lands mid-withdraw is reflected before the check.

    Raises ValueError on insufficient withdrawable. The AccountEvent log
    is recorded outside the tx — losing the log on a crash leaves the
    cash mutation correct but the audit trail incomplete; that's the
    acceptable failure mode (the existing pattern across the file).
    """
    if amount <= 0:
        raise ValueError("Withdrawal amount must be positive")
    await ensure_account(user)

    async with await _get_session() as session:
        async with session.begin():
            # Lock the account row for the duration of the tx.
            account = (
                await session.execute(
                    select(AccountState)
                    .where(AccountState.user == user)
                    .with_for_update()
                )
            ).scalar_one_or_none()
            if account is None:
                raise ValueError(f"Account {user} not found")

            # Read margin/equity components inside the tx so any concurrent
            # fill or position close that just committed is reflected.
            positions = list(
                (
                    await session.execute(
                        select(OptionPosition).where(
                            OptionPosition.user == user,
                            OptionPosition.status == PositionStatus.OPEN,
                        )
                    )
                ).scalars().all()
            )

            equity, margin_locked = _equity_components(
                cash_balance=account.cash_balance, positions=positions,
            )

            order_margin = float(
                (
                    await session.execute(
                        select(func.coalesce(func.sum(OptionsOrder.margin_reserved), 0))
                        .where(
                            OptionsOrder.user == user,
                            OptionsOrder.status.in_([
                                OptionsOrderStatus.CREATED,
                                OptionsOrderStatus.OPEN,
                                OptionsOrderStatus.PARTIALLY_FILLED,
                            ]),
                        )
                    )
                ).scalar_one()
                or 0.0
            )

            withdrawable = max(0.0, equity - margin_locked - order_margin)
            if amount > withdrawable + 1e-8:
                raise ValueError(
                    f"Insufficient withdrawable balance: requested ${amount:.6f}, "
                    f"available ${withdrawable:.6f}"
                )

            # Apply cash debit + version bump inside the same tx.
            await session.execute(
                update(AccountState)
                .where(AccountState.user == user)
                .values(
                    cash_balance=AccountState.cash_balance - amount,
                    version=AccountState.version + 1,
                )
            )

    await record_account_event(user, "withdrawal", f"Withdrew ${amount:.6f}", amount)


async def get_withdrawable(user: str) -> float:
    """Read-only withdrawable estimate. Note: not safe for atomic
    decision-making — `withdraw` does its own locked recomputation
    inside the tx. This function is for display/UX surfaces only.
    """
    equity = await account_equity(user)
    margin_locked, order_margin = await total_margin_locked(user=user), await total_order_margin_reserved(user)
    return max(0.0, equity - margin_locked - order_margin)


# ── Account events ──

async def record_account_event(
    user: str,
    event_type: str,
    message: str,
    amount: float | None = None,
    details: dict[str, Any] | None = None,
) -> AccountEvent:
    await ensure_account(user)
    async with await _get_session() as session:
        event = AccountEvent(
            user=user,
            event_type=event_type,
            message=message,
            amount=amount,
            details=details or {},
        )
        session.add(event)
        await session.execute(
            update(AccountState)
            .where(AccountState.user == user)
            .values(last_event_at=datetime.utcnow())
        )
        await session.commit()
        await session.refresh(event)
        return event


async def get_account_events(user: str, limit: int | None = None) -> list[AccountEvent]:
    async with await _get_session() as session:
        stmt = (
            select(AccountEvent)
            .where(AccountEvent.user == user)
            .order_by(AccountEvent.created_at.desc())
        )
        if limit:
            stmt = stmt.limit(limit)
        result = await session.execute(stmt)
        return list(result.scalars().all())


# ── Insurance fund ──

async def get_insurance_fund_balance() -> float:
    async with await _get_session() as session:
        fund = await session.get(InsuranceFund, "singleton")
        if not fund:
            raise RuntimeError("Insurance fund singleton not found — run seed or migration")
        return fund.balance


async def handle_liquidation_deficit_atomic(
    user: str, deficit: float,
) -> dict[str, float]:
    """Atomically draw from insurance, socialize remainder, credit cash."""
    async with await _get_session() as session:
        async with session.begin():
            fund = await session.get(InsuranceFund, "singleton")
            if not fund:
                raise RuntimeError("Insurance fund singleton not found — run seed or migration")
            balance = fund.balance

            draw_amount = max(0.0, min(deficit, balance))

            if draw_amount > 0:
                fund.balance -= draw_amount
                session.add(InsuranceDraw(user=user, amount=draw_amount, reason="liquidation_deficit"))

            socialized = max(0.0, deficit - draw_amount)
            if socialized > 0:
                session.add(SocializedLossEvent(user=user, amount=socialized, reason="insurance_exhausted"))

            await session.execute(
                update(AccountState)
                .where(AccountState.user == user)
                .values(
                    cash_balance=AccountState.cash_balance + deficit,
                    version=AccountState.version + 1,
                )
            )

            if draw_amount > 0:
                session.add(AccountEvent(
                    user=user, event_type="insurance_draw",
                    message=f"Insurance fund absorbed ${draw_amount:.4f}",
                    amount=draw_amount, details={"reason": "liquidation_deficit"},
                ))
            if socialized > 0:
                session.add(AccountEvent(
                    user=user, event_type="socialized_loss",
                    message=f"Socialized loss recorded: ${socialized:.4f}",
                    amount=socialized, details={"reason": "insurance_exhausted"},
                ))

    return {"covered": draw_amount, "socialized": socialized}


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


# ── Mark TWAP (Redis-backed — reuse existing redis module) ──
# These delegate to the TS backend's Redis or a local Redis instance.
# For now, keep in-memory implementation for development.

_mark_twap_samples: dict[str, list[tuple[float, float]]] = {}
_perp_positions: dict[str, float] = {}


def record_mark_sample(key: str, timestamp: float, mark: float) -> None:
    if key not in _mark_twap_samples:
        _mark_twap_samples[key] = []
    _mark_twap_samples[key].append((timestamp, mark))


def get_mark_samples(
    key: str, window_seconds: float | None = None, now: float | None = None,
) -> list[tuple[float, float]]:
    samples = _mark_twap_samples.get(key, [])
    if window_seconds is None:
        return list(samples)
    ref_now = now or time.time()
    cutoff = ref_now - window_seconds
    return [(ts, mark) for ts, mark in samples if ts >= cutoff]


def get_mark_twap(
    key: str, window_seconds: float = 3600.0, min_samples: int = 3,
) -> float | None:
    """Compute arithmetic TWAP. Returns None if < min_samples — no stale fallback."""
    relevant = get_mark_samples(key, window_seconds=window_seconds)
    if len(relevant) < min_samples:
        return None
    return sum(mark for _, mark in relevant) / len(relevant)


def clear_mark_samples(key: str, before: float) -> None:
    if key in _mark_twap_samples:
        _mark_twap_samples[key] = [
            (ts, mark) for ts, mark in _mark_twap_samples[key] if ts >= before
        ]


def update_perp_position(symbol: str, signed_size: float) -> None:
    _perp_positions[symbol] = signed_size


def get_perp_position(symbol: str) -> float:
    return _perp_positions.get(symbol, 0.0)
