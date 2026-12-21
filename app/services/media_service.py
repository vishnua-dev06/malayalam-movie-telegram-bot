"""Media delivery service — handles Telegram media delivery, custom captions, and flood control."""

from __future__ import annotations

import asyncio

from aiogram.exceptions import TelegramRetryAfter

from app.core.config import get_settings
from app.core.logging import get_logger
from app.database.connection import get_session
from app.database.models.media import MediaItem
from app.services.catalogue_service import get_movie_media_info

logger = get_logger(__name__)

TELEGRAM_CAPTION_LIMIT = 1024
_delivery_caption_override: str | None = None
_delivery_end_caption = ""


def set_delivery_caption_override(value: str | None) -> None:
    """Cache the database-configured delivery caption (None uses env default)."""
    global _delivery_caption_override
    _delivery_caption_override = value


def set_delivery_end_caption(value: str | None) -> None:
    """Cache the optional plain-text message sent after a complete file batch."""
    global _delivery_end_caption
    _delivery_end_caption = (value or "").strip()


def get_delivery_end_caption() -> str:
    return _delivery_end_caption


def get_configured_delivery_caption() -> str:
    """Read configured MEDIA_DELIVERY_CAPTION safely (empty string if unset)."""
    if _delivery_caption_override is not None:
        return _delivery_caption_override
    try:
        return (get_settings().MEDIA_DELIVERY_CAPTION or "").strip()
    except Exception:
        return ""


def build_media_delivery_caption(
    original_caption: str | None,
    custom_caption: str | None = None,
    max_length: int = TELEGRAM_CAPTION_LIMIT,
    file_name: str | None = None,
) -> str | None:
    """Build a plain-text Telegram media caption combining original and custom captions.

    Rules:
    - If ``custom_caption`` contains ``{file_name}``, treats it as a full caption
      template (e.g. ``{file_name}\\n\\nJOIN OUR CHANNEL``), substituting
      ``file_name`` (falling back to ``original_caption`` when unavailable) and
      truncating the substituted file name cleanly if needed to preserve the rest
      of the template within ``max_length``.
    - Preserves original special characters (&, <, >) without HTML escaping.
    - Otherwise, if both original and custom captions are present, formats as:
      ``<Original Caption>\\n\\n<Custom Caption>``
    - Avoids duplicating custom_caption if original already ends with it.
    - Respects Telegram's ``max_length`` (1024), truncating original text cleanly
      while preserving the custom caption.
    - If custom_caption is empty, returns original_caption (truncated to max_length).
    - If both are empty, returns None.
    """
    orig = (original_caption or "").strip()
    custom = (
        get_configured_delivery_caption()
        if custom_caption is None
        else custom_caption.strip()
    )

    if "{file_name}" in custom:
        resolved_name = (file_name or "").strip() or orig
        if not resolved_name:
            rendered = custom.replace("{file_name}", "").strip()
            return (rendered[:max_length] if len(rendered) > max_length else rendered) or None
        rendered = custom.replace("{file_name}", resolved_name).strip()
        if len(rendered) <= max_length:
            return rendered
        occurrences = custom.count("{file_name}")
        static_length = len(custom) - occurrences * len("{file_name}")
        if static_length >= max_length:
            return custom.replace("{file_name}", "").strip()[:max_length] or None
        per_slot = (max_length - static_length) // occurrences
        if per_slot <= 3:
            truncated_name = resolved_name[: max(0, per_slot)]
        else:
            truncated_name = resolved_name[: per_slot - 3].rstrip() + "..."
        return custom.replace("{file_name}", truncated_name).strip()[:max_length] or None

    if not orig and not custom:
        return None
    if not custom:
        return orig[:max_length] if len(orig) > max_length else orig
    if not orig:
        return custom[:max_length] if len(custom) > max_length else custom

    # Prevent duplicate suffix if original already contains the exact custom caption
    if orig.endswith(custom):
        return orig[:max_length] if len(orig) > max_length else orig

    separator = "\n\n"
    combined = f"{orig}{separator}{custom}"
    if len(combined) <= max_length:
        return combined

    # Truncate original caption to preserve custom caption intact
    if len(custom) >= max_length:
        return custom[:max_length]

    available_for_orig = max_length - len(separator) - len(custom)
    if available_for_orig <= 3:
        return custom[:max_length]

    truncated_orig = orig[: available_for_orig - 3].rstrip() + "..."
    return f"{truncated_orig}{separator}{custom}"


async def _call_with_retry(coro_factory):
    """Execute a Telegram Bot API call with TelegramRetryAfter flood-control handling."""
    try:
        return await coro_factory()
    except TelegramRetryAfter as retry_exc:
        wait_seconds = min(float(getattr(retry_exc, "retry_after", 1)) + 0.5, 30.0)
        logger.warning("Telegram flood control hit; sleeping %.1fs before retry", wait_seconds)
        await asyncio.sleep(wait_seconds)
        return await coro_factory()


async def send_movie_media(
    bot,
    chat_id: int,
    movie_id: int,
    caption: str | None = None,
) -> bool:
    """Send legacy single-file movie media to user with custom delivery caption."""
    async with get_session() as session:
        media_info = await get_movie_media_info(session, movie_id)

    if not media_info or not media_info.get("media_file_id"):
        logger.warning("No media configured for movie %s", movie_id)
        return False

    file_id = media_info["media_file_id"]
    media_type = (media_info.get("media_type") or "video").lower()
    storage_message_id = media_info.get("storage_message_id")
    storage_channel_id = media_info.get("storage_channel_id")
    final_caption = build_media_delivery_caption(
        caption,
        file_name=media_info.get("file_name") or caption,
    )

    try:
        if media_type == "document":
            await _call_with_retry(
                lambda: bot.send_document(chat_id=chat_id, document=file_id, caption=final_caption)
            )
        elif media_type == "audio":
            await _call_with_retry(
                lambda: bot.send_audio(chat_id=chat_id, audio=file_id, caption=final_caption)
            )
        else:
            await _call_with_retry(
                lambda: bot.send_video(chat_id=chat_id, video=file_id, caption=final_caption)
            )
        return True
    except Exception as e:
        logger.warning("Direct media send failed for movie %s: %s", movie_id, e)

        if storage_channel_id and storage_message_id:
            try:
                await _call_with_retry(
                    lambda: bot.copy_message(
                        chat_id=chat_id,
                        from_chat_id=storage_channel_id,
                        message_id=storage_message_id,
                        caption=final_caption,
                    )
                )
                return True
            except Exception as copy_err:
                logger.warning("Per-movie storage channel copy failed for movie %s: %s", movie_id, copy_err)

        try:
            global_storage_channel = get_settings().STORAGE_CHANNEL_ID
        except Exception:
            global_storage_channel = 0

        if global_storage_channel and storage_message_id:
            try:
                await _call_with_retry(
                    lambda: bot.copy_message(
                        chat_id=chat_id,
                        from_chat_id=global_storage_channel,
                        message_id=storage_message_id,
                        caption=final_caption,
                    )
                )
                return True
            except Exception as copy_err:
                logger.warning("Global storage channel copy failed for movie %s: %s", movie_id, copy_err)

        return False


async def send_media_item(
    bot,
    chat_id: int,
    item: MediaItem,
    caption: str | None = None,
    apply_custom_caption: bool = True,
) -> bool:
    """Deliver a specific MediaItem (video, document, or audio) to a user.

    Strategy:
    1. Direct send via ``telegram_file_id``.
    2. Fallback to copying from ``item.storage_channel_id`` (or global ``STORAGE_CHANNEL_ID``)
       using ``item.storage_message_id``.
    """
    media_type = (item.media_type or "video").lower()
    file_id = item.telegram_file_id
    base_caption = caption if caption is not None else item.caption
    send_caption = (
        build_media_delivery_caption(base_caption, file_name=item.file_name)
        if apply_custom_caption
        else base_caption
    )
    method_name = (
        "send_document"
        if media_type == "document"
        else ("send_audio" if media_type == "audio" else "send_video")
    )

    if not file_id:
        logger.error(
            "Missing telegram_file_id for movie_id=%s media_item_id=%s file_name=%s media_type=%s",
            item.movie_id,
            item.id,
            item.file_name,
            media_type,
        )
    else:
        try:
            if media_type == "document":
                await _call_with_retry(
                    lambda: bot.send_document(
                        chat_id=chat_id,
                        document=file_id,
                        caption=send_caption,
                    )
                )
            elif media_type == "audio":
                await _call_with_retry(
                    lambda: bot.send_audio(
                        chat_id=chat_id,
                        audio=file_id,
                        caption=send_caption,
                    )
                )
            else:
                await _call_with_retry(
                    lambda: bot.send_video(
                        chat_id=chat_id,
                        video=file_id,
                        caption=send_caption,
                    )
                )
            return True
        except Exception as exc:
            logger.warning(
                "Direct %s failed for movie_id=%s media_item_id=%s file_name=%s media_type=%s: %s",
                method_name,
                item.movie_id,
                item.id,
                item.file_name,
                media_type,
                exc,
            )

    storage_channel = item.storage_channel_id
    if not storage_channel:
        try:
            storage_channel = get_settings().STORAGE_CHANNEL_ID
        except Exception:
            storage_channel = 0

    if storage_channel and item.storage_message_id:
        try:
            await _call_with_retry(
                lambda: bot.copy_message(
                    chat_id=chat_id,
                    from_chat_id=storage_channel,
                    message_id=item.storage_message_id,
                    caption=send_caption,
                )
            )
            return True
        except Exception as copy_err:
            logger.error(
                "Storage channel copy_message failed for movie_id=%s media_item_id=%s "
                "file_name=%s media_type=%s storage_channel_id=%s storage_message_id=%s: %s",
                item.movie_id,
                item.id,
                item.file_name,
                media_type,
                storage_channel,
                item.storage_message_id,
                copy_err,
            )
    else:
        logger.error(
            "No storage channel fallback available for movie_id=%s media_item_id=%s "
            "file_name=%s media_type=%s (storage_channel_id=%s, storage_message_id=%s)",
            item.movie_id,
            item.id,
            item.file_name,
            media_type,
            storage_channel,
            item.storage_message_id,
        )

    return False


async def send_movie_poster(bot, chat_id: int, movie_id: int) -> bool:
    """Send movie poster to user.

    Priority: file_id > URL
    """
    async with get_session() as session:
        from app.services.catalogue_service import get_movie_poster_url
        poster = await get_movie_poster_url(session, movie_id)

    if not poster:
        return False

    try:
        await _call_with_retry(lambda: bot.send_photo(chat_id=chat_id, photo=poster))
        return True
    except Exception as e:
        logger.error("Poster send failed for movie %s: %s", movie_id, e)
        return False
