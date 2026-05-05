"""
Shared value objects for the everlasting options protocol.
Pure data — no logic, no I/O, no state.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum


class OptionType(str, Enum):
    CALL = "call"
    PUT = "put"


class Side(str, Enum):
    LONG = "long"
    SHORT = "short"


@dataclass(frozen=True, slots=True)
class Greeks:
    delta: float
    gamma: float
    theta: float  # per hour (not per year) — matches Pacifica's hourly funding
    vega: float
    rho: float = 0.0

    def scaled(self, size: float) -> Greeks:
        """Scale greeks by position size."""
        return Greeks(
            delta=self.delta * size,
            gamma=self.gamma * size,
            theta=self.theta * size,
            vega=self.vega * size,
            rho=self.rho * size,
        )

    def __add__(self, other: Greeks) -> Greeks:
        return Greeks(
            delta=self.delta + other.delta,
            gamma=self.gamma + other.gamma,
            theta=self.theta + other.theta,
            vega=self.vega + other.vega,
            rho=self.rho + other.rho,
        )

    def __neg__(self) -> Greeks:
        return Greeks(
            delta=-self.delta,
            gamma=-self.gamma,
            theta=-self.theta,
            vega=-self.vega,
            rho=-self.rho,
        )

    @staticmethod
    def zero() -> Greeks:
        return Greeks(delta=0.0, gamma=0.0, theta=0.0, vega=0.0, rho=0.0)


@dataclass(frozen=True, slots=True)
class OptionQuote:
    asset: str
    strike: float
    option_type: OptionType
    bid: float
    ask: float
    mid: float
    iv: float
    greeks: Greeks
    # Per-side margin per unit. Long margin = entry-premium-floor (cheap);
    # short margin = SPAN-derived worst-case (typically much larger for
    # OTM options). Order engine picks the right one based on the user's
    # side. Audit fix: previously only one `margin_required` field existed
    # and was computed as the long-side number, causing short orders to
    # under-reserve at acceptance and flip into maintenance breach right
    # after fill.
    margin_required_long: float
    margin_required_short: float
    # Back-compat alias for callers/serializers that pre-date the split.
    # Equals margin_required_long.
    margin_required: float
    funding_rate_hourly: float  # projected hourly funding payment per contract


@dataclass(frozen=True, slots=True)
class VolPoint:
    strike: float
    sigma: float  # annualized implied vol


@dataclass(frozen=True, slots=True)
class Leg:
    strike: float
    option_type: OptionType
    side: Side
    size: float  # number of contracts

    @property
    def sign(self) -> float:
        """+1 for long, -1 for short."""
        return 1.0 if self.side == Side.LONG else -1.0


@dataclass(frozen=True, slots=True)
class StrategyAnalysis:
    legs: tuple[Leg, ...]
    net_greeks: Greeks
    max_loss: float | None       # None if undefined risk
    max_profit: float | None     # None if unlimited
    breakevens: tuple[float, ...]
    margin_required: float
    payoff_points: tuple[tuple[float, float], ...]  # (spot_price, pnl) pairs


# ── constants ──

HOURS_PER_YEAR: float = 8760.0
FUNDING_PERIODS_PER_DAY: int = 24  # Pacifica settles hourly
DEFAULT_FUNDING_PERIOD: float = 1.0 / HOURS_PER_YEAR  # 1 hour in years
DEFAULT_N_TERMS: int = 50  # geometric series truncation
DEFAULT_RISK_FREE_RATE: float = 0.0  # crypto convention
