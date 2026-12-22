"""Malayalam Movie Catalogue bot entrypoint.

Roles: single (legacy combined runtime), controller (private admin bot), and a
public clone launched as ``bot.py --clone-id ID`` by clone_supervisor.py.
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys


from aiogram import BaseMiddleware, Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.fsm.storage.memory import SimpleEventIsolation

from app.core.config import ConfigError, get_settings
from app.core.logging import get_logger, setup_logging
from app.database.connection import close_engine, get_database, get_session, init_engine
from app.database.init_db import init_database
from app.handlers import setup_controller_routers, setup_public_routers, setup_routers
from app.services.broadcast_worker import run_broadcast_worker
from app.services.connection_keepalive import run_connection_keepalive
from app.services.clone_lease import acquire_with_wait, hold_lease, new_owner_id, release
from app.services.fsub_worker import run_continuation_worker
from clone_supervisor import run_clone_supervisor
from app.services.log_channel_service import (
    enqueue_admin_log,
    initialize_log_channel,
    run_log_channel_worker,
)
from app.services.media_service import set_delivery_caption_override, set_delivery_end_caption
from app.services.runtime_settings_service import (
    DELIVERY_CAPTION_KEY,
    END_CAPTION_KEY,
    LOG_CHANNEL_KEY,
    load_runtime_overrides,
)
from app.services.startup_service import notify_admins_bot_restarted
from app.services.telegram_session import RateLimitedAiohttpSession
from app.services.mongo_fsm_storage import MongoFSMStorage
from app.services.request_timing import UpdateTimingMiddleware, set_timing_enabled, timing_enabled
from app.services.user_activity_worker import UserActivityWriter


class StateTransitionLoggingMiddleware(BaseMiddleware):
    """Log user id, text, old/new FSM state, and resolved handler name for messages."""

    async def __call__(self, handler, event, data):
        state = data.get("state")
        old_state = await state.get_state() if state is not None else None
        handler_obj = data.get("handler")
        callback = getattr(handler_obj, "callback", handler)
        handler_name = getattr(callback, "__name__", type(callback).__name__)
        user = getattr(event, "from_user", None)
        user_id = getattr(user, "id", None)
        raw_text = getattr(event, "text", None)
        if old_state == "CloneRegistration:waiting_for_token":
            text_preview = "[REDACTED]"
        elif isinstance(raw_text, str):
            text_preview = raw_text[:80]
        else:
            text_preview = None
        try:
            return await handler(event, data)
        finally:
            new_state = await state.get_state() if state is not None else None
            get_logger("fsm_trace").info(
                "FSM_TRACE user_id=%s text=%r old_state=%s new_state=%s handler=%s",
                user_id,
                text_preview,
                old_state,
                new_state,
                handler_name,
            )


async def _refresh_clone_settings(bot: Bot, stop: asyncio.Event) -> None:
    """Keep mutable captions/log destination current without per-message DB reads."""
    while not stop.is_set():
        try:
            await asyncio.wait_for(stop.wait(), timeout=20)
            return
        except TimeoutError:
            pass
        try:
            async with get_session() as session:
                values = await load_runtime_overrides(session)
            set_delivery_caption_override(values.get(DELIVERY_CAPTION_KEY))
            set_delivery_end_caption(values.get(END_CAPTION_KEY))
            try:
                log_id = int(values.get(LOG_CHANNEL_KEY, ""))
            except (TypeError, ValueError):
                log_id = None
            from app.services.log_channel_service import set_admin_log_channel
            set_admin_log_channel(bot, log_id)
        except Exception:
            get_logger(__name__).exception("Could not refresh clone runtime settings")


async def _clone_settings(clone_id: int):
    """Load a clone token from the database and keep it out of process args/logs."""
    from app.utils.crypto import decrypt_token

    base = get_settings()
    # The clone is a second process on the same instance and database. Keep its
    # pool small; it only serves one public bot's handlers and two workers.
    init_engine(base, pool_size=3, max_overflow=2)
    row = await get_database().bot_instances.find_one({
        "$or": [{"id": clone_id}, {"_id": clone_id}],
        "is_main_bot": False, "is_active": True,
    }, {"_id": 0, "bot_token_encrypted": 1, "bot_id": 1})
    if row is None:
        raise RuntimeError("Requested clone is missing or inactive")
    encrypted = row["bot_token_encrypted"]
    registered_bot_id = row.get("bot_id")
    token = decrypt_token(encrypted, base.TOKEN_ENCRYPTION_KEY)
    if not token:
        raise RuntimeError("Could not decrypt the selected clone token")
    token_bot_id = token.split(":", 1)[0]
    if token_bot_id == base.BOT_TOKEN.split(":", 1)[0]:
        raise RuntimeError("Clone token belongs to the main bot; refusing to poll it twice")
    if registered_bot_id is not None and str(registered_bot_id) != token_bot_id:
        raise RuntimeError("Stored clone token does not match its registered bot id")
    return base.model_copy(update={"BOT_TOKEN": token})


async def main() -> int:
    parser = argparse.ArgumentParser(description="Malayalam Movie Catalogue Telegram Bot")
    parser.add_argument("--clone-id", type=int, help=argparse.SUPPRESS)
    args = parser.parse_args()
    try:
        base_settings = get_settings()
        settings = await _clone_settings(args.clone_id) if args.clone_id is not None else base_settings
    except (ConfigError, RuntimeError) as exc:
        print(f"[startup] Configuration error: {exc}", file=sys.stderr)
        return 1

    setup_logging(settings.LOG_LEVEL)
    logger = get_logger(__name__)
    role = "clone" if args.clone_id is not None else settings.BOT_ROLE
    logger.info("Starting Malayalam Movie Catalogue Bot (role=%s, environment=%s)", role, settings.ENVIRONMENT)
    exit_code = 0
    # Defined up front: the startup-failure path below closes it if it exists.
    health_server: asyncio.AbstractServer | None = None

    engine = init_engine(settings)
    from app.database.init_db import check_connection
    if not await check_connection():
        logger.critical("Cannot reach the database — aborting startup")
        await close_engine()
        return 1
    if not await init_database(create_schema=not settings.is_production):
        logger.critical("Database initialization failed — aborting startup")
        await close_engine()
        return 1
    if args.clone_id is None and settings.BOT_ROLE != "controller":
        # Load the menu-only admin presence set before polling, keeping the
        # first /start response free of an admin DB query.
        from app.services.admin_service import refresh_menu_admin_cache
        async with get_session() as session:
            await refresh_menu_admin_cache(session)

    bot = Bot(
        token=settings.BOT_TOKEN,
        session=RateLimitedAiohttpSession(requests_per_second=20),
        default=DefaultBotProperties(parse_mode=ParseMode.HTML),
    )
    setattr(bot, "_public_clone", args.clone_id is not None)
    storage = MongoFSMStorage()
    dispatcher = Dispatcher(storage=storage, events_isolation=SimpleEventIsolation())
    dispatcher.message.middleware(StateTransitionLoggingMiddleware())
    set_timing_enabled(settings.BOT_TIMING_ENABLED or timing_enabled())
    if timing_enabled():
        dispatcher.update.outer_middleware(UpdateTimingMiddleware())
    setattr(bot, "_fsub_storage", storage)
    async with get_session() as session:
        runtime_overrides = await load_runtime_overrides(session)
    try:
        log_channel_id = int(runtime_overrides.get(LOG_CHANNEL_KEY, ""))
    except (TypeError, ValueError):
        log_channel_id = None
    initialize_log_channel(bot, log_channel_id)
    set_delivery_caption_override(runtime_overrides.get(DELIVERY_CAPTION_KEY))
    set_delivery_end_caption(runtime_overrides.get(END_CAPTION_KEY))

    is_clone = args.clone_id is not None
    controller_only = not is_clone and settings.BOT_ROLE == "controller"
    if is_clone:
        dispatcher.include_router(setup_public_routers())
    elif controller_only:
        dispatcher.include_router(setup_controller_routers())
    else:
        dispatcher.include_router(setup_routers())

    try:
        me = await bot.get_me()
        logger.info("Bot authenticated as @%s (id=%s)", me.username, me.id)
    except Exception as exc:
        logger.critical("Bot token rejected by Telegram: %s", type(exc).__name__)
        if health_server is not None:
            health_server.close()
            await health_server.wait_closed()
        await bot.session.close()
        await close_engine()
        return 1

    lease_owner: str | None = None
    lease_bot_id = me.id
    lease_lost = asyncio.Event()
    if is_clone:
        # Only one process may poll this token. An overlapping deploy or a
        # second supervisor loses here and exits; the supervisor backs off.
        lease_owner = new_owner_id()
        if not await acquire_with_wait(lease_bot_id, lease_owner):
            logger.error("Another process is already polling this clone bot; exiting")
            await bot.session.close()
            await close_engine()
            return 75

    if not is_clone:
        await notify_admins_bot_restarted(bot)
        enqueue_admin_log(bot, "✅ <b>Bot restarted and is online.</b>")

    tasks: list[asyncio.Task] = []
    shutdown_events: list[asyncio.Event] = []
    continuation_task: asyncio.Task | None = None
    broadcast_task: asyncio.Task | None = None
    log_task: asyncio.Task | None = None
    settings_task: asyncio.Task | None = None
    clone_supervisor_task: asyncio.Task | None = None
    keepalive_task: asyncio.Task | None = None
    activity_task: asyncio.Task | None = None
    activity_writer: UserActivityWriter | None = None
    keepalive_shutdown = asyncio.Event()
    shutdown_events.append(keepalive_shutdown)
    keepalive_task = asyncio.create_task(
        run_connection_keepalive(bot, engine, keepalive_shutdown)
    )
    tasks.append(keepalive_task)
    if not controller_only:
        activity_writer = UserActivityWriter()
        setattr(bot, "_user_activity_writer", activity_writer)
        activity_shutdown = asyncio.Event()
        shutdown_events.append(activity_shutdown)
        activity_task = asyncio.create_task(activity_writer.run(activity_shutdown))
        tasks.append(activity_task)
        continuation_shutdown = asyncio.Event()
        broadcast_shutdown = asyncio.Event()
        continuation_wakeup = asyncio.Event()
        setattr(bot, "_fsub_continuation_wakeup", continuation_wakeup)
        setattr(bot, "_broadcast_worker_wakeup", asyncio.Event())
        continuation_task = asyncio.create_task(run_continuation_worker(
            bot, storage, continuation_shutdown,
            wakeup_event=continuation_wakeup,
        ))
        broadcast_task = asyncio.create_task(run_broadcast_worker(bot, broadcast_shutdown))
        tasks.extend([continuation_task, broadcast_task])
        shutdown_events.extend([continuation_shutdown, broadcast_shutdown])
    if is_clone:
        settings_shutdown = asyncio.Event()
        shutdown_events.append(settings_shutdown)
        settings_task = asyncio.create_task(_refresh_clone_settings(bot, settings_shutdown))
        tasks.append(settings_task)

        lease_shutdown = asyncio.Event()
        shutdown_events.append(lease_shutdown)

        async def _on_lease_lost() -> None:
            lease_lost.set()
            try:
                await dispatcher.stop_polling()
            except RuntimeError:
                pass

        tasks.append(asyncio.create_task(
            hold_lease(lease_bot_id, lease_owner or "", _on_lease_lost, lease_shutdown)
        ))
    # A Koyeb Free deployment cannot create a separate Worker service. Keep
    # this manager in the existing Web service instead; the clone still runs
    # as a child process with its own Telegram polling session.
    if not is_clone and settings.CLONE_SUPERVISOR_ENABLED:
        clone_shutdown = asyncio.Event()
        shutdown_events.append(clone_shutdown)
        clone_supervisor_task = asyncio.create_task(
            run_clone_supervisor(clone_shutdown)
        )
        tasks.append(clone_supervisor_task)
        logger.info("Embedded clone supervisor enabled")
    log_shutdown = asyncio.Event()
    log_task = asyncio.create_task(run_log_channel_worker(bot, log_shutdown))
    tasks.append(log_task)
    shutdown_events.append(log_shutdown)

    if not is_clone and settings.HEALTH_CHECK_ENABLED:
        port = int(os.environ.get("PORT", str(settings.PORT)))
        if port > 0:
            try:
                async def _handle_health(
                    reader: asyncio.StreamReader, writer: asyncio.StreamWriter
                ) -> None:
                    try:
                        raw = await asyncio.wait_for(reader.read(1024), timeout=2.0)
                        first_line = raw.split(b"\r\n", 1)[0].decode("latin-1", errors="ignore")
                        parts = first_line.split()
                        path = parts[1].split("?", 1)[0] if len(parts) >= 2 else "/"
                        if path in {"/health", "/ready"}:
                            try:
                                db_ok = await asyncio.wait_for(check_connection(), timeout=2.0)
                            except TimeoutError:
                                db_ok = False
                            if db_ok:
                                status, body = b"200 OK", b"OK"
                            else:
                                status, body = b"503 Service Unavailable", b"DB_UNREACHABLE"
                        else:
                            status, body = b"200 OK", b"OK"
                        writer.write(
                            b"HTTP/1.1 " + status + b"\r\n"
                            b"Content-Type: text/plain\r\n"
                            b"Content-Length: " + str(len(body)).encode("ascii") + b"\r\n"
                            b"Connection: close\r\n\r\n" + body
                        )
                        await writer.drain()
                    except (ConnectionError, TimeoutError):
                        pass
                    except Exception:
                        logger.debug("Health check response error", exc_info=True)
                    finally:
                        writer.close()
                        try:
                            await writer.wait_closed()
                        except (ConnectionError, OSError):
                            pass

                health_server = await asyncio.start_server(
                    _handle_health, settings.HEALTH_HOST, port
                )
                logger.info(
                    "Health check server listening on %s:%s", settings.HEALTH_HOST, port
                )
            except OSError as exc:
                logger.warning("Could not bind health check port %s: %s", port, exc)

    logger.info("Starting long polling")
    try:
        await dispatcher.start_polling(bot, allowed_updates=dispatcher.resolve_used_update_types())
    except (KeyboardInterrupt, SystemExit):
        logger.info("Polling interrupted — shutting down")
    except Exception as exc:
        logger.error("Polling failure: %s: %s", type(exc).__name__, exc)
        exit_code = 1
    finally:
        if lease_lost.is_set():
            exit_code = 75
        logger.info("Shutting down workers and bot session")
        for event in shutdown_events:
            event.set()
        if continuation_task is not None:
            continuation_task.cancel()
        if settings_task is not None:
            settings_task.cancel()
        if activity_task is not None:
            try:
                await asyncio.wait_for(activity_task, timeout=5)
            except TimeoutError:
                activity_task.cancel()
            except asyncio.CancelledError:
                pass
        if broadcast_task is not None:
            try:
                await asyncio.wait_for(broadcast_task, timeout=5)
            except (TimeoutError, asyncio.CancelledError):
                broadcast_task.cancel()
            except Exception:
                logger.exception("Broadcast worker shutdown failed")
        if log_task is not None:
            try:
                await asyncio.wait_for(log_task, timeout=5)
            except (TimeoutError, asyncio.CancelledError):
                log_task.cancel()
            except Exception:
                logger.exception("Log channel worker shutdown failed")
        if not is_clone:
            from app.handlers.admin_runtime import shutdown_broadcast_status_monitor

            await shutdown_broadcast_status_monitor()
        await asyncio.gather(*tasks, return_exceptions=True)
        from app.handlers.channel_upload import notification_batcher
        await notification_batcher.flush_all()
        if health_server is not None:
            health_server.close()
            await health_server.wait_closed()
        if lease_owner is not None:
            try:
                await release(lease_bot_id, lease_owner)
            except Exception as exc:  # noqa: BLE001 - lease also expires by itself
                logger.warning("Could not release clone lease (%s)", type(exc).__name__)
        await bot.session.close()
        await close_engine()
        await storage.close()
        logger.info("Shutdown complete")
    return exit_code


if __name__ == "__main__":
    try:
        sys.exit(asyncio.run(main()))
    except KeyboardInterrupt:
        sys.exit(0)
