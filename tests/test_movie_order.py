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


@pytest.mark.asyncio
async def test_move_movie_actions_ends_odd_rows_and_new_movie_above(mongomock_db) -> None:
    await _seed_admin_and_categories(mongomock_db)
    await mongomock_db.settings.insert_one({"key": "movies_per_row", "value": "2"})
    now = datetime.now(UTC)
    # 5 movies (odd row count with 2 per row). Initial order (display_order=0, id DESC): [5, 4, 3, 2, 1]
    await mongomock_db.movies.insert_many(
        [
            {"id": i, "title": f"M{i}", "release_year": 2026, "category_id": 1, "is_active": True, "display_order": 0, "created_at": now, "updated_at": now}
            for i in range(1, 6)
        ]
    )

    async with get_session() as session:
        # Left at start clamps to index 0, saves 1..5
        ok, _, order = await movie_admin_service.move_movie(session, OWNER_ID, 1, 2026, 5, "left")
        assert ok is True and order == [5, 4, 3, 2, 1]

        # Right on M5 -> [4, 5, 3, 2, 1]
        ok, _, order = await movie_admin_service.move_movie(session, OWNER_ID, 1, 2026, 5, "right")
        assert ok is True and order == [4, 5, 3, 2, 1]

        # Down on M5 (row 0 col 1 of [4,5,3] -> row 1 of [2,1], nearest by center+col tiebreak is col 1 = id 1 at idx 4)
        ok, _, order = await movie_admin_service.move_movie(session, OWNER_ID, 1, 2026, 5, "down")
        assert ok is True and order == [4, 3, 2, 1, 5]

        # Down on M5 (already on bottom row) clamps to last (idx 4) -> [4, 3, 2, 1, 5]
        ok, _, order = await movie_admin_service.move_movie(session, OWNER_ID, 1, 2026, 5, "down")
        assert ok is True and order == [4, 3, 2, 1, 5]

        # Right on last item clamps -> stays [4, 3, 2, 1, 5]
        ok, _, order = await movie_admin_service.move_movie(session, OWNER_ID, 1, 2026, 5, "right")
        assert ok is True and order == [4, 3, 2, 1, 5]

        # Up on M5 (row 1 col 1 of [1,5] -> row 0 of [4,3,2], nearest is 3 or 2)
        ok, _, order = await movie_admin_service.move_movie(session, OWNER_ID, 1, 2026, 5, "up")
        assert ok is True and order.index(5) in (1, 2)

        # Top on M1 -> index 0
        ok, _, order = await movie_admin_service.move_movie(session, OWNER_ID, 1, 2026, 1, "top")
        assert ok is True and order[0] == 1

    # Verify stored display_orders are 1..5
    docs = await mongomock_db.movies.find({"category_id": 1, "release_year": 2026}).sort("display_order", 1).to_list(None)
    assert [d["display_order"] for d in docs] == [1, 2, 3, 4, 5]
    expected_tail = [int(d["id"]) for d in docs]

    # Verify audit log recorded
    assert await mongomock_db.audit_logs.count_documents({"action": "movie.reorder"}) >= 1

    # Newly added movie with display_order=0 shows ABOVE all reordered movies (1..5)
    async with get_session() as session:
        ok, _, new_mv = await movie_admin_service.create_movie(
            session, OWNER_ID, {"title": "BrandNew", "release_year": 2026, "category_id": 1}
        )
        assert ok is True and new_mv.display_order == 0
        res = await catalogue_service.get_movies_by_category_and_year(session, 1, 2026)
        assert res.items[0].id == new_mv.id
        assert [m.id for m in res.items[1:]] == expected_tail


@pytest.mark.asyncio
async def test_move_movie_across_multiple_pages_and_unauthorized(mongomock_db) -> None:
    await _seed_admin_and_categories(mongomock_db)
    await mongomock_db.settings.insert_one({"key": "movies_per_row", "value": "3"})
    now = datetime.now(UTC)
    # 12 movies across 2 pages (page_size=10). Initial order: [12, 11, ..., 1]
    await mongomock_db.movies.insert_many(
        [
            {"id": i, "title": f"P{i}", "release_year": 2026, "category_id": 1, "is_active": True, "display_order": 0, "created_at": now, "updated_at": now}
            for i in range(1, 13)
        ]
    )

    # Non-admin rejected
    async with get_session() as session:
        ok, msg, order = await movie_admin_service.move_movie(session, 999999, 1, 2026, 1, "top")
        assert ok is False and "unauthorized" in msg.lower() and order == []

    # Invalid action rejected
    async with get_session() as session:
        ok, msg, order = await movie_admin_service.move_movie(session, OWNER_ID, 1, 2026, 1, "diagonal")
        assert ok is False and "invalid" in msg.lower() and order == []

    # Move item from page 2 (id=1, idx=11) up by movies_per_row=3 -> idx=8 (now on page 1!)
    async with get_session() as session:
        ok, _, order = await movie_admin_service.move_movie(session, OWNER_ID, 1, 2026, 1, "up")
        assert ok is True
        assert order.index(1) == 8
        page1 = await catalogue_service.get_movies_by_category_and_year(session, 1, 2026, page=1, page_size=10)
        assert 1 in [m.id for m in page1.items]

