"""Movie list and direct media delivery handlers via Reply Keyboard."""

from __future__ import annotations

import asyncio  # noqa: F401 - tests patch app.handlers.movies.asyncio.sleep
import html

from aiogram import F, Router
from aiogram.filters import StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.types import Message

from app.core.logging import get_logger
from app.database.connection import get_session
from app.keyboards.movie_list import build_movie_button_map, get_movie_list_keyboard
from app.keyboards.navigation import (
    BTN_BACK,
    BTN_CANCEL,
    BTN_GO_BACK,
    BTN_MAIN_MENU,
    BTN_NEXT_PAGE,
    BTN_PREV_PAGE,
)
from app.services.catalogue_service import (
    get_catalogue_display_settings,
    get_movie_delivery_bundle,
    get_movies_by_category_and_year,
    search_movies,
)
from app.services import subscription_service
from app.services.media_service import (
    get_delivery_end_caption,
    send_media_item,
    send_movie_media,
)
from app.states.catalogue import CatalogueStates, NavigationContext

logger = get_logger(__name__)
router = Router(name="movies")

MAX_REPLY_PAGE_SIZE = 10
TELEGRAM_CAPTION_LIMIT = 1024
MAX_SEARCH_QUERY_LENGTH = 150


def safe_plain_text(value: str | None, max_length: int) -> str:
    """Truncate raw plain-text captions cleanly without HTML escaping."""
    if max_length <= 0:
        return ""
    raw = (value or "").strip()
    if not raw or len(raw) <= max_length:
        return raw
    if max_length <= 3:
        return raw[:max_length]
    return raw[: max_length - 3] + "..."


def safe_html_text(value: str | None, max_rendered_length: int) -> str:
    """Truncate raw text BEFORE HTML-escaping so entities/tags are never split."""
    if max_rendered_length <= 0:
        return ""
    raw = (value or "").strip()
    if not raw:
        return ""
    escaped = html.escape(raw)
    if len(escaped) <= max_rendered_length:
        return escaped

    if max_rendered_length <= 3:
        lo, hi = 0, min(len(raw), max_rendered_length)
        best = ""
        while lo <= hi:
            mid = (lo + hi) // 2
            cand = html.escape(raw[:mid])
            if len(cand) <= max_rendered_length:
                best = cand
                lo = mid + 1
            else:
                hi = mid - 1
        return best

    lo, hi = 0, len(raw)
    best = "..."
    while lo <= hi:
        mid = (lo + hi) // 2
        cand = html.escape(raw[:mid] + "...")
        if len(cand) <= max_rendered_length:
            best = cand
            lo = mid + 1
        else:
            hi = mid - 1
    return best


async def show_movies(
    message: Message,
    state: FSMContext,
    page: int = 1,
    nav: NavigationContext | None = None,
) -> None:
    """Show paginated movie list for category and year using Reply Keyboard."""
    if nav is None:
        data = await state.get_data()
        nav = NavigationContext.from_dict(data)

    if nav.category_slug == "search" and nav.search_query:
        await show_search_results(message, state, nav.search_query, page=page)
        return

    if not nav.category_id or not nav.year:
        from app.handlers.menu import return_to_main_menu

        await return_to_main_menu(
            message, state, text="⚠️ Invalid navigation state. Returning to Main Menu:"
        )
        return

    try:
        async with get_session() as session:
            cfg_page_size, movies_per_row = await get_catalogue_display_settings(session)
            page_size = min(cfg_page_size, MAX_REPLY_PAGE_SIZE)
            pagination = await get_movies_by_category_and_year(
                session, nav.category_id, nav.year, page, page_size
            )
    except Exception as exc:
        logger.error(
            "Failed loading movies for category_id=%s year=%s: %s",
            nav.category_id,
            nav.year,
            exc,
            exc_info=True,
        )
        await message.answer(
            "⚠️ Unable to load movies right now. Tap ⬅️ Go Back to return to years.",
        )
        return

    category_display = html.escape(
        nav.category_name or (nav.category_slug or "Movies").replace("-", " ").title()
    )

    if not pagination.items:
        await state.update_data(
            NavigationContext(
                current_state="browsing_movies",
                category_slug=nav.category_slug,
                category_id=nav.category_id,
                category_name=nav.category_name,
                year=nav.year,
                page=1,
                displayed_movies={},
            ).to_dict()
        )
        await state.set_state(CatalogueStates.BROWSING_MOVIES)
        await message.answer(
            f"📭 No movies found for <b>{category_display} — {nav.year}</b>.",
            reply_markup=get_movie_list_keyboard(
                pagination, nav.category_slug or "", nav.year, movies_per_row
            ),
        )
        return

    pairs, displayed_movies = build_movie_button_map(pagination.items)

    await state.update_data(
        NavigationContext(
            current_state="browsing_movies",
            category_slug=nav.category_slug,
            category_id=nav.category_id,
            category_name=nav.category_name,
            year=nav.year,
            page=pagination.page,
            displayed_movies=displayed_movies,
        ).to_dict()
    )
    await state.set_state(CatalogueStates.BROWSING_MOVIES)

    header = f"🎬 <b>{category_display} — {nav.year}</b>"
    if pagination.total_pages > 1:
        header += f"\n\nPage {pagination.page}/{pagination.total_pages} — {pagination.total_count} movies"

    await message.answer(
        header,
        reply_markup=get_movie_list_keyboard(
            pagination, nav.category_slug or "", nav.year, movies_per_row, pairs=pairs
        ),
    )


async def show_search_results(
    message: Message, state: FSMContext, query: str, page: int = 1
) -> None:
    """Search the catalogue and retain enough context for selection and paging."""
    query = " ".join((query or "").split())
    if not query or len(query) > MAX_SEARCH_QUERY_LENGTH:
        await message.answer("Please enter a movie title up to 150 characters long.")
        return

    page = max(1, page)
    try:
        async with get_session() as session:
            if not await subscription_service.get_auto_filter_enabled(session):
                await message.answer("🔎 Text movie search is currently disabled.")
                return
            page_size, movies_per_row = await get_catalogue_display_settings(session)
            page_size = min(max(1, page_size), MAX_REPLY_PAGE_SIZE)
            pagination = await search_movies(session, query, page=page, page_size=page_size)
    except Exception as exc:
        logger.error("Movie search failed for query=%r: %s", query, exc, exc_info=True)
        await message.answer("⚠️ Unable to search movies right now. Please try again later.")
        return

    if not pagination.items:
        await state.update_data(
            NavigationContext(
                current_state="browsing_movies", category_slug="search", category_id=0,
                category_name="Search Results", page=1, displayed_movies={}, search_query=query,
            ).to_dict()
        )
        await state.set_state(CatalogueStates.BROWSING_MOVIES)
        await message.answer(
            f"🔍 No movies found matching <b>{html.escape(query)}</b>.",
            reply_markup=get_movie_list_keyboard(pagination, "search", 0, movies_per_row),
        )
        return

    pairs, displayed_movies = build_movie_button_map(pagination.items)
    await state.update_data(
        NavigationContext(
            current_state="browsing_movies", category_slug="search", category_id=0,
            category_name="Search Results", page=pagination.page,
            displayed_movies=displayed_movies, search_query=query,
        ).to_dict()
    )
    await state.set_state(CatalogueStates.BROWSING_MOVIES)
    header = (
        f"🔍 <b>Search Results for:</b> {html.escape(query)}\n"
        f"Found <b>{pagination.total_count}</b> movie(s)."
    )
    if pagination.total_pages > 1:
        header += f"\nPage {pagination.page}/{pagination.total_pages}"
    await message.answer(
        header,
        reply_markup=get_movie_list_keyboard(
            pagination, "search", 0, movies_per_row, pairs=pairs
        ),
    )


async def deliver_movie_directly(
    message: Message,
    state: FSMContext,
    movie_id: int,
    source: str = "category",
    page: int = 1,
) -> bool:
    """Deliver a movie's poster and all uploaded files directly when selected.

    Uses a single short database session to fetch movie, poster, and media items,
    closes the session before calling Telegram APIs, and applies the central
    MEDIA_DELIVERY_CAPTION via media_service.
    """
    try:
        async with get_session() as session:
            movie, poster, media_items = await get_movie_delivery_bundle(session, movie_id)
    except Exception as exc:
        logger.error("Failed loading delivery bundle for movie_id=%s: %s", movie_id, exc, exc_info=True)
        await message.answer("⚠️ Unable to fetch this movie right now. Please try again.")
        return True

    if movie is None:
        return False

    msg_chat = getattr(message, "chat", None)
    msg_user = getattr(message, "from_user", None)
    msg_bot = getattr(message, "bot", None)
    chat_id = msg_chat.id if msg_chat else (msg_user.id if msg_user else 0)

    title_html = safe_html_text(movie.title, 200)
    year_suffix = f" ({movie.release_year})" if movie.release_year else ""

    # 1. Send movie poster first, if available (never blocks media files on failure)
    if poster:
        poster_caption = f"🎬 <b>{title_html}</b>{year_suffix}"
        try:
            if msg_bot:
                await msg_bot.send_photo(
                    chat_id=chat_id,
                    photo=poster,
                    caption=poster_caption,
                    parse_mode="HTML",
                )
            else:
                await message.answer_photo(
                    photo=poster,
                    caption=poster_caption,
                    parse_mode="HTML",
                )
        except Exception as exc:
            logger.warning("Failed to send poster for movie %s: %s", movie.id, exc)

    # 2. Send ALL uploaded media files sequentially (deduplicated, preserving sort_order)
    if media_items:
        seen_ids: set[int] = set()
        seen_unique_ids: set[str] = set()
        ordered_items = []
        for item in media_items:
            if item.id is not None and item.id in seen_ids:
                continue
            if item.telegram_file_unique_id and item.telegram_file_unique_id in seen_unique_ids:
                continue
            if item.id is not None:
                seen_ids.add(item.id)
            if item.telegram_file_unique_id:
                seen_unique_ids.add(item.telegram_file_unique_id)
            ordered_items.append(item)

        total_files = len(ordered_items)
        failed_count = 0
        for idx, item in enumerate(ordered_items):
            # No fixed pause between files: the Bot API session already spaces
            # requests and waits out Telegram flood control, so a pause here only
            # adds 0.25 s per file. Order is kept by awaiting each send in turn.
            orig_caption = (getattr(item, "caption", None) or "").strip()
            if orig_caption:
                base_caption = orig_caption
            else:
                base_caption = (
                    f"🎬 {movie.title} — File {idx + 1}/{total_files}"
                    if total_files > 1
                    else f"🎬 {movie.title}"
                )

            ok = await send_media_item(msg_bot, chat_id, item, caption=base_caption)
            if not ok:
                failed_count += 1
                logger.error(
                    "Direct delivery failed: movie_id=%s media_item_id=%s file_name=%s media_type=%s",
                    movie.id,
                    item.id,
                    item.file_name,
                    item.media_type,
                )

        if failed_count:
            await message.answer(
                f"⚠️ {failed_count} of {total_files} file(s) for <b>{title_html}</b> could not be delivered.",
                parse_mode="HTML",
            )
        else:
            await _send_delivery_end_caption(msg_bot, chat_id)
        return True

    # 3. Legacy single-file fallback if no MediaItem rows exist
    if movie.media_file_id:
        ok = await send_movie_media(msg_bot, chat_id, movie.id, caption=f"🎬 {movie.title}")
        if not ok:
            await message.answer(
                f"⚠️ Media for <b>{title_html}</b> is currently unavailable.",
                parse_mode="HTML",
            )
        else:
            await _send_delivery_end_caption(msg_bot, chat_id)
        return True

    # 4. No uploaded files exist
    await message.answer(
        "📭 No files are currently available for this movie.",
        parse_mode="HTML",
    )
    return True


async def _send_delivery_end_caption(bot, chat_id: int) -> None:
    """Send the configured plain-text end caption once after successful delivery."""
    end_caption = get_delivery_end_caption()
    if not end_caption or bot is None:
        return
    try:
        await bot.send_message(chat_id=chat_id, text=end_caption, parse_mode=None)
    except Exception as exc:
        logger.warning("Could not send post-delivery caption: %s", type(exc).__name__)


@router.message(
    StateFilter(CatalogueStates.BROWSING_MOVIES),
    F.text.in_({BTN_MAIN_MENU, BTN_CANCEL}),
)
async def handle_movies_main_menu(message: Message, state: FSMContext) -> None:
    """Return to Main Menu from Movie list."""
    from app.handlers.menu import return_to_main_menu

    await return_to_main_menu(message, state)


@router.message(
    StateFilter(CatalogueStates.BROWSING_MOVIES),
    F.text.in_({BTN_GO_BACK, BTN_BACK}),
)
async def handle_movies_back_to_years(message: Message, state: FSMContext) -> None:
    """Return to Year selection from Movie list (context-aware: Movie List -> Year Selection)."""
    nav = NavigationContext.from_dict(await state.get_data())
    if nav.category_slug == "search":
        from app.handlers.menu import return_to_main_menu

        await return_to_main_menu(message, state)
        return
    from app.handlers.years import show_years

    await show_years(message, state, page=1, nav=nav)


@router.message(
    StateFilter(CatalogueStates.BROWSING_MOVIES),
    F.text.in_({BTN_PREV_PAGE, BTN_NEXT_PAGE}),
)
async def handle_movies_pagination(message: Message, state: FSMContext) -> None:
    """Paginate category/year movie list via Reply Keyboard buttons."""
    data = await state.get_data()
    nav = NavigationContext.from_dict(data)
    target_page = max(1, nav.page - 1) if message.text == BTN_PREV_PAGE else nav.page + 1
    await show_movies(message, state, page=target_page)


@router.message(StateFilter(CatalogueStates.BROWSING_MOVIES), F.text)
async def handle_movie_selection(message: Message, state: FSMContext) -> None:
    """Validate selected movie button and immediately deliver poster + all files."""
    text = (message.text or "").strip()
    data = await state.get_data()
    nav = NavigationContext.from_dict(data)

    movie_id = nav.displayed_movies.get(text)
    if movie_id is None:
        if nav.category_slug == "search" and text and not text.startswith("/"):
            await show_search_results(message, state, text, page=1)
            return
        await message.answer("⚠️ Please select a movie from the buttons below, or tap ⬅️ Go Back.")
        await show_movies(message, state, page=nav.page)
        return

    ok = await deliver_movie_directly(message, state, movie_id, source="category", page=nav.page)
    if not ok:
        await message.answer("⚠️ This movie is no longer available.")
        await show_movies(message, state, page=nav.page)
