"""Background processing and lease recovery for FSub continuation jobs."""

from __future__ import annotations

import asyncio
from datetime import timedelta

from aiogram import Bot
from aiogram.fsm.storage.base import BaseStorage

from app.core.logging import get_logger
from app.database.connection import get_session
from app.services.fsub_request_service import (
    claim_continuation_job,
    get_ready_continuation_jobs,
    mark_continuation_completed,
    mark_continuation_failed,
    recover_abandoned_continuation_jobs,
)

logger = get_logger(__name__)


def wake_continuation_worker(bot: Bot) -> bool:
    """Wake the worker immediately when a committed continuation job is queued."""
    wakeup = getattr(bot, "_fsub_continuation_wakeup", None)
    if wakeup is None:
        return False
    wakeup.set()
    return True


async def run_continuation_worker(
    bot: Bot,
    storage: BaseStorage,
    shutdown: asyncio.Event,
    *,
    poll_interval: float = 5.0,
    lease_seconds: int = 300,
    max_concurrency: int = 3,
    wakeup_event: asyncio.Event | None = None,
) -> None:
    """Process durable jobs with bounded concurrency and lease-based recovery."""
    wakeup_event = wakeup_event or getattr(bot, "_fsub_continuation_wakeup", None)
    if wakeup_event is None:
        wakeup_event = asyncio.Event()
    setattr(bot, "_fsub_continuation_wakeup", wakeup_event)
    max_concurrency = max(1, int(max_concurrency))

    logger.info(
        "FSub continuation worker started (max_concurrency=%s)", max_concurrency
    )
    while not shutdown.is_set():
        # Clear before reading the database. A job committed during the scan
        # sets this event and makes the following wait return immediately.
        wakeup_event.clear()
        try:
            async with get_session() as session:
                await recover_abandoned_continuation_jobs(
                    session, lease=timedelta(seconds=lease_seconds)
                )
                bot_id = getattr(bot, "id", None)
                ready = await get_ready_continuation_jobs(
                    session,
                    limit=max_concurrency,
                    bot_id=bot_id if isinstance(bot_id, int) else None,
                )

            if ready and not shutdown.is_set():
                await asyncio.gather(
                    *(
                        _process_continuation_candidate(bot, candidate)
                        for candidate in ready
                    )
                )
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("FSub continuation worker iteration failed")

        try:
            await asyncio.wait_for(wakeup_event.wait(), timeout=poll_interval)
        except TimeoutError:
            pass

    logger.info("FSub continuation worker stopped")


async def _process_continuation_candidate(bot: Bot, candidate: dict) -> None:
    """Atomically claim and process one candidate without blocking its peers."""
    from app.handlers.subscription import _resume_user_request

    try:
        async with get_session() as session:
            job = await claim_continuation_job(session, candidate["job_id"])
        if job is None:
            return
        try:
            await _resume_user_request(
                bot, job["telegram_id"], job["original_request"]
            )
        except Exception:
            logger.exception(
                "Continuation job %s failed; it will be retried", job["job_id"]
            )
            async with get_session() as session:
                await mark_continuation_failed(session, job["job_id"], retry=True)
        else:
            async with get_session() as session:
                await mark_continuation_completed(session, job["job_id"])
            logger.info("Continuation job %s completed", job["job_id"])
    except asyncio.CancelledError:
        raise
    except Exception:
        logger.exception(
            "Unable to claim or finalize continuation job %s", candidate.get("job_id")
        )
