"""
Black-Scholes pricing engine.

All functions are pure — no state, no I/O.
Conventions:
  - S: spot price
  - K: strike price
  - T: time to expiry in years (T > 0 for BS, T = 0 returns intrinsic)
  - sigma: annualized volatility
  - r: risk-free rate (default 0 for crypto)
  - Theta returned per HOUR (not per year) to match Pacifica's funding cycle
"""

from __future__ import annotations

import math

from core.types import Greeks, OptionType

# ── standard normal CDF & PDF (no scipy dependency for core) ──

_INV_SQRT_2PI = 1.0 / math.sqrt(2.0 * math.pi)
_SQRT_2 = math.sqrt(2.0)

# Numerical guards (H2 fix). Inputs below these thresholds take a deterministic
# branch instead of feeding _d1d2 (which divides by sigma*sqrt(T)).
MIN_SIGMA = 1e-6
MIN_T = 1e-12


def _norm_pdf(x: float) -> float:
    return _INV_SQRT_2PI * math.exp(-0.5 * x * x)


def _norm_cdf(x: float) -> float:
    return 0.5 * (1.0 + math.erf(x / _SQRT_2))


# ── core d1/d2 ──

def _d1d2(S: float, K: float, T: float, sigma: float, r: float) -> tuple[float, float]:
    sqrt_T = math.sqrt(T)
    d1 = (math.log(S / K) + (r + 0.5 * sigma * sigma) * T) / (sigma * sqrt_T)
    d2 = d1 - sigma * sqrt_T
    return d1, d2


# ── pricing ──

def bs_price(
    S: float,
    K: float,
    T: float,
    sigma: float,
    r: float = 0.0,
    option_type: OptionType = OptionType.CALL,
) -> float:
    """
    Black-Scholes European option price.
    Returns 0.0 for invalid inputs (S <= 0 or K <= 0).
    Returns intrinsic when T < MIN_T.
    Returns deterministic-payoff value when sigma < MIN_SIGMA.
    """
    if S <= 0.0 or K <= 0.0:
        return 0.0

    if T < MIN_T:
        if option_type == OptionType.CALL:
            return max(S - K, 0.0)
        return max(K - S, 0.0)

    if sigma < MIN_SIGMA:
        # zero (or near-zero) vol → deterministic payoff
        df = math.exp(-r * T)
        if option_type == OptionType.CALL:
            return max(S - K * df, 0.0)
        return max(K * df - S, 0.0)

    d1, d2 = _d1d2(S, K, T, sigma, r)

    if option_type == OptionType.CALL:
        return S * _norm_cdf(d1) - K * math.exp(-r * T) * _norm_cdf(d2)
    # put via put-call parity internals
    return K * math.exp(-r * T) * _norm_cdf(-d2) - S * _norm_cdf(-d1)


def intrinsic(S: float, K: float, option_type: OptionType) -> float:
    if option_type == OptionType.CALL:
        return max(S - K, 0.0)
    return max(K - S, 0.0)


# ── greeks ──

def bs_delta(
    S: float, K: float, T: float, sigma: float, r: float = 0.0,
    option_type: OptionType = OptionType.CALL,
) -> float:
    if S <= 0.0 or K <= 0.0:
        return 0.0
    if T < MIN_T or sigma < MIN_SIGMA:
        # zero vol/time → step function delta
        if option_type == OptionType.CALL:
            return 1.0 if S > K else (0.5 if S == K else 0.0)
        return -1.0 if S < K else (-0.5 if S == K else 0.0)

    d1, _ = _d1d2(S, K, T, sigma, r)
    if option_type == OptionType.CALL:
        return _norm_cdf(d1)
    return _norm_cdf(d1) - 1.0


def bs_gamma(
    S: float, K: float, T: float, sigma: float, r: float = 0.0,
) -> float:
    """Gamma is the same for calls and puts."""
    if S <= 0.0 or K <= 0.0 or T < MIN_T or sigma < MIN_SIGMA:
        return 0.0
    d1, _ = _d1d2(S, K, T, sigma, r)
    return _norm_pdf(d1) / (S * sigma * math.sqrt(T))


def bs_theta(
    S: float, K: float, T: float, sigma: float, r: float = 0.0,
    option_type: OptionType = OptionType.CALL,
) -> float:
    """
    Theta per HOUR (not per year).
    Negative for long options (time decay costs you).
    """
    if S <= 0.0 or K <= 0.0 or T < MIN_T or sigma < MIN_SIGMA:
        return 0.0

    d1, d2 = _d1d2(S, K, T, sigma, r)
    sqrt_T = math.sqrt(T)

    # theta per year first
    term1 = -(S * _norm_pdf(d1) * sigma) / (2.0 * sqrt_T)

    if option_type == OptionType.CALL:
        theta_annual = term1 - r * K * math.exp(-r * T) * _norm_cdf(d2)
    else:
        theta_annual = term1 + r * K * math.exp(-r * T) * _norm_cdf(-d2)

    # convert to per hour
    return theta_annual / 8760.0


def bs_vega(
    S: float, K: float, T: float, sigma: float, r: float = 0.0,
) -> float:
    """
    Vega: price change per 1% (0.01) change in vol.
    Same for calls and puts.
    """
    if S <= 0.0 or K <= 0.0 or T < MIN_T or sigma < MIN_SIGMA:
        return 0.0
    d1, _ = _d1d2(S, K, T, sigma, r)
    # standard vega is per unit vol, we return per 0.01 vol change
    return S * _norm_pdf(d1) * math.sqrt(T) * 0.01


def bs_rho(
    S: float, K: float, T: float, sigma: float, r: float = 0.0,
    option_type: OptionType = OptionType.CALL,
) -> float:
    """Rho: price change per 1% (0.01) change in rate."""
    if S <= 0.0 or K <= 0.0 or T < MIN_T:
        return 0.0
    _, d2 = _d1d2(S, K, T, sigma, r)
    if option_type == OptionType.CALL:
        return K * T * math.exp(-r * T) * _norm_cdf(d2) * 0.01
    return -K * T * math.exp(-r * T) * _norm_cdf(-d2) * 0.01


def bs_greeks(
    S: float, K: float, T: float, sigma: float, r: float = 0.0,
    option_type: OptionType = OptionType.CALL,
) -> Greeks:
    """Compute all Greeks in a single pass (shares d1/d2 computation)."""
    if S <= 0.0 or K <= 0.0:
        return Greeks(delta=0.0, gamma=0.0, theta=0.0, vega=0.0, rho=0.0)

    if T < MIN_T or sigma < MIN_SIGMA:
        return Greeks(
            delta=bs_delta(S, K, T, sigma, r, option_type),
            gamma=0.0,
            theta=0.0,
            vega=0.0,
            rho=0.0,
        )

    d1, d2 = _d1d2(S, K, T, sigma, r)
    sqrt_T = math.sqrt(T)
    pdf_d1 = _norm_pdf(d1)
    cdf_d1 = _norm_cdf(d1)
    cdf_d2 = _norm_cdf(d2)
    df = math.exp(-r * T)

    # gamma (same for call/put)
    gamma = pdf_d1 / (S * sigma * sqrt_T)

    # vega (same for call/put, per 0.01 vol)
    vega = S * pdf_d1 * sqrt_T * 0.01

    if option_type == OptionType.CALL:
        delta = cdf_d1
        theta_annual = -(S * pdf_d1 * sigma) / (2.0 * sqrt_T) - r * K * df * cdf_d2
        rho = K * T * df * cdf_d2 * 0.01
    else:
        delta = cdf_d1 - 1.0
        theta_annual = -(S * pdf_d1 * sigma) / (2.0 * sqrt_T) + r * K * df * _norm_cdf(-d2)
        rho = -K * T * df * _norm_cdf(-d2) * 0.01

    return Greeks(
        delta=delta,
        gamma=gamma,
        theta=theta_annual / 8760.0,  # per hour
        vega=vega,
        rho=rho,
    )


# ── implied volatility (Newton-Raphson) ──

def implied_vol(
    price: float,
    S: float,
    K: float,
    T: float,
    r: float = 0.0,
    option_type: OptionType = OptionType.CALL,
    initial_guess: float = 0.5,
    tol: float = 1e-8,
    max_iter: int = 100,
) -> float | None:
    """
    Newton-Raphson IV inversion.
    Returns None if no convergence (e.g., arbitrage-violating price).
    """
    if T <= 0.0:
        return None

    # bounds check: price must be above intrinsic
    intr = intrinsic(S, K, option_type)
    if price <= intr:
        return None

    # upper bound: price can't exceed S (call) or K*df (put)
    df = math.exp(-r * T)
    if option_type == OptionType.CALL and price >= S:
        return None
    if option_type == OptionType.PUT and price >= K * df:
        return None

    sigma = initial_guess

    for _ in range(max_iter):
        if sigma <= 1e-10:
            sigma = 0.001  # floor to avoid div by zero

        bs_val = bs_price(S, K, T, sigma, r, option_type)
        diff = bs_val - price

        if abs(diff) < tol:
            return sigma

        # vega for Newton step (raw vega, not per 0.01)
        d1, _ = _d1d2(S, K, T, sigma, r)
        raw_vega = S * _norm_pdf(d1) * math.sqrt(T)

        if raw_vega < 1e-12:
            # vega too small, switch to bisection fallback
            break

        sigma -= diff / raw_vega

        # keep sigma positive and reasonable
        sigma = max(sigma, 1e-6)
        sigma = min(sigma, 10.0)  # 1000% vol cap

    # fallback: bisection
    return _iv_bisection(price, S, K, T, r, option_type, tol)


def _iv_bisection(
    price: float, S: float, K: float, T: float, r: float,
    option_type: OptionType, tol: float,
) -> float | None:
    """Bisection IV solver. Widened bounds + convergence check (H3 fix):
    returns None if the final midpoint hasn't converged within tol*100,
    instead of silently returning the boundary as a misleading "best effort".
    """
    lo, hi = 1e-4, 20.0  # widened from [0.001, 10.0]
    for _ in range(200):
        mid = (lo + hi) / 2.0
        bs_val = bs_price(S, K, T, mid, r, option_type)
        if abs(bs_val - price) < tol:
            return mid
        if bs_val > price:
            hi = mid
        else:
            lo = mid

    # Convergence check: if the final midpoint is still far from the target,
    # bisection didn't actually converge — return None instead of a misleading value.
    mid = (lo + hi) / 2.0
    final_diff = abs(bs_price(S, K, T, mid, r, option_type) - price)
    if final_diff > tol * 100.0:
        return None
    return mid


# ── Optional: Rust kernel override (Phase 1 of Rust migration) ──
# When PERENNIA_USE_RUST_MATH=1, redefine the public functions to delegate
# to the perennia_math native extension. Python reads top-to-bottom, so these
# definitions override the pure-Python ones above.
import os as _os

_USE_RUST = False  # set True after successful import below; tests read this

if _os.environ.get("PERENNIA_USE_RUST_MATH") == "1":
    try:
        from perennia_math import (  # type: ignore[import-not-found]
            bs_price as _rust_bs_price,
            bs_greeks as _rust_bs_greeks,
            implied_vol as _rust_iv,
        )
        from core.types import Greeks as _Greeks, OptionType as _OT

        def bs_price(S, K, T, sigma, r=0.0, option_type=_OT.CALL):  # type: ignore[no-redef]
            ot = "call" if option_type == _OT.CALL else "put"
            return _rust_bs_price(S, K, T, sigma, r, option_type=ot)

        def bs_greeks(S, K, T, sigma, r=0.0, option_type=_OT.CALL):  # type: ignore[no-redef]
            ot = "call" if option_type == _OT.CALL else "put"
            d, g, t_, v, ro = _rust_bs_greeks(S, K, T, sigma, r, option_type=ot)
            return _Greeks(delta=d, gamma=g, theta=t_, vega=v, rho=ro)

        def implied_vol(price, S, K, T, r=0.0, option_type=_OT.CALL,  # type: ignore[no-redef]
                        initial_guess=0.5, tol=1e-8, max_iter=100):
            ot = "call" if option_type == _OT.CALL else "put"
            return _rust_iv(price, S, K, T, r, option_type=ot, initial_guess=initial_guess)

        # bs_delta / bs_gamma / bs_theta / bs_vega / bs_rho — preserve individual
        # entry points by routing through bs_greeks (single Rust call, fields plucked).
        def bs_delta(S, K, T, sigma, r=0.0, option_type=_OT.CALL):  # type: ignore[no-redef]
            return bs_greeks(S, K, T, sigma, r, option_type).delta

        def bs_gamma(S, K, T, sigma, r=0.0):  # type: ignore[no-redef]
            return bs_greeks(S, K, T, sigma, r, _OT.CALL).gamma

        def bs_theta(S, K, T, sigma, r=0.0, option_type=_OT.CALL):  # type: ignore[no-redef]
            return bs_greeks(S, K, T, sigma, r, option_type).theta

        def bs_vega(S, K, T, sigma, r=0.0):  # type: ignore[no-redef]
            return bs_greeks(S, K, T, sigma, r, _OT.CALL).vega

        def bs_rho(S, K, T, sigma, r=0.0, option_type=_OT.CALL):  # type: ignore[no-redef]
            return bs_greeks(S, K, T, sigma, r, option_type).rho

        _USE_RUST = True
        import logging as _logging
        _logging.getLogger(__name__).info("perennia_math: rust kernel active (black_scholes)")
    except ImportError:
        import logging as _logging
        _logging.getLogger(__name__).warning(
            "PERENNIA_USE_RUST_MATH=1 set but perennia_math import failed; using python path"
        )
