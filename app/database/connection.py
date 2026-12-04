"""Async SQLAlchemy engine and session factory.

Sessions are created per-unit-of-work via ``get_session`` — never a single
long-lived global session.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.core.config import Settings, get_settings
from app.core.logging import get_logger

logger = get_logger(__name__)

_engine: AsyncEngine | None = None
_session_factory: async_sessionmaker[AsyncSession] | None = None


def normalize_async_database_url(database_url: str) -> str:
    """Adapt standard Railway/Postgres URLs to SQLAlchemy's asyncpg driver."""
    if database_url.startswith("postgres://"):
        return "postgresql+asyncpg://" + database_url[len("postgres://"):]
    if database_url.startswith("postgresql://"):
        return "postgresql+asyncpg://" + database_url[len("postgresql://"):]
    return database_url


def build_asyncpg_connect_args(database_url: str) -> dict[str, Any]:
    """Build asyncpg connect_args for cloud Postgres (e.g. Supabase SSL & PgBouncer)."""
    connect_args: dict[str, Any] = {}
    lower_url = database_url.lower()
    if "supabase.co" in lower_url or "supabase.com" in lower_url or "ssl=require" in lower_url:
        connect_args["ssl"] = "require"
    if ":6543/" in lower_url:
        # Supabase Transaction Pooler (PgBouncer) requires disabling statement cache.
        connect_args["statement_cache_size"] = 0
    return connect_args


def create_engine(
    settings: Settings, *, pool_size: int = 10, max_overflow: int = 20
) -> AsyncEngine:
    database_url = normalize_async_database_url(settings.DATABASE_URL)
    return create_async_engine(
        database_url,
        echo=False,
        pool_pre_ping=False,
        pool_recycle=300,
        pool_size=pool_size,
        max_overflow=max_overflow,
        connect_args=build_asyncpg_connect_args(database_url),
    )


def init_engine(
    settings: Settings | None = None, *, pool_size: int = 10, max_overflow: int = 20
) -> AsyncEngine:
    """Create (or return the existing) engine and session factory."""
    global _engine, _session_factory
    if _engine is not None:
        return _engine

    settings = settings or get_settings()
    logger.info("Initializing database engine")
    _engine = create_engine(settings, pool_size=pool_size, max_overflow=max_overflow)
    _session_factory = async_sessionmaker(
        bind=_engine,
        class_=AsyncSession,
        expire_on_commit=False,
        autoflush=False,
    )
    return _engine


def get_engine() -> AsyncEngine:
    if _engine is None:
        raise RuntimeError("Database engine not initialized — call init_engine() first")
    return _engine


def get_session_factory() -> async_sessionmaker[AsyncSession]:
    if _session_factory is None:
        raise RuntimeError("Session factory not initialized — call init_engine() first")
    return _session_factory


@asynccontextmanager
async def get_session() -> AsyncIterator[AsyncSession]:
    """Yield a short-lived session; commits on success, rolls back on error."""
    factory = get_session_factory()
    async with factory() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise


async def close_engine() -> None:
    """Dispose of the engine's connection pool on shutdown."""
    global _engine, _session_factory
    if _engine is not None:
        logger.info("Closing database engine")
        await _engine.dispose()
    _engine = None
    _session_factory = None
