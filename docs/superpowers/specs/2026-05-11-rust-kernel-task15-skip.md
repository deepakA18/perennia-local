# Task 15 (SIMD) — Skipped per plan decision rule

**Date:** 2026-05-11
**Status:** Skip recorded; no code change

## Why

The plan's Task 15 (`docs/superpowers/plans/2026-05-10-rust-pricing-kernel.md`) defines a decision-point rule:

> If `bs_price` p50 < 80 ns and `everlasting_price_and_greeks` p50 < 3 µs already with scalar code + LTO, **skip this task** — autovectorization is doing the work.

Criterion measurements (from Task 14):

| Bench | Budget (p50) | Measured (p50) | Result |
|---|---|---|---|
| `bs_price atm 1h` | < 80 ns | 12.1 ns | ✅ 6.6× under |
| `bs_greeks atm 1h` | < 120 ns | 20.2 ns | ✅ 5.9× under |
| `everlasting_price_and_greeks atm 50 terms` | < 3 µs | 1.41 µs | ✅ 2.1× under |

Both decision-rule gates met handily. LLVM autovectorization + libm `erf` on the hot path is sufficient.

## Margin benches that miss budget (Phase 2 territory)

| Bench | Budget (p50) | Measured (p50) | Gap |
|---|---|---|---|
| `compute_position_margin` | < 15 µs | 58.4 µs | 3.9× over |
| `compute_position_margin_batch x100` | < 1.5 ms | 4.52 ms | 3.0× over |
| `compute_spread_margin 4-leg condor` | < 250 µs | 1.73 ms | 6.9× over |
| `liquidation_price short call` | < 5 ms | 5.88 ms | 1.18× over |

These are NOT solvable by Task 15's "SIMD on BS" approach. The bottleneck is N × M serial BS calls in scenario/strike-grid loops:

- `compute_position_margin`: 45 SPAN scenarios × 50-term everlasting = 2,250 BS calls per position
- `compute_spread_margin`: ~150 grid points × legs × everlasting + 45 vol shocks × legs × everlasting (e.g., 4 legs → ~30,000 BS calls)
- `liquidation_price`: 100 bisection iterations × `compute_position_margin` per iteration

The proper Phase 2 fix is the rayon-driven risk service (per spec architecture decision: "Phase 2 will need a dedicated compute pool *separate* from Tokio's runtime, sized to physical cores minus async-orchestration cores"). Parallelizing the SPAN scenario loop across Rayon workers gives ~Nx wins for an N-core machine; that's not Phase 1's scope.

## Recommendation

Skip Task 15. Proceed to Task 16. Phase 2 will close the margin gates via parallelism, not SIMD.
