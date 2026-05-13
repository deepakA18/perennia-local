# Phase 2b: SIMD-Batched Black-Scholes — Design

**Date:** 2026-05-12
**Status:** Draft (awaiting user review)
**Phase:** 2b of Phase 2 (independent subsystem, doesn't depend on 2c/2d/2e)

## Problem

Phase 2a closed the batch margin gate but missed two single-call gates:

| Bench | Phase 2a measured | Budget | Gap |
|---|---|---|---|
| `compute_position_margin` | 35 µs | < 15 µs | 2.3× over |
| `compute_spread_margin` 4-leg | 434 µs | < 250 µs | 1.74× over |

The single-call slowness is not about parallelism — Phase 2a already parallelized 45 SPAN scenarios across rayon. The bottleneck is the **inner 50-term everlasting sum**, which runs 50 sequential scalar BS calls (one per tenor). At 12 ns/BS = 600 ns per everlasting call, with rayon dispatch overhead comparable to per-task work, single-call latency hits a floor around 30-40 µs.

Phase 1's deferred SIMD plan now becomes the unblocking move: vectorize the 50 BS calls along the tenor axis. Each everlasting call drops from 50 scalar ops to ~13 vector ops (12×4 + 2 scalar tail). 4× speedup on the leaf, ~12× total when composed with Phase 2a's rayon.

## Goals

1. `compute_position_margin` (45 SPAN scenarios) p50 < 15 µs, p99 < 40 µs
2. `compute_spread_margin` 4-leg condor p50 < 250 µs, p99 < 600 µs
3. `everlasting_price_and_greeks` p50 < 1 µs (was 1.41 µs sequential, now aspirational)
4. `bs_price` and `bs_greeks` single-call benches remain well under budget (12 ns and 20 ns Phase 1 baselines)
5. Pure-Rust dependencies — no C toolchain requirement added
6. AVX2 (x86_64) and best-effort NEON (aarch64) via the `wide` crate
7. Numerical agreement with Python reference within **1e-8 absolute** on price/greeks; **1e-6** on margin

Goal 7 is the relaxation from Phase 1's 1e-10 gate. The polynomial `erf` approximation tops out at ~1e-8 absolute on the relevant domain. The error budget is acceptable for both production use (option prices well within bid-ask spread noise) and downstream margin computation (bisection tolerance dominates).

## Non-goals

- Hand-tuned NEON intrinsics. `wide` provides best-effort cross-platform SIMD; ARM may run with 2× NEON pairs or scalar fallback depending on `wide` version. Linux production (AVX2) gets full 4× speedup; M-series dev (NEON) gets 2-3× — accepted.
- Vectorized implied-vol or liquidation_price bisection. Bisection is inherently serial. They benefit transparently because they call BS / margin functions that are faster.
- Per-call `rayon::ThreadPool` injection. Still Phase 2d territory.
- Removing scalar `bs_price` / `bs_greeks`. They remain the leaf primitives and the test reference; the x4 variants are wrappers that call into shared inner logic.
- Vectorizing the SPAN scenario axis instead of the tenor axis. Tenor batching composes orthogonally with Phase 2a's rayon (rayon parallelizes scenarios, SIMD parallelizes tenors). Scenario batching would conflict.
- Changing the public Python API surface or any PyO3 wrapper signatures.

## Scope

**In scope (Phase 2b):**

- Create `perennia_math/src/erf_poly.rs` — pure-Rust `erf(x: f64) -> f64` polynomial approximation, max abs error ≤ 1e-8 on `x ∈ [-10, 10]` (the practically-relevant domain).
- Modify `perennia_math/src/black_scholes.rs`:
  - Replace `libm::erf` calls with `crate::erf_poly::erf` in the existing scalar `norm_cdf`.
  - Add `bs_price_x4(s: f64x4, k: f64x4, t: f64x4, sigma: f64x4, r: f64x4, option_type: OptionType) -> f64x4`.
  - Add `bs_greeks_x4(s: f64x4, k: f64x4, t: f64x4, sigma: f64x4, r: f64x4, option_type: OptionType) -> GreeksX4`.
- Modify `perennia_math/src/everlasting.rs`:
  - Rewrite `everlasting_price` to drive 12 x4 batches + 2-element scalar tail.
  - Rewrite `everlasting_greeks` and `everlasting_price_and_greeks` similarly.
- Add `wide = "0.7"` to `perennia_math/Cargo.toml`.
- Remove `libm = "0.2"` from `perennia_math/Cargo.toml` (no longer needed).
- Update test tolerances:
  - `bs_price_atm_call_matches_python_reference`: 1e-10 → 1e-8
  - `bs_greeks_atm_call_matches_python_reference`: per-greek 1e-10/1e-12/1e-9/1e-7/1e-12 → unified 1e-7
  - `everlasting_price_atm_call_matches_python_reference`: 1e-9 → 1e-7
  - `everlasting_price_and_greeks_atm_call_matches_python_reference`: 1e-9/1e-10 → 1e-7
  - Python hypothesis tests in `tests/test_rust_kernel_agreement.py`: `PRICE_TOL` 1e-10 → 1e-8; `GREEKS_TOL` 1e-10 → 1e-7
  - Margin tolerances unchanged (1e-6 already loose enough)

**Out of scope:**

- Any change to `margin.rs` (it inherits the speedup transparently because it calls everlasting_*)
- Any change to PyO3 wrappers (`pybind.rs`) or Python overrides (`core/*.py`)
- IV solver, liquidation_price, funding_rate (also inherit transparently or are unaffected)
- CI matrix changes
- Documentation beyond the Phase 1 rollout doc and the task15-skip retrospective

## Architectural decisions

### SIMD axis choice: tenor, not scenario

The 50-term everlasting sum has structure:

```
sum = Σ_{n=1..50}  weight_n * BS(S, K, T_n, σ, r)
     where T_n = n * f
```

Across n, only T varies. S, K, σ, r are constant. This is a perfect SIMD fit: broadcast S/K/σ/r into all lanes, vary only T.

Compare to scenario batching (4 SPAN scenarios per vector op): each lane has different S_shocked, σ_shocked. Some scenarios are degenerate (S_shocked ≤ 0) and need scalar fallback paths. Branch divergence wrecks SIMD efficiency. Also conflicts with rayon, which already parallelizes scenarios.

Tenor batching composes orthogonally:

```
rayon parallel { scenario }
  SIMD parallel { 4 tenors }
    scalar { d1, d2, norm_cdf, etc. via f64x4 ops }
```

### Polynomial `erf` accuracy and form

Use a **rational Chebyshev approximation** of degree (7, 7), valid on `x ∈ [0, 6]` with symmetry for negative x. Maximum absolute error ≤ 1e-8 on the practical domain. Beyond `|x| > 6`, `erf(x) → ±1` to within f64 precision; clamp.

The polynomial is a small fixed lookup table of ~16 coefficients. Compiled inline, no allocations. Runtime cost: ~6-8 multiplications, 6-8 additions, 1 exp call, 1 division. At ~3 ns scalar (vs libm::erf at ~5-7 ns), the polynomial is *faster* than libm for scalar use too. In vectorized form (f64x4), the per-lane cost compresses to ~1 ns. Net inner-loop cost per BS lane: ~6 ns instead of ~12 ns (50% reduction at the BS-leaf level, in addition to the 4× SIMD lane multiplier).

The polynomial source will be Cody/Hastings (Cheney's "Introduction to Approximation Theory", 1966) — same family libm uses, but at lower precision target (1e-8 instead of full f64).

**Error budget propagation:**

- Single BS price: ~1e-8 absolute on the price value
- 50-term everlasting sum with geometric weights `(1/2)^n`: sum-of-errors weighted by weights, but front-loaded by `(1/2)^1 = 0.5` dominance. Effective sum error ~1e-7 to ~1e-8 absolute.
- SPAN margin (max over scenarios of accumulated PnL): same order, ~1e-7 to ~1e-6 absolute (depends on cancellation behavior; bisection tolerance of 1e-6 in margin floor dominates anyway).

### `wide` crate, not `std::simd`, not hand intrinsics

`wide` is stable Rust, pure crate, no nightly. On x86_64 with AVX2: `f64x4` maps to `__m256d`. On aarch64 with NEON: `f64x4` maps to a pair of `float64x2_t` (NEON f64 vectors are 128-bit) or scalar fallback depending on `wide` version.

We've already chosen this in Phase 1 spec. Re-confirming: no C dependency, no nightly, portable, mature.

### Greeks batching and shared intermediates

`bs_price` and `bs_greeks` both compute `d1`, `d2`, `sqrt_t`, `norm_cdf(d1)`, `norm_cdf(d2)`, `norm_pdf(d1)`, `exp(-r*T)`. In scalar form, `everlasting_price_and_greeks` calls them separately and recomputes these intermediates (Phase 1 baseline) — 2x redundant work.

For the vectorized version, we have two design choices:

**Choice A — Separate `bs_price_x4` and `bs_greeks_x4`.** Simple, mirrors scalar API.
**Choice B — Unified `bs_quote_x4` returning `(price, delta, gamma, theta, vega, rho)` for 4 inputs sharing intermediates.**

Phase 1 review surfaced this same question for scalar and the answer was "share intermediates within a single call." For x4, both bs_price_x4 and bs_greeks_x4 compute d1/d2/etc. independently — so if `everlasting_price_and_greeks` calls both, we still have 2× redundancy.

**Decision: implement Choice B** (unified `bs_quote_x4`). Yields ~25% additional speedup on the price-and-greeks path (the hot one for margin). Slightly more code at the call site for callers that need only price (they discard the greeks fields, but compute is shared). Acceptable.

The standalone `bs_price_x4` exists as a thin wrapper over `bs_quote_x4` for callers that only need price (e.g., `everlasting_price` without greeks).

### Scalar fallback for the tail

`50 / 4 = 12 remainder 2`. The last 2 tenors of the everlasting sum are handled with scalar `bs_price` / `bs_greeks` (or an x4 call with masked lanes). Scalar tail is simpler and the overhead is negligible (~50 ns for two scalar calls vs ~250 ns saved by SIMDing the first 48).

### Why we don't need a "PHASE2B_USE_SIMD" feature flag

This is a pure perf optimization with the same public API surface. Outputs change at the 1e-8 level vs Python — within the new agreement gate. No rollout phases needed. Either it ships and meets gates, or we revert before merging.

## Performance gates

| Bench | Phase 2a (current) | Phase 2b p50 budget | Phase 2b p99 budget |
|---|---|---|---|
| `bs_price atm 1h` | 12 ns | < 20 ns (relaxed: polynomial erf adds ~3 ns) | < 40 ns |
| `bs_greeks atm 1h` | 20 ns | < 30 ns | < 60 ns |
| `everlasting_price_and_greeks` | 1.41 µs | **< 500 ns** | < 1 µs |
| `compute_position_margin short 45 scenarios` | 35 µs | **< 15 µs** ✓ | < 40 µs |
| `compute_position_margin_batch x100` | 1.18 ms | **< 500 µs** | < 1 ms |
| `compute_spread_margin 4-leg condor` | 434 µs | **< 250 µs** ✓ | < 600 µs |
| `liquidation_price short call` | 3.71 ms | **< 2 ms** | < 4 ms |

The bold entries are the Phase 1 gates this work closes. Other entries are tightened-but-not-mandatory secondary targets that fall out naturally from the same optimization.

**Numerical agreement gates (vs Python reference):**

| Function | Phase 1/2a tolerance | Phase 2b tolerance |
|---|---|---|
| `bs_price` | 1e-10 | **1e-8** |
| `bs_greeks` (all) | 1e-10 to 1e-12 | **1e-7** |
| `everlasting_price` | 1e-9 | **1e-7** |
| `everlasting_*_greeks` | 1e-10 | **1e-7** |
| `compute_position_margin` | 1e-6 | 1e-6 (unchanged) |
| `compute_spread_margin` | 1e-6 | 1e-6 (unchanged) |

All Python hypothesis tests in `tests/test_rust_kernel_agreement.py` get their tolerances updated to match.

## Implementation sketch

### `erf_poly.rs` (new file, ~50 lines)

```rust
//! Pure-Rust erf approximation. Max absolute error ≤ 1e-8 on x ∈ [-6, 6];
//! returns ±1 outside. Rational Chebyshev (7, 7) coefficients from Cody.

const A: [f64; 5] = [3.16112374387056560, ...];  // numerator coeffs
const B: [f64; 4] = [2.36012909523441209, ...];  // denominator coeffs

#[inline]
pub fn erf(x: f64) -> f64 {
    let ax = x.abs();
    if ax >= 6.0 { return x.signum(); }
    // ... Cody polynomial evaluation
}
```

### `black_scholes.rs` additions

```rust
use wide::f64x4;

#[derive(Clone, Copy)]
pub struct GreeksX4 {
    pub price: f64x4,
    pub delta: f64x4,
    pub gamma: f64x4,
    pub theta: f64x4,
    pub vega: f64x4,
    pub rho: f64x4,
}

#[inline]
pub fn bs_quote_x4(
    s: f64x4, k: f64x4, t: f64x4, sigma: f64x4, r: f64x4,
    option_type: OptionType,
) -> GreeksX4 {
    // Vectorized d1/d2 (4 lanes at once):
    let sqrt_t = t.sqrt();
    let d1 = ((s / k).ln() + (r + half * sigma * sigma) * t) / (sigma * sqrt_t);
    let d2 = d1 - sigma * sqrt_t;
    // Vectorized norm_cdf via lane-by-lane erf_poly (no vectorized erf yet):
    let cdf_d1 = norm_cdf_x4(d1);
    let cdf_d2 = norm_cdf_x4(d2);
    let pdf_d1 = norm_pdf_x4(d1);
    let df = (-r * t).exp();
    // Greeks via match on option_type ...
    GreeksX4 { price, delta, gamma, theta, vega, rho }
}

#[inline]
fn norm_cdf_x4(x: f64x4) -> f64x4 {
    // Per-lane scalar erf_poly call. Vectorized erf would be future work;
    // the arithmetic operations dominate, not erf itself.
    let arr: [f64; 4] = x.into();
    f64x4::from([
        0.5 * (1.0 + erf_poly::erf(arr[0] / SQRT_2)),
        0.5 * (1.0 + erf_poly::erf(arr[1] / SQRT_2)),
        0.5 * (1.0 + erf_poly::erf(arr[2] / SQRT_2)),
        0.5 * (1.0 + erf_poly::erf(arr[3] / SQRT_2)),
    ])
}
```

### `everlasting.rs` rewrite

```rust
pub fn everlasting_price_and_greeks(
    s: f64, k: f64, sigma: f64, r: f64, f: f64,
    option_type: OptionType, n_terms: usize,
) -> (f64, Greeks) {
    let n = n_terms.min(DEFAULT_N_TERMS);
    let s_v = f64x4::splat(s);
    let k_v = f64x4::splat(k);
    let sigma_v = f64x4::splat(sigma);
    let r_v = f64x4::splat(r);

    let mut price = 0.0;
    let mut delta = 0.0; let mut gamma = 0.0; let mut theta = 0.0;
    let mut vega = 0.0; let mut rho = 0.0;

    let chunks = n / 4;
    for chunk in 0..chunks {
        let base = chunk * 4;
        let t_v = f64x4::from([
            (base + 1) as f64 * f,
            (base + 2) as f64 * f,
            (base + 3) as f64 * f,
            (base + 4) as f64 * f,
        ]);
        let w_v = f64x4::from([
            WEIGHTS[base], WEIGHTS[base + 1], WEIGHTS[base + 2], WEIGHTS[base + 3],
        ]);
        let q = bs_quote_x4(s_v, k_v, t_v, sigma_v, r_v, option_type);
        let prices = (q.price * w_v).to_array();
        let deltas = (q.delta * w_v).to_array();
        // ... reduce each greek across 4 lanes
        for j in 0..4 {
            price += prices[j];
            delta += deltas[j];
            // ...
        }
    }

    // Scalar tail (n % 4 elements)
    for i in (chunks * 4)..n {
        let t = (i + 1) as f64 * f;
        price += WEIGHTS[i] * bs_price(s, k, t, sigma, r, option_type);
        let g = bs_greeks(s, k, t, sigma, r, option_type);
        delta += WEIGHTS[i] * g.delta;
        // ...
    }

    (price, Greeks { delta, gamma, theta, vega, rho })
}
```

## Migration / rollout

Pure internal optimization. No env flag. No rollout phases.

1. Build erf_poly, verify max abs error against libm reference across 10⁵ random `x ∈ [-6, 6]`.
2. Implement bs_quote_x4, verify per-lane output matches scalar bs_price/bs_greeks within 1e-8/1e-7.
3. Rewrite everlasting_* to use bs_quote_x4. Run all margin tests — they must still pass at existing 1e-6 tolerance.
4. Relax Python hypothesis test tolerances (1e-10 → 1e-8 price, → 1e-7 greeks). Run agreement suite: must pass.
5. Bench: verify all gates met. If gates met, ready to ship. If not, escalate.
6. Update [task15-skip.md](2026-05-11-rust-kernel-task15-skip.md) with new measurements.
7. Commit. Push when user is ready.

## Risks and mitigations

| Risk | Mitigation |
|---|---|
| `wide` 0.7 doesn't have full NEON f64x4 on aarch64 | Pre-flight: build on M-series first, check `f64x4::SIZE_BYTES` is 32 or document a 2x f64x2 pair workaround. If `wide` is scalar-only on ARM, the dev box gets no SIMD speedup — fine, production (Linux/AVX2) is what ships. |
| Polynomial erf max error exceeds 1e-8 in some corner of the domain | Property-test with proptest: 10⁵ random `x ∈ [-10, 10]`, assert max abs error ≤ 1e-8 against libm::erf. Reject any input that fails. Adjust polynomial degree if needed. |
| Numerical drift causes a Python hypothesis test to fail at the new 1e-7 gate | Investigate the specific failing example. Either widen tolerance further (justifying why) or correct the polynomial. Do not silently increase tolerance without diagnosis. |
| AVX2 not available on CI runner (older x86) | `wide::f64x4` falls back to SSE2 + emulation at ~2× the AVX2 throughput. Benches will be slower but still meet gates on modern CPUs. CI matrix doesn't need to test the slow fallback explicitly. |
| Greeks output ordering inside `GreeksX4` accidentally diverges from existing `Greeks` struct field order | Add a `GreeksX4::to_array_at(lane: usize) -> Greeks` helper that mirrors the existing `Greeks` field order explicitly. Unit-test the helper. |
| `bs_quote_x4` is slower than expected because per-lane erf scalar call dominates | Profile the inner loop; if erf dominates, vectorize erf next (separate follow-up — would push us toward Phase 2b.1 or a sleef integration). Likely fine because the polynomial erf is so cheap. |

## Open questions

1. Should the scalar `bs_price` and `bs_greeks` continue to use `libm::erf` (1e-10) or switch to the new polynomial `erf_poly` (1e-8)? Switching unifies the codebase but means the scalar BS test (`bs_price_atm_call_matches_python_reference`) needs a 1e-10 → 1e-8 tolerance relaxation. **Recommendation: switch.** Single codebase, single erf implementation. The scalar API stays as a leaf for tests and the IV/liquidation paths; relaxed accuracy is fine because the IV solver's TOL is 1e-8 already and liquidation_price's bisection is 1e-3 spot tolerance.

2. Do we keep `bs_price_x4` as a public-facing function or only `bs_quote_x4`? **Recommendation: only `bs_quote_x4` is public.** `bs_price_x4` would be a thin wrapper that discards greeks; keep it private and only expose the full quote since both paths share the same inner work. Callers wanting only price call `bs_quote_x4(...).price`.

3. Should `funding_rate` be SIMD-batched too? It's called once per quote with scalar inputs; no obvious batch shape. **Recommendation: leave scalar.** No win.

## Out-of-scope follow-ups

- Phase 2b.1 (if needed): vectorize `erf` itself. Would lift per-lane erf cost from ~3 ns scalar to ~1 ns vectorized. Worth it only if profile shows erf dominates after Phase 2b. Sleef integration or hand-rolled vector polynomial.
- Phase 2c: event/replay log infrastructure (unchanged from Phase 1 plan)
- Phase 2d: standalone Rust risk service (unchanged)
- Phase 2e: snapshot streaming IPC (unchanged)
