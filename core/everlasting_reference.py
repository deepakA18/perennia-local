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
