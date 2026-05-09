"""
Volatility surface construction.

Mark IV follows Paradex's approach: blend internal EWMA realized vol with
external implied vol from Deribit, using a median to prevent either source
from dominating.

  Mark Variance = median(EWMA_variance, External_variance, Mid_variance)

Internal:
  - EWMA of realized vol from Pacifica mark price returns
  - Structural skew + OI smile for wing shape

External:
  - Deribit ATM IV + strike-level surface (fetched every ~30s)

All inputs are numpy-free (pure Python) to keep core/ dependency-free.
"""

from __future__ import annotations

import logging
import math
import os
import time
from dataclasses import dataclass, field

from core.types import VolPoint

logger = logging.getLogger(__name__)


def _max_ratio_from_env(default: float = 2.0) -> float:
    """Read VOL_SOURCE_MAX_RATIO env var with a safe fallback.

    Clamps to [1.0, 10.0]: <1 would collapse the band below internal (nonsensical),
    >10 would defeat the purpose of bounding external's influence.
    """
    try:
        value = float(os.environ.get("VOL_SOURCE_MAX_RATIO", str(default)))
    except ValueError:
        return default
    return max(1.0, min(value, 10.0))


@dataclass(frozen=True, slots=True)
class VolSurfaceConfig:
    """Per-asset tunable parameters for VolSurface construction.

    Only params whose right value differs across assets live here. Items
    that are universal (vol_risk_premium, EWMA halflife, max_ratio,
    funding-skew sensitivity) stay on VolSurface itself. Defaults match
    BTC's historical calibration so a no-arg VolSurfaceConfig() is the
    BTC-equivalent surface.
    """
    # Crash-premium gradient applied to log-moneyness. More negative = more
    # OTM-put bid (stronger crash insurance demand).
    structural_skew: float = -0.50

    # Lower bound on internal IV. Asset-typical quiet-market vol.
    vol_floor: float = 0.40

    # Cold-start variance for EWMAVol; should match the asset's typical
    # realized vol so the surface starts near market levels.
    seed_variance: float = 0.1225  # = (35% vol)^2

    # OI-imbalance smile curvature. Higher = sharper wings.
    smile_sensitivity: float = 4.0


# All assets currently use BTC defaults. Calibration for ETH/SOL/HYPE is
# deferred — see commit history. Add per-asset entries here when tuned
# from real order-flow data; unknown symbols fall back to default.
_DEFAULT_VOL_SURFACE_CONFIG = VolSurfaceConfig()
_VOL_SURFACE_CONFIGS: dict[str, VolSurfaceConfig] = {
    "BTC": _DEFAULT_VOL_SURFACE_CONFIG,
    "ETH": _DEFAULT_VOL_SURFACE_CONFIG,
    "SOL": _DEFAULT_VOL_SURFACE_CONFIG,
    "HYPE": _DEFAULT_VOL_SURFACE_CONFIG,
}


def vol_surface_config_for(symbol: str) -> VolSurfaceConfig:
    """Look up the config for an asset, falling back to default for unknowns."""
    return _VOL_SURFACE_CONFIGS.get(symbol, _DEFAULT_VOL_SURFACE_CONFIG)


def vol_surface_for_symbol(symbol: str) -> "VolSurface":
    """Construct a VolSurface calibrated for the given asset."""
    return VolSurface.from_config(vol_surface_config_for(symbol))


@dataclass
class EWMAVol:
    """
    Exponentially weighted moving average realized volatility.

    Uses log returns, annualized.
    halflife_seconds: EWMA halflife. Default 3600s (1 hr).
    min_dt_seconds: skip ticks closer than this to filter microstructure noise.
      NOTE: _last_price is NOT updated on skip so the next accepted tick
      captures the full return over the skipped interval.
    max_instant_var: cap on single-observation annualized variance.
    seed_variance: initial variance estimate (seeded at 50% vol = 0.25 variance)
      so the EWMA starts near market levels instead of climbing from 0.
    """
    halflife_seconds: float = 3600.0
    min_samples: int = 10
    min_dt_seconds: float = 5.0
    max_instant_var: float = 4.0  # cap: single tick can't imply > 200% vol
    seed_variance: float = 0.1225  # (35% vol)^2 — typical BTC realized vol

    _lambda: float = field(init=False, default=0.0)
    _variance: float = field(init=False, default=0.0)
    _last_price: float = field(init=False, default=0.0)
    _last_ts: float = field(init=False, default=0.0)
    _n_samples: int = field(init=False, default=0)
    _initialized: bool = field(init=False, default=False)

    def __post_init__(self) -> None:
        # decay factor per second
        self._lambda = math.exp(-math.log(2.0) / self.halflife_seconds)
        # Seed variance so the EWMA starts near market-implied levels
        self._variance = self.seed_variance

    def update(self, price: float, timestamp: float) -> None:
        """
        Feed a new price observation.
        timestamp: unix timestamp in seconds (float).
        """
        if price <= 0:
            return

        if not self._initialized:
            self._last_price = price
            self._last_ts = timestamp
            self._initialized = True
            return

        dt = timestamp - self._last_ts
        if dt < self.min_dt_seconds:
            # Too fast — skip. Do NOT update _last_price so the next
            # accepted tick captures the full return over the skipped interval.
            return

        # log return
        log_ret = math.log(price / self._last_price)

        # annualized instantaneous variance from this return
        dt_years = dt / (365.25 * 24 * 3600)
        instant_var = (log_ret * log_ret) / dt_years

        # Cap single-tick variance to prevent outliers from spiking the EWMA
        instant_var = min(instant_var, self.max_instant_var)

        # EWMA update with time-weighted decay
        decay = self._lambda ** dt
        self._variance = decay * self._variance + (1.0 - decay) * instant_var
        self._n_samples += 1

        self._last_price = price
        self._last_ts = timestamp

    @property
    def sigma(self) -> float:
        """Annualized volatility."""
        if self._n_samples < self.min_samples:
            return math.sqrt(self.seed_variance)  # use seed vol until warm
        return math.sqrt(max(self._variance, 0.0))

    @property
    def is_ready(self) -> bool:
        return self._n_samples >= self.min_samples


def _blend_vol(*, internal: float, external: float, max_ratio: float) -> float:
    """Winsorize external to a sanity band relative to internal, then 50/50 blend.

    With max_ratio=k:
      external ∈ [internal/k, internal*k]  → blend uses external as-is.
      external > internal*k  → external clamped to internal*k before blend.
      external < internal/k  → external clamped to internal/k before blend.

    Worst-case blend ∈ [internal·(1+1/k)/2, internal·(1+k)/2] regardless of
    how corrupted external is. Replaces a fake-median that always equaled the
    arithmetic mean of two values (no outlier rejection).
    """
    if internal <= 0.0:
        return max(external, 0.0)
    lo = internal / max_ratio
    hi = internal * max_ratio
    external_clamped = min(max(external, lo), hi)
    return 0.5 * internal + 0.5 * external_clamped


@dataclass
class VolSurface:
    """
    Constructs a vol surface following Paradex's Mark IV methodology:

        Mark Variance = median(Internal_variance, External_variance, Mid_variance)
        Mark IV = sqrt(Mark Variance)

    Internal: EWMA realized vol + risk premium + structural skew/smile.
    External: Deribit ATM IV + per-strike surface (fetched every ~30s).
    Mid: average of internal and external (stabilises the median).

    When external data is unavailable, falls back to internal-only with a
    vol floor so the surface stays reasonable.
    """
    ewma: EWMAVol = field(default_factory=EWMAVol)

    # Risk premium: internal_implied = realized × (1 + premium), floored.
    vol_risk_premium: float = 0.08
    vol_floor: float = 0.40

    # Max ratio between internal and external before clamping (winsorize-style
    # outlier mitigation). Configurable via VOL_SOURCE_MAX_RATIO env var.
    # Bounds external's worst-case influence on the blended Mark IV.
    max_ratio: float = field(default_factory=_max_ratio_from_env)

    # Structural skew: OTM puts carry a crash premium in crypto.
    structural_skew: float = -0.50

    # skew parameters (funding rate driven — additive on top of structural)
    _funding_rate: float = field(init=False, default=0.0)
    _skew_sensitivity: float = field(init=False, default=0.5)

    # smile parameters
    _call_oi: float = field(init=False, default=0.0)
    _put_oi: float = field(init=False, default=0.0)
    _smile_sensitivity: float = field(init=False, default=4.0)

    # External IV (from Deribit) — per-strike surface + ATM
    _external_atm_iv: float = field(init=False, default=0.0)
    _external_surface: dict[float, float] = field(init=False, default_factory=dict)
    _external_updated_at: float = field(init=False, default=0.0)
    _external_stale_seconds: float = field(init=False, default=120.0)  # stale after 2 min

    # Rate-limit the source-divergence warning. Without this, a 1Hz
    # chain refresh × ~40 quotes per refresh (call + put × ~20 strikes)
    # generates 40 identical warnings/sec when the smile model
    # saturates against external — drowning genuinely useful log lines.
    # Map: strike → last-warn-timestamp. Warn at most once per strike
    # per _divergence_warn_cooldown_sec.
    _divergence_warn_last: dict[float, float] = field(init=False, default_factory=dict)
    _divergence_warn_cooldown_sec: float = field(init=False, default=60.0)

    @classmethod
    def from_config(cls, config: "VolSurfaceConfig") -> "VolSurface":
        """Construct a VolSurface from a per-asset config.

        Wires `seed_variance` into a fresh `EWMAVol` and applies
        `smile_sensitivity` (which is `init=False` on the dataclass) post-
        init. Universal params (vol_risk_premium, max_ratio, etc.) keep
        their class defaults.
        """
        surface = cls(
            ewma=EWMAVol(seed_variance=config.seed_variance),
            structural_skew=config.structural_skew,
            vol_floor=config.vol_floor,
        )
        surface._smile_sensitivity = config.smile_sensitivity
        return surface

    def update_price(self, price: float, timestamp: float) -> None:
        """Feed mark price observation for EWMA vol."""
        self.ewma.update(price, timestamp)

    def update_funding_rate(self, rate: float) -> None:
        """
        Feed Pacifica's perp funding rate.
        Positive rate (longs pay shorts) → bullish sentiment → call IV premium.
        """
        self._funding_rate = rate

    def update_open_interest(self, call_oi: float, put_oi: float) -> None:
        """Feed option OI for smile construction."""
        self._call_oi = call_oi
        self._put_oi = put_oi

    def update_external_iv(
        self,
        atm_iv: float,
        surface: dict[float, float] | None = None,
    ) -> None:
        """
        Feed external implied vol from Deribit.
        atm_iv: annualized ATM IV as decimal (e.g. 0.42 for 42%).
        surface: optional strike → IV map for per-strike blending.
        """
        if atm_iv > 0:
            self._external_atm_iv = atm_iv
            self._external_updated_at = time.time()
        if surface:
            self._external_surface = dict(surface)

    @property
    def _external_fresh(self) -> bool:
        """Is the external IV data recent enough to use?"""
        if self._external_atm_iv <= 0:
            return False
        return (time.time() - self._external_updated_at) < self._external_stale_seconds

    def is_external_stale(self, *, now: float | None = None) -> bool:
        """True iff external was loaded once and is now older than the
        staleness threshold. False when no external has ever been loaded
        (treated as "absent" rather than "stale" — silent fallback to
        internal-only is by-design for assets without an external feed).
        """
        if self._external_atm_iv <= 0 or self._external_updated_at <= 0:
            return False
        cur = now if now is not None else time.time()
        return (cur - self._external_updated_at) >= self._external_stale_seconds

    def external_age_seconds(self) -> float | None:
        """Seconds since last external IV update, or None if never loaded."""
        if self._external_updated_at <= 0:
            return None
        return time.time() - self._external_updated_at

    def _get_external_iv(self, strike: float, spot: float) -> float | None:
        """Interpolate external IV for a given strike, or return ATM."""
        if not self._external_fresh:
            return None

        # Try per-strike surface first
        if self._external_surface:
            strikes = sorted(self._external_surface.keys())
            if strike in self._external_surface:
                return self._external_surface[strike]
            if strike <= strikes[0]:
                return self._external_surface[strikes[0]]
            if strike >= strikes[-1]:
                return self._external_surface[strikes[-1]]
            for i in range(len(strikes) - 1):
                if strikes[i] <= strike <= strikes[i + 1]:
                    lo, hi = strikes[i], strikes[i + 1]
                    t = (strike - lo) / (hi - lo) if hi != lo else 0.5
                    return self._external_surface[lo] * (1 - t) + self._external_surface[hi] * t

        # Fall back to ATM
        return self._external_atm_iv

    def _internal_iv(self, strike: float, spot: float) -> float:
        """Compute internal implied vol: EWMA + premium + skew + smile."""
        realized = self.ewma.sigma
        base = max(self.vol_floor, realized * (1.0 + self.vol_risk_premium))

        if spot <= 0 or strike <= 0:
            return base
        moneyness = math.log(strike / spot)

        # Structural skew + funding skew
        struct_skew = self.structural_skew * moneyness
        funding_skew = self._skew_sensitivity * self._funding_rate * moneyness
        skew = struct_skew + funding_skew

        # Smile from OI imbalance
        total_oi = self._call_oi + self._put_oi
        oi_ratio = ((self._call_oi - self._put_oi) / total_oi) if total_oi > 0 else 0.0
        smile = self._smile_sensitivity * (moneyness * moneyness) * (1.0 + 0.3 * oi_ratio * moneyness)

        return max(0.10, min(1.5, base + skew + smile))

    def get_vol(self, strike: float, spot: float) -> float:
        """
        Get Mark IV for a given strike — winsorize-clamp + 50/50 blend.

        When external data is available:
            external_clamped = clip(external, internal/k, internal*k)
            mark_iv          = 0.5 × internal + 0.5 × external_clamped

        When clamping bites, log a warning so operators see source divergence.
        When external is stale/unavailable, fall back to internal-only.
        """
        internal = self._internal_iv(strike, spot)
        external = self._get_external_iv(strike, spot)

        if external is None:
            return internal

        mark_iv = _blend_vol(
            internal=internal, external=external, max_ratio=self.max_ratio,
        )

        # Visibility: warn when external was outside the sanity band.
        # Rate-limited per strike — see _divergence_warn_last docstring.
        if internal > 0.0:
            ratio = external / internal
            if ratio > self.max_ratio or ratio < 1.0 / self.max_ratio:
                now = time.time()
                last = self._divergence_warn_last.get(strike, 0.0)
                if now - last >= self._divergence_warn_cooldown_sec:
                    self._divergence_warn_last[strike] = now
                    logger.warning(
                        "Vol source divergence at K=%.2f spot=%.2f: "
                        "internal=%.4f external=%.4f ratio=%.2f (clamped at max_ratio=%.2f)",
                        strike, spot, internal, external, ratio, self.max_ratio,
                    )

        return max(0.10, min(1.5, mark_iv))

    def get_surface(self, spot: float, strikes: list[float]) -> list[VolPoint]:
        """Get vol points for all strikes."""
        return [VolPoint(strike=K, sigma=self.get_vol(K, spot)) for K in strikes]

    @property
    def base_vol(self) -> float:
        """ATM vol (the EWMA realized vol)."""
        return self.ewma.sigma

    @property
    def is_ready(self) -> bool:
        return self.ewma.is_ready


def generate_strikes(spot: float, n_strikes: int = 7) -> list[float]:
    """
    Generate strike prices around current spot.
    Returns: ATM, ±5%, ±10%, ±15% (rounded to nice numbers).
    """
    offsets = [0.0, 0.05, -0.05, 0.10, -0.10, 0.15, -0.15]
    offsets = offsets[:n_strikes]

    strikes = []
    for pct in sorted(offsets):
        raw = spot * (1.0 + pct)
        # round to nearest 100 for BTC, 10 for ETH, 1 for SOL
        rounded: float
        if spot > 10000:
            rounded = float(round(raw / 100) * 100)
        elif spot > 100:
            rounded = float(round(raw / 10) * 10)
        else:
            rounded = round(raw, 1)
        strikes.append(rounded)

    return sorted(set(strikes))
