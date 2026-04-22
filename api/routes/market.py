"""Market data routes — prices, snapshot, orderbook.

Port of backend/src/routes/market.ts.
"""

from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

logger = logging.getLogger(__name__)

router = APIRouter()


@router.get("/market/prices")
async def prices(request: Request) -> dict[str, Any]:
    """Current spot prices for all active assets."""
    comp = request.app.state.components
    return {"prices": comp.get_spot_prices()}


@router.get("/market/snapshot")
async def snapshot(request: Request, asset: str = "BTC") -> dict[str, Any]:
    """Spot price, vol, and last-update timestamp for a single asset."""
    comp = request.app.state.components
    spot = comp._spot_prices.get(asset)
    vol = comp._get_vol_surface(asset).get_vol(spot, spot) if spot is not None else None
    last_update_ts = comp._spot_updated_at.get(asset)
    return {
        "asset": asset,
        "spot": spot,
        "vol": vol,
        "lastUpdateTs": last_update_ts,
    }


@router.get("/market/orderbook")
async def orderbook(request: Request, symbol: str = "BTC") -> Any:
    """Spot orderbook (proxied from exchange)."""
    comp = request.app.state.components
    if not comp.exchange_client:
        return JSONResponse(
            status_code=503,
            content={"code": "exchange_unavailable", "message": "Exchange not connected"},
        )
    try:
        ob = await comp.exchange_client.get_orderbook(symbol)
        bids = ob.bids[:10] if ob.bids else []
        asks = ob.asks[:10] if ob.asks else []
        if bids and asks:
            mid = (bids[0].price + asks[0].price) / 2
        else:
            mid = None
        return {
            "symbol": ob.symbol,
            "mid": mid,
            "bids": [[level.price, level.size] for level in bids],
            "asks": [[level.price, level.size] for level in asks],
        }
    except Exception as exc:
        logger.error("Orderbook fetch failed: %s", exc)
        return JSONResponse(
            status_code=500,
            content={"code": "orderbook_error", "message": "Orderbook unavailable"},
        )
