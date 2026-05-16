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

__all__ = [
    "record_mark_sample",
    "get_mark_samples",
    "get_mark_twap",
    "clear_mark_samples",
    "update_perp_position",
    "get_perp_position",
]


# Module-level state. Per-process; not shared across workers.
_mark_twap_samples: dict[str, list[tuple[float, float]]] = {}
_perp_positions: dict[str, float] = {}


def record_mark_sample(key: str, timestamp: float, mark: float) -> None:
    if key not in _mark_twap_samples:
        _mark_twap_samples[key] = []
    _mark_twap_samples[key].append((timestamp, mark))


def get_mark_samples(
    key: str, window_seconds: float | None = None, now: float | None = None,
) -> list[tuple[float, float]]:
    samples = _mark_twap_samples.get(key, [])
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
    if key in _mark_twap_samples:
        _mark_twap_samples[key] = [
            (ts, mark) for ts, mark in _mark_twap_samples[key] if ts >= before
        ]


def update_perp_position(symbol: str, signed_size: float) -> None:
    _perp_positions[symbol] = signed_size


def get_perp_position(symbol: str) -> float:
    return _perp_positions.get(symbol, 0.0)
