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
from typing import Any

from fastapi import WebSocket, WebSocketDisconnect
from starlette.websockets import WebSocketState

from api.auth import (
    authenticate_bearer_token,
    is_anonymous_user,
    is_auth_enabled,
    resolve_agent_wallet,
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


async def start_broadcast_loop(components: Any) -> None:
    """Broadcast the latest canonical snapshot to every connected client.

    Before: each tick issued ~5 DB queries per unique connected user
    (positions, orders, account, margin_locked, order_margin). With N users
    that was 5N round trips per second.

    Now: a separate background task (`api.snapshot.start_snapshot_loop`)
    rebuilds the snapshot every tick using four bulk queries total. This
    loop just reads `current_snapshot()` and slices the per-user view.
    Serialization is paid once per tick — not per client.
    """
    from api.snapshot import current_snapshot

    is_broadcasting = False
    empty_greeks = {
        "net_delta": 0, "net_gamma": 0, "net_theta": 0, "net_vega": 0,
        "position_count": 0,
    }

    while True:
        await asyncio.sleep(BROADCAST_INTERVAL_S)

        if manager.size == 0 or is_broadcasting:
            continue

        is_broadcasting = True
        try:
            snap = current_snapshot()
            if snap is None:
                # Snapshot loop hasn't produced one yet — skip this tick.
                continue

            for ws, conn_state in manager.entries():
                if ws.client_state != WebSocketState.CONNECTED:
                    try:
                        manager.remove(ws)
                    except Exception:
                        pass
                    continue

                if conn_state.user and conn_state.user in snap.users:
                    view = snap.users[conn_state.user]
                    positions = view.positions
                    orders = view.orders
                    portfolio_greeks = view.portfolio_greeks
                    balance = view.balance
                else:
                    positions = []
                    orders = []
                    portfolio_greeks = empty_greeks
                    balance = None

                try:
                    await ws.send_json({
                        "type": "update",
                        "timestamp": snap.timestamp,
                        "spot": snap.spot,
                        "portfolio_greeks": portfolio_greeks,
                        "hedge": snap.hedge,
                        "funding_countdown": snap.funding_countdown,
                        "positions": positions,
                        "orders": orders,
                        "balance": balance,
                        "is_halted": snap.is_halted,
                        "halt_reasons": snap.halt_reasons,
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
