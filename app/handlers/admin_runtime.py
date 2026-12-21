"""Admin controls for logs, broadcasts, and delivered-file captions."""

from __future__ import annotations

import asyncio
import html
import time
from datetime import datetime, timezone

from aiogram import F, Router
from aiogram.exceptions import TelegramAPIError
from aiogram.filters import Command
from aiogram.filters.command import CommandObject
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from app.core.constants import AdminPermission
from app.core.config import get_settings
from app.core.guards import guard_admin
from app.core.logging import get_logger
from app.database.connection import get_session
from app.database.models.bot_instance import BotInstance
from app.database.models.user import User
from app.services import admin_service
from app.services.broadcast_service import (
    cancel_broadcast_draft,
    confirm_broadcast,
    create_broadcast_draft,
    get_broadcast_source,
    get_broadcast_status,
    set_broadcast_state,
    skip_pending_recipients,
)
from app.services.broadcast_worker import wake_broadcast_worker
from app.services.log_channel_service import enqueue_admin_log, set_admin_log_channel
from app.services.media_service import (
    set_delivery_caption_override,
    set_delivery_end_caption,
)
from app.services.runtime_settings_service import (
    DELIVERY_CAPTION_KEY,
    END_CAPTION_KEY,
    LOG_CHANNEL_KEY,
    save_runtime_setting,
)
logger = get_logger(__name__)
router = Router(name="admin_runtime")
broadcast_router = Router(name="broadcast")
clone_status_router = Router(name="clone_broadcast_status")
_broadcast_monitor_task: asyncio.Task | None = None


def _bot(message: Message):
    return getattr(message, "bot", None)


def _broadcast_report(status: dict, elapsed_seconds: int) -> str:
    processed = max(0, status["total"] - status["pending"] - status["processing"])
    minutes, seconds = divmod(max(0, elapsed_seconds), 60)
    hours, minutes = divmod(minutes, 60)
    elapsed = f"{hours:d}:{minutes:02d}:{seconds:02d}" if hours else f"{minutes:02d}:{seconds:02d}"
    return (
        f"📊 <b>Broadcast {html.escape(status['status'])}</b>\n"
        f"Processed: <b>{processed}</b> / <b>{status['total']}</b>\n"
        f"✅ Sent: <b>{status['sent']}</b>\n"
        f"⏭️ Skipped: <b>{status['skipped']}</b>\n"
        f"🚫 Blocked: <b>{status['blocked']}</b> | ❌ Failed: <b>{status['failed']}</b>\n"
        f"⏱️ Elapsed: <b>{elapsed}</b>"
    )


def _broadcast_elapsed_seconds(status: dict) -> int:
    started_at = status.get("started_at")
    if started_at is None:
        return 0
    if started_at.tzinfo is None:
        started_at = started_at.replace(tzinfo=timezone.utc)
    return max(0, int((datetime.now(timezone.utc) - started_at).total_seconds()))


async def _watch_broadcast(bot, job_id: str, chat_id: int, message_id: int) -> None:
    """Edit one controller-chat message with durable clone-worker progress."""
    started = time.monotonic()
    deadline = started + 6 * 60 * 60
    last_report = ""
    try:
        while time.monotonic() < deadline:
            async with get_session() as session:
                status = await get_broadcast_status(session)
                source = await get_broadcast_source(session, job_id)
            if status is None or status["job_id"] != job_id:
                return

            report = _broadcast_report(status, _broadcast_elapsed_seconds(status))
            if report != last_report:
                try:
                    await bot.edit_message_text(
                        chat_id=chat_id,
                        message_id=message_id,
                        text=report,
                        parse_mode="HTML",
                    )
                    last_report = report
                except TelegramAPIError as exc:
                    logger.debug("Could not update live broadcast status (%s)", type(exc).__name__)

            terminal = status["status"] in {"COMPLETED", "CANCELLED", "FAILED"}
            if terminal and status["processing"] == 0:
                if source is not None:
                    try:
                        await bot.delete_message(chat_id=source[0], message_id=source[1])
                    except TelegramAPIError as exc:
                        logger.debug("Could not remove staged broadcast message (%s)", type(exc).__name__)
                return
            await asyncio.sleep(5)
    except asyncio.CancelledError:
        raise
    except Exception:
        logger.exception("Live broadcast status monitor failed")


async def start_broadcast_status_monitor(bot, job_id: str, chat_id: int, message_id: int) -> None:
    global _broadcast_monitor_task
    if _broadcast_monitor_task is not None and not _broadcast_monitor_task.done():
        _broadcast_monitor_task.cancel()
        await asyncio.gather(_broadcast_monitor_task, return_exceptions=True)
    _broadcast_monitor_task = asyncio.create_task(
        _watch_broadcast(bot, job_id, chat_id, message_id),
        name=f"broadcast-status-{job_id}",
    )


async def shutdown_broadcast_status_monitor() -> None:
    task = _broadcast_monitor_task
    if task is not None and not task.done():
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


@clone_status_router.message(Command("status"))
async def cmd_clone_status(message: Message) -> None:
    """Show clone audience and broadcast progress to authorized admins only."""
    if message.from_user is None or not getattr(message.bot, "_public_clone", False):
        return
    async with get_session() as session:
        admin = await guard_admin(
            message, session, required_permission=AdminPermission.SETTINGS_MANAGE
        )
        if admin is None:
            return
        clone_started = await session.scalar(
            select(BotInstance.last_started_at).where(
                BotInstance.is_main_bot.is_(False), BotInstance.is_active.is_(True)
            ).limit(1)
        )
        if clone_started is None:
            audience = 0
        else:
            users_query = (
                select(func.count())
                .select_from(User)
                .where(
                    User.is_blocked.is_not(True),
                    User.last_active_at >= clone_started,
                )
            )
            audience = int(await session.scalar(users_query) or 0)
        status = await get_broadcast_status(session)

    text = f"👥 <b>Users eligible for clone broadcasts:</b> {audience}\n"
    if status is None:
        text += "📣 No broadcast has been created yet."
    else:
        text += "\n" + _broadcast_report(status, _broadcast_elapsed_seconds(status))
    await message.answer(text)


@router.message(Command("logchannel"))
async def cmd_logchannel(message: Message, command: CommandObject) -> None:
    """Configure or disable the asynchronous operator log channel."""
    bot = _bot(message)
    if message.from_user is None or bot is None:
        return
    raw = (command.args or "").strip() if command else ""
    channel_id: int | None
    if raw.lower() == "off":
        channel_id = None
    else:
        try:
            channel_id = int(raw)
        except ValueError:
            await message.answer("Usage: <code>/logchannel -1001234567890</code> or <code>/logchannel off</code>")
            return
        if channel_id >= 0:
            await message.answer("Provide a negative Telegram channel ID.")
            return

    async with get_session() as session:
        admin = await guard_admin(
            message, session, required_permission=AdminPermission.SETTINGS_MANAGE
        )
        if admin is None:
            return
        if channel_id is not None:
            try:
                chat = await bot.get_chat(channel_id)
                me = await bot.get_me()
                member = await bot.get_chat_member(chat_id=chat.id, user_id=me.id)
                member_status = getattr(member.status, "value", member.status)
                if str(member_status).lower() not in {"administrator", "creator"}:
                    await message.answer("Make the bot an administrator in that channel first.")
                    return
            except TelegramAPIError:
                await message.answer("The bot cannot access that channel. Check the ID and bot permissions.")
                return
        await save_runtime_setting(
            session,
            key=LOG_CHANNEL_KEY,
            value=str(channel_id) if channel_id is not None else "",
            description="Admin event log channel ID",
            updated_by=admin.telegram_id,
        )

    set_admin_log_channel(bot, channel_id)
    if channel_id:
        enqueue_admin_log(bot, "✅ Admin log channel configured.")
        await message.answer(f"✅ Log channel set to <code>{channel_id}</code>.")
    else:
        await message.answer("✅ Admin log channel disabled.")


@router.message(Command("setcaption"))
async def cmd_setcaption(message: Message, command: CommandObject) -> None:
    """Set or disable the caption appended to or templating each delivered movie file."""
    if message.from_user is None:
        return
    value = (command.args or "").strip() if command else ""
    if not value:
        await message.answer(
            "Usage:\n"
            "<code>/setcaption {file_name}\n\nJOIN OUR CHANNEL</code>\n"
            "<code>/setcaption JOIN NOW : @CHANNEL</code>\n"
            "<code>/setcaption off</code>"
        )
        return
    if value.lower() == "off":
        value = ""
    if len(value) > 1024:
        await message.answer("Caption must be 1024 characters or fewer.")
        return
    async with get_session() as session:
        admin = await guard_admin(
            message, session, required_permission=AdminPermission.SETTINGS_MANAGE
        )
        if admin is None:
            return
        await save_runtime_setting(
            session, key=DELIVERY_CAPTION_KEY, value=value,
            description="Caption appended to or templating delivered movie files",
            updated_by=admin.telegram_id,
        )
    set_delivery_caption_override(value)
    enqueue_admin_log(message.bot, "📝 File delivery caption updated by an admin.")
    if not value:
        await message.answer("✅ File delivery caption disabled.")
    elif "{file_name}" in value:
        preview = value.replace("{file_name}", "Example.Movie.2026.1080p.mkv")
        await message.answer(
            "✅ File delivery caption template updated.\n\n"
            f"<b>Preview:</b>\n<pre>{html.escape(preview)}</pre>"
        )
    else:
        await message.answer("✅ File delivery caption updated.")


@router.message(Command("endcaption"))
async def cmd_endcaption(message: Message, command: CommandObject) -> None:
    """Set the separate plain-text message sent once after a complete file batch."""
    if message.from_user is None:
        return
    value = (command.args or "").strip() if command else ""
    if not value:
        await message.answer("Usage: <code>/endcaption your final message</code> or <code>/endcaption off</code>")
        return
    if value.lower() == "off":
        value = ""
    if len(value) > 4096:
        await message.answer("Final message must be 4096 characters or fewer.")
        return
    async with get_session() as session:
        admin = await guard_admin(
            message, session, required_permission=AdminPermission.SETTINGS_MANAGE
        )
        if admin is None:
            return
        await save_runtime_setting(
            session, key=END_CAPTION_KEY, value=value,
            description="Separate message sent after all movie files are delivered",
            updated_by=admin.telegram_id,
        )
    set_delivery_end_caption(value)
    enqueue_admin_log(message.bot, "📝 Post-delivery end caption updated by an admin.")
    await message.answer("✅ End caption updated." if value else "✅ End caption disabled.")


@broadcast_router.message(Command("broadcast"))
async def cmd_broadcast(message: Message, command: CommandObject) -> None:
    """Create a broadcast draft from command text or a replied-to message."""
    if message.from_user is None:
        return
    args = (command.args or "").strip() if command else ""
    replied = message.reply_to_message
    skip_count = 0
    if replied:
        try:
            skip_count = int(args) if args else 0
        except ValueError:
            await message.answer("When replying to a message, use <code>/broadcast</code> or <code>/broadcast 500</code> to skip the first 500 users.")
            return
        if not 0 <= skip_count <= 100_000:
            await message.answer("The optional skip count must be between 0 and 100000.")
            return
        text = (replied.text or replied.caption or "").strip()
    else:
        text = args
        if not text:
            await message.answer(
                "Send <code>/broadcast your announcement</code>, or reply to a message with <code>/broadcast</code>."
            )
            return
    if len(text) > 4096:
        await message.answer("Broadcast text must be 4096 characters or fewer.")
        return

    async with get_session() as session:
        admin = await guard_admin(
            message, session, required_permission=AdminPermission.SETTINGS_MANAGE
        )
        if admin is None:
            return
        created_by = admin.telegram_id

    source_chat_id: int | None = None
    source_message_id: int | None = None
    if replied:
        storage_channel_id = get_settings().STORAGE_CHANNEL_ID
        if not storage_channel_id:
            await message.answer("Broadcasting replied messages requires STORAGE_CHANNEL_ID to be configured.")
            return
        try:
            staged = await message.bot.copy_message(
                chat_id=storage_channel_id,
                from_chat_id=message.chat.id,
                message_id=replied.message_id,
            )
        except TelegramAPIError as exc:
            logger.warning("Could not stage broadcast message (%s)", type(exc).__name__)
            await message.answer(
                "I couldn't copy that message to the shared storage channel. Check that the main bot can post there."
            )
            return
        source_chat_id = storage_channel_id
        source_message_id = staged.message_id

    try:
        async with get_session() as session:
            job_id = await create_broadcast_draft(
                session,
                created_by=created_by,
                message_text=text,
                skip_count=skip_count,
                source_chat_id=source_chat_id,
                source_message_id=source_message_id,
            )
    except Exception:
        if source_chat_id is not None and source_message_id is not None:
            try:
                await message.bot.delete_message(source_chat_id, source_message_id)
            except TelegramAPIError:
                pass
        logger.exception("Could not create broadcast draft")
        await message.answer("⚠️ Couldn't create the broadcast preview. Please try again.")
        return

    keyboard = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="✅ Send to users", callback_data=f"broadcast:confirm:{job_id}"),
        InlineKeyboardButton(text="❌ Cancel", callback_data=f"broadcast:cancel:{job_id}"),
    ]])
    if source_chat_id is not None and source_message_id is not None:
        try:
            await message.bot.copy_message(
                chat_id=message.chat.id,
                from_chat_id=source_chat_id,
                message_id=source_message_id,
            )
        except TelegramAPIError as exc:
            logger.warning("Could not show staged broadcast preview (%s)", type(exc).__name__)
            async with get_session() as session:
                await cancel_broadcast_draft(session, job_id)
            try:
                await message.bot.delete_message(source_chat_id, source_message_id)
            except TelegramAPIError:
                pass
            await message.answer("I couldn't show a preview, so the broadcast draft was cancelled.")
            return
        preview_text = (
            "<b>Broadcast preview</b>\n"
            "The replied-to message is shown above.\n"
            f"Skip first: <b>{skip_count}</b> eligible user(s)\n\n"
            "Confirm to send through the active clone bot."
        )
    else:
        preview_text = (
            "<b>Broadcast preview</b>\n\n"
            f"{html.escape(text)}\n\n"
            "Confirm to send through the active clone bot."
        )
    await message.answer(preview_text, reply_markup=keyboard)


@broadcast_router.callback_query(F.data.startswith("broadcast:confirm:"))
async def callback_confirm_broadcast(query: CallbackQuery) -> None:
    if query.from_user is None or query.message is None:
        return
    job_id = query.data.rsplit(":", 1)[-1]
    try:
        async with get_session() as session:
            admin = await guard_admin(
                query, session, required_permission=AdminPermission.SETTINGS_MANAGE
            )
            if admin is None:
                return
            ok, detail, total = await confirm_broadcast(session, job_id)
    except IntegrityError:
        ok, detail, total = False, "Another broadcast started at the same time.", 0
    await query.answer(detail, show_alert=not ok)
    if not ok:
        return
    wake_broadcast_worker(query.bot)
    enqueue_admin_log(
        query.bot, f"📣 Broadcast queued by admin <code>{query.from_user.id}</code>; recipients: {total}."
    )
    await query.message.edit_text(
        f"📣 Broadcast queued for <b>{total}</b> recipient(s).\nLive progress will appear here."
    )
    await start_broadcast_status_monitor(
        query.bot,
        job_id,
        chat_id=query.message.chat.id,
        message_id=query.message.message_id,
    )


@broadcast_router.callback_query(F.data.startswith("broadcast:cancel:"))
async def callback_cancel_broadcast(query: CallbackQuery) -> None:
    if query.from_user is None or query.message is None:
        return
    job_id = query.data.rsplit(":", 1)[-1]
    source: tuple[int, int] | None = None
    async with get_session() as session:
        admin = await guard_admin(
            query, session, required_permission=AdminPermission.SETTINGS_MANAGE
        )
        if admin is None:
            return
        source = await get_broadcast_source(session, job_id)
        cancelled = await cancel_broadcast_draft(session, job_id)
    await query.answer("Draft cancelled." if cancelled else "This preview has expired.")
    if cancelled:
        await query.message.edit_text("Broadcast draft cancelled.")
        if source is not None:
            try:
                await query.bot.delete_message(chat_id=source[0], message_id=source[1])
            except TelegramAPIError as exc:
                logger.debug("Could not remove cancelled broadcast staging message (%s)", type(exc).__name__)


async def _change_broadcast_state(message: Message, target: str) -> None:
    if message.from_user is None:
        return
    async with get_session() as session:
        admin = await guard_admin(
            message, session, required_permission=AdminPermission.SETTINGS_MANAGE
        )
        if admin is None:
            return
        ok, detail, job_id = await set_broadcast_state(session, target)
    await message.answer(detail)
    if ok and target == "RUNNING":
        wake_broadcast_worker(message.bot)
    if ok:
        enqueue_admin_log(message.bot, f"📣 Broadcast state changed to <b>{target}</b> by an admin.")


@broadcast_router.message(Command("broadcast_pause"))
async def cmd_broadcast_pause(message: Message) -> None:
    await _change_broadcast_state(message, "PAUSED")


@broadcast_router.message(Command("broadcast_resume"))
async def cmd_broadcast_resume(message: Message) -> None:
    await _change_broadcast_state(message, "RUNNING")


@broadcast_router.message(Command("broadcast_cancel"))
async def cmd_broadcast_cancel(message: Message) -> None:
    await _change_broadcast_state(message, "CANCELLED")


@broadcast_router.message(Command("broadcast_status"))
async def cmd_broadcast_status(message: Message) -> None:
    if message.from_user is None:
        return
    async with get_session() as session:
        admin = await guard_admin(
            message, session, required_permission=AdminPermission.SETTINGS_MANAGE
        )
        if admin is None:
            return
        status = await get_broadcast_status(session)
    if status is None:
        await message.answer("No broadcast has been created yet.")
        return
    await message.answer(_broadcast_report(status, _broadcast_elapsed_seconds(status)))


@broadcast_router.message(Command("setskip"))
async def cmd_setskip(message: Message, command: CommandObject) -> None:
    """Skip the next N pending recipients on a paused campaign."""
    if message.from_user is None:
        return
    try:
        count = int((command.args or "").strip()) if command else 0
    except ValueError:
        count = 0
    async with get_session() as session:
        admin = await guard_admin(
            message, session, required_permission=AdminPermission.SETTINGS_MANAGE
        )
        if admin is None:
            return
        ok, detail, _ = await skip_pending_recipients(session, count)
    await message.answer(detail)
