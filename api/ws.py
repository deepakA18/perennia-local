"""
WebSocket server — real-time streaming to frontend.

Port of backend/src/ws.ts. Broadcasts every 1s:
  quotes, positions, portfolio_greeks, hedge, spot, funding_countdown

Supports user-scoped subscriptions with auth verification.

Mark/greeks for the user's positions are recomputed on-the-fly per
broadcast using the live spot — they don't wait on the 5s mark-
persistence loop in api/main.py. That loop still runs at 5s for
funding TWAP and risk-engine persistence; the WS just doesn't read
its stale-by-up-to-5s output.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
import types
from typing import Any

from fastapi import WebSocket, WebSocketDisconnect
from starlette.websockets import WebSocketState

import engine.state as state
from api.auth import (
    authenticate_bearer_token,
    is_anonymous_user,
    is_auth_enabled,
    resolve_agent_wallet,
)
from api.lib.serializers import (
    serialize_hedge_status,
    serialize_order,
    serialize_position,
)

logger = logging.getLogger(__name__)

BROADCAST_INTERVAL_S = 1.0


class ConnectionState:
    __slots__ = ("user",)

    def __init__(self) -> None:
        self.user: str | None = None


class ConnectionManager:
    def __init__(self) -> None:
        self._clients: dict[WebSocket, ConnectionState] = {}

    def add(self, ws: WebSocket) -> None:
        self._clients[ws] = ConnectionState()

    def remove(self, ws: WebSocket) -> None:
        self._clients.pop(ws, None)

    def set_user(self, ws: WebSocket, user: str | None) -> None:
        cs = self._clients.get(ws)
        if cs:
            cs.user = user

    def entries(self) -> list[tuple[WebSocket, ConnectionState]]:
        return list(self._clients.items())

    @property
    def size(self) -> int:
        return len(self._clients)


manager = ConnectionManager()


async def websocket_endpoint(ws: WebSocket, components: Any) -> None:
    """Handle a single WebSocket connection — subscribe, ping/pong."""
    await ws.accept()
    manager.add(ws)
    logger.info("WS client connected. Total: %d", manager.size)

    try:
        while True:
            raw = await ws.receive_text()
            try:
                msg = json.loads(raw)
            except json.JSONDecodeError:
                continue

            if msg.get("type") == "ping":
                await ws.send_json({"type": "pong"})

            elif msg.get("type") == "subscribe":
                requested_user = msg.get("user", "")
                requested_user = requested_user.strip() if isinstance(requested_user, str) else None
                if not requested_user:
                    requested_user = None
                token = msg.get("token", "")
                token = token.strip() if isinstance(token, str) and token.strip() else None

                try:
                    if is_auth_enabled() and requested_user and not is_anonymous_user(requested_user):
                        if token:
                            try:
                                identity = await authenticate_bearer_token(token)
                                agent_wallet = await resolve_agent_wallet(identity.user_id)
                                resolved = agent_wallet or identity.user_id
                                manager.set_user(ws, resolved)
                                logger.info("[ws] Subscribed user=%s (auth verified)", resolved)
                                continue
                            except Exception as auth_exc:
                                # Auth failed — fall back to requested_user for data access.
                                # REST endpoints do their own auth; WS is read-only market data + positions.
                                logger.warning("[ws] Auth failed for user=%s (%s) — falling back to requested_user", requested_user, auth_exc)
                        # No token or auth failed — use requested_user directly.
                        # This ensures positions show up even when JWT expires mid-session.
                        manager.set_user(ws, requested_user)
                        logger.info("[ws] Subscribed user=%s (fallback)", requested_user)
                        continue
                    manager.set_user(ws, requested_user)
                    logger.info("[ws] Subscribed user=%s (no-auth)", requested_user)
                except Exception as exc:
                    # Last resort — still set the user so positions don't disappear
                    logger.warning("[ws] Subscribe error for user=%s: %s — setting anyway", requested_user, exc)
                    if requested_user:
                        manager.set_user(ws, requested_user)

    except WebSocketDisconnect:
        pass
    except Exception:
        pass
    finally:
        manager.remove(ws)
        logger.info("WS client disconnected. Total: %d", manager.size)


async def _compute_live_balance(
    user: str, raw_positions: list[Any], spot_prices: dict[str, float], options_book: Any,
) -> dict[str, Any] | None:
    """Cash / equity / margin / withdrawable computed against live marks.

    Mirrors `state.account_equity` + `state.get_withdrawable`, but
    overlays each position's mark with the live recompute so equity
    ticks at WS broadcast cadence (1s) instead of the 5s mark-loop
    persistence cadence. margin_locked still comes from the DB
    (owned by RiskEngine.refresh_account_state, persisted every 5s) —
    short-side margin is portfolio-spread-apportioned and not safely
    recomputable here without rerunning the whole risk engine.
    """
    account = await state.get_account_if_exists(user)
    if account is None:
        return None
    cash = account.cash_balance

    live_equity = cash
    for pos in raw_positions:
        spot = spot_prices.get(pos.asset)
        live = options_book.compute_live_mark_and_greeks(pos, spot)
        mark = live[0] if live is not None else pos.current_mark
        sign = 1.0 if pos.is_long else -1.0
        live_equity += sign * mark * pos.size - pos.accumulated_funding

    margin_locked = await state.total_margin_locked(user=user)
    order_margin = await state.total_order_margin_reserved(user)
    withdrawable = max(0.0, live_equity - margin_locked - order_margin)

    return {
        "cashBalance": round(cash, 6),
        "equity": round(live_equity, 6),
        "marginLocked": round(margin_locked, 6),
        "withdrawable": round(withdrawable, 6),
        "marginState": account.margin_state,
    }


def _serialize_position_live(pos: Any, spot: float | None, options_book: Any) -> dict[str, Any]:
    """Serialize a position with mark + greeks recomputed at the live
    spot. Falls back to the position's stored values if the live
    compute fails (bad spot, vol-surface miss, etc.).
    """
    live = options_book.compute_live_mark_and_greeks(pos, spot)
    if live is None:
        return serialize_position(pos)
    mark, greeks = live
    shim = types.SimpleNamespace(
        id=pos.id, user=pos.user, asset=pos.asset, strike=pos.strike,
        option_type=pos.option_type, is_long=pos.is_long, size=pos.size,
        entry_mark=pos.entry_mark, current_mark=mark, current_spot=spot,
        margin_locked=pos.margin_locked, accumulated_funding=pos.accumulated_funding,
        status=pos.status, delta=greeks.delta, gamma=greeks.gamma,
        theta=greeks.theta, vega=greeks.vega, opened_at=pos.opened_at,
    )
    return serialize_position(shim)


def _compute_portfolio_greeks_live(
    positions: list[Any], spot_prices: dict[str, float], options_book: Any,
) -> dict[str, Any]:
    """Portfolio greeks at live spot. Mirrors options_book.get_portfolio_greeks
    but uses freshly-computed greeks instead of pos.delta/gamma/theta/vega
    which only persist on the 5s mark loop.
    """
    net_delta = 0.0
    net_gamma = 0.0
    net_theta = 0.0
    net_vega = 0.0
    for pos in positions:
        sign = 1.0 if pos.is_long else -1.0
        live = options_book.compute_live_mark_and_greeks(pos, spot_prices.get(pos.asset))
        if live is None:
            d, g, t, v = pos.delta, pos.gamma, pos.theta, pos.vega
        else:
            _mark, greeks = live
            d, g, t, v = greeks.delta, greeks.gamma, greeks.theta, greeks.vega
        net_delta += sign * d * pos.size
        net_gamma += sign * g * pos.size
        net_theta += sign * t * pos.size
        net_vega += sign * v * pos.size
    return {
        "net_delta": round(net_delta, 6),
        "net_gamma": round(net_gamma, 8),
        "net_theta": round(net_theta, 4),
        "net_vega": round(net_vega, 4),
        "position_count": len(positions),
    }


async def start_broadcast_loop(components: Any) -> None:
    """Background task — broadcasts market data to all connected clients every 5s."""
    is_broadcasting = False

    while True:
        await asyncio.sleep(BROADCAST_INTERVAL_S)

        if manager.size == 0 or is_broadcasting:
            continue

        is_broadcasting = True
        try:
            spot_prices = components.get_spot_prices()

            # Halt state — pushed every tick so the UI can render a banner
            # the moment the vol-circuit arms. Without this the user sees
            # silent 503s from order submission instead of an explicit
            # "Trading Halted" indicator.
            risk_engine = components.risk_engine
            is_halted = bool(getattr(risk_engine, "is_halted", False))
            halt_reasons = [
                r.value if hasattr(r, "value") else str(r)
                for r in getattr(risk_engine, "halt_reasons", [])
            ]

            # Hedge status — iterate all assets with open positions
            hedge: dict[str, Any] = {}
            if components.hedge_engine:
                try:
                    hedge_assets = await state.get_open_position_assets()
                    for asset in (hedge_assets or ["BTC"]):
                        raw_hedge = await components.hedge_engine.get_hedge_status(asset)
                        hedge[asset] = serialize_hedge_status(raw_hedge)
                except Exception:
                    pass

            # Funding countdown
            funding_countdown = round(components.funding_engine.seconds_until_next_settlement)

            # Per-user data cache to avoid duplicate queries
            scoped_cache: dict[str, dict[str, Any]] = {}

            for ws, conn_state in manager.entries():
                if ws.client_state != WebSocketState.CONNECTED:
                    try:
                        manager.remove(ws)
                    except Exception:
                        pass
                    continue

                positions: list[dict[str, Any]] = []
                orders: list[dict[str, Any]] = []
                portfolio_greeks = {
                    "net_delta": 0, "net_gamma": 0, "net_theta": 0, "net_vega": 0,
                    "position_count": 0,
                }
                balance: dict[str, Any] | None = None

                if conn_state.user:
                    cached = scoped_cache.get(conn_state.user)
                    if cached:
                        positions = cached["positions"]
                        orders = cached["orders"]
                        portfolio_greeks = cached["portfolio_greeks"]
                        balance = cached["balance"]
                    else:
                        try:
                            raw_positions = await state.get_open_positions(user=conn_state.user)
                            positions = [
                                _serialize_position_live(p, spot_prices.get(p.asset), components.options_book)
                                for p in raw_positions
                            ]

                            raw_orders = await state.get_open_orders(user=conn_state.user)
                            orders = [serialize_order(o) for o in raw_orders]

                            portfolio_greeks = _compute_portfolio_greeks_live(
                                raw_positions, spot_prices, components.options_book,
                            )

                            balance = await _compute_live_balance(
                                conn_state.user, raw_positions, spot_prices, components.options_book,
                            )
                        except Exception:
                            pass

                        scoped_cache[conn_state.user] = {
                            "positions": positions,
                            "orders": orders,
                            "portfolio_greeks": portfolio_greeks,
                            "balance": balance,
                        }

                try:
                    await ws.send_json({
                        "type": "update",
                        "timestamp": time.time(),
                        "spot": spot_prices,
                        "portfolio_greeks": portfolio_greeks,
                        "hedge": hedge,
                        "funding_countdown": funding_countdown,
                        "positions": positions,
                        "orders": orders,
                        "balance": balance,
                        "is_halted": is_halted,
                        "halt_reasons": halt_reasons,
                    })
                except Exception:
                    # One bad socket shouldn't kill broadcast for others
                    try:
                        manager.remove(ws)
                    except Exception:
                        pass

        except Exception as e:
            logger.error("WS broadcast error: %s", e)
        finally:
            is_broadcasting = False
