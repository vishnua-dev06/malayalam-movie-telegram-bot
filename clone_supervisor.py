"""Keep the sole active public clone running as a separate process."""

from __future__ import annotations

import asyncio
import signal
import sys
import time


from sqlalchemy import select

from app.core.config import BASE_DIR, ConfigError, get_settings
from app.core.logging import get_logger, setup_logging
from app.database.connection import close_engine, get_session, init_engine
from app.database.models.bot_instance import BotInstance


async def _active_clone_id() -> int | None:
    async with get_session() as session:
        return (await session.execute(
            select(BotInstance.id).where(
                BotInstance.is_main_bot.is_(False),
                BotInstance.is_active.is_(True),
            ).limit(1)
        )).scalar_one_or_none()


_BACKOFF_START_SECONDS = 5.0
_BACKOFF_MAX_SECONDS = 300.0
_HEALTHY_RUNTIME_SECONDS = 60.0
_POLL_SECONDS = 5.0


async def _stop_child(child: asyncio.subprocess.Process) -> None:
    """Ask the clone to exit (SIGTERM, graceful polling stop), then force it."""
    if child.returncode is not None:
        return
    child.terminate()
    try:
        await asyncio.wait_for(child.wait(), timeout=15)
    except TimeoutError:
        child.kill()
        await child.wait()


async def run_clone_supervisor(
    stop: asyncio.Event, *, close_engine_on_exit: bool = False
) -> None:
    """Run supervision until stopped, sharing the host DB engine if embedded.

    At most one child process exists per supervisor. A child that exits while
    its clone is still the active one is restarted with exponential backoff
    (5 s up to 5 min), so a bad token or a crash cannot cause a hot restart
    loop. The child receives only the database row id, never a token.
    """
    logger = get_logger("clone_supervisor")
    child: asyncio.subprocess.Process | None = None
    child_id: int | None = None
    started_at = 0.0
    backoff = _BACKOFF_START_SECONDS
    next_start_at = 0.0
    last_failed_id: int | None = None
    logger.info("Clone supervisor started")
    try:
        while not stop.is_set():
            try:
                desired_id = await _active_clone_id()
            except Exception:
                logger.exception("Could not read active clone state")
                try:
                    await asyncio.wait_for(stop.wait(), timeout=_POLL_SECONDS)
                except TimeoutError:
                    pass
                continue

            if child is not None:
                exited = child.returncode is not None
                if exited or desired_id != child_id:
                    runtime = time.monotonic() - started_at
                    if not exited:
                        await _stop_child(child)
                    if exited and desired_id == child_id:
                        # Still the active clone but its process ended: crash,
                        # rejected token, or lease held elsewhere. Back off.
                        if runtime >= _HEALTHY_RUNTIME_SECONDS or last_failed_id != child_id:
                            backoff = _BACKOFF_START_SECONDS
                        else:
                            backoff = min(backoff * 2, _BACKOFF_MAX_SECONDS)
                        last_failed_id = child_id
                        next_start_at = time.monotonic() + backoff
                        logger.warning(
                            "Clone process exited (clone_id=%s, exit_code=%s, ran=%.0fs); "
                            "restarting in %.0fs",
                            child_id, child.returncode, runtime, backoff,
                        )
                    else:
                        logger.info("Clone process stopped (clone_id=%s)", child_id)
                        backoff = _BACKOFF_START_SECONDS
                        next_start_at = 0.0
                        last_failed_id = None
                    child = None
                    child_id = None

            if (
                desired_id is not None
                and child is None
                and not stop.is_set()
                and time.monotonic() >= next_start_at
            ):
                child_id = desired_id
                child = await asyncio.create_subprocess_exec(
                    sys.executable,
                    "bot.py",
                    "--clone-id",
                    str(desired_id),
                    cwd=str(BASE_DIR),
                    stdin=asyncio.subprocess.DEVNULL,
                )
                started_at = time.monotonic()
                logger.info("Started clone process (clone_id=%s, pid=%s)", child_id, child.pid)
            try:
                await asyncio.wait_for(stop.wait(), timeout=_POLL_SECONDS)
            except TimeoutError:
                pass
    finally:
        if child is not None:
            await _stop_child(child)
        if close_engine_on_exit:
            await close_engine()
        logger.info("Clone supervisor stopped")


async def main() -> int:
    try:
        settings = get_settings()
    except ConfigError as exc:
        print(f"[supervisor] Configuration error: {exc}", file=sys.stderr)
        return 1
    setup_logging(settings.LOG_LEVEL)
    logger = get_logger("clone_supervisor")
    init_engine(settings, pool_size=1, max_overflow=1)
    from app.database.init_db import check_connection
    if not await check_connection():
        logger.critical("Cannot reach the database")
        await close_engine()
        return 1

    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop.set)
        except NotImplementedError:
            pass
    await run_clone_supervisor(stop, close_engine_on_exit=True)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(asyncio.run(main()))
    except KeyboardInterrupt:
        sys.exit(0)

