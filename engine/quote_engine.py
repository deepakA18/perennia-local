"""
Quote engine — generates bid/ask for everlasting options.

Spread = f(vol, inventory_skew, OI_imbalance, competition).
Updates every tick (5 seconds on Pacifica).
"""

from __future__ import annotations

import logging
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


class QuoteEngine:
    """
    Generates bid/ask quotes for everlasting options.

    Spread model:
      spread = base_spread × (1 + k_vol × σ + k_inv × |inventory| + k_oi × |oi_imbalance|)

    Wider for: high vol, large inventory, illiquid strikes.
    Tighter for: low vol, balanced book, ATM strikes.
    """

    def __init__(
        self,
        vol_surface: VolSurface,
        base_spread_pct: float = 0.012,  # 1.2% of fair value
        k_vol: float = 0.5,
        k_inventory: float = 0.3,
        k_oi: float = 0.2,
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
        self.min_spread_pct = min_spread_pct
        self.max_spread_pct = max_spread_pct
        self.r = r
        self.f = f

        # protocol inventory per (asset, strike, option_type)
        self._inventory: dict[str, float] = {}

    def update_inventory(self, asset: str, strike: float, option_type: str, net_size: float) -> None:
        """Track protocol's net position for inventory skew."""
        key = f"{asset}:{strike}:{option_type}"
        self._inventory[key] = net_size

    def _compute_spread(
        self,
        fair_value: float,
        sigma: float,
        strike: float,
        spot: float,
        option_type: OptionType,
        asset: str,
    ) -> float:
        """Dynamic spread as fraction of fair value."""
        if fair_value <= 0:
            return self.max_spread_pct

        # vol component: higher vol → wider spread
        vol_adj = self.k_vol * max(0, sigma - 0.5)  # baseline at 50% vol

        # inventory component: larger inventory → widen to mean-revert
        key = f"{asset}:{strike}:{option_type.value}"
        inventory = abs(self._inventory.get(key, 0.0))
        inv_adj = self.k_inventory * min(inventory, 10.0) / 10.0

        # moneyness: OTM options get wider spread (less liquid)
        if spot > 0:
            moneyness = abs(strike - spot) / spot
        else:
            moneyness = 0.0
        otm_adj = 0.5 * moneyness  # 5% OTM → +2.5% spread

        spread_pct = self.base_spread_pct * (1.0 + vol_adj + inv_adj) + otm_adj

        return max(self.min_spread_pct, min(self.max_spread_pct, spread_pct))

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

        price, greeks = everlasting_price_and_greeks(
            S=spot, K=strike, sigma=sigma, r=self.r, f=self.f, option_type=option_type,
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
                margin_required=0.0,
                funding_rate_hourly=0.0,
            )

        spread_pct = self._compute_spread(price, sigma, strike, spot, option_type, asset)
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

        # funding
        fr = funding_rate(price, spot, strike, option_type)

        # margin for a long position (1 contract)
        margin_result = compute_position_margin(
            S=spot, K=strike, sigma=sigma, size=1.0,
            option_type=option_type, is_long=True, r=self.r, f=self.f,
        )

        return OptionQuote(
            asset=asset,
            strike=strike,
            option_type=option_type,
            bid=bid_out,
            ask=ask_out,
            mid=mid_out,
            iv=round(sigma, 4),
            greeks=greeks,
            margin_required=round(margin_result.initial_margin, 2),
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
