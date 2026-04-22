"""Funding routes — current rates, projected payments, history.

Port of backend/src/routes/funding.ts.
"""

from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

import engine.state as state
from api.auth import AuthError, require_authorized_user

logger = logging.getLogger(__name__)

router = APIRouter()


@router.get("/funding/current")
async def current_funding(request: Request, asset: str = "BTC") -> dict[str, Any]:
    """Current funding rates for active strikes."""
    comp = request.app.state.components

    spot = comp._spot_prices.get(asset)
    vol = comp._get_vol_surface(asset).get_vol(spot, spot) if spot is not None else None

    if spot is None or vol is None:
        return {
            "asset": asset,
            "spot": spot,
            "next_settlement_in": round(comp.funding_engine.seconds_until_next_settlement),
            "rates": [],
        }

    quotes = comp.quote_engine.quote_chain(asset, spot)
    return {
        "asset": asset,
        "spot": spot,
        "next_settlement_in": round(comp.funding_engine.seconds_until_next_settlement),
        "rates": [
            {
                "strike": q.strike,
                "option_type": q.option_type.value if hasattr(q.option_type, "value") else q.option_type,
                "hourly_rate": q.funding_rate_hourly,
                "daily_rate": round(q.funding_rate_hourly * 24, 4),
            }
            for q in quotes
        ],
    }


@router.get("/funding/projected/{position_id}")
async def projected_funding(request: Request, position_id: str) -> Any:
    """Projected next funding payment for a position."""
    comp = request.app.state.components

    pos = await state.get_position(position_id)
    if not pos or pos.status != "open":
        return JSONResponse(
            status_code=404,
            content={"code": "position_not_found", "message": "Position not found or closed"},
        )

    try:
        await require_authorized_user(request, pos.user)
    except AuthError as e:
        return JSONResponse(status_code=e.status_code, content={"code": e.code, "message": str(e)})

    spot = comp._spot_prices.get(pos.asset)
    if spot is None:
        return JSONResponse(
            status_code=503,
            content={"code": "stale_market_data", "message": "Live market data unavailable"},
        )

    vol = comp._get_vol_surface(pos.asset).get_vol(spot, spot)
    if vol is None:
        return JSONResponse(
            status_code=503,
            content={"code": "vol_unavailable", "message": "Realized vol not yet computed for this asset"},
        )

    projected = await comp.funding_engine.projected_funding(position_id, spot, vol)
    return {
        "position_id": position_id,
        "projected_payment": round(projected, 4),
        "direction": "pay" if projected > 0 else "receive",
        "accumulated_total": round(pos.accumulated_funding, 4),
        "next_settlement_in": round(comp.funding_engine.seconds_until_next_settlement),
    }


@router.get("/funding/history/{position_id}")
async def funding_history(request: Request, position_id: str) -> Any:
    """Funding payment history for a position."""
    position = await state.get_position(position_id)
    if not position:
        return JSONResponse(
            status_code=404,
            content={"code": "position_not_found", "message": "Position not found"},
        )

    try:
        await require_authorized_user(request, position.user)
    except AuthError as e:
        return JSONResponse(status_code=e.status_code, content={"code": e.code, "message": str(e)})

    events = await state.get_funding_history(position_id)
    return {
        "position_id": position_id,
        "total_paid": round(sum(e.payment for e in events), 4),
        "event_count": len(events),
        "events": [
            {
                "mark_twap": e.mark_twap,
                "spot": e.spot_at_settlement,
                "payoff": e.payoff,
                "rate": e.funding_rate,
                "payment": e.payment,
                "settled_at": e.settled_at,
            }
            for e in events
        ],
    }
