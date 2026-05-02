# Everlasting Option Indexing Fix Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Fix the off-by-one indexing bug in `core/everlasting.py` (loop starts at n=0 ⇒ T=0 ⇒ first weight 0.5 lands on pure intrinsic, halving every price and Greek). Build a verification harness that proves correctness by independent re-derivation.

**Architecture:** Single-file production fix in `core/everlasting.py` — extract a `_terms(f, n_terms)` iterator yielding `(weight, T)` for n=1..N, rewrite the three callers to consume it. Verification by an independent reference implementation in `core/everlasting_reference.py` that uses mutating accumulators (different code shape from production), plus hand-derived exact tests for small-N and limit cases.

**Tech Stack:** Python 3.11, pytest, `uv` for env management. Test command: `make test` (= `PYTHONPATH=. uv run --python 3.11 python -m pytest tests/ -v`).

**Spec:** [docs/superpowers/specs/2026-05-01-everlasting-indexing-fix-design.md](../specs/2026-05-01-everlasting-indexing-fix-design.md)

**No-commit constraint:** Per user instruction, this plan does **not** create git commits. Each task ends with a checkpoint that verifies state without committing. The git tree should remain dirty across tasks; final commits are deferred to the user.

---

## File Structure

| File | Action | Responsibility |
| --- | --- | --- |
| `core/everlasting_reference.py` | **Create** | Independent reference implementation of the Paradigm everlasting series. Tests-only — never imported by production. Uses mutating accumulators (`weight *= 0.5`, `T += f`) so it fails differently than production if either has a bug. |
| `tests/test_everlasting_reference.py` | **Create** | Sanity tests for the reference impl itself (hand-derived N=1, N=2 cases). Establishes the reference impl is trustworthy *before* it becomes the oracle for production tests. |
| `core/everlasting.py` | **Modify** | Extract `_terms(f, n_terms) -> Iterator[tuple[float, float]]`. Rewrite `everlasting_price`, `everlasting_greeks`, `everlasting_price_and_greeks` to consume it. Update module docstring. |
| `tests/test_everlasting.py` | **Modify** | Add `TestEverlastingHandDerivedExact`, `TestEverlastingMatchesReference`, `TestEverlastingProperties`. Update existing assertions only after reference-impl-derived values prove the correct answer. |
| `docs/superpowers/specs/2026-05-01-everlasting-indexing-fix-design.md` | **Modify** | Append to the `Findings` section during cascade triage and same-pattern audit. |

Cascade-triage may also touch `tests/test_*.py` for downstream callers (margin, options-book, hedge-engine). These files are not pre-listed because we don't know which will fail until we run the suite.

---

## Task 1: Build the reference implementation

**Files:**
- Create: `core/everlasting_reference.py`
- Create: `tests/test_everlasting_reference.py`

The reference impl is the oracle for every later test. It must be obviously correct *before* we trust it. Direct transcription of the Paradigm formula using a different code shape (mutating accumulators) than production. Hand-derived small-N tests prove it.

- [ ] **Step 1: Write failing reference-impl test for N=1**

Create `tests/test_everlasting_reference.py`:

```python
"""Sanity tests for the reference implementation itself.

The reference impl is the oracle for tests/test_everlasting.py. It must
be proven correct against hand-derived values BEFORE it's used as an oracle.
"""

import math

import pytest

from core.black_scholes import bs_price
from core.everlasting_reference import (
    reference_everlasting_greeks,
    reference_everlasting_price,
)
from core.types import OptionType


class TestReferencePrice:
    def test_n1_term_exact(self):
        """N=1: result must equal exactly 0.5 * BS(T=f)."""
        S, K, sigma, r, f = 100.0, 100.0, 0.5, 0.0, 1.0 / 8760
        expected = 0.5 * bs_price(S, K, f, sigma, r, OptionType.CALL)
        actual = reference_everlasting_price(S, K, sigma, r, f, OptionType.CALL, N=1)
        assert math.isclose(actual, expected, rel_tol=0.0, abs_tol=1e-15)

    def test_n2_terms_exact(self):
        """N=2: result must equal exactly 0.5*BS(f) + 0.25*BS(2f)."""
        S, K, sigma, r, f = 100.0, 100.0, 0.5, 0.0, 1.0 / 8760
        expected = (
            0.5 * bs_price(S, K, f, sigma, r, OptionType.CALL)
            + 0.25 * bs_price(S, K, 2 * f, sigma, r, OptionType.CALL)
        )
        actual = reference_everlasting_price(S, K, sigma, r, f, OptionType.CALL, N=2)
        assert math.isclose(actual, expected, rel_tol=0.0, abs_tol=1e-15)

    def test_n3_terms_exact(self):
        S, K, sigma, r, f = 100.0, 100.0, 0.5, 0.0, 1.0 / 8760
        expected = (
            0.5 * bs_price(S, K, f, sigma, r, OptionType.CALL)
            + 0.25 * bs_price(S, K, 2 * f, sigma, r, OptionType.CALL)
            + 0.125 * bs_price(S, K, 3 * f, sigma, r, OptionType.CALL)
        )
        actual = reference_everlasting_price(S, K, sigma, r, f, OptionType.CALL, N=3)
        assert math.isclose(actual, expected, rel_tol=0.0, abs_tol=1e-15)


class TestReferenceGreeks:
    def test_n1_greeks_exact(self):
        """N=1: Greeks must equal 0.5 * bs_greeks(T=f)."""
        from core.black_scholes import bs_greeks

        S, K, sigma, r, f = 100.0, 100.0, 0.5, 0.0, 1.0 / 8760
        bs_g = bs_greeks(S, K, f, sigma, r, OptionType.CALL)
        actual = reference_everlasting_greeks(S, K, sigma, r, f, OptionType.CALL, N=1)
        assert math.isclose(actual.delta, 0.5 * bs_g.delta, abs_tol=1e-15)
        assert math.isclose(actual.gamma, 0.5 * bs_g.gamma, abs_tol=1e-15)
        assert math.isclose(actual.theta, 0.5 * bs_g.theta, abs_tol=1e-15)
        assert math.isclose(actual.vega, 0.5 * bs_g.vega, abs_tol=1e-15)
        assert math.isclose(actual.rho, 0.5 * bs_g.rho, abs_tol=1e-15)
```

- [ ] **Step 2: Run test to verify it fails**

Run: `PYTHONPATH=. uv run --python 3.11 python -m pytest tests/test_everlasting_reference.py -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'core.everlasting_reference'`

- [ ] **Step 3: Write the reference implementation**

Create `core/everlasting_reference.py`:

```python
"""Reference implementation of the Paradigm everlasting-options series.

DO NOT IMPORT FROM PRODUCTION CODE. This module exists only to serve as an
independent oracle for tests against core/everlasting.py.

Direct transcription of:
    P_∞ = Σ_{n=1}^{∞} (1/2)^n · BS(S, K, σ, r, T = n·f)

Uses mutating accumulators (`weight *= 0.5`, `T += f`) — a deliberately
different code shape from production's (`weight = 0.5**n`, `T = n*f`). If
either has an off-by-one or compounding-vs-direct error, the two impls will
disagree.
"""

from __future__ import annotations

from core.black_scholes import bs_greeks, bs_price
from core.types import Greeks, OptionType


def reference_everlasting_price(
    S: float,
    K: float,
    sigma: float,
    r: float,
    f: float,
    option_type: OptionType,
    N: int = 200,
) -> float:
    total = 0.0
    weight = 0.5
    T = f
    for _ in range(N):
        total += weight * bs_price(S, K, T, sigma, r, option_type)
        weight *= 0.5
        T += f
    return total


def reference_everlasting_greeks(
    S: float,
    K: float,
    sigma: float,
    r: float,
    f: float,
    option_type: OptionType,
    N: int = 200,
) -> Greeks:
    delta = gamma = theta = vega = rho = 0.0
    weight = 0.5
    T = f
    for _ in range(N):
        g = bs_greeks(S, K, T, sigma, r, option_type)
        delta += weight * g.delta
        gamma += weight * g.gamma
        theta += weight * g.theta
        vega += weight * g.vega
        rho += weight * g.rho
        weight *= 0.5
        T += f
    return Greeks(delta=delta, gamma=gamma, theta=theta, vega=vega, rho=rho)
```

- [ ] **Step 4: Run reference-impl tests to verify they pass**

Run: `PYTHONPATH=. uv run --python 3.11 python -m pytest tests/test_everlasting_reference.py -v`
Expected: PASS — all reference-impl tests green.

- [ ] **Step 5: Verify production tests are still green (we haven't touched production)**

Run: `PYTHONPATH=. uv run --python 3.11 python -m pytest tests/test_everlasting.py -v`
Expected: PASS — same as before; we have not modified production.

- [ ] **Step 6: Checkpoint**

```bash
git status
git diff --stat
```
Expected: two new untracked files (`core/everlasting_reference.py`, `tests/test_everlasting_reference.py`), no modifications. **Do not commit** — proceed to Task 2.

---

## Task 2: Write failing tests against production

**Files:**
- Modify: `tests/test_everlasting.py`

These tests assert the *correct* behavior. They will fail against the buggy production code (that's the point — they prove the bug exists, and they prove the fix works in Task 3).

- [ ] **Step 1: Add `TestEverlastingHandDerivedExact` class to `tests/test_everlasting.py`**

Append to `tests/test_everlasting.py` (after existing classes):

```python
import math

from core.black_scholes import bs_price as _bs_price
from core.everlasting import _terms  # private helper (will be added in Task 3)


class TestEverlastingHandDerivedExact:
    """Exact-equality tests against hand-derived sums. No tolerance hand-waving."""

    def test_n1_term_exact(self):
        """N=1: must equal 0.5 * BS(T=f) exactly (no T=0 intrinsic term)."""
        S, K, sigma, r, f = 100.0, 100.0, 0.5, 0.0, 1.0 / 8760
        expected = 0.5 * _bs_price(S, K, f, sigma, r, OptionType.CALL)
        actual = everlasting_price(S, K, sigma, r, f, OptionType.CALL, n_terms=1)
        assert math.isclose(actual, expected, abs_tol=1e-12)

    def test_n2_terms_exact(self):
        S, K, sigma, r, f = 100.0, 100.0, 0.5, 0.0, 1.0 / 8760
        expected = (
            0.5 * _bs_price(S, K, f, sigma, r, OptionType.CALL)
            + 0.25 * _bs_price(S, K, 2 * f, sigma, r, OptionType.CALL)
        )
        actual = everlasting_price(S, K, sigma, r, f, OptionType.CALL, n_terms=2)
        assert math.isclose(actual, expected, abs_tol=1e-12)

    def test_n3_terms_exact(self):
        S, K, sigma, r, f = 100.0, 100.0, 0.5, 0.0, 1.0 / 8760
        expected = (
            0.5 * _bs_price(S, K, f, sigma, r, OptionType.CALL)
            + 0.25 * _bs_price(S, K, 2 * f, sigma, r, OptionType.CALL)
            + 0.125 * _bs_price(S, K, 3 * f, sigma, r, OptionType.CALL)
        )
        actual = everlasting_price(S, K, sigma, r, f, OptionType.CALL, n_terms=3)
        assert math.isclose(actual, expected, abs_tol=1e-12)

    def test_sigma_zero_with_zero_rate(self):
        """σ=0, r=0: bs_price returns max(S-K, 0) for any T. Sum = intrinsic·(1-0.5^N)."""
        S, K, r, f = 100.0, 90.0, 0.0, 1.0 / 8760
        sigma = 0.0
        n = 50
        intrinsic_val = max(S - K, 0.0)  # = 10.0
        expected = intrinsic_val * (1.0 - 0.5 ** n)
        actual = everlasting_price(S, K, sigma, r, f, OptionType.CALL, n_terms=n)
        assert math.isclose(actual, expected, abs_tol=1e-12)

    def test_deep_otm_call_negligible(self):
        """Deep OTM: every BS term is exponentially tiny — total < 1e-6."""
        S, K, sigma, r, f = 100.0, 10000.0, 0.5, 0.0, 1.0 / 8760
        actual = everlasting_price(S, K, sigma, r, f, OptionType.CALL, n_terms=50)
        assert actual < 1e-6
        assert actual >= 0.0

    def test_deep_itm_call_bounded(self):
        """Deep ITM: above intrinsic·(1-2^-N), below S (no-arb upper bound)."""
        S, K, sigma, r, f = 10000.0, 100.0, 0.5, 0.0, 1.0 / 8760
        n = 50
        actual = everlasting_price(S, K, sigma, r, f, OptionType.CALL, n_terms=n)
        intrinsic_val = S - K
        # lower bound: at least intrinsic·(1 - 0.5^N), allow tiny float slack
        assert actual > intrinsic_val * (1.0 - 0.5 ** n) - 1.0
        assert actual < S  # no-arb: call price ≤ S

    def test_longer_funding_period_higher_price(self):
        """Larger f ⇒ more time-value per term ⇒ higher price."""
        S, K, sigma, r = 100.0, 100.0, 0.5, 0.0
        p_hourly = everlasting_price(S, K, sigma, r, 1.0 / 8760, OptionType.CALL)
        p_daily = everlasting_price(S, K, sigma, r, 1.0 / 365, OptionType.CALL)
        assert 0.0 < p_hourly < p_daily
```

- [ ] **Step 2: Add `TestEverlastingMatchesReference` (parametrized agreement with reference impl)**

Append to `tests/test_everlasting.py`:

```python
from core.everlasting_reference import (
    reference_everlasting_greeks,
    reference_everlasting_price,
)


@pytest.mark.parametrize("opt_type", [OptionType.CALL, OptionType.PUT])
@pytest.mark.parametrize("f", [1.0 / 8760, 1.0 / 365, 1.0 / 52])
@pytest.mark.parametrize("sigma", [0.1, 0.5, 1.0, 2.0])
@pytest.mark.parametrize("k_ratio", [0.5, 0.8, 1.0, 1.2, 2.0])
@pytest.mark.parametrize("S", [10.0, 100.0, 1000.0, 100_000.0])
class TestEverlastingMatchesReference:
    """Parametrized agreement: 4 × 5 × 4 × 3 × 2 = 480 cases.

    Production and reference are independent transcriptions of the same formula
    using deliberately different code shapes. They must agree to float precision
    on every input.
    """

    def test_price_matches(self, S, k_ratio, sigma, f, opt_type):
        K = S * k_ratio
        r = 0.0
        actual = everlasting_price(S, K, sigma, r, f, opt_type, n_terms=50)
        expected = reference_everlasting_price(S, K, sigma, r, f, opt_type, N=50)
        assert math.isclose(actual, expected, rel_tol=1e-10, abs_tol=1e-12)

    def test_greeks_match(self, S, k_ratio, sigma, f, opt_type):
        K = S * k_ratio
        r = 0.0
        actual = everlasting_greeks(S, K, sigma, r, f, opt_type, n_terms=50)
        expected = reference_everlasting_greeks(S, K, sigma, r, f, opt_type, N=50)
        assert math.isclose(actual.delta, expected.delta, rel_tol=1e-10, abs_tol=1e-12)
        assert math.isclose(actual.gamma, expected.gamma, rel_tol=1e-10, abs_tol=1e-12)
        assert math.isclose(actual.theta, expected.theta, rel_tol=1e-10, abs_tol=1e-12)
        assert math.isclose(actual.vega, expected.vega, rel_tol=1e-10, abs_tol=1e-12)
        assert math.isclose(actual.rho, expected.rho, rel_tol=1e-10, abs_tol=1e-12)
```

Note: `pytest` does not need any extra fixtures — `pytest` is already imported at the top of the existing test file. If not, add `import pytest` at the top.

- [ ] **Step 3: Add `TestEverlastingProperties`**

Append to `tests/test_everlasting.py`:

```python
class TestEverlastingProperties:
    def test_put_call_parity(self):
        """C - P = S - K · Σ_{n=1}^N (1/2)^n · exp(-r·n·f). r=0 ⇒ C-P = S - K(1 - 2^-N)."""
        S, K, sigma, r, f = 100.0, 100.0, 0.5, 0.0, 1.0 / 8760
        n = 50
        c = everlasting_price(S, K, sigma, r, f, OptionType.CALL, n_terms=n)
        p = everlasting_price(S, K, sigma, r, f, OptionType.PUT, n_terms=n)
        # r=0 ⇒ exp(-r·n·f) = 1 for all n; weights sum to (1 - 0.5^N)
        expected_diff = S - K * (1.0 - 0.5 ** n)
        assert math.isclose(c - p, expected_diff, abs_tol=1e-9)

    def test_price_monotonic_in_sigma(self):
        S, K, r, f = 100.0, 100.0, 0.0, 1.0 / 8760
        prices = [
            everlasting_price(S, K, sig, r, f, OptionType.CALL)
            for sig in [0.1, 0.3, 0.6, 0.9, 1.5]
        ]
        for a, b in zip(prices, prices[1:]):
            assert a < b

    def test_call_price_increases_in_spot(self):
        K, sigma, r, f = 100.0, 0.5, 0.0, 1.0 / 8760
        prices = [
            everlasting_price(S, K, sigma, r, f, OptionType.CALL)
            for S in [50.0, 80.0, 100.0, 120.0, 150.0]
        ]
        for a, b in zip(prices, prices[1:]):
            assert a < b

    def test_atm_delta_in_band(self):
        """ATM everlasting call delta should be near 0.5 (between 0.4 and 0.6)."""
        S, K, sigma, r, f = 100.0, 100.0, 0.5, 0.0, 1.0 / 8760
        g = everlasting_greeks(S, K, sigma, r, f, OptionType.CALL)
        assert 0.4 < g.delta < 0.6

    def test_equivalent_dte_consistency(self):
        """E[T] = Σ n·(1/2)^n·f → 2f as N→∞. Check against production iterator."""
        f = 1.0 / 8760
        n_terms = 50
        # production iterator yields (weight, T) for n=1..N
        e_t = sum(w * T for w, T in _terms(f, n_terms))
        assert math.isclose(e_t, 2.0 * f, abs_tol=1e-9)

    def test_single_pass_matches_two_pass(self):
        S, K, sigma, r, f = 100.0, 100.0, 0.5, 0.0, 1.0 / 8760
        p1 = everlasting_price(S, K, sigma, r, f, OptionType.CALL)
        g1 = everlasting_greeks(S, K, sigma, r, f, OptionType.CALL)
        p2, g2 = everlasting_price_and_greeks(S, K, sigma, r, f, OptionType.CALL)
        assert math.isclose(p1, p2, abs_tol=1e-15)
        assert math.isclose(g1.delta, g2.delta, abs_tol=1e-15)
        assert math.isclose(g1.gamma, g2.gamma, abs_tol=1e-15)
        assert math.isclose(g1.theta, g2.theta, abs_tol=1e-15)
        assert math.isclose(g1.vega, g2.vega, abs_tol=1e-15)
        assert math.isclose(g1.rho, g2.rho, abs_tol=1e-15)
```

- [ ] **Step 4: Run new tests — confirm they FAIL on buggy production**

Run: `PYTHONPATH=. uv run --python 3.11 python -m pytest tests/test_everlasting.py::TestEverlastingHandDerivedExact tests/test_everlasting.py::TestEverlastingMatchesReference tests/test_everlasting.py::TestEverlastingProperties -v 2>&1 | tail -50`

Expected: at minimum, **`TestEverlastingHandDerivedExact::test_n1_term_exact` FAILS** because:
- Buggy production: `n_terms=1` ⇒ loop runs once with `n=0` ⇒ `T=0` ⇒ pure intrinsic ⇒ `0.5 * max(S-K, 0)` = 0 (ATM).
- Expected: `0.5 * BS(T=f) > 0`.

Also expected to fail: most `TestEverlastingMatchesReference` cases (price will be ~half), `test_put_call_parity` (off by ~half), and likely the `_terms` import will fail (we haven't added the helper yet — `ImportError`).

If you get an `ImportError` on `from core.everlasting import _terms`, that confirms Task 3 is needed. Don't try to "fix" by removing the import — this is the intended red state.

- [ ] **Step 5: Checkpoint**

```bash
git status
git diff --stat
```
Expected: `tests/test_everlasting.py` modified. New tests are red. **Do not commit** — proceed to Task 3.

---

## Task 3: Fix production

**Files:**
- Modify: `core/everlasting.py`

Extract the `_terms` iterator and rewrite the three callers. Update the module docstring. After this, all tests from Task 2 should pass.

- [ ] **Step 1: Replace `core/everlasting.py` content**

Open `core/everlasting.py` and replace the file with:

```python
"""
Everlasting Options pricing engine.

Implements Paradigm's funding-rate model adapted for Pacifica's CLOB:
  V_everlasting = Σ_{n=1}^{N} (1/2)^n · V_BS(S, K, σ, r, T = n·f)

Where f = funding period (1 hour = 1/8760 years on Pacifica).

Funding payment per period: (mark - payoff) / periods_per_day
  - mark: TWAP of everlasting option mark price
  - payoff: intrinsic value at oracle spot
  - Longs pay shorts (always positive for rational pricing)

Greeks are weighted sums of BS greeks with the same geometric weights.
"""

from __future__ import annotations

import math
from collections.abc import Iterator

from core.black_scholes import (
    bs_greeks,
    bs_price,
    intrinsic,
)
from core.types import (
    DEFAULT_FUNDING_PERIOD,
    DEFAULT_N_TERMS,
    DEFAULT_RISK_FREE_RATE,
    FUNDING_PERIODS_PER_DAY,
    Greeks,
    OptionType,
)


def _terms(f: float, n_terms: int) -> Iterator[tuple[float, float]]:
    """
    Yield (weight, T) pairs for the Paradigm everlasting series:
        P_∞ = Σ_{n=1}^{N} (1/2)^n · BS(T = n·f)
    n iterates 1..n_terms. T is always strictly positive — the buggy
    `T=0 ⇒ intrinsic-only` term is structurally absent from this series.
    """
    for n in range(1, n_terms + 1):
        yield 0.5 ** n, n * f


def everlasting_price(
    S: float,
    K: float,
    sigma: float,
    r: float = DEFAULT_RISK_FREE_RATE,
    f: float = DEFAULT_FUNDING_PERIOD,
    option_type: OptionType = OptionType.CALL,
    n_terms: int = DEFAULT_N_TERMS,
) -> float:
    """
    Fair value of an everlasting option.

    The geometric series converges fast — 50 terms is more than sufficient
    for hourly funding. Weight at n=50 is (1/2)^50 ≈ 8.9e-16.
    """
    return sum(
        w * bs_price(S, K, T, sigma, r, option_type)
        for w, T in _terms(f, n_terms)
    )


def everlasting_greeks(
    S: float,
    K: float,
    sigma: float,
    r: float = DEFAULT_RISK_FREE_RATE,
    f: float = DEFAULT_FUNDING_PERIOD,
    option_type: OptionType = OptionType.CALL,
    n_terms: int = DEFAULT_N_TERMS,
) -> Greeks:
    """
    Greeks of an everlasting option as weighted sums of BS greeks.

    Γ_everlasting = Σ_{n=1}^{N} (1/2)^n · Γ_BS(T = n·f)

    Key property: gamma is approximately constant over time
    (no expiry → no gamma acceleration → no pin risk).
    """
    delta = gamma = theta = vega = rho = 0.0
    for w, T in _terms(f, n_terms):
        g = bs_greeks(S, K, T, sigma, r, option_type)
        delta += w * g.delta
        gamma += w * g.gamma
        theta += w * g.theta
        vega += w * g.vega
        rho += w * g.rho
    return Greeks(delta=delta, gamma=gamma, theta=theta, vega=vega, rho=rho)


def funding_rate(
    mark: float,
    S: float,
    K: float,
    option_type: OptionType = OptionType.CALL,
) -> float:
    """
    Hourly funding rate for an everlasting option.

    funding = (mark - payoff) / periods_per_day

    Where payoff = intrinsic value, mark = TWAP of option price.
    Positive → longs pay shorts (normal regime: mark > intrinsic).
    """
    payoff = intrinsic(S, K, option_type)
    return (mark - payoff) / FUNDING_PERIODS_PER_DAY


def funding_payment(
    mark: float,
    S: float,
    K: float,
    size: float,
    option_type: OptionType = OptionType.CALL,
    is_long: bool = True,
) -> float:
    """
    Actual funding payment for a position.

    Returns:
      Positive = user pays (long in normal regime)
      Negative = user receives (short in normal regime)
    """
    rate = funding_rate(mark, S, K, option_type)
    payment = rate * abs(size)
    return payment if is_long else -payment


def everlasting_price_and_greeks(
    S: float,
    K: float,
    sigma: float,
    r: float = DEFAULT_RISK_FREE_RATE,
    f: float = DEFAULT_FUNDING_PERIOD,
    option_type: OptionType = OptionType.CALL,
    n_terms: int = DEFAULT_N_TERMS,
) -> tuple[float, Greeks]:
    """
    Compute price and greeks in a single pass (shared term iteration).
    Use this when you need both — avoids redundant iteration.
    """
    price = 0.0
    delta = gamma = theta = vega = rho = 0.0

    for w, T in _terms(f, n_terms):
        price += w * bs_price(S, K, T, sigma, r, option_type)
        g = bs_greeks(S, K, T, sigma, r, option_type)
        delta += w * g.delta
        gamma += w * g.gamma
        theta += w * g.theta
        vega += w * g.vega
        rho += w * g.rho

    return price, Greeks(delta=delta, gamma=gamma, theta=theta, vega=vega, rho=rho)


def equivalent_dte(f: float = DEFAULT_FUNDING_PERIOD) -> float:
    """
    Approximate DTE of the everlasting option in days.

    Heuristic: everlasting with funding period f behaves roughly like
    a European option with T ≈ 2f (Everstrike/Paradigm approximation).
    Derivation: E[T] = Σ_{n=1}^∞ n·(1/2)^n · f = 2f.

    For Pacifica (f = 1 hour): equivalent_dte ≈ 0.083 days ≈ 2 hours.
    """
    return 2.0 * f * 365.0


def gamma_scalping_breakeven(
    gamma: float,
    S: float,
    funding_per_hour: float,
) -> float:
    """
    Realized vol needed for gamma scalping P&L to cover funding costs.

    Gamma P&L per hour: ½ · Γ · σ²_realized · S² · dt
    Funding cost per hour: funding_per_hour

    Break-even σ_realized = sqrt(2 · funding / (Γ · S² · dt))
    where dt = 1/8760 (one hour in years).

    Returns annualized break-even vol.
    """
    if gamma <= 0.0 or S <= 0.0:
        return float("inf")

    dt = 1.0 / 8760.0
    sigma_sq = (2.0 * abs(funding_per_hour)) / (gamma * S * S * dt)

    if sigma_sq < 0:
        return 0.0
    return math.sqrt(sigma_sq)
```

- [ ] **Step 2: Run new test classes — confirm GREEN**

Run: `PYTHONPATH=. uv run --python 3.11 python -m pytest tests/test_everlasting.py::TestEverlastingHandDerivedExact tests/test_everlasting.py::TestEverlastingProperties tests/test_everlasting.py::TestEverlastingMatchesReference -v 2>&1 | tail -30`

Expected: all tests in those three classes PASS. The 480 parametrized agreement tests should all pass (this is the "math is correct" signal).

If any reference-agreement test fails: do not edit the test. Either production or the reference impl is wrong. Investigate by running with `--tb=long` and comparing the disagreement on a single case. The most likely failure modes are:
- A typo in the production rewrite (e.g., reusing `n_terms` after it's shadowed).
- A weight/T mismatch (e.g., `range(1, n_terms)` instead of `range(1, n_terms + 1)`).

- [ ] **Step 3: Run the existing `tests/test_everlasting.py` test classes**

Run: `PYTHONPATH=. uv run --python 3.11 python -m pytest tests/test_everlasting.py -v 2>&1 | tail -50`

Expected outcome — most pre-existing tests should still pass (their assertions are shape-based, not value-based: `price > 0`, `delta < 0.55`, etc.). Note any pre-existing tests that now fail; you'll handle them in Task 4 cascade triage.

- [ ] **Step 4: Checkpoint**

```bash
git status
git diff --stat core/everlasting.py
```
Expected: `core/everlasting.py` modified, ~3 new untracked files (reference impl + its tests, modified test file). **Do not commit** — proceed to Task 4.

---

## Task 4: Cascade triage

**Files:**
- Modify (as needed): any test file that now fails, especially in `tests/test_*.py` for callers of `everlasting_*` functions (margin, options-book, hedge-engine).
- Modify: `docs/superpowers/specs/2026-05-01-everlasting-indexing-fix-design.md` (append to Findings).

Run the full suite, classify each failure, fix Bucket 1 with reference-impl-derived numbers, log Bucket 3 findings.

- [ ] **Step 1: Run full test suite, capture output**

Run: `PYTHONPATH=. uv run --python 3.11 python -m pytest tests/ -v 2>&1 | tee /tmp/cascade.log | tail -80`

Read `/tmp/cascade.log` end-to-end. Make a list of every FAILED test with file:line and assertion.

- [ ] **Step 2: Classify each failure**

For each failure, write a one-line classification:
- **Bucket 1**: test asserted a specific numeric value derived from the buggy formula. The new correct value comes from the reference impl. Fix by replacing the expected number.
- **Bucket 2**: test asserted a property that should hold both before and after. If it fails now, something else is wrong — investigate, do not blindly update.
- **Bucket 3**: test surfaced a real downstream bug previously masked by the half-sized output. Do **not** fix the downstream bug; log it as a finding and minimally adjust the test with an inline comment.

- [ ] **Step 3: Fix Bucket 1 failures**

For each Bucket 1 failure: compute the correct expected value by calling the **reference impl** with the same inputs as the test, and substitute that number (with a tolerance like `abs_tol=1e-9` or `rel_tol=1e-6`). Critically: do NOT just run production and copy whatever it prints — that would test the code against itself.

Example pattern (illustrative; actual failures may differ):

```python
# OLD (buggy expected value):
# assert math.isclose(margin_result.initial_margin, 47.32, abs_tol=0.01)

# NEW: derive expected value via reference impl
from core.everlasting_reference import reference_everlasting_price
expected_premium = reference_everlasting_price(S, K, sigma, r, f, option_type, N=50)
expected_margin = expected_premium * abs(size)  # for long; SPAN logic for short
assert math.isclose(margin_result.initial_margin, expected_margin, rel_tol=1e-6)
```

If the test was checking *shape* not *value* (e.g., `margin > 0`), keep the shape check; don't introduce numeric coupling.

- [ ] **Step 4: Investigate Bucket 2 failures**

If any Bucket 2 failures surface, stop and read both the test and the production it exercises carefully. Either the property genuinely no longer holds (in which case log a finding and adjust the test minimally — a Bucket 3 in disguise), or a production bug was introduced in Task 3 (in which case fix it).

- [ ] **Step 5: Log Bucket 3 findings to spec**

For each Bucket 3 failure, append an entry to the `Findings` section of `docs/superpowers/specs/2026-05-01-everlasting-indexing-fix-design.md`:

```markdown
### F1 — [short description]
- **File:** `path/to/file.py:line`
- **Surfaced by:** `tests/test_x.py::test_y`
- **Description:** [What the test now reveals about real downstream behavior — not the test's old assertion.]
- **Action taken in this spec:** Adjusted test minimally with comment `# TODO bug-queue: <description>`.
- **Recommended next:** New brainstorm + spec for [bug area].
```

Adjust the test minimally to match the new (correct) production output, and add an inline comment in the test:

```python
# TODO bug-queue: <one-line description of the downstream bug>
# (Was masked by half-sized everlasting prices; surfaced after critical-#1 fix.)
```

- [ ] **Step 6: Re-run full test suite — confirm all GREEN**

Run: `PYTHONPATH=. uv run --python 3.11 python -m pytest tests/ -v 2>&1 | tail -20`

Expected: **all tests pass**. If anything is still red, return to Step 2.

- [ ] **Step 7: Checkpoint**

```bash
git status
git diff --stat
```
Expected: `core/everlasting.py` and `tests/test_everlasting.py` modified, possibly other test files modified, possibly the spec file modified, `core/everlasting_reference.py` and `tests/test_everlasting_reference.py` untracked. **Do not commit** — proceed to Task 5.

---

## Task 5: Same-pattern audit

**Files:**
- Modify: `docs/superpowers/specs/2026-05-01-everlasting-indexing-fix-design.md` (append to Findings).

10-minute survey for the same anti-pattern (loop indexed from 0 where `n` is a time/period coordinate). We classify findings; we **do not fix** anything in this task — each finding becomes a future brainstorm.

- [ ] **Step 1: Run greps**

Run each command and save the output for inspection:

```bash
grep -nR "for n in range(" core/ engine/ --include="*.py"
grep -nR "range(n_terms\|range(n_periods\|range(N)" core/ engine/ --include="*.py"
grep -nR "0\.5 \*\* n\|\*\* (n + 1)" core/ engine/ --include="*.py"
```

- [ ] **Step 2: Manually inspect each hit**

For each match, classify:
- **Clean**: loop variable is an array index, accumulator counter, or otherwise unrelated to a time/period coordinate. Note as clean and move on.
- **Same bug**: loop variable multiplies a time-like quantity (`f`, `dt`, `T`, `period`) and starts at 0 where it should start at 1. **Do not fix.** Log to Findings.
- **Needs review**: math you can't verify by inspection in under 60 seconds. Log to Findings as "needs review".

- [ ] **Step 3: Visual scan of high-suspicion files**

Open and skim the following files for any other geometric-series or summation pattern that might have the same indexing failure mode:
- `core/vol_surface.py` (curve-fitting, EWMA accumulation)
- `engine/funding_engine.py` (TWAP windowing, accrual loops)
- `core/strategies.py` (multi-leg accumulators)

For each file, scan for `range(`, `sum(` over a sequence, or any `*= 0.5` / `+= dt` style accumulator. Apply the same classification.

- [ ] **Step 4: Append audit results to spec Findings section**

Append a subsection:

```markdown
### Same-pattern audit (2026-05-01)

| File:line | Pattern | Verdict |
| --- | --- | --- |
| `core/foo.py:42` | `for n in range(N): T = n * dt` | clean / same bug / needs review |
| ... | ... | ... |

**Summary:** [N clean, M needs-review, K same-bug]. Same-bug entries become individual bug-queue items.
```

If no findings: write a one-line "Same-pattern audit clean — no candidates flagged."

If more than ~5 candidates need real verification: write "Extensive surface, needs dedicated audit" and stop (this becomes a future brainstorm of its own).

- [ ] **Step 5: Final checkpoint**

```bash
git status
git diff --stat
```
Expected: production fix, test additions, spec Findings populated. **Do not commit** — Task 6 is the final state report; commits are deferred to the user.

---

## Task 6: Final verification report

**Files:**
- None modified in this task.

End-to-end sanity check before handoff.

- [ ] **Step 1: Re-run the full test suite cleanly**

Run: `PYTHONPATH=. uv run --python 3.11 python -m pytest tests/ -v 2>&1 | tail -10`

Expected: all green, including the 480 parametrized agreement cases.

- [ ] **Step 2: Sanity-check the magnitude of the fix**

Run a quick script in the repl/python:

```bash
PYTHONPATH=. uv run --python 3.11 python -c "
from core.everlasting import everlasting_price
from core.types import OptionType
# ATM BTC call, 60% vol, hourly funding
p = everlasting_price(97000.0, 97000.0, 0.62, 0.0, 1.0/8760, OptionType.CALL, n_terms=50)
print(f'ATM BTC call price (post-fix): \${p:.4f}')
"
```

Sanity: this should be roughly 2× the value the buggy code would produce (which is the expected magnitude of the fix). Eyeball that it's in a believable range for a BTC ATM call (should be small in absolute dollars — ~ $1–$30 depending on σ — because it's a 1-hour-equivalent option, not a long-dated one).

- [ ] **Step 3: Print final summary**

Output to the user (manually, in the chat — not a file):
- Number of new tests added.
- Number of cascade-triage edits, by bucket.
- Number of Findings logged.
- Final test-suite status (X passed, Y skipped).
- Reminder: nothing committed; user must commit when ready.

---

## Self-Review

**Spec coverage:** Each spec section maps to a task —
- Solution / Production change → Task 3.
- Verification harness A (hand-derived) → Task 2 (`TestEverlastingHandDerivedExact`).
- Verification harness B (reference impl) → Task 1 (impl) + Task 2 (`TestEverlastingMatchesReference`).
- Property tests → Task 2 (`TestEverlastingProperties`).
- Cascade triage protocol → Task 4.
- Same-pattern audit → Task 5.
- `equivalent_dte` consistency → Task 2 (`test_equivalent_dte_consistency`).
- Findings section → Tasks 4 and 5.
- Deferred follow-ups → noted in spec, not in plan (correct: out of scope).

**Placeholder scan:** No "TBD" / "TODO" / "fill in" placeholders. Bucket 3 inline comments use `TODO bug-queue:` as a *real* tracking marker, not a placeholder. Cascade-triage example code is illustrative (the code changes depend on actual test failures), and the steps explain how to derive the new values from the reference impl — that's not a placeholder, it's an instruction.

**Type consistency:** `_terms(f, n_terms)` returns `Iterator[tuple[float, float]]` in Task 1 spec text and Task 3 implementation — match. `Greeks` dataclass shape (`delta`, `gamma`, `theta`, `vega`, `rho`) consistent across reference impl, production rewrite, and tests. `OptionType` consistently `OptionType.CALL` / `OptionType.PUT` (no string variants).

**No-commit constraint:** All "Step N: Commit" patterns from the skill template have been replaced with "Step N: Checkpoint" verifying state without committing. Final-state ownership is the user's.
