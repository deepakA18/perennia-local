"""Strategies routes — multi-leg analysis.

Port of backend/src/routes/strategies.ts.
"""

from __future__ import annotations

import logging
from typing import Any, Literal

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from core.strategies import analyze_strategy
from core.types import Leg, OptionType, Side

logger = logging.getLogger(__name__)

router = APIRouter()


# ── Request bodies ──


class LegInput(BaseModel):
    strike: float
    option_type: Literal["call", "put"]
    side: Literal["long", "short", "buy", "sell"]
    size: float = 1.0


class StrategyBody(BaseModel):
    asset: str = "BTC"
    legs: list[LegInput] = Field(min_length=1)


# ── Routes ──


@router.post("/strategy/analyze")
async def analyze(request: Request, body: StrategyBody) -> Any:
    """Analyze a multi-leg strategy: payoff curve, net greeks, max loss/profit, breakevens."""
    comp = request.app.state.components

    spot = comp._spot_prices.get(body.asset)
    if spot is None:
        return JSONResponse(
            status_code=503,
            content={"code": "stale_market_data", "message": "Live market data unavailable"},
        )

    vol = comp._get_vol_surface(body.asset).get_vol(spot, spot)
    if vol is None:
        return JSONResponse(
            status_code=503,
            content={"code": "vol_unavailable", "message": "Realized vol not yet computed for this asset"},
        )

    legs = [
        Leg(
            strike=leg.strike,
            option_type=OptionType(leg.option_type),
            side=Side("long" if leg.side in ("long", "buy") else "short"),
            size=leg.size,
        )
        for leg in body.legs
    ]

    try:
        analysis = analyze_strategy(S=spot, sigma=vol, legs=legs)
        return {
            "asset": body.asset,
            "spot": spot,
            "iv": round(vol, 4),
            "max_loss": analysis.max_loss,
            "max_profit": analysis.max_profit,
            "breakevens": list(analysis.breakevens) if analysis.breakevens else [],
            "margin_required": analysis.margin_required or 0,
            "payoff_curve": [
                {"spot": round(s, 2), "pnl": round(pnl, 4)}
                for s, pnl in analysis.payoff_points
            ] if analysis.payoff_points else [],
            "legs": [
                {
                    "strike": leg.strike,
                    "option_type": leg.option_type,
                    "side": leg.side,
                    "size": leg.size,
                }
                for leg in body.legs
            ],
            "net_greeks": {
                "delta": analysis.net_greeks.delta if analysis.net_greeks else 0,
                "gamma": analysis.net_greeks.gamma if analysis.net_greeks else 0,
                "theta": analysis.net_greeks.theta if analysis.net_greeks else 0,
                "vega": analysis.net_greeks.vega if analysis.net_greeks else 0,
            },
        }
    except Exception as exc:
        logger.error("Strategy analysis failed: %s", exc)
        return JSONResponse(
            status_code=500,
            content={"code": "analysis_failed", "message": "Strategy analysis unavailable"},
        )
