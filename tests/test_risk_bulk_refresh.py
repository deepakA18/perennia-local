"""Sanity tests for the bulk-refresh refactor on RiskEngine.

The refactor moved `check_all` from an N×4-reads loop to a 3-read bulk
load + per-user compute. These tests prove:

1. Bulk path issues exactly 3 DB reads (open positions, accounts, order
   margins) — not 4 per user.

2. Bulk path produces account-state updates equivalent to running the
   single-user `refresh_account_state` path for each user — same fields,
   same values, in arbitrary order.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest

from engine import state
from engine.risk_engine import RiskConfig, RiskEngine


def _stub_position(*, user: str, pos_id: str, asset: str, is_long: bool, size: float):
    p = MagicMock()
    p.id = pos_id
    p.user = user
    p.asset = asset
    p.strike = 100_000.0
    p.size = size
    p.option_type = "call"
    p.is_long = is_long
    p.entry_mark = 1000.0
    p.entry_iv = 0.6
    p.current_mark = 1000.0
    p.accumulated_funding = 0.0
    p.margin_locked = 0.0
    p.version = 1
    return p


def _stub_account(user: str, *, cash: float = 10_000_000.0):
    a = MagicMock()
    a.user = user
    a.version = 1
    a.cash_balance = cash
    a.margin_state = state.AccountMarginState.NORMAL
    a.margin_call_at = None
    return a


@pytest.mark.asyncio
async def test_bulk_refresh_uses_three_reads_not_four_per_user(monkeypatch):
    users = [f"user-{i}" for i in range(5)]
    positions = [
        _stub_position(user=u, pos_id=f"{u}:p1", asset="BTC", is_long=True, size=1.0)
        for u in users
    ]
    accounts = {u: _stub_account(u) for u in users}

    get_open_positions = AsyncMock(return_value=positions)
    get_accounts_by_users = AsyncMock(return_value=accounts)
    order_margins = AsyncMock(return_value={u: 0.0 for u in users})

    # Per-user readers must NOT be called from the bulk path. If they are
    # called the refactor is incomplete and we'd be back to N×reads.
    get_open_positions_per_user = AsyncMock()
    get_account_per_user = AsyncMock()
    total_order_margin_reserved_per_user = AsyncMock()

    monkeypatch.setattr(state, "get_open_positions", get_open_positions)
    monkeypatch.setattr(state, "get_accounts_by_users", get_accounts_by_users)
    monkeypatch.setattr(
        state, "total_order_margin_reserved_by_users", order_margins,
    )
    monkeypatch.setattr(state, "get_account", get_account_per_user)
    monkeypatch.setattr(
        state, "total_order_margin_reserved", total_order_margin_reserved_per_user,
    )
    # Writers are stubs.
    monkeypatch.setattr(state, "update_account_state_with_version", AsyncMock())
    monkeypatch.setattr(state, "update_position_with_version", AsyncMock())
    monkeypatch.setattr(state, "record_account_event", AsyncMock())

    engine = RiskEngine(config=RiskConfig())
    await engine.refresh_all_account_states(spot_prices={"BTC": 100_000.0})

    # Exactly three bulk reads, regardless of user count.
    assert get_open_positions.await_count == 1
    assert get_accounts_by_users.await_count == 1
    assert order_margins.await_count == 1
    # The legacy per-user readers were NOT used in the hot path.
    assert get_open_positions_per_user.await_count == 0
    assert get_account_per_user.await_count == 0
    assert total_order_margin_reserved_per_user.await_count == 0


@pytest.mark.asyncio
async def test_bulk_path_matches_per_user_path_for_account_writes(monkeypatch):
    """End-to-end equivalence: capture every update_account_state_with_version
    call from both paths and assert they match (same user, same field values).
    """
    users = [f"user-{i}" for i in range(3)]
    positions = [
        _stub_position(user=u, pos_id=f"{u}:p1", asset="BTC", is_long=True, size=1.0)
        for u in users
    ]
    by_user = {u: [p for p in positions if p.user == u] for u in users}
    accounts = {u: _stub_account(u) for u in users}

    monkeypatch.setattr(state, "update_position_with_version", AsyncMock())
    monkeypatch.setattr(state, "record_account_event", AsyncMock())

    # Run A: per-user path. refresh_account_state issues its own reads.
    per_user_writes: list[dict] = []
    async def _capture_per_user(user, version, data, **_):
        per_user_writes.append({"user": user, **data})
    monkeypatch.setattr(
        state, "update_account_state_with_version", AsyncMock(side_effect=_capture_per_user),
    )
    monkeypatch.setattr(state, "get_account", AsyncMock(side_effect=lambda u: accounts[u]))
    monkeypatch.setattr(
        state, "get_open_positions",
        AsyncMock(side_effect=lambda user=None, asset=None: by_user[user] if user else positions),
    )
    monkeypatch.setattr(state, "total_order_margin_reserved", AsyncMock(return_value=0.0))

    engine_a = RiskEngine(config=RiskConfig())
    for u in users:
        await engine_a.refresh_account_state(u, spot_prices={"BTC": 100_000.0})

    # Reset writer capture.
    bulk_writes: list[dict] = []
    async def _capture_bulk(user, version, data, **_):
        bulk_writes.append({"user": user, **data})
    monkeypatch.setattr(
        state, "update_account_state_with_version", AsyncMock(side_effect=_capture_bulk),
    )

    # Reset account margin_state so the bulk path sees the same starting
    # margin_state as the per-user path did (per-user writes mutated it
    # implicitly by intent — here we reuse the stubs).
    for a in accounts.values():
        a.margin_state = state.AccountMarginState.NORMAL

    monkeypatch.setattr(state, "get_accounts_by_users", AsyncMock(return_value=accounts))
    monkeypatch.setattr(
        state, "total_order_margin_reserved_by_users",
        AsyncMock(return_value={u: 0.0 for u in users}),
    )
    monkeypatch.setattr(state, "get_open_positions", AsyncMock(return_value=positions))

    engine_b = RiskEngine(config=RiskConfig())
    await engine_b.refresh_all_account_states(spot_prices={"BTC": 100_000.0})

    # Same set of users, same payloads.
    def _key(d: dict) -> tuple:
        # margin_call_at uses time.time() so compare everything except that.
        return (
            d["user"],
            round(d["equity"], 6),
            round(d["initial_margin_required"], 6),
            round(d["maintenance_margin_required"], 6),
            round(d["liquidation_threshold"], 6),
            round(d["deficit"], 6),
            d["margin_state"],
            d.get("pending_liquidation"),
            d.get("pending_liquidation_reason"),
        )

    assert sorted(map(_key, per_user_writes)) == sorted(map(_key, bulk_writes))
    assert len(per_user_writes) == len(users)
    assert len(bulk_writes) == len(users)
