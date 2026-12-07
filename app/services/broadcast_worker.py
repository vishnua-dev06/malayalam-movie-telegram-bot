"""Bounded background sender for durable broadcast campaigns."""

from __future__ import annotations

import asyncio
from aiogram import Bot
from aiogram.exceptions import (
    TelegramForbiddenError,
    TelegramNetworkError,
    TelegramServerError,
)
from sqlalchemy import select, update

from app.core.logging import get_logger
from app.database.connection import get_session
from app.database.models.broadcast import BroadcastJob, BroadcastRecipient
from app.database.models.user import User
from app.services.broadcast_service import (
    BROADCAST_ACTIVE_SLOT,
    BROADCAST_RECIPIENT_BATCH_SIZE,
    claim_broadcast_batch,
    finish_broadcast_if_drained,
    get_broadcast_status,
    recover_stale_broadcast_recipients,
    release_broadcast_recipients,
    set_broadcast_recipient_result,
)
from app.services.log_channel_service import enqueue_admin_log
from app.services.telegram_session import bulk_lane

logger = get_logger(__name__)

# Several recipients are sent at once. The Bot API session still spaces the
# requests, so this hides each call's network wait without raising the send rate.
BROADCAST_SEND_CONCURRENCY = 6


def wake_broadcast_worker(bot: Bot) -> None:
    event = getattr(bot, "_broadcast_worker_wakeup", None)
    if event is not None:
        event.set()


async def run_broadcast_worker(
    bot: Bot,
    shutdown: asyncio.Event,
    *,
    poll_interval: float = 2.0,
    batch_size: int = BROADCAST_RECIPIENT_BATCH_SIZE,
) -> None:
    """Send one bounded batch at a time; database state survives restarts."""
    # Everything this worker sends is bulk traffic and yields to interactive replies.
    bulk_lane.set(True)
    wakeup = getattr(bot, "_broadcast_worker_wakeup", None)
    if wakeup is None:
        wakeup = asyncio.Event()
        setattr(bot, "_broadcast_worker_wakeup", wakeup)

    logger.info("Broadcast worker started (batch_size=%s)", batch_size)
    while not shutdown.is_set():
        wakeup.clear()
        try:
            async with get_session() as session:
                await recover_stale_broadcast_recipients(session)
                job = (await session.execute(
                    select(BroadcastJob).where(
                        BroadcastJob.active_slot == BROADCAST_ACTIVE_SLOT
                    )
                )).scalar_one_or_none()
                if job is not None and job.status == "RUNNING":
                    job_id = job.job_id
                    message_text = job.message_text
                    source_chat_id = job.source_chat_id
                    source_message_id = job.source_message_id
                    recipients = await claim_broadcast_batch(
                        session, job_id, limit=batch_size
                    )
                else:
                    job_id = None
                    message_text = ""
                    source_chat_id = None
                    source_message_id = None
                    recipients = []

            if job_id and not recipients:
                async with get_session() as session:
                    completed = await finish_broadcast_if_drained(session, job_id)
                    status = await get_broadcast_status(session) if completed else None
                if completed and status:
                    enqueue_admin_log(
                        bot,
                        "✅ <b>Broadcast completed</b>\n"
                        f"Sent: {status['sent']} | Blocked: {status['blocked']} | "
                        f"Failed: {status['failed']} | Skipped: {status['skipped']}",
                    )
            elif job_id and recipients:
                if getattr(bot, "_broadcast_report_job_id", None) != job_id:
                    setattr(bot, "_broadcast_report_job_id", job_id)
                    setattr(bot, "_broadcast_report_bucket", 0)
                gate = asyncio.Semaphore(BROADCAST_SEND_CONCURRENCY)

                async def _send_bounded(recipient_id: int) -> int | None:
                    async with gate:
                        if shutdown.is_set():
                            return recipient_id
                        await _deliver_one(
                            bot,
                            job_id,
                            recipient_id,
                            message_text,
                            source_chat_id=source_chat_id,
                            source_message_id=source_message_id,
                        )
                        return None

                outcomes = await asyncio.gather(*(_send_bounded(tid) for tid in recipients))
                unsent = [tid for tid in outcomes if tid is not None]
                if unsent:
                    async with get_session() as session:
                        await release_broadcast_recipients(session, job_id, unsent)

                async with get_session() as session:
                    current = await session.scalar(
                        select(BroadcastJob.status).where(BroadcastJob.job_id == job_id)
                    )
                    finished = await finish_broadcast_if_drained(session, job_id)
                    status = await get_broadcast_status(session)
                if status and status["sent"] and status["sent"] // 100 > getattr(
                    bot, "_broadcast_report_bucket", 0
                ):
                    report_bucket = status["sent"] // 100
                    setattr(bot, "_broadcast_report_bucket", report_bucket)
                    enqueue_admin_log(
                        bot,
                        f"📣 <b>Broadcast progress</b>\n"
                        f"Sent: {status['sent']}/{status['total']} | "
                        f"Blocked: {status['blocked']} | Failed: {status['failed']}",
                    )
                if finished and status:
                    enqueue_admin_log(
                        bot,
                        "✅ <b>Broadcast completed</b>\n"
                        f"Sent: {status['sent']} | Blocked: {status['blocked']} | "
                        f"Failed: {status['failed']} | Skipped: {status['skipped']}",
                    )
                if current == "RUNNING" and not shutdown.is_set():
                    wakeup.set()
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Broadcast worker iteration failed")

        if not shutdown.is_set() and not wakeup.is_set():
            try:
                await asyncio.wait_for(wakeup.wait(), timeout=poll_interval)
            except TimeoutError:
                pass

    logger.info("Broadcast worker stopped")


async def _deliver_one(
    bot: Bot,
    job_id: str,
    telegram_id: int,
    message_text: str,
    *,
    source_chat_id: int | None = None,
    source_message_id: int | None = None,
) -> None:
    for attempt in range(3):
        try:
            if source_chat_id is not None and source_message_id is not None:
                await bot.copy_message(
                    chat_id=telegram_id,
                    from_chat_id=source_chat_id,
                    message_id=source_message_id,
                )
            else:
                await bot.send_message(
                    chat_id=telegram_id,
                    text=message_text,
                    parse_mode=None,
                    disable_web_page_preview=True,
                )
            break
        except TelegramForbiddenError:
            async with get_session() as session:
                await set_broadcast_recipient_result(
                    session, job_id, telegram_id, "BLOCKED", "Bot is blocked by recipient"
                )
                await session.execute(
                    update(User).where(User.telegram_id == telegram_id).values(is_blocked=True)
                )
            return
        except (TelegramNetworkError, TelegramServerError) as exc:
            if attempt < 2:
                await asyncio.sleep(0.5 * (2**attempt))
                continue
            logger.warning("Broadcast delivery failed (%s)", type(exc).__name__)
            async with get_session() as session:
                await set_broadcast_recipient_result(
                    session, job_id, telegram_id, "FAILED", type(exc).__name__
                )
            return
        except Exception as exc:
            logger.warning("Broadcast delivery failed (%s)", type(exc).__name__)
            async with get_session() as session:
                await set_broadcast_recipient_result(
                    session, job_id, telegram_id, "FAILED", type(exc).__name__
                )
            return

    async with get_session() as session:
        await set_broadcast_recipient_result(session, job_id, telegram_id, "SENT")
