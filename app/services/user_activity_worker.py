"""Bounded, post-reply persistence for user profile/activity updates."""

from __future__ import annotations

import asyncio
from collections import OrderedDict

from aiogram.types import User as TelegramUser

from app.core.logging import get_logger
from app.services.user_service import touch_known_user, upsert_user

logger = get_logger(__name__)


class UserActivityWriter:
    """Small bounded queue; never blocks Telegram handlers on user writes."""

    def __init__(self, *, max_queue: int = 500, known_user_limit: int = 10_000) -> None:
        self._queue: asyncio.Queue[TelegramUser] = asyncio.Queue(maxsize=max_queue)
        self._known: OrderedDict[int, None] = OrderedDict()
        self._pending: set[int] = set()
        self._known_user_limit = known_user_limit

    def enqueue(self, user: TelegramUser) -> bool:
        user_id = user.id
        if user_id in self._pending:
            return True
        try:
            self._queue.put_nowait(user)
        except asyncio.QueueFull:
            logger.warning("User activity queue is full; deferred update was dropped")
            return False
        self._pending.add(user_id)
        return True

    async def run(self, stop: asyncio.Event) -> None:
        while not stop.is_set() or not self._queue.empty():
            try:
                user = await asyncio.wait_for(self._queue.get(), timeout=0.25)
            except TimeoutError:
                continue
            try:
                if user.id in self._known:
                    await touch_known_user(user)
                else:
                    await upsert_user(user)
                    self._remember(user.id)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("Deferred user activity update failed")
            finally:
                self._pending.discard(user.id)
                self._queue.task_done()

    def _remember(self, user_id: int) -> None:
        self._known[user_id] = None
        self._known.move_to_end(user_id)
        while len(self._known) > self._known_user_limit:
            self._known.popitem(last=False)

