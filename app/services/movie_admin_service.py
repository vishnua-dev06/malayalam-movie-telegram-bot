"""Movie admin service — business logic for movie administration (Phase 4B.1).

Handles:
- Server-side permission verification for movie management.
- Multi-field input validation (title length, year ranges, category existence, URL safety).
- Atomic transaction execution for Movie and MovieLink entities.
- Structured audit logging (movie.add_success, movie.add_failed).
"""

from __future__ import annotations

from typing import Any
from pymongo import UpdateOne
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.constants import (
    AdminPermission,
    DEFAULT_MOVIES_PER_ROW,
    MAX_FILES_PER_MOVIE,
    MAX_LINKS_PER_MOVIE,
)
from app.core.logging import get_logger
from app.database.base import utcnow
from app.database.connection import get_database
from app.database.models import Category, MediaItem, Movie, MovieLink
from app.database.models.movie_link import VALID_LINK_TYPES, validate_url
from app.services import admin_service, audit_service, catalogue_service
from app.services.catalogue_service import PaginationResult
from app.utils.validators import is_valid_release_year

logger = get_logger(__name__)


async def validate_movie_data(
    session: AsyncSession,
    title: str,
    release_year: int | None,
    category_id: int | None,
    links: list[dict[str, str]] | None = None,
    media_files: list[dict[str, Any]] | None = None,
) -> tuple[bool, str]:
    """Validate movie details before persistence."""
    clean_title = (title or "").strip()
    if not clean_title:
        return False, "Movie title cannot be empty."
    if len(clean_title) > 256:
        return False, "Movie title cannot exceed 256 characters."

    if release_year is not None and not is_valid_release_year(release_year):
        return (
            False,
            f"Invalid release year '{release_year}'. Year must be between 1900 and 2100.",
        )

    if category_id is not None:
        cat = await session.get(Category, category_id)
        if cat is None or not cat.is_active:
            return (
                False,
                f"Selected category (ID {category_id}) does not exist or is inactive.",
            )

    if links:
        if len(links) > MAX_LINKS_PER_MOVIE:
            return (
                False,
                f"Too many links. Maximum allowed is {MAX_LINKS_PER_MOVIE} links per movie.",
            )
        for idx, link in enumerate(links, 1):
            if not isinstance(link, dict):
                return False, f"Invalid link structure at item {idx}."
            link_type = (link.get("link_type") or "").strip().upper()
            label = (link.get("label") or "").strip()
            url = (link.get("url") or "").strip()

            if not link_type or not label or not url:
                return False, f"Incomplete link specification at item {idx}."
            if link_type not in VALID_LINK_TYPES:
                return (
                    False,
                    f"Invalid link type '{link_type}' at item {idx}. Must be one of: {', '.join(sorted(VALID_LINK_TYPES))}",
                )
            if len(label) > 128:
                return False, f"Link label at item {idx} exceeds 128 characters."
            if len(url) > 1024:
                return False, f"Link URL at item {idx} exceeds 1024 characters."
            try:
                validate_url(url)
            except ValueError as ve:
                return False, f"Invalid link URL at item {idx}: {ve}"

    if media_files:
        if len(media_files) > MAX_FILES_PER_MOVIE:
            return (
                False,
                f"Too many media files. Maximum allowed is {MAX_FILES_PER_MOVIE} files per movie.",
            )
        for idx, mf in enumerate(media_files, 1):
            if not isinstance(mf, dict):
                return False, f"Invalid media file structure at item {idx}."
            file_id = (mf.get("telegram_file_id") or "").strip()
            media_type = (mf.get("media_type") or "").strip().lower()
            if not file_id:
                return False, f"Missing Telegram file_id at media item {idx}."
            if media_type not in {"video", "document"}:
                return False, f"Invalid media_type '{media_type}' at media item {idx}."

    return True, "Valid"


async def create_movie(
    session: AsyncSession,
    actor_telegram_id: int,
    data: dict[str, Any],
) -> tuple[bool, str, Movie | None]:
    """Insert a new Movie along with any MovieLink entries in an atomic transaction.

    1. Enforces centralized authorization via AdminService (`movies.manage`).
    2. Runs comprehensive input validation.
    3. Persists Movie and MovieLinks inside a single database transaction.
    4. Automatically rolls back on failure and generates audit log entries.
    """
    # 1. Authorization check
    admin = await admin_service.get_admin(session, actor_telegram_id, include_inactive=False)
    if admin is None or not admin.has_permission(AdminPermission.MOVIES_MANAGE.value):
        await audit_service.log_audit_event(
            session=session,
            actor_telegram_id=actor_telegram_id,
            action="movie.add_failed",
            success=False,
            details="Unauthorized attempt to create movie (lacks movies.manage permission)",
        )
        await session.commit()
        return False, "Unauthorized: You do not have permission to add movies.", None

    # 2. Extract and validate input data
    title = data.get("title", "")
    release_year = data.get("release_year")
    category_id = data.get("category_id")
    links_data = data.get("links") or []
    raw_media_files = data.get("media_files") or []
    # Deduplicate uploaded files before inserting to avoid unique-index failures mid-batch.
    media_files_data: list[dict[str, Any]] = []
    seen_file_ids: set[str] = set()
    seen_unique_ids: set[str] = set()
    for mf in raw_media_files:
        fid = (mf.get("telegram_file_id") or "").strip()
        uid = (mf.get("telegram_file_unique_id") or "").strip()
        if fid and fid in seen_file_ids:
            continue
        if uid and uid in seen_unique_ids:
            continue
        if fid:
            seen_file_ids.add(fid)
        if uid:
            seen_unique_ids.add(uid)
        media_files_data.append(mf)

    is_valid, err_msg = await validate_movie_data(
        session=session,
        title=title,
        release_year=release_year,
        category_id=category_id,
        links=links_data,
        media_files=media_files_data,
    )
    if not is_valid:
        await audit_service.log_audit_event(
            session=session,
            actor_telegram_id=actor_telegram_id,
            action="movie.add_failed",
            success=False,
            details=f"Validation failed: {err_msg}",
        )
        await session.commit()
        return False, err_msg, None

    # 3. Transactional persistence
    try:
        first_media = media_files_data[0] if media_files_data else None
        movie = Movie(
            title=title.strip(),
            description=data.get("description"),
            release_year=release_year,
            category_id=category_id,
            poster_file_id=data.get("poster_file_id"),
            poster_url=data.get("poster_url"),
            media_file_id=first_media["telegram_file_id"] if first_media else data.get("media_file_id"),
            media_type=first_media["media_type"] if first_media else data.get("media_type"),
            storage_channel_id=(
                first_media.get("storage_channel_id")
                if first_media
                else data.get("storage_channel_id")
            ),
            storage_message_id=(
                first_media.get("storage_message_id")
                if first_media
                else data.get("storage_message_id")
            ),
            genre=data.get("genre"),
            created_by=admin.id,
            is_active=True,
            is_latest=True,
        )
        session.add(movie)
        await session.flush()  # Allocate movie.id

        for link_info in links_data:
            link = MovieLink(
                movie_id=movie.id,
                link_type=link_info["link_type"].strip().upper(),
                label=link_info["label"].strip(),
                url=link_info["url"].strip(),
                is_active=True,
            )
            session.add(link)

        for idx, mf in enumerate(media_files_data):
            media_item = MediaItem(
                movie_id=movie.id,
                media_type=mf["media_type"].strip().lower(),
                telegram_file_id=mf["telegram_file_id"].strip(),
                telegram_file_unique_id=mf.get("telegram_file_unique_id"),
                storage_channel_id=mf.get("storage_channel_id"),
                storage_message_id=mf.get("storage_message_id"),
                caption=mf.get("caption"),
                label=mf.get("label"),
                file_name=mf.get("file_name"),
                file_size=mf.get("file_size"),
                sort_order=idx,
                is_active=True,
            )
            session.add(media_item)

        # 4. Commit database changes before recording success audit event
        await session.commit()
        details = (
            f"Created movie '{movie.title}' (id={movie.id}, "
            f"year={movie.release_year}, category_id={movie.category_id}, "
            f"links_count={len(links_data)}, files_count={len(media_files_data)})"
        )
        await audit_service.log_audit_event(
            session=session,
            actor_telegram_id=actor_telegram_id,
            action="movie.add_success",
            success=True,
            details=details,
        )
        return True, "Movie created successfully.", movie

    except Exception as exc:
        await session.rollback()
        logger.error("Failed to create movie: %s", exc, exc_info=True)
        try:
            await audit_service.log_audit_event(
                session=session,
                actor_telegram_id=actor_telegram_id,
                action="movie.add_failed",
                success=False,
                details=f"Database exception: {type(exc).__name__}",
            )
            await session.commit()
        except Exception:
            pass
        return False, "An error occurred while saving the movie to the database.", None


async def search_movies_for_admin(
    session: AsyncSession,
    query: str,
    page: int = 1,
    page_size: int = 6,
) -> PaginationResult:
    """Search movies by title for admin editing (Phase 4B.2)."""
    return await catalogue_service.search_movies(
        session=session,
        query=query,
        page=page,
        page_size=page_size,
    )


async def get_movie_for_edit(
    session: AsyncSession,
    movie_id: int,
) -> tuple[Movie | None, list[MovieLink], Category | None]:
    """Retrieve movie details, links, and category for editing (Phase 4B.2)."""
    movie = await catalogue_service.get_movie_by_id(session, movie_id)
    if movie is None or not movie.is_active:
        return None, [], None
    links = await catalogue_service.get_movie_links(session, movie_id)
    category = None
    if movie.category_id:
        category = await session.get(Category, movie.category_id)
    return movie, links, category


async def update_movie(
    session: AsyncSession,
    actor_telegram_id: int,
    movie_id: int,
    data: dict[str, Any],
) -> tuple[bool, str, Movie | None, dict[str, Any]]:
    """Update an existing Movie along with any MovieLink changes in an atomic transaction (Phase 4B.2).

    1. Enforces centralized authorization via AdminService (`movies.manage`).
    2. Verifies that the movie exists and is active.
    3. Validates updated fields (title, year, category, links).
    4. Applies modifications transactionally and preserves unchanged fields.
    5. Automatically rolls back on failure and writes structured audit logs.
    """
    # 1. Authorization check
    admin = await admin_service.get_admin(session, actor_telegram_id, include_inactive=False)
    if admin is None or not admin.has_permission(AdminPermission.MOVIES_MANAGE.value):
        await audit_service.log_audit_event(
            session=session,
            actor_telegram_id=actor_telegram_id,
            action="movie.edit_failed",
            success=False,
            details=f"Unauthorized attempt to edit movie id={movie_id} (lacks movies.manage permission)",
        )
        await session.commit()
        return False, "Unauthorized: You do not have permission to edit movies.", None, {}

    # 2. Check movie exists and is active
    movie = await session.get(Movie, movie_id)
    if movie is None or not movie.is_active:
        await audit_service.log_audit_event(
            session=session,
            actor_telegram_id=actor_telegram_id,
            action="movie.edit_failed",
            success=False,
            details=f"Movie not found or inactive (id={movie_id})",
        )
        await session.commit()
        return False, "Movie not found or has been removed from the catalogue.", None, {}

    # 3. Field validation
    # Title validation
    if "title" in data:
        new_title = str(data["title"] or "").strip()
        if not new_title:
            return False, "Movie title cannot be empty.", None, {}
        if len(new_title) > 256:
            return False, "Movie title cannot exceed 256 characters.", None, {}

    # Release year validation
    if "release_year" in data:
        new_year = data["release_year"]
        if new_year is not None and not is_valid_release_year(new_year):
            return (
                False,
                f"Invalid release year '{new_year}'. Year must be between 1900 and 2100.",
                None,
                {},
            )

    # Category validation
    if "category_id" in data:
        new_cat_id = data["category_id"]
        if new_cat_id is not None:
            cat = await session.get(Category, new_cat_id)
            if cat is None or not cat.is_active:
                return (
                    False,
                    f"Selected category (ID {new_cat_id}) does not exist or is inactive.",
                    None,
                    {},
                )

    # Links validation
    if "links" in data:
        new_links = data["links"]
        if new_links is not None:
            if len(new_links) > MAX_LINKS_PER_MOVIE:
                return (
                    False,
                    f"Too many links. Maximum allowed is {MAX_LINKS_PER_MOVIE} links per movie.",
                    None,
                    {},
                )
            for idx, lk in enumerate(new_links, 1):
                if not isinstance(lk, dict):
                    return False, f"Invalid link structure at item {idx}.", None, {}
                l_type = (lk.get("link_type") or "").strip().upper()
                label = (lk.get("label") or "").strip()
                url = (lk.get("url") or "").strip()

                if not l_type or not label or not url:
                    return False, f"Incomplete link specification at item {idx}.", None, {}
                if l_type not in VALID_LINK_TYPES:
                    return (
                        False,
                        f"Invalid link type '{l_type}' at item {idx}. Must be one of: {', '.join(sorted(VALID_LINK_TYPES))}",
                        None,
                        {},
                    )
                if len(label) > 128:
                    return False, f"Link label at item {idx} exceeds 128 characters.", None, {}
                if len(url) > 1024:
                    return False, f"Link URL at item {idx} exceeds 1024 characters.", None, {}
                try:
                    validate_url(url)
                except ValueError as ve:
                    return False, f"Invalid link URL at item {idx}: {ve}", None, {}

    # Description validation
    if "description" in data:
        new_desc = data["description"]
        if new_desc is not None and len(str(new_desc).strip()) > 3000:
            return False, "Movie description cannot exceed 3000 characters.", None, {}

    # 4. Apply transactional changes and record changed fields
    changed_fields: dict[str, dict[str, Any]] = {}
    try:
        # Title
        if "title" in data:
            new_title = str(data["title"]).strip()
            if new_title != movie.title:
                changed_fields["title"] = {"old": movie.title, "new": new_title}
                movie.title = new_title

        # Description
        if "description" in data:
            new_desc = data["description"]
            clean_desc = new_desc.strip() if new_desc is not None else None
            if clean_desc != movie.description:
                changed_fields["description"] = {"old": movie.description, "new": clean_desc}
                movie.description = clean_desc

        # Release year
        if "release_year" in data:
            new_year = data["release_year"]
            if new_year != movie.release_year:
                changed_fields["release_year"] = {"old": movie.release_year, "new": new_year}
                movie.release_year = new_year

        # Category
        if "category_id" in data:
            new_cat_id = data["category_id"]
            if new_cat_id != movie.category_id:
                changed_fields["category_id"] = {"old": movie.category_id, "new": new_cat_id}
                movie.category_id = new_cat_id

        # Reset display_order when moving a movie to another category or year
        if ("release_year" in changed_fields or "category_id" in changed_fields) and movie.display_order != 0:
            changed_fields["display_order"] = {"old": movie.display_order, "new": 0}
            movie.display_order = 0

        # Poster
        poster_action = data.get("poster_action", "keep")
        if poster_action == "replace" and "poster_file_id" in data:
            new_poster = data["poster_file_id"]
            if new_poster != movie.poster_file_id:
                changed_fields["poster_file_id"] = {"old": movie.poster_file_id, "new": new_poster}
                movie.poster_file_id = new_poster
        elif poster_action == "remove":
            if movie.poster_file_id is not None:
                changed_fields["poster_file_id"] = {"old": movie.poster_file_id, "new": None}
                movie.poster_file_id = None

        # Links
        if "links" in data:
            new_links = data["links"]
            existing_links_result = await session.execute(
                select(MovieLink).where(MovieLink.movie_id == movie.id, MovieLink.is_active == True)
            )
            existing_links = list(existing_links_result.scalars().all())

            # Detect differences
            links_changed = False
            if len(new_links) != len(existing_links):
                links_changed = True
            else:
                for old_lk, n_lk in zip(existing_links, new_links):
                    if (
                        old_lk.link_type != n_lk["link_type"].strip().upper()
                        or old_lk.label != n_lk["label"].strip()
                        or old_lk.url != n_lk["url"].strip()
                    ):
                        links_changed = True
                        break

            if links_changed:
                changed_fields["links"] = {
                    "old_count": len(existing_links),
                    "new_count": len(new_links),
                }
                # Insert replacement links before removing old ones so a failure never leaves zero links.
                for lk_info in new_links:
                    new_link_obj = MovieLink(
                        movie_id=movie.id,
                        link_type=lk_info["link_type"].strip().upper(),
                        label=lk_info["label"].strip(),
                        url=lk_info["url"].strip(),
                        is_active=True,
                    )
                    session.add(new_link_obj)
                await session.flush()

                for el in existing_links:
                    session.delete(el)

        # 5. Commit database changes before recording success audit event
        await session.commit()
        changed_names = list(changed_fields.keys())
        details = (
            f"Updated movie '{movie.title}' (id={movie.id}, "
            f"changed={changed_names or ['none']})"
        )
        await audit_service.log_audit_event(
            session=session,
            actor_telegram_id=actor_telegram_id,
            action="movie.edit_success",
            success=True,
            details=details,
        )
        return True, "Movie updated successfully.", movie, changed_fields

    except Exception as exc:
        await session.rollback()
        logger.error("Failed to update movie %d: %s", movie_id, exc, exc_info=True)
        try:
            await audit_service.log_audit_event(
                session=session,
                actor_telegram_id=actor_telegram_id,
                action="movie.edit_failed",
                success=False,
                details=f"Database exception while editing movie {movie_id}: {type(exc).__name__}",
            )
            await session.commit()
        except Exception:
            pass
        return False, "An error occurred while saving movie changes.", None, {}


async def soft_delete_movie(
    session: AsyncSession,
    actor_telegram_id: int,
    movie_id: int,
) -> tuple[bool, str, Movie | None]:
    """Soft delete a movie by setting is_active=False and deleted_at=utcnow().

    Never permanently deletes the movie record from the database.
    Also deactivates all associated active links (link.is_active=False).
    Emits movie.deleted audit log on success, or movie.delete_failed on failure.
    """
    # 1. Server-side authorization check
    admin = await admin_service.get_admin(session, actor_telegram_id, include_inactive=False)
    if admin is None or not admin.has_permission(AdminPermission.MOVIES_MANAGE.value):
        await audit_service.log_audit_event(
            session=session,
            actor_telegram_id=actor_telegram_id,
            action="movie.delete_failed",
            success=False,
            details=f"Unauthorized attempt to delete movie {movie_id} (lacks movies.manage permission)",
        )
        await session.commit()
        return False, "Unauthorized: You do not have permission to delete movies.", None

    # 2. Fetch movie
    movie = await session.get(Movie, movie_id)
    if movie is None:
        return False, f"Movie with ID {movie_id} does not exist.", None
    if not movie.is_active:
        return False, f"Movie '{movie.title}' (ID {movie_id}) is already inactive/deleted.", movie

    try:
        # 3. Soft-delete movie
        movie.is_active = False
        movie.deleted_at = utcnow()

        # 4. Deactivate associated links
        links_result = await session.execute(
            select(MovieLink).where(
                MovieLink.movie_id == movie.id, MovieLink.is_active == True
            )
        )
        active_links = list(links_result.scalars().all())
        for link in active_links:
            link.is_active = False

        # 5. Audit log
        details = (
            f"Soft-deleted movie '{movie.title}' (id={movie.id}, "
            f"deactivated_links={len(active_links)}, "
            f"deleted_at={movie.deleted_at.isoformat()})"
        )
        await audit_service.log_audit_event(
            session=session,
            actor_telegram_id=actor_telegram_id,
            action="movie.deleted",
            success=True,
            details=details,
        )
        await session.commit()
        return True, f"Movie '{movie.title}' has been successfully soft-deleted.", movie

    except Exception as exc:
        await session.rollback()
        logger.error("Failed to soft-delete movie %d: %s", movie_id, exc, exc_info=True)
        try:
            await audit_service.log_audit_event(
                session=session,
                actor_telegram_id=actor_telegram_id,
                action="movie.delete_failed",
                success=False,
                details=f"Database exception while deleting movie {movie_id}: {type(exc).__name__}",
            )
            await session.commit()
        except Exception:
            pass
        return False, "An error occurred while deleting the movie.", None


_VALID_MOVE_ACTIONS = frozenset({"left", "right", "up", "down", "top"})


async def move_movie(
    session: AsyncSession,
    actor_telegram_id: int,
    category_id: int,
    year: int,
    movie_id: int,
    action: str,
) -> tuple[bool, str, list[int]]:
    """Reorder an active movie within its (category_id, year) list using bulk_write.

    Actions: ``left`` (-1), ``right`` (+1), ``up`` (-movies_per_row),
    ``down`` (+movies_per_row), ``top`` (index 0).
    Saves ``display_order = 1..N`` for the whole list so newly added movies
    (``display_order = 0``) always appear above reordered movies.
    """
    norm_action = (action or "").strip().lower()
    if norm_action not in _VALID_MOVE_ACTIONS:
        return False, f"Invalid move action '{action}'.", []

    admin = await admin_service.get_admin(session, actor_telegram_id, include_inactive=False)
    if admin is None or not admin.has_permission(AdminPermission.MOVIES_MANAGE.value):
        await audit_service.log_audit_event(
            session=session,
            actor_telegram_id=actor_telegram_id,
            action="movie.reorder_failed",
            success=False,
            details=f"Unauthorized reorder attempt (movie_id={movie_id}, action={norm_action})",
        )
        return False, "Unauthorized: You do not have permission to reorder movies.", []

    db = get_database()

    # Read movies_per_row fresh from settings
    per_row_doc = await db.settings.find_one({"key": "movies_per_row"}, {"_id": 0, "value": 1})
    try:
        movies_per_row = int(per_row_doc["value"]) if per_row_doc and per_row_doc.get("value") is not None else DEFAULT_MOVIES_PER_ROW
    except (TypeError, ValueError):
        movies_per_row = DEFAULT_MOVIES_PER_ROW
    movies_per_row = max(1, min(movies_per_row, 3))

    # Read active movies fresh (bypass cache), sorted by display_order ASC, id DESC
    docs = await db.movies.find(
        {"category_id": category_id, "release_year": year, "is_active": True},
        {"_id": 0, "id": 1, "display_order": 1, "title": 1},
    ).sort([("display_order", 1), ("id", -1)]).to_list(None)

    if not docs:
        return False, "No active movies found in this category and year.", []

    current_idx = next((i for i, d in enumerate(docs) if int(d["id"]) == int(movie_id)), None)
    if current_idx is None:
        return False, f"Movie {movie_id} not found in this category and year.", []

    last_idx = len(docs) - 1
    if norm_action == "left":
        target_idx = max(0, current_idx - 1)
    elif norm_action == "right":
        target_idx = min(last_idx, current_idx + 1)
    elif norm_action in {"up", "down"}:
        from app.keyboards.movie_list import layout_movie_rows

        pairs = [
            (str(d["title"]), Movie(id=int(d["id"]), title=str(d["title"])))
            for d in docs
        ]
        rows = layout_movie_rows(pairs)
        flat_index_by_id = {int(d["id"]): i for i, d in enumerate(docs)}
        row_idx = col_idx = 0
        for r_i, row in enumerate(rows):
            for c_i, (_, mv) in enumerate(row):
                if mv.id == int(movie_id):
                    row_idx, col_idx = r_i, c_i
                    break

        if norm_action == "up":
            if row_idx == 0:
                target_idx = 0
            else:
                src_len = len(rows[row_idx])
                dst_row = rows[row_idx - 1]
                dst_len = len(dst_row)
                src_center = (col_idx + 0.5) / src_len
                best_col = min(
                    range(dst_len),
                    key=lambda j: (abs((j + 0.5) / dst_len - src_center), abs(j - col_idx)),
                )
                target_idx = flat_index_by_id[dst_row[best_col][1].id]
        else:  # down
            if row_idx == len(rows) - 1:
                target_idx = last_idx
            else:
                src_len = len(rows[row_idx])
                dst_row = rows[row_idx + 1]
                dst_len = len(dst_row)
                src_center = (col_idx + 0.5) / src_len
                best_col = min(
                    range(dst_len),
                    key=lambda j: (abs((j + 0.5) / dst_len - src_center), abs(j - col_idx)),
                )
                target_idx = flat_index_by_id[dst_row[best_col][1].id]
    else:  # top
        target_idx = 0

    item = docs.pop(current_idx)
    docs.insert(target_idx, item)

    now = utcnow()
    ops = [
        UpdateOne(
            {"id": int(doc["id"])},
            {"$set": {"display_order": pos, "updated_at": now}},
        )
        for pos, doc in enumerate(docs, start=1)
    ]
    await db.movies.bulk_write(ops, ordered=True)

    ordered_ids = [int(doc["id"]) for doc in docs]
    catalogue_service.clear_catalogue_cache()

    await audit_service.log_audit_event(
        session=session,
        actor_telegram_id=actor_telegram_id,
        action="movie.reorder",
        success=True,
        details=(
            f"Reordered movie '{item.get('title', movie_id)}' (id={movie_id}, "
            f"category_id={category_id}, year={year}, action={norm_action}, "
            f"from={current_idx + 1}, to={target_idx + 1}, total={len(docs)})"
        ),
    )
    return True, f"Moved '{item.get('title', movie_id)}' ({norm_action}).", ordered_ids

