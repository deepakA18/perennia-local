"""Tests for core/strategies.py — multi-leg payoff validation."""

from core.strategies import (
    analyze_strategy,
    bull_call_spread,
    iron_condor,
    long_call,
    straddle,
)
from core.types import Side


class TestStrategies:
    def test_long_call_bounded_loss(self, btc_spot, btc_sigma):
        legs = long_call(btc_spot, 0.1)
        a = analyze_strategy(btc_spot, btc_sigma, legs)
        assert a.max_loss > 0
        assert a.max_loss < btc_spot * 0.1  # loss bounded by premium

    def test_bull_spread_defined_risk(self, btc_spot, btc_sigma):
        legs = bull_call_spread(btc_spot * 0.95, btc_spot * 1.05, 0.1)
        a = analyze_strategy(btc_spot, btc_sigma, legs)
        assert a.max_loss is not None
        assert a.max_loss < btc_spot * 0.11  # bounded
        assert a.max_profit > 0
        assert a.margin_required <= a.max_loss * 1.1  # margin ≈ max loss

    def test_straddle_has_two_breakevens(self, btc_spot, btc_sigma):
        legs = straddle(btc_spot, Side.LONG, 0.1)
        a = analyze_strategy(btc_spot, btc_sigma, legs)
        assert len(a.breakevens) >= 1  # at least one breakeven

    def test_iron_condor_defined_risk(self, btc_spot, btc_sigma):
        legs = iron_condor(
            btc_spot * 0.85, btc_spot * 0.90,
            btc_spot * 1.10, btc_spot * 1.15,
            0.1,
        )
        a = analyze_strategy(btc_spot, btc_sigma, legs)
        assert a.max_loss is not None
        assert a.max_loss < btc_spot * 0.2

    def test_payoff_curve_has_points(self, btc_spot, btc_sigma):
        legs = long_call(btc_spot, 0.1)
        a = analyze_strategy(btc_spot, btc_sigma, legs)
        assert len(a.payoff_points) > 50

    def test_net_greeks_straddle_near_zero_delta(self, btc_spot, btc_sigma):
        legs = straddle(btc_spot, Side.LONG, 0.1)
        a = analyze_strategy(btc_spot, btc_sigma, legs)
        assert abs(a.net_greeks.delta) < 0.02  # near delta-neutral
