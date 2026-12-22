"""Navigation constants and shared ReplyKeyboardMarkup helpers."""

from __future__ import annotations

from aiogram.types import KeyboardButton, ReplyKeyboardMarkup

# ==============================================================================
# Canonical Button Constants
# ==============================================================================

# Main User Menu buttons
BTN_MALAYALAM_LATEST = "🎬 Malayalam Latest Movies"
BTN_MALAYALAM_DUBBED = "🌍 Malayalam Dubbed Movies"
BTN_MOVIE_REQUEST = "📩 Movie Request"
BTN_HOW_TO_DOWNLOAD = "📥 How to Download"

# Admin Dashboard Menu buttons
BTN_ADD_MOVIE = "🎬 Add Movie"
BTN_EDIT_MOVIE = "✏️ Edit Movie"
BTN_DELETE_MOVIE = "🗑 Delete Movie"
BTN_ARRANGE_MOVIES = "↕️ Arrange Movies"
BTN_MOVIE_MANAGEMENT = "📂 Movie Management"
BTN_MOVIE_REQUESTS_ADMIN = "📩 Movie Requests"
BTN_ADMIN_MANAGEMENT = "👥 Admin Management"
BTN_STATISTICS = "📊 Statistics"
BTN_USER_MENU = "🏠 User Menu"

# Navigation buttons
BTN_GO_BACK = "⬅️ Go Back"
BTN_BACK = "🔙 BACK"
BTN_CANCEL = "❌ CANCEL"
BTN_MAIN_MENU = "🏠 Main Menu"
BTN_PREV_PAGE = "⬅️ Previous Page"
BTN_NEXT_PAGE = "➡️ Next Page"
BTN_BACK_ADMIN_DASHBOARD = "🔙 Back to Admin Dashboard"
BTN_ADMIN_DASHBOARD = "🏠 Admin Dashboard"
BTN_ADMIN_DASHBOARD_LEGACY = "🏠 ADMIN DASHBOARD"
BTN_ADMIN_PANEL = "🔐 Admin Panel"


def get_go_back_keyboard() -> ReplyKeyboardMarkup:
    """Create a Go Back and Main Menu (Home) ReplyKeyboardMarkup."""
    return ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(text=BTN_GO_BACK), KeyboardButton(text=BTN_MAIN_MENU)]],
        resize_keyboard=True,
        is_persistent=True,
        one_time_keyboard=False,
    )


def get_back_keyboard() -> ReplyKeyboardMarkup:
    """Create a standardized Go Back and Main Menu (Home) ReplyKeyboardMarkup."""
    return ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(text=BTN_GO_BACK), KeyboardButton(text=BTN_MAIN_MENU)]],
        resize_keyboard=True,
        one_time_keyboard=False,
    )


def get_cancel_keyboard() -> ReplyKeyboardMarkup:
    """Create a standardized Cancel ReplyKeyboardMarkup."""
    return ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(text=BTN_CANCEL)]],
        resize_keyboard=True,
        one_time_keyboard=False,
    )


def get_back_cancel_keyboard() -> ReplyKeyboardMarkup:
    """Create a standardized Go Back and Main Menu (Home) ReplyKeyboardMarkup."""
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text=BTN_CANCEL)],
            [KeyboardButton(text=BTN_GO_BACK), KeyboardButton(text=BTN_MAIN_MENU)],
        ],
        resize_keyboard=True,
        one_time_keyboard=False,
    )


def format_file_size(size_bytes: int | None) -> str:
    """Format file size in human-readable MB/GB."""
    if not size_bytes or size_bytes <= 0:
        return ""
    mb = size_bytes / (1024 * 1024)
    if mb >= 1024:
        return f"{mb / 1024:.2f} GB"
    return f"{mb:.1f} MB"
