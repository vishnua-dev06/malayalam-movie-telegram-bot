"""Main menu keyboard — persistent ReplyKeyboardMarkup."""

from __future__ import annotations

from aiogram.types import KeyboardButton, ReplyKeyboardMarkup

from app.keyboards.navigation import (
    BTN_ADMIN_PANEL,
    BTN_HOW_TO_DOWNLOAD,
    BTN_MALAYALAM_DUBBED,
    BTN_MALAYALAM_LATEST,
    BTN_MOVIE_REQUEST,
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
