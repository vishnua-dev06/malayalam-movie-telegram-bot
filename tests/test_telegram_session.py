"""Regression tests for Bot API aiohttp connector configuration."""

from app.services.telegram_session import RateLimitedAiohttpSession


def test_keepalive_timeout_is_configured_on_connector_not_base_session():
    session = RateLimitedAiohttpSession(requests_per_second=20)

    assert session._connector_init["keepalive_timeout"] == 60


import asyncio
import time

import pytest


@pytest.mark.asyncio
async def test_interactive_request_does_not_wait_behind_queued_bulk_sends():
    session = RateLimitedAiohttpSession(requests_per_second=10)  # 0.1 s per slot

    bulk = [asyncio.create_task(session._wait_for_request_slot(bulk=True)) for _ in range(10)]
    await asyncio.sleep(0.05)
    started = time.monotonic()
    await session._wait_for_request_slot(bulk=False)
    interactive_wait = time.monotonic() - started

    # Ten queued bulk slots take about 1 s; a reply must jump ahead of that queue.
    assert interactive_wait < 0.5
    await asyncio.gather(*bulk)
