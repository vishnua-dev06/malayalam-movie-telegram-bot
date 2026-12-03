"""Force Subscription handlers — request-to-join flow & admin configuration."""

from __future__ import annotations

import html
import json
from datetime import datetime, timedelta, timezone
from typing import Any

from aiogram import F, Router
from aiogram.exceptions import TelegramAPIError
from aiogram.filters import Command
from aiogram.filters.command import CommandObject
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, ChatJoinRequest, Message
from sqlalchemy import select, update

from app.core.constants import AdminPermission
from app.core.guards import guard_admin
from app.core.logging import get_logger
from app.database.connection import get_session
from app.database.models.fsub import FSubPendingRequest
from app.keyboards.subscription import (
    build_fsub_keyboard,
    build_fsub_prompt_text,
)
from app.services import admin_service, subscription_service
from app.services.fsub_request_service import (
    confirm_join_request,
    create_continuation_job,
    delete_pending_prompts,
    edit_pending_prompts,
    ensure_pending_request,
    get_active_session,
    get_all_fsub_message_ids,
    get_continuation_queue_status,
    get_user_fsub_state,
    store_original_request,
)
from app.services.subscription_service import FSubChannel

logger = get_logger(__name__)
router = Router(name="subscription")
admin_router = Router(name="subscription_admin")


# ==============================================================================
# chat_join_request Handler
# ==============================================================================


@router.chat_join_request()
async def handle_chat_join_request(event: ChatJoinRequest, state: FSMContext) -> None:
    """Confirm join request and create continuation job for crash-safe resume.

    Design:
    - After all channels confirmed, create a continuation job in the same transaction.
    - The job is claimed by the background worker for processing the original request.
    - Session is NOT marked COMPLETED before the job is successfully processed.
    - If worker crashes, the job remains in READY state and can be retried.
    - Duplicate processing prevented by idempotency keys and database constraints.
    - The handler only creates the job; the background worker handles resume.
    """
    if event.from_user is None:
        return
    user_id, channel_id = event.from_user.id, event.chat.id
    job_created = False
    try:
        async with get_session() as session:
            channels = await subscription_service.get_configured_channels(session)
            if channel_id not in {ch.channel_id for ch in channels}:
                return
            session_id = await get_active_session(session, user_id)
            if not session_id:
                return
            changed = await confirm_join_request(session, user_id, channel_id, {}, session_id, commit=False)
            if not changed:
                return
            matched_channel = next((ch for ch in channels if ch.channel_id == channel_id), None)
            if matched_channel is not None:
                await subscription_service.maybe_rotate_fsub_channel(
                    session, matched_channel.slot, channel_id
                )
            # Check if all channel requirements for this session are now satisfied.
            # Only the sentinel row (channel_id == 0) tracks the overall session state.
            requirements = (await session.execute(select(FSubPendingRequest).where(
                FSubPendingRequest.telegram_id == user_id, FSubPendingRequest.session_id == session_id,
                FSubPendingRequest.channel_id != 0, FSubPendingRequest.completed_at.is_(None),
            ))).scalars().all()
            if not requirements:
                return
            pending_channel_ids = {
                row.channel_id for row in requirements if row.state != "CONFIRMED"
            }
            if pending_channel_ids:
                # Keep a single request button visible. Once this request is
                # recorded, replace it with the next required channel.
                next_channel = next(
                    (ch for ch in channels if ch.channel_id in pending_channel_ids),
                    None,
                )
                prompt_ids = await get_all_fsub_message_ids(
                    session, user_id, session_id
                )
                if next_channel and prompt_ids:
                    await _advance_fsub_prompt(
                        event.bot, user_id, prompt_ids, next_channel
                    )
                return
            # All channels confirmed. Create continuation job atomically.
            # The job captures the original_request from the sentinel row so it can be
            # resumed after a crash. The background worker will process it and mark the
            # session COMPLETED only after successful processing.
            sentinel = (await session.execute(select(FSubPendingRequest).where(
                FSubPendingRequest.telegram_id == user_id, FSubPendingRequest.session_id == session_id,
                FSubPendingRequest.channel_id == 0, FSubPendingRequest.completed_at.is_(None),
            ))).scalar_one_or_none()
            original_request = None
            if sentinel and sentinel.original_request:
                try:
                    original_request = json.loads(sentinel.original_request)
                except (TypeError, json.JSONDecodeError):
                    original_request = None
            # If we have an original_request, create a continuation job.
            # If not (no original text was saved), skip continuation but still clean up.
            if original_request:
                await create_continuation_job(
                    session,
                    user_id,
                    session_id,
                    original_request,
                    {row.channel_id for row in requirements},
                    commit=False,
                )
                job_created = True
                # Do NOT mark the sentinel COMPLETED here; the worker will do that
                # after successfully processing the original request.
                # Delete pending prompts so they aren't left around.
                ids = await get_all_fsub_message_ids(session, user_id, session_id)
                await delete_pending_prompts(event.bot, user_id, ids)
            else:
                # No original request to resume; clean up prompts and return.
                ids = await get_all_fsub_message_ids(session, user_id, session_id)
                await delete_pending_prompts(event.bot, user_id, ids)
                return
        # Signal only after get_session has committed the job. Waking earlier
        # could let the worker query before this transaction becomes visible.
        if job_created:
            from app.services.fsub_worker import wake_continuation_worker

            wake_continuation_worker(event.bot)
    except Exception:
        logger.exception("Error handling chat_join_request for user=%s channel=%s", user_id, channel_id)


async def _advance_fsub_prompt(
    bot, telegram_id: int, message_ids: list[int], channel: FSubChannel
) -> None:
    """Replace the current prompt with the next single required channel button."""
    text = build_fsub_prompt_text(
        [channel], missing_channels=[channel], is_retry=True
    )
    keyboard = build_fsub_keyboard([channel], telegram_id)
    for message_id in message_ids:
        try:
            await bot.edit_message_text(
                chat_id=telegram_id,
                message_id=message_id,
                text=text,
                reply_markup=keyboard,
            )
        except Exception:
            logger.exception(
                "Failed advancing FSub prompt user=%s message_id=%s channel=%s",
                telegram_id,
                message_id,
                channel.channel_id,
            )


async def _delete_fsub_prompts(
    session, bot, telegram_id: int, session_id: str
) -> None:
    """Delete FSub prompt messages when all channels are satisfied."""
    try:
        message_ids = await get_all_fsub_message_ids(session, telegram_id, session_id)
        if message_ids:
            await delete_pending_prompts(bot, telegram_id, message_ids)
    except Exception as exc:
        logger.warning("Error deleting FSub prompts: %s", exc)


async def _edit_fsub_prompts(
    bot,
    telegram_id: int,
    message_ids: list[int],
) -> None:
    """Edit FSub prompt messages as fallback. Pass bot explicitly."""
    try:
        await edit_pending_prompts(bot, telegram_id, message_ids, "✅ <b>Subscription Verified!</b>")
    except Exception as exc:
        logger.warning("Error editing FSub prompts: %s", exc)


async def _resume_user_request(bot, telegram_id: int, original_request: dict[str, Any]) -> None:
    """Replay the saved user action against its saved FSM navigation state."""
    text = (original_request.get("text") or "").strip()
    try:
        storage = getattr(bot, "_fsub_storage", None)
        if storage is None:
            raise RuntimeError("FSub continuation storage is unavailable")
        from aiogram.fsm.context import FSMContext
        from aiogram.fsm.storage.base import StorageKey
        from aiogram.types import Message, Chat, User
        from app.keyboards.navigation import (
            BTN_BACK,
            BTN_CANCEL,
            BTN_GO_BACK,
            BTN_HOW_TO_DOWNLOAD,
            BTN_MAIN_MENU,
            BTN_MALAYALAM_DUBBED,
            BTN_MALAYALAM_LATEST,
            BTN_MOVIE_REQUEST,
            BTN_NEXT_PAGE,
            BTN_PREV_PAGE,
        )
        fake = Message(
            message_id=int(original_request.get("message_id") or 1),
            date=datetime.now(timezone.utc),
            chat=Chat(id=telegram_id, type="private"),
            from_user=User(
                id=telegram_id,
                is_bot=False,
                first_name=original_request.get("first_name") or "User",
                username=original_request.get("username"),
            ),
            text=text,
        ).as_(bot)
        fsm = FSMContext(storage=storage, key=StorageKey(bot_id=bot.id, chat_id=telegram_id, user_id=telegram_id))
        saved_state = original_request.get("fsm_state")
        saved_data = original_request.get("fsm_data") or {}
        if saved_state:
            await fsm.set_state(saved_state)
            await fsm.set_data(saved_data)
            from app.states.movie_request import MovieRequestStates
            from app.handlers.movie_request import (
                handle_request_title, handle_request_year, handle_request_language,
                handle_request_details_and_submit,
            )
            if saved_state == MovieRequestStates.waiting_for_title.state:
                await handle_request_title(fake, fsm)
                return
            if saved_state == MovieRequestStates.waiting_for_year.state:
                await handle_request_year(fake, fsm)
                return
            if saved_state == MovieRequestStates.waiting_for_language.state:
                await handle_request_language(fake, fsm)
                return
            if saved_state == MovieRequestStates.waiting_for_details.state:
                await handle_request_details_and_submit(fake, fsm)
                return

            from app.states.catalogue import CatalogueStates
            if saved_state == CatalogueStates.BROWSING_YEAR.state:
                from app.handlers.years import (
                    handle_year_selection,
                    handle_year_pagination,
                    handle_years_go_back,
                )
                if text in {BTN_GO_BACK, BTN_BACK, BTN_MAIN_MENU, BTN_CANCEL}:
                    await handle_years_go_back(fake, fsm)
                elif text in {BTN_PREV_PAGE, BTN_NEXT_PAGE}:
                    await handle_year_pagination(fake, fsm)
                else:
                    # For example, replay the tapped "2026" using the saved
                    # displayed_years map and category context.
                    await handle_year_selection(fake, fsm)
                return

            if saved_state == CatalogueStates.BROWSING_MOVIES.state:
                from app.handlers.movies import (
                    handle_movie_selection,
                    handle_movies_back_to_years,
                    handle_movies_main_menu,
                    handle_movies_pagination,
                )
                if text in {BTN_MAIN_MENU, BTN_CANCEL}:
                    await handle_movies_main_menu(fake, fsm)
                elif text in {BTN_GO_BACK, BTN_BACK}:
                    await handle_movies_back_to_years(fake, fsm)
                elif text in {BTN_PREV_PAGE, BTN_NEXT_PAGE}:
                    await handle_movies_pagination(fake, fsm)
                else:
                    await handle_movie_selection(fake, fsm)
                return

            if saved_state == CatalogueStates.HOW_TO_DOWNLOAD.state:
                if text not in {
                    BTN_MALAYALAM_LATEST,
                    BTN_MALAYALAM_DUBBED,
                    BTN_MOVIE_REQUEST,
                }:
                    from app.handlers.menu import (
                        handle_how_to_download_back,
                        handle_how_to_download_invalid,
                    )
                    if text in {BTN_GO_BACK, BTN_BACK, BTN_MAIN_MENU, BTN_CANCEL}:
                        await handle_how_to_download_back(fake, fsm)
                    else:
                        await handle_how_to_download_invalid(fake, fsm)
                    return
        if text == BTN_MALAYALAM_LATEST:
            from app.handlers.menu import menu_malayalam_latest
            await menu_malayalam_latest(fake, fsm)
        elif text == BTN_MALAYALAM_DUBBED:
            from app.handlers.menu import menu_malayalam_dubbed
            await menu_malayalam_dubbed(fake, fsm)
        elif text == BTN_MOVIE_REQUEST:
            from app.handlers.movie_request import start_movie_request
            await start_movie_request(fake, fsm)
        elif text == BTN_HOW_TO_DOWNLOAD:
            from app.handlers.menu import menu_how_to_download
            await menu_how_to_download(fake, fsm)
        elif text in {BTN_GO_BACK, BTN_BACK, BTN_MAIN_MENU, BTN_CANCEL}:
            from app.handlers.menu import menu_idle_back_or_cancel
            await menu_idle_back_or_cancel(fake, fsm)
        else:
            # Try text-based movie search for normal text like "Premalu"
            await _handle_text_movie_search(fake, fsm, text)
    except Exception:
        logger.exception("Failed to resume FSub action for user=%s", telegram_id)
        raise


async def _handle_text_movie_search(message: Message, state: FSMContext, query: str) -> None:
    """Resume a typed movie search using the normal paginated search flow."""
    from app.handlers.movies import show_search_results

    await show_search_results(message, state, query, page=1)


# User FSub Prompt Sending Helper
# ==============================================================================


async def send_fsub_prompt(
    message: Message,
    channels: list[FSubChannel],
    *,
    missing_channels: list[FSubChannel] | None = None,
    is_retry: bool = False,
    api_error: bool = False,
    original_text: str | None = None,
    original_state: str | None = None,
    original_state_data: dict[str, Any] | None = None,
) -> None:
    """Send the Force Subscription request-to-join prompt to a user."""
    if message.from_user is None:
        return

    text = build_fsub_prompt_text(
        channels,
        missing_channels=missing_channels,
        is_retry=is_retry,
        api_error=api_error,
    )
    required_channels = missing_channels if missing_channels is not None else channels
    # Show only the next required channel. All missing requirements are still
    # persisted below so continuation waits until every request is received.
    visible_channels = required_channels[:1]
    markup = build_fsub_keyboard(visible_channels, message.from_user.id)
    msg = await message.answer(text, reply_markup=markup)

    session_id = f"fsub_{message.from_user.id}_{int(datetime.now(timezone.utc).timestamp() * 1000000)}"
    original_request = {"type": "menu_action", "text": (original_text if original_text is not None else (message.text or "")).strip(),
        "message_id": message.message_id, "username": message.from_user.username,
        "first_name": message.from_user.first_name, "session_id": session_id,
        "fsm_state": original_state, "fsm_data": original_state_data or {}}
    required = required_channels
    try:
        async with get_session() as session:
            await store_original_request(session, message.from_user.id, session_id, original_request)
            for channel in required:
                await ensure_pending_request(session, message.bot, message.from_user.id, channel.channel_id,
                    {"fsub_request_message_id": msg.message_id}, session_id)
    except Exception:
        logger.exception("Failed to persist FSub session for user=%s", message.from_user.id)
        try:
            await message.bot.delete_message(chat_id=message.chat.id, message_id=msg.message_id)
        except TelegramAPIError:
            pass
        await message.answer("⚠️ Could not save your subscription session. Please try again.")


# ==============================================================================
# Admin Commands — Force Subscribe Configuration (OWNER / SETTINGS_MANAGE)
# ==============================================================================


async def _handle_set_fsub(message: Message, slot: int, command: CommandObject) -> None:
    if message.from_user is None:
        return

    raw_arg = (command.args or "").strip() if command else ""
    logger.debug(
        "_handle_set_fsub: user_id=%s, slot=%s, command=%r, args=%r, raw_text=%r",
        message.from_user.id,
        slot,
        command.command if command else None,
        command.args if command else None,
        message.text,
    )

    if not raw_arg:
        await message.answer(
            f"ℹ️ <b>Usage:</b> <code>/fsub{slot} -1001234567890</code>\n\n"
            "Provide the Telegram channel ID. Make sure the bot is an administrator in that channel."
        )
        return

    raw_channel_id = raw_arg
    bot = message.bot
    if bot is None:
        await message.answer("❌ Bot instance unavailable.")
        return

    async with get_session() as session:
        admin = await guard_admin(
            message, session, required_permission=AdminPermission.SETTINGS_MANAGE
        )
        if admin is None:
            return

        ok, msg, channel = await subscription_service.configure_fsub_channel(
            session=session,
            bot=bot,
            slot=slot,
            raw_channel_id=raw_channel_id,
            actor_telegram_id=admin.telegram_id,
        )

    if not ok or channel is None:
        await message.answer(f"❌ {html.escape(msg)}")
        return

    await message.answer(
        f"✅ <b>Force Subscribe Channel {slot} Configured</b>\n\n"
        f"📛 <b>Title:</b> {html.escape(channel.title)}\n"
        f"🆔 <b>Channel ID:</b> <code>{channel.channel_id}</code>\n"
        f"🔗 <b>Join URL:</b> {html.escape(channel.invite_url)}"
    )


async def _handle_remove_fsub(message: Message, slot: int) -> None:
    if message.from_user is None:
        return

    async with get_session() as session:
        admin = await guard_admin(
            message, session, required_permission=AdminPermission.SETTINGS_MANAGE
        )
        if admin is None:
            return

        ok, msg = await subscription_service.remove_fsub_channel(
            session=session,
            slot=slot,
            actor_telegram_id=admin.telegram_id,
        )

    prefix = "✅" if ok else "ℹ️"
    await message.answer(f"{prefix} {html.escape(msg)}")


@admin_router.message(Command("fsub1"))
async def cmd_fsub1(message: Message, command: CommandObject) -> None:
    """Configure mandatory Force Subscribe Channel 1."""
    await _handle_set_fsub(message, slot=1, command=command)


@admin_router.message(Command("fsub2"))
async def cmd_fsub2(message: Message, command: CommandObject) -> None:
    """Configure mandatory Force Subscribe Channel 2."""
    await _handle_set_fsub(message, slot=2, command=command)


async def _handle_set_secondary_fsub(message: Message, slot: int, command: CommandObject) -> None:
    if message.from_user is None or message.bot is None:
        return
    raw_arg = (command.args or "").strip() if command else ""
    if not raw_arg:
        await message.answer(f"Usage: <code>/2sub{slot} -1001234567890</code>")
        return
    async with get_session() as session:
        admin = await guard_admin(message, session, required_permission=AdminPermission.SETTINGS_MANAGE)
        if admin is None:
            return
        ok, result, channel = await subscription_service.configure_secondary_fsub_channel(
            session, message.bot, slot, raw_arg, admin.telegram_id
        )
    if not ok or channel is None:
        await message.answer(f"❌ {html.escape(result)}")
        return
    await message.answer(
        f"✅ <b>Fallback channel for slot {slot} set</b>\n"
        f"📛 {html.escape(channel.title)} (<code>{channel.channel_id}</code>)\n"
        f"🔗 {html.escape(channel.invite_url)}"
    )


async def _handle_set_fsub_threshold(message: Message, slot: int, command: CommandObject) -> None:
    if message.from_user is None:
        return
    raw_arg = (command.args or "").strip() if command else ""
    try:
        threshold = int(raw_arg)
    except ValueError:
        await message.answer(f"Usage: <code>/setcount{slot} 100</code>")
        return
    async with get_session() as session:
        admin = await guard_admin(message, session, required_permission=AdminPermission.SETTINGS_MANAGE)
        if admin is None:
            return
        ok, result = await subscription_service.set_fsub_request_threshold(
            session, slot, threshold, admin.telegram_id
        )
    await message.answer(("✅ " if ok else "❌ ") + html.escape(result))


@admin_router.message(Command("2sub1"))
async def cmd_2sub1(message: Message, command: CommandObject) -> None:
    await _handle_set_secondary_fsub(message, 1, command)


@admin_router.message(Command("2sub2"))
async def cmd_2sub2(message: Message, command: CommandObject) -> None:
    await _handle_set_secondary_fsub(message, 2, command)


@admin_router.message(Command("setcount1"))
async def cmd_setcount1(message: Message, command: CommandObject) -> None:
    await _handle_set_fsub_threshold(message, 1, command)


@admin_router.message(Command("setcount2"))
async def cmd_setcount2(message: Message, command: CommandObject) -> None:
    await _handle_set_fsub_threshold(message, 2, command)


@admin_router.message(Command("autofilter"))
async def cmd_autofilter(message: Message, command: CommandObject) -> None:
    """Enable or disable private text-to-catalogue search."""
    if message.from_user is None:
        return
    value = (command.args or "").strip().lower() if command else ""
    if value not in {"on", "off"}:
        await message.answer("Usage: <code>/autofilter on</code> or <code>/autofilter off</code>")
        return
    enabled = value == "on"
    async with get_session() as session:
        admin = await guard_admin(message, session, required_permission=AdminPermission.SETTINGS_MANAGE)
        if admin is None:
            return
        await subscription_service.set_auto_filter_enabled(session, enabled, admin.telegram_id)
    await message.answer(f"✅ Private text movie search {'enabled' if enabled else 'disabled'}.")


@admin_router.message(Command("unfsub1"))
async def cmd_unfsub1(message: Message) -> None:
    """Remove Force Subscribe Channel 1."""
    await _handle_remove_fsub(message, slot=1)


@admin_router.message(Command("unfsub2"))
async def cmd_unfsub2(message: Message) -> None:
    """Remove Force Subscribe Channel 2."""
    await _handle_remove_fsub(message, slot=2)


@admin_router.message(Command("fsubstatus"))
async def cmd_fsubstatus(message: Message) -> None:
    """Show current Force Subscribe configuration status."""
    if message.from_user is None:
        return

    async with get_session() as session:
        admin = await guard_admin(
            message, session, required_permission=AdminPermission.SETTINGS_MANAGE
        )
        if admin is None:
            return

        channels = await subscription_service.get_configured_channels(session)
        auto_filter_enabled = await subscription_service.get_auto_filter_enabled(session)
        settings_rows = (
            await session.execute(
                select(subscription_service.Setting).where(
                    subscription_service.Setting.key.like("fsub_channel_%")
                )
            )
        ).scalars().all()
        setting_values = {row.key: row.value or "" for row in settings_rows}

    if not channels:
        await message.answer(
            "📢 <b>Force Subscribe Status</b>\n\n"
            "🟢 <b>Status:</b> Inactive (no mandatory channels configured)\n\n"
            "Use <code>/fsub1 <channel_id></code> or <code>/fsub2 <channel_id></code> to configure."
        )
        return

    lines = [
        "📢 <b>Force Subscribe Status</b>\n",
        f"🟢 <b>Status:</b> Active ({len(channels)} channel(s) required)\n",
        f"🔎 <b>Private text search:</b> {'enabled' if auto_filter_enabled else 'disabled'}\n",
    ]
    for ch in channels:
        secondary_id = setting_values.get(f"fsub_channel_{ch.slot}_secondary_id", "")
        threshold = setting_values.get(f"fsub_channel_{ch.slot}_request_threshold", "")
        lines.append(
            f"<b>Channel {ch.slot}:</b>\n"
            f"• <b>Title:</b> {html.escape(ch.title)}\n"
            f"• <b>ID:</b> <code>{ch.channel_id}</code>\n"
            f"• <b>Join URL:</b> {html.escape(ch.invite_url)}\n"
            f"• <b>Fallback:</b> <code>{html.escape(secondary_id) if secondary_id else 'not set'}</code>\n"
            f"• <b>Rotation threshold:</b> {html.escape(threshold) if threshold else 'disabled'}\n"
        )
    lines.append(
        "Configure fallback with <code>/2sub1</code> or <code>/2sub2</code>, "
        "and threshold with <code>/setcount1</code> or <code>/setcount2</code>."
    )
    lines.append("Toggle text search with <code>/autofilter on</code> or <code>/autofilter off</code>.")
    await message.answer("\n".join(lines))


@admin_router.message(Command("fsubqueue"))
async def cmd_fsubqueue(message: Message) -> None:
    """Show continuation queue health to admins with settings access."""
    if message.from_user is None:
        return
    async with get_session() as session:
        admin = await guard_admin(
            message, session, required_permission=AdminPermission.SETTINGS_MANAGE
        )
        if admin is None:
            return
        status = await get_continuation_queue_status(session)
        channels = await subscription_service.get_configured_channels(session)
        settings_rows = (
            await session.execute(
                select(subscription_service.Setting).where(
                    subscription_service.Setting.key.like("fsub_channel_%")
                )
            )
        ).scalars().all()
        setting_values = {row.key: row.value or "" for row in settings_rows}
        request_counts = await subscription_service.get_fsub_request_counts(
            session, {channel.channel_id for channel in channels}
        )

    age = status["oldest_ready_age_seconds"]
    if age is None:
        oldest_text = "none"
    elif age < 60:
        oldest_text = f"{age}s"
    elif age < 3600:
        oldest_text = f"{age // 60}m {age % 60}s"
    else:
        oldest_text = f"{age // 3600}h {(age % 3600) // 60}m"
    lines = ["📊 <b>Force Subscribe Channels Status</b> 📊", ""]
    if not channels:
        lines.append("No mandatory FSub channels are configured.")
    for channel in channels:
        prefix = f"fsub_channel_{channel.slot}"
        threshold = setting_values.get(f"{prefix}_request_threshold") or "None"
        secondary_title = setting_values.get(f"{prefix}_secondary_title", "").strip()
        secondary_id = setting_values.get(f"{prefix}_secondary_id", "").strip()
        secondary = (
            f"{html.escape(secondary_title)} (<code>{html.escape(secondary_id)}</code>)"
            if secondary_id
            else "Not Set"
        )
        lines.extend([
            f"─── <b>Channel {channel.slot}</b> ───",
            f"🆔 Chat ID: <code>{channel.channel_id}</code>",
            f"📝 Chat Name: {html.escape(channel.title)}",
            f'🔗 Invite Link: <a href="{html.escape(channel.invite_url, quote=True)}">Click Here</a>',
            f"👥 Total Requests: {request_counts.get(channel.channel_id, 0)}",
            f"📊 Count Threshold: {html.escape(threshold)}",
            f"🔄 Secondary Channel: {secondary}",
            "",
        ])
    lines.extend([
        "📊 <b>Continuation Queue</b>",
        f"🟡 Ready: <b>{status['READY']}</b>",
        f"🔵 Processing: <b>{status['PROCESSING']}</b>",
        f"✅ Completed: <b>{status['COMPLETED']}</b>",
        f"🔴 Failed: <b>{status['FAILED']}</b>",
        f"⏱ Oldest ready job: <b>{oldest_text}</b>",
    ])
    await message.answer("\n".join(lines))
