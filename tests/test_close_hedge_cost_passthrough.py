"""Audit-fix tests for item 5 — symmetric hedge-cost pass-through on closes.

Opens charge user `effective_ask = ask + hedge_cost`. Without this fix,
closes paid `quote.bid` (longs) / `quote.ask` (shorts) raw — protocol
absorbed the perp-unwind cost on every close, eating into spread
revenue. Now closes apply the symmetric adjustment so the round-trip
hedge cost is fully passed through.

Trade-off: users see smaller close payouts (long) or larger close
charges (short) than the raw quote suggests. That's the correct
economic outcome — the user is paying their actual round-trip cost.

Behavior tests use the same construct-via-__new__ pattern as the
prior options_book tests and reuse the close stubs from
test_inline_hedge_unwind.
"""

from __future__ import annotations

import inspect

import pytest

import engine.state as state
from engine.options_book import OptionsBook


# ── Shared fakes ──


class _FixedCostHedge:
    """Returns a fixed total_cost on every estimate. Records the sign of
    delta_amount so we can verify the close inverted the open's side."""

    def __init__(self, *, total_cost: float, available: bool = True):
        self.total_cost = total_cost
        self.available = available
        self.estimate_calls: list[float] = []

    async def estimate_hedge_cost(self, asset, delta_amount):
        self.estimate_calls.append(delta_amount)
        return {
            "available": self.available,
            "total_cost": self.total_cost,
            "slippage_cost": 0.0,
            "fee_cost": 0.0,
        }

    async def unwind_hedge(self, *args, **kwargs):
        return {"ok": True}


class _StubQuoteEngine:
    """Returns a quote with bid=95, ask=100 regardless of args."""

    class _VolSurface:
        def get_vol(self, strike, spot):
            return 0.5

    vol_surface = _VolSurface()

    def update_inventory(self, *args, **kwargs):
        pass

    def quote(self, asset, strike, spot, option_type, **kwargs):
        class _Q:
            ask = 100.0
            bid = 95.0
        return _Q()


def _stub_position(*, is_long=True, option_type="call", delta=0.4, size=1.0):
    class _P:
        id = "pos-1"
        user = "alice"
        status = "open"

    p = _P()
    p.asset = "BTC"
    p.strike = 100_000.0
    p.option_type = option_type
    p.is_long = is_long
    p.size = size
    p.delta = delta
    p.gamma = 0.0
    p.theta = 0.0
    p.vega = 0.0
    p.entry_mark = 100.0
    p.entry_iv = 0.5
    p.entry_spot = 100_000.0
    p.current_mark = 100.0
    p.current_spot = 100_000.0
    p.margin_locked = 100.0
    p.accumulated_funding = 0.0
    p.realized_pnl = 0.0
    p.version = 1
    return p


def _make_book(hedge_engine) -> OptionsBook:
    book = OptionsBook.__new__(OptionsBook)
    book.hedge_engine = hedge_engine
    book.risk_engine = None
    book.quote_engine = _StubQuoteEngine()
    book.r = 0.0
    book.f = 1 / 8760
    return book


async def _close_with_mocks(monkeypatch, *, position, hedge_engine,
                             execution_mark=None):
    async def stub_get_position(pid):
        return position

    class _Account:
        version = 1

    async def stub_get_account_if_exists(user):
        return _Account()

    async def stub_close_atomic_full(*args, **kwargs):
        return None

    async def stub_partial_close(*args, **kwargs):
        return None

    async def stub_net_inventory(asset, strike, option_type):
        return 0.0

    async def stub_retry(fn, max_retries=3):
        return await fn()

    monkeypatch.setattr(state, "get_position", stub_get_position)
    monkeypatch.setattr(state, "get_account_if_exists", stub_get_account_if_exists)
    monkeypatch.setattr(state, "close_position_atomic_full", stub_close_atomic_full)
    monkeypatch.setattr(state, "partial_close_position_atomic", stub_partial_close)
    monkeypatch.setattr(state, "net_inventory_at_strike", stub_net_inventory)
    monkeypatch.setattr(state, "with_optimistic_retry", stub_retry)
    monkeypatch.setattr(state, "clear_mark_samples", lambda *a, **kw: None)

    book = _make_book(hedge_engine)
    return await book.close_position(
        position_id=position.id, spot=100_000.0, sigma=0.5,
        execution_mark=execution_mark,
    )


# ── Long close: exit_mark = bid - hedge_per_unit ──


class TestLongCloseSubtractsHedgeCost:
    """User sells back → receives bid minus the cost of unwinding the
    protocol's hedge perp."""

    @pytest.mark.asyncio
    async def test_exit_mark_drops_by_hedge_per_unit(self, monkeypatch):
        # bid=95, hedge total_cost=$3 over size=1 → hedge_per_unit=$3
        # Expected exit_mark = 95 - 3 = 92
        hedge = _FixedCostHedge(total_cost=3.0)
        pos = _stub_position(is_long=True, delta=0.4, size=1.0)
        result = await _close_with_mocks(monkeypatch, position=pos, hedge_engine=hedge)

        assert result["exit_mark"] == pytest.approx(92.0)

    @pytest.mark.asyncio
    async def test_exit_mark_floors_at_zero(self, monkeypatch):
        """If hedge cost exceeds bid, exit caps at 0 (can't be negative)."""
        hedge = _FixedCostHedge(total_cost=200.0)  # > bid=95
        pos = _stub_position(is_long=True, delta=0.4, size=1.0)
        result = await _close_with_mocks(monkeypatch, position=pos, hedge_engine=hedge)

        assert result["exit_mark"] == 0.0


# ── Short close: exit_mark = ask + hedge_per_unit ──


class TestShortCloseAddsHedgeCost:
    """User buys back → pays ask plus the cost of unwinding."""

    @pytest.mark.asyncio
    async def test_exit_mark_increases_by_hedge_per_unit(self, monkeypatch):
        # ask=100, hedge total_cost=$2.5 → exit_mark = 100 + 2.5 = 102.5
        hedge = _FixedCostHedge(total_cost=2.5)
        pos = _stub_position(is_long=False, delta=0.4, size=1.0)
        result = await _close_with_mocks(monkeypatch, position=pos, hedge_engine=hedge)

        assert result["exit_mark"] == pytest.approx(102.5)


# ── Cost-estimate side direction ──


class TestCostEstimateUsesCloseSideNotOpenSide:
    """The hedge cost on close is for the OPPOSITE perp action than the
    open. estimate_hedge_cost takes a delta_amount whose sign determines
    which side of the orderbook is walked. The close path must pass the
    opposite-sign delta_amount from the open."""

    @pytest.mark.asyncio
    async def test_long_call_close_passes_negative_delta_amount(self, monkeypatch):
        """Long call open: protocol BUYS perp → delta_amount > 0.
        Long call close: protocol SELLS perp → delta_amount < 0."""
        hedge = _FixedCostHedge(total_cost=3.0)
        pos = _stub_position(is_long=True, option_type="call", delta=0.4, size=1.0)
        await _close_with_mocks(monkeypatch, position=pos, hedge_engine=hedge)

        # delta_amount for the cost estimate should be negative — close
        # is the reverse side of the open's hedge.
        assert len(hedge.estimate_calls) == 1
        assert hedge.estimate_calls[0] < 0, (
            f"Long call close should pass negative delta_amount to "
            f"estimate_hedge_cost (the SELL side); got "
            f"{hedge.estimate_calls[0]}"
        )

    @pytest.mark.asyncio
    async def test_short_call_close_passes_positive_delta_amount(self, monkeypatch):
        """Short call open: protocol SELLS perp → delta_amount < 0.
        Short call close: protocol BUYS perp → delta_amount > 0."""
        hedge = _FixedCostHedge(total_cost=3.0)
        pos = _stub_position(is_long=False, option_type="call", delta=0.4, size=1.0)
        await _close_with_mocks(monkeypatch, position=pos, hedge_engine=hedge)

        assert hedge.estimate_calls[0] > 0


# ── Failure modes ──


class TestHedgeUnavailableFallsBackToRawQuote:
    """If the orderbook is too thin to estimate hedge cost, available
    is False — we use the raw quote rather than refusing to close.
    Better UX than blocking exits."""

    @pytest.mark.asyncio
    async def test_unavailable_uses_raw_bid_for_long(self, monkeypatch):
        hedge = _FixedCostHedge(total_cost=10.0, available=False)
        pos = _stub_position(is_long=True, delta=0.4, size=1.0)
        result = await _close_with_mocks(monkeypatch, position=pos, hedge_engine=hedge)

        assert result["exit_mark"] == pytest.approx(95.0)  # raw bid

    @pytest.mark.asyncio
    async def test_estimate_exception_falls_back_to_raw_quote(self, monkeypatch):
        class _ThrowingHedge:
            async def estimate_hedge_cost(self, asset, delta_amount):
                raise RuntimeError("Pacifica API down")

            async def unwind_hedge(self, *args, **kwargs):
                return None

        pos = _stub_position(is_long=True, delta=0.4, size=1.0)
        result = await _close_with_mocks(monkeypatch, position=pos,
                                         hedge_engine=_ThrowingHedge())
        # Falls back to raw bid — exception is logged but doesn't fail close.
        assert result["exit_mark"] == pytest.approx(95.0)


class TestExecutionMarkOverridesQuote:
    """When the caller provides execution_mark explicitly (e.g. specific
    exit price), the hedge-cost adjustment is NOT applied. The caller
    has decided the exit price; we honor it."""

    @pytest.mark.asyncio
    async def test_user_provided_execution_mark_unchanged(self, monkeypatch):
        hedge = _FixedCostHedge(total_cost=5.0)
        pos = _stub_position(is_long=True, delta=0.4, size=1.0)
        result = await _close_with_mocks(
            monkeypatch, position=pos, hedge_engine=hedge,
            execution_mark=88.0,
        )

        # No hedge adjustment — exit_mark equals what the caller passed.
        assert result["exit_mark"] == pytest.approx(88.0)
        # And no estimate_hedge_cost call was made.
        assert hedge.estimate_calls == []


class TestNoHedgeEngineSkipsAdjustment:
    """OptionsBook can be constructed with hedge_engine=None during
    initial wiring or in tests. Closes must still work — no adjustment
    applied."""

    @pytest.mark.asyncio
    async def test_none_hedge_engine_uses_raw_quote(self, monkeypatch):
        pos = _stub_position(is_long=True, delta=0.4, size=1.0)
        result = await _close_with_mocks(monkeypatch, position=pos, hedge_engine=None)

        assert result["exit_mark"] == pytest.approx(95.0)


# ── Source contract ──


class TestSourceContract:
    """Pin the structural change so a future refactor can't silently
    drop the symmetric hedge-cost pass-through."""

    def test_close_position_calls_estimate_hedge_cost(self):
        src = inspect.getsource(OptionsBook.close_position)
        assert "estimate_hedge_cost" in src, (
            "close_position must estimate hedge cost on the quote-derived "
            "exit_mark path (audit fix 5)."
        )

    def test_long_close_subtracts_hedge_cost(self):
        src = inspect.getsource(OptionsBook.close_position)
        # Long path: exit_mark - hedge_per_unit
        assert "exit_mark - hedge_per_unit" in src

    def test_short_close_adds_hedge_cost(self):
        src = inspect.getsource(OptionsBook.close_position)
        # Short path: exit_mark + hedge_per_unit
        assert "exit_mark + hedge_per_unit" in src

    def test_adjustment_only_when_execution_mark_is_none(self):
        """The hedge-cost adjustment must live INSIDE the
        `if exit_mark is None:` branch, not unconditionally."""
        src = inspect.getsource(OptionsBook.close_position)
        none_branch_idx = src.find("if exit_mark is None:")
        estimate_idx = src.find("estimate_hedge_cost")
        # Both must exist and estimate must be inside the branch.
        assert none_branch_idx > 0 and estimate_idx > 0
        assert estimate_idx > none_branch_idx, (
            "Hedge-cost adjustment must be inside the quote-derived "
            "branch — caller-provided execution_mark is honored as-is."
        )
