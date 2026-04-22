"""Tests for core/everlasting.py — convergence, greeks, funding."""

from core.everlasting import (
    equivalent_dte,
    everlasting_greeks,
    everlasting_price,
    everlasting_price_and_greeks,
    funding_payment,
    funding_rate,
    gamma_scalping_breakeven,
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
