# SPAN Widen + Strike-Aware Floor — Design

**Date:** 2026-05-02
**Status:** Approved (awaiting plan)
**Bug ref:** Critical #5 from 2026-04-30 internal audit

## Problem

`core/margin.py` ships two coupled risk-floor weaknesses for short option positions:

1. **SPAN spot shocks too narrow** (line 27):
   ```python
   SPOT_SHOCKS = [-0.20, -0.10, 0.0, 0.10, 0.20]
   ```
   Crypto routinely moves 30–50% in a day (March 2020, May 2021, FTX). Deep-OTM short puts at K=0.5·S pass these scenarios at near-zero loss because none of them push the put close to ATM.

2. **Notional floor not strike-aware** (line 94):
   ```python
   worst_loss = max(worst_loss, 0.05 * notional)
   # where notional = abs(size) * S
   ```
   Floor uses spot only; doesn't reference strike. A short ITM put (K=1.5·S) gets the same floor as a short OTM put (K=0.5·S), even though ITM has materially higher real loss exposure.

Combined with bug #1 (half greeks, fixed) and bug #2 (no premium debit, fixed): mainnet shorts could be enormously under-collateralized. After bugs #1/#2 land, this is the next-most-critical funds-loss vector.

## Out of scope

- Wider VOL_SHOCKS (audit called out spot, not vol).
- Probabilistic SPAN / Monte Carlo / tail-risk CVaR.
- Per-asset shock calibration (BTC vs SOL have different tails).
- Bug #5b (defined-risk detector ignores strike geometry — H7 in audit).

## Solution

### 1. Widen the spot-shock grid

```python
# Old
SPOT_SHOCKS = [-0.20, -0.10, 0.0, 0.10, 0.20]

# New
SPOT_SHOCKS = [-0.50, -0.30, -0.20, -0.10, 0.0, 0.10, 0.20, 0.30, 0.50]
```

9 scenarios × 3 vol shocks = 27 SPAN scenarios per position (was 15). Negligible compute impact (each scenario is one BS call). VOL_SHOCKS unchanged.

### 2. Strike-aware floor

```python
# Old
worst_loss = max(worst_loss, 0.05 * notional)
# where notional = abs(size) * S

# New
notional_at_risk = abs(size) * max(S, K)
worst_loss = max(worst_loss, 0.05 * notional_at_risk)
```

**Behavior across moneyness for shorts:**

| Position | Old floor | New floor | Effect |
| --- | --- | --- | --- |
| Short OTM put, K=0.5·S | 0.05·S·size | 0.05·S·size | unchanged (S > K) |
| Short ATM, K=S | 0.05·S·size | 0.05·S·size | unchanged |
| Short ITM put, K=1.5·S | 0.05·S·size | 0.05·1.5·S·size | 1.5× higher (correct: real ITM risk) |
| Short OTM call, K=2·S | 0.05·S·size | 0.05·2·S·size | 2× higher (correct: upside distance) |

**Monotone-conservative.** Every new floor value is ≥ the old one.

### `compute_spread_margin`

Already strike-aware via `premium_floor = Σ premium × size for long legs` (premium depends on K). No change.

## Tests (`tests/test_span_margin.py`, NEW)

- **Widened-grid scenario coverage**: a short put at K=0.5·S, σ=0.6 — previously hit the 5% notional floor; with the new grid the -50% shock pushes K to ATM and produces a meaningful SPAN-derived margin. Assert margin grows.
- **Strike-aware floor symmetry**:
  - Deep OTM put: floor stays at 0.05·S·size.
  - Deep ITM put: floor scales with K.
  - Deep OTM call: floor scales with K.
  - ATM: floor unchanged.
- **Monotonicity**: for any (S, K, size, σ), new margin ≥ old margin in absolute terms (no reduction).
- **SPOT_SHOCKS shape**: assert symmetric around 0, includes ±50%, sorted, no duplicates.

## Cascade

Same protocol. Likely lightly populated:
- `tests/test_strategies.py:18` has `assert a.max_loss < btc_spot * 0.1` (shape). Widened SPAN may push past 10% — possible Bucket 1.
- Any test asserting specific margin numbers.

## Findings

### Cascade triage (2026-05-02)

**Result: clean.** Suite ran 1261 passed (= 1220 from bug #4 + 41 new SPAN-margin tests), 18 skipped, 0 failed. No Bucket-1, Bucket-2, or Bucket-3 work.

`tests/test_strategies.py:18`'s `max_loss < btc_spot * 0.1` shape check still passes — the strategies it exercises don't trigger the worst-case scenarios that would push past 10%. Continues the bug #1/#2/#3/#4 pattern.

One test had to be revised mid-implementation (not a cascade issue): `test_short_otm_put_captured_by_minus50_shock` initially used K=0.5·S, but at that strike + σ=0.6 + everlasting's tiny T, even the -50% shock produces only a ~$172 SPAN loss (the floor at $5k is correctly binding). Test was rewritten to use K=0.8·S where the -50% shock pushes the put genuinely deep-ITM (intrinsic ≈ $30k), demonstrating the widened-grid benefit unambiguously. The original behavior (floor binding for very-deep-OTM) is itself correct — the floor is the safety net for positions whose SPAN-derived loss is small.

## Deferred follow-ups

1. **Widen VOL_SHOCKS** (e.g., 0.5×, 1.0×, 2.0×) — crypto vol can 2–3× in stress events.
2. **Probabilistic / Monte Carlo SPAN**.
3. **Tail-risk margin** (CVaR at 99.5%).
4. **Per-asset shock calibration**.
5. **Defined-risk detector strike geometry** (audit H7).

## Constraints honored

- Do not commit anything.
- Tight scope: spot shocks + floor formula only.
- Monotone-conservative: every change increases margin or leaves it unchanged.
