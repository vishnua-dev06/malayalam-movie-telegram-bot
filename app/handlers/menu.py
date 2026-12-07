"""Main menu and category entry handlers — persistent ReplyKeyboard."""

from __future__ import annotations

from aiogram import F, Router
from aiogram.filters import Command, CommandStart, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.types import Message

from app.core.logging import get_logger
from app.database.connection import get_session
from app.keyboards.main_menu import get_main_menu_keyboard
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
from app.services import admin_service, catalogue_service, user_service
from app.states.catalogue import CatalogueStates, NavigationContext

logger = get_logger(__name__)
router = Router(name="menu")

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


@router.message(CommandStart())
async def cmd_start(message: Message, state: FSMContext) -> None:
    if message.from_user is None:
        return
    is_adm = await _is_user_admin(message.from_user.id, getattr(message, "bot", None))

    await state.clear()
    await state.update_data(NavigationContext().to_dict())
    await state.set_state(CatalogueStates.MAIN_MENU)

    await message.answer(
        "👋 <b>Malayalam Movie Catalogue Bot</b>\n\n"
        "Welcome! Browse Malayalam Latest Movies, Malayalam Dubbed Movies, or request a movie.\n"
        "Use the menu below to navigate.",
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
    StateFilter(None, CatalogueStates.MAIN_MENU, CatalogueStates.HOW_TO_DOWNLOAD),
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
    StateFilter(None, CatalogueStates.MAIN_MENU, CatalogueStates.HOW_TO_DOWNLOAD),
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
    StateFilter(None, CatalogueStates.MAIN_MENU, CatalogueStates.HOW_TO_DOWNLOAD),
)
async def menu_movie_request(message: Message, state: FSMContext) -> None:
    from app.handlers.movie_request import start_movie_request

    await start_movie_request(message, state)


@router.message(
    F.text == BTN_HOW_TO_DOWNLOAD,
    StateFilter(None, CatalogueStates.MAIN_MENU),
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
        "Tap <b>⬅️ Go Back</b> to return to the Main Menu.",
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
    if not (message.text or "").strip() or (message.text or "").startswith("/"):
        return
    await message.answer(
        "Please use the menu buttons to browse movies. Typing a movie title is not supported.",
        reply_markup=get_main_menu_keyboard(
            is_admin=await _is_user_admin(
                message.from_user.id if message.from_user else None,
                getattr(message, "bot", None),
            )
        ),
    )
