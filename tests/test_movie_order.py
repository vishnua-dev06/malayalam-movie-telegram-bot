"""Tests for movie ordering (display_order ASC, id DESC), reset on move, and cache invalidation."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from app.core.constants import AdminRole
from app.database.connection import get_session
from app.services import catalogue_service, movie_admin_service

OWNER_ID = 7412083181


async def _seed_admin_and_categories(db) -> None:
    now = datetime.now(UTC)
    await db.admins.insert_one(
        {
            "id": 1,
            "telegram_id": OWNER_ID,
            "role": AdminRole.OWNER.value,
            "is_active": True,
            "created_at": now,
            "updated_at": now,
        }
    )
    await db.categories.insert_many(
        [
            {"id": 1, "name": "Malayalam Movies", "slug": "malayalam-movies", "is_active": True, "display_order": 0, "created_at": now},
            {"id": 2, "name": "Malayalam Dubbed Movies", "slug": "malayalam-dubbed", "is_active": True, "display_order": 1, "created_at": now},
        ]
    )


@pytest.mark.asyncio
async def test_movies_sorted_by_display_order_asc_then_id_desc(mongomock_db) -> None:
    await _seed_admin_and_categories(mongomock_db)
    now = datetime.now(UTC)
    await mongomock_db.movies.insert_many(
        [
            {"id": 10, "title": "Older", "release_year": 2026, "category_id": 1, "is_active": True, "display_order": 0, "created_at": now, "updated_at": now},
            {"id": 20, "title": "Newer", "release_year": 2026, "category_id": 1, "is_active": True, "display_order": 0, "created_at": now, "updated_at": now},
            {"id": 30, "title": "PinnedFirst", "release_year": 2026, "category_id": 1, "is_active": True, "display_order": -1, "created_at": now, "updated_at": now},
            {"id": 40, "title": "LaterOrder", "release_year": 2026, "category_id": 1, "is_active": True, "display_order": 5, "created_at": now, "updated_at": now},
        ]
    )

    async with get_session() as session:
        res = await catalogue_service.get_movies_by_category_and_year(session, 1, 2026)

    assert [m.title for m in res.items] == ["PinnedFirst", "Newer", "Older", "LaterOrder"]


@pytest.mark.asyncio
async def test_edit_resets_display_order_only_when_category_or_year_changes(mongomock_db) -> None:
    await _seed_admin_and_categories(mongomock_db)
    now = datetime.now(UTC)
    await mongomock_db.movies.insert_one(
        {"id": 50, "title": "MoveMe", "release_year": 2025, "category_id": 1, "is_active": True, "display_order": 7, "created_at": now, "updated_at": now}
    )

    # Title-only change keeps display_order=7
    async with get_session() as session:
        ok, _, mv, _ = await movie_admin_service.update_movie(session, OWNER_ID, 50, {"title": "MoveMe Renamed"})
        assert ok is True
        assert mv.display_order == 7

    # Year change resets display_order to 0
    async with get_session() as session:
        ok, _, mv, changed = await movie_admin_service.update_movie(session, OWNER_ID, 50, {"release_year": 2026})
        assert ok is True
        assert mv.display_order == 0
        assert changed["display_order"] == {"old": 7, "new": 0}

    # Restore display_order=9, then category change resets to 0
    await mongomock_db.movies.update_one({"id": 50}, {"$set": {"display_order": 9}})
    async with get_session() as session:
        ok, _, mv, changed = await movie_admin_service.update_movie(session, OWNER_ID, 50, {"category_id": 2})
        assert ok is True
        assert mv.display_order == 0
        assert changed["display_order"] == {"old": 9, "new": 0}


@pytest.mark.asyncio
async def test_catalogue_cache_cleared_after_add_edit_and_delete(mongomock_db) -> None:
    await _seed_admin_and_categories(mongomock_db)

    # Warm cache with empty list
    async with get_session() as session:
        res0 = await catalogue_service.get_movies_by_category_and_year(session, 1, 2026)
        assert res0.total_count == 0

    # ADD -> appears immediately at front with display_order=0
    async with get_session() as session:
        ok, _, m1 = await movie_admin_service.create_movie(
            session, OWNER_ID, {"title": "First", "release_year": 2026, "category_id": 1}
        )
        assert ok is True and m1.display_order == 0
        res1 = await catalogue_service.get_movies_by_category_and_year(session, 1, 2026)
        assert [m.title for m in res1.items] == ["First"]

    # ADD second -> appears BEFORE First (id DESC)
    async with get_session() as session:
        ok, _, m2 = await movie_admin_service.create_movie(
            session, OWNER_ID, {"title": "Second", "release_year": 2026, "category_id": 1}
        )
        assert ok is True and m2.display_order == 0
        res2 = await catalogue_service.get_movies_by_category_and_year(session, 1, 2026)
        assert [m.title for m in res2.items] == ["Second", "First"]

    # EDIT -> rename reflects immediately
    async with get_session() as session:
        ok, _, _, _ = await movie_admin_service.update_movie(session, OWNER_ID, m2.id, {"title": "Second v2"})
        assert ok is True
        res3 = await catalogue_service.get_movies_by_category_and_year(session, 1, 2026)
        assert [m.title for m in res3.items] == ["Second v2", "First"]

    # DELETE -> disappears immediately
    async with get_session() as session:
        ok, _, _ = await movie_admin_service.soft_delete_movie(session, OWNER_ID, m2.id)
        assert ok is True
        res4 = await catalogue_service.get_movies_by_category_and_year(session, 1, 2026)
        assert [m.title for m in res4.items] == ["First"]
