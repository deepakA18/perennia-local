"""Tests for core/black_scholes.py — validate against known values."""

from core.black_scholes import bs_delta, bs_gamma, bs_greeks, bs_price, bs_vega, implied_vol
from core.types import OptionType


class TestBSPricing:
    def test_atm_call_positive(self, btc_spot, btc_sigma):
        price = bs_price(btc_spot, btc_spot, 1/365, btc_sigma, 0.0, OptionType.CALL)
        assert price > 0

    def test_atm_put_positive(self, btc_spot, btc_sigma):
        price = bs_price(btc_spot, btc_spot, 1/365, btc_sigma, 0.0, OptionType.PUT)
        assert price > 0

    def test_put_call_parity(self, btc_spot, btc_sigma):
        """C - P = S - K*exp(-rT) for r=0."""
        T = 30/365
        C = bs_price(btc_spot, btc_spot, T, btc_sigma, 0.0, OptionType.CALL)
        P = bs_price(btc_spot, btc_spot, T, btc_sigma, 0.0, OptionType.PUT)
        # S - K = 0 for ATM with r=0
        assert abs(C - P) < 0.01

    def test_deep_itm_call_near_intrinsic(self):
        price = bs_price(100.0, 50.0, 0.001, 0.3, 0.0, OptionType.CALL)
        assert abs(price - 50.0) < 1.0

    def test_deep_otm_call_near_zero(self):
        price = bs_price(100.0, 200.0, 0.001, 0.3, 0.0, OptionType.CALL)
        assert price < 0.01

    def test_zero_expiry_returns_intrinsic(self):
        assert bs_price(100.0, 90.0, 0.0, 0.3, 0.0, OptionType.CALL) == 10.0
        assert bs_price(100.0, 110.0, 0.0, 0.3, 0.0, OptionType.CALL) == 0.0
        assert bs_price(100.0, 110.0, 0.0, 0.3, 0.0, OptionType.PUT) == 10.0


class TestBSGreeks:
    def test_atm_delta_near_half(self, btc_spot, btc_sigma):
        delta = bs_delta(btc_spot, btc_spot, 30/365, btc_sigma, 0.0, OptionType.CALL)
        assert 0.45 < delta < 0.60

    def test_call_delta_between_0_and_1(self, btc_spot, btc_sigma):
        delta = bs_delta(btc_spot, btc_spot * 1.1, 30/365, btc_sigma, 0.0, OptionType.CALL)
        assert 0.0 < delta < 1.0

    def test_put_delta_between_neg1_and_0(self, btc_spot, btc_sigma):
        delta = bs_delta(btc_spot, btc_spot, 30/365, btc_sigma, 0.0, OptionType.PUT)
        assert -1.0 < delta < 0.0

    def test_gamma_positive(self, btc_spot, btc_sigma):
        gamma = bs_gamma(btc_spot, btc_spot, 30/365, btc_sigma)
        assert gamma > 0

    def test_gamma_peaks_atm(self, btc_spot, btc_sigma):
        g_atm = bs_gamma(btc_spot, btc_spot, 30/365, btc_sigma)
        g_otm = bs_gamma(btc_spot, btc_spot * 1.2, 30/365, btc_sigma)
        assert g_atm > g_otm

    def test_vega_positive(self, btc_spot, btc_sigma):
        vega = bs_vega(btc_spot, btc_spot, 30/365, btc_sigma)
        assert vega > 0

    def test_greeks_single_pass_matches(self, btc_spot, btc_sigma):
        T = 30/365
        g = bs_greeks(btc_spot, btc_spot, T, btc_sigma, 0.0, OptionType.CALL)
        d = bs_delta(btc_spot, btc_spot, T, btc_sigma, 0.0, OptionType.CALL)
        assert abs(g.delta - d) < 1e-10


class TestImpliedVol:
    def test_roundtrip(self, btc_spot, btc_sigma):
        T = 30/365
        price = bs_price(btc_spot, btc_spot, T, btc_sigma, 0.0, OptionType.CALL)
        iv = implied_vol(price, btc_spot, btc_spot, T, 0.0, OptionType.CALL)
        assert iv is not None
        assert abs(iv - btc_sigma) < 0.001

    def test_returns_none_for_negative_price(self, btc_spot):
        iv = implied_vol(-1.0, btc_spot, btc_spot, 30/365)
        assert iv is None
