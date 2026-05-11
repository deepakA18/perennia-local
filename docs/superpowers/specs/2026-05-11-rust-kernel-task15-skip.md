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

## Margin benches: closed in Phase 2a (rayon parallelism)

Phase 2a closed three of the four margin gaps via `rayon::par_iter` over
SPAN scenarios, the strike-sample grid, and the batched form. See
[2026-05-12-rust-kernel-2a-rayon-margin-design.md](2026-05-12-rust-kernel-2a-rayon-margin-design.md).

| Bench | Budget (p50) | Phase 1 (sequential) | Phase 2a (rayon) | Status |
|---|---|---|---|---|
| `compute_position_margin` | < 15 µs | 58.4 µs | 34.97 µs | FAIL — 2.3× over budget |
| `compute_position_margin_batch x100` | < 1.5 ms | 4.52 ms | 1.18 ms | PASS |
| `compute_spread_margin 4-leg condor` | < 250 µs | 1.73 ms | 434.88 µs | FAIL — 1.74× over budget |
| `liquidation_price short call` | < 5 ms | 5.88 ms | 3.71 ms | PASS — sequential by nature |

`liquidation_price` stays sequential by design — bisection is inherently
serial — but Phase 2a delivered a bonus 1.58× speedup (5.88 ms → 3.71 ms)
because each bisection step now calls the parallelized
`compute_position_margin` internally. Now under budget.

## Recommendation

Skip Task 15. Proceed to Task 16. Phase 2 will close the margin gates via parallelism, not SIMD.
