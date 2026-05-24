"""Redis Pub/Sub event bus for real-time client updates.

Engine writers publish a tiny hint here right after a successful DB
commit. The api-side subscriber (`api/events_subscriber.py`) wakes up
on each hint, rebuilds the affected user's view from the latest state
and pushes it to that user's WS clients immediately — so the user sees
changes sub-50ms instead of waiting for the next 1s snapshot tick.

Pub/Sub is best-effort by design. Publish failures are logged at debug
only because the 1s snapshot loop is the authoritative baseline: any
dropped/out-of-order hint self-heals on the next tick.

Channels:
    perennia:events:user:<user>   — user-scoped state changed
    perennia:events:global        — global event (halt, settlement)
"""

from __future__ import annotations

import json
import logging
import time
from typing import Any

from db.redis_client import get_redis

logger = logging.getLogger(__name__)

USER_EVENT_CHANNEL_PREFIX = "perennia:events:user:"
USER_EVENT_PATTERN = "perennia:events:user:*"
GLOBAL_EVENT_CHANNEL = "perennia:events:global"


async def publish_user_change(
    user: str,
    change_type: str,
    extra: dict[str, Any] | None = None,
) -> None:
    """Fire-and-forget hint that this user's state changed.

    `change_type` is a short tag the subscriber/client can use to
    discriminate (e.g. "position_opened", "order_filled",
    "balance_changed"). `extra` carries optional small metadata
    (position_id, order_id, etc.) for client-side optimistic UI.
    """
    if not user:
        return
    r = get_redis()
    if r is None:
        return
    try:
        body = json.dumps({
            "type": change_type,
            "user": user,
            "timestamp": time.time(),
            "data": extra or {},
        }, default=str)
        await r.publish(USER_EVENT_CHANNEL_PREFIX + user, body)
    except Exception:
        logger.debug("publish_user_change failed", exc_info=True)


async def publish_global_event(
    event_type: str,
    extra: dict[str, Any] | None = None,
) -> None:
    r = get_redis()
    if r is None:
        return
    try:
        body = json.dumps({
            "type": event_type,
            "timestamp": time.time(),
            "data": extra or {},
        }, default=str)
        await r.publish(GLOBAL_EVENT_CHANNEL, body)
    except Exception:
        logger.debug("publish_global_event failed", exc_info=True)
