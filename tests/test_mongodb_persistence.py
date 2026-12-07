"""Focused Motor-facing persistence tests using small async collection fakes."""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, patch

from app.database import init_db
from app.database.models import User as UserModel
from aiogram.types import User as TelegramUser
from app.services import catalogue_service, clone_lease, user_service


class _Collection:
    def __init__(self, rows=()):
        self.rows = list(rows)
        self.indexes = []
        self.projection = None
    async def create_index(self, keys, **kwargs):
        self.indexes.append((keys, kwargs))
    async def count_documents(self, query):
        return len(self.rows)
    def find(self, query, projection=None):
        self.projection = projection
        return _Cursor(self.rows)
    async def find_one_and_update(self, *args, **kwargs):
        return await self.find_one_and_update_mock(*args, **kwargs)
    async def update_one(self, *args, **kwargs):
        return await self.update_one_mock(*args, **kwargs)


class _Cursor:
    def __init__(self, rows): self.rows = list(rows)
    def sort(self, *_args): return self
    def skip(self, *_args): return self
    def limit(self, *_args): return self
    async def to_list(self, length=None): return self.rows[:length] if length else self.rows
    def __aiter__(self): self._iter = iter(self.rows); return self
    async def __anext__(self):
        try: return next(self._iter)
        except StopIteration: raise StopAsyncIteration


class _Database:
    def __init__(self): self.collections = {}
    def __getattr__(self, name):
        return self.collections.setdefault(name, _Collection())


def test_startup_creates_required_compound_and_unique_indexes():
    async def run():
        database = _Database()
        with patch.object(init_db, "get_database", return_value=database):
            await init_db.create_indexes()
        movies = database.movies.indexes
        assert any(keys == [("category_id", 1), ("release_year", 1),
                            ("is_active", 1), ("display_order", 1)] for keys, _ in movies)
        assert any(keys == [("is_active", 1), ("title", 1)] for keys, _ in movies)
        assert any(kwargs.get("unique") for keys, kwargs in database.users.indexes
                   if keys == [("telegram_id", 1)])
        assert any(kwargs.get("unique") and kwargs.get("sparse")
                   for keys, kwargs in database.broadcast_jobs.indexes
                   if keys == [("active_slot", 1)])
        assert any(kwargs.get("unique") for keys, kwargs in database.broadcast_recipients.indexes
                   if keys == [("job_id", 1), ("telegram_id", 1)])
    asyncio.run(run())


def test_clone_lease_uses_atomic_find_one_and_update():
    async def run():
        settings = _Collection()
        settings.find_one_and_update_mock = AsyncMock(return_value={"lease_owner": "owner"})
        db = _Database(); db.collections["settings"] = settings
        with patch.object(clone_lease, "get_database", return_value=db):
            assert await clone_lease.try_acquire(42, "owner", now=lambda: 1000)
        call = settings.find_one_and_update_mock.await_args
        assert call.kwargs["upsert"] is True
        assert call.kwargs["return_document"] is True
        assert call.args[0]["key"] == "clone_poller_lease_42"
    asyncio.run(run())


def test_catalogue_movie_pages_project_only_lightweight_fields():
    async def run():
        movies = _Collection([{"id": 7, "title": "Premalu", "release_year": 2024}])
        db = _Database(); db.collections["movies"] = movies
        catalogue_service.clear_catalogue_cache()
        with patch.object(catalogue_service, "get_database", return_value=db):
            result = await catalogue_service.get_movies_by_category_and_year(
                db, category_id=2, year=2024, page=1, page_size=20
            )
        assert result.items[0].title == "Premalu"
        assert movies.projection == {"_id": 0, "id": 1, "title": 1, "release_year": 1}
    asyncio.run(run())


def test_user_upsert_is_atomic_and_returns_saved_document():
    async def run():
        users = _Collection()
        users.find_one_and_update_mock = AsyncMock(return_value={
            "id": 1, "telegram_id": 123, "username": "alice", "first_name": "Alice",
            "last_name": None, "is_blocked": False,
        })
        db = _Database(); db.collections["users"] = users
        telegram_user = TelegramUser(id=123, is_bot=False, first_name="Alice", username="alice")
        with patch.object(user_service, "get_database", return_value=db):
            row = await user_service.upsert_user(telegram_user)
        assert isinstance(row, UserModel)
        assert row.telegram_id == 123
        assert users.find_one_and_update_mock.await_args.kwargs["upsert"] is True
        assert users.find_one_and_update_mock.await_args.args[0] == {"telegram_id": 123}
    asyncio.run(run())

