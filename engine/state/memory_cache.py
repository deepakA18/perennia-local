"""In-memory caches for mark TWAP samples and perp positions.

These are the only non-SQL pieces of engine state. They live in module
globals because they're per-process and updated at sub-second cadence
during the hedge loop. Don't replicate these dicts anywhere else — any
caller that needs the data must go through the functions in this module.

The TWAP cache is populated by `record_mark_sample` (called from the
mark-update loop) and consumed by `get_mark_twap` (called from funding
settlement and risk checks). Perp positions are updated by the hedge
engine and read by the risk engine.
"""

from __future__ import annotations

import time
from collections import deque

__all__ = [
    "record_mark_sample",
    "get_mark_samples",
    "get_mark_twap",
    "clear_mark_samples",
    "drop_position_samples",
    "prune_all_mark_samples_before",
    "mark_sample_stats",
    "update_perp_position",
    "get_perp_position",
]


# Hard cap on samples retained per position. The TWAP window is 1h and
# samples arrive ~every 5s (one per risk-loop tick), so 1500 samples covers
# ~2h — plenty of headroom while bounding memory at ~50KB per position.
# Override with MARK_SAMPLES_MAXLEN if you change the sample cadence.
import os as _os

MARK_SAMPLES_MAXLEN = int(_os.environ.get("MARK_SAMPLES_MAXLEN", "1500"))

# Module-level state. Per-process; not shared across workers.
_mark_twap_samples: dict[str, deque[tuple[float, float]]] = {}
_perp_positions: dict[str, float] = {}


def record_mark_sample(key: str, timestamp: float, mark: float) -> None:
    bucket = _mark_twap_samples.get(key)
    if bucket is None:
        bucket = deque(maxlen=MARK_SAMPLES_MAXLEN)
        _mark_twap_samples[key] = bucket
    bucket.append((timestamp, mark))


def get_mark_samples(
    key: str, window_seconds: float | None = None, now: float | None = None,
) -> list[tuple[float, float]]:
    samples = _mark_twap_samples.get(key)
    if samples is None:
        return []
    if window_seconds is None:
        return list(samples)
    ref_now = now or time.time()
    cutoff = ref_now - window_seconds
    return [(ts, mark) for ts, mark in samples if ts >= cutoff]


def get_mark_twap(
    key: str, window_seconds: float = 3600.0, min_samples: int = 3,
) -> float | None:
    """Compute arithmetic TWAP. Returns None if < min_samples — no stale fallback."""
    relevant = get_mark_samples(key, window_seconds=window_seconds)
    if len(relevant) < min_samples:
        return None
    return sum(mark for _, mark in relevant) / len(relevant)


def clear_mark_samples(key: str, before: float) -> None:
    bucket = _mark_twap_samples.get(key)
    if bucket is None:
        return
    # popleft() while head is older than `before` — O(dropped), keeps the
    # deque in place so the maxlen invariant is preserved.
    while bucket and bucket[0][0] < before:
        bucket.popleft()
    if not bucket:
        _mark_twap_samples.pop(key, None)


def drop_position_samples(key: str) -> None:
    """Remove the sample buffer for a position entirely (e.g. on close)."""
    _mark_twap_samples.pop(key, None)


def prune_all_mark_samples_before(cutoff: float) -> int:
    """Drop samples older than `cutoff` across every position. Returns the
    number of position buffers that ended up empty (and were dropped)."""
    dropped = 0
    for key in list(_mark_twap_samples.keys()):
        bucket = _mark_twap_samples.get(key)
        if bucket is None:
            continue
        while bucket and bucket[0][0] < cutoff:
            bucket.popleft()
        if not bucket:
            _mark_twap_samples.pop(key, None)
            dropped += 1
    return dropped


def mark_sample_stats() -> dict[str, int]:
    """Snapshot of buffer sizes — used by the maintenance loop / metrics."""
    return {
        "positions": len(_mark_twap_samples),
        "samples_total": sum(len(b) for b in _mark_twap_samples.values()),
        "samples_max_per_position": (
            max((len(b) for b in _mark_twap_samples.values()), default=0)
        ),
    }


def update_perp_position(symbol: str, signed_size: float) -> None:
    _perp_positions[symbol] = signed_size


def get_perp_position(symbol: str) -> float:
    return _perp_positions.get(symbol, 0.0)
