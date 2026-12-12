"""Main menu keyboards — persistent ReplyKeyboardMarkup and /start InlineKeyboardMarkup."""

from __future__ import annotations

from aiogram.types import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    ReplyKeyboardMarkup,
)

from app.keyboards.navigation import (
    BTN_ADMIN_PANEL,
    BTN_HOW_TO_DOWNLOAD,
    BTN_MALAYALAM_DUBBED,
    BTN_MALAYALAM_LATEST,
    BTN_MOVIE_REQUEST,
)

CB_START_LATEST = "start:latest"
CB_START_DUBBED = "start:dubbed"
CB_START_REQUEST = "start:request"
CB_START_HOW_TO_DOWNLOAD = "start:how_to_download"


def get_start_inline_keyboard() -> InlineKeyboardMarkup:
    """Create quick-action inline buttons for the /start welcome card."""
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="🎬 Latest Movies", callback_data=CB_START_LATEST),
                InlineKeyboardButton(text="🌍 Dubbed Movies", callback_data=CB_START_DUBBED),
            ],
            [
                InlineKeyboardButton(text="📩 Request Movie", callback_data=CB_START_REQUEST),
                InlineKeyboardButton(text="📥 How to Download", callback_data=CB_START_HOW_TO_DOWNLOAD),
            ],
        ]
    )


def get_main_menu_keyboard(is_admin: bool = False) -> ReplyKeyboardMarkup:
    """Create the clean, mobile-friendly Main Menu ReplyKeyboardMarkup."""
    keyboard = [
        [KeyboardButton(text=BTN_MALAYALAM_LATEST)],
        [KeyboardButton(text=BTN_MALAYALAM_DUBBED)],
        [
            KeyboardButton(text=BTN_MOVIE_REQUEST),
            KeyboardButton(text=BTN_HOW_TO_DOWNLOAD),
        ],
    ]
    if is_admin:
        keyboard.append([KeyboardButton(text=BTN_ADMIN_PANEL)])

    return ReplyKeyboardMarkup(
        keyboard=keyboard,
        resize_keyboard=True,
        is_persistent=True,
        one_time_keyboard=False,
        selective=False,
    )
