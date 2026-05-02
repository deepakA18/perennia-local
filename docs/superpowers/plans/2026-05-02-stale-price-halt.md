# Stale-Price Hard Halt Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Replace the GBM price simulator that writes random-walk fake prices into the spot cache with a hard halt mechanism. When the Pacifica feed is stale beyond a threshold, the system halts trading instead of fabricating prices.

**Architecture:** Three coordinated changes in one cycle. (1) `RiskEngine.is_halted` extends from a single vol-spike timestamp to OR-of-two timestamps (vol-spike + stale-data), with a new `arm_stale_data_halt(cooldown)` method. (2) `_price_sim_loop` is deleted; a new `_stale_price_watcher_loop` of the same shape arms the halt instead of writing fake prices. (3) Background loops (risk/hedge/funding) gain an `is_halted` short-circuit at the top.

**Tech Stack:** Python 3.11, pytest, asyncio, FastAPI. Test command: `make test` (= `PYTHONPATH=. uv run --python 3.11 python -m pytest tests/ -v`).

**Spec:** [docs/superpowers/specs/2026-05-02-stale-price-halt-design.md](../specs/2026-05-02-stale-price-halt-design.md)

**No-commit constraint:** Per user instruction, this plan does **not** create git commits. Each task ends with a checkpoint that verifies state without committing.

**Testing strategy note:** Same constraint as bugs #1 and #2 — no DB-backed unit-test fixture exists. Verification strategy: (a) `RiskEngine` halt state machine is in-memory and unit-testable with `monkeypatch` on `time.time()`; (b) `_detect_stale_assets` is extracted as a pure function and exhaustively tested; (c) the watcher loop's asyncio body is verified by inspection; (d) a smoke test drives the watcher's iteration logic manually (no `asyncio.sleep`) to verify the halt lifecycle end-to-end. Background-loop halt gates are one-line short-circuits and are verified by inspection.

---

## File Structure

| File | Action | Responsibility |
| --- | --- | --- |
| `engine/risk_engine.py` | **Modify** | Add `HaltReason` enum, `_stale_data_halt_until` field, `arm_stale_data_halt` method, `halt_reasons` property; update `is_halted` to OR both timestamps; update `get_risk_summary` to expose `halt_reasons`. |
| `api/main.py` | **Modify** | Delete `_price_sim_loop`; add `_stale_price_watcher_loop` and `_detect_stale_assets` helper; rewire the lifespan task spawn; add `is_halted` short-circuits to `_risk_loop`, `_hedge_loop`, `_funding_loop`. |
| `engine/options_book.py` | **Modify** | Update halt error message in `open_position` to include active halt reasons. |
| `engine/order_engine.py` | **Modify** | Update halt rejection messages to include active halt reasons. |
| `tests/test_halt_state.py` | **Create** | Unit tests for the halt state machine, the `_detect_stale_assets` pure function, and the watcher iteration smoke test. |

Cascade triage may modify other test files if any assert on halt error strings or `is_halted` semantics. None expected based on bug #1/#2 cascade outcomes.

---

## Task 1: Halt state machine in `RiskEngine`

**Files:**
- Modify: `engine/risk_engine.py:80` (add field), `engine/risk_engine.py:374-376` (`is_halted` property), `engine/risk_engine.py:440-455` (`get_risk_summary`).
- Create: `tests/test_halt_state.py`.

Add the second halt timestamp, the new `arm_stale_data_halt` method, the `halt_reasons` property, and update `is_halted` to OR both deadlines. Tests verify the state machine transitions.

- [ ] **Step 1: Write failing tests for the state machine**

Create `tests/test_halt_state.py`:

```python
"""Unit tests for RiskEngine halt state machine.

The halt state machine has two independent halt deadlines (vol-spike, stale-data)
and a derived is_halted boolean. These tests pin the transitions, composition,
and cooldown semantics.
"""

import time

import pytest

from engine.risk_engine import HaltReason, RiskConfig, RiskEngine


@pytest.fixture
def risk_engine() -> RiskEngine:
    return RiskEngine(config=RiskConfig())


@pytest.fixture
def fixed_time(monkeypatch: pytest.MonkeyPatch):
    """Lets a test set time.time() to a controlled value."""
    state = {"now": 1_000_000.0}

    def fake_time() -> float:
        return state["now"]

    monkeypatch.setattr(time, "time", fake_time)

    class Clock:
        def set(self, t: float) -> None:
            state["now"] = t
        def advance(self, dt: float) -> None:
            state["now"] += dt

    return Clock()


class TestHaltStateMachineFreshInit:
    def test_fresh_engine_is_not_halted(self, risk_engine):
        assert risk_engine.is_halted is False

    def test_fresh_engine_has_no_halt_reasons(self, risk_engine):
        assert risk_engine.halt_reasons == []


class TestStaleDataHalt:
    def test_arm_stale_data_halt_makes_engine_halted(self, risk_engine, fixed_time):
        risk_engine.arm_stale_data_halt(cooldown=10.0)
        assert risk_engine.is_halted is True
        assert HaltReason.STALE_DATA in risk_engine.halt_reasons

    def test_stale_data_halt_clears_after_cooldown_without_re_arm(
        self, risk_engine, fixed_time,
    ):
        risk_engine.arm_stale_data_halt(cooldown=10.0)
        assert risk_engine.is_halted is True

        fixed_time.advance(11.0)  # past cooldown deadline
        assert risk_engine.is_halted is False
        assert HaltReason.STALE_DATA not in risk_engine.halt_reasons

    def test_repeated_arm_extends_until(self, risk_engine, fixed_time):
        """Each watcher tick observing stale data should refresh the deadline."""
        risk_engine.arm_stale_data_halt(cooldown=10.0)
        fixed_time.advance(8.0)  # halt still active (deadline at +10)
        assert risk_engine.is_halted is True

        risk_engine.arm_stale_data_halt(cooldown=10.0)  # re-arm at now+10
        fixed_time.advance(8.0)  # 8s after re-arm; deadline now at +18 from original
        assert risk_engine.is_halted is True

        fixed_time.advance(3.0)  # 11s after the second arm
        assert risk_engine.is_halted is False


class TestVolSpikeHaltStillWorks:
    """Regression coverage — the existing vol-spike halt mechanism must not
    be broken by adding the stale-data halt."""

    def test_vol_spike_arms_halt(self, risk_engine, fixed_time):
        risk_engine._vol_halt_until = time.time() + 10.0
        assert risk_engine.is_halted is True
        assert HaltReason.VOL_SPIKE in risk_engine.halt_reasons

    def test_vol_spike_clears_after_until(self, risk_engine, fixed_time):
        risk_engine._vol_halt_until = time.time() + 10.0
        fixed_time.advance(11.0)
        assert risk_engine.is_halted is False


class TestHaltComposition:
    def test_either_reason_active_means_halted(self, risk_engine, fixed_time):
        risk_engine._vol_halt_until = time.time() + 10.0
        # No stale-data arm; only vol-spike active.
        assert risk_engine.is_halted is True

        risk_engine = RiskEngine(config=RiskConfig())
        risk_engine.arm_stale_data_halt(cooldown=10.0)
        # No vol-spike arm; only stale-data active.
        assert risk_engine.is_halted is True

    def test_both_reasons_listed_when_both_active(self, risk_engine, fixed_time):
        risk_engine._vol_halt_until = time.time() + 10.0
        risk_engine.arm_stale_data_halt(cooldown=10.0)
        reasons = risk_engine.halt_reasons
        assert HaltReason.VOL_SPIKE in reasons
        assert HaltReason.STALE_DATA in reasons

    def test_one_reason_lifts_other_persists(self, risk_engine, fixed_time):
        risk_engine._vol_halt_until = time.time() + 5.0
        risk_engine.arm_stale_data_halt(cooldown=20.0)

        fixed_time.advance(10.0)  # vol-spike expired (deadline at +5), stale still alive (at +20)
        assert risk_engine.is_halted is True
        assert HaltReason.VOL_SPIKE not in risk_engine.halt_reasons
        assert HaltReason.STALE_DATA in risk_engine.halt_reasons

    def test_both_reasons_clear(self, risk_engine, fixed_time):
        risk_engine._vol_halt_until = time.time() + 5.0
        risk_engine.arm_stale_data_halt(cooldown=10.0)
        fixed_time.advance(11.0)
        assert risk_engine.is_halted is False
        assert risk_engine.halt_reasons == []
```

- [ ] **Step 2: Run, expect ImportError on `HaltReason`**

Run: `PYTHONPATH=. uv run --python 3.11 python -m pytest tests/test_halt_state.py -v 2>&1 | tail -10`
Expected: FAIL — `ImportError: cannot import name 'HaltReason' from 'engine.risk_engine'`.

- [ ] **Step 3: Add `HaltReason` enum and `_stale_data_halt_until` field**

Edit `engine/risk_engine.py`. Add the enum near the existing `AccountMarginState` import (or define it inline, alongside `RiskAlert`). Find the imports and class definitions near the top of the file:

```python
from enum import Enum


class HaltReason(str, Enum):
    VOL_SPIKE = "vol_spike"
    STALE_DATA = "stale_data"
```

Then in `RiskEngine.__init__` (around line 80), add the new field:

```python
    def __init__(
        self,
        config: RiskConfig | None = None,
        r: float = DEFAULT_RISK_FREE_RATE,
        f: float = DEFAULT_FUNDING_PERIOD,
    ):
        self.config = config or RiskConfig()
        self.r = r
        self.f = f
        self._risk_events: list[RiskEvent] = []
        self._vol_halt_until: float = 0.0
        self._stale_data_halt_until: float = 0.0     # ← new
        self._last_ewma_vol: float = 0.60
```

- [ ] **Step 4: Update `is_halted` property and add `halt_reasons` + `arm_stale_data_halt`**

Find the existing `is_halted` property (around line 374-376):

```python
    @property
    def is_halted(self) -> bool:
        return time.time() < self._vol_halt_until
```

Replace with:

```python
    @property
    def is_halted(self) -> bool:
        return time.time() < max(self._vol_halt_until, self._stale_data_halt_until)

    @property
    def halt_reasons(self) -> list[HaltReason]:
        now = time.time()
        reasons: list[HaltReason] = []
        if now < self._vol_halt_until:
            reasons.append(HaltReason.VOL_SPIKE)
        if now < self._stale_data_halt_until:
            reasons.append(HaltReason.STALE_DATA)
        return reasons

    def arm_stale_data_halt(self, *, cooldown: float) -> None:
        """Re-arm the stale-data halt deadline. Called by the watcher loop each
        tick where any asset is observed stale. The deadline expires `cooldown`
        seconds after the last call — so a fresh tick (no call) lets it lapse.
        """
        self._stale_data_halt_until = time.time() + cooldown
```

- [ ] **Step 5: Run halt-state tests, expect green**

Run: `PYTHONPATH=. uv run --python 3.11 python -m pytest tests/test_halt_state.py -v 2>&1 | tail -25`
Expected: all classes pass — `TestHaltStateMachineFreshInit`, `TestStaleDataHalt`, `TestVolSpikeHaltStillWorks`, `TestHaltComposition`. ~14 tests.

- [ ] **Step 6: Update `get_risk_summary` to expose `halt_reasons`**

Find `get_risk_summary` (around line 440-455). Replace:

```python
            "is_halted": self.is_halted,
            "halt_remaining_seconds": max(0.0, self._vol_halt_until - time.time()),
```

with:

```python
            "is_halted": self.is_halted,
            "halt_reasons": [r.value for r in self.halt_reasons],
            "halt_remaining_seconds": max(
                0.0,
                max(self._vol_halt_until, self._stale_data_halt_until) - time.time(),
            ),
```

- [ ] **Step 7: Run full suite**

Run: `PYTHONPATH=. uv run --python 3.11 python -m pytest tests/ 2>&1 | tail -5`
Expected: all green; baseline (1129 from bug #2) plus 14 new halt-state tests = ~1143 passed.

- [ ] **Step 8: Checkpoint**

```bash
git status --short
git diff --stat engine/risk_engine.py
```
**Do not commit.**

---

## Task 2: `_detect_stale_assets` pure helper + tests

**Files:**
- Modify: `api/main.py` (add the helper function near the watcher loop placement).
- Modify: `tests/test_halt_state.py` (append tests).

The watcher's decision logic is pure: given last-update timestamps, current time, and threshold, return the list of stale assets. Extract as a top-level helper to make it unit-testable without an asyncio loop.

- [ ] **Step 1: Write failing tests in `tests/test_halt_state.py`**

Append to `tests/test_halt_state.py`:

```python
from api.main import _detect_stale_assets


class TestDetectStaleAssets:
    def test_empty_dict_returns_empty(self):
        assert _detect_stale_assets({}, now=1000.0, threshold=60.0) == []

    def test_all_fresh(self):
        # All assets updated 10s ago; threshold is 60s.
        result = _detect_stale_assets(
            {"BTC": 990.0, "ETH": 990.0}, now=1000.0, threshold=60.0,
        )
        assert result == []

    def test_one_stale(self):
        # BTC fresh, ETH stale.
        result = _detect_stale_assets(
            {"BTC": 990.0, "ETH": 100.0}, now=1000.0, threshold=60.0,
        )
        assert result == ["ETH"]

    def test_at_threshold_boundary_not_stale(self):
        # Exactly at threshold: NOT stale (strict greater-than).
        result = _detect_stale_assets(
            {"BTC": 940.0}, now=1000.0, threshold=60.0,
        )
        assert result == []

    def test_just_past_threshold_is_stale(self):
        result = _detect_stale_assets(
            {"BTC": 939.999}, now=1000.0, threshold=60.0,
        )
        assert result == ["BTC"]

    def test_returns_all_stale(self):
        result = _detect_stale_assets(
            {"BTC": 100.0, "ETH": 100.0, "SOL": 100.0}, now=1000.0, threshold=60.0,
        )
        assert sorted(result) == ["BTC", "ETH", "SOL"]
```

- [ ] **Step 2: Run, expect ImportError**

Run: `PYTHONPATH=. uv run --python 3.11 python -m pytest tests/test_halt_state.py::TestDetectStaleAssets -v 2>&1 | tail -10`
Expected: FAIL — `ImportError: cannot import name '_detect_stale_assets' from 'api.main'`.

- [ ] **Step 3: Add the helper to `api/main.py`**

Edit `api/main.py`. Add the helper function — place it just before `_price_sim_loop` (which we'll delete in Task 3) so the diff is local:

Find the line `async def _price_sim_loop(` (around line 281). Insert above:

```python
def _detect_stale_assets(
    last_exchange_update: dict[str, float],
    now: float,
    threshold: float,
) -> list[str]:
    """Return symbols whose last update is older than `threshold` seconds.

    Pure function — used by the stale-price watcher loop. Boundary is strict:
    elapsed exactly == threshold is NOT stale.
    """
    return [
        sym for sym, last in last_exchange_update.items()
        if now - last > threshold
    ]
```

- [ ] **Step 4: Run, expect green**

Run: `PYTHONPATH=. uv run --python 3.11 python -m pytest tests/test_halt_state.py::TestDetectStaleAssets -v 2>&1 | tail -15`
Expected: all 6 tests PASS.

- [ ] **Step 5: Run full suite**

Run: `PYTHONPATH=. uv run --python 3.11 python -m pytest tests/ 2>&1 | tail -5`
Expected: ~1149 passed.

- [ ] **Step 6: Checkpoint**

```bash
git diff --stat api/main.py tests/test_halt_state.py
```
**Do not commit.**

---

## Task 3: Replace `_price_sim_loop` with `_stale_price_watcher_loop`

**Files:**
- Modify: `api/main.py` — delete `_price_sim_loop`, add `_stale_price_watcher_loop`, update lifespan task spawn.
- Modify: `tests/test_halt_state.py` (append smoke test).

This is the central "delete the simulator" change.

- [ ] **Step 1: Write failing smoke test in `tests/test_halt_state.py`**

Append to `tests/test_halt_state.py`:

```python
import asyncio


class TestStalePriceWatcherSmokeTest:
    """Drive the watcher's iteration logic manually — no asyncio.sleep —
    and verify the halt sets and clears across the lifecycle.

    The watcher's body is essentially:
        stale = _detect_stale_assets(...)
        if stale: risk.arm_stale_data_halt(...)
    so we can simulate ticks by calling those two functions directly.
    """

    def test_lifecycle_fresh_to_stale_to_fresh(self, fixed_time):
        risk = RiskEngine(config=RiskConfig())
        last_updates: dict[str, float] = {"BTC": 1_000_000.0}
        threshold = 60.0
        cooldown = 5.0

        # Tick 1: just observed, fresh.
        fixed_time.set(1_000_000.0)
        stale = _detect_stale_assets(last_updates, time.time(), threshold)
        if stale:
            risk.arm_stale_data_halt(cooldown=cooldown)
        assert risk.is_halted is False

        # Tick 2: 30s elapsed, still fresh.
        fixed_time.set(1_000_030.0)
        stale = _detect_stale_assets(last_updates, time.time(), threshold)
        if stale:
            risk.arm_stale_data_halt(cooldown=cooldown)
        assert risk.is_halted is False

        # Tick 3: 100s elapsed (past threshold), now stale → halt arms.
        fixed_time.set(1_000_100.0)
        stale = _detect_stale_assets(last_updates, time.time(), threshold)
        if stale:
            risk.arm_stale_data_halt(cooldown=cooldown)
        assert risk.is_halted is True
        assert HaltReason.STALE_DATA in risk.halt_reasons

        # Tick 4: 5s later, still stale (100s old), halt re-arms.
        fixed_time.set(1_000_105.0)
        stale = _detect_stale_assets(last_updates, time.time(), threshold)
        if stale:
            risk.arm_stale_data_halt(cooldown=cooldown)
        assert risk.is_halted is True

        # Feed recovers: timestamp updated to current time.
        last_updates["BTC"] = 1_000_106.0
        fixed_time.set(1_000_106.0)
        stale = _detect_stale_assets(last_updates, time.time(), threshold)
        # No re-arm, but the deadline (1_000_105+5 = 1_000_110) hasn't expired yet.
        if stale:
            risk.arm_stale_data_halt(cooldown=cooldown)
        assert risk.is_halted is True  # cooldown debounce

        # Tick 5: cooldown elapsed (1_000_110+ε without re-arm), halt clears.
        fixed_time.set(1_000_111.0)
        stale = _detect_stale_assets(last_updates, time.time(), threshold)
        if stale:
            risk.arm_stale_data_halt(cooldown=cooldown)
        assert risk.is_halted is False

    def test_empty_updates_dict_does_not_halt(self, fixed_time):
        """At startup before any feed message, last_exchange_update is empty
        and we must not halt — wait until at least one feed observation arrives.
        """
        risk = RiskEngine(config=RiskConfig())
        last_updates: dict[str, float] = {}
        threshold = 60.0

        fixed_time.set(1_000_000.0)
        stale = _detect_stale_assets(last_updates, time.time(), threshold)
        assert stale == []
        # No arm called → halt remains inactive.
        assert risk.is_halted is False
```

- [ ] **Step 2: Run, expect green (helper + RiskEngine already exist from Tasks 1 and 2)**

Run: `PYTHONPATH=. uv run --python 3.11 python -m pytest tests/test_halt_state.py::TestStalePriceWatcherSmokeTest -v 2>&1 | tail -15`
Expected: 2 PASS. The smoke test exercises the same primitives the watcher loop will use, so it passes immediately.

- [ ] **Step 3: Replace `_price_sim_loop` with `_stale_price_watcher_loop` in `api/main.py`**

Edit `api/main.py`. Find the existing `_price_sim_loop` function (around line 281-307). Replace the **entire function** with:

```python
async def _stale_price_watcher_loop(
    comp: Components,
    last_exchange_update: dict[str, float],
) -> None:
    """Detect stale price feed and trigger STALE_DATA halt.

    Replaces the pre-mainnet GBM simulator that used to write random-walk
    fake prices into the spot cache when the exchange went silent. When any
    tracked asset's last update is older than the threshold, this loop
    re-arms RiskEngine's stale-data halt; the halt auto-clears `cooldown`
    seconds after the last re-arm (debounces feed flapping).
    """
    try:
        threshold = float(os.environ.get("STALE_PRICE_THRESHOLD_SEC", "60"))
    except ValueError:
        threshold = 60.0
    try:
        cooldown = float(os.environ.get("STALE_PRICE_HALT_COOLDOWN_SEC", "5"))
    except ValueError:
        cooldown = 5.0
    interval = 5.0  # check cadence — same as the deleted simulator

    if comp.risk_engine is None:
        logger.warning("Stale-price watcher disabled: risk_engine is None")
        return

    was_stale = False
    while True:
        try:
            now = time.time()
            # Snapshot first — last_exchange_update is mutated by WS/REST loops.
            updates_snapshot = dict(last_exchange_update)
            stale_assets = _detect_stale_assets(updates_snapshot, now, threshold)

            if stale_assets:
                comp.risk_engine.arm_stale_data_halt(cooldown=cooldown)
                if not was_stale:
                    logger.error(
                        "STALE_DATA halt triggered: assets=%s threshold=%.1fs",
                        stale_assets, threshold,
                    )
                was_stale = True
            else:
                if was_stale:
                    logger.info(
                        "Stale data cleared; STALE_DATA halt will lift within %.1fs",
                        cooldown,
                    )
                was_stale = False
        except Exception as exc:
            report_error(exc, component="stale-price-watcher", operation="check")
        await asyncio.sleep(interval)
```

- [ ] **Step 4: Update the lifespan task spawn**

In `api/main.py`, find the line that spawns `_price_sim_loop` (around line 213):

```python
        tasks.append(asyncio.create_task(_price_sim_loop(comp, last_exchange_update)))
```

Replace with:

```python
        tasks.append(asyncio.create_task(_stale_price_watcher_loop(comp, last_exchange_update)))
```

- [ ] **Step 5: Verify no other reference to `_price_sim_loop`**

Run: `grep -n "_price_sim_loop\|random.gauss" api/main.py`
Expected: no output (we deleted the function and no other code referenced it).

If `random` import is now unused, leave it — it might be used elsewhere in the file. If grep shows it's unused, remove it; otherwise leave alone.

Run: `grep -n "^import random\|^from random" api/main.py` — if there's an `import random` line and no other usage in the file, remove the import.

- [ ] **Step 6: Run full suite**

Run: `PYTHONPATH=. uv run --python 3.11 python -m pytest tests/ 2>&1 | tail -5`
Expected: ~1151 passed (1149 + 2 smoke tests).

- [ ] **Step 7: Checkpoint**

```bash
git diff --stat api/main.py
```
**Do not commit.**

---

## Task 4: Background loop halt gates

**Files:**
- Modify: `api/main.py` — add `is_halted` short-circuit to `_risk_loop`, `_hedge_loop`, `_funding_loop`.

One-line gates at the top of each loop body. Verified by inspection (reading the diff). No new test — these are skip-when-halted guards; the halt-gating decision logic is already covered by Task 1's state-machine tests.

- [ ] **Step 1: Add gate to `_hedge_loop`**

Find `_hedge_loop` (around line 329-341). Replace its body:

```python
async def _hedge_loop(comp: Components) -> None:
    """Continuous delta hedge monitoring (every 5s)."""
    while True:
        try:
            if comp.hedge_engine is None or comp.risk_engine is None or comp.risk_engine.is_halted:
                await asyncio.sleep(5.0)
                continue
            assets = await state.get_open_position_assets()
            for asset in assets:
                await comp.hedge_engine.check_and_rebalance(asset)
        except Exception as exc:
            report_error(exc, component="hedge-engine", operation="check_and_rebalance")
        await asyncio.sleep(5.0)
```

(The only change: `comp.risk_engine is None or comp.risk_engine.is_halted` added to the early-exit condition, with `comp.risk_engine is None` checked alongside `comp.hedge_engine is None`.)

- [ ] **Step 2: Add gate to `_risk_loop`**

Find `_risk_loop` (around line 344). Just after the existing `if comp.options_book is None or comp.risk_engine is None:` early-exit, add:

```python
async def _risk_loop(comp: Components) -> None:
    """Combined mark + risk loop (every 5s) — ported from TS Bug #9 fix."""
    if comp.options_book is None or comp.risk_engine is None:
        return
    while True:
        try:
            if comp.risk_engine.is_halted:
                # Skip mark/risk computation while halted (stale data or vol spike).
                # Liquidations defer until halt clears.
                await asyncio.sleep(5.0)
                continue
            # ... rest of body unchanged ...
```

Locate the existing body and insert the new `if comp.risk_engine.is_halted:` block right at the top of the `try:` block, BEFORE the existing work. Do not modify any other line.

- [ ] **Step 3: Add gate to `_funding_loop`**

Find `_funding_loop` (around line 310). Insert the halt check right after the `wait` block:

```python
async def _funding_loop(comp: Components) -> None:
    """Hourly funding settlement."""
    if comp.funding_engine is None:
        return
    while True:
        wait = comp.funding_engine.seconds_until_next_settlement
        if wait > 0:
            await asyncio.sleep(min(wait, 60.0))
            continue
        if comp.risk_engine is not None and comp.risk_engine.is_halted:
            # Defer settlement: stale or volatile data corrupts TWAP-based rate.
            await asyncio.sleep(60.0)
            continue
        try:
            spot_prices = comp.get_spot_prices()
            events = await comp.funding_engine.settle_all(spot_prices)
            # ... rest unchanged ...
```

- [ ] **Step 4: Run full suite**

Run: `PYTHONPATH=. uv run --python 3.11 python -m pytest tests/ 2>&1 | tail -5`
Expected: same green count as before this task (~1151).

- [ ] **Step 5: Checkpoint**

```bash
git diff --stat api/main.py
```
**Do not commit.**

---

## Task 5: Halt error messages include reason

**Files:**
- Modify: `engine/options_book.py:134-135` (open_position halt message).
- Modify: `engine/order_engine.py:233` (reject-order message).

Surface the active halt reasons in the user-facing error string, so an outage reason is visible instead of always saying "vol spike". Tests are not separately added — the formatting is one-line string interpolation and the underlying `halt_reasons` is already covered by Task 1.

- [ ] **Step 1: Update `engine/options_book.py::open_position` error message**

Find line 134-135 (inside `open_position`):

```python
            if reason == "trading_halted":
                raise TradeError("Trading halted: volatility spike circuit breaker active", reason, 409)
```

Replace with:

```python
            if reason == "trading_halted":
                reasons = ", ".join(r.value for r in self.risk_engine.halt_reasons) or "unknown"
                raise TradeError(f"Trading halted: {reasons}", reason, 409)
```

- [ ] **Step 2: Update `engine/order_engine.py` halt-reject message**

Find line 233:

```python
            if self.risk_engine.is_halted:
                return await self._reject_order(order.id, "Trading halted by volatility circuit breaker")
```

Replace with:

```python
            if self.risk_engine.is_halted:
                reasons = ", ".join(r.value for r in self.risk_engine.halt_reasons) or "unknown"
                return await self._reject_order(order.id, f"Trading halted: {reasons}")
```

- [ ] **Step 3: Verify no other halt error strings need updating**

Run: `grep -n "Trading halted\|volatility circuit\|volatility spike" engine/*.py`
Expected: only the two lines you just edited (in their new form). If any other "Trading halted" / "volatility" string remains in the engine layer, update it for consistency.

- [ ] **Step 4: Run full suite**

Run: `PYTHONPATH=. uv run --python 3.11 python -m pytest tests/ 2>&1 | tail -5`
Expected: same green count. If any test was asserting the old exact string, it's caught here as a Bucket-1 cascade failure (expected to be zero based on bug #1/#2 outcomes).

- [ ] **Step 5: Checkpoint**

```bash
git diff --stat engine/options_book.py engine/order_engine.py
```
**Do not commit.**

---

## Task 6: Cascade triage

**Files:**
- Modify (as needed): any test file that fails after Tasks 1-5.
- Modify: `docs/superpowers/specs/2026-05-02-stale-price-halt-design.md` (append to Findings).

Same protocol as bugs #1 and #2.

- [ ] **Step 1: Run full suite**

Run: `PYTHONPATH=. uv run --python 3.11 python -m pytest tests/ -v 2>&1 | tee /tmp/cascade3.log | tail -30`
Read `/tmp/cascade3.log` end-to-end. List every FAILED test.

- [ ] **Step 2: Classify each failure into Bucket 1, 2, or 3**

- **Bucket 1**: test asserted exact halt error string → update expected to new format including reason.
- **Bucket 2**: test asserted "trading allowed when feed silent" or "simulator keeps prices flowing" — revert/invert as needed.
- **Bucket 3**: test surfaces real downstream issue. Log to Findings, do not fix.

- [ ] **Step 3: Fix Bucket 1 failures**

For each Bucket 1 failure: derive the new expected string from the contract (Trading halted: vol_spike or Trading halted: stale_data or Trading halted: vol_spike, stale_data when both). Update the assertion. Do NOT copy the production output verbatim.

- [ ] **Step 4: Investigate Bucket 2 failures**

If any: read both test and production carefully. Either property genuinely changed (update test) or production bug introduced (fix it).

- [ ] **Step 5: Log Bucket 3 findings**

Append to spec:

```markdown
### F1 — [short description]
- **File:** `path/to/file.py:line`
- **Surfaced by:** `tests/test_x.py::test_y`
- **Description:** [what real behavior it reveals]
- **Action taken in this spec:** Adjusted test minimally; tagged `# TODO bug-queue: <description>`.
```

- [ ] **Step 6: If cascade is empty (likely), record the result**

If no failures: append to spec Findings:

```markdown
### Cascade triage (2026-05-02)

**Result: clean.** Suite ran <N> passed, 18 skipped, 0 failed. No Bucket-1, Bucket-2, or Bucket-3 work. Continues the pattern from bug #1 and bug #2 cascades — the existing test suite asserts on shapes, not on halt-state semantics or asyncio loop behavior, so neither the simulator nor the new halt mechanism are pinned by it.
```

- [ ] **Step 7: Re-run full suite, confirm green**

Run: `PYTHONPATH=. uv run --python 3.11 python -m pytest tests/ 2>&1 | tail -5`
Expected: all green.

- [ ] **Step 8: Checkpoint**

```bash
git status --short
git diff --stat
```
**Do not commit.**

---

## Task 7: Final verification report

**Files:**
- None modified in this task.

End-to-end sanity check before handoff.

- [ ] **Step 1: Re-run the full test suite**

Run: `PYTHONPATH=. uv run --python 3.11 python -m pytest tests/ 2>&1 | tail -5`
Expected: all green.

- [ ] **Step 2: Verify the simulator is gone**

Run: `grep -n "GBM\|gauss\|_price_sim_loop\|simulator" api/main.py`
Expected: no matches. The simulator function and all references are deleted.

- [ ] **Step 3: Sanity-check the new halt API**

Run:
```bash
PYTHONPATH=. uv run --python 3.11 python -c "
import time
from engine.risk_engine import HaltReason, RiskConfig, RiskEngine

risk = RiskEngine(config=RiskConfig())
print(f'Fresh engine: is_halted={risk.is_halted}, reasons={risk.halt_reasons}')

risk.arm_stale_data_halt(cooldown=10.0)
print(f'After arm: is_halted={risk.is_halted}, reasons={[r.value for r in risk.halt_reasons]}')

risk._vol_halt_until = time.time() + 5.0
print(f'Both armed: is_halted={risk.is_halted}, reasons={[r.value for r in risk.halt_reasons]}')
"
```
Expected:
```
Fresh engine: is_halted=False, reasons=[]
After arm: is_halted=True, reasons=['stale_data']
Both armed: is_halted=True, reasons=['vol_spike', 'stale_data']
```

- [ ] **Step 4: Print final summary**

Output to user (in chat):
- Number of new tests added (~22 total: 14 halt-state + 6 detect-stale-assets + 2 smoke).
- Number of cascade-triage edits, by bucket (likely 0).
- Number of Findings logged (likely 1 — cascade-clean meta-finding).
- Final test-suite status.
- Reminder: nothing committed.

---

## Self-Review

**Spec coverage:** Each spec section maps to a task —
- Halt state machine → Task 1.
- Watcher decision logic (`_detect_stale_assets`) → Task 2.
- Watcher loop (replaces `_price_sim_loop`) → Task 3.
- Background-loop halt gates → Task 4.
- Order-entry halt error messages → Task 5.
- Verification A (state machine) → Task 1 tests.
- Verification B (`_detect_stale_assets`) → Task 2 tests.
- Verification C (halt error messages) → covered indirectly by inspection + the same `halt_reasons` mechanism tested in Task 1.
- Verification D (smoke test) → Task 3 tests.
- Cascade triage protocol → Task 6.
- Findings → Task 6.
- Deferred follow-ups → noted in spec.

**Placeholder scan:** No "TBD" / "TODO" / "fill in details". The Bucket-3 example uses `TODO bug-queue:` as a real tracker. Cascade-triage patterns are illustrative (actual failures depend on what surfaces); steps explain how to derive new values from the spec.

**Type consistency:** `HaltReason` enum used consistently. `arm_stale_data_halt(*, cooldown: float)` keyword-only signature consistent across Task 1 implementation, Task 1 tests, Task 3 watcher, Task 3 smoke tests. `_detect_stale_assets(last_exchange_update, now, threshold)` signature consistent across Task 2 implementation, Task 2 tests, Task 3 watcher, Task 3 smoke tests. `halt_reasons` property type `list[HaltReason]` consistent everywhere.

**No-commit constraint:** All "Step N: Commit" patterns from the skill template replaced with "Step N: Checkpoint". Final-state ownership is the user's.
