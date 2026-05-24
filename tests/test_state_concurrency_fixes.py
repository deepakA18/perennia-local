"""Regression coverage for the state.py optimistic-concurrency audit fixes.

These tests document the *intent* of the fixes — full DB-level concurrency
verification belongs in integration tests against a real Postgres. At the
unit-test layer we verify:

  - Dead symbols stay deleted (H3, M4) — import-time check.
  - Cash mutations bump version (H1) — behavior + source inspection.
  - Withdraw uses SELECT FOR UPDATE inside session.begin (C1) — source
    inspection. The locking semantics depend on Postgres row locks; SQLite
    in-memory doesn't enforce them, so a behavior test with sqlite would
    silently pass even if the locking was removed. The structural test
    locks down the patterns that close the race; a future real-DB
    integration test would exercise the actual behavior.
  - Risk loop swallows StaleStateError on margin_locked writes (M1) —
    behavior test with mocked state.

Brittleness note: source-inspection assertions break if someone refactors
the function body. That's a feature, not a bug — these tests exist to
flag any change to the concurrency-critical paths so a reviewer can
confirm the fix is preserved.
"""

from __future__ import annotations

import inspect
from unittest.mock import AsyncMock, MagicMock

import pytest

import engine.state as state
from engine.risk_engine import RiskConfig, RiskEngine


class TestDeadSymbolsRemoved:
    """H3 + M4: non-versioned account writer and unused insurance helpers
    are gone. Anyone reaching for the wrong tool gets an AttributeError
    rather than a silently-broken codepath."""

    def test_update_account_state_non_versioned_is_gone(self):
        # Versioned variant must still exist.
        assert hasattr(state, "update_account_state_with_version")
        # Non-versioned variant must NOT exist.
        assert not hasattr(state, "update_account_state"), (
            "update_account_state was the footgun — removed in audit fix H3"
        )

    def test_draw_from_insurance_fund_is_gone(self):
        assert not hasattr(state, "draw_from_insurance_fund"), (
            "Unused TOCTOU-buggy helper removed (M4). The live path is "
            "handle_liquidation_deficit_atomic, which reads inside the tx."
        )

    def test_record_socialized_loss_is_gone(self):
        assert not hasattr(state, "record_socialized_loss"), (
            "Unused multi-tx helper removed (M4). The live path is "
            "handle_liquidation_deficit_atomic which records both events "
            "in a single tx."
        )

    def test_handle_liquidation_deficit_atomic_still_present(self):
        # Sanity: the actual production path is still around.
        assert hasattr(state, "handle_liquidation_deficit_atomic")


class TestCashMutationsBumpVersion:
    """H1: apply_realized_pnl and handle_liquidation_deficit_atomic must
    bump version=version+1, otherwise concurrent version-checked readers
    can't detect the cash change and overwrite based on stale data."""

    def test_apply_realized_pnl_source_includes_version_bump(self):
        src = inspect.getsource(state.apply_realized_pnl)
        assert "version=AccountState.version + 1" in src, (
            "apply_realized_pnl must bump version (H1). Without it, an "
            "in-flight risk-loop refresh can clobber margin state computed "
            "from stale cash_balance."
        )

    def test_handle_liquidation_deficit_atomic_bumps_account_version(self):
        src = inspect.getsource(state.handle_liquidation_deficit_atomic)
        # The function does multiple updates; verify the AccountState
        # update specifically includes version bump.
        assert "version=AccountState.version + 1" in src, (
            "handle_liquidation_deficit_atomic credits cash and must "
            "bump version (H1)."
        )


class TestWithdrawIsAtomic:
    """C1: withdraw closes the double-spend race. Verifies the function
    body uses SELECT FOR UPDATE inside an explicit transaction. Without
    these primitives, two concurrent withdraws on the same withdrawable
    balance can both pass the check and both apply."""

    def test_withdraw_uses_select_for_update(self):
        src = inspect.getsource(state.withdraw)
        assert "with_for_update" in src, (
            "withdraw must SELECT FOR UPDATE the account row to "
            "serialize concurrent withdrawals (C1)."
        )

    def test_withdraw_uses_explicit_transaction(self):
        src = inspect.getsource(state.withdraw)
        assert "session.begin()" in src, (
            "withdraw's lock + check + write must be in one explicit "
            "transaction (C1)."
        )

    def test_withdraw_bumps_version(self):
        src = inspect.getsource(state.withdraw)
        assert "version=AccountState.version + 1" in src, (
            "withdraw must bump version on cash debit (H1+C1)."
        )

    def test_withdraw_recomputes_margin_inside_tx(self):
        """The point of doing the read inside the tx is to see fills that
        committed mid-withdraw. Verify positions are queried inside the
        same session, not via the unsynchronized get_open_positions
        helper that opens its own session."""
        src = inspect.getsource(state.withdraw)
        # It should query OptionPosition inside the locked session.
        assert "select(OptionPosition)" in src, (
            "withdraw must read open positions inside the locked tx "
            "so margin reflects any concurrent fill (C1)."
        )

    def test_withdraw_rejects_non_positive_amount(self):
        # The non-DB validation path is testable without mocks.
        import asyncio

        with pytest.raises(ValueError, match="positive"):
            asyncio.run(state.withdraw("user-1", 0.0))
        with pytest.raises(ValueError, match="positive"):
            asyncio.run(state.withdraw("user-1", -10.0))


class TestRiskEngineUsesVersionedPositionWrite:
    """M1: risk loop's per-position margin_locked write must use the
    versioned API and skip on stale state instead of raising. Verified
    via source + a behavior test with mocked state."""

    def test_refresh_account_state_calls_versioned_position_update(self):
        # Body was extracted into _apply_account_state when the bulk
        # refresh_all_account_states path was added. The invariant is
        # the same — versioned writes on the margin_locked path.
        src = inspect.getsource(RiskEngine._apply_account_state)
        assert "update_position_with_version" in src, (
            "risk loop must use versioned position update for "
            "margin_locked writes (M1) — bare update_position can clobber "
            "concurrent partial_close_position_atomic results."
        )
        # And it must NOT use the bare update_position for this write.
        # (bare update_position doesn't exist as an import we can detect
        # cleanly, so we check the specific call shape: no
        # `state.update_position(` followed by a `{"margin_locked":`.)
        assert "state.update_position(" not in src or (
            "state.update_position_with_version(" in src
            and src.count("state.update_position(")
            == src.count("state.update_position_with_version(")
        ), "Bare update_position call must not exist on the margin_locked path"

    def test_refresh_account_state_catches_stale_state_error(self):
        # See note above: catch lives in the extracted _apply_account_state.
        src = inspect.getsource(RiskEngine._apply_account_state)
        assert "StaleStateError" in src, (
            "risk loop must catch StaleStateError from versioned write "
            "(M1) — a stale write means the position changed concurrently; "
            "next tick will catch up."
        )


class TestRiskEngineSkipsStalePositionWriteBehavior:
    """End-to-end behavior test: when update_position_with_version
    raises StaleStateError, refresh_account_state continues without
    raising. Mocks state functions to drive the path."""

    @pytest.mark.asyncio
    async def test_stale_margin_write_is_swallowed(self, monkeypatch):
        from db.models import AccountState as AccountStateRow

        # Stub account row.
        stub_account = MagicMock(spec=AccountStateRow)
        stub_account.user = "u-1"
        stub_account.version = 1
        stub_account.margin_state = state.AccountMarginState.NORMAL
        stub_account.margin_call_at = None
        # Equity is now computed inline from cash_balance + positions
        # (account_equity removed from the hot path). Set a real number
        # high enough to keep margin_state NORMAL.
        stub_account.cash_balance = 10_000.0

        # Single open position whose versioned write will be stale.
        stub_pos = MagicMock()
        stub_pos.id = "pos-stale"
        stub_pos.user = "u-1"
        stub_pos.asset = "BTC"
        stub_pos.strike = 100_000.0
        stub_pos.size = 1.0
        stub_pos.option_type = "call"
        stub_pos.is_long = True
        stub_pos.entry_mark = 1000.0
        stub_pos.entry_iv = 0.6
        stub_pos.version = 5
        # Fields used by _equity_components — must be real numbers since
        # equity is now computed inline against the loaded positions.
        stub_pos.current_mark = 1000.0
        stub_pos.accumulated_funding = 0.0
        stub_pos.margin_locked = 0.0

        monkeypatch.setattr(state, "get_account", AsyncMock(return_value=stub_account))
        monkeypatch.setattr(
            state, "get_open_positions", AsyncMock(return_value=[stub_pos]),
        )
        monkeypatch.setattr(
            state, "total_order_margin_reserved", AsyncMock(return_value=0.0),
        )
        monkeypatch.setattr(state, "account_equity", AsyncMock(return_value=10_000.0))
        monkeypatch.setattr(
            state, "update_account_state_with_version", AsyncMock(),
        )
        monkeypatch.setattr(
            state, "record_account_event", AsyncMock(),
        )

        # Position-version write raises StaleStateError — must be caught.
        stale_write = AsyncMock(side_effect=state.StaleStateError("OptionPosition", "pos-stale"))
        monkeypatch.setattr(state, "update_position_with_version", stale_write)

        engine = RiskEngine(config=RiskConfig())
        # Should NOT raise.
        events = await engine.refresh_account_state(
            "u-1", spot_prices={"BTC": 100_000.0},
        )

        # The stale write was attempted.
        assert stale_write.await_count == 1
        # But it didn't propagate as an exception. We get an events list.
        assert isinstance(events, list)
