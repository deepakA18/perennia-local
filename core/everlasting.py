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
import os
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


def _max_funding_rate_per_hour() -> float:
    """Read MAX_FUNDING_RATE_BPS_PER_HOUR env var.

    Returns the per-strike rate cap as a fraction (e.g., 0.005 for 50 bps).
    Caps the absolute hourly funding payment at this fraction × strike.

    Source of truth is api.lib.config.Settings, which resolves a per-env
    default (testnet/mainnet) and writes it back into os.environ at app
    boot. core/ deliberately reads the env var directly to avoid an
    api → core dependency inversion. If the env var is unset (e.g. tests
    that import core/ in isolation, or a misconfigured deploy), we fall
    back to the testnet default — the safer-to-trade ceiling.
    """
    try:
        bps = float(os.environ.get("MAX_FUNDING_RATE_BPS_PER_HOUR", "50"))
    except ValueError:
        bps = 50.0
    return max(0.0, bps) / 10_000.0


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


# ── Optional: Rust kernel override ──
import os as _os

_USE_RUST = False

if _os.environ.get("PERENNIA_USE_RUST_MATH") == "1":
    try:
        from perennia_math import (  # type: ignore[import-not-found]
            everlasting_price as _rust_ev_price,
            everlasting_greeks as _rust_ev_greeks,
            everlasting_price_and_greeks as _rust_ev_pg,
            funding_rate as _rust_fr,
        )
        from core.types import Greeks as _Greeks, OptionType as _OT

        def everlasting_price(S, K, sigma, r=0.0, f=None, option_type=_OT.CALL, n_terms=50):  # type: ignore[no-redef]
            ot = "call" if option_type == _OT.CALL else "put"
            f = f if f is not None else 1.0 / 8760.0
            return _rust_ev_price(S, K, sigma, r, f, option_type=ot, n_terms=n_terms)

        def everlasting_greeks(S, K, sigma, r=0.0, f=None, option_type=_OT.CALL, n_terms=50):  # type: ignore[no-redef]
            ot = "call" if option_type == _OT.CALL else "put"
            f = f if f is not None else 1.0 / 8760.0
            d, g, t_, v, ro = _rust_ev_greeks(S, K, sigma, r, f, option_type=ot, n_terms=n_terms)
            return _Greeks(delta=d, gamma=g, theta=t_, vega=v, rho=ro)

        def everlasting_price_and_greeks(S, K, sigma, r=0.0, f=None, option_type=_OT.CALL, n_terms=50):  # type: ignore[no-redef]
            ot = "call" if option_type == _OT.CALL else "put"
            f = f if f is not None else 1.0 / 8760.0
            p, (d, g, t_, v, ro) = _rust_ev_pg(S, K, sigma, r, f, option_type=ot, n_terms=n_terms)
            return p, _Greeks(delta=d, gamma=g, theta=t_, vega=v, rho=ro)

        def funding_rate(mark, S, K, option_type=_OT.CALL):  # type: ignore[no-redef]
            ot = "call" if option_type == _OT.CALL else "put"
            try:
                bps = float(_os.environ.get("MAX_FUNDING_RATE_BPS_PER_HOUR", "50"))
            except ValueError:
                bps = 50.0
            max_rate = max(0.0, bps) / 10_000.0
            return _rust_fr(mark, S, K, option_type=ot, max_rate_per_hour=max_rate)

        _USE_RUST = True
        import logging as _logging
        _logging.getLogger(__name__).info("perennia_math: rust kernel active (everlasting)")
    except ImportError:
        import logging as _logging
        _logging.getLogger(__name__).warning(
            "PERENNIA_USE_RUST_MATH=1 set but perennia_math import failed; using python path"
        )
