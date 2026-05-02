"""Tests for core/everlasting.py — convergence, greeks, funding."""

import math

import pytest

from core.black_scholes import bs_price as _bs_price
from core.everlasting import (
    _terms,
    equivalent_dte,
    everlasting_greeks,
    everlasting_price,
    everlasting_price_and_greeks,
    funding_payment,
    funding_rate,
    gamma_scalping_breakeven,
)
from core.everlasting_reference import (
    reference_everlasting_greeks,
    reference_everlasting_price,
)
from core.types import OptionType


class TestEverlastingPricing:
    def test_atm_call_positive(self, btc_spot, btc_sigma):
        price = everlasting_price(btc_spot, btc_spot, btc_sigma, option_type=OptionType.CALL)
        assert price > 0

    def test_deep_itm_call_near_intrinsic(self):
        price = everlasting_price(100000.0, 80000.0, 0.60, option_type=OptionType.CALL)
        assert price > 19999.0  # at least intrinsic

    def test_deep_otm_call_small(self, btc_spot, btc_sigma):
        price = everlasting_price(btc_spot, btc_spot * 1.5, btc_sigma, option_type=OptionType.CALL)
        assert price < 1.0

    def test_price_and_greeks_consistency(self, btc_spot, btc_sigma):
        p1 = everlasting_price(btc_spot, btc_spot, btc_sigma)
        p2, g = everlasting_price_and_greeks(btc_spot, btc_spot, btc_sigma)
        assert abs(p1 - p2) < 1e-10

    def test_convergence_50_vs_100_terms(self, btc_spot, btc_sigma):
        p50 = everlasting_price(btc_spot, btc_spot, btc_sigma, n_terms=50)
        p100 = everlasting_price(btc_spot, btc_spot, btc_sigma, n_terms=100)
        assert abs(p50 - p100) < 1e-10  # should be identical (weights vanish)

    def test_put_call_symmetry(self, btc_spot, btc_sigma):
        """ATM call and put should be equal (r=0, S=K)."""
        c = everlasting_price(btc_spot, btc_spot, btc_sigma, option_type=OptionType.CALL)
        p = everlasting_price(btc_spot, btc_spot, btc_sigma, option_type=OptionType.PUT)
        assert abs(c - p) < 0.01


class TestEverlastingGreeks:
    def test_atm_delta_near_half(self, btc_spot, btc_sigma):
        g = everlasting_greeks(btc_spot, btc_spot, btc_sigma, option_type=OptionType.CALL)
        assert 0.45 < g.delta < 0.55

    def test_gamma_positive(self, btc_spot, btc_sigma):
        g = everlasting_greeks(btc_spot, btc_spot, btc_sigma, option_type=OptionType.CALL)
        assert g.gamma > 0

    def test_theta_negative_for_long(self, btc_spot, btc_sigma):
        g = everlasting_greeks(btc_spot, btc_spot, btc_sigma, option_type=OptionType.CALL)
        assert g.theta < 0  # time decay costs money

    def test_vega_positive(self, btc_spot, btc_sigma):
        g = everlasting_greeks(btc_spot, btc_spot, btc_sigma, option_type=OptionType.CALL)
        assert g.vega > 0


class TestFunding:
    def test_funding_positive_for_long(self, btc_spot, btc_sigma):
        price, _ = everlasting_price_and_greeks(btc_spot, btc_spot, btc_sigma, option_type=OptionType.CALL)
        payment = funding_payment(price, btc_spot, btc_spot, 1.0, OptionType.CALL, is_long=True)
        assert payment > 0  # longs pay

    def test_funding_negative_for_short(self, btc_spot, btc_sigma):
        price, _ = everlasting_price_and_greeks(btc_spot, btc_spot, btc_sigma, option_type=OptionType.CALL)
        payment = funding_payment(price, btc_spot, btc_spot, 1.0, OptionType.CALL, is_long=False)
        assert payment < 0  # shorts receive

    def test_funding_rate_equals_time_value_over_24(self, btc_spot, btc_sigma):
        price = everlasting_price(btc_spot, btc_spot, btc_sigma, option_type=OptionType.CALL)
        intrinsic = 0.0  # ATM
        rate = funding_rate(price, btc_spot, btc_spot, OptionType.CALL)
        expected = (price - intrinsic) / 24
        assert abs(rate - expected) < 1e-10

    def test_gamma_scalp_breakeven_finite(self, btc_spot, btc_sigma):
        price, greeks = everlasting_price_and_greeks(btc_spot, btc_spot, btc_sigma, option_type=OptionType.CALL)
        fr = funding_rate(price, btc_spot, btc_spot, OptionType.CALL)
        be = gamma_scalping_breakeven(greeks.gamma, btc_spot, fr)
        assert 0.0 < be < 10.0  # reasonable annualized vol


class TestEquivalentDTE:
    def test_hourly_funding(self):
        dte = equivalent_dte()  # default 1 hour
        assert 0.05 < dte < 0.15  # should be ~0.083 days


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
        """Deep ITM: above intrinsic·(1-2^-N) - 1, below S (no-arb upper bound)."""
        S, K, sigma, r, f = 10000.0, 100.0, 0.5, 0.0, 1.0 / 8760
        n = 50
        actual = everlasting_price(S, K, sigma, r, f, OptionType.CALL, n_terms=n)
        intrinsic_val = S - K
        assert actual > intrinsic_val * (1.0 - 0.5 ** n) - 1.0
        assert actual < S  # no-arb: call price ≤ S

    def test_longer_funding_period_higher_price(self):
        """Larger f ⇒ more time-value per term ⇒ higher price."""
        S, K, sigma, r = 100.0, 100.0, 0.5, 0.0
        p_hourly = everlasting_price(S, K, sigma, r, 1.0 / 8760, OptionType.CALL)
        p_daily = everlasting_price(S, K, sigma, r, 1.0 / 365, OptionType.CALL)
        assert 0.0 < p_hourly < p_daily


@pytest.mark.parametrize("opt_type", [OptionType.CALL, OptionType.PUT])
@pytest.mark.parametrize("f", [1.0 / 8760, 1.0 / 365, 1.0 / 52])
@pytest.mark.parametrize("sigma", [0.1, 0.5, 1.0, 2.0])
@pytest.mark.parametrize("k_ratio", [0.5, 0.8, 1.0, 1.2, 2.0])
@pytest.mark.parametrize("S", [10.0, 100.0, 1000.0, 100_000.0])
class TestEverlastingMatchesReference:
    """Parametrized agreement: 4 × 5 × 4 × 3 × 2 = 480 cases.

    Production and reference are independent transcriptions of the same
    formula using deliberately different code shapes. They must agree to
    float precision on every input.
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
