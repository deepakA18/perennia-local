# Fake-Median Vol Blend Fix Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Replace the fake-median vol blend in `core/vol_surface.py` with a winsorize-clamp + 50/50 blend that delivers real outlier mitigation between internal (EWMA) and external (Deribit) vol estimates.

**Architecture:** Pure-function helper `_blend_vol(internal, external, max_ratio)` clamps `external` to `[internal/k, internal*k]` then blends 50/50. `VolSurface.__init__` reads `VOL_SOURCE_MAX_RATIO` env var (default 2.0). When clamping bites, log a warning so operators see source divergence.

**Tech Stack:** Python 3.11, pytest. Test command: `make test`.

**Spec:** [docs/superpowers/specs/2026-05-02-vol-blend-fix-design.md](../specs/2026-05-02-vol-blend-fix-design.md)

**Mainnet completion (NOT in this plan):** Real third independent vol source so a true `median(A, B, C)` works as advertised. Concrete next step: add Binance/OKX IV feed, plumb through with per-source staleness, blend with median over 3 sources. This spec ships robust 2-source mitigation; the proper mainnet path is 3-source median. Open as a new brainstorm after this lands.

**No-commit constraint:** Per user instruction, this plan does **not** create git commits. Each task ends with a checkpoint that verifies state without committing.

---

## File Structure

| File | Action | Responsibility |
| --- | --- | --- |
| `core/vol_surface.py` | **Modify** | Add `_blend_vol` top-level pure helper; add `max_ratio` field to `VolSurface`; rewire `get_vol` to use the helper; module-level `logger`; warn when clamp bites. |
| `tests/test_vol_blend.py` | **Create** | Pure-function tests for `_blend_vol` covering agreement, mild disagreement, boundaries, extreme poisoning, and edge cases. |

Cascade triage may modify other test files if any assert specific blend values. None expected based on bug #1/#2/#3 cascade outcomes.

---

## Task 1: Pure helper `_blend_vol` + tests

**Files:**
- Create: `tests/test_vol_blend.py`
- Modify: `core/vol_surface.py` (add helper above the `VolSurface` class).

- [ ] **Step 1: Write failing tests**

Create `tests/test_vol_blend.py`:

```python
"""Pure-function tests for _blend_vol — outlier-mitigated vol blending."""

import math

import pytest

from core.vol_surface import _blend_vol


class TestBlendVolAgreement:
    def test_equal_sources_returns_same_value(self):
        assert _blend_vol(internal=0.6, external=0.6, max_ratio=2.0) == 0.6

    def test_close_agreement_50_50(self):
        # Both sources reasonable; blend is the simple average.
        result = _blend_vol(internal=0.6, external=0.65, max_ratio=2.0)
        assert math.isclose(result, 0.625, abs_tol=1e-12)


class TestBlendVolMildDisagreementInsideBand:
    def test_external_higher_inside_band(self):
        # internal=0.6, external=0.9, k=2 → band [0.3, 1.2]; 0.9 is inside, no clamp.
        result = _blend_vol(internal=0.6, external=0.9, max_ratio=2.0)
        assert math.isclose(result, 0.75, abs_tol=1e-12)

    def test_external_lower_inside_band(self):
        # internal=0.6, external=0.4, k=2 → band [0.3, 1.2]; 0.4 is inside.
        result = _blend_vol(internal=0.6, external=0.4, max_ratio=2.0)
        assert math.isclose(result, 0.5, abs_tol=1e-12)


class TestBlendVolBoundaryCases:
    def test_external_exactly_at_upper_band_no_clamp(self):
        # internal=0.5, external=1.0 (= internal*k for k=2); blend = 0.75.
        result = _blend_vol(internal=0.5, external=1.0, max_ratio=2.0)
        assert math.isclose(result, 0.75, abs_tol=1e-12)

    def test_external_just_above_upper_band_clamps(self):
        # internal=0.5, external=1.001 → clamped to 1.0 → blend = 0.75.
        result = _blend_vol(internal=0.5, external=1.001, max_ratio=2.0)
        assert math.isclose(result, 0.75, abs_tol=1e-12)

    def test_external_exactly_at_lower_band_no_clamp(self):
        # internal=0.5, external=0.25 (= internal/k); blend = 0.375.
        result = _blend_vol(internal=0.5, external=0.25, max_ratio=2.0)
        assert math.isclose(result, 0.375, abs_tol=1e-12)


class TestBlendVolExtremePoisoning:
    def test_external_poisoned_high(self):
        # internal=0.5, external=10.0 → clamped to 1.0 (= internal*2) → blend = 0.75.
        result = _blend_vol(internal=0.5, external=10.0, max_ratio=2.0)
        assert math.isclose(result, 0.75, abs_tol=1e-12)

    def test_external_poisoned_low(self):
        # internal=0.5, external=0.001 → clamped to 0.25 (= internal/2) → blend = 0.375.
        result = _blend_vol(internal=0.5, external=0.001, max_ratio=2.0)
        assert math.isclose(result, 0.375, abs_tol=1e-12)


class TestBlendVolEdgeCases:
    def test_internal_zero_returns_external(self):
        # No internal anchor; pass through external (clamped at 0).
        assert _blend_vol(internal=0.0, external=0.5, max_ratio=2.0) == 0.5

    def test_internal_zero_external_negative(self):
        assert _blend_vol(internal=0.0, external=-1.0, max_ratio=2.0) == 0.0

    def test_max_ratio_one_collapses_to_internal(self):
        # max_ratio=1 ⇒ band = [internal, internal] ⇒ external clamped to internal
        # ⇒ blend = internal. Useful when you fully distrust external.
        result = _blend_vol(internal=0.6, external=10.0, max_ratio=1.0)
        assert math.isclose(result, 0.6, abs_tol=1e-12)


class TestBlendVolWorstCaseBound:
    """Property test: regardless of how poisoned external is, the blend is
    bounded by internal × [(1+1/k)/2, (1+k)/2]."""

    @pytest.mark.parametrize("internal", [0.1, 0.5, 1.0, 2.0])
    @pytest.mark.parametrize("external", [0.0, 1e-10, 0.001, 100.0, 1e10])
    @pytest.mark.parametrize("max_ratio", [1.5, 2.0, 3.0])
    def test_bounded_blend(self, internal, external, max_ratio):
        result = _blend_vol(
            internal=internal, external=external, max_ratio=max_ratio,
        )
        lo_bound = internal * (1.0 + 1.0 / max_ratio) / 2.0
        hi_bound = internal * (1.0 + max_ratio) / 2.0
        assert lo_bound - 1e-12 <= result <= hi_bound + 1e-12, (
            f"internal={internal} external={external} max_ratio={max_ratio} "
            f"result={result} not in [{lo_bound}, {hi_bound}]"
        )
```

- [ ] **Step 2: Run, expect ImportError**

Run: `PYTHONPATH=. uv run --python 3.11 python -m pytest tests/test_vol_blend.py -v 2>&1 | tail -10`
Expected: FAIL — `ImportError: cannot import name '_blend_vol' from 'core.vol_surface'`.

- [ ] **Step 3: Add `_blend_vol` to `core/vol_surface.py`**

Edit `core/vol_surface.py`. Place the helper as a top-level function, just above the `@dataclass class VolSurface:` line (around line 113):

```python
def _blend_vol(*, internal: float, external: float, max_ratio: float) -> float:
    """Winsorize external to a sanity band relative to internal, then 50/50 blend.

    With max_ratio=k:
      external ∈ [internal/k, internal*k]  → blend uses external as-is.
      external > internal*k  → external clamped to internal*k before blend.
      external < internal/k  → external clamped to internal/k before blend.

    Worst-case blend ∈ [internal·(1+1/k)/2, internal·(1+k)/2] regardless of
    how corrupted external is. Replaces a fake-median that always equaled the
    arithmetic mean of two values (no outlier rejection).
    """
    if internal <= 0.0:
        return max(external, 0.0)
    lo = internal / max_ratio
    hi = internal * max_ratio
    external_clamped = min(max(external, lo), hi)
    return 0.5 * internal + 0.5 * external_clamped
```

- [ ] **Step 4: Run tests, expect all green**

Run: `PYTHONPATH=. uv run --python 3.11 python -m pytest tests/test_vol_blend.py -v 2>&1 | tail -25`
Expected: all classes green. ~12 named tests + 60 parametrized cases (4 × 5 × 3) = ~72 total.

- [ ] **Step 5: Run full suite**

Run: `PYTHONPATH=. uv run --python 3.11 python -m pytest tests/ 2>&1 | tail -5`
Expected: ~1220 passed (1148 baseline + ~72 new tests).

- [ ] **Step 6: Checkpoint**

```bash
git status --short
git diff --stat
```
**Do not commit.**

---

## Task 2: Wire `_blend_vol` into `VolSurface.get_vol`

**Files:**
- Modify: `core/vol_surface.py:152` (`VolSurface` dataclass — add `max_ratio` field, env var read).
- Modify: `core/vol_surface.py:235-256` (`get_vol` method — replace median block).

- [ ] **Step 1: Add module-level imports and logger**

Edit `core/vol_surface.py`. Update imports at the top:

```python
from __future__ import annotations

import logging
import math
import os
import time
from dataclasses import dataclass, field

from core.types import VolPoint

logger = logging.getLogger(__name__)
```

Note: drop `from statistics import median` — no longer needed after Task 2 completes the rewrite of `get_vol`.

- [ ] **Step 2: Add `max_ratio` field with env-var default to `VolSurface`**

Find the `VolSurface` dataclass field list (currently around lines 128-150). Add a new field — place it near `vol_floor`:

```python
    # Risk premium: internal_implied = realized × (1 + premium), floored.
    vol_risk_premium: float = 0.08
    vol_floor: float = 0.40
    # Max ratio between internal and external before clamping; configurable
    # via VOL_SOURCE_MAX_RATIO env var. Bounds external's worst-case influence.
    max_ratio: float = field(default_factory=lambda: _max_ratio_from_env())
```

Add the helper just above the `VolSurface` class (after the `_blend_vol` from Task 1):

```python
def _max_ratio_from_env(default: float = 2.0) -> float:
    """Read VOL_SOURCE_MAX_RATIO env var with a safe fallback."""
    try:
        value = float(os.environ.get("VOL_SOURCE_MAX_RATIO", str(default)))
    except ValueError:
        return default
    # Clamp to a safe range: <1 would be nonsensical (band collapses below internal),
    # >10 would defeat the purpose of bounding influence.
    return max(1.0, min(value, 10.0))
```

- [ ] **Step 3: Rewrite `get_vol` to use `_blend_vol`**

Find `get_vol` (around line 235). Replace the body:

```python
    def get_vol(self, strike: float, spot: float) -> float:
        """
        Get Mark IV for a given strike — winsorize-clamp + 50/50 blend.

        When external data is available:
            external_clamped = clip(external, internal/k, internal*k)
            mark_iv          = 0.5 × internal + 0.5 × external_clamped

        When clamping bites, log a warning so operators see source divergence.
        When external is stale/unavailable, fall back to internal-only.
        """
        internal = self._internal_iv(strike, spot)
        external = self._get_external_iv(strike, spot)

        if external is None:
            return internal

        mark_iv = _blend_vol(
            internal=internal, external=external, max_ratio=self.max_ratio,
        )

        # Visibility: warn when external was outside the sanity band.
        if internal > 0.0:
            ratio = external / internal
            if ratio > self.max_ratio or ratio < 1.0 / self.max_ratio:
                logger.warning(
                    "Vol source divergence at K=%.2f spot=%.2f: internal=%.4f external=%.4f ratio=%.2f (clamped at max_ratio=%.2f)",
                    strike, spot, internal, external, ratio, self.max_ratio,
                )

        return max(0.10, min(1.5, mark_iv))
```

- [ ] **Step 4: Run full suite**

Run: `PYTHONPATH=. uv run --python 3.11 python -m pytest tests/ 2>&1 | tail -5`
Expected: same green count as after Task 1, ~1220 passed.

If any test fails: it's a Bucket 1 cascade — a test pinned the old fake-median value. Handle in Task 3.

- [ ] **Step 5: Sanity-check the new behavior interactively**

Run:
```bash
PYTHONPATH=. uv run --python 3.11 python -c "
from core.vol_surface import _blend_vol

# Clean agreement
print(f'Equal: {_blend_vol(internal=0.6, external=0.6, max_ratio=2.0):.4f}')

# External 10x corrupted → should be bounded
print(f'Poisoned high: {_blend_vol(internal=0.5, external=10.0, max_ratio=2.0):.4f} (should be 0.75 — clamped)')

# External 0 → should be bounded
print(f'Poisoned low: {_blend_vol(internal=0.5, external=0.0, max_ratio=2.0):.4f} (should be 0.375 — clamped)')

# Old buggy code (mean of [0.5, 10.0]) would have produced:
print(f'Old buggy mean would be: {(0.5 + 10.0) / 2.0:.4f} (5.25 — ouch)')
"
```

Expected output:
```
Equal: 0.6000
Poisoned high: 0.7500 (should be 0.75 — clamped)
Poisoned low: 0.3750 (should be 0.375 — clamped)
Old buggy mean would be: 5.2500 (ouch)
```

- [ ] **Step 6: Checkpoint**

```bash
git diff --stat core/vol_surface.py
```
**Do not commit.**

---

## Task 3: Cascade triage

**Files:**
- Modify (as needed): any test file failing after Task 2.
- Modify: `docs/superpowers/specs/2026-05-02-vol-blend-fix-design.md` (append to Findings).

Same protocol as bugs #1–#3.

- [ ] **Step 1: Run full suite**

Run: `PYTHONPATH=. uv run --python 3.11 python -m pytest tests/ -v 2>&1 | tee /tmp/cascade4.log | tail -30`
Read `/tmp/cascade4.log`. List FAILED tests.

- [ ] **Step 2: Classify each failure**

- **Bucket 1**: test pinned a specific blend value from the old fake-median formula. Recompute the expected via the new `_blend_vol` formula. Substitute.
- **Bucket 2**: property test that should still hold but doesn't. Investigate.
- **Bucket 3**: surfaces a real downstream bug. Log to Findings, do not fix.

- [ ] **Step 3: Fix Bucket 1 failures**

For each: derive new expected from `_blend_vol(internal=..., external=..., max_ratio=2.0)` on paper, NOT by running production. Substitute.

- [ ] **Step 4: Log findings**

If any Bucket 3, append to spec Findings as in prior plans.

If clean (most likely): append to spec Findings:

```markdown
### Cascade triage (2026-05-02)

**Result: clean.** Suite ran <N> passed, 18 skipped, 0 failed. The vol-blend rewrite changed every output number returned by `VolSurface.get_vol` whenever external data was available, but no existing test pinned those numbers. Continues the bug #1/#2/#3 pattern.
```

- [ ] **Step 5: Re-run full suite, confirm green**

Run: `PYTHONPATH=. uv run --python 3.11 python -m pytest tests/ 2>&1 | tail -5`
Expected: all green.

- [ ] **Step 6: Checkpoint**

```bash
git status --short
```
**Do not commit.**

---

## Task 4: Final verification

**Files:**
- None modified.

- [ ] **Step 1: Re-run full suite**

Run: `PYTHONPATH=. uv run --python 3.11 python -m pytest tests/ 2>&1 | tail -3`
Expected: all green.

- [ ] **Step 2: Verify the fake median is gone**

Run: `grep -n "from statistics import median\|median(\[" core/vol_surface.py`
Expected: no matches.

- [ ] **Step 3: Print final summary**

Output to user (in chat):
- Tests added (~72).
- Cascade-triage edits, by bucket (likely 0).
- Findings logged (likely 1 — cascade-clean meta-finding).
- Final test-suite status.
- Reminder of mainnet completion path: real third independent vol source for proper median.
- Reminder: nothing committed.

---

## Self-Review

**Spec coverage:** Each spec section maps to a task —
- `_blend_vol` algorithm + worst-case bound → Task 1.
- `VolSurface` wiring + env var + warning log → Task 2.
- Verification (table of inputs → outputs + property test) → Task 1 tests.
- Cascade triage protocol → Task 3.
- Findings → Task 3.
- Deferred follow-ups (real third source, halt on divergence, variance-space, per-source staleness) → in spec, not in plan (correctly out of scope).

**Placeholder scan:** No "TBD" / "TODO" / "fill in details". Cascade-triage example is illustrative; steps explain how to derive new values.

**Type consistency:** `_blend_vol(*, internal, external, max_ratio)` keyword-only consistent across Task 1 implementation, Task 1 tests, Task 2 caller. `_max_ratio_from_env(default=...)` consistent across Task 2 helper definition and field initializer. `VolSurface.max_ratio: float` consistent in field declaration and `get_vol` use.

**No-commit constraint:** All "Step N: Commit" patterns replaced with "Step N: Checkpoint".
