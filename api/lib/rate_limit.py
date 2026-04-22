"""
Fixed-window rate limiter — in-memory, key-based.

Port of backend/src/lib/rate-limit.ts.
"""

from __future__ import annotations

import time
from dataclasses import dataclass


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
