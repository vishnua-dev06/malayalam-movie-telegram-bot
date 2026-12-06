"""Rate-limited Telegram API session with automatic flood-control retries."""

from __future__ import annotations

import asyncio
import random
import time
from typing import Any

from aiogram import Bot
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.exceptions import TelegramRetryAfter
from aiogram.methods import AnswerCallbackQuery, GetChatMember, GetUpdates, TelegramMethod

from app.core.logging import get_logger
from app.services.request_timing import record_telegram_time

logger = get_logger(__name__)


class RateLimitedAiohttpSession(AiohttpSession):
    """Pace outgoing Bot API calls and respect Telegram's RetryAfter response."""

    def __init__(
        self,
        *,
        requests_per_second: float = 20.0,
        max_retry_after_retries: int = 3,
    ) -> None:
        # Keep idle HTTPS connections around longer than aiohttp's short
        # default so the first reply after a quiet period can reuse TLS.
        # AiohttpSession forwards constructor kwargs to BaseSession, which does
        # not accept aiohttp connector options such as keepalive_timeout. Set
        # the option on the connector configuration instead. Keep the fallback
        # so aiogram versions with a different connector implementation still
        # start safely (they simply retain their default idle timeout).
        super().__init__()
        connector_init = getattr(self, "_connector_init", None)
        if isinstance(connector_init, dict):
            connector_init["keepalive_timeout"] = 60
        self._request_interval = 1.0 / max(1.0, requests_per_second)
        self._max_retry_after_retries = max(0, max_retry_after_retries)
        self._pace_lock = asyncio.Lock()
        self._next_request_at = 0.0
        self._blocked_until = 0.0

    async def _wait_for_request_slot(self) -> None:
        # Keep slot allocation atomic while allowing requests themselves to run
        # concurrently after receiving their scheduled start time.
        async with self._pace_lock:
            now = time.monotonic()
            wait_until = max(self._next_request_at, self._blocked_until)
            delay = max(0.0, wait_until - now)
            if delay:
                await asyncio.sleep(delay)
            self._next_request_at = time.monotonic() + self._request_interval

    async def _apply_flood_control_pause(self, retry_after: float) -> None:
        async with self._pace_lock:
            self._blocked_until = max(
                self._blocked_until,
                time.monotonic() + retry_after,
            )

    async def make_request(
        self,
        bot: Bot,
        method: TelegramMethod[Any],
        timeout: int | None = None,
    ) -> Any:
        # Long polling is not a user-facing outgoing request and should not use
        # the message pacing interval.
        # Membership lookups and callback acknowledgements are not message
        # sends; letting them skip the pacing queue keeps user replies from
        # waiting behind broadcast traffic. Flood control still applies to them
        # through Telegram itself.
        started = time.perf_counter()
        if isinstance(method, (GetUpdates, GetChatMember, AnswerCallbackQuery)):
            try:
                return await super().make_request(bot, method, timeout=timeout)
            finally:
                record_telegram_time(time.perf_counter() - started)

        retries = 0
        while True:
            await self._wait_for_request_slot()
            try:
                result = await super().make_request(bot, method, timeout=timeout)
                record_telegram_time(time.perf_counter() - started)
                return result
            except TelegramRetryAfter as exc:
                retry_after = max(0.0, float(exc.retry_after))
                await self._apply_flood_control_pause(retry_after)
                if retries >= self._max_retry_after_retries:
                    record_telegram_time(time.perf_counter() - started)
                    logger.error(
                        "Telegram flood control persisted after retries; method=%s retry_after=%.2fs",
                        type(method).__name__,
                        retry_after,
                    )
                    raise
                retries += 1
                logger.warning(
                    "Telegram flood control; retrying method=%s attempt=%s/%s after %.2fs",
                    type(method).__name__,
                    retries,
                    self._max_retry_after_retries,
                    retry_after,
                )
                # Small jitter reduces synchronized retries from concurrent calls.
                await asyncio.sleep(retry_after + random.uniform(0.05, 0.2))
            except BaseException:
                record_telegram_time(time.perf_counter() - started)
                raise
