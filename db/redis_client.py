"""Async Redis client — single shared connection pool.

Optional infrastructure: if `REDIS_URL` is unset or the server is
unreachable at startup, `init_redis()` records the failure and
`get_redis()` returns None. Callers must handle a None return so a
degraded Redis doesn't take the whole app down.

Usage:
    # api/main.py lifespan:
    await init_redis(os.environ.get("REDIS_URL"))
    ...
    await close_redis()

    # any module:
    r = get_redis()
    if r is None:
        return fallback()
    val = await r.get("some-key")
"""

from __future__ import annotations

import logging
from typing import Optional

try:
    from redis.asyncio import Redis as _AsyncRedis
    from redis.asyncio import from_url as _async_from_url
except ImportError:  # pragma: no cover — dep is in pyproject
    _AsyncRedis = None  # type: ignore[assignment,misc]
    _async_from_url = None  # type: ignore[assignment]

logger = logging.getLogger(__name__)

_client: Optional["_AsyncRedis"] = None
_init_ok: bool = False


async def init_redis(url: str | None) -> None:
    """Connect once at startup. Failures are logged, not raised — the app
    must keep running on a Redis outage. Idempotent: calling twice with
    the same URL is a no-op; calling with a different URL replaces the
    connection."""
    global _client, _init_ok

    if _async_from_url is None:
        logger.warning("redis-py not installed — Redis features disabled")
        _client = None
        _init_ok = False
        return

    if not url:
        logger.info("REDIS_URL not set — Redis features disabled")
        _client = None
        _init_ok = False
        return

    if _client is not None:
        await close_redis()

    try:
        client = _async_from_url(
            url,
            decode_responses=True,
            socket_timeout=3.0,
            socket_connect_timeout=3.0,
            health_check_interval=30,
            # Connection pool defaults to 50 conns; tune via env if needed.
        )
        # Eagerly probe so a bad URL fails loudly at startup, not at first use.
        await client.ping()
        _client = client
        _init_ok = True
        logger.info("Redis connected: %s", _sanitize(url))
    except Exception as exc:
        logger.warning("Redis init failed (%s) — features will fall back to in-process", exc)
        _client = None
        _init_ok = False


def get_redis() -> Optional["_AsyncRedis"]:
    """Return the connected client, or None if Redis is unavailable.
    Caller MUST handle the None case — never assume Redis is present."""
    return _client if _init_ok else None


def is_available() -> bool:
    return _init_ok


async def close_redis() -> None:
    global _client, _init_ok
    if _client is not None:
        try:
            await _client.aclose()
        except Exception:
            pass
    _client = None
    _init_ok = False


def _sanitize(url: str) -> str:
    """Strip the password from a redis URL for log lines."""
    if "@" not in url:
        return url
    head, tail = url.rsplit("@", 1)
    if "://" in head:
        scheme, _ = head.split("://", 1)
        return f"{scheme}://***@{tail}"
    return f"***@{tail}"
