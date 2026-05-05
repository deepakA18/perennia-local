"""Audit-fix tests for engine/options_book.py:

  Item 1 — Quote-engine inventory is now updated on every open/close.
            Previously update_inventory had zero callers, so the
            k_inventory term in the spread formula was silently dead.

  Item 2 — update_marks no longer writes margin_locked. That field
            is owned by RiskEngine.refresh_account_state which writes
            the portfolio-margin apportioned share. Removes the
            in-tick window where margin_locked = naked margin.

  Item 3 — process_pending_liquidations now wraps each close_position
            call in try/except. One failing close doesn't abort the
            rest; next risk-loop tick retries.

Behavior tests use the same pattern as test_h_batch_c.py (construct
via __new__, monkeypatch state). Source-inspection tests guard against
silent regression of the structural fixes.
"""

from __future__ import annotations

import inspect

import pytest

import engine.state as state
from engine.options_book import OptionsBook, TradeError


# ── Item 1a: net_inventory_at_strike SQL aggregation ──


class TestNetInventoryAtStrikeQuery:
    def test_function_exists(self):
        assert hasattr(state, "net_inventory_at_strike")
        assert inspect.iscoroutinefunction(state.net_inventory_at_strike)

    def test_uses_sql_sum_and_case(self):
        """Must aggregate in SQL with a CASE WHEN for sign — not hydrate
        every position into Python."""
        src = inspect.getsource(state.net_inventory_at_strike)
        assert "func.sum" in src
        assert "case(" in src, (
            "Sign convention (user-long → protocol-short) must come from "
            "a SQL CASE WHEN, not a Python conditional."
        )
        assert "get_open_positions" not in src, (
            "Should run as a single SQL aggregate, not hydrate full rows."
        )

    def test_filters_open_positions_only(self):
        src = inspect.getsource(state.net_inventory_at_strike)
        assert "PositionStatus.OPEN" in src

    def test_filters_by_strike_and_option_type(self):
        src = inspect.getsource(state.net_inventory_at_strike)
        assert "OptionPosition.strike" in src
        assert "OptionPosition.option_type" in src


# ── Item 1b: open_position / close_position wire update_inventory ──


class _RecordingQuoteEngine:
    """Captures (asset, strike, option_type, net_size) tuples passed to
    update_inventory. Returns minimal quotes for the close path."""

    def __init__(self):
        self.inventory_calls: list[tuple[str, float, str, float]] = []
        self._inventory: dict[str, float] = {}

    def update_inventory(self, asset, strike, option_type, net_size):
        self.inventory_calls.append((asset, strike, option_type, net_size))
        self._inventory[f"{asset}:{strike}:{option_type}"] = net_size

    class _VolSurface:
        def get_vol(self, strike, spot):
            return 0.5

    vol_surface = _VolSurface()

    def quote(self, asset, strike, spot, option_type, **kwargs):
        class _Q:
            ask = 100.0
            bid = 95.0
        return _Q()


class _PassingRisk:
    is_halted = False
    halt_reasons = []

    async def validate_new_position(self, **kwargs):
        return True, "ok"

    async def check_capacity_for_new_position(self, **kwargs):
        return True, "ok"


def _make_book(quote_engine=None) -> OptionsBook:
    book = OptionsBook.__new__(OptionsBook)
    book.hedge_engine = None
    book.risk_engine = _PassingRisk()
    book.quote_engine = quote_engine or _RecordingQuoteEngine()
    book.r = 0.0
    book.f = 1 / 8760
    return book


class TestOpenPositionUpdatesQuoteInventory:
    @pytest.mark.asyncio
    async def test_open_calls_update_inventory_with_db_value(self, monkeypatch):
        qe = _RecordingQuoteEngine()
        book = _make_book(qe)

        class _StubAccount:
            version = 1

        async def stub_ensure(user):
            return _StubAccount()

        async def stub_get_account_if_exists(user):
            return _StubAccount()

        async def stub_create_position_atomic(data, account_version, cash_delta=0.0):
            class _Pos:
                id = "pos-1"
                user = data["user"]
                asset = data["asset"]
                strike = data["strike"]
                option_type = data["option_type"]
                is_long = data["is_long"]
                size = data["size"]
                entry_mark = data["entry_mark"]
                entry_spot = data["entry_spot"]
                current_mark = data["current_mark"]
                margin_locked = data["margin_locked"]
                status = "open"
            return _Pos()

        # The state-of-truth value the test verifies is propagated.
        async def stub_net_inventory(asset, strike, option_type):
            return -2.5  # protocol short 2.5 contracts

        monkeypatch.setattr(state, "ensure_account", stub_ensure)
        monkeypatch.setattr(state, "get_account_if_exists", stub_get_account_if_exists)
        monkeypatch.setattr(state, "create_position_atomic", stub_create_position_atomic)
        monkeypatch.setattr(state, "net_inventory_at_strike", stub_net_inventory)

        result = await book.open_position(
            user="alice", asset="BTC", strike=100_000.0, option_type="call",
            is_long=True, size=2.5, spot=100_000.0, sigma=0.5,
        )

        assert result["position"]["id"] == "pos-1"
        assert qe.inventory_calls == [("BTC", 100_000.0, "call", -2.5)], (
            "open_position must call update_inventory with the DB-fresh "
            "net inventory after the atomic create."
        )

    @pytest.mark.asyncio
    async def test_inventory_failure_does_not_break_open(self, monkeypatch):
        """If net_inventory_at_strike or update_inventory throws, the
        open should still succeed — inventory tracking is an enrichment,
        not a correctness requirement for the trade."""
        qe = _RecordingQuoteEngine()
        book = _make_book(qe)

        class _StubAccount:
            version = 1

        async def stub_ensure(user):
            return _StubAccount()

        async def stub_get_account_if_exists(user):
            return _StubAccount()

        async def stub_create_position_atomic(data, account_version, cash_delta=0.0):
            class _Pos:
                id = "pos-2"
                user = data["user"]
                asset = data["asset"]
                strike = data["strike"]
                option_type = data["option_type"]
                is_long = data["is_long"]
                size = data["size"]
                entry_mark = data["entry_mark"]
                entry_spot = data["entry_spot"]
                current_mark = data["current_mark"]
                margin_locked = data["margin_locked"]
                status = "open"
            return _Pos()

        async def failing_net_inventory(asset, strike, option_type):
            raise RuntimeError("DB hiccup")

        monkeypatch.setattr(state, "ensure_account", stub_ensure)
        monkeypatch.setattr(state, "get_account_if_exists", stub_get_account_if_exists)
        monkeypatch.setattr(state, "create_position_atomic", stub_create_position_atomic)
        monkeypatch.setattr(state, "net_inventory_at_strike", failing_net_inventory)

        # Must not raise — open succeeded, inventory update is best-effort.
        result = await book.open_position(
            user="alice", asset="BTC", strike=100_000.0, option_type="call",
            is_long=True, size=1.0, spot=100_000.0, sigma=0.5,
        )
        assert result["position"]["id"] == "pos-2"
        assert qe.inventory_calls == [], "Failed inventory update should be skipped"


class TestOpenPositionInventorySource:
    """Source contract: open_position must call state.net_inventory_at_strike
    AND quote_engine.update_inventory after the atomic create."""

    def test_source_calls_update_inventory(self):
        src = inspect.getsource(OptionsBook.open_position)
        assert "net_inventory_at_strike" in src, (
            "open_position must read net inventory from DB (Item 1)."
        )
        assert "update_inventory" in src, (
            "open_position must propagate to quote_engine.update_inventory."
        )

    def test_source_calls_after_create(self):
        """Inventory update must come AFTER create_position_atomic — if
        the create fails and we'd already updated inventory, we'd be
        tracking phantom positions."""
        src = inspect.getsource(OptionsBook.open_position)
        create_idx = src.find("create_position_atomic")
        update_idx = src.find("update_inventory")
        assert create_idx > 0 and update_idx > 0
        assert update_idx > create_idx, (
            "update_inventory must run AFTER create_position_atomic returns."
        )


class TestClosePositionInventorySource:
    def test_close_source_calls_update_inventory(self):
        src = inspect.getsource(OptionsBook.close_position)
        assert "net_inventory_at_strike" in src
        assert "update_inventory" in src

    def test_close_no_longer_has_pass_placeholder(self):
        """The previous code had a `pass # via background loop` no-op.
        Make sure that pattern is gone."""
        src = inspect.getsource(OptionsBook.close_position)
        assert "background loop" not in src, (
            "close_position should not reference the imaginary background "
            "loop anymore — inventory is now wired explicitly."
        )


# ── Item 2: update_marks no longer writes margin_locked ──


class TestUpdateMarksDoesNotWriteMarginLocked:
    """RiskEngine.refresh_account_state owns margin_locked — it writes
    the portfolio-margin apportioned share. update_marks used to also
    write naked margin, creating a window of inconsistency. That write
    is now removed."""

    def test_update_marks_data_dict_has_no_margin_locked(self):
        src = inspect.getsource(OptionsBook.update_marks)
        # The update_position_with_version call's data dict must NOT
        # contain "margin_locked".
        # We check the specific key string in the dict literal.
        assert '"margin_locked"' not in src, (
            "update_marks must not write margin_locked — that field is "
            "owned by RiskEngine.refresh_account_state. Audit fix item 2."
        )

    def test_update_marks_still_writes_greeks_and_mark(self):
        """Sanity: greeks/mark are still update_marks's responsibility."""
        src = inspect.getsource(OptionsBook.update_marks)
        for field in ('"current_mark"', '"current_spot"', '"delta"',
                      '"gamma"', '"theta"', '"vega"'):
            assert field in src, f"{field} should still be written by update_marks"

    def test_update_marks_still_uses_versioned_write(self):
        src = inspect.getsource(OptionsBook.update_marks)
        assert "update_position_with_version" in src


# ── Item 3: liquidation loop continues on per-position failure ──


class TestLiquidationLoopErrorContainment:
    """One bad close shouldn't abort the rest of the user's liquidation."""

    def test_full_liquidation_loop_wraps_close_in_try(self):
        src = inspect.getsource(OptionsBook.process_pending_liquidations)
        # The full-liquidation branch must have a try/except around the
        # close_position call.
        full_idx = src.find("FULL_LIQUIDATION_PENDING")
        partial_idx = src.find("Partial liquidation:")
        assert full_idx > 0 and partial_idx > 0
        full_block = src[full_idx:partial_idx]
        assert "try:" in full_block and "except" in full_block, (
            "Full liquidation must wrap close_position in try/except so "
            "one failure doesn't abort the rest of the user's positions."
        )

    def test_partial_liquidation_loop_wraps_close_in_try(self):
        src = inspect.getsource(OptionsBook.process_pending_liquidations)
        partial_idx = src.find("Partial liquidation:")
        # Search to the end of the function or to the finally block.
        finally_idx = src.find("finally:", partial_idx)
        assert partial_idx > 0 and finally_idx > 0
        partial_block = src[partial_idx:finally_idx]
        assert "try:" in partial_block and "except" in partial_block

    def test_logs_failures_at_warning_or_higher(self):
        """The try/except must actually log the failure — silent swallow
        defeats the purpose."""
        src = inspect.getsource(OptionsBook.process_pending_liquidations)
        # We expect logger.warning for known TradeError and logger.error
        # for unexpected exceptions.
        assert "logger.warning" in src
        assert "logger.error" in src


class TestMarkSamplesCleanupLogsOnFailure:
    """Item 6: clear_mark_samples failure used to be silently swallowed
    (`except Exception: pass`). Now it logs at warning so a recurring
    failure (which would leak TWAP memory) is visible to operators."""

    def test_close_position_logs_clear_mark_samples_failure(self):
        src = inspect.getsource(OptionsBook.close_position)
        # Find the clear_mark_samples block.
        idx = src.find("clear_mark_samples")
        assert idx > 0
        # The except clause that follows must bind the exception and log.
        block = src[idx:idx + 600]
        assert "except Exception:" not in block, (
            "Bare `except Exception: pass` swallows clear_mark_samples "
            "failures silently. Item 6 fix: bind and log."
        )
        assert "except Exception as e:" in block
        assert "logger.warning" in block


class TestLiquidationLoopBehaviorContinuesAfterFailure:
    """End-to-end: when close_position raises mid-loop, subsequent
    positions still get processed."""

    @pytest.mark.asyncio
    async def test_full_liquidation_continues_on_close_failure(
        self, monkeypatch,
    ):
        from engine.state import AccountMarginState

        # Two positions; the first will fail to close.
        class _Pos:
            def __init__(self, id, asset="BTC"):
                self.id = id
                self.asset = asset
                self.strike = 100_000.0
                self.option_type = "call"
                self.is_long = True
                self.size = 1.0
                self.margin_locked = 100.0

        positions = [_Pos("pos-fails"), _Pos("pos-succeeds")]

        class _Account:
            version = 1
            pending_liquidation = True
            liquidation_in_progress = False
            margin_state = AccountMarginState.FULL_LIQUIDATION_PENDING

        async def stub_users():
            return ["alice"]

        async def stub_get_account(user):
            return _Account()

        async def stub_get_open_positions(user=None):
            return positions

        async def stub_account_equity(user):
            return 0.0  # no deficit

        async def stub_handle_deficit(user, deficit):
            return {"covered": 0.0, "socialized": 0.0}

        class _Risk:
            is_halted = False
            halt_reasons = []

            async def set_liquidation_in_progress(self, user, in_progress):
                pass

            async def mark_account_liquidated(self, user, remaining_deficit=0.0):
                pass

            async def refresh_account_state(self, user, spots):
                return []

        monkeypatch.setattr(state, "users_with_open_positions", stub_users)
        monkeypatch.setattr(state, "get_account", stub_get_account)
        monkeypatch.setattr(state, "get_open_positions", stub_get_open_positions)
        monkeypatch.setattr(state, "account_equity", stub_account_equity)
        monkeypatch.setattr(
            state, "handle_liquidation_deficit_atomic", stub_handle_deficit,
        )

        book = OptionsBook.__new__(OptionsBook)
        book.hedge_engine = None
        book.risk_engine = _Risk()
        book.quote_engine = _RecordingQuoteEngine()
        book.r = 0.0
        book.f = 1 / 8760

        close_calls: list[str] = []

        async def fake_close(position_id, **kwargs):
            close_calls.append(position_id)
            if position_id == "pos-fails":
                raise TradeError("simulated", "simulated", 500)
            return {"position_id": position_id, "closed_size": 1.0,
                    "remaining_size": 0.0, "exit_mark": 95.0,
                    "mark_pnl": 0.0, "funding_paid": 0.0,
                    "realized_pnl": 0.0, "margin_released": 100.0,
                    "hedge_unwound": False, "liquidated": True,
                    "reason": "full_liquidation"}

        book.close_position = fake_close

        results = await book.process_pending_liquidations({"BTC": 100_000.0})

        # Both positions must have been ATTEMPTED.
        assert close_calls == ["pos-fails", "pos-succeeds"], (
            f"Liquidation loop must continue after a failure. close_calls={close_calls}"
        )
        # Only the succeeded one should appear in results.
        assert len(results) == 1
        assert results[0]["position_id"] == "pos-succeeds"
