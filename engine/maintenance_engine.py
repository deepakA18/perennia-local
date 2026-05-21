"""Background maintenance loop.

Two responsibilities:

1. Prune `FundingEvent` and `AccountEvent` rows older than the retention
   window so those append-only tables don't grow without bound. Defaults
   to 30 days; override per-table via `FUNDING_EVENT_RETENTION_DAYS` and
   `ACCOUNT_EVENT_RETENTION_DAYS`.

2. Defensively prune the in-memory mark-sample buffers if they aren't
   being trimmed by the funding loop (e.g. funding stalled). The deque
   `maxlen` already caps memory, but time-based pruning keeps stale
   samples out of TWAP windows.

Runs once per `MAINTENANCE_INTERVAL_SECONDS` (default 3600s).
"""

from __future__ import annotations

import asyncio
import logging
import os
import time
from datetime import datetime, timedelta, timezone

from sqlalchemy import text

from db.session import get_session_factory
from engine import state

logger = logging.getLogger(__name__)


def _retention_days(env_key: str, default: int) -> int:
    try:
        v = int(os.environ.get(env_key, default))
        return max(1, v)
    except ValueError:
        return default


FUNDING_EVENT_RETENTION_DAYS = _retention_days("FUNDING_EVENT_RETENTION_DAYS", 30)
ACCOUNT_EVENT_RETENTION_DAYS = _retention_days("ACCOUNT_EVENT_RETENTION_DAYS", 30)
MARK_SAMPLE_RETENTION_SECONDS = float(os.environ.get("MARK_SAMPLE_RETENTION_SECONDS", "7200"))
MAINTENANCE_INTERVAL_SECONDS = float(os.environ.get("MAINTENANCE_INTERVAL_SECONDS", "3600"))


async def prune_event_tables() -> dict[str, int]:
    """Delete event rows older than the retention windows. Returns row counts."""
    # Schema columns are TIMESTAMP WITHOUT TIME ZONE — bind naive UTC.
    now_utc = datetime.now(timezone.utc).replace(tzinfo=None)
    funding_cutoff = now_utc - timedelta(days=FUNDING_EVENT_RETENTION_DAYS)
    account_cutoff = now_utc - timedelta(days=ACCOUNT_EVENT_RETENTION_DAYS)
    factory = get_session_factory()
    async with factory() as s:
        # Postgres can DELETE with returning, but we only need counts. Use
        # rowcount from the result; both tables key off their canonical
        # timestamp column. No-op if nothing matches.
        funding = await s.execute(
            text('DELETE FROM "FundingEvent" WHERE "settledAt" < :cutoff'),
            {"cutoff": funding_cutoff},
        )
        account = await s.execute(
            text('DELETE FROM "AccountEvent" WHERE "createdAt" < :cutoff'),
            {"cutoff": account_cutoff},
        )
        await s.commit()
    return {"funding_event": funding.rowcount or 0, "account_event": account.rowcount or 0}


def prune_mark_samples_in_memory() -> int:
    """Drop mark samples older than the retention window across all positions.

    Returns the number of buffers fully emptied (and dropped from the dict).
    The deque maxlen already bounds size; this is a time-based safety net.
    """
    cutoff = time.time() - MARK_SAMPLE_RETENTION_SECONDS
    return state.prune_all_mark_samples_before(cutoff)


async def run_maintenance_loop() -> None:
    """Background task entry point. Never raises out."""
    logger.info(
        "Maintenance loop starting "
        "(funding=%dd, account=%dd, mark_samples=%.0fs, interval=%.0fs)",
        FUNDING_EVENT_RETENTION_DAYS,
        ACCOUNT_EVENT_RETENTION_DAYS,
        MARK_SAMPLE_RETENTION_SECONDS,
        MAINTENANCE_INTERVAL_SECONDS,
    )
    while True:
        try:
            stats = state.mark_sample_stats()
            counts = await prune_event_tables()
            dropped_buffers = prune_mark_samples_in_memory()
            logger.info(
                "Maintenance: deleted FundingEvent=%d AccountEvent=%d; "
                "mark buffers: positions=%d total_samples=%d max=%d dropped_empty=%d",
                counts["funding_event"],
                counts["account_event"],
                stats["positions"],
                stats["samples_total"],
                stats["samples_max_per_position"],
                dropped_buffers,
            )
        except Exception:
            logger.exception("Maintenance loop iteration failed")
        await asyncio.sleep(MAINTENANCE_INTERVAL_SECONDS)
