"""Admin controls for logs, broadcasts, and delivered-file captions."""

from __future__ import annotations

import html

from aiogram import F, Router
from aiogram.exceptions import TelegramAPIError
from aiogram.filters import Command
from aiogram.filters.command import CommandObject
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message
from sqlalchemy.exc import IntegrityError

from app.core.constants import AdminPermission
from app.core.guards import guard_admin
from app.core.logging import get_logger
from app.database.connection import get_session
from app.services import admin_service
from app.services.broadcast_service import (
    cancel_broadcast_draft,
    confirm_broadcast,
    create_broadcast_draft,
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


def _bot(message: Message):
    return getattr(message, "bot", None)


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
    """Set or disable the caption appended to each delivered movie file."""
    if message.from_user is None:
        return
    value = (command.args or "").strip() if command else ""
    if not value:
        await message.answer("Usage: <code>/setcaption your caption</code> or <code>/setcaption off</code>")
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
            description="Caption appended to delivered movie files",
            updated_by=admin.telegram_id,
        )
    set_delivery_caption_override(value)
    enqueue_admin_log(message.bot, "📝 File delivery caption updated by an admin.")
    await message.answer("✅ File delivery caption updated." if value else "✅ File delivery caption disabled.")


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


@router.message(Command("broadcast"))
async def cmd_broadcast(message: Message, command: CommandObject) -> None:
    """Create a text broadcast draft and require explicit confirmation."""
    if message.from_user is None:
        return
    text = (command.args or "").strip() if command else ""
    if not text:
        await message.answer("Usage: <code>/broadcast your announcement</code>")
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
        job_id = await create_broadcast_draft(
            session, created_by=admin.telegram_id, message_text=text
        )
    keyboard = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="✅ Send to users", callback_data=f"broadcast:confirm:{job_id}"),
        InlineKeyboardButton(text="❌ Cancel", callback_data=f"broadcast:cancel:{job_id}"),
    ]])
    await message.answer(
        "<b>Broadcast preview</b>\n\n"
        f"{html.escape(text)}\n\n"
        "Confirm to send this announcement to all unblocked bot users.",
        reply_markup=keyboard,
    )


@router.callback_query(F.data.startswith("broadcast:confirm:"))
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
    await query.message.edit_text(f"📣 Broadcast queued for <b>{total}</b> recipient(s).")


@router.callback_query(F.data.startswith("broadcast:cancel:"))
async def callback_cancel_broadcast(query: CallbackQuery) -> None:
    if query.from_user is None or query.message is None:
        return
    job_id = query.data.rsplit(":", 1)[-1]
    async with get_session() as session:
        admin = await guard_admin(
            query, session, required_permission=AdminPermission.SETTINGS_MANAGE
        )
        if admin is None:
            return
        cancelled = await cancel_broadcast_draft(session, job_id)
    await query.answer("Draft cancelled." if cancelled else "This preview has expired.")
    if cancelled:
        await query.message.edit_text("Broadcast draft cancelled.")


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


@router.message(Command("broadcast_pause"))
async def cmd_broadcast_pause(message: Message) -> None:
    await _change_broadcast_state(message, "PAUSED")


@router.message(Command("broadcast_resume"))
async def cmd_broadcast_resume(message: Message) -> None:
    await _change_broadcast_state(message, "RUNNING")


@router.message(Command("broadcast_cancel"))
async def cmd_broadcast_cancel(message: Message) -> None:
    await _change_broadcast_state(message, "CANCELLED")


@router.message(Command("broadcast_status"))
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
    await message.answer(
        f"📣 <b>Broadcast {html.escape(status['status'])}</b>\n"
        f"Total: {status['total']} | Sent: {status['sent']} | Pending: {status['pending']}\n"
        f"Blocked: {status['blocked']} | Failed: {status['failed']} | Skipped: {status['skipped']}"
    )


@router.message(Command("setskip"))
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
