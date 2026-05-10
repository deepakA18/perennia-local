"""
Quote engine — generates bid/ask for everlasting options.

Spread = f(vol, inventory_skew, OI_imbalance, funding_rate).
Updates every tick (1 second on Pacifica).
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from typing import Callable

from core.everlasting import everlasting_price_and_greeks, funding_rate
from core.margin import compute_position_margin
from core.types import (
    DEFAULT_FUNDING_PERIOD,
    DEFAULT_RISK_FREE_RATE,
    OptionQuote,
    OptionType,
)
from core.vol_surface import VolSurface, generate_strikes

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class QuoteEngineConfig:
    """Per-asset tunable parameters for the spread formula.

    Defaults match BTC's historical calibration so a no-arg
    QuoteEngineConfig() is the BTC-equivalent setup. Mirrors the
    VolSurfaceConfig pattern — different liquidity/regime per asset
    (BTC tight, SOL/HYPE looser) deserves different baselines.
    """
    base_spread_pct: float = 0.012   # 1.2% of fair value
    k_vol: float = 0.5
    k_inventory: float = 0.3
    k_oi: float = 0.2
    k_funding: float = 0.3           # NEW: funding-rate widening
    min_spread_pct: float = 0.005    # 0.5% floor
    max_spread_pct: float = 0.05     # 5% ceiling


# All assets currently use BTC defaults. Calibration for ETH / SOL /
# HYPE is deferred — see commit history. Add per-asset entries here
# when tuned from real flow data; unknown symbols fall back to the
# QuoteEngine instance's config (set via constructor params).
_DEFAULT_QUOTE_ENGINE_CONFIG = QuoteEngineConfig()
_QUOTE_ENGINE_CONFIGS: dict[str, QuoteEngineConfig] = {
    "BTC": _DEFAULT_QUOTE_ENGINE_CONFIG,
    "ETH": _DEFAULT_QUOTE_ENGINE_CONFIG,
    "SOL": _DEFAULT_QUOTE_ENGINE_CONFIG,
    "HYPE": _DEFAULT_QUOTE_ENGINE_CONFIG,
}


def quote_engine_config_for(asset: str) -> QuoteEngineConfig:
    """Look up the spread config for an asset, falling back to default
    for unknowns."""
    return _QUOTE_ENGINE_CONFIGS.get(asset, _DEFAULT_QUOTE_ENGINE_CONFIG)


class QuoteEngine:
    """
    Generates bid/ask quotes for everlasting options.

    Spread model:
      spread = base × (1 + k_vol·σ + k_inv·|inv| + k_oi·|oi| + k_fund·|fr|) + otm_adj

    Wider for: high vol, large inventory, illiquid strikes, stressed funding.
    Tighter for: low vol, balanced book, ATM strikes, calm funding.

    Per-asset overrides come from quote_engine_config_for(asset). When
    an asset isn't in the registry, the constructor's params (kept as
    self._instance_config) are used as the fallback.
    """

    def __init__(
        self,
        vol_surface: VolSurface,
        base_spread_pct: float = 0.012,  # 1.2% of fair value
        k_vol: float = 0.5,
        k_inventory: float = 0.3,
        k_oi: float = 0.2,
        k_funding: float = 0.3,
        min_spread_pct: float = 0.005,  # 0.5% floor
        max_spread_pct: float = 0.05,   # 5% ceiling
        r: float = DEFAULT_RISK_FREE_RATE,
        f: float = DEFAULT_FUNDING_PERIOD,
        get_vol_surface: 'Callable[[str], VolSurface] | None' = None,
    ):
        self.vol_surface = vol_surface
        self._get_vol_surface = get_vol_surface
        self.base_spread_pct = base_spread_pct
        self.k_vol = k_vol
        self.k_inventory = k_inventory
        self.k_oi = k_oi
        self.k_funding = k_funding
        self.min_spread_pct = min_spread_pct
        self.max_spread_pct = max_spread_pct
        self.r = r
        self.f = f

        # Built once in __init__ from constructor params; serves as the
        # fallback when an asset isn't in _QUOTE_ENGINE_CONFIGS. Any test
        # that constructs QuoteEngine with custom params gets that config
        # for unknown assets.
        self._instance_config = QuoteEngineConfig(
            base_spread_pct=base_spread_pct,
            k_vol=k_vol,
            k_inventory=k_inventory,
            k_oi=k_oi,
            k_funding=k_funding,
            min_spread_pct=min_spread_pct,
            max_spread_pct=max_spread_pct,
        )

        # protocol inventory per (asset, strike, option_type)
        self._inventory: dict[str, float] = {}

    def update_inventory(self, asset: str, strike: float, option_type: str, net_size: float) -> None:
        """Track protocol's net position for inventory skew."""
        key = f"{asset}:{strike}:{option_type}"
        self._inventory[key] = net_size

    # Cap on asset-level inventory imbalance for OI-skew widening. Beyond
    # this many contracts of total absolute inventory across all strikes
    # of one asset, the k_oi term saturates. Tunable per book size.
    _OI_IMBALANCE_CAP: float = 50.0
    # Cap on |funding_rate / fair_value| for the k_funding widening.
    # Realistic stressed funding is ~1-5% of fair value per hour; cap
    # at 5% so pathologically high funding doesn't blow the spread.
    _FUNDING_INTENSITY_CAP: float = 0.05

    def _resolve_config(self, asset: str) -> QuoteEngineConfig:
        """Per-asset config or instance fallback. Mirrors the
        VolSurfaceConfig resolution pattern — registry overrides for
        known assets, constructor params used as fallback."""
        return _QUOTE_ENGINE_CONFIGS.get(asset, self._instance_config)

    def _compute_spread(
        self,
        fair_value: float,
        sigma: float,
        strike: float,
        spot: float,
        option_type: OptionType,
        asset: str,
        funding_rate_hourly: float = 0.0,
    ) -> float:
        """Dynamic spread as fraction of fair value."""
        cfg = self._resolve_config(asset)

        if fair_value <= 0:
            return cfg.max_spread_pct

        # vol component: higher vol → wider spread
        vol_adj = cfg.k_vol * max(0, sigma - 0.5)  # baseline at 50% vol

        # inventory component: larger inventory → widen to mean-revert.
        # This is per-strike-and-side — captures lopsided risk on the
        # specific contract being quoted.
        key = f"{asset}:{strike}:{option_type.value}"
        inventory = abs(self._inventory.get(key, 0.0))
        inv_adj = cfg.k_inventory * min(inventory, 10.0) / 10.0

        # OI-imbalance component: asset-wide directional flow. Sums
        # absolute inventory across every strike and option_type of the
        # asset — captures "the book is lopsided on this asset" beyond
        # any single strike.
        asset_prefix = f"{asset}:"
        asset_total_abs_inventory = sum(
            abs(v) for k, v in self._inventory.items()
            if k.startswith(asset_prefix)
        )
        oi_adj = cfg.k_oi * min(
            asset_total_abs_inventory, self._OI_IMBALANCE_CAP,
        ) / self._OI_IMBALANCE_CAP

        # Funding-rate component: |funding_rate| / fair_value measures
        # carry stress. Large absolute funding rates indicate the mark
        # is decoupled from intrinsic — likely book imbalance or
        # external-feed mispricing. Wider spreads defend against
        # further drift. Audit fix: funding rate was previously a
        # display-only field on OptionQuote, never fed into pricing.
        funding_intensity = abs(funding_rate_hourly) / fair_value
        fund_adj = cfg.k_funding * min(
            funding_intensity, self._FUNDING_INTENSITY_CAP,
        ) / self._FUNDING_INTENSITY_CAP

        # moneyness: OTM options get wider spread (less liquid)
        if spot > 0:
            moneyness = abs(strike - spot) / spot
        else:
            moneyness = 0.0
        otm_adj = 0.5 * moneyness  # 5% OTM → +2.5% spread

        spread_pct = (
            cfg.base_spread_pct * (1.0 + vol_adj + inv_adj + oi_adj + fund_adj)
            + otm_adj
        )

        return max(cfg.min_spread_pct, min(cfg.max_spread_pct, spread_pct))

    def _resolve_vol_surface(self, asset: str) -> VolSurface:
        if self._get_vol_surface is not None:
            return self._get_vol_surface(asset)
        return self.vol_surface

    def quote(
        self,
        asset: str,
        strike: float,
        spot: float,
        option_type: OptionType,
        round_prices: bool = True,
    ) -> OptionQuote:
        """Generate a single option quote with greeks and margin."""
        sigma = self._resolve_vol_surface(asset).get_vol(strike, spot)

        # Shadow mode: when env var is set AND rust math is active, compute
        # via BOTH impls and log disagreements > 1e-10. Used during staging
        # soak (spec migration step 2). NOT for production use — module reload
        # mid-call is fragile; refactor before promoting permanently.
        _shadow = (
            os.environ.get("PERENNIA_QUOTE_SHADOW") == "1"
            and os.environ.get("PERENNIA_USE_RUST_MATH") == "1"
        )

        price, greeks = everlasting_price_and_greeks(
            S=spot, K=strike, sigma=sigma, r=self.r, f=self.f, option_type=option_type,
        )

        if _shadow:
            try:
                import importlib
                from core import everlasting as _ev_module

                _orig_flag = os.environ.pop("PERENNIA_USE_RUST_MATH", None)
                try:
                    _py_mod = importlib.reload(_ev_module)
                    py_price, py_greeks = _py_mod.everlasting_price_and_greeks(
                        S=spot, K=strike, sigma=sigma, r=self.r, f=self.f,
                        option_type=option_type,
                    )
                finally:
                    if _orig_flag is not None:
                        os.environ["PERENNIA_USE_RUST_MATH"] = _orig_flag
                    importlib.reload(_ev_module)

                _diff_p = abs(price - py_price)
                _diff_d = abs(greeks.delta - py_greeks.delta)
                if _diff_p > 1e-10 or _diff_d > 1e-10:
                    logger.warning(
                        "shadow_disagreement asset=%s strike=%s type=%s "
                        "price_diff=%.3e delta_diff=%.3e rust=%.6f py=%.6f",
                        asset, strike, option_type.value, _diff_p, _diff_d,
                        price, py_price,
                    )
            except Exception as _shadow_exc:
                logger.warning(
                    "shadow_mode_failure asset=%s strike=%s err=%s",
                    asset, strike, _shadow_exc,
                )

        if price <= 0:
            return OptionQuote(
                asset=asset,
                strike=strike,
                option_type=option_type,
                bid=0,
                ask=0,
                mid=0,
                iv=round(sigma, 4),
                greeks=greeks,
                margin_required_long=0.0,
                margin_required_short=0.0,
                margin_required=0.0,
                funding_rate_hourly=0.0,
            )

        # Funding rate first — feeds into the spread formula via the
        # k_funding term. Computed from the FAIR price (pre-spread) so
        # the spread doesn't loop back on itself.
        fr = funding_rate(price, spot, strike, option_type)

        spread_pct = self._compute_spread(
            price, sigma, strike, spot, option_type, asset,
            funding_rate_hourly=fr,
        )
        half_spread = price * spread_pct / 2.0

        bid = max(0.0, price - half_spread)
        ask = price + half_spread
        if round_prices:
            bid_out = round(bid, 2)
            ask_out = round(ask, 2)
            mid_out = round(price, 2)
        else:
            bid_out = bid
            ask_out = ask
            mid_out = price

        # Side-specific margins (audit fix). Long is fast (premium floor);
        # short runs the SPAN scenarios. Quoted both so order_engine can
        # pick the right one for the user's actual side.
        long_margin = compute_position_margin(
            S=spot, K=strike, sigma=sigma, size=1.0,
            option_type=option_type, is_long=True, r=self.r, f=self.f,
        ).initial_margin
        short_margin = compute_position_margin(
            S=spot, K=strike, sigma=sigma, size=1.0,
            option_type=option_type, is_long=False, r=self.r, f=self.f,
        ).initial_margin

        return OptionQuote(
            asset=asset,
            strike=strike,
            option_type=option_type,
            bid=bid_out,
            ask=ask_out,
            mid=mid_out,
            iv=round(sigma, 4),
            greeks=greeks,
            margin_required_long=round(long_margin, 2),
            margin_required_short=round(short_margin, 2),
            margin_required=round(long_margin, 2),  # back-compat alias
            funding_rate_hourly=round(fr, 4),
        )

    def quote_chain(
        self,
        asset: str,
        spot: float,
        strikes: list[float] | None = None,
    ) -> list[OptionQuote]:
        """Generate full options chain: calls + puts for all strikes."""
        if strikes is None:
            strikes = generate_strikes(spot)

        quotes: list[OptionQuote] = []
        for K in strikes:
            for otype in [OptionType.CALL, OptionType.PUT]:
                quotes.append(self.quote(asset, K, spot, otype))

        return quotes
