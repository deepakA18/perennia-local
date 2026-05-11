# Phase 2a: Rayon Margin Parallelism — Design

**Date:** 2026-05-12
**Status:** Draft (awaiting user review)
**Phase:** 2a of Phase 2 (single subsystem; 2b–2e independently scoped — see Phase 1 spec)

## Problem

Phase 1's [criterion benches](2026-05-11-rust-kernel-task15-skip.md) showed three of the seven kernel functions missing their spec p50 budgets by 3–7×:

| Bench | Phase 1 budget (p50) | Phase 1 measured (p50) | Gap |
|---|---|---|---|
| `compute_position_margin` (45 SPAN scenarios) | < 15 µs | 58.4 µs | 3.9× over |
| `compute_position_margin_batch x100` | < 1.5 ms | 4.52 ms | 3.0× over |
| `compute_spread_margin` (4-leg condor) | < 250 µs | 1.73 ms | 6.9× over |
| `liquidation_price` (short call) | < 5 ms | 5.88 ms | 1.18× over |

The Phase 1 spec deferred this to Phase 2's rayon-driven risk service. 2a closes the gap inside the existing kernel — no architecture changes, no IPC, no standalone service.

`bs_price`, `bs_greeks`, and `everlasting_price_and_greeks` already meet their gates by 2–7× (LLVM autovectorization + libm `erf`). No change needed there.

## Goals

1. `compute_position_margin` (short, 45 scenarios) p50 < 15 µs, p99 < 40 µs
2. `compute_position_margin_batch x100` p50 < 1.5 ms, p99 < 3 ms
3. `compute_spread_margin` (4-leg condor) p50 < 250 µs, p99 < 600 µs
4. Bit-identical numerical results vs Phase 1 sequential implementation (all 18 hypothesis property tests still pass at the existing 1e-10 / 1e-6 tolerances)
5. All 28 Rust unit tests still pass
6. No signature changes to public kernel functions
7. No Python-side changes

## Non-goals

- Inject a custom `rayon::ThreadPool` parameter. Phase 1 spec proposed this for the future standalone service (2d). 2a uses the global pool; adding a pool parameter ripples to PyO3 wrappers and is YAGNI for in-process use.
- Parallelize `liquidation_price`. Bisection is inherently sequential — each iteration depends on the previous midpoint. No win possible. The 1.18× gap is acceptable (within Phase 1's "miss by <2×" tolerance band).
- Parallelize the 50-term everlasting sum. Phase 1 spec requires left-to-right summation for bit-identical Python parity. Parallelizing would change rounding. The 50 terms are also too small for rayon to be a win.
- Tokio runtime isolation, per-symbol sharding hooks, event/replay log, IPC layer — all deferred to 2b-2e (independent subsystems per Phase 1 spec).

## Scope

**In scope (Phase 2a):**

- Modify `perennia_math/src/margin.rs` to add `rayon::par_iter` in three functions: `compute_position_margin`, `compute_spread_margin`, `compute_position_margin_batch`.
- Add `use rayon::prelude::*;` import to `margin.rs`.
- Re-run criterion benches to verify gates met.
- Update [docs/superpowers/specs/2026-05-11-rust-kernel-task15-skip.md](2026-05-11-rust-kernel-task15-skip.md) to mark the margin gaps as closed.

**Out of scope (Phase 2a):**

- All architecture changes (no service split, no IPC, no event log)
- All non-margin functions
- Any Python-side code, PyO3 boundary, or feature flag wiring
- CI matrix changes

## Architectural decisions

### Why rayon is safe here (numerical determinism)

The three target functions perform **reductions that are associative and commutative** over scenarios:

- `compute_position_margin`: `max` of per-scenario loss across 45 scenarios
- `compute_spread_margin`: `min` of per-grid-point portfolio PnL across ~150 grid points, plus the same SPAN block
- `compute_position_margin_batch`: independent computation per position, then `Vec::collect`

For max/min reductions, parallel order doesn't change the result. For batch's `collect`, each position's result is independent and `par_iter().collect()` preserves input ordering (rayon guarantees this).

**Bit-identical** to the Phase 1 sequential implementation. The Phase 1 hypothesis suite ([tests/test_rust_kernel_agreement.py](../../../tests/test_rust_kernel_agreement.py)) tests numerical agreement at 1e-10 vs Python; these tests will pass unchanged.

### What we explicitly do *not* parallelize

The `everlasting_price` 50-term sum inside each scenario is sequential. Two reasons:

1. **Phase 1 determinism contract:** Phase 1 spec requires left-to-right summation for bit-identical Python parity. Rayon doesn't guarantee summation order.
2. **Too small to benefit:** 50 terms × ~28 ns/BS-call = ~1.4 µs total. Rayon's task dispatch overhead is ~100 ns to ~1 µs per task — comparable to the work itself. No speedup.

The win comes from parallelizing the *outer* loops (45 scenarios, ~150 grid points, 100-position batches), where each parallel unit is ~5 µs of work — well above dispatch overhead.

### `String` allocation in the SPAN reduction

Sequential code tracks `worst_desc: String` as a side-effect of finding the worst scenario. Parallel `reduce` must produce a `(loss, desc)` tuple per scenario, then merge — meaning we allocate a `String` per scenario whose loss might become worst-case. ~45 small allocations per call. Acceptable.

Alternative considered: index the worst scenario instead of carrying a String, format the description once after the reduce. Slightly faster but more code. Defer unless benches show this is the new bottleneck.

### Global pool vs injected pool

Phase 2a uses rayon's global pool (auto-sized to physical cores). Phase 1 spec proposed an injectable `RayonConfig` for the future standalone service (2d), but adding it now:

- Changes signatures of `compute_position_margin`, `compute_spread_margin`, `compute_position_margin_batch`
- Ripples to PyO3 wrappers and downstream Python `core/*.py` overrides
- Has no benefit until 2d actually exists

YAGNI. Add the pool parameter when 2d's standalone service needs it. Refactor cost at that point is small (single file, three function signatures).

### Small-input pathology

Rayon's dispatch overhead can make `par_iter` slower than sequential for very small inputs. For example, a 2-leg spread with no SPAN sweep is mostly sequential by structure (grid sweep is per leg). The 4-leg condor bench will be the canonical worst-case representative.

**Mitigation:** if any bench shows a regression vs Phase 1 sequential, add `.with_min_len(N)` to fall back to sequential for small workloads. Default to no min_len; only add if measured.

## Performance gates

Measured via `criterion` with full release builds, on the same hardware as Phase 1 benches (Apple M2 Max, single-process):

| Bench | p50 budget | p99 budget | Phase 1 measured (sequential) | Phase 2a expected (rayon) |
|---|---|---|---|---|
| `compute_position_margin short 45 scenarios` | < 15 µs | < 40 µs | 58.4 µs | ~5–10 µs (depends on core count) |
| `compute_position_margin_batch x100` | < 1.5 ms | < 3 ms | 4.52 ms | ~500–800 µs |
| `compute_spread_margin 4-leg condor` | < 250 µs | < 600 µs | 1.73 ms | ~150–300 µs |
| `bs_price atm 1h` | < 80 ns | < 150 ns | 12.1 ns | (no change) |
| `bs_greeks atm 1h` | < 120 ns | < 220 ns | 20.2 ns | (no change) |
| `everlasting_price_and_greeks atm 50 terms` | < 3 µs | < 6 µs | 1.41 µs | (no change) |
| `liquidation_price short call` | < 5 ms | < 12 ms | 5.88 ms | (no change — sequential by nature) |

The first three targets are the explicit ship gates. If `liquidation_price` remains 1.18× over budget, that's acceptable — Phase 1 spec allowed up to 2× over budget without blocking.

**Numerical agreement gate:** 18/18 Python hypothesis property tests pass at the existing tolerances (1e-10 prices/greeks, 1e-6 margin). Bit-identical to Phase 1 sequential.

## Implementation sketch

All changes in `perennia_math/src/margin.rs`. One new import, three function bodies updated. No new files.

```rust
use rayon::prelude::*;
```

### `compute_position_margin` (short side)

Replace the nested `for &spot_shock in &SPOT_SHOCKS { for &vol_mult in &VOL_SHOCKS { ... } }` with:

```rust
let scenarios: Vec<(f64, f64)> = SPOT_SHOCKS
    .iter()
    .flat_map(|&s| VOL_SHOCKS.iter().map(move |&v| (s, v)))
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
    .reduce(|| (0.0_f64, String::new()), |a, b| if a.0 >= b.0 { a } else { b });
```

### `compute_spread_margin`

Two loops to parallelize:

1. Pure spot sweep across `grid` (sized ~150 after dedup): replace `for &s_test in &grid { ... }` with `grid.par_iter().map(...).reduce(...)` tracking `(worst_pnl, worst_spot)`.
2. SPAN vol×spot block: same pattern as `compute_position_margin`'s scenario reduce.

Combine the two `(worst_pnl, worst_spot)` pairs with a `min` (where "min" is min PnL).

### `compute_position_margin_batch`

One-line change:

```rust
pub fn compute_position_margin_batch(inputs: &[PositionMarginInput]) -> Vec<MarginResult> {
    inputs
        .par_iter()
        .map(|i| compute_position_margin(i.s, i.k, i.sigma, i.size, i.option_type, i.is_long, i.r, i.f))
        .collect()
}
```

## Migration / rollout

This is purely an internal kernel change. No env flag, no rollout stages. The PyO3 boundary is unchanged. The Python feature-flag overrides in `core/*.py` continue to work without modification.

1. Implement the three function changes.
2. Run `cargo test --manifest-path perennia_math/Cargo.toml --lib` — all 28 Rust tests must pass.
3. Run `uv run pytest tests/test_rust_kernel_agreement.py -v` — all 18 hypothesis property tests must pass (this is the bit-identical-vs-Python check).
4. Run `cargo bench --manifest-path perennia_math/Cargo.toml -- compute_` — verify all three margin benches meet their p50 budgets.
5. Update the [Task 15 skip doc](2026-05-11-rust-kernel-task15-skip.md) to note the margin gaps are now closed (replace the "deferred to Phase 2" table with measured 2a values).
6. Commit. No env flag toggling, no canary, no rollout phases — this is a pure perf optimization with bit-identical output.

## Risks and mitigations

| Risk | Mitigation |
|---|---|
| Bench regression on small inputs (rayon dispatch overhead > work) | Add `.with_min_len(N)` to fall back to sequential. Only do this if measured. |
| Hypothesis tests fail due to rounding differences | They won't — the parallelized operations are max/min reductions, associative and commutative. If they do fail, something else changed. |
| `String` allocations in the SPAN reduce becomes a bottleneck | Refactor to index-based scenario tracking + post-reduce format. Defer unless measured. |
| Rayon global pool conflict if Python ever spawns Tokio in the same process | Not currently possible (Python `core/*` is asyncio, runs in the GIL-released boundary). Reconsider if 2d adds Tokio inside the same process. |
| CI runner has fewer cores than dev hardware (typical: 2 vs 12) | Bench gates are budgets, not regressions. CI absolute timings will be slower but still well under p50 budget. Document expected variance. |

## Open questions

None. The design is constrained tightly enough that all decisions are made.

## Out-of-scope but flagged for follow-up

If 2a closes the margin gaps cleanly and you decide to pursue 2b–2e, the design choices Phase 2a does *not* make are still tracked in:

- Phase 1 spec: [docs/superpowers/specs/2026-05-10-rust-pricing-kernel-design.md](2026-05-10-rust-pricing-kernel-design.md) — "Phase 2 architectural constraints captured" section
- Each of 2b (event log), 2c (single-writer state), 2d (standalone service), 2e (IPC) gets its own brainstorming + spec + plan cycle when triggered.
