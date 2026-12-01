"""Database engine and session factory for the gateway."""

from __future__ import annotations

import asyncio
from contextlib import AsyncExitStack

from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine

from apme_gateway.db.dialect import in_clause_chunk_size
from apme_gateway.db.migrations import initialize_schema
from apme_gateway.db.url import resolve_database_url

_engine: AsyncEngine | None = None
_session_factory: async_sessionmaker[AsyncSession] | None = None
_database_url: str | None = None
_DB_INIT_MAX_ATTEMPTS = 30
_DB_INIT_RETRY_DELAY_S = 1.0


async def init_db(database_url: str) -> None:
    """Create the async engine, run DDL, and configure the session factory.

    Retries transient connection failures while PostgreSQL starts (for example
    during pod bring-up).

    Args:
        database_url: SQLAlchemy database URL (``postgresql+asyncpg://...``).

    Raises:
        OperationalError: When the database is unreachable after all retries.
        OSError: When a connection attempt fails after all retries.
    """
    global _engine, _session_factory, _database_url  # noqa: PLW0603
    url = resolve_database_url(database_url=database_url)
    _database_url = url
    for attempt in range(1, _DB_INIT_MAX_ATTEMPTS + 1):
        try:
            async with AsyncExitStack() as cleanup:
                engine = create_async_engine(url, echo=False)
                cleanup.push_async_callback(engine.dispose)
                async with engine.begin() as conn:
                    await conn.run_sync(initialize_schema)
                cleanup.pop_all()
        except (OperationalError, OSError):
            if attempt < _DB_INIT_MAX_ATTEMPTS:
                await asyncio.sleep(_DB_INIT_RETRY_DELAY_S)
                continue
            raise
        else:
            _engine = engine
            _session_factory = async_sessionmaker(_engine, expire_on_commit=False)
            return


async def init_db_from_config(*, database_url: str | None = None) -> str:
    """Initialize the database from gateway configuration values.

    Args:
        database_url: Optional explicit SQLAlchemy URL.

    Returns:
        Resolved database URL used for the engine.
    """
    url = resolve_database_url(database_url=database_url)
    await init_db(url)
    return url


async def reset_db() -> None:
    """Drop all tables and recreate schema (test helper).

    Raises:
        RuntimeError: If init_db has not been called.
    """
    if _engine is None:
        msg = "Database not initialised — call init_db() first"
        raise RuntimeError(msg)
    async with _engine.begin() as conn:
        await conn.run_sync(initialize_schema, reset=True)


def get_engine() -> AsyncEngine:
    """Return the active async engine.

    Returns:
        Current AsyncEngine instance.

    Raises:
        RuntimeError: If init_db has not been called.
    """
    if _engine is None:
        msg = "Database not initialised — call init_db() first"
        raise RuntimeError(msg)
    return _engine


def get_database_type() -> str:
    """Return a human-readable label for the active database engine.

    Returns:
        ``PostgreSQL``, or ``unknown`` when the engine is not ready.
    """
    if _engine is None:
        return "unknown"
    if str(_engine.dialect.name) == "postgresql":
        return "PostgreSQL"
    return str(_engine.dialect.name).capitalize()


def get_in_clause_chunk_size() -> int:
    """Return the safe ``IN`` clause chunk size for the active database.

    Returns:
        Chunk size for the current engine dialect, or PostgreSQL default before init.
    """
    if _engine is None:
        return 30_000
    return in_clause_chunk_size(_engine.sync_engine)


async def close_db() -> None:
    """Dispose of the engine connection pool."""
    global _engine, _session_factory, _database_url  # noqa: PLW0603
    if _engine is not None:
        await _engine.dispose()
        _engine = None
        _session_factory = None
        _database_url = None


def get_session() -> AsyncSession:
    """Return a new async session from the factory.

    Returns:
        An AsyncSession bound to the current engine.

    Raises:
        RuntimeError: If init_db has not been called.
    """
    if _session_factory is None:
        msg = "Database not initialised — call init_db() first"
        raise RuntimeError(msg)
    return _session_factory()
