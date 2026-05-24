"""Options routes — chain quotes, open/close positions, orders.

Port of backend/src/routes/options.ts.
"""

from __future__ import annotations

import logging
from typing import Any, Literal

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

import engine.state as state
from api.auth import AuthError, require_authorized_user
from api.lib.serializers import serialize_order, serialize_quote
from engine.options_book import TradeError
from engine.risk_engine import RiskConfig

logger = logging.getLogger(__name__)

router = APIRouter()
MAX_POSITION_SIZE = RiskConfig().max_size_per_position


# ── Request bodies ──


class OpenPositionBody(BaseModel):
    user: str
    asset: str = "BTC"
    strike: float = Field(gt=0, le=10_000_000)
    option_type: Literal["call", "put"]
    is_long: bool = True
    size: float = Field(gt=0, le=MAX_POSITION_SIZE)


class ClosePositionBody(BaseModel):
    position_id: str


class CloseAllPositionsBody(BaseModel):
    user: str
    position_ids: list[str] | None = None


class SubmitOrderBody(BaseModel):
    user: str
    asset: str = "BTC"
    strike: float = Field(gt=0, le=10_000_000)
    option_type: Literal["call", "put"]
    is_long: bool = True
    size: float = Field(gt=0, le=MAX_POSITION_SIZE)
    order_type: Literal["market", "limit", "stop", "stop_limit"]
    duration: Literal["GTC", "IOC", "FOK", "Day"] = "GTC"
    limit_price: float | None = None
    stop_price: float | None = None


class PrecheckLeg(BaseModel):
    asset: str = "BTC"
    strike: float = Field(gt=0, le=10_000_000)
    option_type: Literal["call", "put"]
    is_long: bool = True
    size: float = Field(gt=0, le=MAX_POSITION_SIZE)
    order_type: Literal["market", "limit", "stop", "stop_limit"]
    duration: Literal["GTC", "IOC", "FOK", "Day"] = "GTC"
    limit_price: float | None = None
    stop_price: float | None = None


class PrecheckBatchBody(BaseModel):
    user: str
    legs: list[PrecheckLeg] = Field(min_length=1, max_length=20)


class SubmitStrategyBody(BaseModel):
    """Atomic multi-leg submit. All legs accepted or none — no orphans."""

    user: str
    legs: list[PrecheckLeg] = Field(min_length=1, max_length=20)


# ── Chain helpers ──

ChainPeriod = Literal["EV", "1D", "7D", "30D"]


def _parse_period(raw: str | None) -> ChainPeriod:
    if not raw:
        return "EV"
    value = raw.upper()
    if value in ("1D", "7D", "30D"):
        return value  # type: ignore[return-value]
    return "EV"


def _parse_strike_count(raw: str | None) -> int:
    if not raw:
        return 11
    if raw.lower() == "all":
        return 61
    try:
        n = int(raw)
    except ValueError:
        return 11
    return min(81, max(5, n))


def _strike_step_for_period(spot: float, period: ChainPeriod) -> float:
    pct_map = {"1D": 0.015, "7D": 0.03, "30D": 0.05, "EV": 0.07}
    pct = pct_map.get(period, 0.07)
    raw = spot * pct

    if spot >= 10_000:
        base = 250.0
    elif spot >= 1_000:
        base = 50.0
    elif spot >= 100:
        base = 5.0
    elif spot >= 10:
        base = 1.0
    else:
        base = 0.5

    min_step = max(base, raw)
    return max(base, round(min_step / base) * base)


def _build_strikes(spot: float, count: int, period: ChainPeriod) -> list[float]:
    safe_count = min(81, max(5, count))
    step = _strike_step_for_period(spot, period)
    center_idx = max(1, round(spot / step))
    strikes: list[float] = []

    radius = 0
    while len(strikes) < safe_count and radius < safe_count * 4:
        low_idx = center_idx - radius
        high_idx = center_idx + radius

        if radius == 0:
            strikes.append(center_idx * step)
        else:
            if low_idx > 0:
                strikes.append(low_idx * step)
            if high_idx > 0:
                strikes.append(high_idx * step)
        radius += 1

    return sorted(set(strikes))[:safe_count]


# ── Flatten OptionQuote for serializer ──


def _flatten_quote(q: Any) -> Any:
    """Wrap a core.types.OptionQuote so the serializer can access flat delta/gamma/theta/vega."""
    if hasattr(q, "delta"):
        return q  # already flat
    # OptionQuote from core.types has greeks as a nested Greeks object
    import types as _t
    ns = _t.SimpleNamespace(**{
        "strike": q.strike,
        "option_type": q.option_type.value if hasattr(q.option_type, "value") else q.option_type,
        "bid": q.bid,
        "ask": q.ask,
        "mid": q.mid,
        "iv": q.iv,
        "delta": q.greeks.delta if hasattr(q, "greeks") else 0,
        "gamma": q.greeks.gamma if hasattr(q, "greeks") else 0,
        "theta": q.greeks.theta if hasattr(q, "greeks") else 0,
        "vega": q.greeks.vega if hasattr(q, "greeks") else 0,
        "margin_required": getattr(q, "margin_required", 0),
        "funding_rate_hourly": getattr(q, "funding_rate_hourly", 0),
        "bid_iv": getattr(q, "bid_iv", None),
        "ask_iv": getattr(q, "ask_iv", None),
        "bid_size": getattr(q, "bid_size", 0),
        "ask_size": getattr(q, "ask_size", 0),
        "bid_residual_premium": getattr(q, "bid_residual_premium", 0),
        "ask_residual_premium": getattr(q, "ask_residual_premium", 0),
        "bid_gamma_premium": getattr(q, "bid_gamma_premium", 0),
        "ask_gamma_premium": getattr(q, "ask_gamma_premium", 0),
        "bid_vega_premium": getattr(q, "bid_vega_premium", 0),
        "ask_vega_premium": getattr(q, "ask_vega_premium", 0),
    })
    return ns


# ── Routes ──


@router.get("/options/config")
async def get_options_config() -> Any:
    """Trading limits the UI needs to pre-validate orders before submission."""
    cfg = RiskConfig()
    return {
        "max_size_per_position": cfg.max_size_per_position,
        "max_positions_per_user": cfg.max_positions_per_user,
    }


@router.get("/options/chain")
async def get_options_chain(
    request: Request,
    asset: str = "BTC",
    period: str | None = None,
    strike_count: str | None = None,
) -> dict[str, Any]:
    """Full options chain with bid/ask, greeks, OI, and volume."""
    comp = request.app.state.components
    parsed_period = _parse_period(period)
    parsed_count = _parse_strike_count(strike_count)

    spot = comp._spot_prices.get(asset)
    if spot is None:
        return {"asset": asset, "spot": None, "strikes": [], "quotes": []}

    vol = comp._get_vol_surface(asset).get_vol(spot, spot)
    if vol is None:
        return {"asset": asset, "spot": spot, "strikes": [], "quotes": []}

    strikes = _build_strikes(spot, parsed_count, parsed_period)
    quotes = comp.quote_engine.quote_chain(asset, spot, strikes)

    oi_map = await state.get_oi_by_strike(asset)
    volume_map = await state.get_volume_24h_by_strike(asset)

    return {
        "asset": asset,
        "spot": spot,
        "strikes": strikes,
        "quotes": [
            serialize_quote(
                _flatten_quote(q),
                open_interest=oi_map.get(
                    f"{q.strike}:{q.option_type.value if hasattr(q.option_type, 'value') else q.option_type}",
                    0,
                ),
                volume_24h=volume_map.get(
                    f"{q.strike}:{q.option_type.value if hasattr(q.option_type, 'value') else q.option_type}",
                    0,
                ),
            )
            for q in quotes
        ],
    }


@router.get("/options/strikes")
async def get_strikes(
    request: Request,
    asset: str = "BTC",
    period: str | None = None,
    strike_count: str | None = None,
) -> dict[str, Any]:
    """Strike ladder for an asset."""
    comp = request.app.state.components
    parsed_period = _parse_period(period)
    parsed_count = _parse_strike_count(strike_count)

    spot = comp._spot_prices.get(asset)
    if spot is None:
        return {"asset": asset, "spot": None, "strikes": []}

    strikes = _build_strikes(spot, parsed_count, parsed_period)
    return {"asset": asset, "spot": spot, "strikes": strikes}


@router.post("/option/open")
async def open_position(request: Request, body: OpenPositionBody) -> Any:
    """Open a new option position."""
    comp = request.app.state.components

    try:
        user = (await require_authorized_user(request, body.user)) or body.user
    except AuthError as e:
        return JSONResponse(status_code=e.status_code, content={"code": e.code, "message": str(e)})

    # Staleness check
    snapshot = comp.get_market_snapshot(body.asset, stale_after=comp.quote_ttl_seconds)
    if snapshot.is_stale or snapshot.spot is None:
        if snapshot.age is None:
            detail = f"No {body.asset} price feed available"
        else:
            detail = f"{body.asset} spot is {snapshot.age:.1f}s old (max {comp.quote_ttl_seconds:.0f}s)"
        return JSONResponse(
            status_code=503,
            content={
                "code": "stale_market_data",
                "message": f"Live market data unavailable or stale — {detail}",
                "asset": body.asset,
                "age_seconds": round(snapshot.age, 2) if snapshot.age is not None else None,
                "threshold_seconds": comp.quote_ttl_seconds,
            },
        )
    spot = snapshot.spot

    if comp.risk_engine.is_halted:
        return JSONResponse(
            status_code=409,
            content={"code": "trading_halted", "message": "Trading halted by volatility circuit breaker"},
        )

    try:
        await comp.risk_engine.refresh_account_state(user, comp.get_spot_prices())

        vol = comp._get_vol_surface(body.asset).get_vol(spot, spot)
        if vol is None:
            return JSONResponse(
                status_code=503,
                content={"code": "vol_unavailable", "message": "Realized vol not yet computed for this asset"},
            )

        from core.types import OptionType
        quote = comp.quote_engine.quote(body.asset, body.strike, spot, OptionType(body.option_type), round_prices=False)
        execution_mark = quote.ask if body.is_long else quote.bid

        return await comp.options_book.open_position(
            user=user,
            asset=body.asset,
            strike=body.strike,
            option_type=body.option_type,
            is_long=body.is_long,
            size=body.size,
            spot=spot,
            sigma=vol,
            execution_mark=execution_mark,
        )
    except TradeError as exc:
        return JSONResponse(status_code=exc.status_code, content={"code": exc.code, "message": exc.detail})


@router.post("/option/close")
async def close_position(request: Request, body: ClosePositionBody) -> Any:
    """Close an existing option position."""
    comp = request.app.state.components

    pos = await state.get_position(body.position_id)
    if not pos:
        return JSONResponse(
            status_code=404,
            content={"code": "position_not_found", "message": "Position not found"},
        )

    try:
        await require_authorized_user(request, pos.user)
    except AuthError as e:
        return JSONResponse(status_code=e.status_code, content={"code": e.code, "message": str(e)})

    # Staleness check
    snapshot = comp.get_market_snapshot(pos.asset, stale_after=comp.quote_ttl_seconds)
    if snapshot.is_stale or snapshot.spot is None:
        if snapshot.age is None:
            detail = f"No {pos.asset} price feed available"
        else:
            detail = f"{pos.asset} spot is {snapshot.age:.1f}s old (max {comp.quote_ttl_seconds:.0f}s)"
        return JSONResponse(
            status_code=503,
            content={
                "code": "stale_market_data",
                "message": f"Live market data unavailable or stale — {detail}",
                "asset": pos.asset,
                "age_seconds": round(snapshot.age, 2) if snapshot.age is not None else None,
                "threshold_seconds": comp.quote_ttl_seconds,
            },
        )

    try:
        return await comp.options_book.close_position(
            position_id=body.position_id,
            spot=snapshot.spot,
            reason="user_close",
        )
    except TradeError as exc:
        return JSONResponse(status_code=exc.status_code, content={"code": exc.code, "message": exc.detail})


@router.post("/option/positions/close-all")
async def close_all_positions(request: Request, body: CloseAllPositionsBody) -> Any:
    """Bulk close every open position (or a chosen subset) for one user.

    Best-effort: returns per-position results so the UI can show partial
    success. Acquires the per-user OrderEngine lock so a close-all can't
    race a concurrent strategy submit from the same user.
    """
    comp = request.app.state.components

    try:
        user = (await require_authorized_user(request, body.user)) or body.user
    except AuthError as e:
        return JSONResponse(status_code=e.status_code, content={"code": e.code, "message": str(e)})

    results = await comp.order_engine.close_all_positions(
        user=user, position_ids=body.position_ids,
    )
    closed = sum(1 for r in results if r["status"] == "closed")
    return {
        "results": results,
        "closed_count": closed,
        "failed_count": len(results) - closed,
    }


@router.post("/option/order")
async def submit_order(request: Request, body: SubmitOrderBody) -> Any:
    """Submit a new order (market, limit, stop, stop_limit)."""
    comp = request.app.state.components

    try:
        user = (await require_authorized_user(request, body.user)) or body.user
    except AuthError as e:
        return JSONResponse(status_code=e.status_code, content={"code": e.code, "message": str(e)})

    if body.order_type in ("limit", "stop_limit") and body.limit_price is None:
        return JSONResponse(
            status_code=400,
            content={
                "code": "invalid_request",
                "message": "limit_price is required for limit and stop_limit orders",
            },
        )

    if body.order_type in ("stop", "stop_limit") and body.stop_price is None:
        return JSONResponse(
            status_code=400,
            content={
                "code": "invalid_request",
                "message": "stop_price is required for stop and stop_limit orders",
            },
        )

    try:
        from engine.order_engine import OrderInput
        order = await comp.order_engine.submit_order(OrderInput(
            user=user,
            asset=body.asset,
            strike=body.strike,
            option_type=body.option_type,
            is_long=body.is_long,
            size=body.size,
            order_type=body.order_type,
            duration=body.duration,
            limit_price=body.limit_price,
            stop_price=body.stop_price,
        ))
        return serialize_order(order)
    except AuthError as e:
        return JSONResponse(status_code=e.status_code, content={"code": e.code, "message": str(e)})
    except TradeError as exc:
        return JSONResponse(status_code=exc.status_code, content={"code": exc.code, "message": exc.detail})


@router.post("/option/orders/precheck")
async def precheck_orders(request: Request, body: PrecheckBatchBody) -> Any:
    """Combined pre-trade margin / OI / delta check for a multi-leg
    strategy. Frontend calls this before sequentially submitting legs;
    rejecting here prevents the partial-fill orphan-position pattern
    where leg 1 fills, leg 2 gets rejected for insufficient margin, and
    the frontend's cancel-on-rollback no-ops against the filled leg.
    """
    comp = request.app.state.components

    try:
        user = (await require_authorized_user(request, body.user)) or body.user
    except AuthError as e:
        return JSONResponse(status_code=e.status_code, content={"code": e.code, "message": str(e)})

    from engine.order_engine import OrderInput
    legs = [
        OrderInput(
            user=user,
            asset=leg.asset,
            strike=leg.strike,
            option_type=leg.option_type,
            is_long=leg.is_long,
            size=leg.size,
            order_type=leg.order_type,
            duration=leg.duration,
            limit_price=leg.limit_price,
            stop_price=leg.stop_price,
        )
        for leg in body.legs
    ]

    try:
        return await comp.order_engine.precheck_batch(user, legs)
    except TradeError as exc:
        return JSONResponse(status_code=exc.status_code, content={"code": exc.code, "message": exc.detail})


@router.post("/option/strategy")
async def submit_strategy(request: Request, body: SubmitStrategyBody) -> Any:
    """Atomic multi-leg submit.

    Holds a per-user lock across precheck + every leg's settlement so the
    frontend doesn't need to sequence POSTs or implement rollback. If any
    leg fails after the lock-held precheck (cross-user race on global OI
    / hedge depth, transient market data refresh), already-filled legs are
    closed at market and the request returns an error — never an orphan.
    """
    comp = request.app.state.components

    try:
        user = (await require_authorized_user(request, body.user)) or body.user
    except AuthError as e:
        return JSONResponse(status_code=e.status_code, content={"code": e.code, "message": str(e)})

    for idx, leg in enumerate(body.legs):
        if leg.order_type in ("limit", "stop_limit") and leg.limit_price is None:
            return JSONResponse(
                status_code=400,
                content={
                    "code": "invalid_request",
                    "message": f"leg {idx}: limit_price is required for {leg.order_type} orders",
                },
            )
        if leg.order_type in ("stop", "stop_limit") and leg.stop_price is None:
            return JSONResponse(
                status_code=400,
                content={
                    "code": "invalid_request",
                    "message": f"leg {idx}: stop_price is required for {leg.order_type} orders",
                },
            )

    from engine.order_engine import OrderInput
    legs = [
        OrderInput(
            user=user,
            asset=leg.asset,
            strike=leg.strike,
            option_type=leg.option_type,
            is_long=leg.is_long,
            size=leg.size,
            order_type=leg.order_type,
            duration=leg.duration,
            limit_price=leg.limit_price,
            stop_price=leg.stop_price,
        )
        for leg in body.legs
    ]

    try:
        orders = await comp.order_engine.submit_strategy(user, legs)
        return {"orders": [serialize_order(o) for o in orders]}
    except AuthError as e:
        return JSONResponse(status_code=e.status_code, content={"code": e.code, "message": str(e)})
    except TradeError as exc:
        return JSONResponse(status_code=exc.status_code, content={"code": exc.code, "message": exc.detail})


@router.get("/option/orders")
async def list_orders(
    request: Request,
    user: str | None = None,
    status: str | None = None,
    asset: str | None = None,
) -> Any:
    """List orders for a user with optional status and asset filters."""
    if not user:
        return JSONResponse(
            status_code=400,
            content={"code": "missing_user", "message": "user query param is required"},
        )

    try:
        authorized_user = (await require_authorized_user(request, user)) or user
    except AuthError as e:
        return JSONResponse(status_code=e.status_code, content={"code": e.code, "message": str(e)})

    statuses: list[str] | None = None
    if status:
        statuses = [s.strip() for s in status.split(",") if s.strip()]
        if not statuses:
            statuses = None

    orders = await state.get_orders(
        user=authorized_user,
        asset=asset,
        status=statuses if statuses else None,
        limit=200,
    )
    return {"orders": [serialize_order(o) for o in orders], "count": len(orders)}


@router.get("/option/order/{id}")
async def get_order(request: Request, id: str) -> Any:
    """Get a single order by ID."""
    order = await state.get_order(id)
    if not order:
        return JSONResponse(
            status_code=404,
            content={"code": "order_not_found", "message": "Order not found"},
        )

    try:
        await require_authorized_user(request, order.user)
    except AuthError as e:
        return JSONResponse(status_code=e.status_code, content={"code": e.code, "message": str(e)})

    return serialize_order(order)


@router.delete("/option/order/{id}")
async def cancel_order(request: Request, id: str) -> Any:
    """Cancel an open order."""
    comp = request.app.state.components

    try:
        existing = await state.get_order(id)
        if not existing:
            return JSONResponse(
                status_code=404,
                content={"code": "order_not_found", "message": "Order not found"},
            )
        await require_authorized_user(request, existing.user)
        order = await comp.order_engine.cancel_order(id)
        return serialize_order(order)
    except AuthError as e:
        return JSONResponse(status_code=e.status_code, content={"code": e.code, "message": str(e)})
    except TradeError as exc:
        return JSONResponse(status_code=exc.status_code, content={"code": exc.code, "message": exc.detail})
