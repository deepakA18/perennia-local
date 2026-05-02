# GBM Simulator → Stale-Price Hard Halt — Design

**Date:** 2026-05-02
**Status:** Approved (awaiting plan)
**Bug ref:** Critical #3 from 2026-04-30 internal audit

## Problem

`api/main.py::_price_sim_loop` (lines 281-307) is a GBM random-walk simulator wired into production. After 60s without a price update from Pacifica's WS or REST feed, it begins writing fabricated prices into the spot cache. Every consumer downstream of `comp.get_spot_prices()` — risk loop, hedge loop, funding loop, order engine — treats those fabricated prices as real. The result is mass mispricing, bad liquidations, bad hedges, and bad funding rates, all indistinguishable from a healthy system.

```python
# api/main.py:296-306 (current, buggy)
for symbol, cfg in ASSETS.items():
    last_upd = last_exchange_update.get(symbol, 0)
    if now - last_upd < STALE_THRESHOLD:
        cfg["price"] = spots.get(symbol, cfg["price"])
    else:
        z = random.gauss(0, 1)
        new_price = cfg["price"] * math.exp(cfg["vol"] * z)
        cfg["price"] = new_price
        comp.update_spot(symbol, round(new_price, 2))  # ← fake price into prod cache
```

The audit's prescription: replace this with a hard halt before mainnet.

## Blast radius

- All consumers of `comp.get_spot_prices()` while the feed is silent: risk loop computes liquidation thresholds against random data; hedge loop trades real perps to hedge against random option marks; funding loop settles funding rates derived from fabricated TWAPs; order engine accepts/rejects orders on stale buying power.
- Operator/user observability: a fabricated-price outage is **invisible** — there is no log, no halt indicator, no API field that says "this isn't a real price". The system looks healthy while it's degraded.

## Out of scope

- Per-asset halt scoping. A single asset's stale feed halts the whole system. (Considered in brainstorm question 1, rejected as YAGNI for pre-mainnet.)
- Insurance-fund / counterparty ledger (deferred from bug #2).
- Live integration test against a real Pacifica feed disconnect — covered by existing `tests/integration/` infrastructure if anyone wants to add one later.
- All other audit items (#4, #5, all H-rated).

## Solution

### Approach

Three coordinated changes:

1. **Delete `_price_sim_loop`.** No fake prices in production, full stop.
2. **Add `_stale_price_watcher_loop`** at the same position in startup. Same shape (asyncio task spawned at startup, periodic check), opposite effect — when a price feed is stale, it triggers a global halt instead of writing fake data.
3. **Extend the halt mechanism** in `RiskEngine` from a single boolean to a multi-reason model. `is_halted` becomes the OR over reasons (`VOL_SPIKE`, `STALE_DATA`); each reason has its own `_until` timestamp with its own clear semantics. Background loops (`_risk_loop`, `_hedge_loop`, `_funding_loop`) gain an `is_halted` short-circuit at the top.

### Halt state machine

`RiskEngine` tracks two independent halt deadlines:

```python
class HaltReason(str, Enum):
    VOL_SPIKE = "vol_spike"      # existing
    STALE_DATA = "stale_data"    # new

class RiskEngine:
    def __init__(self, ...):
        ...
        self._vol_halt_until: float = 0.0       # existing — wall-clock cooldown
        self._stale_data_halt_until: float = 0.0  # new — re-armed each watcher tick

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
        """Re-arm the stale-data halt deadline. Called by the watcher each tick
        where any asset is observed stale. The deadline expires `cooldown`
        seconds after the last call — so a fresh tick (no call) lets it lapse.
        """
        self._stale_data_halt_until = time.time() + cooldown
```

**Lifecycle:**

| Watcher tick observes | Watcher action | Effect on halt deadline |
| --- | --- | --- |
| Any asset stale | `arm_stale_data_halt(cooldown=cooldown)` | `_stale_data_halt_until = now + cooldown` |
| All assets fresh | (no call) | Deadline lapses; halt clears within `cooldown` |

So the halt **stays active while data is stale** (re-armed every tick) and **auto-clears after `cooldown` seconds** once data returns fresh. Cooldown debounces feed flapping.

**`is_halted` semantics:** unchanged for callers — still a single boolean property. Composes both reasons with `max(...)` so either reason being live keeps the system halted.

### Watcher loop (replaces `_price_sim_loop`)

```python
async def _stale_price_watcher_loop(
    comp: Components,
    last_exchange_update: dict[str, float],
) -> None:
    """Detect stale price feed and trigger STALE_DATA halt.

    Replaces the pre-mainnet GBM simulator that used to write random-walk
    fake prices into the spot cache when the exchange went silent.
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
            updates_snapshot = tuple(last_exchange_update.items())
            stale_assets = [
                sym for sym, last in updates_snapshot
                if now - last > threshold
            ]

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

**Edge cases:**
1. `last_exchange_update` empty at startup → `stale_assets` empty → no halt. Correct: don't halt before observing any price.
2. `risk_engine is None` at startup → log warning and exit the coroutine cleanly.
3. **Invariant: `interval ≤ cooldown`.** With defaults (interval=5s, cooldown=5s), each tick re-arms the halt to `now + cooldown ≥ now + interval`, so the deadline never expires between ticks while data is stale. If an operator misconfigures `STALE_PRICE_HALT_COOLDOWN_SEC` lower than the watcher interval (5s), the halt could briefly lift between ticks even while data is still stale. Document this constraint; consider validating at startup.
4. Active-symbol set scales with `last_exchange_update` (populated by WS/REST loops as assets are observed); no hardcoded list.

**Pure helper for testability:**

```python
def _detect_stale_assets(
    last_exchange_update: dict[str, float],
    now: float,
    threshold: float,
) -> list[str]:
    return [
        sym for sym, last in last_exchange_update.items()
        if now - last > threshold
    ]
```

The watcher loop calls this helper instead of inlining the comprehension. Lets us unit-test the staleness decision without an asyncio loop.

### Consumer changes

**Background loops (`api/main.py`)** — add an `is_halted` short-circuit at the top of each loop body:

`_risk_loop`:
```python
if comp.options_book is None or comp.risk_engine is None:
    await asyncio.sleep(5.0)
    continue
if comp.risk_engine.is_halted:
    # Skip mark/risk computation while halted (stale data or vol spike).
    # Liquidations defer until halt clears.
    await asyncio.sleep(5.0)
    continue
```

`_hedge_loop`:
```python
if comp.hedge_engine is None or comp.risk_engine is None or comp.risk_engine.is_halted:
    await asyncio.sleep(5.0)
    continue
```

`_funding_loop`:
```python
# After the seconds_until_next_settlement guard:
if comp.risk_engine is not None and comp.risk_engine.is_halted:
    # Defer settlement: stale or volatile data corrupts TWAP-based rate.
    await asyncio.sleep(60.0)
    continue
```

**Order entry / opens** — `engine/order_engine.py` and `engine/options_book.py` already gate on `is_halted`. Update error messages to surface the active reasons (visibility, per Q2/C2):

In `engine/options_book.py::open_position`:
```python
if reason == "trading_halted":
    reasons = ", ".join(r.value for r in self.risk_engine.halt_reasons) or "unknown"
    raise TradeError(f"Trading halted: {reasons}", reason, 409)
```

In `engine/order_engine.py` reject-on-halt sites — same treatment.

**Closes** — unchanged. Per Q3/B1, closes are allowed during halt. Already true; no code change.

**Auto-liquidations** — unchanged at the call-site level. `_risk_loop` is the entry point; the new short-circuit at the top covers it (Q3/C1).

### File-by-file change list

**`api/main.py`** (modify):
- Delete `_price_sim_loop` (lines 281-307).
- Add `_stale_price_watcher_loop` and `_detect_stale_assets` helper.
- Update lifespan task spawn from `_price_sim_loop` to `_stale_price_watcher_loop`.
- Add `is_halted` short-circuits in `_risk_loop`, `_hedge_loop`, `_funding_loop`.

**`engine/risk_engine.py`** (modify):
- Add `HaltReason` enum (`VOL_SPIKE`, `STALE_DATA`).
- Add `_stale_data_halt_until: float = 0.0` to `__init__`.
- Add `arm_stale_data_halt(*, cooldown: float)` method (only invoked when stale; absence-of-call is the "fresh" signal).
- Update `is_halted` property to OR both deadlines.
- Add `halt_reasons` property returning currently-active reasons.
- Update `get_risk_summary` to include `halt_reasons` alongside `is_halted`.

**`engine/order_engine.py`** (modify):
- Update halt-rejection error messages to include reason via `risk_engine.halt_reasons`.

**`engine/options_book.py`** (modify):
- `open_position`: update halt error message to include reason.

**`tests/test_halt_state.py`** (NEW):
- Unit tests for `HaltReason`, the two `_until` timestamps, `is_halted` composition, `halt_reasons`, `set_stale_data_halt` re-arming and clearing semantics.
- Unit tests for `_detect_stale_assets`.

**Out-of-scope files (must remain unchanged):**
- `core/` — no math.
- `db/` — no schema.
- `engine/state.py`, `engine/funding_engine.py`, `engine/hedge_engine.py` — orchestrator gates the work; engine internals untouched.

**Configuration via env vars:**
- `STALE_PRICE_THRESHOLD_SEC` (default `60.0`).
- `STALE_PRICE_HALT_COOLDOWN_SEC` (default `5.0`).

## Verification harness

### A) Halt state machine tests (`tests/test_halt_state.py`)

Direct unit tests against `RiskEngine` (in-memory state, no DB calls in the halt code path).

```python
class TestHaltStateMachine:
    # Vol-spike (existing) — regression coverage
    def test_vol_spike_sets_halt(self): ...
    def test_vol_spike_clears_after_cooldown(self, monkeypatched_time): ...

    # Stale-data (new)
    def test_arm_stale_data_halt_sets_until(self): ...
    def test_stale_data_halt_clears_after_cooldown_without_re_arm(self, monkeypatched_time): ...
    def test_repeated_arm_extends_until(self, monkeypatched_time): ...

    # Composition
    def test_either_reason_active_means_halted(self): ...
    def test_halt_reasons_returns_active_only(self): ...
    def test_is_halted_false_when_both_clear(self): ...

```

`monkeypatched_time` is a fixture that monkeypatches `time.time()` to a controlled value, advanceable in the test.

### B) Watcher decision logic tests

Pure-function unit tests for `_detect_stale_assets`.

```python
class TestDetectStaleAssets:
    def test_empty_dict_returns_empty(self): ...
    def test_all_fresh(self): ...
    def test_one_stale(self): ...
    def test_at_threshold_boundary_not_stale(self): ...
    def test_just_past_threshold_stale(self): ...
    def test_returns_all_stale(self): ...
```

The watcher loop itself (asyncio orchestration) is verified by inspection.

### C) Halt error-message tests

Verify that order-entry rejection messages include active halt reasons.

```python
class TestHaltErrorMessages:
    async def test_open_during_vol_spike_includes_reason(self): ...
    async def test_open_during_stale_data_includes_reason(self): ...
    async def test_open_during_both_includes_both(self): ...
```

These construct a `RiskEngine` with synthetic halt state. Calling `open_position` will need narrow mocking of `state.*` to exercise the halt path without DB.

### D) Integration smoke test

A single end-to-end test that drives the watcher manually (no asyncio sleeps) with a fake `last_exchange_update` and a real `RiskEngine`, advances time, asserts halt sets/clears.

```python
async def test_watcher_drives_halt_lifecycle():
    risk = RiskEngine(config=...)
    last_updates: dict[str, float] = {}
    # Step 1: empty dict → no halt
    # Step 2: insert recent timestamp → no halt
    # Step 3: advance time past threshold → halt should arm next watcher iteration
    # Step 4: refresh timestamps → after cooldown, halt clears
    ...
```

### What we don't test

- Per-asset halt scoping (rejected in Q1).
- Live Pacifica feed integration (out of scope).
- Long-duration halts beyond cooldown (same logic; just longer).
- The asyncio orchestration of `_stale_price_watcher_loop` itself — verified by inspection.

## Cascade triage protocol

Same as bugs #1 and #2.

**Bucket 1 — test baked in old behavior.**
- Test asserting exact halt error message → update to include reason suffix.
- Test asserting `is_halted == False` under conditions that now trigger STALE_DATA halt → update.

**Bucket 2 — test asserted a property that should still hold but doesn't.**
- "Trading is allowed when WS feed is silent for >60s" → was true (simulator masked it); now false. Remove or invert.
- "Simulator keeps prices flowing" → no such test expected; if it exists, remove.

**Bucket 3 — test surfaces a real downstream bug.**
- A test exercising `_funding_loop`/`_risk_loop` with stale `last_exchange_update` may surface that the existing skip logic was missing. Log to Findings, do not fix.

**Discipline:** new expected values come *only* from the spec contract on paper, never from running the production code we just wrote.

**Stopping condition:** all tests green; any Bucket-3 findings logged.

**Excluded from cascade:**
- `scripts/demo_scenario.py`, `scripts/seed_testnet.py`
- `tests/integration/` (skipped without `RUN_INTEGRATION_TESTS=1`).

**Expected outcome:** based on bug #1 and #2 cascades, almost certainly clean. New behavior is purely additive from the existing test suite's POV.

## Findings (filled during execution)

### Cascade triage (2026-05-02)

**Result: clean.** Suite ran 1148 passed (= 1129 from bug #2 + 11 halt-state + 6 detect-stale-assets + 2 watcher-smoke), 18 skipped, 0 failed at every checkpoint during Tasks 1–5. No Bucket-1, Bucket-2, or Bucket-3 work.

Continues the bug #1 / #2 pattern: deleting a 27-line random-walk simulator from production, replacing it with a 30-line halt watcher, changing two halt error message strings, and gating three background loops on `is_halted` — all of this shipped through the existing test suite without a single assertion fired. The pre-existing tests do not exercise the asyncio orchestration, the simulator, or halt-error string formats. The bug-#1 meta-finding stands across all three cascades: **the test suite is shape-based, not value- or behavior-based, and lets entire categories of bugs land silently**.

## Deferred follow-ups

1. **Per-asset halt scoping.** When BTC's feed dies but ETH's is fresh, halt only BTC. Larger surface area: every consumer needs per-asset guards. Production telemetry can show whether this is worth it.
2. **Live integration test** against a real Pacifica feed disconnect, run via `tests/integration/`.
3. **Halt event audit log.** Currently halt transitions log to stdout; persisting them to `AccountEvent` (or a new `RiskEvent` table) gives a forensic trail.
4. **Bug #4 (vol "median") and remaining audit items.**

## Constraints honored

- Do not commit anything (per user instruction).
- One bug at a time — bugs #4–#5 and all H-rated items are explicitly out of scope.
- Approach chosen: extend existing halt mechanism with a new reason; replace simulator with a watcher loop of the same shape.
