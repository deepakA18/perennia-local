"""Audit-fix tests for items 4a + 4b:

  4a — close_position now does an inline hedge_engine.unwind_hedge after
       the atomic close commits. Reduces the unhedged window from
       ~7.5s (rebalance loop worst case) to ~500ms (perp order latency)
       on close events. If the inline unwind fails, the rebalance loop
       is the fallback — the close itself is not affected.

  4b — _hedge_loop sleep interval reduced from 5.0s to 1.0s. Makes the
       fallback loop responsive enough that drift between close events
       (mark moves, gamma drift on open positions) gets corrected
       within ~2s instead of ~7.5s worst-case.

Behavior tests use the same construct-via-__new__ pattern as the
prior options_book tests. Source-inspection tests guard against silent
regression of the structural changes.
"""

from __future__ import annotations

import inspect

import pytest

import api.main as api_main
import engine.state as state
from engine.options_book import OptionsBook


# ── 4a: inline unwind_hedge in close_position ──


class _RecordingHedge:
    """Records every unwind_hedge call. Configurable result/exception."""

    def __init__(self, *, result=object(), exc: Exception | None = None):
        self.calls: list[tuple[str, float]] = []
        self._result = result if result is not object() else {"ok": True}
        self._exc = exc

    async def unwind_hedge(self, symbol: str, size: float):
        self.calls.append((symbol, size))
        if self._exc is not None:
            raise self._exc
        return self._result


class _StubQuoteEngine:
    class _VolSurface:
        def get_vol(self, strike, spot):
            return 0.5

    vol_surface = _VolSurface()
    _inventory: dict = {}

    def update_inventory(self, *args, **kwargs):
        pass

    def quote(self, asset, strike, spot, option_type, **kwargs):
        class _Q:
            ask = 100.0
            bid = 95.0
        return _Q()


def _stub_position(*, position_id="pos-1", asset="BTC", strike=100_000.0,
                   option_type="call", is_long=True, size=1.0,
                   delta=0.4, version=1):
    class _P:
        id = position_id
        user = "alice"
        status = "open"

    p = _P()
    p.asset = asset
    p.strike = strike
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
    p.version = version
    return p


def _make_book(hedge_engine) -> OptionsBook:
    book = OptionsBook.__new__(OptionsBook)
    book.hedge_engine = hedge_engine
    book.risk_engine = None  # close_position doesn't use risk_engine directly
    book.quote_engine = _StubQuoteEngine()
    book.r = 0.0
    book.f = 1 / 8760
    return book


async def _close_with_full_mocks(monkeypatch, *, position, hedge_engine):
    """Run a full close through close_position with all state calls mocked."""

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

    # with_optimistic_retry just runs the function once — no retry simulation.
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
        execution_mark=100.0,
    )


class TestUnwindFormula:
    """The unwind_size passed to hedge_engine.unwind_hedge must equal
    sign × pos.delta × size_to_close. Verified across the four position
    shapes (long/short × call/put)."""

    @pytest.mark.asyncio
    async def test_long_call_close_unwind_is_positive_delta_size(self, monkeypatch):
        """User long call, delta=+0.4, size=1.0. State.net_delta drops
        by +0.4 on close, so perp must drop by +0.4 → SELL → unwind_size > 0."""
        hedge = _RecordingHedge()
        pos = _stub_position(is_long=True, option_type="call", delta=0.4, size=1.0)
        result = await _close_with_full_mocks(monkeypatch, position=pos, hedge_engine=hedge)

        assert hedge.calls == [("BTC", pytest.approx(0.4))]
        assert result["hedge_unwound"] is True

    @pytest.mark.asyncio
    async def test_short_call_close_unwind_is_negative(self, monkeypatch):
        """User short call, delta=+0.4, size=1.0. Sign is -1 (short).
        unwind_size = -1 × 0.4 × 1 = -0.4 → BUY perp."""
        hedge = _RecordingHedge()
        pos = _stub_position(is_long=False, option_type="call", delta=0.4, size=1.0)
        result = await _close_with_full_mocks(monkeypatch, position=pos, hedge_engine=hedge)

        assert hedge.calls == [("BTC", pytest.approx(-0.4))]
        assert result["hedge_unwound"] is True

    @pytest.mark.asyncio
    async def test_long_put_close_unwind_uses_negative_delta(self, monkeypatch):
        """User long put, delta=-0.4 (option delta is negative for puts).
        unwind_size = +1 × -0.4 × 1 = -0.4 → BUY perp."""
        hedge = _RecordingHedge()
        pos = _stub_position(is_long=True, option_type="put", delta=-0.4, size=1.0)
        result = await _close_with_full_mocks(monkeypatch, position=pos, hedge_engine=hedge)

        assert hedge.calls == [("BTC", pytest.approx(-0.4))]

    @pytest.mark.asyncio
    async def test_short_put_close_unwind_is_positive(self, monkeypatch):
        """User short put, delta=-0.4. unwind_size = -1 × -0.4 × 1 = +0.4."""
        hedge = _RecordingHedge()
        pos = _stub_position(is_long=False, option_type="put", delta=-0.4, size=1.0)
        result = await _close_with_full_mocks(monkeypatch, position=pos, hedge_engine=hedge)

        assert hedge.calls == [("BTC", pytest.approx(0.4))]

    @pytest.mark.asyncio
    async def test_unwind_scales_with_size(self, monkeypatch):
        """Doubling size doubles unwind."""
        hedge = _RecordingHedge()
        pos = _stub_position(is_long=True, option_type="call", delta=0.5, size=2.5)
        await _close_with_full_mocks(monkeypatch, position=pos, hedge_engine=hedge)

        assert hedge.calls == [("BTC", pytest.approx(1.25))]


class TestUnwindFailureDoesNotFailClose:
    """If the inline unwind raises or returns None, the close itself
    must still succeed. Rebalance loop is the fallback."""

    @pytest.mark.asyncio
    async def test_unwind_raises_close_still_succeeds(self, monkeypatch):
        hedge = _RecordingHedge(exc=RuntimeError("Pacifica down"))
        pos = _stub_position(is_long=True, delta=0.4)
        result = await _close_with_full_mocks(monkeypatch, position=pos, hedge_engine=hedge)

        assert result["closed_size"] == pytest.approx(1.0)
        assert result["hedge_unwound"] is False, (
            "hedge_unwound must reflect that the unwind failed"
        )

    @pytest.mark.asyncio
    async def test_unwind_returns_none_means_unwound_false(self, monkeypatch):
        """unwind_hedge returns None on zero-fill / order rejection. The
        flag must reflect that, not blindly assume success."""
        hedge = _RecordingHedge(result=None)
        pos = _stub_position(is_long=True, delta=0.4)
        result = await _close_with_full_mocks(monkeypatch, position=pos, hedge_engine=hedge)

        assert result["hedge_unwound"] is False


class TestSkipUnwindWhenNoOp:
    """Avoid acquiring the per-symbol lock for cases where there's
    nothing to unwind."""

    @pytest.mark.asyncio
    async def test_zero_delta_skips_unwind(self, monkeypatch):
        """A position with delta=0 (e.g. a deep-OTM option that's lost
        all delta) doesn't need a hedge unwind."""
        hedge = _RecordingHedge()
        pos = _stub_position(delta=0.0)
        result = await _close_with_full_mocks(monkeypatch, position=pos, hedge_engine=hedge)

        assert hedge.calls == []
        assert result["hedge_unwound"] is False

    @pytest.mark.asyncio
    async def test_no_hedge_engine_skips_unwind_cleanly(self, monkeypatch):
        """OptionsBook can be constructed with hedge_engine=None (e.g.
        for testing or during initial wiring). close_position must not
        crash."""
        pos = _stub_position(is_long=True, delta=0.4)
        result = await _close_with_full_mocks(monkeypatch, position=pos, hedge_engine=None)
        # hedge_engine is None → no unwind attempt, flag is False.
        assert result["hedge_unwound"] is False


class TestUnwindSourceContract:
    """Pin the structural changes so a future refactor can't silently
    drop the inline unwind."""

    def test_close_position_calls_unwind_hedge(self):
        src = inspect.getsource(OptionsBook.close_position)
        assert "unwind_hedge" in src, (
            "close_position must do an inline unwind after the close "
            "commits (audit fix 4a)."
        )

    def test_close_position_skips_unwind_for_tiny_size(self):
        """The skip guard prevents acquiring the per-symbol asyncio.Lock
        for no-op unwinds."""
        src = inspect.getsource(OptionsBook.close_position)
        assert 'abs(r["unwind_size"]) > 1e-10' in src or 'abs(r["unwind_size"]) >' in src

    def test_unwind_failure_logs_at_warning_level(self):
        """Silent swallow would defeat the purpose. Must log so operators
        see when the inline unwind isn't working."""
        src = inspect.getsource(OptionsBook.close_position)
        # We expect a logger.warning around the unwind try/except.
        assert "logger.warning" in src

    def test_hedge_unwound_flag_reflects_unwind_result(self):
        """The return dict's hedge_unwound must depend on the actual
        unwind outcome, not a hardcoded value."""
        src = inspect.getsource(OptionsBook.close_position)
        # Must NOT have the old `"hedge_unwound": False` hardcoded string.
        # Now it should be `"hedge_unwound": hedge_unwound` (the variable).
        assert '"hedge_unwound": hedge_unwound' in src


# ── 4b: hedge loop sleep interval ──


class TestHedgeLoopInterval:
    def test_loop_sleeps_one_second(self):
        """5s → 1s tightens detection of drift events the inline unwind
        can't catch (mark moves, gamma drift on open positions, hedge
        order failures from the inline path)."""
        src = inspect.getsource(api_main._hedge_loop)
        # Must not contain the old 5s sleep.
        assert "asyncio.sleep(5.0)" not in src, (
            "_hedge_loop should no longer sleep 5s — audit fix 4b "
            "tightened to 1s."
        )
        assert "asyncio.sleep(1.0)" in src, (
            "_hedge_loop must sleep 1.0s for sub-2s drift response."
        )
