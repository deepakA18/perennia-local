# Fake-Median Vol Blend Fix — Design

**Date:** 2026-05-02
**Status:** Approved (awaiting plan)
**Bug ref:** Critical #4 from 2026-04-30 internal audit

## Problem

`core/vol_surface.py:252-254` claims median-style outlier rejection but delivers an arithmetic mean:

```python
mid = (internal + external) / 2.0
mark_iv = median([internal, external, mid])
```

Without loss of generality, let `internal ≤ external`. Then `mid = (internal + external)/2` satisfies `internal ≤ mid ≤ external`, so `median(...) = mid = (internal + external)/2`. The "median" is **always** the arithmetic mean. Zero outlier rejection: if Deribit's IV is poisoned to 10× the true value, the output is poisoned exactly halfway (5×). The "robustness" of the median is fictional because the third "source" is the mean of the other two — there is no independent vote.

## Out of scope

- **Adding a real third independent vol source** — the proper mainnet completion of this fix (so a true `median(A, B, C)` over independent sources gives genuine robustness). Concrete candidates: Binance/OKX IV feed, Pacifica's own option order book IV, or skew.com reference. Each requires new feed plumbing + per-source staleness handling. Separate spec.
- **Variance-space vs vol-space blending.** Docstring claims variance, code does vol. We keep vol-space.
- **Halt-on-divergence escalation** (would extend bug #3's halt mechanism with `VOL_DIVERGENCE` reason).
- All other audit items (#5, all H-rated).

## Solution

**Approach: A — winsorize-style clamping (Q2 from brainstorm).** Replace the fake median with deviation-based clamping of `external` relative to `internal`, followed by a fixed 50/50 blend. Closest to the audit's literal prescription ("winsorize"), continuous (no behavior cliff at threshold), bounded influence: regardless of how corrupted `external` is, the output stays within a factor of `max_ratio` of `internal`.

### Algorithm

```python
def _blend_vol(internal: float, external: float, max_ratio: float = 2.0) -> float:
    """Winsorize external to a sanity band relative to internal, then 50/50 blend.

    With max_ratio=2.0:
      external ∈ [internal/2, internal*2]  → blend uses external as-is.
      external > internal*2  → external clamped to internal*2 before blend.
      external < internal/2  → external clamped to internal/2 before blend.

    Worst-case blend ∈ [0.75*internal, 1.5*internal] regardless of external corruption.
    """
    if internal <= 0:
        return max(external, 0.0)
    lo = internal / max_ratio
    hi = internal * max_ratio
    external_clamped = min(max(external, lo), hi)
    return 0.5 * internal + 0.5 * external_clamped
```

**Worst-case bound proof.** With `max_ratio = k` and `internal = i`:
- If `external` poisoned to `+∞`: `external_clamped = ki`, blend = `0.5·i + 0.5·ki = i·(1+k)/2 = i·1.5` for `k=2`.
- If `external` poisoned to `0`: `external_clamped = i/k`, blend = `0.5·i + 0.5·i/k = i·(1+1/k)/2 = i·0.75` for `k=2`.

So output is always in `[0.75·internal, 1.5·internal]` for `k=2`. Tighter band than current code, which has zero bound.

### Where it lands

In `core/vol_surface.py`:
- Add `_blend_vol` as a top-level pure helper (testable without the surface).
- In `VolSurface.get_vol`, replace the median block (lines 252-256) with a call to `_blend_vol`.
- Read `max_ratio` from env var `VOL_SOURCE_MAX_RATIO` (default `2.0`) at `VolSurface.__init__`. Store on the dataclass.
- When clamping bites (i.e., `external` was outside the band), log a warning so operators see source divergence. Use a module-level `logger`. Log volume management (rate limiting) is a follow-up if it becomes a concern.

### File changes

| File | Action |
| --- | --- |
| `core/vol_surface.py` | Add `_blend_vol` helper; rewire `VolSurface.get_vol`; add `max_ratio` field to `VolSurface`; module-level `logger`. |
| `tests/test_vol_blend.py` | NEW — pure-function tests for `_blend_vol`. |

## Verification

Pure-function tests for `_blend_vol`:

| Case | Inputs | Expected |
| --- | --- | --- |
| Agreement | internal=0.6, external=0.6, k=2 | 0.6 (50/50 of equal values) |
| Mild disagreement (within band) | internal=0.6, external=0.9, k=2 | 0.75 (= 0.5·0.6 + 0.5·0.9) — no clamp |
| Mild disagreement (other direction) | internal=0.6, external=0.4, k=2 | 0.5 (= 0.5·0.6 + 0.5·0.4) — no clamp |
| Boundary, just inside | internal=0.5, external=1.0, k=2 | 0.75 (external = internal·k exactly, no clamp) |
| Boundary, just outside | internal=0.5, external=1.001, k=2 | 0.75 (external clamped to 1.0, then blend) |
| Extreme poisoning, high | internal=0.5, external=10.0, k=2 | 0.75 (clamped to 1.0, then blend) |
| Extreme poisoning, low | internal=0.5, external=0.001, k=2 | 0.375 (clamped to 0.25, then blend) |
| Internal zero | internal=0.0, external=0.5, k=2 | 0.5 (return external, no internal anchor) |
| Internal zero, external negative | internal=0.0, external=-1.0, k=2 | 0.0 (max with 0) |
| max_ratio=1 (degenerate, fully ignore external) | internal=0.6, external=10.0, k=1 | 0.6 (lo=hi=internal, clamped to internal, 50/50 = internal) |

Plus property tests:
- Worst-case bound: for any `external > 0` and `internal > 0`, `_blend_vol(internal, external, k) ∈ [internal·(1+1/k)/2, internal·(1+k)/2]`.
- Symmetry-in-agreement: when `external == internal`, output equals `internal`.
- Determinism: pure function, no I/O.

## Cascade triage

Same protocol as bugs #1–#3. Run full suite, classify failures.

**Expected likely-empty cascade.** Existing vol surface tests assert shapes (`vol > 0`, `vol < ceiling`), not specific blend values. Tests of `core/vol_surface.py::get_vol` may exist that pin specific output values; if so, update via the new `_blend_vol` formula.

## Findings (filled during execution)

### Cascade triage (2026-05-02)

**Result: clean.** Suite ran 1220 passed (= 1148 from bug #3 + 72 new vol-blend tests), 18 skipped, 0 failed at every checkpoint during Tasks 1 and 2. No Bucket-1, Bucket-2, or Bucket-3 work.

The vol-blend rewrite changed every output number returned by `VolSurface.get_vol` whenever external data was available — but no existing test pinned those numbers. Continues the bug #1/#2/#3 pattern: the existing test suite is shape-based and lets value-changing bugs land silently. Reinforces the repeatedly-deferred follow-up to add reference-impl-derived value tests for math/accounting/blending modules.

## Deferred follow-ups

1. **Real third independent vol source for proper median.** The mainnet completion of this bug. With three independent feeds (e.g., internal EWMA + Deribit + Binance/OKX), a true `median(A, B, C)` rejects a single corrupted source decisively. This spec's clamping is a robust 2-source mitigation; the proper mainnet path is 3 sources + median. Owns its own brainstorm: feed selection, plumbing, staleness handling per source, fallback when only 2 are available.
2. **Halt on extreme vol divergence.** Extend bug #3's halt mechanism with `VOL_DIVERGENCE` reason — when divergence between sources is large enough, halt trading rather than just clamping. Smaller follow-up.
3. **Variance-space blending.** Docstring claims variance-space; code does vol-space. Reconcile (decide which is correct, fix the other).
4. **Per-source staleness signaling.** Currently external is "stale or fresh" via timestamp. Could surface per-source confidence into the blend (e.g., decay external's weight as it ages).

## Constraints honored

- Do not commit anything (per user instruction).
- Outlier rejection on existing 2 sources only (per Q1/C in brainstorm); real-third-source path explicitly deferred.
- Approach A from Q2 chosen (winsorize clamping; literal audit prescription).
