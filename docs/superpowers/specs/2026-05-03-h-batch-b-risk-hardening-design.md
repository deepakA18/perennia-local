# H-Batch B: Risk-Engine Hardening — Design

**Date:** 2026-05-03
**Status:** Approved (awaiting plan)
**Bug refs:** H6, H7 from 2026-04-30 internal audit

## Problem

**H6 (`engine/risk_engine.py:347-356`):** `check_all` emits `MAX_DELTA_BREACH` and `MAX_OI_BREACH` events but doesn't *block* further opens. A single user can flood the protocol past either limit. Events without enforcement are reporting, not protection.

**H7 (`core/margin.py:120-187`):** `compute_spread_margin` uses `spot_range = [S * (1+x*0.01) for x in range(-30, 31)]` — a ±30% grid centered on current spot. For spreads whose strikes lie outside this window, the margin computation misses the actual max-loss zone. Example: bull call spread K1=$100, K2=$200, spot=$150 → window=[$105, $195], misses S<$100 where max loss occurs.

## Out of scope

- `_is_defined_risk` detector logic — analysis shows size-sum is correct for unbounded-tail risk (calls→∞, puts→0). The actual H7 bug is the narrow eval window, not the detector.
- Per-asset OI limits (currently global only).
- Dynamic delta-band scaling (e.g., relative to total OI).
- All other audit items not in this batch.

## Solution

### H6 — `check_capacity_for_new_position` on RiskEngine

```python
# engine/risk_engine.py

async def check_capacity_for_new_position(
    self, *, asset: str, size: float, expected_delta: float,
) -> tuple[bool, str]:
    """Reject if the new position would push protocol-wide OI or net delta
    past the configured limits. Pre-emptive (was: events-only after-the-fact).

    Returns (True, "ok") or (False, reason) where reason is "oi_breach" or
    "delta_breach". Caller should map these to a user-visible TradeError.
    """
    all_positions = await state.get_open_positions()
    new_total_oi = sum(p.size for p in all_positions) + abs(size)
    if new_total_oi > self.config.max_total_oi:
        return False, "oi_breach"

    current_net_delta = await state.net_delta(asset)
    new_net_delta = current_net_delta + expected_delta
    if abs(new_net_delta) > self.config.max_portfolio_delta:
        return False, "delta_breach"

    return True, "ok"
```

In `engine/options_book.py::open_position`, called after `validate_new_position` succeeds and after `greeks` is computed (so we have `delta`):

```python
expected_delta = greeks.delta * size * (1.0 if is_long else -1.0)
ok, reason = await self.risk_engine.check_capacity_for_new_position(
    asset=asset, size=size, expected_delta=expected_delta,
)
if not ok:
    raise TradeError(f"Capacity breach: {reason}", reason, 409)
```

The existing `check_all`-emitted events stay (post-hoc detection of breaches caused by mark movement, not new opens). They become a backstop for the case where existing positions drift past limits via spot/IV moves; the new `check_capacity_for_new_position` is the front-line enforcement against new opens.

### H7 — Strike-aware spread sampling grid

```python
# core/margin.py::compute_spread_margin

# Replace:
spot_range = [S * (1.0 + x * 0.01) for x in range(-30, 31)]

# With:
strike_points: set[float] = set()
for leg in legs:
    strike_points.add(leg.strike)
    strike_points.add(leg.strike * 0.95)
    strike_points.add(leg.strike * 1.05)
# Wide spot grid (matches bug #5's widened SPAN range).
for x in range(-50, 51):
    strike_points.add(S * (1.0 + x * 0.01))
spot_range = sorted(p for p in strike_points if p > 0)
```

Properties:
- **Always samples at every leg's strike** — captures the kink point in the P&L curve where the option transitions ITM/OTM.
- **±5% strike perturbation** — captures local gamma curvature near each strike.
- **Wide ±50% spot grid** — matches the SPAN scenarios from bug #5; covers tail moves.
- Total points: 101 from the wide grid + 3 per leg = ~104+ for typical 2-leg strategies. Negligible compute cost.

The SPAN-style scenarios further down in `compute_spread_margin` (the `for vol_mult in VOL_SHOCKS / for spot_shock in SPOT_SHOCKS` block) already use the bug-#5 widened ±50% shocks. Both paths now cover the same range; the strike-aware grid adds the leg-specific kink samples.

### File changes

| File | Action |
| --- | --- |
| `engine/risk_engine.py` | Add `check_capacity_for_new_position` method. |
| `engine/options_book.py` | Call `check_capacity_for_new_position` in `open_position` after `validate_new_position`. |
| `core/margin.py` | Replace `spot_range` construction in `compute_spread_margin` with strike-aware grid. |
| `tests/test_h_batch_b.py` | NEW — H6 + H7 tests. |

## Tests (`tests/test_h_batch_b.py`)

**`TestCapacityCheck` (H6):**
- Rejects new position when total OI would exceed `max_total_oi`.
- Rejects when net delta would exceed `max_portfolio_delta`.
- Allows when below both limits.
- Reason string is `"oi_breach"` or `"delta_breach"` exactly.

These tests need DB-backed state, but `check_capacity_for_new_position` calls `state.get_open_positions()` and `state.net_delta(asset)`. We can monkeypatch these state helpers to return controlled values without a real DB — keeps tests fast.

**`TestSpreadMarginStrikeAwareSampling` (H7):**
- Spread margin computation samples at every leg's strike (verify via spy on `everlasting_price`).
- Bull call spread K1=$100, K2=$200, spot=$150: margin reflects max loss including the K1 kink point.
- Wide-spread (strikes far outside ±30% window): margin is non-trivial, not zero.
- Defined-risk spread max_loss equals or exceeds the net premium paid.

## Cascade

Same protocol. Likely clean — H6 changes block-vs-warn semantics for new opens; no existing test exercises the breach path. H7 changes margin sampling for spreads; existing tests of `compute_spread_margin` use simple strategies whose max loss is already captured in the ±30% window.

## Findings

### Cascade triage (2026-05-03)

**Result: clean.** Suite ran 1297 passed (= 1286 from H-batch-A + 11 new H-batch-B tests), 18 skipped, 0 failed at every checkpoint during Tasks 1–3. No Bucket-1, Bucket-2, or Bucket-3 work.

Continues the bug #1–#5 + H-batch-A pattern. Even adding a hard-block on capacity (where one previously did not exist) didn't surface a single failing test — no pre-existing test had positions sized at the OI/delta limit boundary.

## Deferred follow-ups

- Per-asset OI limits.
- Dynamic delta-band scaling (relative to total OI or recent volume).
- Position-cancellation enforcement when an existing portfolio drifts past limits via marks (currently events-only post-hoc — H6 only fixes new opens).
- `_is_defined_risk` strengthening for mixed-type strategies (current is conservative/correct but coarse).

## Constraints honored

- Do not commit anything.
- Tight scope: pre-emptive capacity check + strike-aware sampling.
- No DB schema changes.
