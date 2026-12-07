"""Force-subscription middleware for private user catalogue actions."""
from __future__ import annotations
from collections.abc import Awaitable, Callable
from typing import Any
from aiogram import BaseMiddleware
from aiogram.types import Message, TelegramObject
from app.core.logging import get_logger
from app.database import connection as db_connection
from app.database.connection import get_session
from app.keyboards.navigation import BTN_ADMIN_PANEL, BTN_MOVIE_REQUESTS_ADMIN
from app.services import admin_service, subscription_service
from app.handlers.subscription import send_fsub_prompt

logger = get_logger(__name__)
_EXEMPT = (
    "/start", "/menu", "/health", "/ping", "/admin", "/fsub1", "/fsub2",
    "/unfsub1", "/unfsub2", "/fsubstatus", "/fsubqueue", "/logchannel",
    "/setcaption", "/endcaption", "/broadcast", "/broadcast_pause",
    "/broadcast_resume", "/broadcast_cancel", "/broadcast_status", "/setskip",
)
_ADMIN_STATES = ("AdminMovieRequestStates:", "AdminMgmtStates:", "PendingApprovalStates:", "AdminMovieStates:", "AdminMovieEditStates:", "AdminMovieDeleteStates:")

class ForceSubscribeMiddleware(BaseMiddleware):
    async def __call__(self, handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]], event: TelegramObject, data: dict[str, Any]) -> Any:
        if not isinstance(event, Message) or not event.from_user or getattr(event.chat, "type", "private") != "private":
            return await handler(event, data)
        text = (event.text or "").strip()
        command = text.split(maxsplit=1)[0].split("@", maxsplit=1)[0] if text.startswith("/") else ""
        if command in _EXEMPT:
            return await handler(event, data)
        state = data.get("state")
        if state:
            current = await state.get_state()
            if current and current.startswith(_ADMIN_STATES):
                return await handler(event, data)
        if text in {BTN_ADMIN_PANEL, BTN_MOVIE_REQUESTS_ADMIN} and get_session is db_connection.get_session and db_connection._session_factory is None:
            return await handler(event, data)
        if get_session is db_connection.get_session and db_connection._session_factory is None:
            return await handler(event, data)
        bot = data.get("bot") or event.bot
        writer = getattr(bot, "_user_activity_writer", None)
        if writer is not None:
            writer.enqueue(event.from_user)
        try:
            async with get_session() as session:
                channels, result = await subscription_service.verify_user_access(session, bot, event.from_user.id)
        except Exception as exc:
            logger.exception("FSub verification failed for %s", event.from_user.id)
            await event.answer("⚠️ Subscription verification is temporarily unavailable. Please try again shortly.")
            return None
        if result.is_subscribed:
            return await handler(event, data)
        # A new session is created by send_fsub_prompt; request and prompt are saved together.
        saved_state = await state.get_state() if state else None
        saved_data = await state.get_data() if state else {}
        await send_fsub_prompt(event, channels, missing_channels=result.missing_channels, original_text=text,
                               original_state=saved_state, original_state_data=saved_data)
        return None
