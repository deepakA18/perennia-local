"""Sanity tests for the reference implementation itself.

The reference impl is the oracle for tests/test_everlasting.py. It must
be proven correct against hand-derived values BEFORE it's used as an oracle.
"""

import math

from core.black_scholes import bs_greeks, bs_price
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
        S, K, sigma, r, f = 100.0, 100.0, 0.5, 0.0, 1.0 / 8760
        bs_g = bs_greeks(S, K, f, sigma, r, OptionType.CALL)
        actual = reference_everlasting_greeks(S, K, sigma, r, f, OptionType.CALL, N=1)
        assert math.isclose(actual.delta, 0.5 * bs_g.delta, abs_tol=1e-15)
        assert math.isclose(actual.gamma, 0.5 * bs_g.gamma, abs_tol=1e-15)
        assert math.isclose(actual.theta, 0.5 * bs_g.theta, abs_tol=1e-15)
        assert math.isclose(actual.vega, 0.5 * bs_g.vega, abs_tol=1e-15)
        assert math.isclose(actual.rho, 0.5 * bs_g.rho, abs_tol=1e-15)
