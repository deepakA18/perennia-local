# H-Batch A: Math Safety / Input Validation — Design

**Date:** 2026-05-03
**Status:** Approved (awaiting plan)
**Bug refs:** H1, H2, H3, H12 from 2026-04-30 internal audit

## Problem

Four tightly-scoped defensive-bound failures across math/validation surfaces:

- **H1 (`core/everlasting.py:97-112`):** `funding_rate` returns `(mark - payoff) / FUNDING_PERIODS_PER_DAY` with no upper bound. If `mark` is poisoned (e.g., corrupt vol surface → huge price), funding rate is unbounded → vault drain.
- **H2 (`core/black_scholes.py:36`):** `_d1d2` does `log(S/K)` (crashes if K=0) and divides by `sigma * sqrt(T)` (underflows for σ=1e-200). Existing `bs_price`/`bs_greeks` guards check `T <= 0` and `sigma <= 0` but don't catch tiny-but-positive σ or non-positive S/K.
- **H3 (`core/black_scholes.py:271-285`):** `_iv_bisection` returns `(lo + hi) / 2.0  # best effort` after 200 iterations regardless of convergence. If true IV is outside the search bounds [0.001, 10], the function silently returns the boundary instead of failing.
- **H12 (`engine/order_engine.py:27-31`):** `_next_utc_midnight` uses `now.replace(day=now.day + 1, ...)` which raises `ValueError` on the 31st (day=32 invalid). DoSes Day-duration orders on month-end days.

All four are defensive-bound failures — code ships without proper validation/bounds and fails on adversarial or edge-case inputs.

## Out of scope

- Deeper analytical IV inversion (e.g., Newton-Raphson with smarter initialization).
- Schema validation at API boundaries (already handled by pydantic).
- All other audit items not in this batch.

## Solution

### H1 — Cap funding rate

```python
# core/everlasting.py

def _max_funding_rate_per_hour() -> float:
    """Read MAX_FUNDING_RATE_BPS_PER_HOUR env var. Default 50 bps (0.5% of K/hour)."""
    try:
        bps = float(os.environ.get("MAX_FUNDING_RATE_BPS_PER_HOUR", "50"))
    except ValueError:
        bps = 50.0
    return max(0.0, bps) / 10_000.0


def funding_rate(mark, S, K, option_type=OptionType.CALL):
    """Hourly funding rate, capped at ±max_rate × K to prevent vol-surface
    poisoning from causing unbounded vault drain."""
    payoff = intrinsic(S, K, option_type)
    raw_rate = (mark - payoff) / FUNDING_PERIODS_PER_DAY
    cap = _max_funding_rate_per_hour() * K
    return max(-cap, min(raw_rate, cap))
```

Default cap: 0.5% of strike per hour. For K=$100k → max $500/hour funding per contract. Env-configurable via `MAX_FUNDING_RATE_BPS_PER_HOUR`.

### H2 — Validate BS inputs

Add module-level constants and tighten the guards in `bs_price` and `bs_greeks`. `_d1d2` becomes a private helper that *trusts* its preconditions (no double-validation).

```python
# core/black_scholes.py

MIN_SIGMA = 1e-6
MIN_T = 1e-12

def bs_price(S, K, T, sigma, r=0.0, option_type=OptionType.CALL):
    if S <= 0 or K <= 0:
        return 0.0  # degenerate inputs — return 0; caller's responsibility
    if T < MIN_T:
        # existing intrinsic branch
        if option_type == OptionType.CALL:
            return max(S - K, 0.0)
        return max(K - S, 0.0)
    if sigma < MIN_SIGMA:
        # existing deterministic branch
        df = math.exp(-r * T)
        if option_type == OptionType.CALL:
            return max(S - K * df, 0.0)
        return max(K * df - S, 0.0)
    # … existing _d1d2 path
```

Same guards in `bs_greeks` (and the standalone `bs_delta`/`bs_gamma`/`bs_theta`/`bs_vega`/`bs_rho` helpers — they already check `T <= 0 or sigma <= 0`; tighten to `T < MIN_T or sigma < MIN_SIGMA` and add `S <= 0 or K <= 0` returning zero greeks).

### H3 — IV solver convergence check

```python
# core/black_scholes.py

def _iv_bisection(price, S, K, T, r, option_type, tol):
    lo, hi = 1e-4, 20.0  # widened from [0.001, 10.0]
    for _ in range(200):
        mid = (lo + hi) / 2.0
        bs_val = bs_price(S, K, T, mid, r, option_type)
        if abs(bs_val - price) < tol:
            return mid
        if bs_val > price:
            hi = mid
        else:
            lo = mid

    # Convergence check: if the final midpoint is still far from the target,
    # bisection didn't converge — return None instead of a misleading value.
    mid = (lo + hi) / 2.0
    final_diff = abs(bs_price(S, K, T, mid, r, option_type) - price)
    if final_diff > tol * 100.0:
        return None
    return mid
```

Bounds slightly widened (lower bound 1e-4 catches tinier IVs; upper bound 20.0 = 2000% catches deep-ITM-near-expiry edge cases). Convergence threshold is `tol * 100` (generous — bisection by construction converges within 200 iters if the answer is in bounds; if `final_diff > tol * 100`, the answer is genuinely outside bounds).

### H12 — Month-end overflow

```python
# engine/order_engine.py

from datetime import datetime, timedelta, timezone

def _next_utc_midnight() -> datetime:
    now = datetime.now(timezone.utc)
    today_midnight = datetime(now.year, now.month, now.day, tzinfo=timezone.utc)
    return today_midnight + timedelta(days=1)
```

Uses `timedelta(days=1)` which handles month-end, year-end, and DST transitions correctly. One-line semantic fix.

## Tests (`tests/test_h_batch_a.py`, NEW)

Four test classes, ~30 tests total. All pure-function — no DB.

**`TestFundingRateCap` (H1):**
- Cap binds when `mark - payoff` exceeds `cap × K`.
- Cap binds in negative direction (mark below payoff).
- Within cap: pass-through.
- Env var override changes the cap.
- Default cap = 50 bps / 10000 × K = 0.5% × K.

**`TestBlackScholesInputValidation` (H2):**
- `bs_price(S=0, …)` returns 0.0.
- `bs_price(K=0, …)` returns 0.0.
- `bs_price(σ=1e-200, …)` returns deterministic-payoff value (not crash).
- `bs_price(σ=1e-7, …)` (just below MIN_SIGMA) returns deterministic.
- `bs_price(σ=1e-5, …)` (just above MIN_SIGMA) uses BS.
- `bs_greeks` returns zero greeks for invalid inputs (no crash).
- `bs_delta`, `bs_gamma`, etc. — same.

**`TestIVBisectionConvergence` (H3):**
- Returns valid IV when price is in bounds.
- Returns `None` when price is outside no-arb bounds → can't converge.
- Returns valid IV near new lower bound (1e-4).
- Returns valid IV near new upper bound (20.0).
- Doesn't silently return junk when target unreachable.

**`TestNextUtcMidnight` (H12):**
- Normal day (e.g., 15th): returns next day at 00:00 UTC.
- 31st of January: returns Feb 1 at 00:00 UTC.
- 28th of February (non-leap year): returns Mar 1.
- 29th of February (leap year): returns Mar 1.
- 31st of December: returns next year Jan 1.

## Cascade

Same protocol. Most likely empty:
- H1 changes funding values when mark is extreme; no existing test pins extreme funding values.
- H2 adds `0.0` returns for invalid inputs that previously crashed → no test exercised those paths (or tests would have crashed too).
- H3 may return `None` where it returned junk; existing tests don't seem to assert `None`-vs-non-`None` for `_iv_bisection`.
- H12 is a pure bug fix; existing tests likely run on non-31st days so don't trigger it.

## Findings

### Cascade triage (2026-05-03)

**Result: clean.** Suite ran 1286 passed (= 1261 from bug #5 + 25 new H-batch-A tests), 18 skipped, 0 failed at every checkpoint during Tasks 1–4. No Bucket-1, Bucket-2, or Bucket-3 work.

Continues the bug #1–#5 pattern. Adds another data point: even adding a hard cap to a previously-uncapped function (`funding_rate`) didn't fail any test — no pre-existing test pinned a high funding rate value. The pre-fix existing test suite was systematically permissive.

One test-mocking note (not a cascade issue): `TestNextUtcMidnight` initially used a plain `FakeDatetime` class to mock `datetime.now`, which broke the constructor call inside `_next_utc_midnight`. Fixed by making `FakeDatetime` inherit from `datetime` so the constructor still works.

## Deferred follow-ups

- **Newton-Raphson with smarter initialization** for `implied_vol` (currently bisection fallback fires more often than ideal).
- **Funding-rate exponential cap escalation** if mark is consistently far from payoff (vol surface health signal).
- **Max-loss bound on `funding_payment` per position lifetime** (across all settlements).

## Constraints honored

- Do not commit anything.
- One batch (4 H-items) in one cycle per "go faster" guidance.
- Pure-function fixes; no infrastructure changes.
