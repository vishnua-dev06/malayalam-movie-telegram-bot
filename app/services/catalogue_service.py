"""Catalogue database services — all async SQLAlchemy queries for the movie catalogue."""

from __future__ import annotations

from dataclasses import dataclass
from collections import OrderedDict
from functools import wraps
import time
from typing import Sequence

from sqlalchemy import event, select, func, or_, desc
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session
from sqlalchemy.orm import load_only, noload

from app.database.models import Category, MediaItem, Movie, MovieLink, Setting
from app.core.logging import get_logger
from app.services.cache_support import is_postgresql_session

logger = get_logger(__name__)

_CATALOGUE_CACHE_TTL_SECONDS = 30.0
_CATALOGUE_CACHE_MAX_ENTRIES = 512
_catalogue_cache: OrderedDict[tuple, tuple[float, object]] = OrderedDict()
_CACHE_MISS = object()


def clear_catalogue_cache() -> None:
    _catalogue_cache.clear()


@event.listens_for(Session, "before_flush")
def _mark_catalogue_write(session: Session, flush_context, instances) -> None:
    if any(
        isinstance(row, (Category, Movie, Setting))
        for row in (*session.new, *session.dirty, *session.deleted)
    ):
        session.info["catalogue_cache_changed"] = True


@event.listens_for(Session, "after_commit")
def _clear_catalogue_after_commit(session: Session) -> None:
    if session.info.pop("catalogue_cache_changed", False):
        clear_catalogue_cache()


@event.listens_for(Session, "after_rollback")
def _clear_rolled_back_catalogue_write(session: Session) -> None:
    session.info.pop("catalogue_cache_changed", None)


def _cached_catalogue_result(function):
    """Short bounded cache for read-only catalogue pages and their inputs."""
    @wraps(function)
    async def wrapped(session: AsyncSession, *args, **kwargs):
        if not is_postgresql_session(session):
            return await function(session, *args, **kwargs)
        key = (function.__name__, args, tuple(sorted(kwargs.items())))
        now = time.monotonic()
        entry = _catalogue_cache.get(key, _CACHE_MISS)
        if entry is not _CACHE_MISS:
            expires_at, value = entry
            if now < expires_at:
                _catalogue_cache.move_to_end(key)
                return value
            _catalogue_cache.pop(key, None)
        value = await function(session, *args, **kwargs)
        _catalogue_cache[key] = (time.monotonic() + _CATALOGUE_CACHE_TTL_SECONDS, value)
        _catalogue_cache.move_to_end(key)
        while len(_catalogue_cache) > _CATALOGUE_CACHE_MAX_ENTRIES:
            _catalogue_cache.popitem(last=False)
        return value
    return wrapped


@dataclass(slots=True)
class PaginationResult:
    items: Sequence[Movie]
    total_count: int
    page: int
    page_size: int
    total_pages: int

    @property
    def has_previous(self) -> bool:
        return self.page > 1

    @property
    def has_next(self) -> bool:
        return self.page < self.total_pages


@_cached_catalogue_result
async def get_active_categories(session: AsyncSession) -> Sequence[Category]:
    """Get all active categories ordered by display_order."""
    result = await session.execute(
        select(Category)
        .where(Category.is_active == True)
        .order_by(Category.display_order, Category.id)
    )
    return result.scalars().all()


@_cached_catalogue_result
async def get_category_by_slug(session: AsyncSession, slug: str) -> Category | None:
    """Get category by slug."""
    result = await session.execute(
        select(Category).where(Category.slug == slug, Category.is_active == True)
    )
    return result.scalar_one_or_none()


@_cached_catalogue_result
async def get_available_years(session: AsyncSession, category_id: int) -> list[int]:
    """Get distinct release years for active movies in a category, descending."""
    result = await session.execute(
        select(Movie.release_year)
        .where(
            Movie.category_id == category_id,
            Movie.is_active == True,
            Movie.release_year.is_not(None)
        )
        .distinct()
        .order_by(desc(Movie.release_year))
    )
    return [row[0] for row in result.all()]


async def _run_paginated_movie_query(
    session: AsyncSession,
    *,
    where_clauses: tuple,
    order_by: tuple,
    list_options: tuple,
    page: int,
    page_size: int,
) -> PaginationResult:
    """Execute a paginated Movie query with a single window-count roundtrip when in range."""
    page = max(1, page)
    offset = (page - 1) * page_size
    result = await session.execute(
        select(Movie, func.count().over().label("_total_count"))
        .options(*list_options)
        .where(*where_clauses)
        .order_by(*order_by)
        .offset(offset)
        .limit(page_size)
    )
    rows = result.all()

    if rows:
        total_count = int(rows[0][1] or 0)
        total_pages = max(1, (total_count + page_size - 1) // page_size)
        items = [row[0] for row in rows]
    elif page == 1:
        total_count = 0
        total_pages = 1
        items = []
    else:
        count_result = await session.execute(
            select(func.count(Movie.id)).where(*where_clauses)
        )
        total_count = count_result.scalar() or 0
        total_pages = max(1, (total_count + page_size - 1) // page_size)
        page = min(page, total_pages)
        if total_count == 0:
            items = []
        else:
            clamped_offset = (page - 1) * page_size
            clamped_res = await session.execute(
                select(Movie)
                .options(*list_options)
                .where(*where_clauses)
                .order_by(*order_by)
                .offset(clamped_offset)
                .limit(page_size)
            )
            items = clamped_res.scalars().all()

    return PaginationResult(
        items=items,
        total_count=total_count,
        page=page,
        page_size=page_size,
        total_pages=total_pages,
    )


@_cached_catalogue_result
async def get_movies_by_category_and_year(
    session: AsyncSession,
    category_id: int,
    year: int,
    page: int = 1,
    page_size: int = 20,
) -> PaginationResult:
    """Get paginated movies for a category and year in a single query when in range."""
    return await _run_paginated_movie_query(
        session,
        where_clauses=(
            Movie.category_id == category_id,
            Movie.release_year == year,
            Movie.is_active == True,
        ),
        order_by=(Movie.display_order, Movie.id),
        list_options=(
            noload("*"),
            load_only(Movie.id, Movie.title, Movie.release_year, Movie.display_order),
        ),
        page=page,
        page_size=page_size,
    )


@_cached_catalogue_result
async def search_movies(
    session: AsyncSession,
    query: str,
    page: int = 1,
    page_size: int = 20,
) -> PaginationResult:
    """Search movies by title or alternate_titles (case-insensitive partial match)."""
    search_term = f"%{query.lower()}%"

    count_result = await session.execute(
        select(func.count(Movie.id)).where(
            Movie.is_active == True,
            or_(
                func.lower(Movie.title).like(search_term),
                func.lower(Movie.alternate_titles).like(search_term),
            ),
        )
    )
    total_count = count_result.scalar() or 0
    total_pages = max(1, (total_count + page_size - 1) // page_size)
    page = max(1, min(page, total_pages))

    offset = (page - 1) * page_size
    result = await session.execute(
        select(Movie)
        .options(
            noload("*"),
            load_only(Movie.id, Movie.title, Movie.release_year),
        )
        .where(
            Movie.is_active == True,
            or_(
                func.lower(Movie.title).like(search_term),
                func.lower(Movie.alternate_titles).like(search_term),
            ),
        )
        .order_by(Movie.release_year.desc().nullslast(), Movie.title)
        .offset(offset)
        .limit(page_size)
    )
    items = result.scalars().all()

    return PaginationResult(
        items=items,
        total_count=total_count,
        page=page,
        page_size=page_size,
        total_pages=total_pages,
    )


async def get_movie_by_id(session: AsyncSession, movie_id: int) -> Movie | None:
    """Get a single movie by ID (active only)."""
    result = await session.execute(
        select(Movie).where(Movie.id == movie_id, Movie.is_active == True)
    )
    return result.scalar_one_or_none()


@_cached_catalogue_result
async def get_catalogue_display_settings(session: AsyncSession) -> tuple[int, int]:
    """Fetch (catalogue_page_size, movies_per_row) in a single SQL query."""
    result = await session.execute(
        select(Setting.key, Setting.value).where(
            Setting.key.in_(["catalogue_page_size", "movies_per_row"])
        )
    )
    vals = {k: v for k, v in result.all()}
    page_size = int(vals["catalogue_page_size"]) if vals.get("catalogue_page_size", "").isdigit() else 20
    per_row = int(vals["movies_per_row"]) if vals.get("movies_per_row", "").isdigit() else 2
    return page_size, per_row


async def get_movie_delivery_bundle(
    session: AsyncSession, movie_id: int
) -> tuple[Movie | None, str | None, list[MediaItem]]:
    """Fetch active Movie (lean), best poster, and active MediaItems in 2 lean queries."""
    movie_res = await session.execute(
        select(Movie)
        .options(noload("*"))
        .where(Movie.id == movie_id, Movie.is_active == True)
    )
    movie = movie_res.scalar_one_or_none()
    if movie is None:
        return None, None, []

    poster = movie.poster_file_id or movie.poster_url
    items_res = await session.execute(
        select(MediaItem)
        .options(noload("*"))
        .where(MediaItem.movie_id == movie.id, MediaItem.is_active == True)
        .order_by(MediaItem.sort_order, MediaItem.id)
    )
    return movie, poster, list(items_res.scalars().all())


async def get_movie_with_details(session: AsyncSession, movie_id: int) -> Movie | None:
    """Get a single movie by ID with links and media items loaded."""
    result = await session.execute(
        select(Movie)
        .where(Movie.id == movie_id, Movie.is_active == True)
    )
    return result.scalar_one_or_none()


async def get_movie_links(session: AsyncSession, movie_id: int) -> list[MovieLink]:
    """Get all active links for a movie, ordered by link_type."""
    result = await session.execute(
        select(MovieLink)
        .where(MovieLink.movie_id == movie_id, MovieLink.is_active == True)
        .order_by(MovieLink.link_type, MovieLink.id)
    )
    return list(result.scalars().all())


async def get_movie_poster_url(session: AsyncSession, movie_id: int) -> str | None:
    """Get the best available poster for a movie.
    Priority: poster_file_id (Telegram) > poster_url.
    Returns the file_id or URL, or None if no poster available.
    """
    result = await session.execute(
        select(Movie.poster_file_id, Movie.poster_url).where(
            Movie.id == movie_id, Movie.is_active == True
        )
    )
    row = result.first()
    if not row:
        return None
    if row.poster_file_id:
        return row.poster_file_id
    return row.poster_url


async def get_movie_media_info(session: AsyncSession, movie_id: int) -> dict | None:
    """Get media delivery info for a movie.
    Returns dict with media_file_id, media_type, storage_message_id, storage_channel_id
    if media is configured, otherwise None.
    """
    result = await session.execute(
        select(
            Movie.media_file_id,
            Movie.media_type,
            Movie.storage_message_id,
            Movie.storage_channel_id,
        ).where(Movie.id == movie_id, Movie.is_active == True)
    )
    row = result.first()
    if not row or not row.media_file_id:
        return None
    return {
        "media_file_id": row.media_file_id,
        "media_type": row.media_type,
        "storage_message_id": row.storage_message_id,
        "storage_channel_id": row.storage_channel_id,
    }


