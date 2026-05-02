# Deferred Follow-ups — Consolidated Tracker

Single source of truth for everything **not** addressed in the May 1–3 2026 audit-fix sessions. Sourced from per-spec deferred sections + the items deliberately scoped out at brainstorm time.

Each entry lists: severity reference, scope, why deferred, and pointer to the originating spec.

---

## Audit items NOT yet fixed

### H4 — EWMA wash-trade resistance
- **From:** 2026-04-30 audit (`core/vol_surface.py:152-154`).
- **Problem:** EWMA realized-vol is fed by Pacifica's mark price stream. Wash-trade attacks on Pacifica perps poison the EWMA → poisoned internal vol → poisoned option marks.
- **Why deferred:** Requires a new mechanism, not a code-line fix. Options to evaluate: signed-volume weighting, trade-vs-mark filtering, robust-statistics median-of-means estimator over short windows, or a separate clean-source feed (e.g., a curated index price).
- **Scope (rough):** Own brainstorm; touches `core/vol_surface.py::EWMAVol`. Likely requires a new "trade quality" signal upstream (data plumbing).
- **Mainnet criticality:** High — without this, an attacker with capital can move our entire option pricing surface.

### H11 — External keeper for liquidations
- **From:** 2026-04-30 audit.
- **Problem:** Liquidations are triggered only by the in-process `_risk_loop`. If the API server dies/hangs/skips an asset due to stale prices, liquidations are silently skipped.
- **Why deferred:** Multi-week project, not a bug fix. Needs:
  - Permissionless `POST /liquidate/{user}` endpoint that verifies conditions before executing.
  - Bounty/fee economics for keeper incentivization.
  - Reference keeper bot (separate process / container).
  - Monitoring + adversarial-keeper testing.
- **Scope (rough):** Own brainstorm + likely multiple specs. Touches `engine/risk_engine.py`, `api/`, new `keeper/` directory, schema for keeper bounties.
- **Mainnet criticality:** Critical — single-process liquidation is a single point of failure.

---

## Per-spec deferred items (rolled up, organized by topic)

### Math / pricing
- **Paradigm/Everstrike published reference numbers** — compare production output against original whitepaper values; external grounding beyond internal cross-checks. *(2026-05-01-everlasting-indexing-fix)*
- **`bs_price` / `bs_greeks` correctness audit** with reference impl harness — `tests/test_black_scholes.py` has the same "test calibrated against the implementation" risk that produced bug #1. *(2026-05-01-everlasting-indexing-fix)*
- **Newton-Raphson IV inversion with smarter initialization** — bisection fallback fires more often than ideal. *(2026-05-03-h-batch-a)*

### Vol surface
- **Real third independent vol source for proper median** — adds Binance/OKX or curated index feed; enables genuine `median(A,B,C)`. *(2026-05-02-vol-blend-fix)*
- **Halt on extreme vol divergence** — extend halt mechanism with `VOL_DIVERGENCE` reason. *(2026-05-02-vol-blend-fix)*
- **Variance-space vs vol-space blending** — reconcile docstring/code mismatch. *(2026-05-02-vol-blend-fix)*
- **Per-source staleness signaling** — decay external weight as it ages. *(2026-05-02-vol-blend-fix)*

### Margin / risk
- **Widen VOL_SHOCKS** (e.g., 0.5×, 1.0×, 2.0×) — crypto vol can 2–3× in stress events. *(2026-05-02-span-widen-strike-aware-floor)*
- **Probabilistic / Monte Carlo SPAN**. *(2026-05-02-span-widen-strike-aware-floor)*
- **Tail-risk margin** (CVaR at 99.5%). *(2026-05-02-span-widen-strike-aware-floor)*
- **Per-asset shock calibration** — BTC vs SOL have different tails. *(2026-05-02-span-widen-strike-aware-floor)*
- **Per-asset OI/delta limits** — currently global only. *(2026-05-03-h-batch-b)*
- **Dynamic delta-band scaling** — relative to total OI or recent volume. *(2026-05-03-h-batch-b)*
- **Position-cancellation enforcement on drift** — H6 only blocks new opens; existing portfolio drifting past limits via marks is events-only post-hoc. *(2026-05-03-h-batch-b)*
- **`_is_defined_risk` strengthening for mixed-type strategies** — current is conservative/correct but coarse. *(2026-05-03-h-batch-b)*
- **Defined-risk detector strike geometry** (audit H7) — already addressed in 2026-05-02-span spec; cross-listed.

### Funding
- **Funding-rate exponential cap escalation** if mark is consistently far from payoff (vol surface health signal). *(2026-05-03-h-batch-a)*
- **Max-loss bound on `funding_payment` per position lifetime** across all settlements. *(2026-05-03-h-batch-a)*
- **Per-period funding cash settlement** — currently funding accrues per-position and pays out at close; per-period would distribute cash flow. *(2026-05-02-premium-cash-flow-fix)*
- **Persistent `_last_settlement_ts`** — currently in-memory; on restart, settlement state is lost. *(2026-05-03-h-batch-c)*
- **Per-user / per-position settlement timing** — smooth settlement impact across positions. *(2026-05-03-h-batch-c)*
- **Cryptographic commit-reveal** for fully unpredictable settlement timing. *(2026-05-03-h-batch-c)*

### Halts / safety
- **Per-asset halt scoping** — when BTC feed dies but ETH is fresh, halt only BTC. *(2026-05-02-stale-price-halt)*
- **Live integration test** against real Pacifica feed disconnect via `tests/integration/`. *(2026-05-02-stale-price-halt)*
- **Halt event audit log** — persist halt transitions to `AccountEvent` or new `RiskEvent` table. *(2026-05-02-stale-price-halt)*

### Accounting / books
- **Counterparty ledger** (insurance fund / vault accounting for protocol's option book). Build a real ledger entry so the implicit counterparty stops being implicit. Requires schema work. *(2026-05-02-premium-cash-flow-fix)*
- **`AccountEvent` types for premium flows** — emit `options_premium_paid` / `options_premium_received` events on open for auditability. *(2026-05-02-premium-cash-flow-fix)*

---

## How to use this document

1. When picking the next batch of work, scan by topic above.
2. Anything labeled "Mainnet criticality: High/Critical" should be brainstormed before mainnet.
3. Each item references its originating spec — read that for full context before starting a new brainstorm cycle.
4. As items get fixed, move them out of this file (or strike through with a date + spec link).

---

**Last updated:** 2026-05-03 (after H-batch-C landing).
**Audit completed:** 5 critical bugs + H1, H2, H3, H5, H6, H7, H8, H9, H10, H12 (10 of 12 H-rated).
**Remaining audit items:** H4, H11.
