# H-Batch A Math Safety Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Fix four defensive-bound failures (H1, H2, H3, H12) — funding rate cap, BS input validation, IV solver convergence check, month-end overflow.

**Architecture:** Four surgical fixes across `core/everlasting.py`, `core/black_scholes.py`, `engine/order_engine.py`. Single test file `tests/test_h_batch_a.py` with one class per H-item. All pure-function — no DB.

**Tech Stack:** Python 3.11, pytest. Test command: `make test`.

**Spec:** [docs/superpowers/specs/2026-05-03-h-batch-a-math-safety-design.md](../specs/2026-05-03-h-batch-a-math-safety-design.md)

**No-commit constraint:** Per user instruction, this plan does **not** create git commits.

---

## File Structure

| File | Action |
| --- | --- |
| `core/everlasting.py` | **Modify** — add `_max_funding_rate_per_hour()` env reader; cap `funding_rate` output. |
| `core/black_scholes.py` | **Modify** — add `MIN_SIGMA`/`MIN_T` constants; tighten guards in `bs_price`, `bs_greeks`, `bs_delta`, `bs_gamma`, `bs_theta`, `bs_vega`, `bs_rho`; widen+verify `_iv_bisection`. |
| `engine/order_engine.py` | **Modify** — fix `_next_utc_midnight` with `timedelta(days=1)`. |
| `tests/test_h_batch_a.py` | **Create** — `TestFundingRateCap`, `TestBlackScholesInputValidation`, `TestIVBisectionConvergence`, `TestNextUtcMidnight`. |

---

## Task 1: H1 — Cap funding rate

**Files:**
- Modify: `core/everlasting.py`
- Create: `tests/test_h_batch_a.py`

- [ ] **Step 1: Write failing tests**

Create `tests/test_h_batch_a.py`:

```python
"""H-Batch A: math safety / input validation fixes (H1, H2, H3, H12)."""

import math
from datetime import datetime, timedelta, timezone

import pytest

from core.black_scholes import bs_greeks, bs_price, implied_vol
from core.everlasting import funding_rate
from core.types import OptionType


class TestFundingRateCap:
    def test_within_cap_passes_through(self):
        # mark - payoff small relative to K; raw rate < cap.
        S, K = 100_000.0, 100_000.0
        mark = 100.0  # ATM with tiny time-value
        payoff = 0.0  # ATM intrinsic = 0
        # Raw rate = 100/24 ≈ 4.17. Cap = 0.005 × 100_000 = 500. Within.
        rate = funding_rate(mark=mark, S=S, K=K, option_type=OptionType.CALL)
        assert math.isclose(rate, mark / 24.0, abs_tol=1e-9)

    def test_extreme_high_mark_capped_to_positive(self):
        # mark poisoned absurdly high → rate clamped to +cap.
        S, K = 100_000.0, 100_000.0
        mark = 1_000_000.0  # poisoned
        # Cap = 0.005 × 100_000 = 500. Raw = 41_667. Should clamp to 500.
        rate = funding_rate(mark=mark, S=S, K=K, option_type=OptionType.CALL)
        assert math.isclose(rate, 500.0, abs_tol=1e-9)

    def test_extreme_low_mark_capped_to_negative(self):
        # mark below payoff (rare; happens with TWAP lag).
        S, K = 100_000.0, 50_000.0  # ITM call, intrinsic = 50_000
        mark = 0.0  # impossible — payoff > mark
        # Raw = (0 - 50_000)/24 ≈ -2_083. Cap = 0.005 × 50_000 = 250. Clamp to -250.
        rate = funding_rate(mark=mark, S=S, K=K, option_type=OptionType.CALL)
        assert math.isclose(rate, -250.0, abs_tol=1e-9)

    def test_cap_scales_with_strike(self):
        # K=10 (e.g., HYPE). Cap = 0.005 × 10 = 0.05.
        rate = funding_rate(mark=100.0, S=10.0, K=10.0, option_type=OptionType.CALL)
        assert math.isclose(rate, 0.05, abs_tol=1e-9)

    def test_env_var_override(self, monkeypatch):
        # MAX_FUNDING_RATE_BPS_PER_HOUR=10 → cap = 0.001 × K = 100 for K=100k.
        monkeypatch.setenv("MAX_FUNDING_RATE_BPS_PER_HOUR", "10")
        rate = funding_rate(mark=1_000_000.0, S=100_000.0, K=100_000.0, option_type=OptionType.CALL)
        assert math.isclose(rate, 100.0, abs_tol=1e-9)

    def test_invalid_env_var_falls_back_to_default(self, monkeypatch):
        monkeypatch.setenv("MAX_FUNDING_RATE_BPS_PER_HOUR", "not-a-number")
        rate = funding_rate(mark=1_000_000.0, S=100_000.0, K=100_000.0, option_type=OptionType.CALL)
        # Default 50 bps → cap = 0.005 × 100_000 = 500.
        assert math.isclose(rate, 500.0, abs_tol=1e-9)
```

- [ ] **Step 2: Run, expect failures**

Run: `PYTHONPATH=. uv run --python 3.11 python -m pytest tests/test_h_batch_a.py::TestFundingRateCap -v 2>&1 | tail -15`
Expected: tests `test_extreme_high_mark_capped_to_positive`, `test_extreme_low_mark_capped_to_negative`, `test_cap_scales_with_strike`, `test_env_var_override`, `test_invalid_env_var_falls_back_to_default` should fail (current code has no cap). `test_within_cap_passes_through` should pass.

- [ ] **Step 3: Add the cap helper and modify `funding_rate`**

Edit `core/everlasting.py`. Add `import os` at the top (alongside the existing `import math`):

```python
from __future__ import annotations

import math
import os
from collections.abc import Iterator
```

Add the helper function above `funding_rate` (around line 95):

```python
def _max_funding_rate_per_hour() -> float:
    """Read MAX_FUNDING_RATE_BPS_PER_HOUR env var. Default 50 bps (0.5% of K/hour).

    Returns the per-strike rate cap as a fraction (e.g., 0.005 for 50 bps).
    Caps the absolute hourly funding payment at this fraction × strike.
    """
    try:
        bps = float(os.environ.get("MAX_FUNDING_RATE_BPS_PER_HOUR", "50"))
    except ValueError:
        bps = 50.0
    return max(0.0, bps) / 10_000.0
```

Replace the `funding_rate` body:

```python
def funding_rate(
    mark: float,
    S: float,
    K: float,
    option_type: OptionType = OptionType.CALL,
) -> float:
    """
    Hourly funding rate for an everlasting option. Capped at ±max_rate × K
    to prevent vol-surface poisoning from causing unbounded vault drain.

    funding = clip((mark - payoff) / periods_per_day, ±max_rate × K)

    Where payoff = intrinsic value, mark = TWAP of option price.
    Positive → longs pay shorts (normal regime: mark > intrinsic).
    """
    payoff = intrinsic(S, K, option_type)
    raw_rate = (mark - payoff) / FUNDING_PERIODS_PER_DAY
    cap = _max_funding_rate_per_hour() * K
    return max(-cap, min(raw_rate, cap))
```

- [ ] **Step 4: Run, expect green**

Run: `PYTHONPATH=. uv run --python 3.11 python -m pytest tests/test_h_batch_a.py::TestFundingRateCap -v 2>&1 | tail -15`
Expected: all 6 PASS.

- [ ] **Step 5: Run full suite**

Run: `PYTHONPATH=. uv run --python 3.11 python -m pytest tests/ 2>&1 | tail -5`
Expected: same green count + 6.

- [ ] **Step 6: Checkpoint**

```bash
git diff --stat core/everlasting.py
```
**Do not commit.**

---

## Task 2: H2 — Validate BS inputs

**Files:**
- Modify: `core/black_scholes.py`
- Modify: `tests/test_h_batch_a.py` (append).

- [ ] **Step 1: Append failing tests**

Append to `tests/test_h_batch_a.py`:

```python
class TestBlackScholesInputValidation:
    def test_bs_price_zero_strike_returns_zero(self):
        # K=0 would crash log(S/K) — must be guarded.
        result = bs_price(S=100.0, K=0.0, T=1.0, sigma=0.5, option_type=OptionType.CALL)
        assert result == 0.0

    def test_bs_price_zero_spot_returns_zero(self):
        result = bs_price(S=0.0, K=100.0, T=1.0, sigma=0.5, option_type=OptionType.CALL)
        assert result == 0.0

    def test_bs_price_negative_spot_returns_zero(self):
        result = bs_price(S=-1.0, K=100.0, T=1.0, sigma=0.5, option_type=OptionType.CALL)
        assert result == 0.0

    def test_bs_price_negative_strike_returns_zero(self):
        result = bs_price(S=100.0, K=-1.0, T=1.0, sigma=0.5, option_type=OptionType.CALL)
        assert result == 0.0

    def test_bs_price_tiny_sigma_uses_deterministic_branch(self):
        # σ=1e-200 is positive but underflow city; must take the zero-vol branch.
        result = bs_price(S=110.0, K=100.0, T=1.0, sigma=1e-200, option_type=OptionType.CALL)
        # Zero-vol call: max(S - K*exp(-rT), 0) = max(110 - 100, 0) = 10.0
        assert math.isclose(result, 10.0, abs_tol=1e-9)

    def test_bs_price_tiny_T_uses_intrinsic(self):
        # T just below MIN_T = 1e-12.
        result = bs_price(S=110.0, K=100.0, T=1e-15, sigma=0.5, option_type=OptionType.CALL)
        assert math.isclose(result, 10.0, abs_tol=1e-9)  # intrinsic for ITM call

    def test_bs_greeks_invalid_inputs_return_zero_greeks(self):
        # K=0 must not crash; should return zero greeks.
        result = bs_greeks(S=100.0, K=0.0, T=1.0, sigma=0.5, option_type=OptionType.CALL)
        assert result.delta == 0.0
        assert result.gamma == 0.0
        assert result.theta == 0.0
        assert result.vega == 0.0
        assert result.rho == 0.0

    def test_bs_greeks_zero_spot_returns_zero_greeks(self):
        result = bs_greeks(S=0.0, K=100.0, T=1.0, sigma=0.5, option_type=OptionType.CALL)
        assert result.delta == 0.0
        assert result.gamma == 0.0

    def test_bs_price_normal_inputs_unchanged(self):
        # Sanity: ATM call with normal inputs still produces sensible value.
        result = bs_price(S=100.0, K=100.0, T=1.0, sigma=0.5, option_type=OptionType.CALL)
        assert 18.0 < result < 22.0  # rough BS ATM call value
```

- [ ] **Step 2: Run, expect ImportError or failures**

Run: `PYTHONPATH=. uv run --python 3.11 python -m pytest tests/test_h_batch_a.py::TestBlackScholesInputValidation -v 2>&1 | tail -15`
Expected: failures on `test_bs_price_zero_strike_returns_zero` (current code crashes), `test_bs_price_zero_spot_returns_zero`, etc. Possibly ZeroDivisionError or ValueError.

- [ ] **Step 3: Add constants and tighten guards**

Edit `core/black_scholes.py`. Add constants near the top of the file (after existing imports):

```python
# Numerical guards. Inputs below these thresholds take a deterministic branch
# instead of feeding _d1d2 (which divides by sigma*sqrt(T)).
MIN_SIGMA = 1e-6
MIN_T = 1e-12
```

Replace `bs_price`:

```python
def bs_price(
    S: float,
    K: float,
    T: float,
    sigma: float,
    r: float = 0.0,
    option_type: OptionType = OptionType.CALL,
) -> float:
    """
    Black-Scholes European option price.
    Returns 0.0 for invalid inputs (S<=0 or K<=0).
    Returns intrinsic when T < MIN_T.
    Returns deterministic-payoff value when sigma < MIN_SIGMA.
    """
    if S <= 0.0 or K <= 0.0:
        return 0.0

    if T < MIN_T:
        if option_type == OptionType.CALL:
            return max(S - K, 0.0)
        return max(K - S, 0.0)

    if sigma < MIN_SIGMA:
        df = math.exp(-r * T)
        if option_type == OptionType.CALL:
            return max(S - K * df, 0.0)
        return max(K * df - S, 0.0)

    d1, d2 = _d1d2(S, K, T, sigma, r)

    if option_type == OptionType.CALL:
        return S * _norm_cdf(d1) - K * math.exp(-r * T) * _norm_cdf(d2)
    return K * math.exp(-r * T) * _norm_cdf(-d2) - S * _norm_cdf(-d1)
```

Replace `bs_delta`:

```python
def bs_delta(
    S: float, K: float, T: float, sigma: float, r: float = 0.0,
    option_type: OptionType = OptionType.CALL,
) -> float:
    if S <= 0.0 or K <= 0.0:
        return 0.0
    if T < MIN_T or sigma < MIN_SIGMA:
        if option_type == OptionType.CALL:
            return 1.0 if S > K else (0.5 if S == K else 0.0)
        return -1.0 if S < K else (-0.5 if S == K else 0.0)

    d1, _ = _d1d2(S, K, T, sigma, r)
    if option_type == OptionType.CALL:
        return _norm_cdf(d1)
    return _norm_cdf(d1) - 1.0
```

Replace `bs_gamma`:

```python
def bs_gamma(
    S: float, K: float, T: float, sigma: float, r: float = 0.0,
) -> float:
    """Gamma is the same for calls and puts."""
    if S <= 0.0 or K <= 0.0 or T < MIN_T or sigma < MIN_SIGMA:
        return 0.0
    d1, _ = _d1d2(S, K, T, sigma, r)
    return _norm_pdf(d1) / (S * sigma * math.sqrt(T))
```

Replace `bs_theta`:

```python
def bs_theta(
    S: float, K: float, T: float, sigma: float, r: float = 0.0,
    option_type: OptionType = OptionType.CALL,
) -> float:
    """Theta per HOUR (not per year)."""
    if S <= 0.0 or K <= 0.0 or T < MIN_T or sigma < MIN_SIGMA:
        return 0.0

    d1, d2 = _d1d2(S, K, T, sigma, r)
    sqrt_T = math.sqrt(T)
    term1 = -(S * _norm_pdf(d1) * sigma) / (2.0 * sqrt_T)

    if option_type == OptionType.CALL:
        theta_annual = term1 - r * K * math.exp(-r * T) * _norm_cdf(d2)
    else:
        theta_annual = term1 + r * K * math.exp(-r * T) * _norm_cdf(-d2)

    return theta_annual / 8760.0
```

Replace `bs_vega`:

```python
def bs_vega(
    S: float, K: float, T: float, sigma: float, r: float = 0.0,
) -> float:
    """Vega: price change per 1% (0.01) change in vol."""
    if S <= 0.0 or K <= 0.0 or T < MIN_T or sigma < MIN_SIGMA:
        return 0.0
    d1, _ = _d1d2(S, K, T, sigma, r)
    return S * _norm_pdf(d1) * math.sqrt(T) * 0.01
```

Replace `bs_rho`:

```python
def bs_rho(
    S: float, K: float, T: float, sigma: float, r: float = 0.0,
    option_type: OptionType = OptionType.CALL,
) -> float:
    """Rho: price change per 1% (0.01) change in rate."""
    if S <= 0.0 or K <= 0.0 or T < MIN_T:
        return 0.0
    _, d2 = _d1d2(S, K, T, sigma, r)
    if option_type == OptionType.CALL:
        return K * T * math.exp(-r * T) * _norm_cdf(d2) * 0.01
    return -K * T * math.exp(-r * T) * _norm_cdf(-d2) * 0.01
```

Replace `bs_greeks`:

```python
def bs_greeks(
    S: float, K: float, T: float, sigma: float, r: float = 0.0,
    option_type: OptionType = OptionType.CALL,
) -> Greeks:
    """Compute all Greeks in a single pass (shares d1/d2 computation)."""
    if S <= 0.0 or K <= 0.0:
        return Greeks(delta=0.0, gamma=0.0, theta=0.0, vega=0.0, rho=0.0)

    if T < MIN_T or sigma < MIN_SIGMA:
        return Greeks(
            delta=bs_delta(S, K, T, sigma, r, option_type),
            gamma=0.0,
            theta=0.0,
            vega=0.0,
            rho=0.0,
        )

    d1, d2 = _d1d2(S, K, T, sigma, r)
    sqrt_T = math.sqrt(T)
    pdf_d1 = _norm_pdf(d1)
    cdf_d1 = _norm_cdf(d1)
    cdf_d2 = _norm_cdf(d2)
    df = math.exp(-r * T)

    gamma = pdf_d1 / (S * sigma * sqrt_T)
    vega = S * pdf_d1 * sqrt_T * 0.01

    if option_type == OptionType.CALL:
        delta = cdf_d1
        theta_annual = -(S * pdf_d1 * sigma) / (2.0 * sqrt_T) - r * K * df * cdf_d2
        rho = K * T * df * cdf_d2 * 0.01
    else:
        delta = cdf_d1 - 1.0
        theta_annual = -(S * pdf_d1 * sigma) / (2.0 * sqrt_T) + r * K * df * _norm_cdf(-d2)
        rho = -K * T * df * _norm_cdf(-d2) * 0.01

    return Greeks(
        delta=delta,
        gamma=gamma,
        theta=theta_annual / 8760.0,
        vega=vega,
        rho=rho,
    )
```

- [ ] **Step 4: Run, expect green**

Run: `PYTHONPATH=. uv run --python 3.11 python -m pytest tests/test_h_batch_a.py::TestBlackScholesInputValidation -v 2>&1 | tail -15`
Expected: all 9 PASS.

- [ ] **Step 5: Run full suite**

Run: `PYTHONPATH=. uv run --python 3.11 python -m pytest tests/ 2>&1 | tail -5`
Expected: full green.

- [ ] **Step 6: Checkpoint**

```bash
git diff --stat core/black_scholes.py
```
**Do not commit.**

---

## Task 3: H3 — IV bisection convergence check

**Files:**
- Modify: `core/black_scholes.py:_iv_bisection` (around line 271-285).
- Modify: `tests/test_h_batch_a.py` (append).

- [ ] **Step 1: Append failing tests**

Append to `tests/test_h_batch_a.py`:

```python
class TestIVBisectionConvergence:
    def test_returns_iv_for_in_bounds_target(self):
        # Generate a price using known IV, then invert.
        S, K, T, r = 100.0, 100.0, 1.0, 0.0
        true_iv = 0.5
        price = bs_price(S, K, T, true_iv, r, OptionType.CALL)
        result = implied_vol(price, S, K, T, r, OptionType.CALL)
        assert result is not None
        assert math.isclose(result, true_iv, abs_tol=1e-4)

    def test_returns_none_when_price_is_below_intrinsic(self):
        # Price below intrinsic violates no-arb → unrecoverable.
        S, K, T = 110.0, 100.0, 1.0
        intrinsic_val = 10.0
        result = implied_vol(intrinsic_val - 1.0, S, K, T, 0.0, OptionType.CALL)
        assert result is None

    def test_returns_none_when_price_above_no_arb_upper_bound(self):
        # Call price > spot is impossible.
        S, K, T = 100.0, 100.0, 1.0
        result = implied_vol(S * 1.01, S, K, T, 0.0, OptionType.CALL)
        assert result is None

    def test_handles_iv_near_lower_bound(self):
        # Very tiny IV (in [1e-4, 0.001] range, was outside old bounds).
        S, K, T, r = 100.0, 100.0, 1.0, 0.0
        true_iv = 5e-4  # 0.05% vol — captured by widened lower bound
        price = bs_price(S, K, T, true_iv, r, OptionType.CALL)
        result = implied_vol(price, S, K, T, r, OptionType.CALL)
        # Either returns a valid IV near true_iv OR None (if price < tol of zero-vol).
        # Don't strictly require exact recovery — just don't return junk like 5.0.
        if result is not None:
            assert result < 0.01

    def test_does_not_silently_return_boundary_when_no_convergence(self):
        # Construct a case where the price is unreachable in any IV.
        # bs_price is monotonic in σ; max possible price for a call ≈ S.
        # If we ask for IV of price > S (impossible), implied_vol returns None
        # via the upper-bound check, but if that check were bypassed, the
        # bisection would return the upper bound. Test: must return None.
        S, K, T = 100.0, 100.0, 1.0
        result = implied_vol(price=S * 2.0, S=S, K=K, T=T, r=0.0, option_type=OptionType.CALL)
        assert result is None
```

- [ ] **Step 2: Run, expect failures**

Run: `PYTHONPATH=. uv run --python 3.11 python -m pytest tests/test_h_batch_a.py::TestIVBisectionConvergence -v 2>&1 | tail -10`
Expected: most pass (the existing pre-checks in `implied_vol` already handle no-arb violations); `test_does_not_silently_return_boundary_when_no_convergence` may pass via existing pre-check too. The widening (`test_handles_iv_near_lower_bound`) is the main new behavior. Some may pass without code changes — that's fine, the goal is to lock in correctness.

If they all pass, the `_iv_bisection` widening + convergence check still adds defense in depth — proceed to Step 3.

- [ ] **Step 3: Update `_iv_bisection`**

Edit `core/black_scholes.py`. Find `_iv_bisection` (around line 271-285). Replace:

```python
def _iv_bisection(
    price: float, S: float, K: float, T: float, r: float,
    option_type: OptionType, tol: float,
) -> float | None:
    lo, hi = 1e-4, 20.0  # widened from [0.001, 10.0] to capture tinier and larger IVs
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
    # bisection didn't actually converge — return None instead of a misleading value.
    mid = (lo + hi) / 2.0
    final_diff = abs(bs_price(S, K, T, mid, r, option_type) - price)
    if final_diff > tol * 100.0:
        return None
    return mid
```

- [ ] **Step 4: Run tests**

Run: `PYTHONPATH=. uv run --python 3.11 python -m pytest tests/test_h_batch_a.py::TestIVBisectionConvergence -v 2>&1 | tail -10`
Expected: all PASS.

- [ ] **Step 5: Run full suite**

Run: `PYTHONPATH=. uv run --python 3.11 python -m pytest tests/ 2>&1 | tail -5`
Expected: green.

- [ ] **Step 6: Checkpoint**

```bash
git diff --stat core/black_scholes.py
```
**Do not commit.**

---

## Task 4: H12 — Month-end overflow

**Files:**
- Modify: `engine/order_engine.py:27-31`.
- Modify: `tests/test_h_batch_a.py` (append).

- [ ] **Step 1: Append failing tests**

Append to `tests/test_h_batch_a.py`:

```python
class TestNextUtcMidnight:
    """The _next_utc_midnight helper must handle month-end days without
    crashing. The original code did `now.replace(day=now.day + 1)` which
    raises ValueError for day=32 etc."""

    def test_normal_day_returns_next_day(self, monkeypatch):
        from engine import order_engine as oe
        fixed = datetime(2026, 5, 15, 12, 30, 45, tzinfo=timezone.utc)

        class FakeDatetime:
            @classmethod
            def now(cls, tz=None):
                return fixed
        monkeypatch.setattr(oe, "datetime", FakeDatetime)

        result = oe._next_utc_midnight()
        assert result == datetime(2026, 5, 16, 0, 0, 0, tzinfo=timezone.utc)

    def test_january_31_rolls_to_february(self, monkeypatch):
        from engine import order_engine as oe
        fixed = datetime(2026, 1, 31, 23, 59, 0, tzinfo=timezone.utc)

        class FakeDatetime:
            @classmethod
            def now(cls, tz=None):
                return fixed
        monkeypatch.setattr(oe, "datetime", FakeDatetime)

        # Pre-fix: would raise ValueError(day=32).
        result = oe._next_utc_midnight()
        assert result == datetime(2026, 2, 1, 0, 0, 0, tzinfo=timezone.utc)

    def test_february_28_non_leap_year_rolls_to_march(self, monkeypatch):
        from engine import order_engine as oe
        fixed = datetime(2026, 2, 28, 12, 0, 0, tzinfo=timezone.utc)

        class FakeDatetime:
            @classmethod
            def now(cls, tz=None):
                return fixed
        monkeypatch.setattr(oe, "datetime", FakeDatetime)

        result = oe._next_utc_midnight()
        assert result == datetime(2026, 3, 1, 0, 0, 0, tzinfo=timezone.utc)

    def test_february_29_leap_year_rolls_to_march(self, monkeypatch):
        from engine import order_engine as oe
        fixed = datetime(2024, 2, 29, 12, 0, 0, tzinfo=timezone.utc)  # 2024 is leap

        class FakeDatetime:
            @classmethod
            def now(cls, tz=None):
                return fixed
        monkeypatch.setattr(oe, "datetime", FakeDatetime)

        result = oe._next_utc_midnight()
        assert result == datetime(2024, 3, 1, 0, 0, 0, tzinfo=timezone.utc)

    def test_december_31_rolls_to_next_year(self, monkeypatch):
        from engine import order_engine as oe
        fixed = datetime(2026, 12, 31, 23, 0, 0, tzinfo=timezone.utc)

        class FakeDatetime:
            @classmethod
            def now(cls, tz=None):
                return fixed
        monkeypatch.setattr(oe, "datetime", FakeDatetime)

        result = oe._next_utc_midnight()
        assert result == datetime(2027, 1, 1, 0, 0, 0, tzinfo=timezone.utc)
```

- [ ] **Step 2: Run, expect failures on month-end days**

Run: `PYTHONPATH=. uv run --python 3.11 python -m pytest tests/test_h_batch_a.py::TestNextUtcMidnight -v 2>&1 | tail -10`
Expected: failures on `test_january_31_rolls_to_february`, `test_december_31_rolls_to_next_year`, and possibly others — the current code raises `ValueError(day=...)`.

- [ ] **Step 3: Fix `_next_utc_midnight`**

Edit `engine/order_engine.py`. First, ensure `timedelta` is imported. Find the existing import line (around line 1-10) — probably `from datetime import datetime, timezone`. Update to:

```python
from datetime import datetime, timedelta, timezone
```

Replace the `_next_utc_midnight` function (around line 27-31):

```python
def _next_utc_midnight() -> datetime:
    """Return the next UTC midnight after the current moment.
    Uses timedelta so month-end days (31st), year-end (Dec 31), and leap years
    all wrap correctly. The previous version used now.replace(day=now.day+1)
    which raises ValueError on day=32.
    """
    now = datetime.now(timezone.utc)
    today_midnight = datetime(now.year, now.month, now.day, tzinfo=timezone.utc)
    return today_midnight + timedelta(days=1)
```

- [ ] **Step 4: Run, expect green**

Run: `PYTHONPATH=. uv run --python 3.11 python -m pytest tests/test_h_batch_a.py::TestNextUtcMidnight -v 2>&1 | tail -10`
Expected: all 5 PASS.

- [ ] **Step 5: Run full suite**

Run: `PYTHONPATH=. uv run --python 3.11 python -m pytest tests/ 2>&1 | tail -5`
Expected: green.

- [ ] **Step 6: Checkpoint**

```bash
git diff --stat engine/order_engine.py
```
**Do not commit.**

---

## Task 5: Cascade triage

Same protocol as bugs #1–#5.

- [ ] **Step 1: Run full suite**

Run: `PYTHONPATH=. uv run --python 3.11 python -m pytest tests/ -v 2>&1 | tee /tmp/cascade_h_a.log | tail -30`
Read `/tmp/cascade_h_a.log`.

- [ ] **Step 2: Classify failures**

Buckets 1/2/3 per protocol. Most likely failures: tests that pinned funding-rate values that exceeded the new cap (fix: derive new value from spec). H2/H3/H12 are pure bug fixes — failures here would be tests that exercised the broken paths.

- [ ] **Step 3: Fix Bucket 1, log Bucket 3 to spec Findings, re-run.**

If clean (likely), append to spec:

```markdown
### Cascade triage (2026-05-03)

**Result: clean.** Suite ran <N> passed, 18 skipped, 0 failed. No pre-existing tests pinned funding values exceeding the new cap; no tests exercised K=0 / σ=1e-200 paths (would have crashed if they did); no tests asserted IV-solver-returns-junk; no tests ran on month-end days. Continues the bug #1–#5 pattern.
```

- [ ] **Step 4: Checkpoint**

```bash
git status --short
```
**Do not commit.**

---

## Task 6: Final verification

- [ ] **Step 1: Re-run full suite**

Run: `PYTHONPATH=. uv run --python 3.11 python -m pytest tests/ 2>&1 | tail -3`

- [ ] **Step 2: Print final summary**

Output to user:
- Tests added (~25).
- Cascade-triage edits, by bucket.
- Final test-suite count.
- Reminder of mainnet completion path: smarter IV inversion (Newton-Raphson with better init), funding-rate exponential cap escalation, max-loss bound on per-position lifetime funding.
- Reminder: nothing committed.

---

## Self-Review

**Spec coverage:** H1 → Task 1; H2 → Task 2; H3 → Task 3; H12 → Task 4; cascade → Task 5; final → Task 6. All four H-items mapped.

**Placeholder scan:** No "TBD" / "TODO" / "fill in details". The cascade example values are illustrative; steps explain how to derive new values from the spec.

**Type consistency:** `MIN_SIGMA` and `MIN_T` consistent across all `bs_*` functions in Task 2. `_max_funding_rate_per_hour()` defined in Task 1, used in same task. `_iv_bisection` signature unchanged in Task 3 (only body changes). `_next_utc_midnight` signature unchanged in Task 4 (return type still `datetime`).

**No-commit constraint:** All "Step N: Commit" replaced with "Step N: Checkpoint".
