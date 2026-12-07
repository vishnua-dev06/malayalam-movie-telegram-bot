"""Shared asynchronous MongoDB client and database accessors."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from motor.motor_asyncio import AsyncIOMotorClient, AsyncIOMotorDatabase

from app.core.config import Settings, get_settings
from app.core.logging import get_logger

logger = get_logger(__name__)
_client: AsyncIOMotorClient | None = None
_database: AsyncIOMotorDatabase | None = None


def init_engine(
    settings: Settings | None = None, *, pool_size: int = 10, max_overflow: int = 20
) -> AsyncIOMotorClient:
    """Initialize the shared Motor client (legacy name kept for startup callers)."""
    global _client, _database
    if _client is not None:
        return _client
    settings = settings or get_settings()
    logger.info("Initializing MongoDB client")
    _client = AsyncIOMotorClient(
        settings.DATABASE_URI,
        maxPoolSize=max(1, pool_size + max_overflow),
        minPoolSize=min(2, max(1, pool_size)),
        serverSelectionTimeoutMS=5000,
        connectTimeoutMS=5000,
        retryWrites=True,
        tz_aware=True,
    )
    _database = _client[settings.DATABASE_NAME]
    return _client


def get_client() -> AsyncIOMotorClient:
    if _client is None:
        raise RuntimeError("MongoDB client is not initialized; call init_engine() first")
    return _client


def get_database() -> AsyncIOMotorDatabase:
    if _database is None:
        raise RuntimeError("MongoDB database is not initialized; call init_engine() first")
    return _database


@asynccontextmanager
async def get_session() -> AsyncIterator[object]:
    """Yield an async Mongo unit of work for legacy service boundaries."""
    from app.database.mongo_session import MongoSession

    session = MongoSession()
    try:
        yield session
        await session.commit()
    except Exception:
        await session.rollback()
        raise
    finally:
        await session.close()


def get_session_factory():
    """Return the Mongo unit-of-work context factory for async legacy callers."""
    def factory():
        return get_session()
    return factory


async def close_engine() -> None:
    """Close the shared Motor connection pool cleanly."""
    global _client, _database
    if _client is not None:
        logger.info("Closing MongoDB client")
        _client.close()
    _client = None
    _database = None
