"""Admin Add Movie FSM handlers — simplified 4-step workflow.

1. Category selection (from active database categories)
2. Release year (2027..2023 buttons or typed 1900-2100)
3. Movie name (1-256 characters, rejects menu/approval buttons and commands)
4. Upload (many videos/documents + optional photo poster; DONE saves immediately)
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
import html
import uuid
import weakref
from typing import Any

from aiogram import F, Router
from aiogram.filters import Command, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.types import Message

from app.core.config import get_settings
from app.core.constants import AdminPermission, MAX_FILES_PER_MOVIE
from app.core.guards import guard_admin
from app.core.logging import get_logger
from app.database.connection import get_session
from app.database.models import Category
from app.keyboards.admin_menu import (
    build_admin_category_button_map,
    get_admin_dashboard_keyboard,
    get_movie_category_keyboard,
    get_movie_created_keyboard,
    get_movie_files_menu_keyboard,
    get_movie_title_keyboard,
    get_movie_year_keyboard,
)
from app.services import audit_service, catalogue_service, movie_admin_service
from app.states.admin import AdminMgmtStates
from app.states.catalogue import CatalogueStates
from app.states.movie import MovieAddStates
from app.utils.validators import is_valid_release_year

logger = get_logger(__name__)
router = Router(name="admin_movie")

# Per-(chat_id, user_id) async locks to serialize concurrent album/media-group uploads
# and double-DONE taps without blocking other admins or leaking memory.
_upload_locks: weakref.WeakValueDictionary[tuple[int, int], asyncio.Lock] = (
    weakref.WeakValueDictionary()
)

_IMAGE_EXTENSIONS = (".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp", ".heic", ".heif")

_RESERVED_NAV_BUTTONS = frozenset({
    "⬅️ Go Back",
    "🔙 BACK",
    "❌ CANCEL",
    "❌ Cancel",
    "🏠 Main Menu",
    "🏠 User Menu",
    "🏠 Admin Dashboard",
    "🏠 ADMIN DASHBOARD",
    "🔐 Admin Panel",
    "🎬 Add Movie",
    "✏️ Edit Movie",
    "🗑 Delete Movie",
    "🎬 Malayalam Latest Movies",
    "🌍 Malayalam Dubbed Movies",
    "📩 Movie Request",
    "📥 How to Download",
    "✅ DONE",
    "✅ DONE UPLOADING",
    "✅ Done Uploading Files",
    "🗑 Remove Last File",
    "🗑 REMOVE LAST FILE",
    "✅ Add Movie",
    "✅ Confirm Existing Movie",
    "🔍 Review Movie",
    "➕ Add as New Movie",
    "✏️ Edit Movie Details",
    "🔍 Select Existing Movie",
    "❌ Reject Upload",
})


def _get_upload_lock(message: Message) -> asyncio.Lock:
    chat_id = message.chat.id if getattr(message, "chat", None) else 0
    user_id = message.from_user.id if getattr(message, "from_user", None) else 0
    key = (chat_id, user_id)
    lock = _upload_locks.get(key)
    if lock is None:
        lock = asyncio.Lock()
        _upload_locks[key] = lock
    return lock


def _is_image_document(document: Any) -> bool:
    mime = (getattr(document, "mime_type", None) or "").strip().lower()
    if mime.startswith("image/"):
        return True
    file_name = (getattr(document, "file_name", None) or "").strip().lower()
    return bool(not mime and file_name.endswith(_IMAGE_EXTENSIONS))


# --- Step Prompts ---


async def _prompt_category_step(
    message: Message,
    state: FSMContext,
    session: Any,
    admin: Any,
) -> bool:
    """Display Step 1 (Category). Returns False if no active categories exist."""
    categories = await catalogue_service.get_active_categories(session)
    if not categories:
        await state.clear()
        await message.answer(
            "⚠️ No active categories found in the database. Please add a category first.",
            reply_markup=get_admin_dashboard_keyboard(role=admin.role),
        )
        return False

    _, displayed_categories = build_admin_category_button_map(categories)
    await state.update_data(displayed_categories=displayed_categories)
    await state.set_state(MovieAddStates.waiting_for_category)
    await message.answer(
        "📁 <b>Add New Movie — Step 1/4: Category</b>\n\n"
        "Select the catalogue category for this movie:",
        reply_markup=get_movie_category_keyboard(categories),
    )
    return True


async def _prompt_year_step(message: Message, state: FSMContext) -> None:
    """Display Step 2 (Release Year)."""
    await state.set_state(MovieAddStates.waiting_for_year)
    await message.answer(
        "📅 <b>Add New Movie — Step 2/4: Release Year</b>\n\n"
        "Select a year below or type a valid 4-digit year (1900–2100):",
        reply_markup=get_movie_year_keyboard(),
    )


async def _prompt_title_step(message: Message, state: FSMContext) -> None:
    """Display Step 3 (Movie Name)."""
    data = await state.get_data()
    year = data.get("release_year")
    year_line = f"Year: <b>{html.escape(str(year))}</b>\n\n" if year else ""
    await state.set_state(MovieAddStates.waiting_for_title)
    await message.answer(
        "🎬 <b>Add New Movie — Step 3/4: Movie Name</b>\n\n"
        f"{year_line}"
        "Please enter the movie name (1–256 characters):",
        reply_markup=get_movie_title_keyboard(),
    )


SUMMARY_DEBOUNCE_SECONDS = 3.0
TELEGRAM_MESSAGE_LIMIT = 4096


@dataclass
class _UploadBatch:
    session_token: str
    added_labels: list[str] = field(default_factory=list)
    poster_updated: bool = False
    skipped_duplicates: int = 0
    over_limit_count: int = 0
    storage_failures: int = 0


_summary_tasks: dict[tuple[int, int], asyncio.Task[None]] = {}
_pending_batches: dict[tuple[int, int], _UploadBatch] = {}


def _user_key(message: Message) -> tuple[int, int]:
    chat_id = message.chat.id if getattr(message, "chat", None) else 0
    user_id = message.from_user.id if getattr(message, "from_user", None) else 0
    return (chat_id, user_id)


def cancel_pending_upload_summary(message: Message) -> None:
    """Cancel any pending debounced upload summary for this (chat_id, user_id)."""
    key = _user_key(message)
    task = _summary_tasks.pop(key, None)
    if task is not None and not task.done():
        task.cancel()
    _pending_batches.pop(key, None)


def _cancel_timer_only(key: tuple[int, int]) -> None:
    task = _summary_tasks.pop(key, None)
    if task is not None and not task.done():
        task.cancel()


def _get_or_create_batch(key: tuple[int, int], session_token: str) -> _UploadBatch:
    batch = _pending_batches.get(key)
    if batch is None or batch.session_token != session_token:
        batch = _UploadBatch(session_token=session_token)
        _pending_batches[key] = batch
    return batch


def _format_upload_summary(
    batch: _UploadBatch,
    total_files: int,
    has_poster: bool,
    max_length: int = TELEGRAM_MESSAGE_LIMIT - 16,
) -> str:
    """Render an HTML-escaped upload summary guaranteed shorter than max_length."""
    header = "📦 <b>Upload Summary</b>"
    stats_lines = [f"<b>📁 Total Files:</b> {total_files}"]
    poster_str = "Yes (updated)" if batch.poster_updated else ("Yes" if has_poster else "No")
    stats_lines.append(f"<b>🖼️ Poster:</b> {poster_str}")
    if batch.skipped_duplicates:
        stats_lines.append(f"<b>⏭️ Duplicates skipped:</b> {batch.skipped_duplicates}")
    if batch.over_limit_count:
        stats_lines.append(
            f"<b>⚠️ Over limit (max {MAX_FILES_PER_MOVIE}):</b> {batch.over_limit_count} skipped"
        )
    if batch.storage_failures:
        stats_lines.append(
            f"<b>⚠️ Storage copy failed:</b> {batch.storage_failures} (Telegram file ID preserved)"
        )
    footer = "Tap <b>✅ DONE</b> to save immediately, or send more files/photo."
    stats_block = "\n".join(stats_lines)

    if not batch.added_labels:
        text = f"{header}\n\n{stats_block}\n\n{footer}"
        return text[:max_length]

    fixed_overhead = len(header) + len(stats_block) + len(footer) + 48
    budget = max(0, max_length - fixed_overhead)
    added_lines: list[str] = []
    used = 0
    for idx, raw_lbl in enumerate(batch.added_labels, 1):
        safe_lbl = html.escape(str(raw_lbl)[:120])
        line = f"+ {safe_lbl}"
        remaining = len(batch.added_labels) - idx
        reserve = 32 if remaining > 0 else 0
        if used + len(line) + 1 + reserve > budget:
            added_lines.append(f"… and {remaining + 1} more file(s)")
            break
        added_lines.append(line)
        used += len(line) + 1

    added_block = "<b>Added:</b>\n" + "\n".join(added_lines)
    text = f"{header}\n\n{added_block}\n\n{stats_block}\n\n{footer}"
    if len(text) >= TELEGRAM_MESSAGE_LIMIT:
        fallback = f"{header}\n\n{stats_block}\n\n{footer}"
        return fallback[: TELEGRAM_MESSAGE_LIMIT - 1]
    return text


async def _send_summary_after_debounce(
    key: tuple[int, int],
    session_token: str,
    message: Message,
    state: FSMContext,
) -> None:
    try:
        await asyncio.sleep(SUMMARY_DEBOUNCE_SECONDS)
    except asyncio.CancelledError:
        return

    try:
        current_state = await state.get_state()
        if current_state != MovieAddStates.waiting_for_files.state:
            return
        data = await state.get_data()
        if data.get("upload_session_id") != session_token:
            return

        batch = _pending_batches.pop(key, None)
        if batch is None or batch.session_token != session_token:
            return

        media_files = list(data.get("media_files", []))
        has_poster = bool(data.get("poster_file_id"))
        text = _format_upload_summary(batch, len(media_files), has_poster)
        await message.answer(
            text,
            reply_markup=get_movie_files_menu_keyboard(len(media_files)),
        )
    except asyncio.CancelledError:
        return
    except Exception:
        logger.exception("Failed sending debounced upload summary for key=%s", key)
    finally:
        if _summary_tasks.get(key) is asyncio.current_task():
            _summary_tasks.pop(key, None)


def _schedule_upload_summary(
    key: tuple[int, int],
    session_token: str,
    message: Message,
    state: FSMContext,
) -> None:
    """Cancel any existing timer and start a fresh 3-second debounce task."""
    _cancel_timer_only(key)
    task = asyncio.create_task(
        _send_summary_after_debounce(key, session_token, message, state)
    )
    _summary_tasks[key] = task


async def _ensure_upload_session_token(state: FSMContext) -> str:
    data = await state.get_data()
    token = data.get("upload_session_id")
    if not token:
        token = uuid.uuid4().hex
        await state.update_data(upload_session_id=token)
    return str(token)


async def _prompt_movie_files_step(
    message: Message,
    state: FSMContext,
    prefix: str = "",
) -> None:
    """Display Step 4 (Upload Movie Files + optional photo poster)."""
    data = await state.get_data()
    media_files = list(data.get("media_files", []))
    poster_status = "Yes" if data.get("poster_file_id") else "No"
    if not data.get("upload_session_id"):
        await state.update_data(upload_session_id=uuid.uuid4().hex)
    await state.set_state(MovieAddStates.waiting_for_files)

    if not media_files:
        files_summary = f"<b>📁 Files Uploaded: 0</b>\n<b>🖼️ Poster:</b> {poster_status}"
    else:
        lines = [
            f"<b>📁 Files Uploaded: {len(media_files)}</b>",
            f"<b>🖼️ Poster:</b> {poster_status}\n",
        ]
        for idx, mf in enumerate(media_files, 1):
            label = html.escape(str(mf.get("label") or mf.get("file_name") or f"File {idx}"))
            lines.append(f"{idx}. {label}")
        files_summary = "\n".join(lines)

    prompt_text = (
        f"{prefix}"
        "📦 <b>Add New Movie — Step 4/4: Upload</b>\n\n"
        "Send Telegram <b>videos</b> or <b>documents</b> (albums supported).\n"
        "Send a <b>photo</b> anytime to set the poster (last photo wins).\n\n"
        f"{files_summary}\n\n"
        "Tap <b>✅ DONE</b> to save immediately:"
    )
    await message.answer(
        prompt_text,
        reply_markup=get_movie_files_menu_keyboard(len(media_files)),
    )


# --- Workflow Entrypoint ---


@router.message(
    Command("addmovie"),
    StateFilter(
        None,
        CatalogueStates.MAIN_MENU,
        CatalogueStates.BROWSING_YEAR,
        CatalogueStates.BROWSING_MOVIES,
        CatalogueStates.HOW_TO_DOWNLOAD,
        AdminMgmtStates,
    ),
)
@router.message(
    F.text == "🎬 Add Movie",
    StateFilter(
        None,
        CatalogueStates.MAIN_MENU,
        CatalogueStates.BROWSING_YEAR,
        CatalogueStates.BROWSING_MOVIES,
        CatalogueStates.HOW_TO_DOWNLOAD,
        AdminMgmtStates,
    ),
)
async def start_add_movie(message: Message, state: FSMContext) -> None:
    """Initiate Add Movie workflow with permission guard and audit logging."""
    async with get_session() as session:
        admin = await guard_admin(
            message, session, required_permission=AdminPermission.MOVIES_MANAGE
        )
        if admin is None:
            return
        await state.clear()
        await state.set_data({"links": [], "media_files": [], "poster_file_id": None})

        await audit_service.log_audit_event(
            session=session,
            actor_telegram_id=admin.telegram_id,
            action="movie.add_started",
            success=True,
            details="Started Add Movie workflow",
        )
        await session.commit()

        await _prompt_category_step(message, state, session, admin)


# --- Cancellation & Go Back Handlers ---


@router.message(Command("cancel"), StateFilter(MovieAddStates))
@router.message(F.text.in_({"❌ CANCEL", "❌ Cancel"}), StateFilter(MovieAddStates))
async def cancel_add_movie(message: Message, state: FSMContext) -> None:
    """Cancel Add Movie workflow at any stage and return to admin dashboard."""
    cancel_pending_upload_summary(message)
    await state.clear()
    async with get_session() as session:
        admin = await guard_admin(
            message, session, required_permission=AdminPermission.MOVIES_MANAGE
        )
        if admin is None:
            return

        await audit_service.log_audit_event(
            session=session,
            actor_telegram_id=admin.telegram_id,
            action="movie.add_cancelled",
            success=True,
            details="Cancelled Add Movie workflow",
        )
        await session.commit()

        await message.answer(
            "❌ <b>Add Movie Cancelled</b>\n\n"
            "The workflow has been cancelled. Returning to the admin dashboard:",
            reply_markup=get_admin_dashboard_keyboard(role=admin.role),
        )


@router.message(
    MovieAddStates.waiting_for_year,
    F.text.in_({"⬅️ Go Back", "🔙 BACK"}),
)
async def back_from_year_to_category(message: Message, state: FSMContext) -> None:
    """Go back from Year step to Category step, preserving entered data."""
    async with get_session() as session:
        admin = await guard_admin(
            message, session, required_permission=AdminPermission.MOVIES_MANAGE
        )
        if admin is None:
            return
        await _prompt_category_step(message, state, session, admin)


@router.message(
    MovieAddStates.waiting_for_title,
    F.text.in_({"⬅️ Go Back", "🔙 BACK"}),
)
async def back_from_title_to_year(message: Message, state: FSMContext) -> None:
    """Go back from Movie Name step to Year step, preserving entered data."""
    async with get_session() as session:
        admin = await guard_admin(
            message, session, required_permission=AdminPermission.MOVIES_MANAGE
        )
        if admin is None:
            return
        await _prompt_year_step(message, state)


@router.message(
    MovieAddStates.waiting_for_files,
    F.text.in_({"⬅️ Go Back", "🔙 BACK"}),
)
async def back_from_files_to_title(message: Message, state: FSMContext) -> None:
    """Go back from Upload step to Movie Name step, preserving data and uploaded files."""
    cancel_pending_upload_summary(message)
    async with get_session() as session:
        admin = await guard_admin(
            message, session, required_permission=AdminPermission.MOVIES_MANAGE
        )
        if admin is None:
            return
        await _prompt_title_step(message, state)


# --- Step 1: Category Selection ---


@router.message(MovieAddStates.waiting_for_category, F.text)
async def process_movie_category(message: Message, state: FSMContext) -> None:
    """Handle category selection from Reply Keyboard buttons."""
    async with get_session() as session:
        admin = await guard_admin(
            message, session, required_permission=AdminPermission.MOVIES_MANAGE
        )
        if admin is None:
            return

        text = (message.text or "").strip()
        data = await state.get_data()
        displayed_categories = data.get("displayed_categories") or {}
        cat_id = displayed_categories.get(text)

        if cat_id is None:
            categories = await catalogue_service.get_active_categories(session)
            await message.answer(
                "⚠️ Please select a category from the menu buttons below:",
                reply_markup=get_movie_category_keyboard(categories),
            )
            return

        category = await session.get(Category, cat_id)
        if category is None or not category.is_active:
            categories = await catalogue_service.get_active_categories(session)
            _, new_map = build_admin_category_button_map(categories)
            await state.update_data(displayed_categories=new_map)
            await message.answer(
                "⚠️ Selected category does not exist or is inactive. Please choose another:",
                reply_markup=get_movie_category_keyboard(categories),
            )
            return

        await state.update_data(category_id=category.id, category_name=category.name)
        await _prompt_year_step(message, state)


# --- Step 2: Release Year ---


@router.message(MovieAddStates.waiting_for_year, F.text)
async def process_movie_year(message: Message, state: FSMContext) -> None:
    """Validate and store release year from button or typed 4-digit year."""
    async with get_session() as session:
        admin = await guard_admin(
            message, session, required_permission=AdminPermission.MOVIES_MANAGE
        )
        if admin is None:
            return

        raw_year = (message.text or "").strip()
        if raw_year.startswith("📅 "):
            raw_year = raw_year[2:].strip()

        if not (raw_year.isascii() and raw_year.isdigit()):
            await message.answer(
                "⚠️ Invalid release year. Please tap a year button or enter a valid 4-digit year (e.g. 2026):",
                reply_markup=get_movie_year_keyboard(),
            )
            return

        year = int(raw_year)
        if not is_valid_release_year(year):
            await message.answer(
                "⚠️ Release year out of range. Year must be between 1900 and 2100 (e.g. 2026):",
                reply_markup=get_movie_year_keyboard(),
            )
            return

        await state.update_data(release_year=year)
        await _prompt_title_step(message, state)


# --- Step 3: Movie Name ---


@router.message(MovieAddStates.waiting_for_title, F.text)
async def process_movie_title(message: Message, state: FSMContext) -> None:
    """Validate and store movie title, then enter Upload screen."""
    async with get_session() as session:
        admin = await guard_admin(
            message, session, required_permission=AdminPermission.MOVIES_MANAGE
        )
        if admin is None:
            return

        raw_title = (message.text or "").strip()
        if not raw_title:
            await message.answer(
                "⚠️ Movie name cannot be empty. Please enter a valid movie name:",
                reply_markup=get_movie_title_keyboard(),
            )
            return

        if raw_title in _RESERVED_NAV_BUTTONS or raw_title.startswith("/"):
            await message.answer(
                "⚠️ That is a menu button or command, not a movie name. Please enter the movie name (or tap <b>❌ CANCEL</b>):",
                reply_markup=get_movie_title_keyboard(),
            )
            return

        if len(raw_title) > 256:
            await message.answer(
                "⚠️ Movie name cannot exceed 256 characters. Please enter a shorter title:",
                reply_markup=get_movie_title_keyboard(),
            )
            return

        await state.update_data(title=raw_title)
        await _prompt_movie_files_step(message, state)


# --- Step 4: Upload Movie Files & Optional Photo Poster ---


@router.message(
    MovieAddStates.waiting_for_files,
    F.text.in_({"✅ DONE", "✅ DONE UPLOADING", "✅ Done Uploading Files", "⏭ Skip Files"}),
)
async def done_movie_files(message: Message, state: FSMContext) -> None:
    """Validate >=1 uploaded file and save immediately via movie_admin_service.create_movie."""
    async with get_session() as session:
        admin = await guard_admin(
            message, session, required_permission=AdminPermission.MOVIES_MANAGE
        )
        if admin is None:
            return

        lock = _get_upload_lock(message)
        async with lock:
            cancel_pending_upload_summary(message)
            current_state = await state.get_state()
            if current_state != MovieAddStates.waiting_for_files.state:
                await message.answer("This action has already completed or expired.")
                return

            data = await state.get_data()
            media_files = list(data.get("media_files", []))
            if not media_files:
                await message.answer(
                    "⚠️ Please upload at least one <b>video</b> or <b>document</b> before tapping <b>✅ DONE</b>.",
                    reply_markup=get_movie_files_menu_keyboard(0),
                )
                return

            # Clear state before persisting to prevent duplicate saves on double-DONE taps.
            snapshot = dict(data)
            await state.clear()

            try:
                success, msg, movie = await movie_admin_service.create_movie(
                    session=session,
                    actor_telegram_id=admin.telegram_id,
                    data=snapshot,
                )
            except Exception as exc:
                logger.exception("Unexpected error saving movie: %s", exc)
                success, msg, movie = False, str(exc), None

            if not success or movie is None:
                # Restore FSM state & entered data so admin can retry without re-uploading.
                await state.set_state(MovieAddStates.waiting_for_files)
                await state.set_data(snapshot)
                await message.answer(
                    f"❌ <b>Failed to Save Movie</b>\n\n"
                    f"Error: {html.escape(msg)}\n\n"
                    "Your uploaded files and details are preserved. Tap <b>✅ DONE</b> to retry:",
                    reply_markup=get_movie_files_menu_keyboard(len(media_files)),
                )
                return

            category_name = html.escape(str(snapshot.get("category_name") or "N/A"))
            poster_label = "Yes" if snapshot.get("poster_file_id") else "No"
            success_text = (
                "🎉 <b>Movie Successfully Added!</b>\n\n"
                f"📁 <b>Category:</b> {category_name}\n"
                f"📅 <b>Year:</b> {html.escape(str(movie.release_year or 'N/A'))}\n"
                f"🎬 <b>Movie Name:</b> {html.escape(movie.title)}\n"
                f"📦 <b>Files:</b> {len(media_files)}\n"
                f"🖼️ <b>Poster:</b> {poster_label}\n"
                f"🆔 <b>Database ID:</b> <code>{html.escape(str(movie.id))}</code>"
            )
            await message.answer(
                success_text,
                reply_markup=get_movie_created_keyboard(movie.id),
            )


@router.message(
    MovieAddStates.waiting_for_files,
    F.text.in_({"🗑 Remove Last File", "🗑 REMOVE LAST FILE"}),
)
async def remove_last_movie_file(message: Message, state: FSMContext) -> None:
    """Remove the most recently uploaded movie file from FSM (poster untouched)."""
    async with get_session() as session:
        admin = await guard_admin(
            message, session, required_permission=AdminPermission.MOVIES_MANAGE
        )
        if admin is None:
            return

        lock = _get_upload_lock(message)
        async with lock:
            cancel_pending_upload_summary(message)
            data = await state.get_data()
            media_files = list(data.get("media_files", []))
            if media_files:
                removed = media_files.pop()
                await state.update_data(media_files=media_files)
                lbl = html.escape(str(removed.get("label") or removed.get("file_name") or "file"))
                await _prompt_movie_files_step(
                    message, state, prefix=f"🗑️ Removed <b>{lbl}</b>.\n\n"
                )
            else:
                await _prompt_movie_files_step(message, state)


@router.message(MovieAddStates.waiting_for_files, F.photo)
async def process_movie_poster_in_upload(message: Message, state: FSMContext) -> None:
    """Accept a photo during upload as the movie poster (last photo wins, debounced summary)."""
    async with get_session() as session:
        admin = await guard_admin(
            message, session, required_permission=AdminPermission.MOVIES_MANAGE
        )
        if admin is None:
            return

        if not message.photo:
            return

        key = _user_key(message)
        _cancel_timer_only(key)
        lock = _get_upload_lock(message)
        async with lock:
            _cancel_timer_only(key)
            session_token = await _ensure_upload_session_token(state)
            photo = message.photo[-1]
            await state.update_data(poster_file_id=photo.file_id)
            batch = _get_or_create_batch(key, session_token)
            batch.poster_updated = True
            _schedule_upload_summary(key, session_token, message, state)


@router.message(MovieAddStates.waiting_for_files, F.video | F.document)
async def process_movie_file_upload(message: Message, state: FSMContext) -> None:
    """Accept a Telegram video or document, save immediately, and send ONE debounced summary."""
    async with get_session() as session:
        admin = await guard_admin(
            message, session, required_permission=AdminPermission.MOVIES_MANAGE
        )
        if admin is None:
            return

        if message.video:
            media_type = "video"
            file_id = message.video.file_id
            file_unique_id = message.video.file_unique_id
            orig_name = (message.video.file_name or "").strip()
            file_name = orig_name or None
            file_size = message.video.file_size
        elif message.document:
            if _is_image_document(message.document):
                data = await state.get_data()
                media_files = list(data.get("media_files", []))
                await message.answer(
                    "⚠️ That image was sent as a document. Please resend it as a <b>photo</b> to set it as the poster:",
                    reply_markup=get_movie_files_menu_keyboard(len(media_files)),
                )
                return
            media_type = "document"
            file_id = message.document.file_id
            file_unique_id = message.document.file_unique_id
            orig_name = (message.document.file_name or "").strip()
            file_name = orig_name or None
            file_size = message.document.file_size
        else:
            data = await state.get_data()
            media_files = list(data.get("media_files", []))
            await message.answer(
                "⚠️ Unsupported file. Please send a Telegram video or document:",
                reply_markup=get_movie_files_menu_keyboard(len(media_files)),
            )
            return

        key = _user_key(message)
        _cancel_timer_only(key)
        lock = _get_upload_lock(message)
        async with lock:
            _cancel_timer_only(key)
            session_token = await _ensure_upload_session_token(state)
            batch = _get_or_create_batch(key, session_token)
            data = await state.get_data()
            media_files = list(data.get("media_files", []))

            # Duplicate protection for Telegram retries or identical file_unique_id
            is_dup_msg = any(
                m.get("source_message_id") == message.message_id for m in media_files
            )
            is_dup_file = bool(
                file_unique_id
                and any(m.get("telegram_file_unique_id") == file_unique_id for m in media_files)
            )
            if is_dup_msg or is_dup_file:
                logger.info(
                    "Duplicate private-chat movie file upload skipped: user_id=%s msg_id=%s file_unique_id=%s",
                    message.from_user.id if message.from_user else None,
                    message.message_id,
                    file_unique_id,
                )
                batch.skipped_duplicates += 1
                _schedule_upload_summary(key, session_token, message, state)
                return

            if len(media_files) >= MAX_FILES_PER_MOVIE:
                batch.over_limit_count += 1
                _schedule_upload_summary(key, session_token, message, state)
                return

            next_index = len(media_files) + 1
            raw_caption = (message.caption or "").strip()
            if file_name:
                auto_label = file_name[:128]
            elif raw_caption:
                auto_label = raw_caption[:128]
            else:
                auto_label = f"File {next_index}"

            storage_channel_id: int | None = None
            storage_message_id: int | None = None
            storage_copy_failed = False
            try:
                configured_channel = get_settings().STORAGE_CHANNEL_ID
            except Exception:
                configured_channel = 0

            if configured_channel and getattr(message, "bot", None) and getattr(message, "chat", None):
                try:
                    copied = await message.bot.copy_message(
                        chat_id=configured_channel,
                        from_chat_id=message.chat.id,
                        message_id=message.message_id,
                    )
                    storage_channel_id = configured_channel
                    storage_message_id = copied.message_id
                except Exception as exc:
                    storage_copy_failed = True
                    logger.warning(
                        "Failed to copy uploaded file '%s' (%s) to storage channel %s: %s",
                        auto_label,
                        media_type,
                        configured_channel,
                        exc,
                    )

            media_files.append({
                "media_type": media_type,
                "telegram_file_id": file_id,
                "telegram_file_unique_id": file_unique_id,
                "storage_channel_id": storage_channel_id,
                "storage_message_id": storage_message_id,
                "source_message_id": message.message_id,
                "caption": message.caption,
                "file_name": file_name or auto_label,
                "file_size": file_size,
                "label": auto_label,
            })
            await state.update_data(media_files=media_files)

            batch.added_labels.append(auto_label)
            if storage_copy_failed:
                batch.storage_failures += 1
            _schedule_upload_summary(key, session_token, message, state)


@router.message(MovieAddStates.waiting_for_files)
async def process_invalid_movie_file(message: Message, state: FSMContext) -> None:
    """Reject non-media messages during Upload step."""
    data = await state.get_data()
    media_files = list(data.get("media_files", []))
    await message.answer(
        "⚠️ Please send a Telegram <b>video</b>, <b>document</b>, or <b>photo</b> (poster), or tap <b>✅ DONE</b>:",
        reply_markup=get_movie_files_menu_keyboard(len(media_files)),
    )
