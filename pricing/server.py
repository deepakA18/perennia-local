"""
Pricing microservice — wraps core/ math in a FastAPI server.

Endpoints:
  POST /price    — Single option price + greeks + funding + margin
  POST /chain    — All strikes for an asset
  POST /analyze  — Multi-leg strategy analysis

Zero changes to core/ — just HTTP access to existing pure functions.
"""

import sys
from pathlib import Path
from typing import Any, Literal

# Add the directory containing core/ to sys.path.
# Works both locally (pricing/ is under repo root) and in Docker (core/ copied to /app/core/).
_core_parent = Path(__file__).resolve().parent.parent
if (Path(__file__).resolve().parent / "core").is_dir():
    # Docker layout: /app/server.py + /app/core/
    _core_parent = Path(__file__).resolve().parent
sys.path.insert(0, str(_core_parent))

from fastapi import FastAPI  # noqa: E402
from pydantic import BaseModel  # noqa: E402

from core.black_scholes import bs_greeks, bs_price  # noqa: E402
from core.everlasting import everlasting_price_and_greeks, funding_rate  # noqa: E402
from core.margin import compute_position_margin  # noqa: E402
from core.strategies import analyze_strategy  # noqa: E402
from core.types import (  # noqa: E402
    DEFAULT_FUNDING_PERIOD,
    DEFAULT_RISK_FREE_RATE,
    Leg,
    OptionType,
    Side,
)
from core.vol_surface import VolSurface, generate_strikes  # noqa: E402

app = FastAPI(title="Perennia Pricing Service", version="0.1.0")


# ── Request models ──

class PriceRequest(BaseModel):
    asset: str = "BTC"
    strike: float
    spot: float
    vol: float
    option_type: Literal["call", "put"]
    rate: float = DEFAULT_RISK_FREE_RATE
    is_long: bool = True
    size: float = 1.0
    use_surface: bool = True   # apply smile/skew adjustments to vol
    call_oi: float = 0.0       # call open interest for smile
    put_oi: float = 0.0        # put open interest for smile
    funding_rate: float = 0.0  # perp funding rate for skew


class ChainRequest(BaseModel):
    asset: str = "BTC"
    spot: float
    vol: float
    strikes: list[float] | None = None
    rate: float = DEFAULT_RISK_FREE_RATE
    model: Literal["everlasting", "dated"] = "everlasting"
    tenor_days: float | None = None
    call_oi: float = 0.0
    put_oi: float = 0.0
    funding_rate: float = 0.0


class LegInput(BaseModel):
    strike: float
    option_type: Literal["call", "put"]
    is_long: bool
    size: float = 1.0


class AnalyzeRequest(BaseModel):
    legs: list[LegInput]
    spot: float
    vol: float
    rate: float = DEFAULT_RISK_FREE_RATE


# ── Endpoints ──

@app.post("/price")
async def price_option(req: PriceRequest) -> dict[str, Any]:
    """Price a single everlasting option with greeks, funding, and margin."""
    otype = OptionType(req.option_type)
    f = DEFAULT_FUNDING_PERIOD

    # Apply vol surface smile/skew if enabled (same model as /chain)
    sigma = req.vol
    if req.use_surface and req.spot > 0:
        surface = VolSurface()
        surface.ewma._variance = req.vol * req.vol
        surface.ewma._n_samples = surface.ewma.min_samples
        surface.update_funding_rate(req.funding_rate)
        surface.update_open_interest(req.call_oi, req.put_oi)
        sigma = surface.get_vol(req.strike, req.spot)

    price, greeks = everlasting_price_and_greeks(
        S=req.spot, K=req.strike, sigma=sigma,
        r=req.rate, f=f, option_type=otype,
    )

    fr = funding_rate(price, req.spot, req.strike, otype)

    margin_result = compute_position_margin(
        S=req.spot, K=req.strike, sigma=sigma,
        size=req.size, option_type=otype,
        is_long=req.is_long, r=req.rate, f=f,
    )

    return {
        "price": round(price, 6),
        "delta": round(greeks.delta, 6),
        "gamma": round(greeks.gamma, 8),
        "theta": round(greeks.theta, 6),
        "vega": round(greeks.vega, 6),
        "rho": round(greeks.rho, 6),
        "fundingRate": round(fr, 6),
        "margin": round(margin_result.initial_margin, 6),
        "iv": round(sigma, 4),
    }


@app.post("/chain")
async def price_chain(req: ChainRequest) -> list[dict[str, Any]]:
    """Price all strikes for an asset (full options chain)."""
    strikes = req.strikes or generate_strikes(req.spot)
    f = DEFAULT_FUNDING_PERIOD
    results = []
    model = req.model
    tenor_days = req.tenor_days if req.tenor_days is not None else 1.0
    tenor_years = max(tenor_days / 365.0, 1.0 / 8760.0)

    # Build a vol surface seeded with the input vol as base.
    # This produces per-strike vol with realistic smile/skew adjustments.
    surface = VolSurface()
    surface.ewma._variance = req.vol * req.vol
    surface.ewma._n_samples = surface.ewma.min_samples
    surface.update_funding_rate(req.funding_rate)
    surface.update_open_interest(req.call_oi, req.put_oi)  # mark as ready

    for K in strikes:
        # Per-strike vol from the smile model
        strike_vol = surface.get_vol(K, req.spot) if req.spot > 0 else req.vol

        for otype in [OptionType.CALL, OptionType.PUT]:
            if model == "dated":
                price = bs_price(
                    S=req.spot, K=K, T=tenor_years, sigma=strike_vol,
                    r=req.rate, option_type=otype,
                )
                greeks = bs_greeks(
                    S=req.spot, K=K, T=tenor_years, sigma=strike_vol,
                    r=req.rate, option_type=otype,
                )
                fr = 0.0
            else:
                price, greeks = everlasting_price_and_greeks(
                    S=req.spot, K=K, sigma=strike_vol,
                    r=req.rate, f=f, option_type=otype,
                )
                fr = funding_rate(price, req.spot, K, otype)

            margin_result = compute_position_margin(
                S=req.spot, K=K, sigma=strike_vol,
                size=1.0, option_type=otype,
                is_long=True, r=req.rate, f=f,
            )

            results.append({
                "strike": K,
                "optionType": otype.value,
                "price": round(price, 6),
                "delta": round(greeks.delta, 6),
                "gamma": round(greeks.gamma, 8),
                "theta": round(greeks.theta, 6),
                "vega": round(greeks.vega, 6),
                "fundingRate": round(fr, 6),
                "margin": round(margin_result.initial_margin, 6),
                "mid": round(price, 2),
                "iv": round(strike_vol, 4),
            })

    return results


@app.post("/analyze")
async def analyze(req: AnalyzeRequest) -> dict[str, Any]:
    """Analyze a multi-leg strategy."""
    legs = [
        Leg(
            strike=leg.strike,
            option_type=OptionType(leg.option_type),
            side=Side.LONG if leg.is_long else Side.SHORT,
            size=leg.size,
        )
        for leg in req.legs
    ]

    analysis = analyze_strategy(S=req.spot, sigma=req.vol, legs=legs, r=req.rate)

    return {
        "maxLoss": round(analysis.max_loss, 2) if analysis.max_loss is not None else None,
        "maxProfit": round(analysis.max_profit, 2) if analysis.max_profit is not None else None,
        "breakevens": [round(b, 2) for b in analysis.breakevens],
        "netDelta": round(analysis.net_greeks.delta, 6),
        "netGamma": round(analysis.net_greeks.gamma, 8),
        "netTheta": round(analysis.net_greeks.theta, 4),
        "netVega": round(analysis.net_greeks.vega, 4),
        "payoffCurve": [
            {"spot": round(s, 2), "pnl": round(p, 4)}
            for s, p in analysis.payoff_points[::5]
        ],
        "marginRequired": round(analysis.margin_required, 2),
        "definedRisk": analysis.max_loss is not None,
    }


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok", "service": "pricing"}


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=9000)
