"""
Portfolio margin engine.

SPAN-like scenario analysis for option positions:
  - 12 scenarios: ±10%, ±20% spot × {0.8σ, 1.0σ, 1.2σ} vol shifts
  - Take worst-case portfolio P&L as margin requirement
  - Defined-risk reduction for spreads, condors, butterflies

Liquidation price solver via bisection.
"""

from __future__ import annotations

from dataclasses import dataclass

from core.everlasting import everlasting_price
from core.types import (
    DEFAULT_FUNDING_PERIOD,
    DEFAULT_RISK_FREE_RATE,
    Leg,
    OptionType,
    Side,
)

# ── scenario grid ──

# Audit critical #5: ±20% was too narrow — crypto routinely moves 30-50%
# in a day (March 2020, May 2021, FTX). Tail extended to ±80% because those
# events hit -57% to -70% intraday. 15 spot shocks × 3 vol shocks = 45
# scenarios per position. Negligible compute impact.
SPOT_SHOCKS = [
    -0.80, -0.60, -0.50, -0.40, -0.30, -0.20, -0.10,
    0.0,
    0.10, 0.20, 0.30, 0.40, 0.50, 0.60, 0.80,
]
VOL_SHOCKS = [0.8, 1.0, 1.2]


@dataclass(frozen=True, slots=True)
class MarginResult:
    initial_margin: float
    maintenance_margin: float
    worst_scenario: str  # description of worst-case scenario
    is_defined_risk: bool
    max_loss: float | None  # None if unlimited risk


def compute_position_margin(
    S: float,
    K: float,
    sigma: float,
    size: float,
    option_type: OptionType,
    is_long: bool,
    r: float = DEFAULT_RISK_FREE_RATE,
    f: float = DEFAULT_FUNDING_PERIOD,
    maintenance_pct: float = 0.75,
) -> MarginResult:
    """
    Margin for a single naked option position.

    Long options: margin = premium paid (max loss = premium).
    Short options: SPAN-like scenario analysis.

    `maintenance_pct` is the fraction of initial_margin retained as
    maintenance (typically 0.75; lower values give more headroom).
    """
    entry_price = everlasting_price(S, K, sigma, r, f, option_type)

    if is_long:
        # Long option: premium paid is the max loss, so we lock the full
        # premium. This is margin_locked (collateral the user can't withdraw),
        # NOT risk margin — long options have no incremental scenario risk.
        margin = entry_price * abs(size)
        return MarginResult(
            initial_margin=margin,
            maintenance_margin=margin * maintenance_pct,
            worst_scenario="premium_paid",
            is_defined_risk=True,
            max_loss=margin,
        )

    # short option: SPAN scenarios
    worst_loss = 0.0
    worst_desc = ""

    for spot_shock in SPOT_SHOCKS:
        for vol_mult in VOL_SHOCKS:
            S_shocked = S * (1.0 + spot_shock)
            sigma_shocked = sigma * vol_mult

            if S_shocked <= 0 or sigma_shocked <= 0.01:
                continue

            new_price = everlasting_price(S_shocked, K, sigma_shocked, r, f, option_type)

            # P&L for short: entry_price - new_price (profit if price drops)
            pnl = (entry_price - new_price) * abs(size)

            # loss is negative pnl
            loss = -pnl
            if loss > worst_loss:
                worst_loss = loss
                worst_desc = f"spot:{spot_shock:+.0%},vol:{vol_mult:.1f}x"

    # floor: at least 5% of notional-at-risk. Uses max(S, K) instead of S
    # so deep-ITM short positions (K > S) get a strike-scaled floor rather
    # than the under-collateralizing spot-only floor.
    notional_at_risk = abs(size) * max(S, K)
    worst_loss = max(worst_loss, 0.05 * notional_at_risk)

    return MarginResult(
        initial_margin=worst_loss,
        maintenance_margin=worst_loss * maintenance_pct,
        worst_scenario=worst_desc,
        is_defined_risk=False,
        max_loss=None,
    )


def compute_spread_margin(
    S: float,
    sigma: float,
    legs: list[Leg],
    r: float = DEFAULT_RISK_FREE_RATE,
    f: float = DEFAULT_FUNDING_PERIOD,
    maintenance_pct: float = 0.75,
) -> MarginResult:
    """
    Margin for a multi-leg strategy.

    Defined-risk strategies (spreads, condors) get max_loss as margin.
    This is a massive reduction vs. summing individual naked margins.
    """
    if not legs:
        return MarginResult(0.0, 0.0, "empty", True, 0.0)

    # H7 fix: strike-aware sampling grid. Always sample at every leg's strike
    # (kink point), ±5% around each strike (local gamma curvature), and a
    # wide ±50% grid around current spot (matches bug #5's SPAN range).
    strike_points: set[float] = set()
    for leg in legs:
        strike_points.add(leg.strike)
        strike_points.add(leg.strike * 0.95)
        strike_points.add(leg.strike * 1.05)
    for x in range(-50, 51):
        strike_points.add(S * (1.0 + x * 0.01))
    spot_range = sorted(p for p in strike_points if p > 0)

    worst_pnl = float("inf")
    worst_spot = S

    for S_test in spot_range:
        if S_test <= 0:
            continue

        portfolio_pnl = 0.0
        for leg in legs:
            entry_price = everlasting_price(S, leg.strike, sigma, r, f, leg.option_type)
            test_price = everlasting_price(S_test, leg.strike, sigma, r, f, leg.option_type)
            leg_pnl = (test_price - entry_price) * leg.size * leg.sign
            portfolio_pnl += leg_pnl

        if portfolio_pnl < worst_pnl:
            worst_pnl = portfolio_pnl
            worst_spot = S_test

    # also check SPAN-like vol shocks for the worst spot
    for vol_mult in VOL_SHOCKS:
        sigma_shocked = sigma * vol_mult
        for spot_shock in SPOT_SHOCKS:
            S_shocked = S * (1.0 + spot_shock)
            if S_shocked <= 0 or sigma_shocked <= 0.01:
                continue

            portfolio_pnl = 0.0
            for leg in legs:
                entry_price = everlasting_price(S, leg.strike, sigma, r, f, leg.option_type)
                test_price = everlasting_price(S_shocked, leg.strike, sigma_shocked, r, f, leg.option_type)
                leg_pnl = (test_price - entry_price) * leg.size * leg.sign
                portfolio_pnl += leg_pnl

            if portfolio_pnl < worst_pnl:
                worst_pnl = portfolio_pnl
                worst_spot = S_shocked

    max_loss = abs(worst_pnl) if worst_pnl < 0 else 0.0

    # check if defined risk: worst_pnl is bounded
    is_defined = _is_defined_risk(legs)

    # floor: at least sum of premiums paid for long legs
    premium_floor = 0.0
    for leg in legs:
        if leg.side == Side.LONG:
            p = everlasting_price(S, leg.strike, sigma, r, f, leg.option_type)
            premium_floor += p * leg.size

    margin = max(max_loss, premium_floor, 0.0)

    return MarginResult(
        initial_margin=margin,
        maintenance_margin=margin * maintenance_pct,
        worst_scenario=f"spot=${worst_spot:.0f}",
        is_defined_risk=is_defined,
        max_loss=max_loss if is_defined else None,
    )


def _is_defined_risk(legs: list[Leg]) -> bool:
    """
    A strategy is defined-risk if:
    - All long (max loss = premium)
    - Spread: long + short same type, short is covered
    - Condor/butterfly: all short strikes covered by long strikes
    """
    if not legs:
        return True

    # all long → defined
    if all(leg.side == Side.LONG for leg in legs):
        return True

    # check: every short leg has a matching long leg of same type
    calls = [leg for leg in legs if leg.option_type == OptionType.CALL]
    puts = [leg for leg in legs if leg.option_type == OptionType.PUT]

    for group in [calls, puts]:
        short_legs = [leg for leg in group if leg.side == Side.SHORT]
        long_legs = [leg for leg in group if leg.side == Side.LONG]

        total_short = sum(leg.size for leg in short_legs)
        total_long = sum(leg.size for leg in long_legs)

        if total_short > total_long:
            return False  # uncovered short exposure

    return True


def liquidation_price(
    S: float,
    K: float,
    sigma: float,
    size: float,
    option_type: OptionType,
    is_long: bool,
    equity: float,
    maintenance_pct: float = 0.75,
    r: float = DEFAULT_RISK_FREE_RATE,
    f: float = DEFAULT_FUNDING_PERIOD,
) -> float | None:
    """
    Find spot price where position equity hits maintenance margin.

    Returns None if no liquidation risk (e.g., long option with sufficient equity).
    Uses bisection on [0.01*S, 5*S] range.
    """
    if is_long:
        # long option can't be liquidated (max loss = premium)
        return None

    entry_price = everlasting_price(S, K, sigma, r, f, option_type)
    def equity_at_spot(S_test: float) -> float:
        if S_test <= 0:
            return -1e18
        new_price = everlasting_price(S_test, K, sigma, r, f, option_type)
        pnl = (entry_price - new_price) * abs(size)  # short P&L
        return equity + pnl

    def margin_at_spot(S_test: float) -> float:
        if S_test <= 0:
            return 1e18
        mr = compute_position_margin(S_test, K, sigma, size, option_type, is_long, r, f, maintenance_pct)
        return mr.maintenance_margin

    # search downward for short calls, upward for short puts
    if option_type == OptionType.CALL:
        lo, hi = S, S * 5.0
    else:
        lo, hi = S * 0.01, S

    for _ in range(100):
        mid = (lo + hi) / 2.0
        if equity_at_spot(mid) < margin_at_spot(mid):
            hi = mid
        else:
            lo = mid

    liq_price = (lo + hi) / 2.0

    # verify it actually crosses
    if equity_at_spot(liq_price) >= margin_at_spot(liq_price) * 0.99:
        return None  # no liquidation in range

    return liq_price


# ── Optional: Rust kernel override ──
import os as _os

_USE_RUST = False

if _os.environ.get("PERENNIA_USE_RUST_MATH") == "1":
    try:
        from perennia_math import (  # type: ignore[import-not-found]
            compute_position_margin as _rust_pos_margin,
            compute_spread_margin as _rust_spread_margin,
            liquidation_price as _rust_liq_price,
        )
        from core.types import OptionType as _OT, Side as _Side

        def compute_position_margin(S, K, sigma, size, option_type, is_long, r=0.0, f=None, maintenance_pct=0.75):  # type: ignore[no-redef]
            ot = "call" if option_type == _OT.CALL else "put"
            f = f if f is not None else 1.0 / 8760.0
            init, maint, desc, def_risk, max_loss = _rust_pos_margin(
                S, K, sigma, size, ot, is_long, r, f, maintenance_pct,
            )
            return MarginResult(
                initial_margin=init,
                maintenance_margin=maint,
                worst_scenario=desc,
                is_defined_risk=def_risk,
                max_loss=max_loss,
            )

        def compute_spread_margin(S, sigma, legs, r=0.0, f=None, maintenance_pct=0.75):  # type: ignore[no-redef]
            f = f if f is not None else 1.0 / 8760.0
            tup_legs = [
                (
                    leg.strike,
                    "call" if leg.option_type == _OT.CALL else "put",
                    "long" if leg.side == _Side.LONG else "short",
                    leg.size,
                )
                for leg in legs
            ]
            init, maint, desc, def_risk, max_loss = _rust_spread_margin(S, sigma, tup_legs, r, f, maintenance_pct)
            return MarginResult(
                initial_margin=init,
                maintenance_margin=maint,
                worst_scenario=desc,
                is_defined_risk=def_risk,
                max_loss=max_loss,
            )

        def liquidation_price(S, K, sigma, size, option_type, is_long, equity,  # type: ignore[no-redef]
                              maintenance_pct=0.75, r=0.0, f=None):
            ot = "call" if option_type == _OT.CALL else "put"
            f = f if f is not None else 1.0 / 8760.0
            return _rust_liq_price(S, K, sigma, size, ot, is_long, equity, maintenance_pct, r, f)

        _USE_RUST = True
        import logging as _logging
        _logging.getLogger(__name__).info("perennia_math: rust kernel active (margin)")
    except ImportError:
        import logging as _logging
        _logging.getLogger(__name__).warning(
            "PERENNIA_USE_RUST_MATH=1 set but perennia_math import failed; using python path"
        )
