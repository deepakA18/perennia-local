# Phase 1: Rust Pricing/Margin Kernel — Design

**Date:** 2026-05-10
**Status:** Draft (awaiting user review)
**Phase:** 1 of 3 (kernel-only; service split deferred to Phase 2)

## Problem

Perennia's quote and risk paths are CPU-bound on pure-Python Black-Scholes. Measured per-call cost in Python (`math.exp` / `math.erf` stdlib):

| Function | File | Approx cost | Hot caller |
|---|---|---|---|
| `bs_price` / `bs_greeks` | [core/black_scholes.py](../../../core/black_scholes.py) | ~3–5 µs | everywhere |
| `everlasting_price_and_greeks` (50-term sum) | [core/everlasting.py](../../../core/everlasting.py) | ~400–600 µs | every quote |
| `compute_position_margin` (45-scenario SPAN) | [core/margin.py](../../../core/margin.py) | ~7–10 ms | every risk scan, every short quote |
| `compute_spread_margin` (~150-point sweep × legs + SPAN) | [core/margin.py](../../../core/margin.py) | ~100–150 ms | every strategy quote |
| `liquidation_price` (100-iter bisection of margin) | [core/margin.py:236-291](../../../core/margin.py#L236-L291) | ~700 ms – 1 s | per-position liq calc |

Throughput projection at 1000 active accounts × ~10 positions: per-account risk scan ≈ 100 ms ⇒ ~20 s of compute per second of wall clock. The risk loop is the immediate cliff. Quote-chain refresh (~350–450 ms for 42 options) is the second.

GIL adds a hard ceiling on top — even after kernel speedups, single-threaded Python orchestration caps system-level gain at ~50–100×.

## Goals

1. **Phase-1 deliverable:** PyO3 crate `perennia_math` exposing drop-in Rust replacements for the math leaf functions. No service-architecture changes, no IPC.
2. **Numerical agreement** with the Python reference implementation within `1e-10` absolute on a property-tested input grid.
3. **Per-function ship gates** (see *Performance gates* — measured on Apple M-series and `x86_64-unknown-linux-gnu`):
   - `bs_price`: p50 < 80 ns, p99 < 150 ns
   - `everlasting_price_and_greeks`: p50 < 3 µs, p99 < 6 µs
   - `compute_position_margin` (short, 45 scenarios): p50 < 15 µs, p99 < 40 µs
   - `compute_spread_margin` (4 legs, full grid): p50 < 250 µs, p99 < 600 µs
   - `liquidation_price`: p50 < 5 ms, p99 < 12 ms
4. **Architectural hooks** for Phase 2 (service split): the kernel must be callable directly from a future Rust binary without re-traversing the PyO3 boundary.

## Non-goals

- Service split / IPC / standalone Rust process — that's Phase 2.
- Quote engine, risk engine, or hedge engine rewrites — Phase 2 / Phase 3.
- Vol surface port — kernel calls accept `sigma: f64` as input; the surface stays in Python for Phase 1.
- Decimal-precision for the math itself (see *f64 vs Decimal boundary* below).
- Replacing FastAPI / asyncio / SQLAlchemy / order book.
- Hand-written assembly. (Rust + `target_feature` SIMD intrinsics gets within ~5–10% of asm for this shape of math.)

## Scope

**In scope (Phase 1):**

- New crate `perennia_math` (Rust, edition 2024) shipped as a Python wheel via `maturin`.
- Drop-in replacements for:
  - `bs_price`, `bs_greeks`, `bs_delta`, `bs_gamma`, `bs_theta`, `bs_vega`, `bs_rho`, `implied_vol`
  - `everlasting_price`, `everlasting_greeks`, `everlasting_price_and_greeks`, `funding_rate`
  - `compute_position_margin`, `compute_spread_margin`, `liquidation_price`
- Property tests vs. Python reference (`hypothesis`-driven on the Python side, `proptest` on the Rust side).
- Criterion benchmarks with statistical reporting (mean / p50 / p99 / p999).
- Build/CI integration (maturin in `pyproject.toml`, wheel built in CI for darwin-arm64 + linux-x86_64).
- Feature-flag rollout: `PERENNIA_USE_RUST_MATH=1` env var to swap implementations at import time.

**Out of scope (Phase 1, captured for Phase 2):**

- Inventory / risk shared state ownership model
- Event/replay log
- IPC / snapshot streaming
- Dedicated compute pool separation from Tokio
- NUMA-aware sharding
- All listed in *Phase 2 architectural constraints captured* below.

## Architectural decisions

### f64 vs Decimal boundary

**Rule:** the math kernel is f64-only. Decimal lives at the persistence and externalization boundary, in Python.

| Layer | Type | Owner |
|---|---|---|
| BS / SPAN / liquidation arithmetic | `f64` | Rust kernel |
| Rust → Python return values | `f64` | PyO3 boundary |
| Quote object as broadcast over WS / REST | `Decimal` (str-encoded) | Python `OptionQuote` constructor |
| Database persistence (margin, P&L, balances) | `numeric` / `Decimal` | SQLAlchemy / Alembic |
| Accounting ledger (`engine/accounting.py`, vault) | `Decimal` | Python |

**Why f64 in the kernel:** SIMD intrinsics (AVX2 / NEON) operate on packed f64. Decimal destroys vectorization (variable-width, branchy comparisons), bloats cache footprint (~4× the bytes per value), and forecloses LLVM autovectorization. Industry standard for pricing engines is f64 internal, fixed-point at the ledger.

**Invariant:** *no monetary value persists from raw f64 without explicit normalization.* The Python wrapper (see *API surface*) is responsible for `Decimal(quantize(...))` before the value enters DB writes, REST responses, or WS broadcasts. Unit tests assert that no `OptionQuote.bid`/`.ask`/`.mid`/`.margin_required*` field can be a raw `float` at the API boundary — only `Decimal`.

**Determinism note:** f64 arithmetic is deterministic on a fixed CPU/compiler combo. We pin the SIMD feature set per target (`target-cpu=x86-64-v3` on Linux, `apple-m1` on darwin-arm64) so cross-host bit-identical results hold within a target architecture. Cross-architecture diffs ≤ 1 ulp are acceptable.

### Compute model and Rayon scope

**Phase 1 rule:** Rayon usage is *kernel-internal only*, GIL released for the duration of every kernel call.

Concretely:

- `compute_position_margin` runs the 45 SPAN scenarios on a Rayon thread pool. The pool is *injectable* via an optional `&rayon::ThreadPool` parameter on the Rust-side function; when `None` (the default for PyO3 callers in Phase 1), a crate-owned pool sized to physical cores is used.
- `compute_spread_margin` parallelizes the strike-grid sweep on the same pool.
- `bs_price` / `bs_greeks` / `everlasting_*` are single-threaded — dispatch overhead dominates the ~50–500 ns of work.
- The PyO3 boundary uses `py.allow_threads(|| ...)` so Python's other threads run during kernel calls.

**Phase 2 will need:** a dedicated compute pool *separate* from Tokio's runtime, sized to physical cores minus async-orchestration cores. Phase 1 lays the foundation by making the pool injectable from Rust callers (Phase 2 will pass its own pool); the PyO3 layer in Phase 1 always uses the crate-owned default. This means Phase 2 introduces no API change — it just stops going through PyO3 and calls the Rust API directly with its own pool.

**Anti-pattern explicitly avoided:** No `rayon::par_iter` over Python objects. All parallelism happens after the GIL is released and on owned Rust data. No oversubscription concern in Phase 1 because there's no Tokio in this layer yet.

### Determinism contract

For audit-trail and replay reasons (Phase 2 prereq):

- BS and SPAN are pure functions of inputs. No global state, no `OnceCell` mutation, no `thread_local!` for accumulators.
- Geometric weight table `[(0.5_f64).powi(n) for n in 1..=50]` is a `const` array, not lazily computed.
- Floating-point summation in `everlasting_*` uses left-to-right ordered accumulation (matches Python's `sum(...)`). Pairwise / Kahan summation is *not* used in Phase 1 — preserves bit-identical agreement with the Python reference.
- Random-number generation: none. Newton-Raphson IV uses a fixed initial guess (0.5), not a randomized one.

### Module structure

```
perennia_math/                   (Rust crate, maturin-built wheel)
├── Cargo.toml
├── pyproject.toml               (maturin config)
└── src/
    ├── lib.rs                   (PyO3 module, re-exports)
    ├── black_scholes.rs         (bs_price, bs_greeks, IV)
    ├── everlasting.rs           (50-term sum, weights LUT)
    ├── margin.rs                (SPAN scenarios, spread margin, liquidation)
    ├── types.rs                 (OptionType enum, Greeks struct, MarginResult)
    ├── simd.rs                  (AVX2 / NEON intrinsic helpers, target_feature gated)
    └── pybind.rs                (PyO3 #[pyfunction] wrappers, GIL release)

tests/                           (Rust-side)
├── proptest_bs.rs               (proptest BS invariants: monotonicity, parity)
├── proptest_everlasting.rs      (proptest weight-sum, greeks linearity)
└── proptest_margin.rs           (proptest SPAN bounds, liquidation monotonicity)

tests/python/                    (Python-side numerical-agreement tests)
└── test_kernel_agreement.py     (hypothesis vs reference Python impl, abs(diff) < 1e-10)
```

### API surface (PyO3 boundary)

The Python-visible API is intentionally a 1:1 mirror of the existing `core/` functions. This makes the swap-in feature-flagged and risk-bounded.

```python
# Existing (stays):
from core.black_scholes import bs_price, bs_greeks
from core.everlasting import everlasting_price_and_greeks
from core.margin import compute_position_margin

# New (drop-in via env flag):
# at module top of core/black_scholes.py, core/everlasting.py, core/margin.py
import os
if os.environ.get("PERENNIA_USE_RUST_MATH") == "1":
    from perennia_math import bs_price, bs_greeks  # noqa: F401
    # …same for everlasting, margin
```

`Greeks` and `MarginResult` are returned as Python tuples from the Rust side. The PyO3 wrapper layer reconstructs the existing `core.types.Greeks` and `core.margin.MarginResult` dataclasses (`@dataclass(frozen=True, slots=True)`) so downstream code is unchanged. Reason: opaque PyO3 wrapper classes would break duck-typing and serialization in `engine/quote_engine.py`, `engine/risk_engine.py`, and `engine/accounting.py`. Tuples → dataclass reconstruction adds ~30 ns per call (well under the per-function p50 budget).

**Decimal quantization** happens in the Python caller, not in Rust. Example:

```python
# engine/quote_engine.py — unchanged shape, just receives f64 from kernel
price, greeks = everlasting_price_and_greeks(spot, strike, sigma, r, f, otype)
# … existing rounding + Decimal conversion in OptionQuote constructor
```

### Phase 2 architectural constraints captured

These are *not* implemented in Phase 1, but Phase 1 must not foreclose them. Each is a yardstick the design is checked against.

1. **Single-writer state ownership.** Phase 2 will give canonical inventory / risk / vol-surface state a single owner task; quote and risk workers consume immutable snapshots. Phase 1 implication: the kernel takes all state as *value* parameters (spot, strike, sigma, positions vec). No global state, no `&'static` mutable singletons, no DashMap-style shared maps. ✅ Phase 1 design is already pure-functional.

2. **Event/replay log.** Phase 2 will emit an append-only event stream — `QuoteUpdated`, `PositionChanged`, `MarginBreached`, `HedgeRequested`, `HedgeFilled`, `LiquidationTriggered`. Phase 1 implication: kernel functions are deterministic on inputs (see *Determinism contract*) so replaying the same input vector produces bit-identical output. ✅ Already a requirement.

3. **Snapshot streaming over synchronous RPC.** Phase 2 IPC will be Python-consumes-snapshots-from-Rust, not Python-calls-Rust-RPC. Phase 1 implication: kernel API must support both shapes — direct sync calls (PyO3, used in Phase 1) *and* stream-shaped batch calls. Phase 1 ships sync-only, but the Rust internal API takes slices (`&[Position]`, `&[ScenarioInput]`) so a batched/streamed caller in Phase 2 reuses the same kernel without rewriting. ✅ Designed in.

4. **Dedicated compute pool, separate from async runtime.** Phase 2 will own a `rayon::ThreadPoolBuilder` instance sized to (physical cores – orchestration cores). Phase 1 implication: kernel doesn't assume the global Rayon pool — accepts an optional `&rayon::ThreadPool` (or runs single-threaded if `None`). ✅ Designed in via `RayonConfig`.

5. **Sharding capability (NUMA-awareness later).** Phase 2 may shard by symbol or account-id range. Phase 1 implication: kernel functions are stateless per-call, so sharding is a Phase 2 dispatch concern, not a kernel concern. ✅ Already true.

6. **Tail-latency targets, not means.** Trading systems fail on jitter, not averages. Phase 1 ship gates (above) are stated as p50 *and* p99. Criterion benches report full distribution. ✅ See *Performance gates*.

## Performance gates

All measured via `criterion` with `--profile-time` mode, on:
- Apple M2 Max (darwin-arm64), single core
- AWS c7i.4xlarge (x86_64-unknown-linux-gnu, x86-64-v3), single core

| Function | Inputs | p50 budget | p99 budget | p999 budget |
|---|---|---|---|---|
| `bs_price` | (S=50000, K=50000, T=0.01, σ=0.6) | 80 ns | 150 ns | 400 ns |
| `bs_greeks` | same | 120 ns | 220 ns | 500 ns |
| `everlasting_price_and_greeks` | (50 terms, ATM) | 3 µs | 6 µs | 15 µs |
| `compute_position_margin` (short) | 45 scenarios, naked option | 15 µs | 40 µs | 100 µs |
| `compute_spread_margin` | 4-leg condor, ~150 strike points | 250 µs | 600 µs | 1.5 ms |
| `liquidation_price` | 100-iter bisection | 5 ms | 12 ms | 25 ms |

**Numerical agreement gate:** for 10⁵ random inputs (hypothesis-generated within realistic bounds: S ∈ [10, 200000], K ∈ [10, 200000], T ∈ [1/8760, 5], σ ∈ [0.01, 5]), `|rust_result - python_result| < 1e-10` for prices and Greeks. Margin functions: `< 1e-8` (bisection tolerance).

**Build gate:** `clippy::pedantic` clean, `unsafe_code = "warn"` honored (only SIMD intrinsics may use unsafe, with `// SAFETY:` comments).

## Migration / rollout

1. **Step 1 — crate built, CI green.** `perennia_math` wheel built for darwin-arm64 + linux-x86_64. Property tests pass. Criterion benches meet ship gates. Feature flag off.
2. **Step 2 — staging shadow.** Deploy with `PERENNIA_USE_RUST_MATH=1` to staging only. A `--shadow` mode in the quote engine computes both implementations and logs disagreements > 1e-10. Soak for 48 h.
3. **Step 3 — staging canary.** Disable Python path on staging. All quotes / risk-scans use Rust kernel. Soak for 1 week.
4. **Step 4 — mainnet canary.** Enable on mainnet with a 5% sample (random per-quote — controlled by hash of position id). Soak 48 h.
5. **Step 5 — full mainnet.** 100% rollout. Python path retained as `PERENNIA_USE_RUST_MATH=0` for emergency rollback for one full release cycle.
6. **Step 6 — cleanup.** After one clean release, remove the env flag and the duplicate Python implementation. Keep `core/black_scholes.py` as a documented reference but mark it `# REFERENCE ONLY` (used by `_reference` tests).

## Risks and mitigations

| Risk | Mitigation |
|---|---|
| Numerical disagreement in tail (NaN, subnormals, near-zero σ) | Property tests cover boundary inputs; shadow-mode logs all disagreements; ship gate is `1e-10` not `0`. |
| SIMD intrinsics produce slightly different rounding than `math.erf` | Pin `libm`-style implementation in Rust (don't use `std::simd` `erf` if it's missing — implement Cody-Hastings polynomial matching glibc's `erf`). Document in `simd.rs`. |
| Wheel build complexity (darwin-arm64 + linux-x86_64 + future linux-arm64) | maturin handles all three; CI matrix builds all targets per PR. |
| Rust toolchain churn (edition 2024 + nightly features) | Use only stable Rust 1.85+. No nightly dependencies. `rust-version = "1.85"` pinned. |
| Cross-language stack-trace opacity | PyO3 maps Rust `panic!` to Python `RuntimeError` with location; explicit `Result<T, KernelError>` for expected failures (e.g., `implied_vol` non-convergence). |
| Operator confusion ("which impl is running?") | Module logs `perennia_math: rust kernel active (v{n})` once at startup when flag is on. `/api/health` reports kernel version. |

## Open questions

1. Should `implied_vol` non-convergence raise `KernelError::IVNonConvergence` (Rust `Result`) or return `Option<f64>` matching the current Python `float | None`? Current preference: `Option`, mirroring Python and avoiding exception cost on the hot path. *Decision needed before implementation.*
2. Do we want a `compute_position_margin_batch(positions: &[Position]) -> Vec<MarginResult>` form for Phase 2 readiness, or wait until Phase 2 introduces it? Current preference: *yes, ship the batched form alongside the singular* — same kernel, better telemetry from the start.
3. Confirm target platforms: is darwin-arm64 + linux-x86_64 sufficient, or do we need linux-arm64 (Graviton) day-one?

## Out-of-scope but flagged for Phase 2 design

The following items came up in Phase-1 review and are explicitly captured here so the Phase 2 design doc must address them:

- **Inventory state ownership model.** Single-writer task that owns the inventory map; quote workers consume snapshots via `arc_swap::ArcSwap<InventorySnapshot>` or a versioned MPSC channel. *Do not* introduce DashMap or other lock-striped structures into the financial-state path.
- **Event/replay log.** Append-only event types listed above; storage choice (postgres-table vs. dedicated WAL file vs. embedded sled) is a Phase 2 decision.
- **Snapshot/event IPC.** Rust engine canonical-state owner; Python consumes via Unix-socket binary stream (postcard or rkyv). Avoid synchronous Python→Rust RPC for hot-path operations.
- **Compute pool vs. async-runtime separation.** Tokio runtime sized to (orchestration tasks); separate `rayon::ThreadPool` sized to (physical cores − orchestration cores). Pin compute threads via `core_affinity` if jitter measurements warrant.
- **Sharding hooks.** Per-symbol or per-account-id-range sharding boundary preserved in the IPC layer so Phase 3 can scale horizontally without rearchitecting.
- **Tail-latency SLOs.** Phase 2 ship gates (proposed): quote refresh p50 < 5 ms / p99 < 20 ms; risk scan p99 < 25 ms; liquidation trigger latency < 50 ms; IPC p99 < 250 µs.
