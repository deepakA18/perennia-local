"""Realtime WS push driven by Redis Pub/Sub.

Subscribes to:
    perennia:events:user:*    — per-user state-change hints
    perennia:events:global    — global hints (halt, settlement)

For each user-scoped hint, rebuilds that user's view from the latest
DB state and immediately pushes a `realtime_update` message to every
WS client whose `conn_state.user` matches. For each global hint, pushes
a small `realtime_global` message to all connected clients.

The 1s snapshot broadcast keeps running in parallel — this is additive.
If Redis goes away the subscriber retries with backoff; clients still
get the 1s ticks the whole time.
"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any

from starlette.websockets import WebSocketState

from api.snapshot import rebuild_user_view
from api.ws import manager
from db.events import (
    GLOBAL_EVENT_CHANNEL,
    USER_EVENT_CHANNEL_PREFIX,
    USER_EVENT_PATTERN,
)
from db.redis_client import get_redis

logger = logging.getLogger(__name__)


async def start_event_subscriber(components: Any) -> None:
    """Long-running subscriber loop. Retries on Redis outage."""
    backoff = 1.0
    while True:
        r = get_redis()
        if r is None:
            # Redis disabled or unreachable — wait and recheck. The
            # snapshot broadcast keeps clients fed at 1s cadence.
            await asyncio.sleep(5.0)
            continue
        try:
            await _run_subscriber(r, components)
            backoff = 1.0
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Event subscriber crashed; reconnecting in %.1fs", backoff)
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, 30.0)


async def _run_subscriber(r: Any, components: Any) -> None:
    pubsub = r.pubsub()
    try:
        await pubsub.psubscribe(USER_EVENT_PATTERN)
        await pubsub.subscribe(GLOBAL_EVENT_CHANNEL)
        logger.info(
            "Event subscriber connected: pattern=%s + channel=%s",
            USER_EVENT_PATTERN, GLOBAL_EVENT_CHANNEL,
        )

        while True:
            raw = await pubsub.get_message(ignore_subscribe_messages=True, timeout=1.0)
            if raw is None:
                continue
            msg_type = raw.get("type")
            if msg_type not in ("pmessage", "message"):
                continue
            channel = raw.get("channel") or ""
            data = raw.get("data")
            if not data:
                continue
            try:
                event = json.loads(data)
            except Exception:
                logger.debug("subscriber: bad JSON payload on %s", channel)
                continue

            if channel.startswith(USER_EVENT_CHANNEL_PREFIX):
                user = channel[len(USER_EVENT_CHANNEL_PREFIX):]
                # Don't bother computing if no client cares.
                if not _has_client_for(user):
                    continue
                try:
                    view = await rebuild_user_view(user, components)
                except Exception:
                    logger.debug("rebuild_user_view failed for %s", user, exc_info=True)
                    continue
                if view is None:
                    continue
                await _push_user_view(user, event, view)
            elif channel == GLOBAL_EVENT_CHANNEL:
                await _push_global(event)
    finally:
        try:
            await pubsub.aclose()
        except Exception:
            pass


def _has_client_for(user: str) -> bool:
    for _ws, conn_state in manager.entries():
        if conn_state.user == user:
            return True
    return False


async def _push_user_view(user: str, event: dict[str, Any], view: Any) -> None:
    payload = {
        "type": "realtime_update",
        "event": event.get("type"),
        "user": user,
        "timestamp": event.get("timestamp"),
        "positions": view.positions,
        "orders": view.orders,
        "portfolio_greeks": view.portfolio_greeks,
        "balance": view.balance,
        "meta": event.get("data") or {},
    }
    dead = []
    for ws, conn_state in manager.entries():
        if conn_state.user != user:
            continue
        if ws.client_state != WebSocketState.CONNECTED:
            dead.append(ws)
            continue
        try:
            await ws.send_json(payload)
        except Exception:
            dead.append(ws)
    for ws in dead:
        try:
            manager.remove(ws)
        except Exception:
            pass


async def _push_global(event: dict[str, Any]) -> None:
    payload = {
        "type": "realtime_global",
        "event": event.get("type"),
        "timestamp": event.get("timestamp"),
        "data": event.get("data") or {},
    }
    dead = []
    for ws, _conn_state in manager.entries():
        if ws.client_state != WebSocketState.CONNECTED:
            dead.append(ws)
            continue
        try:
            await ws.send_json(payload)
        except Exception:
            dead.append(ws)
    for ws in dead:
        try:
            manager.remove(ws)
        except Exception:
            pass
