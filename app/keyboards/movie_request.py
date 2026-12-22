"""Movie Request Reply Keyboards for user submission."""

from __future__ import annotations

from aiogram.types import KeyboardButton, ReplyKeyboardMarkup

from app.keyboards.navigation import BTN_GO_BACK, BTN_MAIN_MENU

BTN_REQ_SKIP = "⏭ Skip"
BTN_REQ_SKIP_SUBMIT = "⏭ Skip & Submit"
BTN_REQ_CANCEL = "❌ Cancel"


def get_request_cancel_keyboard() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(text=BTN_GO_BACK), KeyboardButton(text=BTN_MAIN_MENU)]],
        resize_keyboard=True,
        one_time_keyboard=True,
    )


def get_request_year_keyboard() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text=BTN_REQ_SKIP)],
            [KeyboardButton(text=BTN_GO_BACK), KeyboardButton(text=BTN_MAIN_MENU)],
        ],
        resize_keyboard=True,
        one_time_keyboard=True,
    )


def get_request_language_keyboard() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="Malayalam"), KeyboardButton(text="Malayalam Dubbed")],
            [KeyboardButton(text=BTN_REQ_SKIP)],
            [KeyboardButton(text=BTN_GO_BACK), KeyboardButton(text=BTN_MAIN_MENU)],
        ],
        resize_keyboard=True,
        one_time_keyboard=True,
    )


def get_request_details_keyboard() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text=BTN_REQ_SKIP_SUBMIT)],
            [KeyboardButton(text=BTN_GO_BACK), KeyboardButton(text=BTN_MAIN_MENU)],
        ],
        resize_keyboard=True,
        one_time_keyboard=True,
    )
