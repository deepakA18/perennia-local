"""Cleanup audit-fix tests for engine/state.py:

  Item 1 — Five dead non-atomic writers deleted (create_position,
            update_position, close_position, add_order_fill,
            add_funding_event). Anyone reaching for "the X function"
            now gets the atomic variant or AttributeError.

  Item 2 — Aggregate queries (total_margin_locked, net_delta,
            net_gamma, net_vega) now use SQL SUM instead of hydrating
            every position into Python and summing in a loop.

  Item 4 — _equity_components extracts the shared formula used by
            account_equity and the locked-tx body of withdraw. Pure
            function — testable in isolation.

  Item 5 — get_account is a single round trip via ensure_account
            (was: ensure_account + a redundant re-select).

Pure-function behavior is tested directly. SQL-shape changes are
verified via source inspection — actual SQL behavior belongs in
integration tests against a real Postgres.
"""

from __future__ import annotations

import inspect
from dataclasses import dataclass

import engine.state as state


# ── Item 1: dead writers stay deleted ──


class TestDeadWritersRemoved:
    def test_create_position_non_atomic_is_gone(self):
        assert hasattr(state, "create_position_atomic")
        assert not hasattr(state, "create_position"), (
            "create_position (non-atomic) was a footgun next to "
            "create_position_atomic — deleted in audit cleanup."
        )

    def test_update_position_non_versioned_is_gone(self):
        assert hasattr(state, "update_position_with_version")
        assert not hasattr(state, "update_position"), (
            "update_position (non-versioned) was a footgun — deleted."
        )

    def test_close_position_non_atomic_is_gone(self):
        assert hasattr(state, "close_position_atomic_full")
        assert hasattr(state, "partial_close_position_atomic")
        assert not hasattr(state, "close_position"), (
            "close_position (non-atomic) was a footgun — deleted."
        )

    def test_add_order_fill_is_gone(self):
        assert hasattr(state, "record_fill_and_update_order_atomic")
        assert not hasattr(state, "add_order_fill"), (
            "add_order_fill was the non-transactional half of the "
            "fill+order-update pair — deleted in favor of the atomic "
            "helper added in the order_engine audit fix."
        )

    def test_add_funding_event_is_gone(self):
        assert hasattr(state, "settle_funding_atomic")
        assert not hasattr(state, "add_funding_event"), (
            "add_funding_event was the non-transactional alternative to "
            "settle_funding_atomic — deleted."
        )


# ── Item 2: aggregate queries use SQL SUM ──


class TestAggregateQueriesUseSqlSum:
    """Source inspection: the aggregate functions must build a SQL SUM
    and execute one query, NOT call get_open_positions and loop in
    Python. A hydrate-and-sum regression destroys scaling."""

    def test_total_margin_locked_uses_sql_sum(self):
        src = inspect.getsource(state.total_margin_locked)
        assert "func.sum" in src, (
            "total_margin_locked must aggregate in SQL via func.sum, "
            "not hydrate every Position row."
        )
        assert "get_open_positions" not in src, (
            "total_margin_locked must NOT load full Position rows."
        )

    def test_net_delta_delegates_to_signed_greek_sum(self):
        """SQL aggregation lives in _signed_greek_sum; the net Greek
        functions just wrap it in a session/where clause."""
        src = inspect.getsource(state.net_delta)
        assert "_signed_greek_sum" in src
        assert "get_open_positions" not in src

    def test_net_gamma_delegates_to_signed_greek_sum(self):
        src = inspect.getsource(state.net_gamma)
        assert "_signed_greek_sum" in src
        assert "get_open_positions" not in src

    def test_net_vega_delegates_to_signed_greek_sum(self):
        src = inspect.getsource(state.net_vega)
        assert "_signed_greek_sum" in src
        assert "get_open_positions" not in src

    def test_signed_greek_helper_uses_case_when_and_func_sum(self):
        """The aggregate must be a SQL func.sum, and the long/short sign
        must come from a SQL CASE WHEN — not a Python conditional."""
        src = inspect.getsource(state._signed_greek_sum)
        assert "func.sum" in src
        assert "case(" in src, (
            "_signed_greek_sum should use SQL CASE WHEN to derive the "
            "long/short sign multiplier inside the aggregate."
        )


# ── Item 4: _equity_components helper ──


@dataclass
class _StubPos:
    """Minimal stand-in for an OptionPosition row — only the fields
    _equity_components touches."""
    is_long: bool
    current_mark: float
    size: float
    accumulated_funding: float
    margin_locked: float


class TestEquityComponentsHelper:
    """The extracted helper is a pure function — test it directly."""

    def test_empty_positions_returns_cash_and_zero_margin(self):
        equity, margin = state._equity_components(
            cash_balance=1000.0, positions=[],
        )
        assert equity == 1000.0
        assert margin == 0.0

    def test_single_long_position_adds_signed_value_subtracts_funding(self):
        # Long position worth $50 mark · 2 size = +$100, paid $10 funding.
        # Equity contribution = 100 - 10 = +90. + cash 500 = 590.
        pos = _StubPos(
            is_long=True, current_mark=50.0, size=2.0,
            accumulated_funding=10.0, margin_locked=20.0,
        )
        equity, margin = state._equity_components(
            cash_balance=500.0, positions=[pos],
        )
        assert equity == 590.0
        assert margin == 20.0

    def test_short_position_subtracts_signed_value(self):
        # Short: sign = -1. position_value = -50 · 2 = -100. Funding net
        # received (-5 means we got 5 back). Equity = -100 - (-5) = -95.
        # + cash 500 = 405.
        pos = _StubPos(
            is_long=False, current_mark=50.0, size=2.0,
            accumulated_funding=-5.0, margin_locked=30.0,
        )
        equity, margin = state._equity_components(
            cash_balance=500.0, positions=[pos],
        )
        assert equity == 405.0
        assert margin == 30.0

    def test_mixed_long_short_aggregates_correctly(self):
        long_pos = _StubPos(
            is_long=True, current_mark=100.0, size=1.0,
            accumulated_funding=2.0, margin_locked=15.0,
        )
        short_pos = _StubPos(
            is_long=False, current_mark=50.0, size=3.0,
            accumulated_funding=-1.0, margin_locked=40.0,
        )
        # Long contribution: 100·1 - 2 = 98
        # Short contribution: -50·3 - (-1) = -149
        # Total open contribution: 98 - 149 = -51
        # + cash 1000 = 949
        equity, margin = state._equity_components(
            cash_balance=1000.0, positions=[long_pos, short_pos],
        )
        assert equity == 949.0
        assert margin == 55.0  # 15 + 40

    def test_signature_is_keyword_only(self):
        sig = inspect.signature(state._equity_components)
        for name in ("cash_balance", "positions"):
            param = sig.parameters[name]
            assert param.kind == inspect.Parameter.KEYWORD_ONLY


class TestEquityCallersUseHelper:
    """Source contract: account_equity AND the locked-tx body of withdraw
    must both delegate to _equity_components. Without this, the two paths
    can drift as the equity definition evolves."""

    def test_account_equity_uses_helper(self):
        src = inspect.getsource(state.account_equity)
        assert "_equity_components" in src

    def test_withdraw_uses_helper(self):
        src = inspect.getsource(state.withdraw)
        assert "_equity_components" in src
        # And the inline duplicated formula should be gone.
        assert "position_value_signed" not in src, (
            "withdraw should no longer inline the equity formula — "
            "delegate to _equity_components instead."
        )


# ── Item 5: get_account is a single round trip ──


class TestGetAccountSingleTrip:
    """The redundant ensure_account + re-select pattern is gone."""

    def test_get_account_returns_ensure_account_directly(self):
        src = inspect.getsource(state.get_account)
        # The body should be a one-liner returning ensure_account's result.
        # No second SELECT, no second session.
        assert "ensure_account" in src
        assert "select(AccountState)" not in src, (
            "get_account should not do a redundant SELECT after "
            "ensure_account — ensure_account already returns the row."
        )

    def test_get_account_if_exists_still_does_its_own_select(self):
        """Sanity: this is the no-create variant and must keep its own
        SELECT (different contract — returns None for missing accounts
        without creating)."""
        src = inspect.getsource(state.get_account_if_exists)
        assert "select(AccountState)" in src
        assert "ensure_account" not in src
