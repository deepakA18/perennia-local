"""Account lifecycle and money flows.

Covers: account creation, equity computation, realized PnL, deposits
(including verified-deposit credit), withdrawals, withdrawable balance,
account-event audit log, insurance fund balance, and the liquidation
deficit handler that drains the insurance fund / socialises losses.

All writers that touch `account_states`, `account_events`,
`processed_deposits`, `insurance_fund`, `insurance_draws`, or
`socialized_loss_events` go through this module.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError

from db.events import publish_user_change
from db.models import (
    AccountEvent,
    AccountState,
    InsuranceDraw,
    InsuranceFund,
    OptionPosition,
    OptionsOrder,
    ProcessedDeposit,
    SocializedLossEvent,
)

from ._enums import OptionsOrderStatus, PositionStatus
from ._session import StaleStateError, _get_session
from .market_ops import total_margin_locked
from .orders import total_order_margin_reserved
from .positions import get_open_positions

__all__ = [
    "ensure_account",
    "get_account",
    "get_account_if_exists",
    "get_accounts_by_users",
    "update_account_state_with_version",
    "account_equity",
    "apply_realized_pnl",
    "deposit",
    "credit_verified_deposit_atomic",
    "withdraw",
    "get_withdrawable",
    "record_account_event",
    "get_account_events",
    "get_insurance_fund_balance",
    "handle_liquidation_deficit_atomic",
]


# Note: `_equity_components` is module-private (leading underscore) and
# is NOT in __all__. It is defined below so account_equity can call it locally.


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


async def get_accounts_by_users(users: list[str]) -> dict[str, AccountState]:
    """Bulk SELECT of AccountState rows for the given users.

    One round trip instead of N. Missing users simply don't appear in the
    result — callers that need ensure_account semantics should call
    ensure_account first (or fall back per-user on a miss).
    """
    if not users:
        return {}
    async with await _get_session() as session:
        result = await session.execute(
            select(AccountState).where(AccountState.user.in_(users))
        )
        return {a.user: a for a in result.scalars().all()}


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
        new_balance = float(result.scalar_one())
    await publish_user_change(
        user, "balance_changed",
        {"delta": amount, "cash_balance": new_balance},
    )
    return new_balance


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

    # Positive-cache pre-check via Redis. Only entries we PROVED were
    # processed (DB committed or DB raised IntegrityError) are cached, so
    # a Redis hit is always authoritative. Cache misses fall through to
    # the DB as before — a process crash between commit and cache set
    # just means the next retry hits the DB and gets the IntegrityError
    # path. Correctness is identical to the no-cache version; this saves
    # one round-trip transaction on retried-already-credited deposits.
    deposit_cache_key = f"perennia:deposit:tx:{tx_signature}"
    _redis = _get_redis_or_none()
    if _redis is not None:
        try:
            cached = await _redis.get(deposit_cache_key)
            if cached:
                return False
        except Exception:
            # Cache lookup failure → fall through to DB. Never block on
            # Redis errors here — deposits are user-money-critical.
            pass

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
            await _cache_processed_deposit(deposit_cache_key)
            await publish_user_change(
                user, "deposit_credited",
                {"amount": amount, "tx_signature": tx_signature, "mint": mint},
            )
            return True
        except IntegrityError:
            # tx_signature already exists — caller is retrying a credited
            # deposit. The session.begin() block has rolled back; nothing
            # was credited this call. Cache the result so the next retry
            # short-circuits in Redis.
            await _cache_processed_deposit(deposit_cache_key)
            return False


# 7 days — long enough that even a slow on-chain watcher's retries stay
# within the window, short enough that the cache doesn't grow unbounded.
_DEPOSIT_CACHE_TTL_S = 7 * 86400


def _get_redis_or_none():
    """Late import so engine/state/ doesn't pull in api/ at module load."""
    try:
        from db.redis_client import get_redis
        return get_redis()
    except Exception:
        return None


async def _cache_processed_deposit(key: str) -> None:
    r = _get_redis_or_none()
    if r is None:
        return
    try:
        await r.set(key, "1", ex=_DEPOSIT_CACHE_TTL_S)
    except Exception:
        # Cache write failure is non-fatal — DB is the source of truth.
        pass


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
    await publish_user_change(user, "withdrawal", {"amount": amount})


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
