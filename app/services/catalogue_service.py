"""Catalogue database services — all async SQLAlchemy queries for the movie catalogue."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Sequence

from sqlalchemy import select, func, or_, desc
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import noload

from app.database.models import Category, MediaItem, Movie, MovieLink, Setting
from app.core.logging import get_logger

logger = get_logger(__name__)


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


async def get_active_categories(session: AsyncSession) -> Sequence[Category]:
    """Get all active categories ordered by display_order."""
    result = await session.execute(
        select(Category)
        .where(Category.is_active == True)
        .order_by(Category.display_order, Category.id)
    )
    return result.scalars().all()


async def get_category_by_slug(session: AsyncSession, slug: str) -> Category | None:
    """Get category by slug."""
    result = await session.execute(
        select(Category).where(Category.slug == slug, Category.is_active == True)
    )
    return result.scalar_one_or_none()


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


async def get_movies_by_category_and_year(
    session: AsyncSession,
    category_id: int,
    year: int,
    page: int = 1,
    page_size: int = 20,
) -> PaginationResult:
    """Get paginated movies for a category and year."""
    # Count total
    count_result = await session.execute(
        select(func.count(Movie.id)).where(
            Movie.category_id == category_id,
            Movie.release_year == year,
            Movie.is_active == True,
        )
    )
    total_count = count_result.scalar() or 0
    total_pages = max(1, (total_count + page_size - 1) // page_size)
    page = max(1, min(page, total_pages))

    # Get items (noload("*") avoids unnecessary selectin queries for links/media/category)
    offset = (page - 1) * page_size
    result = await session.execute(
        select(Movie)
        .options(noload("*"))
        .where(
            Movie.category_id == category_id,
            Movie.release_year == year,
            Movie.is_active == True,
        )
        .order_by(Movie.display_order, Movie.id)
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


async def get_latest_movies(
    session: AsyncSession,
    page: int = 1,
    page_size: int = 20,
) -> PaginationResult:
    """Get paginated latest movies (is_latest=True, is_active=True)."""
    count_result = await session.execute(
        select(func.count(Movie.id)).where(
            Movie.is_latest == True,
            Movie.is_active == True,
        )
    )
    total_count = count_result.scalar() or 0
    total_pages = max(1, (total_count + page_size - 1) // page_size)
    page = max(1, min(page, total_pages))

    offset = (page - 1) * page_size
    result = await session.execute(
        select(Movie)
        .where(Movie.is_latest == True, Movie.is_active == True)
        .order_by(desc(Movie.release_year), desc(Movie.created_at), Movie.id)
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


async def get_featured_movies(
    session: AsyncSession,
    page: int = 1,
    page_size: int = 20,
) -> PaginationResult:
    """Get paginated featured movies (is_featured=True, is_active=True)."""
    count_result = await session.execute(
        select(func.count(Movie.id)).where(
            Movie.is_featured == True,
            Movie.is_active == True,
        )
    )
    total_count = count_result.scalar() or 0
    total_pages = max(1, (total_count + page_size - 1) // page_size)
    page = max(1, min(page, total_pages))

    offset = (page - 1) * page_size
    result = await session.execute(
        select(Movie)
        .where(Movie.is_featured == True, Movie.is_active == True)
        .order_by(Movie.display_order, Movie.id)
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


async def get_catalogue_page_size(session: AsyncSession) -> int:
    """Get catalogue page size from settings table, default 20."""
    result = await session.execute(
        select(Setting.value).where(Setting.key == "catalogue_page_size")
    )
    value = result.scalar_one_or_none()
    if value and value.isdigit():
        return int(value)
    return 20


async def get_movies_per_row(session: AsyncSession) -> int:
    """Get movies per row from settings table, default 2."""
    result = await session.execute(
        select(Setting.value).where(Setting.key == "movies_per_row")
    )
    value = result.scalar_one_or_none()
    if value and value.isdigit():
        return int(value)
    return 2


async def get_default_search_bot_url(session: AsyncSession) -> str:
    """Get default search bot URL from settings table."""
    result = await session.execute(
        select(Setting.value).where(Setting.key == "default_search_bot_url")
    )
    value = result.scalar_one_or_none()
    if value:
        return value
    return "https://t.me/MovieSearchBot"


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


async def get_movie_media_items(session: AsyncSession, movie_id: int) -> list[MediaItem]:
    """Get all active uploaded MediaItem files/parts for a movie, ordered by sort_order then id."""
    result = await session.execute(
        select(MediaItem)
        .where(MediaItem.movie_id == movie_id, MediaItem.is_active == True)
        .order_by(MediaItem.sort_order, MediaItem.id)
    )
    return list(result.scalars().all())


async def get_media_item_by_id(
    session: AsyncSession, media_item_id: int, movie_id: int
) -> MediaItem | None:
    """Get a single active MediaItem belonging to an active movie."""
    result = await session.execute(
        select(MediaItem)
        .join(Movie, MediaItem.movie_id == Movie.id)
        .where(
            MediaItem.id == media_item_id,
            MediaItem.movie_id == movie_id,
            MediaItem.is_active == True,
            Movie.is_active == True,
        )
    )
    return result.scalar_one_or_none()