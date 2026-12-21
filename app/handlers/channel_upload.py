"""Storage channel upload monitor — detects new media posts in MOVIE_UPLOAD_CHANNEL_ID (Stage 1)."""

from __future__ import annotations

import asyncio
import html
import json
from dataclasses import dataclass, field
from typing import Any

from aiogram import F, Router
from aiogram.types import Message

from app.core.config import get_settings
from app.core.constants import MatchingStatus, PendingUploadStatus
from app.core.logging import get_logger
from app.database.connection import get_session
from app.database.models.movie import Movie
from app.keyboards.admin_menu import (
    get_existing_movie_action_keyboard,
    get_new_movie_action_keyboard,
    get_review_required_action_keyboard,
)
from app.keyboards.navigation import format_file_size
from app.services import auto_attach_service, pending_approval_service, pending_upload_service
from app.services.log_channel_service import enqueue_admin_log

logger = get_logger(__name__)
router = Router(name="channel_upload")

DEFAULT_BATCH_WINDOW_SECONDS = 12.0


@dataclass
class _UploadBatch:
    batch_key: str
    group_display: str
    owner_id: int
    bot: Any
    items: list[dict[str, Any]] = field(default_factory=list)
    seen_ids: set[tuple[int, int]] = field(default_factory=set)
    timer_task: asyncio.Task[None] | None = None
    matching_status: str | None = None
    detected_title: str | None = None
    detected_year: int | None = None
    quality: str | None = None
    language: str | None = None
    matched_movie_title: str | None = None
    candidate_matches: list[dict[str, Any]] = field(default_factory=list)
    group_token: str | None = None


class UploadNotificationBatcher:
    """Time-window notification batcher grouped by preliminary group_key / media_group_id.

    Database persistence always happens immediately and independently before enqueueing.
    """

    def __init__(self, window_seconds: float = DEFAULT_BATCH_WINDOW_SECONDS) -> None:
        self.window_seconds = window_seconds
        self._batches: dict[str, _UploadBatch] = {}

    @staticmethod
    def resolve_batch_key(
        *,
        channel_id: int,
        message_id: int,
        group_key: str | None,
        media_group_id: str | None,
    ) -> tuple[str, str]:
        if media_group_id:
            display = group_key.title() if group_key else f"Media Group {media_group_id}"
            return f"album:{media_group_id}", display
        if group_key:
            return f"group:{group_key}", group_key.title()
        return f"msg:{channel_id}:{message_id}", f"Message #{message_id}"

    async def enqueue(
        self,
        *,
        bot: Any,
        owner_id: int,
        channel_id: int,
        message_id: int,
        file_name: str | None,
        media_type: str,
        file_size: int | None,
        group_key: str | None,
        media_group_id: str | None,
        status: str,
        detected_title: str | None = None,
        detected_year: int | None = None,
        quality: str | None = None,
        language: str | None = None,
        matched_movie_title: str | None = None,
        candidate_matches: list[dict[str, Any]] | None = None,
        group_token: str | None = None,
    ) -> None:
        """Add a newly persisted upload to its batch and (re)schedule the flush timer."""
        if not owner_id or bot is None:
            return

        batch_key, group_display = self.resolve_batch_key(
            channel_id=channel_id,
            message_id=message_id,
            group_key=group_key,
            media_group_id=media_group_id,
        )
        msg_identity = (channel_id, message_id)

        batch = self._batches.get(batch_key)
        if batch is None:
            batch = _UploadBatch(
                batch_key=batch_key,
                group_display=group_display,
                owner_id=owner_id,
                bot=bot,
            )
            self._batches[batch_key] = batch

        if msg_identity in batch.seen_ids:
            return
        batch.seen_ids.add(msg_identity)
        batch.bot = bot
        batch.owner_id = owner_id
        batch.matching_status = status
        if detected_title:
            batch.detected_title = detected_title
        if detected_year is not None:
            batch.detected_year = detected_year
        if quality:
            batch.quality = quality
        if language:
            batch.language = language
        if matched_movie_title:
            batch.matched_movie_title = matched_movie_title
        if candidate_matches:
            batch.candidate_matches = candidate_matches
        if group_token:
            batch.group_token = group_token
        elif group_key and not batch.group_token:
            batch.group_token = f"album:{media_group_id}" if media_group_id else group_key
        batch.items.append(
            {
                "message_id": message_id,
                "file_name": file_name or f"Message #{message_id}",
                "media_type": media_type,
                "file_size": file_size,
                "status": status,
            }
        )

        if batch.timer_task and not batch.timer_task.done():
            batch.timer_task.cancel()
        batch.timer_task = asyncio.create_task(self._delayed_flush(batch_key))

    async def _delayed_flush(self, batch_key: str) -> None:
        try:
            await asyncio.sleep(self.window_seconds)
            await self.flush_batch(batch_key)
        except asyncio.CancelledError:
            return

    def _format_batch_message(self, batch: _UploadBatch) -> str:
        items = batch.items
        count = len(items)
        video_count = sum(1 for i in items if i["media_type"] == "video")
        doc_count = sum(1 for i in items if i["media_type"] == "document")

        type_parts: list[str] = []
        if video_count:
            type_parts.append(f"Video ({video_count})")
        if doc_count:
            type_parts.append(f"Document ({doc_count})")
        types_str = ", ".join(type_parts) if type_parts else "Media"

        total_bytes = sum(i["file_size"] for i in items if i.get("file_size"))
        size_str = format_file_size(total_bytes) or "Unknown"

        msg_ids = ", ".join(str(i["message_id"]) for i in items[:15])
        if count > 15:
            msg_ids += f" (+{count - 15} more)"

        lines = [
            "📥 <b>Upload Batch Detected</b>\n",
            f"<b>Group:</b> {html.escape(batch.group_display)}",
            f"<b>Files detected:</b> {count}",
            f"<b>Types:</b> {html.escape(types_str)}",
            f"<b>Total size:</b> {html.escape(size_str)}",
            f"<b>Channel Message IDs:</b> <code>{html.escape(msg_ids)}</code>\n",
        ]

        for idx, item in enumerate(items[:20], 1):
            raw_name = str(item["file_name"])
            if len(raw_name) > 80:
                raw_name = raw_name[:77] + "..."
            lines.append(f"{idx}. {html.escape(raw_name)}")
        if count > 20:
            lines.append(f"<i>...and {count - 20} more file(s)</i>")

        lines.append("\n<b>Status:</b> Saved to Pending Uploads.")
        return "\n".join(lines)

    def _build_stage3_payload(self, batch: _UploadBatch) -> tuple[str, Any]:
        """Format Stage 3 workflow notification and ReplyKeyboardMarkup when matching status is known."""
        m_status = batch.matching_status
        title_str = html.escape(batch.detected_title or batch.group_display)
        year_str = str(batch.detected_year) if batch.detected_year else "Unknown"
        count = len(batch.items)

        file_lines = []
        for idx, item in enumerate(batch.items[:15], 1):
            raw_name = str(item["file_name"])
            if len(raw_name) > 80:
                raw_name = raw_name[:77] + "..."
            file_lines.append(f"{idx}. {html.escape(raw_name)}")
        if count > 15:
            file_lines.append(f"<i>...and {count - 15} more file(s)</i>")
        files_block = "\n".join(file_lines)
        msg_ids = ", ".join(str(i["message_id"]) for i in batch.items[:15])
        if count > 15:
            msg_ids += f" (+{count - 15} more)"

        if m_status == MatchingStatus.AUTO_MATCHED.value:
            matched_name = html.escape(batch.matched_movie_title) if batch.matched_movie_title else title_str
            yr_suffix = f" ({year_str})" if batch.detected_year else ""
            quality_str = html.escape(batch.quality or "Unknown")
            text = (
                "🤖 <b>AUTOMATICALLY ATTACHED</b>\n\n"
                f"<b>Movie:</b> {matched_name}{yr_suffix}\n"
                f"<b>Quality:</b> {quality_str}\n"
                f"<b>Files attached:</b> {count}\n\n"
                f"{files_block}\n\n"
                "<b>Status:</b> Added to existing movie."
            )
            return text, None

        if m_status == MatchingStatus.MATCHED.value:
            matched_name = html.escape(batch.matched_movie_title) if batch.matched_movie_title else title_str
            text = (
                "🎬 <b>MOVIE DETECTED</b>\n\n"
                f"<b>Detected title:</b> {title_str}\n"
                f"<b>Year:</b> {year_str}\n"
                "<b>Status:</b> EXISTING MOVIE FOUND\n"
                f"<b>Matched movie:</b> {matched_name}\n"
                f"<b>Files received:</b> {count}\n\n"
                f"{files_block}"
            )
            return text, get_existing_movie_action_keyboard()

        if m_status == MatchingStatus.NEW_MOVIE.value:
            quality_str = html.escape(batch.quality or "Unknown")
            lang_str = html.escape(batch.language or "Unknown")
            text = (
                "🆕 <b>NEW MOVIE DETECTED</b>\n\n"
                f"<b>Group:</b> {html.escape(batch.group_display)}\n"
                f"<b>Detected title:</b> {title_str}\n"
                f"<b>Detected year:</b> {year_str}\n"
                f"<b>Quality:</b> {quality_str}\n"
                f"<b>Language:</b> {lang_str}\n"
                f"<b>Files received:</b> {count} | <b>Files detected:</b> {count}\n"
                f"<b>Channel Message IDs:</b> <code>{html.escape(msg_ids)}</code>\n\n"
                f"{files_block}"
            )
            return text, get_new_movie_action_keyboard()

        if m_status == MatchingStatus.REVIEW_REQUIRED.value:
            cand_lines = []
            for idx, cand in enumerate(batch.candidate_matches[:5], 1):
                c_title = html.escape(str(cand.get("title") or "Unknown"))
                c_year = cand.get("release_year") or "Unknown"
                cand_lines.append(f"{idx}. {c_title} — {c_year}")
            cands_block = "\n".join(cand_lines) if cand_lines else "1. Ambiguous or missing metadata"
            text = (
                "⚠️ <b>MOVIE NEEDS REVIEW</b>\n\n"
                f"<b>Detected title:</b> {title_str}\n"
                f"<b>Files received:</b> {count}\n\n"
                f"<b>Possible matches:</b>\n{cands_block}\n\n"
                f"{files_block}"
            )
            return text, get_review_required_action_keyboard()

        return self._format_batch_message(batch), None

    async def flush_batch(self, batch_key: str) -> None:
        """Consolidate, auto-attach (if eligible), and send one notification for ``batch_key``."""
        batch = self._batches.pop(batch_key, None)
        if not batch or not batch.items:
            return

        if batch.group_token:
            try:
                settings = get_settings()
                auto_enabled = getattr(settings, "AUTO_ATTACH_ENABLED", True)
                notify_auto = getattr(settings, "AUTO_ATTACH_NOTIFY_ADMIN", True)
            except Exception:
                auto_enabled = True
                notify_auto = True

            try:
                async with get_session() as session:
                    uploads = await pending_upload_service.consolidate_and_match_batch(
                        session, batch.group_token
                    )
                    if uploads:
                        first_up = uploads[0]
                        if first_up.detected_title:
                            batch.detected_title = first_up.detected_title
                            if first_up.detected_year:
                                batch.group_display = f"{first_up.detected_title} {first_up.detected_year}"
                            else:
                                batch.group_display = first_up.detected_title
                        if first_up.detected_year is not None:
                            batch.detected_year = first_up.detected_year
                        if first_up.matching_status:
                            batch.matching_status = first_up.matching_status
                        if first_up.candidate_matches:
                            try:
                                parsed = json.loads(first_up.candidate_matches)
                                if isinstance(parsed, list):
                                    batch.candidate_matches = parsed
                            except Exception:
                                pass

                        auto_res = await auto_attach_service.process_future_upload_group(
                            session=session,
                            group_token=batch.group_token,
                            auto_attach_enabled=auto_enabled,
                        )
                        logger.info(
                            "Batch processed: batch_id=%s files_received=%s status=%s processed=%s attached=%s",
                            batch.group_token,
                            len(uploads),
                            auto_res.status,
                            auto_res.processed_count,
                            auto_res.attached_count,
                        )
                        if auto_res.status in {"AUTO_ATTACHED", "ALREADY_ATTACHED"}:
                            batch.matching_status = MatchingStatus.AUTO_MATCHED.value
                            if auto_res.movie is not None:
                                batch.matched_movie_title = auto_res.movie.title
                            if not notify_auto:
                                return
                        elif auto_res.status == "REVIEW_REQUIRED":
                            batch.matching_status = MatchingStatus.REVIEW_REQUIRED.value
                            if auto_res.candidates:
                                batch.candidate_matches = auto_res.candidates
                        elif first_up.matched_movie_id:
                            mv = await session.get(Movie, first_up.matched_movie_id)
                            if mv is not None:
                                batch.matched_movie_title = mv.title
            except Exception as exc:
                logger.warning(
                    "Batch consolidation/auto-attach failed for batch_key=%s: %s",
                    batch_key,
                    exc,
                )

        text, reply_markup = self._build_stage3_payload(batch)
        try:
            kwargs: dict[str, Any] = {
                "chat_id": batch.owner_id,
                "text": text,
                "parse_mode": "HTML",
            }
            if reply_markup is not None:
                kwargs["reply_markup"] = reply_markup
            await batch.bot.send_message(**kwargs)
            enqueue_admin_log(
                batch.bot,
                "📦 <b>Upload batch processed</b>\n"
                f"Files: <b>{len(batch.items)}</b> | "
                f"Status: <b>{html.escape(batch.matching_status or 'UNKNOWN')}</b>\n"
                f"Movie: <b>{html.escape(batch.matched_movie_title or batch.group_display)}</b>",
            )
        except Exception as exc:
            logger.warning(
                "Failed to send Stage 1 batch notification for batch_key=%s (count=%s): %s",
                batch_key,
                len(batch.items),
                exc,
            )

    async def flush_all(self) -> None:
        """Flush all pending notification batches safely (e.g., on bot shutdown)."""
        keys = list(self._batches.keys())
        for key in keys:
            batch = self._batches.get(key)
            if batch and batch.timer_task and not batch.timer_task.done():
                batch.timer_task.cancel()
            await self.flush_batch(key)

    def clear(self) -> None:
        """Cancel all timers and clear pending batches (for test isolation)."""
        for batch in self._batches.values():
            if batch.timer_task and not batch.timer_task.done():
                batch.timer_task.cancel()
        self._batches.clear()


notification_batcher = UploadNotificationBatcher()


def _extract_supported_media(message: Message) -> dict | None:
    """Extract supported media metadata (video or document) from a channel post."""
    if message.video:
        return {
            "media_type": "video",
            "telegram_file_id": message.video.file_id,
            "telegram_file_unique_id": message.video.file_unique_id,
            "file_name": message.video.file_name,
            "mime_type": message.video.mime_type,
            "file_size": message.video.file_size,
        }
    if message.document:
        return {
            "media_type": "document",
            "telegram_file_id": message.document.file_id,
            "telegram_file_unique_id": message.document.file_unique_id,
            "file_name": message.document.file_name,
            "mime_type": message.document.mime_type,
            "file_size": message.document.file_size,
        }
    return None


@router.channel_post(F.video | F.document)
async def handle_channel_media_upload(message: Message) -> None:
    """Detect supported media posted to MOVIE_UPLOAD_CHANNEL_ID and store in pending_uploads."""
    try:
        settings = get_settings()
        monitored_channel_id = settings.MOVIE_UPLOAD_CHANNEL_ID
        owner_id = settings.owner_telegram_id
    except Exception as exc:
        logger.warning("Skipping channel_post: unable to load settings (%s)", type(exc).__name__)
        return

    if not monitored_channel_id or not message.chat or message.chat.id != monitored_channel_id:
        return

    if message.from_user and message.from_user.is_bot:
        return

    media_meta = _extract_supported_media(message)
    if media_meta is None:
        return

    async with get_session() as session:
        record, created = await pending_upload_service.record_channel_upload(
            session=session,
            channel_id=message.chat.id,
            message_id=message.message_id,
            telegram_file_id=media_meta["telegram_file_id"],
            telegram_file_unique_id=media_meta["telegram_file_unique_id"],
            media_type=media_meta["media_type"],
            file_name=media_meta["file_name"],
            caption=message.caption,
            mime_type=media_meta["mime_type"],
            file_size=media_meta["file_size"],
            media_group_id=message.media_group_id,
            uploaded_at=message.date,
            status=PendingUploadStatus.DETECTED.value,
        )

    if created and record is not None and owner_id:
        candidate_list: list[dict[str, Any]] = []
        if record.candidate_matches:
            try:
                parsed = json.loads(record.candidate_matches)
                if isinstance(parsed, list):
                    candidate_list = parsed
            except Exception:
                pass
        await notification_batcher.enqueue(
            bot=getattr(message, "bot", None),
            owner_id=owner_id,
            channel_id=record.channel_id,
            message_id=record.message_id,
            file_name=record.file_name,
            media_type=record.media_type,
            file_size=record.file_size,
            group_key=record.group_key,
            media_group_id=record.media_group_id,
            status=record.matching_status or record.status,
            detected_title=record.detected_title,
            detected_year=record.detected_year,
            quality=record.detected_quality,
            language=record.detected_language,
            matched_movie_title=None,
            candidate_matches=candidate_list,
            group_token=pending_approval_service.get_group_token(record),
        )


@router.channel_post()
async def handle_channel_other_post(message: Message) -> None:
    """Safely ignore non-media channel posts."""
    return
