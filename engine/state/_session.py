"""Optimistic-locking primitives and the async SQLAlchemy session helper.

`StaleStateError` is the protocol's optimistic-lock failure signal — when
any `..._with_version` writer sees a row whose `version` column moved
under it, this is raised so the caller can retry. `with_optimistic_retry`
is the canonical retry wrapper.
"""

from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession

from db.session import get_session_factory

__all__ = ["StaleStateError", "with_optimistic_retry", "_get_session"]


class StaleStateError(Exception):
    def __init__(self, entity: str, id: str) -> None:
        super().__init__(f"Stale {entity} {id}: concurrent modification detected")
        self.entity = entity
        self.id = id


async def with_optimistic_retry(fn, max_retries: int = 3):
    """Retry fn() up to max_retries times on StaleStateError."""
    for attempt in range(max_retries + 1):
        try:
            return await fn()
        except StaleStateError:
            if attempt >= max_retries:
                raise
            continue
    raise RuntimeError("with_optimistic_retry: unreachable")


async def _get_session() -> AsyncSession:
    """Get a new async session from the factory."""
    factory = get_session_factory()
    return factory()
