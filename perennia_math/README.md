# perennia_math

Rust math kernels for Perennia: Black-Scholes pricing, Greeks, and implied
volatility inversion; everlasting-option series pricing; SPAN-style portfolio
margin. Exposed to Python via PyO3 (`ffi.rs`) and consumable from Rust via
`use perennia_math::prelude::*;`.

## What is this

This crate is the numeric core that Perennia uses for option pricing and risk.
It replaces (and is bit-faithful to) the Python implementations in
`core/black_scholes.py`, `core/everlasting.py`, and `core/margin.py` when
`PERENNIA_USE_RUST_MATH=1` is set in the environment.

All functions are pure: no state, no I/O, `Send` + `Sync`. The crate exposes
no async APIs.

## Public API layering

Public APIs are intentionally split into two layers:

- **High-level typed domain APIs** — `BsInputs`, `EverlastingInputs`,
  `PositionMarginInputs`, `Leg`, `compute_position_margin`,
  `compute_spread_margin`, `liquidation_price`. Self-documenting struct
  signatures, swap-proof, the right surface for callers building portfolios
  or pricing trades.
- **Low-level numerical kernels** — `bs_price`, `bs_greeks`, `norm_pdf`,
  `d1d2`, … Positional `f64` arguments. Designed for tight inner loops where
  struct construction is reader noise.

New contributors: do **not** "harmonize" the two layers. The trade-off is
deliberate.

## Module map

| Path | Purpose |
|------|---------|
| `src/lib.rs` | Module declarations, PyO3 `#[pymodule]`, top-level re-exports |
| `src/prelude.rs` | `use perennia_math::prelude::*;` aggregate for Rust callers |
| `src/types.rs` | `OptionType`, `Side`, `Greeks`, `MarginResult`, `Leg`, `WorstScenario` |
| `src/constants.rs` | Single source of truth for every numeric constant (tunables, solver bounds, SPAN inputs, time conversions) |
| `src/math.rs` | Shared mathematical primitives (`norm_pdf`, `norm_cdf`, `d1d2`). No business logic — do not add domain code here. |
| `src/solver.rs` | Tiny `pub(crate)` bisection helper. Deliberately not a generic root-finding framework. |
| `src/ffi.rs` | PyO3 wrappers. Python-facing signatures are the crate's external API surface — keep byte-stable. |
| `src/black_scholes/mod.rs` | BS public re-exports, `BsInputs` struct |
| `src/black_scholes/pricing.rs` | `bs_price`, `bs_greeks`, `bs_price_and_greeks`, `intrinsic`, `degenerate_payoff` |
| `src/black_scholes/implied_vol.rs` | Newton-Raphson IV inversion + bisection fallback |
| `src/everlasting.rs` | Geometric-series everlasting pricing + `funding_rate` + `EverlastingInputs` |
| `src/margin/mod.rs` | Margin public re-exports, `PositionMarginInputs` |
| `src/margin/scenarios.rs` | SPAN scenario constants (`SPOT_SHOCKS`, `VOL_SHOCKS`, `SPAN_SCENARIOS`) + `vol_shock_valid` |
| `src/margin/position.rs` | Single-position SPAN margin (parallel + dormant sequential sibling) |
| `src/margin/batch.rs` | Batched position margin with threshold-gated outer rayon |
| `src/margin/spread.rs` | Multi-leg portfolio margin + grid construction + defined-risk check |
| `src/margin/liquidation.rs` | Bisection on equity-vs-maintenance-margin for short positions |

## Conventions

- **Time:** `T` in years. `theta` is returned **per hour** (matches the Python
  reference); `vega` is per `0.01` vol (one "vol point"); `rho` is per `0.01`
  rate (one "rate point"). `f` is the funding period (default `1.0 / 8760.0`
  = one hour).
- **Sign:** Position `size` is always positive. Sign comes from `Side::Long` /
  `Side::Short`. (The pre-existing `is_long: bool` API has been replaced with
  `side: Side` internally; the PyO3 Python boundary still accepts a `bool`
  and converts at the edge.)
- **Purity / threading:** All kernel functions are pure. They take their
  inputs, return their outputs, touch no shared state, and are `Send` +
  `Sync`. PyO3 wrappers release the GIL across each kernel call.
- **Degenerate inputs:** `S ≤ 0`, `K ≤ 0`, `T < MIN_T`, or `σ < MIN_SIGMA`
  short-circuit to deterministic-payoff Greeks via the shared
  `degenerate_payoff` helper.

## Performance notes

- **Rayon parallelism:** `compute_position_margin` reduces over the 45 SPAN
  scenarios in parallel. `compute_position_margin_batch` adds outer
  parallelism above `BATCH_PARALLEL_THRESHOLD` (= 8) items per batch — below
  the threshold, the outer loop is sequential to skip rayon dispatch
  overhead.
- **Compile-time constants:** `SPAN_SCENARIOS` (the 45-entry cartesian product
  of spot × vol shocks) and `EVERLASTING_WEIGHTS` (50-term geometric series)
  are both `const` — no allocation per call.
- **Shared subexpressions:** `bs_price_and_greeks` shares `d1`, `d2`, `sqrt_t`,
  `pdf_d1`, `df`, and overlapping `norm_cdf` evaluations between the price
  and Greeks outputs — ~30% fewer FLOPs than calling `bs_price` and
  `bs_greeks` separately. Bit-equivalent to the two-call form (verified by
  `bs_price_and_greeks_matches_separate_calls_across_regimes`).
- **No allocations on hot paths:** SPAN reductions carry only `(f64, usize)`
  tuples through `par_iter().reduce(...)`; scenario descriptions are
  constructed once post-reduce. `WorstScenario` is an enum, not a `String`,
  so `MarginResult` allocates no heap memory during margin computation.

## Build

From the repo root:

```bash
maturin develop --release -m perennia_math/Cargo.toml
```

This installs the wheel into the active Python environment.

## Test

Rust:

```bash
cargo test --manifest-path perennia_math/Cargo.toml --all-targets
```

Python (after `maturin develop`):

```bash
pytest tests/test_rust_kernel_agreement.py
```

## Bench

```bash
cargo bench --manifest-path perennia_math/Cargo.toml
```

Criterion HTML reports land in `perennia_math/target/criterion/`.
