"""Force Subscription request-to-join keyboard and prompt builders."""

from __future__ import annotations

import html

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from app.services.subscription_service import FSubChannel

FSUB_JOIN_PREFIX = "fsub:join:"


def build_fsub_keyboard(
    channels: list[FSubChannel],
    user_id: int,
) -> InlineKeyboardMarkup:
    """Build an inline keyboard; callers pass one channel for sequential FSub."""
    rows: list[list[InlineKeyboardButton]] = []
    for channel in channels[:1]:
        rows.append(
            [
                InlineKeyboardButton(
                    text=f"📢 Request to Join Channel {channel.slot}",
                    url=channel.invite_url,
                )
            ]
        )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def build_fsub_prompt_text(
    channels: list[FSubChannel],
    missing_channels: list[FSubChannel] | None = None,
    *,
    is_retry: bool = False,
    api_error: bool = False,
) -> str:
    """Render the Force Subscription prompt message in HTML."""
    if api_error:
        return (
            "⚠️ <b>FSub Check Unavailable</b>\n\n"
            "We could not verify your subscription right now due to a temporary Telegram error.\n"
            "Please try again in a moment."
        )

    if is_retry and missing_channels:
        remaining_lines = "\n".join(
            f"• <b>Channel {ch.slot}:</b> {html.escape(ch.title)}"
            for ch in missing_channels
        )
        return (
            "🚨 <b>Subscription Required</b>\n\n"
            "Please submit a join request to the channel shown below. The next required channel will appear after this request:\n"
            f"{remaining_lines}\n\n"
            "The bot will continue your action after all required join requests are submitted."
        )

    return (
        "🎬 <b>Welcome to Malayalam Movie Catalogue!</b>\n\n"
        "To access our movie catalogue, submit a join request to the channel shown below.\n\n"
        "The next required channel will appear automatically. Your action continues after all requests are submitted."
    )
