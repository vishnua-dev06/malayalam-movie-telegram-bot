"""Async MongoDB reads for catalogue browsing and movie delivery."""

from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass
from functools import wraps
import re
import time
from typing import Sequence

from app.database.connection import get_database
from app.database.models import Category, MediaItem, Movie, MovieLink

_CATALOGUE_CACHE_TTL_SECONDS = 30.0
_CATALOGUE_CACHE_MAX_ENTRIES = 512
_catalogue_cache: OrderedDict[tuple, tuple[float, object]] = OrderedDict()


def clear_catalogue_cache() -> None:
    """Invalidate short lived read results immediately after catalogue writes."""
    _catalogue_cache.clear()


def _model(model_type, document):
    if document is None:
        return None
    values = dict(document)
    values.setdefault("id", values.get("_id"))
    values.pop("_id", None)
    return model_type(**values)


def _cached_catalogue_result(function):
    @wraps(function)
    async def wrapped(database, *args, **kwargs):
        key = (function.__name__, args, tuple(sorted(kwargs.items())))
        now = time.monotonic()
        entry = _catalogue_cache.get(key)
        if entry and now < entry[0]:
            _catalogue_cache.move_to_end(key)
            return entry[1]
        value = await function(database, *args, **kwargs)
        _catalogue_cache[key] = (now + _CATALOGUE_CACHE_TTL_SECONDS, value)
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
async def get_active_categories(session) -> Sequence[Category]:
    cursor = get_database().categories.find(
        {"is_active": True}, {"_id": 1, "id": 1, "name": 1, "slug": 1,
                               "description": 1, "display_order": 1, "is_active": 1}
    ).sort([("display_order", 1), ("id", 1)])
    return [_model(Category, doc) async for doc in cursor]


@_cached_catalogue_result
async def get_category_by_slug(session, slug: str) -> Category | None:
    doc = await get_database().categories.find_one(
        {"slug": slug, "is_active": True},
        {"_id": 1, "id": 1, "name": 1, "slug": 1, "description": 1,
         "display_order": 1, "is_active": 1},
    )
    return _model(Category, doc)


@_cached_catalogue_result
async def get_available_years(session, category_id: int) -> list[int]:
    pipeline = [
        {"$match": {"category_id": category_id, "is_active": True,
                     "release_year": {"$ne": None}}},
        {"$group": {"_id": "$release_year"}},
        {"$sort": {"_id": -1}},
    ]
    return [int(row["_id"]) async for row in get_database().movies.aggregate(pipeline)]


async def _run_paginated_movie_query(
    session, *, filter: dict, order_by: list[tuple[str, int]], page: int, page_size: int,
) -> PaginationResult:
    page = max(1, page)
    page_size = max(1, page_size)
    total_count = await get_database().movies.count_documents(filter)
    total_pages = max(1, (total_count + page_size - 1) // page_size)
    page = min(page, total_pages)
    projection = {"_id": 0, "id": 1, "title": 1, "release_year": 1}
    cursor = (get_database().movies.find(filter, projection)
              .sort(order_by).skip((page - 1) * page_size).limit(page_size))
    items = [_model(Movie, doc) async for doc in cursor]
    return PaginationResult(items, total_count, page, page_size, total_pages)


@_cached_catalogue_result
async def get_movies_by_category_and_year(
    session, category_id: int, year: int, page: int = 1, page_size: int = 20,
) -> PaginationResult:
    return await _run_paginated_movie_query(
        session, filter={"category_id": category_id, "release_year": year, "is_active": True},
        order_by=[("display_order", 1), ("id", 1)], page=page, page_size=page_size,
    )


@_cached_catalogue_result
async def search_movies(session, query: str, page: int = 1, page_size: int = 20) -> PaginationResult:
    escaped = re.escape(query.strip())
    filter = {"is_active": True, "$or": [
        {"title": {"$regex": escaped, "$options": "i"}},
        {"alternate_titles": {"$regex": escaped, "$options": "i"}},
    ]}
    return await _run_paginated_movie_query(
        session, filter=filter,
        order_by=[("release_year", -1), ("title", 1)], page=page, page_size=page_size,
    )


async def get_movie_by_id(session, movie_id: int) -> Movie | None:
    return _model(Movie, await get_database().movies.find_one(
        {"id": movie_id, "is_active": True}
    ))


@_cached_catalogue_result
async def get_catalogue_display_settings(session) -> tuple[int, int]:
    cursor = get_database().settings.find(
        {"key": {"$in": ["catalogue_page_size", "movies_per_row"]}},
        {"_id": 0, "key": 1, "value": 1},
    )
    vals = {doc["key"]: doc.get("value", "") async for doc in cursor}
    page_size = int(vals["catalogue_page_size"]) if vals.get("catalogue_page_size", "").isdigit() else 20
    per_row = int(vals["movies_per_row"]) if vals.get("movies_per_row", "").isdigit() else 2
    return page_size, per_row


async def get_movie_delivery_bundle(session, movie_id: int) -> tuple[Movie | None, str | None, list[MediaItem]]:
    db = get_database()
    movie_doc = await db.movies.find_one({"id": movie_id, "is_active": True})
    movie = _model(Movie, movie_doc)
    if movie is None:
        return None, None, []
    poster = movie.poster_file_id or movie.poster_url
    cursor = db.media_items.find({"movie_id": movie_id, "is_active": True}).sort(
        [("sort_order", 1), ("id", 1)]
    )
    items = [_model(MediaItem, doc) async for doc in cursor]
    return movie, poster, items


async def get_movie_with_details(session, movie_id: int) -> Movie | None:
    return await get_movie_by_id(session, movie_id)


async def get_movie_links(session, movie_id: int) -> list[MovieLink]:
    cursor = get_database().movie_links.find(
        {"movie_id": movie_id, "is_active": True}
    ).sort([("link_type", 1), ("id", 1)])
    return [_model(MovieLink, doc) async for doc in cursor]


async def get_movie_poster_url(session, movie_id: int) -> str | None:
    doc = await get_database().movies.find_one(
        {"id": movie_id, "is_active": True}, {"_id": 0, "poster_file_id": 1, "poster_url": 1}
    )
    if not doc:
        return None
    return doc.get("poster_file_id") or doc.get("poster_url")


async def get_movie_media_info(session, movie_id: int) -> dict | None:
    doc = await get_database().movies.find_one(
        {"id": movie_id, "is_active": True},
        {"_id": 0, "media_file_id": 1, "media_type": 1,
         "storage_message_id": 1, "storage_channel_id": 1},
    )
    if not doc or not doc.get("media_file_id"):
        return None
    return {key: doc.get(key) for key in (
        "media_file_id", "media_type", "storage_message_id", "storage_channel_id"
    )}
