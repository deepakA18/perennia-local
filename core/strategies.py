"""
Multi-leg strategy builder.

Predefined strategies + arbitrary custom legs.
For each: combined payoff curve, net greeks, max loss/profit, breakevens.
"""

from __future__ import annotations

from core.everlasting import everlasting_price, everlasting_price_and_greeks
from core.margin import compute_spread_margin
from core.types import (
    DEFAULT_FUNDING_PERIOD,
    DEFAULT_RISK_FREE_RATE,
    Greeks,
    Leg,
    OptionType,
    Side,
    StrategyAnalysis,
)


def analyze_strategy(
    S: float,
    sigma: float,
    legs: list[Leg],
    r: float = DEFAULT_RISK_FREE_RATE,
    f: float = DEFAULT_FUNDING_PERIOD,
    spot_range_pct: float = 0.30,
    n_points: int = 200,
) -> StrategyAnalysis:
    """
    Full analysis of a multi-leg strategy.

    Returns payoff curve, net greeks, max loss/profit, breakevens, margin.
    """
    if not legs:
        return StrategyAnalysis(
            legs=tuple(),
            net_greeks=Greeks.zero(),
            max_loss=0.0,
            max_profit=0.0,
            breakevens=tuple(),
            margin_required=0.0,
            payoff_points=tuple(),
        )

    # compute entry prices and net greeks
    net_greeks = Greeks.zero()
    entry_values: list[float] = []

    for leg in legs:
        price, greeks = everlasting_price_and_greeks(S, leg.strike, sigma, r, f, leg.option_type)
        entry_values.append(price)
        scaled = greeks.scaled(leg.size * leg.sign)
        net_greeks = net_greeks + scaled

    # compute payoff curve across spot range
    spot_lo = S * (1.0 - spot_range_pct)
    spot_hi = S * (1.0 + spot_range_pct)
    step = (spot_hi - spot_lo) / n_points

    payoff_points: list[tuple[float, float]] = []
    min_pnl = float("inf")
    max_pnl = float("-inf")

    for i in range(n_points + 1):
        S_test = spot_lo + i * step
        if S_test <= 0:
            continue

        portfolio_pnl = 0.0
        for j, leg in enumerate(legs):
            new_price = everlasting_price(S_test, leg.strike, sigma, r, f, leg.option_type)
            leg_pnl = (new_price - entry_values[j]) * leg.size * leg.sign
            portfolio_pnl += leg_pnl

        payoff_points.append((S_test, portfolio_pnl))
        min_pnl = min(min_pnl, portfolio_pnl)
        max_pnl = max(max_pnl, portfolio_pnl)

    # find breakevens (where P&L crosses zero)
    breakevens: list[float] = []
    for i in range(len(payoff_points) - 1):
        s1, p1 = payoff_points[i]
        s2, p2 = payoff_points[i + 1]
        if (p1 <= 0 <= p2) or (p2 <= 0 <= p1):
            # linear interpolation
            if abs(p2 - p1) > 1e-10:
                be = s1 + (s2 - s1) * (-p1) / (p2 - p1)
                breakevens.append(be)

    # margin
    margin_result = compute_spread_margin(S, sigma, legs, r, f)

    return StrategyAnalysis(
        legs=tuple(legs),
        net_greeks=net_greeks,
        max_loss=abs(min_pnl) if min_pnl < 0 else 0.0,
        max_profit=max_pnl if max_pnl > 0 else 0.0,
        breakevens=tuple(breakevens),
        margin_required=margin_result.initial_margin,
        payoff_points=tuple(payoff_points),
    )


# ── predefined strategies ──

def long_call(strike: float, size: float = 1.0) -> list[Leg]:
    return [Leg(strike=strike, option_type=OptionType.CALL, side=Side.LONG, size=size)]


def long_put(strike: float, size: float = 1.0) -> list[Leg]:
    return [Leg(strike=strike, option_type=OptionType.PUT, side=Side.LONG, size=size)]


def short_call(strike: float, size: float = 1.0) -> list[Leg]:
    return [Leg(strike=strike, option_type=OptionType.CALL, side=Side.SHORT, size=size)]


def short_put(strike: float, size: float = 1.0) -> list[Leg]:
    return [Leg(strike=strike, option_type=OptionType.PUT, side=Side.SHORT, size=size)]


def straddle(strike: float, side: Side = Side.LONG, size: float = 1.0) -> list[Leg]:
    """Long/short straddle: call + put at same strike."""
    return [
        Leg(strike=strike, option_type=OptionType.CALL, side=side, size=size),
        Leg(strike=strike, option_type=OptionType.PUT, side=side, size=size),
    ]


def strangle(
    put_strike: float, call_strike: float, side: Side = Side.LONG, size: float = 1.0,
) -> list[Leg]:
    """Long/short strangle: put at lower strike + call at higher strike."""
    return [
        Leg(strike=put_strike, option_type=OptionType.PUT, side=side, size=size),
        Leg(strike=call_strike, option_type=OptionType.CALL, side=side, size=size),
    ]


def bull_call_spread(
    low_strike: float, high_strike: float, size: float = 1.0,
) -> list[Leg]:
    """Long call at low strike + short call at high strike. Defined risk."""
    return [
        Leg(strike=low_strike, option_type=OptionType.CALL, side=Side.LONG, size=size),
        Leg(strike=high_strike, option_type=OptionType.CALL, side=Side.SHORT, size=size),
    ]


def bear_put_spread(
    high_strike: float, low_strike: float, size: float = 1.0,
) -> list[Leg]:
    """Long put at high strike + short put at low strike. Defined risk."""
    return [
        Leg(strike=high_strike, option_type=OptionType.PUT, side=Side.LONG, size=size),
        Leg(strike=low_strike, option_type=OptionType.PUT, side=Side.SHORT, size=size),
    ]


def iron_condor(
    put_low: float, put_high: float, call_low: float, call_high: float, size: float = 1.0,
) -> list[Leg]:
    """
    Short iron condor: sell inner strikes, buy outer strikes.
    Max profit = net premium. Max loss = width - premium. Defined risk.
    """
    return [
        Leg(strike=put_low, option_type=OptionType.PUT, side=Side.LONG, size=size),
        Leg(strike=put_high, option_type=OptionType.PUT, side=Side.SHORT, size=size),
        Leg(strike=call_low, option_type=OptionType.CALL, side=Side.SHORT, size=size),
        Leg(strike=call_high, option_type=OptionType.CALL, side=Side.LONG, size=size),
    ]


def butterfly(
    low: float, mid: float, high: float, option_type: OptionType = OptionType.CALL, size: float = 1.0,
) -> list[Leg]:
    """Long butterfly: buy 1 low + sell 2 mid + buy 1 high. Defined risk."""
    return [
        Leg(strike=low, option_type=option_type, side=Side.LONG, size=size),
        Leg(strike=mid, option_type=option_type, side=Side.SHORT, size=size * 2),
        Leg(strike=high, option_type=option_type, side=Side.LONG, size=size),
    ]
