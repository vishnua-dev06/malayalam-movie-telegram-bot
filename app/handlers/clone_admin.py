"""Private owner controls for registering and managing public clone bots."""

from __future__ import annotations

import html

from aiogram import Bot, Router
from aiogram.enums import ChatType
from aiogram.exceptions import TelegramAPIError
from aiogram.filters import Command, StateFilter
from aiogram.filters.command import CommandObject
from aiogram.fsm.context import FSMContext
from aiogram.types import Message
from sqlalchemy import select

from app.core.config import get_settings
from app.core.constants import AdminPermission
from app.core.logging import get_logger
from app.database.connection import get_session
from app.database.models.admin import Admin
from app.database.models.settings import Setting
from app.states.clone import CloneRegistration
from app.services.clone_service import (
    activate_clone,
    deactivate_active_clone,
    find_clone_by_username,
    list_clones,
    register_clone_token,
)
from app.utils.validators import is_valid_bot_token

logger = get_logger(__name__)
router = Router(name="clone_admin")


@router.message(Command("clone"))
async def cmd_clone(message: Message, command: CommandObject, state: FSMContext) -> None:
    """Ask the authorized owner to provide a clone token in the next message."""
    if message.from_user is None or message.bot is None:
        return
    if message.chat.type != ChatType.PRIVATE:
        return
    async with get_session() as session:
        admin = (await session.execute(
            select(Admin).where(
                Admin.telegram_id == message.from_user.id,
                Admin.is_active.is_(True),
            )
        )).scalar_one_or_none()
        if admin is None or not admin.has_permission(AdminPermission.CLONES_MANAGE):
            return

    if command.args:
        try:
            await message.delete()
        except TelegramAPIError:
            pass
        await message.answer(
            "For safety, do not put a bot token in the /clone command. Send /clone by itself, "
            "then send the token as the next private message."
        )
        return

    settings = get_settings()
    if not settings.TOKEN_ENCRYPTION_KEY:
        await message.answer("Clone registration is unavailable: set TOKEN_ENCRYPTION_KEY in the bot configuration first.")
        return
    await state.set_state(CloneRegistration.waiting_for_token)
    await message.answer(
        "Send the new bot's token in your next private message. I will delete that message "
        "before validating it and store the token encrypted. Never send your main bot token.\n\n"
        "Use /cancel to stop."
    )


@router.message(Command("cancel"), StateFilter(CloneRegistration.waiting_for_token))
async def cancel_clone_registration(message: Message, state: FSMContext) -> None:
    await state.clear()
    await message.answer("Clone registration cancelled.")


@router.message(StateFilter(CloneRegistration.waiting_for_token))
async def receive_clone_token(message: Message, state: FSMContext) -> None:
    """Delete and validate the supplied token, then persist it encrypted."""
    if message.from_user is None or message.bot is None or message.chat.type != ChatType.PRIVATE:
        return

    token = (message.text or "").strip()
    try:
        await message.delete()
    except TelegramAPIError:
        await state.clear()
        await message.answer(
            "I could not delete that message, so I did not use or save the token. "
            "Please delete it manually, then start again with /clone."
        )
        return

    # Clear the FSM before any network/database work. The plaintext token is
    # held only in this handler's local variable and is never logged or echoed.
    await state.clear()

    # Re-check authorization at token receipt; an admin may have been disabled
    # after starting the conversation. Delete first so a revoked user's token
    # is still removed from the chat, but never validate or persist it.
    async with get_session() as session:
        admin = (await session.execute(
            select(Admin).where(
                Admin.telegram_id == message.from_user.id,
                Admin.is_active.is_(True),
            )
        )).scalar_one_or_none()
        if admin is None or not admin.has_permission(AdminPermission.CLONES_MANAGE):
            await message.answer("Clone access is no longer enabled for your account. The token was not used.")
            return

    if not is_valid_bot_token(token):
        await message.answer("That does not look like a valid Telegram bot token. Start again with /clone.")
        return

    clone_bot: Bot | None = None
    try:
        clone_bot = Bot(token=token)
        clone_info = await clone_bot.get_me()
        main_info = await message.bot.get_me()
        if clone_info.id == main_info.id:
            await message.answer("That is the main bot's token. Use a different bot token for the clone.")
            return
        settings = get_settings()
        async with get_session() as session:
            admin = (await session.execute(
                select(Admin).where(
                    Admin.telegram_id == message.from_user.id,
                    Admin.is_active.is_(True),
                )
            )).scalar_one_or_none()
            if admin is None or not admin.has_permission(AdminPermission.CLONES_MANAGE):
                return
            row, _created = await register_clone_token(
                session,
                bot_id=clone_info.id,
                username=clone_info.username,
                display_name=clone_info.first_name or "Malayalam Movie Bot Clone",
                token=token,
                created_by_admin_id=admin.id,
                encryption_key=settings.TOKEN_ENCRYPTION_KEY,
            )
            clone_id = row.id

        await message.answer(
            f"✅ Clone @{html.escape(clone_info.username or str(clone_info.id))} registered as standby.\n"
            "Add it as an administrator to the storage and FSub channels, then use "
            f"<code>/cloneactivate @{html.escape(clone_info.username or '')}</code> when ready.",
        )
        logger.info("Clone token registered (clone_id=%s)", clone_id)
    except TelegramAPIError:
        logger.warning("Clone token validation failed due to Telegram API error")
        await message.answer("Telegram could not validate that bot token. Check it in BotFather and try /clone again.")
    except Exception as exc:
        logger.error("Clone registration failed (%s)", type(exc).__name__)
        await message.answer("Clone registration failed. The token was not displayed; start again with /clone.")
    finally:
        if clone_bot is not None:
            await clone_bot.session.close()


@router.message(Command("clones"))
async def cmd_clones(message: Message) -> None:
    if message.from_user is None:
        return
    async with get_session() as session:
        admin = (await session.execute(
            select(Admin).where(Admin.telegram_id == message.from_user.id, Admin.is_active.is_(True))
        )).scalar_one_or_none()
        if admin is None or not admin.has_permission(AdminPermission.CLONES_MANAGE):
            return
        clones = await list_clones(session)
    if not clones:
        await message.answer("No clones registered. Use /clone to create one.")
        return
    lines = ["<b>Clone bots</b>"]
    for clone in clones:
        status = "🟢 active" if clone.is_active else "⚪ standby"
        handle = f"@{html.escape(clone.bot_username)}" if clone.bot_username else html.escape(clone.display_name or str(clone.id))
        lines.append(f"• {handle} — {status}")
    await message.answer("\n".join(lines))


@router.message(Command("cloneactivate"))
async def cmd_clone_activate(message: Message, command: CommandObject) -> None:
    if message.from_user is None:
        return
    username = (command.args or "").strip()
    if not username:
        await message.answer("Usage: <code>/cloneactivate @botusername</code>")
        return
    async with get_session() as session:
        admin = (await session.execute(
            select(Admin).where(Admin.telegram_id == message.from_user.id, Admin.is_active.is_(True))
        )).scalar_one_or_none()
        if admin is None or not admin.has_permission(AdminPermission.CLONES_MANAGE):
            return
        clone = await find_clone_by_username(session, username)
        if clone is None:
            await message.answer("That clone is not registered. Create it with /clone first.")
            return
        settings = get_settings()
        from app.utils.crypto import decrypt_token

        token = decrypt_token(clone.bot_token_encrypted, settings.TOKEN_ENCRYPTION_KEY)
        if not token:
            await message.answer("I could not unlock that clone token. Check TOKEN_ENCRYPTION_KEY.")
            return
        clone_id = clone.id
        required_channel_ids = {settings.STORAGE_CHANNEL_ID}
        fsub_rows = (await session.execute(
            select(Setting.value).where(
                Setting.key.like("fsub_channel_%_id")
                | Setting.key.like("fsub_channel_%_secondary_id")
            )
        )).scalars().all()
        for raw_channel_id in fsub_rows:
            try:
                required_channel_ids.add(int(raw_channel_id))
            except (TypeError, ValueError):
                continue
        log_channel = await session.scalar(
            select(Setting.value).where(Setting.key == "admin_log_channel_id")
        )
        try:
            if log_channel:
                required_channel_ids.add(int(log_channel))
        except (TypeError, ValueError):
            pass

    clone_bot = Bot(token=token)
    try:
        clone_me = await clone_bot.get_me()
        for required_channel_id in required_channel_ids:
            if not required_channel_id:
                continue
            member = await clone_bot.get_chat_member(required_channel_id, clone_me.id)
            status = getattr(member.status, "value", member.status)
            if str(status).lower() not in {"administrator", "creator"}:
                await message.answer(
                    f"Add this clone as an administrator to required channel "
                    f"<code>{required_channel_id}</code>, then try again."
                )
                return
    except TelegramAPIError:
        await message.answer(
            "The clone cannot access the storage channel yet. Add it as an administrator to the storage and FSub channels, then retry."
        )
        return
    finally:
        await clone_bot.session.close()

    async with get_session() as session:
        ok, detail = await activate_clone(session, clone_id)
    if not ok:
        await message.answer(f"Could not activate clone: {html.escape(detail)}")
        return
    notes = [html.escape(detail)]
    if settings.CLONE_SUPERVISOR_ENABLED:
        notes.append("The clone process starts within a few seconds.")
    else:
        notes.append(
            "CLONE_SUPERVISOR_ENABLED is off: the clone starts only if a separate "
            "clone supervisor is running."
        )
    if settings.BOT_ROLE != "controller":
        notes.append(
            "Note: BOT_ROLE is not 'controller', so this bot also keeps serving "
            "public traffic and queue workers alongside the clone."
        )
    await message.answer("\n".join(notes))


@router.message(Command("clonestop"))
async def cmd_clone_stop(message: Message) -> None:
    if message.from_user is None:
        return
    async with get_session() as session:
        admin = (await session.execute(
            select(Admin).where(Admin.telegram_id == message.from_user.id, Admin.is_active.is_(True))
        )).scalar_one_or_none()
        if admin is None or not admin.has_permission(AdminPermission.CLONES_MANAGE):
            return
        ok, detail = await deactivate_active_clone(session)
    await message.answer(html.escape(detail))
