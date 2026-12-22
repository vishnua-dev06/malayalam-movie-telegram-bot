"""Main menu and category entry handlers — persistent ReplyKeyboard."""

from __future__ import annotations

import html
from pathlib import Path

from aiogram import F, Router
from aiogram.filters import Command, CommandStart, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, FSInputFile, Message

from app.core.logging import get_logger
from app.database import connection as db_connection
from app.database.connection import get_session
from app.handlers.subscription import send_fsub_prompt
from app.keyboards.main_menu import (
    CB_START_DUBBED,
    CB_START_HOW_TO_DOWNLOAD,
    CB_START_LATEST,
    CB_START_REQUEST,
    get_main_menu_keyboard,
    get_start_inline_keyboard,
)
from app.keyboards.navigation import (
    BTN_BACK,
    BTN_CANCEL,
    BTN_GO_BACK,
    BTN_HOW_TO_DOWNLOAD,
    BTN_MAIN_MENU,
    BTN_MALAYALAM_DUBBED,
    BTN_MALAYALAM_LATEST,
    BTN_MOVIE_REQUEST,
    get_go_back_keyboard,
)
from app.services import admin_service, catalogue_service, subscription_service, user_service
from app.states.catalogue import CatalogueStates, NavigationContext

logger = get_logger(__name__)
router = Router(name="menu")

START_BANNER_PATH = Path(__file__).resolve().parent.parent / "assets" / "start_banner.jpg"
_start_banner_file_ids: dict[int, str] = {}

DOWNLOAD_TUTORIAL_TEXT = (
    "<blockquote>"
    "📥 <b>How to Download</b>\n\n"
    "<b>English:</b>\n"
    "Tap the movie file and use Telegram's download button to save it to your device.\n\n"
    "<b>മലയാളം:</b>\n"
    "സിനിമ ഫയലിൽ ടാപ്പ് ചെയ്ത് Telegram-ലെ Download ബട്ടൺ അമർത്തി നിങ്ങളുടെ ഫോണിലേക്ക് ഡൗൺലോഡ് ചെയ്യാം."
    "</blockquote>"
)


async def _is_user_admin(user_id: int | None, bot: object | None = None) -> bool:
    if getattr(bot, "_public_clone", False):
        return False
    if not user_id:
        return False
    cached = admin_service.get_cached_menu_admin_presence(user_id)
    if cached is not None:
        return cached
    try:
        async with get_session() as session:
            return await admin_service.is_admin_for_menu(session, user_id)
    except Exception:
        return False


async def return_to_main_menu(
    message: Message,
    state: FSMContext,
    text: str = "🏠 <b>Main Menu</b>\n\nChoose an option below:",
) -> None:
    """Reset catalogue navigation state and display the Main Menu Reply Keyboard."""
    await state.clear()
    await state.update_data(NavigationContext().to_dict())
    await state.set_state(CatalogueStates.MAIN_MENU)

    is_adm = await _is_user_admin(
        message.from_user.id if message.from_user else None,
        getattr(message, "bot", None),
    )
    await message.answer(
        text,
        reply_markup=get_main_menu_keyboard(is_admin=is_adm),
    )


def build_start_welcome_text(first_name: str | None) -> str:
    """Build the personalized /start welcome card text."""
    name = html.escape(first_name.strip()) if first_name and first_name.strip() else "there"
    return (
        f"👋 <b>Hello, {name}!</b>\n"
        "Welcome to <b>Malayalam Movie Catalogue Bot</b> 🎬\n\n"
        "<blockquote>"
        "✨ <b>What you can do here:</b>\n"
        "• 🎬 Browse <b>Malayalam Latest Movies</b> by year\n"
        "• 🌍 Explore <b>Malayalam Dubbed Movies</b>\n"
        "• 📩 Submit a <b>Movie Request</b> if a title is missing\n"
        "• 📥 View the <b>How to Download</b> guide"
        "</blockquote>\n\n"
        "Tap a quick button below to get started:"
    )


async def _send_start_welcome(message: Message) -> None:
    """Send the /start welcome banner image with inline buttons, falling back to text."""
    welcome_text = build_start_welcome_text(
        message.from_user.first_name if message.from_user else None
    )
    markup = get_start_inline_keyboard()
    bot = getattr(message, "bot", None)
    bot_id = getattr(bot, "id", None) if bot is not None else None
    cached_file_id = _start_banner_file_ids.get(bot_id) if isinstance(bot_id, int) else None

    if cached_file_id:
        try:
            await message.answer_photo(
                photo=cached_file_id,
                caption=welcome_text,
                reply_markup=markup,
            )
            return
        except Exception as exc:
            logger.warning("Cached /start banner file_id failed, re-uploading: %s", exc)
            _start_banner_file_ids.pop(bot_id, None)

    if START_BANNER_PATH.is_file():
        try:
            sent = await message.answer_photo(
                photo=FSInputFile(START_BANNER_PATH),
                caption=welcome_text,
                reply_markup=markup,
            )
            photos = getattr(sent, "photo", None)
            if isinstance(bot_id, int) and photos:
                _start_banner_file_ids[bot_id] = photos[-1].file_id
            return
        except Exception as exc:
            logger.warning("Failed sending /start banner image, falling back to text: %s", exc)

    await message.answer(
        welcome_text,
        reply_markup=markup,
    )


@router.message(CommandStart())
async def cmd_start(message: Message, state: FSMContext) -> None:
    if message.from_user is None:
        return
    is_adm = await _is_user_admin(message.from_user.id, getattr(message, "bot", None))

    await state.clear()
    await state.update_data(NavigationContext().to_dict())
    await state.set_state(CatalogueStates.MAIN_MENU)

    await _send_start_welcome(message)
    await message.answer(
        "🏠 <b>Main Menu</b>\nUse the keyboard below anytime to navigate.",
        reply_markup=get_main_menu_keyboard(is_admin=is_adm),
    )
    writer = getattr(getattr(message, "bot", None), "_user_activity_writer", None)
    if writer is not None:
        writer.enqueue(message.from_user)
    else:
        # Keeps isolated handler use functional; production always attaches the
        # bounded writer during startup. The response has already been sent.
        try:
            await user_service.upsert_user(message.from_user)
        except Exception:
            logger.exception("Could not persist user activity after /start")
    logger.info("Handled /start from telegram_id=%s", message.from_user.id)


@router.message(Command("menu"))
async def cmd_menu(message: Message, state: FSMContext) -> None:
    """Show main menu (ReplyKeyboard)."""
    if message.from_user is None:
        return
    await return_to_main_menu(message, state, text="🏠 <b>Main Menu</b>")


async def _open_category_years(
    message: Message,
    state: FSMContext,
    *,
    slug: str,
    fallback_name: str,
) -> None:
    """Resolve category by slug and open Year Selection directly."""
    try:
        async with get_session() as session:
            category = await catalogue_service.get_category_by_slug(session, slug)
    except Exception as exc:
        logger.error("Failed loading category slug=%s: %s", slug, exc, exc_info=True)
        await return_to_main_menu(
            message,
            state,
            text="⚠️ Unable to load movies right now. Please try again later.",
        )
        return

    if category is None:
        await return_to_main_menu(
            message,
            state,
            text=f"📭 <b>{fallback_name}</b> is currently unavailable.",
        )
        return

    nav = NavigationContext(
        current_state="browsing_year",
        category_slug=category.slug,
        category_id=category.id,
        category_name=category.name,
        page=1,
    )

    from app.handlers.years import show_years

    await show_years(message, state, page=1, nav=nav)


@router.message(
    F.text == BTN_MALAYALAM_LATEST,
    StateFilter(
        None,
        CatalogueStates.MAIN_MENU,
        CatalogueStates.HOW_TO_DOWNLOAD,
        CatalogueStates.BROWSING_YEAR,
        CatalogueStates.BROWSING_MOVIES,
    ),
)
async def menu_malayalam_latest(message: Message, state: FSMContext) -> None:
    await _open_category_years(
        message,
        state,
        slug="malayalam-movies",
        fallback_name="Malayalam Latest Movies",
    )


@router.message(
    F.text == BTN_MALAYALAM_DUBBED,
    StateFilter(
        None,
        CatalogueStates.MAIN_MENU,
        CatalogueStates.HOW_TO_DOWNLOAD,
        CatalogueStates.BROWSING_YEAR,
        CatalogueStates.BROWSING_MOVIES,
    ),
)
async def menu_malayalam_dubbed(message: Message, state: FSMContext) -> None:
    await _open_category_years(
        message,
        state,
        slug="malayalam-dubbed",
        fallback_name="Malayalam Dubbed Movies",
    )


@router.message(
    F.text == BTN_MOVIE_REQUEST,
    StateFilter(
        None,
        CatalogueStates.MAIN_MENU,
        CatalogueStates.HOW_TO_DOWNLOAD,
        CatalogueStates.BROWSING_YEAR,
        CatalogueStates.BROWSING_MOVIES,
    ),
)
async def menu_movie_request(message: Message, state: FSMContext) -> None:
    from app.handlers.movie_request import start_movie_request

    await start_movie_request(message, state)


@router.message(
    F.text == BTN_HOW_TO_DOWNLOAD,
    StateFilter(
        None,
        CatalogueStates.MAIN_MENU,
        CatalogueStates.HOW_TO_DOWNLOAD,
        CatalogueStates.BROWSING_YEAR,
        CatalogueStates.BROWSING_MOVIES,
    ),
)
async def menu_how_to_download(message: Message, state: FSMContext) -> None:
    await state.set_state(CatalogueStates.HOW_TO_DOWNLOAD)
    await message.answer(
        DOWNLOAD_TUTORIAL_TEXT,
        reply_markup=get_main_menu_keyboard(
            is_admin=await _is_user_admin(
                message.from_user.id if message.from_user else None,
                getattr(message, "bot", None),
            )
        ),
    )


@router.message(
    StateFilter(CatalogueStates.HOW_TO_DOWNLOAD),
    F.text.in_({BTN_GO_BACK, BTN_BACK, BTN_MAIN_MENU, BTN_CANCEL}),
)
async def handle_how_to_download_back(message: Message, state: FSMContext) -> None:
    await return_to_main_menu(message, state)


@router.message(StateFilter(CatalogueStates.HOW_TO_DOWNLOAD), F.text)
async def handle_how_to_download_invalid(message: Message, state: FSMContext) -> None:
    await message.answer(
        "Tap <b>⬅️ Go Back</b> or <b>🏠 Main Menu</b> to return to the Main Menu.",
        reply_markup=get_go_back_keyboard(),
    )


@router.message(
    F.text.in_({BTN_CANCEL, BTN_BACK, BTN_GO_BACK, BTN_MAIN_MENU}),
    StateFilter(None, CatalogueStates.MAIN_MENU),
)
async def menu_idle_back_or_cancel(message: Message, state: FSMContext) -> None:
    """Handle Go Back / Cancel when user is already at the Main Menu."""
    await return_to_main_menu(
        message,
        state,
        text="🏠 You are at the Main Menu. Choose an option below:",
    )


@router.message(StateFilter(None, CatalogueStates.MAIN_MENU), F.text)
async def menu_unrecognized_input(message: Message, state: FSMContext) -> None:
    """Guide users back to menu browsing; free-text movie search is disabled."""
    text = (message.text or "").strip()
    if not text or text.startswith("/"):
        return
    if text.startswith("📅 "):
        prompt = "That menu expired, please choose a category again."
    elif text.startswith("🎬 ") and text not in {BTN_MALAYALAM_LATEST, BTN_MALAYALAM_DUBBED}:
        prompt = "⚠️ That menu button expired. Please select a category below to browse again."
    else:
        prompt = "Please use the menu buttons to browse movies. Typing a movie title is not supported."
    await message.answer(
        prompt,
        reply_markup=get_main_menu_keyboard(
            is_admin=await _is_user_admin(
                message.from_user.id if message.from_user else None,
                getattr(message, "bot", None),
            )
        ),
    )


async def _verify_callback_fsub(
    callback: CallbackQuery,
    message: Message,
    state: FSMContext,
    *,
    action_text: str,
) -> bool:
    """Enforce Force Subscribe for protected /start inline buttons."""
    if getattr(message.chat, "type", "private") != "private":
        return True
    if get_session is db_connection.get_session and db_connection._database is None:
        return True

    bot = callback.bot or getattr(message, "bot", None)
    try:
        async with get_session() as session:
            channels, result = await subscription_service.verify_user_access(
                session, bot, callback.from_user.id
            )
    except Exception:
        logger.exception("FSub verification failed for %s", callback.from_user.id)
        await message.answer("⚠️ Subscription verification is temporarily unavailable. Please try again shortly.")
        return False

    if result.is_subscribed:
        return True

    saved_state = await state.get_state()
    saved_data = await state.get_data()
    user_message = (
        message.model_copy(update={"from_user": callback.from_user})
        if hasattr(message, "model_copy")
        else message
    )
    await send_fsub_prompt(
        user_message,
        channels,
        missing_channels=result.missing_channels,
        original_text=action_text,
        original_state=saved_state,
        original_state_data=saved_data,
    )
    return False


@router.callback_query(F.data.startswith("start:"))
async def handle_start_inline_action(callback: CallbackQuery, state: FSMContext) -> None:
    """Route quick-action inline buttons from the /start welcome message."""
    await callback.answer()
    message = callback.message
    if not isinstance(message, Message) or callback.from_user is None:
        return

    action = callback.data or ""
    if action == CB_START_HOW_TO_DOWNLOAD:
        await state.set_state(CatalogueStates.HOW_TO_DOWNLOAD)
        is_adm = await _is_user_admin(callback.from_user.id, callback.bot or getattr(message, "bot", None))
        await message.answer(
            DOWNLOAD_TUTORIAL_TEXT,
            reply_markup=get_main_menu_keyboard(is_admin=is_adm),
        )
        return

    action_map = {
        CB_START_LATEST: BTN_MALAYALAM_LATEST,
        CB_START_DUBBED: BTN_MALAYALAM_DUBBED,
        CB_START_REQUEST: BTN_MOVIE_REQUEST,
    }
    action_text = action_map.get(action)
    if action_text is None:
        return

    if not await _verify_callback_fsub(callback, message, state, action_text=action_text):
        return

    user_message = (
        message.model_copy(update={"from_user": callback.from_user})
        if hasattr(message, "model_copy")
        else message
    )
    if action == CB_START_LATEST:
        await _open_category_years(
            user_message,
            state,
            slug="malayalam-movies",
            fallback_name="Malayalam Latest Movies",
        )
    elif action == CB_START_DUBBED:
        await _open_category_years(
            user_message,
            state,
            slug="malayalam-dubbed",
            fallback_name="Malayalam Dubbed Movies",
        )
    elif action == CB_START_REQUEST:
        from app.handlers.movie_request import start_movie_request

        await start_movie_request(user_message, state)
