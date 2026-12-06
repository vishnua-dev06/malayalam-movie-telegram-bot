"""Alembic async environment. Reads DATABASE_URL from app settings or env."""

from __future__ import annotations

import asyncio
import os
from logging.config import fileConfig


from alembic import context
from sqlalchemy import pool
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import async_engine_from_config

from app.database.base import Base
from app.database.connection import build_asyncpg_connect_args, normalize_async_database_url
from app.database import models  # noqa: F401 - registers all models on Base.metadata

config = context.config

if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = Base.metadata


def _database_url() -> str:
    # Prefer env var (works in CI/Docker without full settings); fall back to
    # app settings if available.
    url = os.environ.get("DATABASE_URL")
    if url:
        return normalize_async_database_url(url)
    # Migration-time: try app settings, but don't crash if env vars missing.
    try:
        from app.core.config import get_settings
        return normalize_async_database_url(get_settings().DATABASE_URL)
    except Exception:
        raise RuntimeError(
            "DATABASE_URL not set in environment and app config unavailable. "
            "Set DATABASE_URL env var before running alembic."
        )


def run_migrations_offline() -> None:
    context.configure(
        url=_database_url(),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )
    with context.begin_transaction():
        context.run_migrations()


def _do_run_migrations(connection: Connection) -> None:
    context.configure(connection=connection, target_metadata=target_metadata)
    with context.begin_transaction():
        context.run_migrations()


async def run_async_migrations() -> None:
    db_url = _database_url()
    config_section = config.get_section(config.config_ini_section) or {}
    config_section["sqlalchemy.url"] = db_url
    connectable = async_engine_from_config(
        config_section,
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
        connect_args=build_asyncpg_connect_args(db_url),
    )
    async with connectable.connect() as connection:
        await connection.run_sync(_do_run_migrations)
    await connectable.dispose()


def run_migrations_online() -> None:
    asyncio.run(run_async_migrations())


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()

