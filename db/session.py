"""
Async SQLAlchemy engine + session factory.

Usage:
    # At app startup:
    init_engine(os.environ["DATABASE_URL"])

    # In FastAPI dependency:
    async def my_route(db: AsyncSession = Depends(get_db)):
        ...

    # At shutdown:
    await close_engine()
"""

from __future__ import annotations

import os
from collections.abc import AsyncGenerator

from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

_engine = None
_session_factory: async_sessionmaker[AsyncSession] | None = None


def init_engine(database_url: str) -> None:
    """Initialize the async engine. Called once at app startup."""
    global _engine, _session_factory

    # Convert postgresql:// to postgresql+asyncpg://
    if database_url.startswith("postgresql://"):
        database_url = database_url.replace("postgresql://", "postgresql+asyncpg://", 1)

    # asyncpg doesn't recognise libpq's `sslmode=` query parameter — strip it
    # and translate to an ssl argument the driver understands.
    connect_args: dict = {}
    if "sslmode=require" in database_url:
        database_url = database_url.replace("?sslmode=require", "").replace("&sslmode=require", "")
        # 'require' = encrypt the connection and verify against the system CA
        # store (Azure Postgres, RDS, etc. all use publicly-trusted certs).
        # If you ever need to point at a self-signed dev DB, set
        # DB_SSL_INSECURE=1 in the environment to skip verification.
        if os.environ.get("DB_SSL_INSECURE") == "1":
            import ssl as _ssl

            ctx = _ssl.create_default_context()
            ctx.check_hostname = False
            ctx.verify_mode = _ssl.CERT_NONE
            connect_args["ssl"] = ctx
        else:
            connect_args["ssl"] = "require"

    # PgBouncer transaction-pooling mode (Azure exposes it on :6432) does
    # not support protocol-level prepared statements. Disable asyncpg's
    # statement cache when we detect the pooler port so the app keeps working
    # behind it.
    if ":6432/" in database_url or ":6432?" in database_url:
        connect_args["statement_cache_size"] = 0
        connect_args["prepared_statement_cache_size"] = 0

    _engine = create_async_engine(
        database_url,
        pool_size=10,
        max_overflow=5,
        connect_args=connect_args,
    )
    _session_factory = async_sessionmaker(
        _engine,
        class_=AsyncSession,
        expire_on_commit=False,
    )


def get_session_factory() -> async_sessionmaker[AsyncSession]:
    """Get the session factory. Raises if init_engine() hasn't been called."""
    assert _session_factory is not None, "Call init_engine() before using the database"
    return _session_factory


async def get_db() -> AsyncGenerator[AsyncSession, None]:
    """FastAPI dependency — yields an async session, auto-closes after request."""
    factory = get_session_factory()
    async with factory() as session:
        yield session


async def close_engine() -> None:
    """Dispose the engine. Called at app shutdown."""
    global _engine, _session_factory
    if _engine:
        await _engine.dispose()
    _engine = None
    _session_factory = None
