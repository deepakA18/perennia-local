# SPAN Widen + Strike-Aware Floor Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Widen `core/margin.py`'s SPOT_SHOCKS grid to ±50% to capture crypto's tail moves and make the 5%-notional floor strike-aware (`max(S, K)` instead of `S`).

**Architecture:** Two surgical edits in `core/margin.py`: (1) replace SPOT_SHOCKS list with the wider grid, (2) replace `0.05 * notional` with `0.05 * abs(size) * max(S, K)` in `compute_position_margin`. Both changes are monotone-conservative — every margin number goes up or stays equal.

**Tech Stack:** Python 3.11, pytest. Test command: `make test`.

**Spec:** [docs/superpowers/specs/2026-05-02-span-widen-strike-aware-floor-design.md](../specs/2026-05-02-span-widen-strike-aware-floor-design.md)

**No-commit constraint:** Per user instruction, this plan does **not** create git commits.

**Mainnet completion (NOT in this plan):** Wider VOL_SHOCKS, probabilistic SPAN, tail-risk margin, per-asset shock calibration. Listed in spec deferred follow-ups.

---

## File Structure

| File | Action | Responsibility |
| --- | --- | --- |
| `core/margin.py` | **Modify** | Widen `SPOT_SHOCKS` constant (line 27); change floor formula in `compute_position_margin` (line 94). |
| `tests/test_span_margin.py` | **Create** | Tests for widened scenario coverage, strike-aware floor across moneyness, and monotonicity. |

Cascade triage may modify other test files (e.g., `tests/test_strategies.py:18` has a 10%-of-spot shape check that may push past).

---

## Task 1: Tests for the widened SPAN + strike-aware floor

**Files:**
- Create: `tests/test_span_margin.py`

Tests are written first to pin down the desired behavior. They will pass naturally once Task 2 lands.

- [ ] **Step 1: Write tests**

Create `tests/test_span_margin.py`:

```python
"""Tests for the widened SPAN grid and strike-aware floor in core/margin.py."""

import pytest

from core.margin import SPOT_SHOCKS, compute_position_margin
from core.types import OptionType


class TestSpotShocksGrid:
    """The grid must include the audit-prescribed ±50% extreme."""

    def test_includes_plus_50_percent(self):
        assert 0.50 in SPOT_SHOCKS

    def test_includes_minus_50_percent(self):
        assert -0.50 in SPOT_SHOCKS

    def test_includes_zero(self):
        # Pure vol-shock scenarios (no spot move) must remain.
        assert 0.0 in SPOT_SHOCKS

    def test_symmetric_around_zero(self):
        positives = sorted(s for s in SPOT_SHOCKS if s > 0)
        negatives = sorted((-s for s in SPOT_SHOCKS if s < 0), reverse=False)
        assert positives == negatives

    def test_sorted_no_duplicates(self):
        assert SPOT_SHOCKS == sorted(set(SPOT_SHOCKS))


class TestStrikeAwareFloor:
    """The 5% floor scales with max(S, K), not S alone."""

    @pytest.mark.parametrize("option_type", [OptionType.CALL, OptionType.PUT])
    def test_floor_uses_strike_when_strike_above_spot(self, option_type):
        """Short ITM put / OTM call where K > S → floor scales with K."""
        S = 100_000.0
        K = 150_000.0  # K = 1.5 * S
        size = 1.0
        sigma = 0.001  # very low sigma → SPAN scenarios produce ~0 loss for far-from-K strikes
        # so the FLOOR will be the binding constraint.
        result = compute_position_margin(
            S=S, K=K, sigma=sigma, size=size,
            option_type=option_type, is_long=False,
        )
        # New floor = 0.05 * max(S, K) * size = 0.05 * 150_000 = 7500.
        # Old floor = 0.05 * S * size = 5000.
        # Margin should be at least 7500 (i.e., new floor binding) — and not 5000.
        assert result.initial_margin >= 7500.0 - 1e-6, (
            f"Floor should scale with K=$150k, got margin={result.initial_margin}"
        )

    @pytest.mark.parametrize("option_type", [OptionType.CALL, OptionType.PUT])
    def test_floor_uses_spot_when_spot_above_strike(self, option_type):
        """Short ITM call / OTM put where K < S → floor stays at 0.05*S."""
        S = 100_000.0
        K = 50_000.0  # K = 0.5 * S
        size = 1.0
        sigma = 0.001
        result = compute_position_margin(
            S=S, K=K, sigma=sigma, size=size,
            option_type=option_type, is_long=False,
        )
        # New floor = 0.05 * max(S, K) * size = 0.05 * 100_000 = 5000.
        # SPAN may produce more, but floor minimum is 5000.
        assert result.initial_margin >= 5000.0 - 1e-6


class TestWidenedGridProducesMeaningfulMargin:
    """The widened grid (with -50% spot shock) should produce a meaningful
    SPAN-derived margin for previously-floor-bound positions."""

    def test_short_otm_put_50pct_below_spot_captured_by_minus50_shock(self):
        """A short put at K = 0.5*S, σ=0.6: with the OLD ±20% grid the put
        stays well OTM in every shock and falls back to the floor; with the
        NEW ±50% grid, the -50% spot shock pushes K to ATM and the SPAN
        scenario produces a non-trivial loss.
        """
        S = 100_000.0
        K = 50_000.0
        size = 1.0
        sigma = 0.6  # realistic crypto vol
        result = compute_position_margin(
            S=S, K=K, sigma=sigma, size=size,
            option_type=OptionType.PUT, is_long=False,
        )
        # Old floor = 0.05 * S * size = 5000. With the new grid + ATM scenario
        # at -50% shock, the margin should be substantially larger than the
        # old floor — at least 2× larger (loose bound; the actual margin
        # depends on BS at S'=50k, K=50k, σ=0.6).
        assert result.initial_margin > 10_000.0, (
            f"Widened grid should produce meaningful margin, got {result.initial_margin}"
        )

    def test_worst_scenario_label_can_use_extreme_shocks(self):
        """For a position whose worst case is at the -50% extreme, the
        worst_scenario string should reference one of the new shocks."""
        S = 100_000.0
        K = 50_000.0
        size = 1.0
        sigma = 0.6
        result = compute_position_margin(
            S=S, K=K, sigma=sigma, size=size,
            option_type=OptionType.PUT, is_long=False,
        )
        # The worst case for a short put far OTM is when spot crashes —
        # likely the -50% shock. Confirm via the worst_scenario string.
        assert "spot:-50%" in result.worst_scenario or "spot:-30%" in result.worst_scenario


class TestMonotonicityVsOldBehavior:
    """Hand-computed values: new SPAN+floor should never produce LESS margin
    than the old SPAN+floor for the same inputs.

    We can't directly compare against old code without keeping it around, but
    we can pin the new behavior at known points and assert it's at least the
    old floor (5% of notional with old definition).
    """

    @pytest.mark.parametrize("S", [10.0, 100.0, 100_000.0])
    @pytest.mark.parametrize("k_ratio", [0.3, 0.5, 1.0, 1.5, 2.0])
    @pytest.mark.parametrize("option_type", [OptionType.CALL, OptionType.PUT])
    def test_margin_at_least_old_floor(self, S, k_ratio, option_type):
        K = S * k_ratio
        size = 1.0
        sigma = 0.6
        result = compute_position_margin(
            S=S, K=K, sigma=sigma, size=size,
            option_type=option_type, is_long=False,
        )
        old_floor = 0.05 * S * size  # = 0.05 * notional
        assert result.initial_margin >= old_floor - 1e-6
```

- [ ] **Step 2: Run tests, expect them to fail**

Run: `PYTHONPATH=. uv run --python 3.11 python -m pytest tests/test_span_margin.py -v 2>&1 | tail -30`
Expected: failures in `TestSpotShocksGrid` (current grid lacks ±50%, ±30%) and `TestStrikeAwareFloor::test_floor_uses_strike_when_strike_above_spot` (current floor doesn't scale with K). `TestWidenedGridProducesMeaningfulMargin` may also fail. Some tests may pass coincidentally.

This is the intended red state — Task 2 will turn them green.

---

## Task 2: Production fix in `core/margin.py`

**Files:**
- Modify: `core/margin.py:27` (SPOT_SHOCKS) and `core/margin.py:94` (floor formula).

- [ ] **Step 1: Widen SPOT_SHOCKS**

Edit `core/margin.py`. Find:

```python
SPOT_SHOCKS = [-0.20, -0.10, 0.0, 0.10, 0.20]
VOL_SHOCKS = [0.8, 1.0, 1.2]
```

Replace `SPOT_SHOCKS` with:

```python
# Audit critical #5: ±20% was too narrow — crypto routinely moves 30-50%
# in a day (March 2020, May 2021, FTX). 9 spot shocks × 3 vol shocks = 27
# scenarios per position (was 15). Negligible compute impact.
SPOT_SHOCKS = [-0.50, -0.30, -0.20, -0.10, 0.0, 0.10, 0.20, 0.30, 0.50]
VOL_SHOCKS = [0.8, 1.0, 1.2]
```

- [ ] **Step 2: Make the floor strike-aware**

Find in `compute_position_margin` (around line 93-94):

```python
    # floor: at least 5% of notional
    worst_loss = max(worst_loss, 0.05 * notional)
```

Replace with:

```python
    # floor: at least 5% of notional-at-risk. Uses max(S, K) instead of S
    # so deep-ITM short positions (K > S) get a strike-scaled floor rather
    # than the under-collateralizing spot-only floor.
    notional_at_risk = abs(size) * max(S, K)
    worst_loss = max(worst_loss, 0.05 * notional_at_risk)
```

The existing line `notional = abs(size) * S` (line 57) stays — it's used for nothing else after this change, but removing it would just be incidental cleanup. Leave it.

- [ ] **Step 3: Run the new tests, expect green**

Run: `PYTHONPATH=. uv run --python 3.11 python -m pytest tests/test_span_margin.py -v 2>&1 | tail -30`
Expected: all green. Counts: 5 grid shape tests + 4 floor parametric (2 × 2) + 2 widened-grid tests + 30 monotonicity parametric (3 × 5 × 2) = 41 tests total.

- [ ] **Step 4: Run full suite**

Run: `PYTHONPATH=. uv run --python 3.11 python -m pytest tests/ 2>&1 | tail -5`
Expected: 1220 + 41 = ~1261 passed. Any failures handled in Task 3.

- [ ] **Step 5: Sanity-check interactively**

Run:
```bash
PYTHONPATH=. uv run --python 3.11 python -c "
from core.margin import compute_position_margin, SPOT_SHOCKS
from core.types import OptionType

print(f'New SPOT_SHOCKS: {SPOT_SHOCKS}')

# Short OTM put at K=0.5*S, sigma=60% (used to floor at 5% notional = \$5000)
result = compute_position_margin(
    S=100_000.0, K=50_000.0, sigma=0.6, size=1.0,
    option_type=OptionType.PUT, is_long=False,
)
print(f'Short OTM put @ K=\$50k S=\$100k: margin=\${result.initial_margin:,.2f} scenario={result.worst_scenario}')

# Short ITM put at K=1.5*S — floor should now scale with K
result = compute_position_margin(
    S=100_000.0, K=150_000.0, sigma=0.001, size=1.0,
    option_type=OptionType.PUT, is_long=False,
)
print(f'Short ITM put @ K=\$150k S=\$100k (low sigma): margin=\${result.initial_margin:,.2f}')
"
```
Expected:
```
New SPOT_SHOCKS: [-0.5, -0.3, -0.2, -0.1, 0.0, 0.1, 0.2, 0.3, 0.5]
Short OTM put @ K=$50k S=$100k: margin=$<X> scenario=spot:-50%,vol:1.2x  (or similar — non-trivial)
Short ITM put @ K=$150k S=$100k (low sigma): margin=$7500.00  (= 0.05 * 150_000)
```

- [ ] **Step 6: Checkpoint**

```bash
git status --short
git diff --stat core/margin.py
```
**Do not commit.**

---

## Task 3: Cascade triage

**Files:**
- Modify (as needed): test files that fail.
- Modify: `docs/superpowers/specs/2026-05-02-span-widen-strike-aware-floor-design.md` (Findings).

- [ ] **Step 1: Run full suite, capture output**

Run: `PYTHONPATH=. uv run --python 3.11 python -m pytest tests/ 2>&1 | tee /tmp/cascade5.log | tail -30`

- [ ] **Step 2: Likely Bucket 1 — `tests/test_strategies.py`**

The audit-flagged shape check `assert a.max_loss < btc_spot * 0.1` may now fail because widened SPAN can push max_loss past 10% of spot. If so, this test was a *too-loose shape check that happened to pass under the buggy SPAN*. Two options:
  (a) Loosen the bound (e.g., `< btc_spot * 0.5`) — preserves the shape check spirit (max_loss bounded) at a more realistic threshold.
  (b) Remove the check and replace with something more meaningful.

Pick (a) — minimum change. Edit the bound to a value that holds for the new SPAN.

If this test passes anyway: skip.

- [ ] **Step 3: Classify any other failures**

For each failure, classify Bucket 1/2/3 per the established protocol (bugs #1–#4). Most likely Bucket 1: a test pinned the old margin number. Recompute via `compute_position_margin` on paper-derived inputs, never by running production output.

- [ ] **Step 4: Re-run, confirm green**

Run: `PYTHONPATH=. uv run --python 3.11 python -m pytest tests/ 2>&1 | tail -5`

- [ ] **Step 5: Log Findings to spec**

If clean, append:

```markdown
### Cascade triage (2026-05-02)

**Result: clean.** Suite ran <N> passed, 18 skipped, 0 failed. <Note any test_strategies bound update.>
```

If a test_strategies bound was loosened, document that too.

- [ ] **Step 6: Checkpoint**

```bash
git status --short
```
**Do not commit.**

---

## Task 4: Final verification

- [ ] **Step 1: Re-run full suite**

Run: `PYTHONPATH=. uv run --python 3.11 python -m pytest tests/ 2>&1 | tail -3`
Expected: all green.

- [ ] **Step 2: Print final summary to user**

Output:
- Tests added (~41).
- Cascade-triage edits, by bucket.
- Findings logged.
- Final test-suite count.
- Reminder: nothing committed.
- Reminder of mainnet completion path: wider VOL_SHOCKS, probabilistic SPAN, per-asset shock calibration.

---

## Self-Review

**Spec coverage:** Each spec section maps to a task — wider grid (Task 2 step 1), strike-aware floor (Task 2 step 2), test categories (Task 1), cascade (Task 3), deferred follow-ups (in spec, not in plan).

**Placeholder scan:** No "TBD" / "TODO" / "fill in details". The Bucket 1 "loosen the bound" example is intentional — actual value depends on actual failure.

**Type consistency:** `compute_position_margin` signature unchanged. `SPOT_SHOCKS` is a module-level list — same name, same type. `notional_at_risk` is a new local variable in `compute_position_margin`; not exposed.

**No-commit constraint:** All "Step N: Commit" replaced with "Step N: Checkpoint".
