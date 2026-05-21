"""
Fixed-window rate limiter — in-memory by default, Redis-backed when available.

Port of backend/src/lib/rate-limit.ts.

Use `check()` for the synchronous in-process path (works fine for a
single worker). Use `await acheck()` from async handlers — it uses
Redis when `init_redis()` succeeded so multi-worker deployments enforce
a single shared window, and transparently falls back to the in-memory
table when Redis is unavailable.
"""

from __future__ import annotations

import time
from dataclasses import dataclass

from db.redis_client import get_redis


@dataclass
class RateLimitDecision:
    allowed: bool
    limit: int
    remaining: int
    reset_at: float
    retry_after_sec: int


class FixedWindowRateLimiter:
    """In-memory fixed-window rate limiter with automatic sweep."""

    def __init__(self, window_ms: int = 60_000, max_requests: int = 240) -> None:
        self.window_ms = window_ms
        self.max_requests = max_requests
        self._hits: dict[str, dict[str, float | int]] = {}

    def check(self, key: str, now: float | None = None) -> RateLimitDecision:
        now = now or time.time() * 1000  # milliseconds
        existing = self._hits.get(key)

        if not existing or existing["reset_at"] <= now:
            reset_at = now + self.window_ms
            self._hits[key] = {"count": 1, "reset_at": reset_at}
            self._maybe_sweep(now)
            return RateLimitDecision(
                allowed=True,
                limit=self.max_requests,
                remaining=max(0, self.max_requests - 1),
                reset_at=reset_at,
                retry_after_sec=max(1, self.window_ms // 1000),
            )

        existing["count"] = int(existing["count"]) + 1
        count = int(existing["count"])
        allowed = count <= self.max_requests
        return RateLimitDecision(
            allowed=allowed,
            limit=self.max_requests,
            remaining=max(0, self.max_requests - count),
            reset_at=existing["reset_at"],
            retry_after_sec=max(1, int((existing["reset_at"] - now) / 1000) + 1),
        )

    def _maybe_sweep(self, now: float) -> None:
        if len(self._hits) < 1000:
            return
        expired = [k for k, v in self._hits.items() if v["reset_at"] <= now]
        for k in expired:
            del self._hits[k]

    async def acheck(self, key: str) -> RateLimitDecision:
        """Async, Redis-aware variant.

        Falls back to the in-memory `check()` when Redis is unavailable.
        Uses INCR + EXPIRE NX, which is atomic enough for a fixed-window
        limiter — at worst two callers race a single extra increment past
        the boundary, which is acceptable for a rate limiter (vs needing
        a Lua script).
        """
        r = get_redis()
        if r is None:
            return self.check(key)

        window_s = max(1, self.window_ms // 1000)
        redis_key = f"perennia:rl:{key}"
        try:
            pipe = r.pipeline(transaction=True)
            pipe.incr(redis_key, 1)
            # EXPIRE … NX → only set TTL on first hit in the window;
            # subsequent INCRs leave the existing TTL alone.
            pipe.expire(redis_key, window_s, nx=True)
            pipe.pttl(redis_key)
            count, _expired_ok, pttl_ms = await pipe.execute()
            count = int(count)
            pttl_ms = int(pttl_ms) if pttl_ms and pttl_ms > 0 else self.window_ms
            now_ms = time.time() * 1000.0
            reset_at = now_ms + pttl_ms
            allowed = count <= self.max_requests
            return RateLimitDecision(
                allowed=allowed,
                limit=self.max_requests,
                remaining=max(0, self.max_requests - count),
                reset_at=reset_at,
                retry_after_sec=max(1, pttl_ms // 1000),
            )
        except Exception:
            # Any Redis error → fall back to in-memory rather than blocking.
            return self.check(key)
