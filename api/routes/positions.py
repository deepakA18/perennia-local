"""Positions routes — list, detail, greeks, hedge status, risk, trades.

Port of backend/src/routes/positions.ts.
"""

from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

import engine.state as state
from api.auth import AuthError, require_authorized_user, resolve_requested_user
from api.lib.serializers import (
    serialize_hedge_status,
    serialize_position,
    serialize_position_detail,
    serialize_trade,
)

logger = logging.getLogger(__name__)

router = APIRouter()


@router.get("/positions")
async def list_positions(request: Request, user: str | None = None) -> Any:
    """List open positions for a user (or all if admin)."""
    comp = request.app.state.components

    try:
        resolved_user = await resolve_requested_user(request, user)
    except AuthError as e:
        return JSONResponse(status_code=e.status_code, content={"code": e.code, "message": str(e)})

    positions = await comp.options_book.get_all_positions(resolved_user)

    # The TS serializer converts each position dict; the Python options_book
    # already returns dicts with the right shape, but we re-serialize via
    # serialize_position for format parity (serialize_position expects an object
    # with attributes, not a dict). Since options_book returns dicts, convert:
    import types as _t
    serialized = []
    for p in positions:
        obj = _t.SimpleNamespace(**p)
        serialized.append(serialize_position(obj))

    return {"positions": serialized, "count": len(serialized)}


@router.get("/positions/{position_id}")
async def get_position_detail(request: Request, position_id: str) -> Any:
    """Get detailed position info including funding history."""
    comp = request.app.state.components

    detail = await comp.options_book.get_position_detail(position_id)
    if not detail:
        return JSONResponse(
            status_code=404,
            content={"code": "position_not_found", "message": "Position not found"},
        )

    try:
        await require_authorized_user(request, detail["user"])
    except AuthError as e:
        return JSONResponse(status_code=e.status_code, content={"code": e.code, "message": str(e)})

    # Convert dict to namespace for serialize_position_detail
    import types as _t
    funding_events = detail.pop("funding_history", [])
    obj = _t.SimpleNamespace(**detail)
    event_objs = [_t.SimpleNamespace(**e) for e in funding_events]
    return serialize_position_detail(obj, event_objs)


@router.get("/portfolio/greeks")
async def portfolio_greeks(
    request: Request,
    user: str | None = None,
    asset: str | None = None,
) -> Any:
    """Aggregate greeks across all open positions."""
    comp = request.app.state.components

    try:
        resolved_user = await resolve_requested_user(request, user)
    except AuthError as e:
        return JSONResponse(status_code=e.status_code, content={"code": e.code, "message": str(e)})

    greeks = await comp.options_book.get_portfolio_greeks(resolved_user, asset)
    # options_book already returns dict with {net_delta, net_gamma, net_theta, net_vega, position_count}
    return greeks


@router.get("/hedge/status")
async def hedge_status(request: Request, symbol: str = "BTC") -> Any:
    """Current hedge status: target delta, actual perp position, deficit."""
    comp = request.app.state.components
    if comp.hedge_engine is None:
        return JSONResponse(
            status_code=503,
            content={"code": "hedge_unavailable", "message": "Hedge engine unavailable"},
        )
    status = await comp.hedge_engine.get_hedge_status(symbol)
    return serialize_hedge_status(status)


@router.get("/risk/summary")
async def risk_summary(request: Request) -> Any:
    """Current risk engine status."""
    comp = request.app.state.components
    return await comp.risk_engine.get_risk_summary()


@router.get("/trades")
async def list_trades(
    request: Request,
    user: str | None = None,
    asset: str | None = None,
    limit: str | None = None,
) -> Any:
    """List closed positions (trades) for a user."""
    if not user:
        return JSONResponse(
            status_code=400,
            content={"code": "missing_user", "message": "user query param is required"},
        )

    try:
        authorized_user = (await require_authorized_user(request, user)) or user
    except AuthError as e:
        return JSONResponse(status_code=e.status_code, content={"code": e.code, "message": str(e)})

    parsed_limit = 50
    if limit:
        try:
            parsed_limit = min(int(limit), 200)
        except (ValueError, TypeError):
            parsed_limit = 50

    trades = await state.get_closed_positions(
        user=authorized_user,
        asset=asset,
        limit=parsed_limit,
    )

    return {"trades": [serialize_trade(t) for t in trades], "count": len(trades)}
