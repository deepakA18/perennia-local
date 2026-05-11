# Phase 2a: Rayon Margin Parallelism Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Close the three Phase 1 margin bench gaps (3-7× over budget) by parallelizing SPAN scenario loops and the batched form with `rayon::par_iter`. Bit-identical numerical results vs the existing sequential implementation.

**Architecture:** Three function bodies in `perennia_math/src/margin.rs` get `par_iter`. The reductions are max/min (associative & commutative) so parallel order doesn't change the result. No signature changes. No PyO3 boundary changes. No Python-side changes. The 50-term everlasting sum inside each scenario stays sequential (Phase 1 determinism contract; too small to benefit anyway).

**Tech Stack:** Rust 1.85, rayon 1.10 (already in `Cargo.toml` from Phase 1). Criterion benches already in place.

**Spec:** [docs/superpowers/specs/2026-05-12-rust-kernel-2a-rayon-margin-design.md](../specs/2026-05-12-rust-kernel-2a-rayon-margin-design.md)

---

## File Structure

**Modified files (only):**

```
perennia_math/src/margin.rs    # Three function bodies + one new import
docs/superpowers/specs/2026-05-11-rust-kernel-task15-skip.md    # Update margin gap status
```

**Not touched:** every other file. No new files. No `Cargo.toml` changes (rayon is already a dep). No PyO3 changes. No Python overrides. No CI changes.

---

## Task 1: Parallelize `compute_position_margin` SPAN scenarios

**Files:**
- Modify: `perennia_math/src/margin.rs`

This task adds the `rayon` import and parallelizes the 15 spot × 3 vol = 45 SPAN scenario nested loop in `compute_position_margin`. Existing unit tests verify bit-identical results.

- [ ] **Step 1: Read current state**

Run: `cargo test --manifest-path perennia_math/Cargo.toml --lib margin`
Expected: all margin tests pass (the Phase 1 baseline). Note the test names; you'll re-run them after the change.

- [ ] **Step 2: Add `rayon::prelude` import at the top of `perennia_math/src/margin.rs`**

Find the existing imports block at the top of the file. After the existing `use` lines, add:

```rust
use rayon::prelude::*;
```

The full import block should now look approximately like:

```rust
//! Portfolio margin engine. Mirrors core/margin.py.
//! SPAN-like scenario analysis: 15 spot shocks × 3 vol shocks = 45 scenarios.

use crate::everlasting::{everlasting_price, DEFAULT_FUNDING_PERIOD};
use crate::types::{Leg, MarginResult, OptionType, Side};
use rayon::prelude::*;
```

(Keep `DEFAULT_FUNDING_PERIOD` import if it's there for tests; otherwise leave imports as they are.)

- [ ] **Step 3: Replace the SPAN scenario nested loop in `compute_position_margin`**

In `perennia_math/src/margin.rs`, find the `compute_position_margin` function. Locate the block that currently looks like:

```rust
    let mut worst_loss = 0.0_f64;
    let mut worst_desc = String::new();

    for &spot_shock in &SPOT_SHOCKS {
        for &vol_mult in &VOL_SHOCKS {
            let s_shocked = s * (1.0 + spot_shock);
            let sigma_shocked = sigma * vol_mult;
            if s_shocked <= 0.0 || sigma_shocked <= 0.01 {
                continue;
            }
            let new_price = everlasting_price(s_shocked, k, sigma_shocked, r, f, option_type, 50);
            let pnl = (entry_price - new_price) * abs_size;
            let loss = -pnl;
            if loss > worst_loss {
                worst_loss = loss;
                worst_desc = format!("spot:{:+.0}%,vol:{:.1}x", spot_shock * 100.0, vol_mult);
            }
        }
    }
```

Replace it with:

```rust
    // Build the (spot_shock, vol_mult) scenario list once, then evaluate in
    // parallel. Reduction is `max` over loss (associative & commutative), so
    // parallel order doesn't change the result.
    let scenarios: Vec<(f64, f64)> = SPOT_SHOCKS
        .iter()
        .flat_map(|&s_shock| VOL_SHOCKS.iter().map(move |&v_mult| (s_shock, v_mult)))
        .collect();

    let (worst_loss, worst_desc) = scenarios
        .into_par_iter()
        .map(|(spot_shock, vol_mult)| {
            let s_shocked = s * (1.0 + spot_shock);
            let sigma_shocked = sigma * vol_mult;
            if s_shocked <= 0.0 || sigma_shocked <= 0.01 {
                return (0.0_f64, String::new());
            }
            let new_price = everlasting_price(s_shocked, k, sigma_shocked, r, f, option_type, 50);
            let pnl = (entry_price - new_price) * abs_size;
            let loss = -pnl;
            let desc = if loss > 0.0 {
                format!("spot:{:+.0}%,vol:{:.1}x", spot_shock * 100.0, vol_mult)
            } else {
                String::new()
            };
            (loss, desc)
        })
        .reduce(
            || (0.0_f64, String::new()),
            |a, b| if a.0 >= b.0 { a } else { b },
        );
```

The lines after this block (the `notional_at_risk` floor and the `MarginResult { ... }` return) stay unchanged.

- [ ] **Step 4: Run all margin tests to verify bit-identical results**

Run: `cargo test --manifest-path perennia_math/Cargo.toml --lib margin`
Expected: all margin tests pass with the same count as Step 1. The numerical test (`short_position_margin_matches_python_reference`) must pass — that's the bit-identical check.

If `short_position_margin_matches_python_reference` fails: the parallel implementation is producing a different number than sequential. Most likely a copy-paste typo (wrong variable name in the closure body). Re-check that `s`, `k`, `sigma`, `r`, `f`, `option_type`, `abs_size`, `entry_price` are all referenced exactly as in the original loop.

- [ ] **Step 5: Run the full kernel test suite**

Run: `cargo test --manifest-path perennia_math/Cargo.toml --lib`
Expected: all 28 tests pass.

- [ ] **Step 6: Run clippy**

Run: `cargo clippy --manifest-path perennia_math/Cargo.toml --all-targets -- -W clippy::pedantic 2>&1 | grep -E "(margin.*error|par_iter|rayon)" | head -10`
Expected: no `error:` lines for the margin module.

- [ ] **Step 7: Stage (DO NOT COMMIT — user commits at the end)**

Run: `git add perennia_math/src/margin.rs`
Then `git status` to confirm only `margin.rs` is staged.

---

## Task 2: Parallelize `compute_spread_margin`

**Files:**
- Modify: `perennia_math/src/margin.rs`

Two loops to parallelize: the pure-spot sweep across the strike-aware grid, and the SPAN vol×spot block.

- [ ] **Step 1: Locate the spot-sweep loop in `compute_spread_margin`**

In `perennia_math/src/margin.rs`, find the block in `compute_spread_margin` that currently looks like:

```rust
    let mut worst_pnl = f64::INFINITY;
    let mut worst_spot = s;

    // Pure spot sweep at current vol.
    for &s_test in &grid {
        if s_test <= 0.0 { continue; }
        let mut portfolio_pnl = 0.0;
        for leg in legs {
            let entry = everlasting_price(s, leg.strike, sigma, r, f, leg.option_type, 50);
            let test = everlasting_price(s_test, leg.strike, sigma, r, f, leg.option_type, 50);
            portfolio_pnl += (test - entry) * leg.size * leg.sign();
        }
        if portfolio_pnl < worst_pnl {
            worst_pnl = portfolio_pnl;
            worst_spot = s_test;
        }
    }
```

- [ ] **Step 2: Replace the spot-sweep loop with `par_iter` reduction**

Replace the block above with:

```rust
    // Pure spot sweep at current vol — parallel reduction over (pnl, spot).
    // `min` over pnl is associative & commutative; tiebreak by lower spot for
    // deterministic worst_spot when two grid points produce identical pnl.
    let (sweep_worst_pnl, sweep_worst_spot) = grid
        .par_iter()
        .filter(|&&s_test| s_test > 0.0)
        .map(|&s_test| {
            let mut portfolio_pnl = 0.0;
            for leg in legs {
                let entry = everlasting_price(s, leg.strike, sigma, r, f, leg.option_type, 50);
                let test = everlasting_price(s_test, leg.strike, sigma, r, f, leg.option_type, 50);
                portfolio_pnl += (test - entry) * leg.size * leg.sign();
            }
            (portfolio_pnl, s_test)
        })
        .reduce(
            || (f64::INFINITY, s),
            |a, b| {
                if b.0 < a.0 || (b.0 == a.0 && b.1 < a.1) { b } else { a }
            },
        );

    let mut worst_pnl = sweep_worst_pnl;
    let mut worst_spot = sweep_worst_spot;
```

- [ ] **Step 3: Locate the SPAN vol×spot loop**

Right after the spot-sweep block, find the SPAN block that currently looks like:

```rust
    // SPAN-style vol shocks at the SPAN spot grid.
    for &vol_mult in &VOL_SHOCKS {
        let sigma_shocked = sigma * vol_mult;
        for &spot_shock in &SPOT_SHOCKS {
            let s_shocked = s * (1.0 + spot_shock);
            if s_shocked <= 0.0 || sigma_shocked <= 0.01 { continue; }
            let mut portfolio_pnl = 0.0;
            for leg in legs {
                let entry = everlasting_price(s, leg.strike, sigma, r, f, leg.option_type, 50);
                let test = everlasting_price(s_shocked, leg.strike, sigma_shocked, r, f, leg.option_type, 50);
                portfolio_pnl += (test - entry) * leg.size * leg.sign();
            }
            if portfolio_pnl < worst_pnl {
                worst_pnl = portfolio_pnl;
                worst_spot = s_shocked;
            }
        }
    }
```

- [ ] **Step 4: Replace the SPAN block with parallel reduction**

Replace the block above with:

```rust
    // SPAN-style vol×spot scenarios — parallel reduction, same shape as the
    // spot sweep above. Merged with the running (worst_pnl, worst_spot)
    // after the reduce.
    let span_scenarios: Vec<(f64, f64)> = SPOT_SHOCKS
        .iter()
        .flat_map(|&s_shock| VOL_SHOCKS.iter().map(move |&v_mult| (s_shock, v_mult)))
        .collect();

    let (span_worst_pnl, span_worst_spot) = span_scenarios
        .into_par_iter()
        .map(|(spot_shock, vol_mult)| {
            let s_shocked = s * (1.0 + spot_shock);
            let sigma_shocked = sigma * vol_mult;
            if s_shocked <= 0.0 || sigma_shocked <= 0.01 {
                return (f64::INFINITY, s);
            }
            let mut portfolio_pnl = 0.0;
            for leg in legs {
                let entry = everlasting_price(s, leg.strike, sigma, r, f, leg.option_type, 50);
                let test = everlasting_price(s_shocked, leg.strike, sigma_shocked, r, f, leg.option_type, 50);
                portfolio_pnl += (test - entry) * leg.size * leg.sign();
            }
            (portfolio_pnl, s_shocked)
        })
        .reduce(
            || (f64::INFINITY, s),
            |a, b| {
                if b.0 < a.0 || (b.0 == a.0 && b.1 < a.1) { b } else { a }
            },
        );

    if span_worst_pnl < worst_pnl || (span_worst_pnl == worst_pnl && span_worst_spot < worst_spot) {
        worst_pnl = span_worst_pnl;
        worst_spot = span_worst_spot;
    }
```

Everything after this point (the `max_loss` calculation, `is_defined_risk` call, premium floor, `MarginResult` return) stays unchanged.

- [ ] **Step 5: Run all margin tests**

Run: `cargo test --manifest-path perennia_math/Cargo.toml --lib margin`
Expected: all tests pass, especially `spread_margin_long_call_spread_matches_python_reference` (bit-identical check). Tolerance is `1e-6` from the existing test.

If the spread margin test fails: most likely cause is the tiebreaker in the reduce. The original sequential code uses strict `<` (so the first occurrence of the minimum wins). My replacement uses `<` plus a tiebreaker on spot value. If the test is strict bit-identical and the sequential code's "first wins" produces a different `worst_spot`, the tolerance check on `initial_margin` should still pass (since `initial_margin` depends on `worst_pnl` magnitude, not on `worst_spot`). But if the test asserts on `worst_scenario` string content, the tiebreaker may matter.

To diagnose: print both `worst_pnl` and `worst_spot` from the failing test input and compare against Python. If `initial_margin` matches but the description string differs, that's the tiebreaker — and the test currently doesn't assert on the string, so it should still pass. If `initial_margin` differs, there's a real bug — recheck the closure body for typos.

- [ ] **Step 6: Run the full kernel test suite**

Run: `cargo test --manifest-path perennia_math/Cargo.toml --lib`
Expected: all 28 tests pass.

- [ ] **Step 7: Run clippy**

Run: `cargo clippy --manifest-path perennia_math/Cargo.toml --all-targets -- -W clippy::pedantic 2>&1 | grep -E "(margin.*error|par_iter|rayon)" | head -10`
Expected: no `error:` lines.

- [ ] **Step 8: Stage (DO NOT COMMIT)**

Run: `git add perennia_math/src/margin.rs`

---

## Task 3: Parallelize `compute_position_margin_batch`

**Files:**
- Modify: `perennia_math/src/margin.rs`

One-line change in spirit: replace the sequential `iter().map().collect()` with `par_iter().map().collect()`.

- [ ] **Step 1: Locate the existing `compute_position_margin_batch` body**

In `perennia_math/src/margin.rs`, find the function that currently looks like:

```rust
pub fn compute_position_margin_batch(inputs: &[PositionMarginInput]) -> Vec<MarginResult> {
    inputs.iter().map(|i| {
        compute_position_margin(i.s, i.k, i.sigma, i.size, i.option_type, i.is_long, i.r, i.f)
    }).collect()
}
```

(Keep the `#[must_use]` attribute and doc comment unchanged.)

- [ ] **Step 2: Replace with `par_iter`**

Replace the body with:

```rust
pub fn compute_position_margin_batch(inputs: &[PositionMarginInput]) -> Vec<MarginResult> {
    inputs.par_iter().map(|i| {
        compute_position_margin(i.s, i.k, i.sigma, i.size, i.option_type, i.is_long, i.r, i.f)
    }).collect()
}
```

`rayon::par_iter().collect()` preserves the input ordering, so the per-element correspondence with `inputs` is unchanged.

- [ ] **Step 3: Run batch test specifically**

Run: `cargo test --manifest-path perennia_math/Cargo.toml --lib margin::tests::batch_margin`
Expected: `batch_margin_matches_singular_per_position` passes. This test asserts that batch output equals singular output for each position with `< 1e-10` tolerance — bit-identical check.

- [ ] **Step 4: Run the full kernel test suite**

Run: `cargo test --manifest-path perennia_math/Cargo.toml --lib`
Expected: all 28 tests pass.

- [ ] **Step 5: Run the Python agreement suite — this is the cross-implementation check**

Make sure the wheel is built first:

```bash
uv run maturin develop --release -m perennia_math/Cargo.toml
```

Then:

```bash
uv run pytest tests/test_rust_kernel_agreement.py -v
```

Expected: all 18 hypothesis property tests pass. Total runtime ~10-20 seconds. The `test_compute_position_margin_agreement` and `test_batch_position_margin_matches_singular` tests are the critical ones — they assert bit-identical (within tolerance) results between the parallelized Rust kernel and the sequential Python reference across thousands of random inputs.

If any test fails: the parallelization is producing different numerical results than the sequential Python implementation. This shouldn't happen because the parallelized reductions are over max/min, which are associative and commutative. If it does happen, look for typos in the closure body or in the reduction merge function.

- [ ] **Step 6: Run clippy**

Run: `cargo clippy --manifest-path perennia_math/Cargo.toml --all-targets -- -W clippy::pedantic 2>&1 | grep -E "(margin.*error|par_iter|rayon)" | head -10`
Expected: no `error:` lines.

- [ ] **Step 7: Stage (DO NOT COMMIT)**

Run: `git add perennia_math/src/margin.rs`

---

## Task 4: Run benchmarks, verify ship gates, update task15-skip doc

**Files:**
- Modify: `docs/superpowers/specs/2026-05-11-rust-kernel-task15-skip.md`

This is the verification task. Run criterion benches, confirm the three margin functions now meet their Phase 1 p50 budgets, and update the Task 15 skip doc to reflect that the margin gaps are closed.

- [ ] **Step 1: Run all criterion benches**

Run: `cargo bench --manifest-path perennia_math/Cargo.toml 2>&1 | tee /tmp/2a_bench_output.txt`
Expected: bench takes 2-5 minutes to complete. Output includes timing distributions for each bench.

- [ ] **Step 2: Extract the three margin bench results**

Look in `/tmp/2a_bench_output.txt` for the three relevant benches:

- `compute_position_margin short 45 scenarios`
- `compute_position_margin_batch x100`
- `compute_spread_margin 4-leg condor`

For each, find the line like:
```
compute_position_margin short 45 scenarios   time:   [X.X µs Y.Y µs Z.Z µs]
```
The middle number is the median (p50).

Compare to Phase 1 budgets:

| Bench | p50 budget | Phase 1 sequential | Phase 2a parallel | Pass? |
|---|---|---|---|---|
| `compute_position_margin short 45 scenarios` | < 15 µs | 58.4 µs | (measure) | (yes/no) |
| `compute_position_margin_batch x100` | < 1.5 ms | 4.52 ms | (measure) | (yes/no) |
| `compute_spread_margin 4-leg condor` | < 250 µs | 1.73 ms | (measure) | (yes/no) |

All three should now pass. If any p50 still misses budget: report DONE_WITH_CONCERNS with the specific bench and gap; the most likely cause is small-input dispatch overhead (covered in the spec's risks section).

- [ ] **Step 3: Verify the other benches didn't regress**

Same `/tmp/2a_bench_output.txt`. Check the unchanged benches:

| Bench | p50 budget | Phase 1 measured | Phase 2a measured (should match Phase 1) |
|---|---|---|---|
| `bs_price atm 1h` | < 80 ns | 12.1 ns | (measure — should be ≈ 12 ns) |
| `bs_greeks atm 1h` | < 120 ns | 20.2 ns | (measure — should be ≈ 20 ns) |
| `everlasting_price_and_greeks atm 50 terms` | < 3 µs | 1.41 µs | (measure — should be ≈ 1.4 µs) |
| `liquidation_price short call` | < 5 ms | 5.88 ms | (measure — should be ≈ 5.9 ms; this one is sequential-by-nature) |

Expected: BS / everlasting numbers should match Phase 1 within ±10% variance (no changes to those functions). `liquidation_price` should also match Phase 1 (no changes there).

If any of these regress > 20%: investigate. Could be CPU contention from rayon pool initialization, or unrelated noise. Re-run the bench in isolation: `cargo bench --manifest-path perennia_math/Cargo.toml -- bs_price` to confirm.

- [ ] **Step 4: Update `docs/superpowers/specs/2026-05-11-rust-kernel-task15-skip.md`**

Open `docs/superpowers/specs/2026-05-11-rust-kernel-task15-skip.md`. Find the section titled "Margin benches that miss budget (Phase 2 territory)" with the table that lists the four margin gaps.

Replace that section with:

```markdown
## Margin benches: closed in Phase 2a (rayon parallelism)

Phase 2a closed three of the four margin gaps via `rayon::par_iter` over
SPAN scenarios, the strike-sample grid, and the batched form. See
[2026-05-12-rust-kernel-2a-rayon-margin-design.md](2026-05-12-rust-kernel-2a-rayon-margin-design.md).

| Bench | Budget (p50) | Phase 1 (sequential) | Phase 2a (rayon) | Status |
|---|---|---|---|---|
| `compute_position_margin` | < 15 µs | 58.4 µs | <FILL-IN µs | <PASS/FAIL> |
| `compute_position_margin_batch x100` | < 1.5 ms | 4.52 ms | <FILL-IN ms | <PASS/FAIL> |
| `compute_spread_margin 4-leg condor` | < 250 µs | 1.73 ms | <FILL-IN µs | <PASS/FAIL> |
| `liquidation_price short call` | < 5 ms | 5.88 ms | <FILL-IN ms | <PASS/FAIL — sequential by nature> |

`liquidation_price` stays sequential — bisection is inherently serial.
The 1.18× gap is within the spec's "miss by <2×" tolerance band and is
accepted as-is.
```

Replace `<FILL-IN ...>` and `<PASS/FAIL>` placeholders with the actual measured numbers from Step 2. Keep the rest of the doc unchanged.

- [ ] **Step 5: Stage both files (DO NOT COMMIT)**

Run: `git add perennia_math/src/margin.rs docs/superpowers/specs/2026-05-11-rust-kernel-task15-skip.md`
Then: `git status` to confirm both files are staged.

- [ ] **Step 6: Report final state**

Print:
- The three margin bench p50 numbers vs their budgets (pass/fail)
- Confirmation that all 28 Rust unit tests pass
- Confirmation that all 18 Python hypothesis property tests pass
- `git diff --staged --shortstat` to show the total change size

If everything green: the user will commit the staged changes when ready.

---

## Self-Review

**1. Spec coverage check.** For each spec section/requirement, name the task that implements it:

| Spec requirement | Task |
|---|---|
| Goal 1: `compute_position_margin` p50 < 15 µs | Task 1 (parallelize) + Task 4 (verify) |
| Goal 2: `compute_position_margin_batch x100` p50 < 1.5 ms | Task 3 (parallelize) + Task 4 (verify) |
| Goal 3: `compute_spread_margin` p50 < 250 µs | Task 2 (parallelize) + Task 4 (verify) |
| Goal 4: bit-identical numerical results (hypothesis tests pass at 1e-10/1e-6) | Task 3 Step 5 (Python agreement suite) |
| Goal 5: all 28 Rust unit tests pass | Tasks 1, 2, 3 each run full suite |
| Goal 6: no signature changes | Verified by the unchanged unit tests + agreement tests |
| Goal 7: no Python-side changes | No tasks modify Python files |
| Architecture: `rayon::prelude::*` import | Task 1 Step 2 |
| Architecture: max/min reductions preserve numerical determinism | Tasks 1, 2 use `reduce` with max/min merger; Task 3's batch is element-independent |
| Out-of-scope: injectable pool / liquidation parallel / inner-sum parallel | No tasks touch these |
| Risk mitigation: `.with_min_len(N)` if small-input regression | Task 4 Step 2 calls out reporting concern if benches miss; mitigation deferred to a follow-up if needed |
| Update task15-skip doc | Task 4 Step 4 |

**2. Placeholder scan.** Searched the plan for forbidden patterns:
- "TBD" / "TODO" / "implement later" — none
- "Add appropriate error handling" — none
- "Write tests for the above" — none (all existing tests used)
- "Similar to Task N" — none (each task's code is self-contained)
- The `<FILL-IN ...>` and `<PASS/FAIL>` in Task 4 Step 4 are explicitly meant to be filled in from the bench output at run time — that's measurement output, not a planning placeholder.

**3. Type consistency.** Spot-checked:
- `compute_position_margin` signature unchanged across tasks
- `compute_spread_margin` signature unchanged across tasks
- `compute_position_margin_batch` signature unchanged across tasks
- `PositionMarginInput` field access (`i.s`, `i.k`, etc.) matches Phase 1 type definition
- Reduction return shapes consistent: `(f64, String)` for SPAN, `(f64, f64)` for spot sweep
- Identity values consistent: `(0.0, String::new())` for max-loss; `(f64::INFINITY, s)` for min-pnl

---

## Execution Handoff

Plan complete and saved to `docs/superpowers/plans/2026-05-12-rust-kernel-2a-rayon-margin.md`. Two execution options:

**1. Subagent-Driven (recommended)** — I dispatch a fresh subagent per task, two-stage review between tasks, fast iteration. Tight fit here because the plan is small (4 tasks) and the existing test suites give clean pass/fail signals between tasks.

**2. Inline Execution** — Execute the 4 tasks in this session using executing-plans, batched checkpoints for review.

Which approach?
