"""Per-symbol asyncio.Lock around the perp-position read-modify-write.

Closes the race surfaced in the hedge_engine.py audit: check_and_rebalance
and unwind_hedge both do `state.get_perp_position` → await order → write
across an event-loop yield, so without serialization a concurrent unwind
during a periodic rebalance can lose the rebalance's update.

Tests use asyncio.Event coordination rather than wall-clock timing — that
makes the serialization assertion deterministic on slow CI.
"""

from __future__ import annotations

import asyncio
import inspect

import pytest

from engine.hedge_engine import HedgeEngine


def _make_engine() -> HedgeEngine:
    """Construct a HedgeEngine without __init__ — we only exercise the
    locking surface, not the full hedge logic. Bypassing __init__ avoids
    a Pacifica client requirement."""
    h = HedgeEngine.__new__(HedgeEngine)
    h._symbol_locks = {}
    h._risk_engine = None
    h._last_hedge_ts = {}
    return h


class TestLockIdentity:
    def test_same_symbol_returns_same_lock(self):
        h = _make_engine()
        assert h._lock_for("BTC") is h._lock_for("BTC")

    def test_different_symbols_return_different_locks(self):
        h = _make_engine()
        assert h._lock_for("BTC") is not h._lock_for("ETH")

    def test_lazy_lock_creation(self):
        h = _make_engine()
        # Initially empty.
        assert "BTC" not in h._symbol_locks
        h._lock_for("BTC")
        assert "BTC" in h._symbol_locks
        # ETH still not created.
        assert "ETH" not in h._symbol_locks


class TestCheckAndRebalanceSerializes:
    """The actual race fix: two concurrent calls for the same symbol must
    NOT both enter the critical section. Verified via Event coordination —
    if the lock is broken, the second task enters before the first
    releases, and the assertion fails deterministically."""

    @pytest.mark.asyncio
    async def test_same_symbol_calls_do_not_overlap(self, monkeypatch):
        h = _make_engine()
        first_in = asyncio.Event()
        first_can_proceed = asyncio.Event()
        second_in = asyncio.Event()

        call_count = {"n": 0}

        async def fake_locked(symbol):
            if call_count["n"] == 0:
                call_count["n"] += 1
                first_in.set()
                # Hold the critical section open until we release it.
                await first_can_proceed.wait()
            else:
                second_in.set()
            return None

        monkeypatch.setattr(h, "_check_and_rebalance_locked", fake_locked)

        task1 = asyncio.create_task(h.check_and_rebalance("BTC"))
        task2 = asyncio.create_task(h.check_and_rebalance("BTC"))

        # Wait for task 1 to acquire the lock and enter the critical section.
        await asyncio.wait_for(first_in.wait(), timeout=1.0)

        # Yield to the event loop. Without the lock, task 2 would have
        # entered _locked by now and set second_in. With the lock, it's
        # blocked on acquire.
        for _ in range(5):
            await asyncio.sleep(0)
        assert not second_in.is_set(), (
            "Task 2 entered critical section while task 1 was still inside "
            "— per-symbol lock is not serializing concurrent calls."
        )

        # Release task 1; task 2 should now proceed.
        first_can_proceed.set()
        await asyncio.wait_for(task1, timeout=1.0)
        await asyncio.wait_for(task2, timeout=1.0)
        assert second_in.is_set()

    @pytest.mark.asyncio
    async def test_different_symbols_do_not_block_each_other(self, monkeypatch):
        """Locking is per-symbol — BTC and ETH hedging stay parallel."""
        h = _make_engine()
        btc_in = asyncio.Event()
        eth_in = asyncio.Event()
        btc_can_proceed = asyncio.Event()

        async def fake_locked(symbol):
            if symbol == "BTC":
                btc_in.set()
                await btc_can_proceed.wait()
            else:
                eth_in.set()
            return None

        monkeypatch.setattr(h, "_check_and_rebalance_locked", fake_locked)

        task_btc = asyncio.create_task(h.check_and_rebalance("BTC"))
        task_eth = asyncio.create_task(h.check_and_rebalance("ETH"))

        # BTC enters its critical section and blocks.
        await asyncio.wait_for(btc_in.wait(), timeout=1.0)

        # ETH should run independently (different lock) — must enter even
        # though BTC's critical section is still held open.
        await asyncio.wait_for(eth_in.wait(), timeout=1.0)

        btc_can_proceed.set()
        await asyncio.wait_for(task_btc, timeout=1.0)
        await asyncio.wait_for(task_eth, timeout=1.0)


class TestUnwindHedgeAlsoSerializes:
    """unwind_hedge shares the same lock as check_and_rebalance — that's
    the race we're closing. Both must use _lock_for(symbol)."""

    @pytest.mark.asyncio
    async def test_unwind_blocks_on_concurrent_check(self, monkeypatch):
        h = _make_engine()
        check_in = asyncio.Event()
        check_can_proceed = asyncio.Event()
        unwind_in = asyncio.Event()

        async def fake_check_locked(symbol):
            check_in.set()
            await check_can_proceed.wait()
            return None

        async def fake_unwind_locked(symbol, size):
            unwind_in.set()
            return None

        monkeypatch.setattr(h, "_check_and_rebalance_locked", fake_check_locked)
        monkeypatch.setattr(h, "_unwind_hedge_locked", fake_unwind_locked)

        task_check = asyncio.create_task(h.check_and_rebalance("BTC"))
        # Make sure check has acquired the lock first.
        await asyncio.wait_for(check_in.wait(), timeout=1.0)

        task_unwind = asyncio.create_task(h.unwind_hedge("BTC", 0.5))

        # Yield; unwind should be blocked on the lock.
        for _ in range(5):
            await asyncio.sleep(0)
        assert not unwind_in.is_set(), (
            "Unwind entered critical section while check was inside — "
            "the two paths are sharing state but not the lock."
        )

        check_can_proceed.set()
        await asyncio.wait_for(task_check, timeout=1.0)
        await asyncio.wait_for(task_unwind, timeout=1.0)
        assert unwind_in.is_set()

    @pytest.mark.asyncio
    async def test_unwind_skips_lock_for_zero_size(self, monkeypatch):
        """The early-return for tiny size is intentionally outside the
        lock — no state is touched, so no serialization is needed.
        Verifies the wrapper doesn't grab the lock unnecessarily for
        no-op calls."""
        h = _make_engine()
        called = {"locked": False}

        async def fake_unwind_locked(symbol, size):
            called["locked"] = True
            return None

        monkeypatch.setattr(h, "_unwind_hedge_locked", fake_unwind_locked)

        result = await h.unwind_hedge("BTC", 1e-12)
        assert result is None
        assert called["locked"] is False
        # And the lock was never even created — confirms no acquire happened.
        assert "BTC" not in h._symbol_locks


class TestSourceContractsAreLoadBearing:
    """Source-inspection guard so future refactors don't accidentally
    drop the lock-acquire wrapper. The lock is the entire point of
    these public methods existing alongside the _locked helpers."""

    def test_check_and_rebalance_acquires_lock(self):
        src = inspect.getsource(HedgeEngine.check_and_rebalance)
        assert "self._lock_for(symbol)" in src
        assert "_check_and_rebalance_locked" in src

    def test_unwind_hedge_acquires_lock(self):
        src = inspect.getsource(HedgeEngine.unwind_hedge)
        assert "self._lock_for(symbol)" in src
        assert "_unwind_hedge_locked" in src
