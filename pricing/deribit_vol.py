"""
Deribit external implied-vol fetcher.

Fetches BTC and ETH ATM implied volatility from Deribit's public API (no auth).
Used as the external variance anchor in our Paradex-style Mark IV computation:

    Mark Variance = median(EWMA_variance, external_variance)

Deribit public endpoints (no rate-limit issues at 1 req / 30s):
  GET https://www.deribit.com/api/v2/public/get_book_summary_by_currency
      ?currency=BTC&kind=option
  → returns mark_iv per instrument, from which we extract near-ATM expiries.

  GET https://www.deribit.com/api/v2/public/get_index_price
      ?index_name=btc_usd
  → current index (spot) price.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field

import httpx

logger = logging.getLogger(__name__)

DERIBIT_BASE = "https://www.deribit.com/api/v2/public"

# Map our asset symbols to Deribit currency codes
ASSET_TO_CURRENCY = {
    "BTC": "BTC",
    "ETH": "ETH",
}


@dataclass
class ExternalIV:
    """Per-asset external IV state."""
    atm_iv: float = 0.0          # most recent ATM IV (annualized, e.g. 0.42)
    surface: dict[float, float] = field(default_factory=dict)  # strike → iv
    updated_at: float = 0.0
    spot: float = 0.0


async def fetch_deribit_iv(asset: str = "BTC") -> ExternalIV | None:
    """
    Fetch ATM implied vol + strike-level IV surface from Deribit for an asset.

    Returns ExternalIV with atm_iv and a surface dict, or None on failure.
    Uses the nearest monthly expiry for the most liquid IV data.
    """
    currency = ASSET_TO_CURRENCY.get(asset)
    if not currency:
        return None

    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            # 1. Get index price
            idx_resp = await client.get(
                f"{DERIBIT_BASE}/get_index_price",
                params={"index_name": f"{currency.lower()}_usd"},
            )
            idx_data = idx_resp.json()
            spot = idx_data.get("result", {}).get("index_price", 0)
            if not spot or spot <= 0:
                logger.warning("[deribit_vol] No index price for %s", asset)
                return None

            # 2. Get book summaries for all options
            book_resp = await client.get(
                f"{DERIBIT_BASE}/get_book_summary_by_currency",
                params={"currency": currency, "kind": "option"},
            )
            book_data = book_resp.json()
            instruments = book_data.get("result", [])
            if not instruments:
                logger.warning("[deribit_vol] No instruments for %s", asset)
                return None

        # 3. Parse instruments — extract mark_iv by strike for nearest expiry
        #    Instrument names look like: BTC-25APR25-90000-C
        #    mark_iv is in annual % (e.g. 42.5 for 42.5%)
        now = time.time()
        expiry_instruments: dict[str, list[dict]] = {}

        for inst in instruments:
            name = inst.get("instrument_name", "")
            mark_iv = inst.get("mark_iv")
            if not mark_iv or mark_iv <= 0:
                continue
            parts = name.split("-")
            if len(parts) < 4:
                continue
            expiry_str = parts[1]
            expiry_instruments.setdefault(expiry_str, []).append(inst)

        # Pick the nearest expiry with sufficient instruments (>= 5)
        # Sort by expiry name (Deribit format: DDMMMYY)
        valid_expiries = [
            (exp, insts) for exp, insts in expiry_instruments.items()
            if len(insts) >= 5
        ]
        if not valid_expiries:
            # Fall back to any expiry
            valid_expiries = list(expiry_instruments.items())

        if not valid_expiries:
            return None

        # Use the first (nearest) expiry — Deribit sorts chronologically
        # Sort by number of instruments (most liquid first)
        valid_expiries.sort(key=lambda x: -len(x[1]))
        chosen_expiry, chosen_instruments = valid_expiries[0]

        # Build strike → IV map, find ATM
        surface: dict[float, float] = {}
        for inst in chosen_instruments:
            name = inst.get("instrument_name", "")
            mark_iv = inst.get("mark_iv", 0)
            if mark_iv <= 0:
                continue
            parts = name.split("-")
            try:
                strike = float(parts[2])
            except (IndexError, ValueError):
                continue
            iv_decimal = mark_iv / 100.0  # convert from % to decimal
            # Average call and put IV at same strike
            if strike in surface:
                surface[strike] = (surface[strike] + iv_decimal) / 2.0
            else:
                surface[strike] = iv_decimal

        if not surface:
            return None

        # Find ATM IV (strike closest to spot)
        atm_strike = min(surface.keys(), key=lambda k: abs(k - spot))
        atm_iv = surface[atm_strike]

        logger.info(
            "[deribit_vol] %s: spot=$%.0f, ATM IV=%.1f%% (strike=$%.0f, expiry=%s, %d strikes)",
            asset, spot, atm_iv * 100, atm_strike, chosen_expiry, len(surface),
        )

        return ExternalIV(
            atm_iv=atm_iv,
            surface=surface,
            updated_at=now,
            spot=spot,
        )

    except Exception as e:
        logger.warning("[deribit_vol] Failed to fetch %s IV: %s", asset, e)
        return None


def interpolate_external_iv(
    ext: ExternalIV,
    strike: float,
    spot: float,
) -> float | None:
    """
    Interpolate the external IV surface for a given strike.
    Returns the IV at the closest available strike, or linear interpolation
    between the two nearest strikes.
    """
    if not ext.surface or ext.atm_iv <= 0:
        return None

    strikes = sorted(ext.surface.keys())

    # Exact match
    if strike in ext.surface:
        return ext.surface[strike]

    # Below all strikes
    if strike <= strikes[0]:
        return ext.surface[strikes[0]]
    # Above all strikes
    if strike >= strikes[-1]:
        return ext.surface[strikes[-1]]

    # Linear interpolation between bracketing strikes
    for i in range(len(strikes) - 1):
        if strikes[i] <= strike <= strikes[i + 1]:
            lo, hi = strikes[i], strikes[i + 1]
            t = (strike - lo) / (hi - lo) if hi != lo else 0.5
            return ext.surface[lo] * (1 - t) + ext.surface[hi] * t

    return ext.atm_iv  # fallback
