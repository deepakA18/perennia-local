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

Audit-fix layout:
  fetch_deribit_iv         — public entry; retry loop with exponential backoff
  _fetch_deribit_iv_once   — single attempt; raises retryable httpx errors
  _parse_deribit_response  — pure parsing of (spot, instruments) → ExternalIV
  _parse_deribit_expiry    — pure DDMMMYY → datetime
"""

from __future__ import annotations

import asyncio
import logging
import random
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

import httpx

logger = logging.getLogger(__name__)

DERIBIT_BASE = "https://www.deribit.com/api/v2/public"

# Map our asset symbols to Deribit currency codes
ASSET_TO_CURRENCY = {
    "BTC": "BTC",
    "ETH": "ETH",
}

# Retry policy for transient HTTP errors. 3 attempts with 0.5s base and
# exponential backoff + jitter — bounded enough to fit inside the 30s
# polling cycle without piling up.
_MAX_RETRIES = 3
_BASE_RETRY_DELAY = 0.5

# Minimum instruments at an expiry for it to be considered usable. Below
# this we either fall back to whatever's available or return None.
MIN_INSTRUMENTS_PER_EXPIRY = 5
# Minimum strikes in the final surface. Below this, interpolation is
# unreliable and we'd rather fall back to internal-only than give the
# vol blender a degenerate signal.
MIN_STRIKES = 3


@dataclass
class ExternalIV:
    """Per-asset external IV state."""
    atm_iv: float = 0.0          # most recent ATM IV (annualized, e.g. 0.42)
    surface: dict[float, float] = field(default_factory=dict)  # strike → iv
    updated_at: float = 0.0
    spot: float = 0.0


def _parse_deribit_expiry(expiry_str: str) -> datetime | None:
    """Deribit instrument names use DDMMMYY (e.g. '25APR25' → 2025-04-25).

    Returns None on bad format (caller should skip the expiry). The
    parsed datetime is naive (no tz) — fine for relative ordering.
    """
    try:
        return datetime.strptime(expiry_str, "%d%b%y")
    except ValueError:
        return None


def _select_expiry(
    expiry_instruments: dict[str, list[dict[str, Any]]],
    *,
    now: datetime | None = None,
) -> tuple[str, list[dict[str, Any]]] | None:
    """Pick the SHORTEST-dated expiry that has at least
    MIN_INSTRUMENTS_PER_EXPIRY instruments.

    Audit fix: previously sorted by instrument count desc and picked
    the most-liquid expiry — typically a 1-3 month monthly. For an
    everlasting option with ~2hr equivalent DTE, monthly IV materially
    differs from short-tenor IV during contango/backwardation regimes.
    Picking the shortest sufficiently-liquid expiry better matches the
    instrument's effective tenor.

    Falls back to the most-liquid expiry only when NO expiry meets the
    minimum-instruments threshold (so a thin-but-fresh book doesn't
    blank out the external feed entirely).
    """
    if not expiry_instruments:
        return None

    cur = now or datetime.utcnow()

    # Bucket A: expiries with ≥ MIN_INSTRUMENTS_PER_EXPIRY AND parseable date
    # AND in the future (defensive — Deribit shouldn't return expired,
    # but if it did we'd want to skip).
    dated: list[tuple[datetime, str, list[dict[str, Any]]]] = []
    for exp_str, insts in expiry_instruments.items():
        if len(insts) < MIN_INSTRUMENTS_PER_EXPIRY:
            continue
        exp_dt = _parse_deribit_expiry(exp_str)
        if exp_dt is None or exp_dt < cur:
            continue
        dated.append((exp_dt, exp_str, insts))

    if dated:
        dated.sort(key=lambda x: x[0])  # ascending: shortest-dated first
        _, exp_str, insts = dated[0]
        return exp_str, insts

    # Bucket B: nothing meets the liquidity threshold — fall back to the
    # most-liquid available expiry. Avoids returning None when partial
    # data is still better than nothing (the blend's winsorize already
    # bounds bad-source influence).
    fallback = sorted(expiry_instruments.items(), key=lambda x: -len(x[1]))
    if fallback:
        return fallback[0]
    return None


def _parse_deribit_response(
    spot: float, instruments: list[dict[str, Any]],
) -> ExternalIV | None:
    """Pure parsing: bucket instruments by expiry, pick the right one,
    build the surface, derive ATM IV. No I/O. Tested directly with
    synthetic data."""
    expiry_instruments: dict[str, list[dict[str, Any]]] = {}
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

    selection = _select_expiry(expiry_instruments)
    if selection is None:
        return None
    chosen_expiry, chosen_instruments = selection

    # Build strike → IV map. Same strike from a call and put gets averaged
    # (put-call parity → same IV in theory; small differences smooth out).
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
        iv_decimal = mark_iv / 100.0
        if strike in surface:
            surface[strike] = (surface[strike] + iv_decimal) / 2.0
        else:
            surface[strike] = iv_decimal

    if len(surface) < MIN_STRIKES:
        logger.warning(
            "[deribit_vol] Surface has %d strikes (< MIN_STRIKES=%d); rejecting",
            len(surface), MIN_STRIKES,
        )
        return None

    atm_strike = min(surface.keys(), key=lambda k: abs(k - spot))
    atm_iv = surface[atm_strike]

    logger.info(
        "[deribit_vol] spot=$%.0f, ATM IV=%.1f%% (strike=$%.0f, expiry=%s, %d strikes)",
        spot, atm_iv * 100, atm_strike, chosen_expiry, len(surface),
    )

    return ExternalIV(
        atm_iv=atm_iv,
        surface=surface,
        updated_at=time.time(),
        spot=spot,
    )


async def _fetch_deribit_iv_once(asset: str, currency: str) -> ExternalIV | None:
    """Single attempt. Raises httpx.* on retryable errors so the caller's
    retry loop catches them. Returns None on non-retryable "no data"
    cases (Deribit returned empty or unusable payload — no point
    retrying)."""
    async with httpx.AsyncClient(timeout=10.0) as client:
        idx_resp = await client.get(
            f"{DERIBIT_BASE}/get_index_price",
            params={"index_name": f"{currency.lower()}_usd"},
        )
        # Surface 4xx/5xx as exceptions so retry loop can handle them.
        # Without this, a 429 rate-limit returns an error JSON that we'd
        # silently parse as "no spot" and return None — masquerading
        # transient failures as "no data".
        idx_resp.raise_for_status()
        idx_data = idx_resp.json()
        spot = idx_data.get("result", {}).get("index_price", 0)
        if not spot or spot <= 0:
            logger.warning("[deribit_vol] No index price for %s", asset)
            return None

        book_resp = await client.get(
            f"{DERIBIT_BASE}/get_book_summary_by_currency",
            params={"currency": currency, "kind": "option"},
        )
        book_resp.raise_for_status()
        book_data = book_resp.json()
        instruments = book_data.get("result", [])
        if not instruments:
            logger.warning("[deribit_vol] No instruments for %s", asset)
            return None

    # Parsing happens outside the http context — pure CPU work.
    return _parse_deribit_response(spot, instruments)


def _format_exc(e: BaseException) -> str:
    """Compact exception identifier for logs: class name plus key context.

    For HTTPStatusError (and anything else carrying a `response` with a
    `status_code`), includes the status — operators can distinguish 429
    rate-limit (need backoff tuning) from 5xx (Deribit down) from 4xx
    (bug in our request) without scraping stack traces.
    """
    name = type(e).__name__
    response = getattr(e, "response", None)
    if response is not None and hasattr(response, "status_code"):
        return f"{name}({response.status_code})"
    return name


async def fetch_deribit_iv(asset: str = "BTC") -> ExternalIV | None:
    """Fetch ATM implied vol + strike-level IV surface from Deribit.

    Retries up to _MAX_RETRIES times on transient httpx errors with
    exponential backoff + jitter. Non-retryable errors (parse errors,
    missing data) return None immediately — no point retrying when the
    payload is the problem.

    Each failure log includes the exception type (and HTTP status when
    available) so operators can tell rate-limit from server-down without
    inspecting stack traces.
    """
    currency = ASSET_TO_CURRENCY.get(asset)
    if not currency:
        return None

    last_retryable: Exception | None = None
    for attempt in range(_MAX_RETRIES):
        try:
            return await _fetch_deribit_iv_once(asset, currency)
        except (
            httpx.TimeoutException,
            httpx.HTTPStatusError,
            httpx.RequestError,
        ) as e:
            last_retryable = e
            if attempt < _MAX_RETRIES - 1:
                # Exponential backoff with jitter to avoid thundering herd
                # if we're ever called from multiple coroutines (today: not).
                delay = _BASE_RETRY_DELAY * (2 ** attempt) + random.uniform(
                    0, _BASE_RETRY_DELAY,
                )
                logger.debug(
                    "[deribit_vol] %s attempt %d/%d for %s failed (%s); "
                    "retrying in %.2fs",
                    asset, attempt + 1, _MAX_RETRIES, asset,
                    _format_exc(e), delay,
                )
                await asyncio.sleep(delay)
        except Exception as e:
            # Non-retryable: bad payload, parse error, etc. Retrying
            # won't help — bail.
            logger.warning(
                "[deribit_vol] Non-retryable %s fetching %s IV: %s",
                _format_exc(e), asset, e,
            )
            return None

    logger.warning(
        "[deribit_vol] Failed to fetch %s IV after %d attempts; final %s: %s",
        asset, _MAX_RETRIES, _format_exc(last_retryable), last_retryable,
    )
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
