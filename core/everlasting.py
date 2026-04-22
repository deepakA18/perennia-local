"""
Everlasting Options pricing engine.

Implements Paradigm's funding-rate model adapted for Pacifica's CLOB:
  V_everlasting = Σ_{n=0}^{N} (1/2)^{n+1} · V_BS(S, K, σ, r, T=n·f)

Where f = funding period (1 hour = 1/8760 years on Pacifica).

Funding payment per period: (mark - payoff) / periods_per_day
  - mark: TWAP of everlasting option mark price
  - payoff: intrinsic value at oracle spot
  - Longs pay shorts (always positive for rational pricing)

Greeks are weighted sums of BS greeks with the same geometric weights.
"""

from __future__ import annotations

import math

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
    for hourly funding. Weight at n=50 is (1/2)^51 ≈ 4.4e-16.
    """
    value = 0.0
    for n in range(n_terms):
        weight = 0.5 ** (n + 1)
        T = n * f
        value += weight * bs_price(S, K, T, sigma, r, option_type)
    return value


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

    Γ_everlasting = Σ (1/2)^{n+1} · Γ_BS(T=nf)

    Key property: gamma is approximately constant over time
    (no expiry → no gamma acceleration → no pin risk).
    """
    agg = Greeks.zero()
    for n in range(n_terms):
        weight = 0.5 ** (n + 1)
        T = n * f
        g = bs_greeks(S, K, T, sigma, r, option_type)
        agg = Greeks(
            delta=agg.delta + weight * g.delta,
            gamma=agg.gamma + weight * g.gamma,
            theta=agg.theta + weight * g.theta,
            vega=agg.vega + weight * g.vega,
            rho=agg.rho + weight * g.rho,
        )
    return agg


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
    Compute price and greeks in a single pass (shared BS evaluations).
    Use this when you need both — avoids redundant computation.
    """
    price = 0.0
    agg = Greeks.zero()

    for n in range(n_terms):
        weight = 0.5 ** (n + 1)
        T = n * f

        # price
        p = bs_price(S, K, T, sigma, r, option_type)
        price += weight * p

        # greeks
        g = bs_greeks(S, K, T, sigma, r, option_type)
        agg = Greeks(
            delta=agg.delta + weight * g.delta,
            gamma=agg.gamma + weight * g.gamma,
            theta=agg.theta + weight * g.theta,
            vega=agg.vega + weight * g.vega,
            rho=agg.rho + weight * g.rho,
        )

    return price, agg


def equivalent_dte(f: float = DEFAULT_FUNDING_PERIOD) -> float:
    """
    Approximate DTE of the everlasting option in days.

    Heuristic: everlasting with funding period f behaves roughly like
    a European option with T ≈ 2f (Everstrike/Paradigm approximation).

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
