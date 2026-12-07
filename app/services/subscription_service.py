"""Force Subscription (FSub) service — channel configuration and membership verification."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import time
from typing import Any

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError
from sqlalchemy import delete, event, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session

from app.core.constants import SettingKey
from app.core.logging import get_logger
from app.database.models.settings import Setting
from app.database.models.fsub import FSubPendingRequest, UserFSubStatus
from app.services.audit_service import log_audit_event
from app.services.cache_support import is_postgresql_session

logger = get_logger(__name__)

SUBSCRIBED_STATUSES: frozenset[str] = frozenset({"member", "administrator", "creator"})
ADMIN_BOT_STATUSES: frozenset[str] = frozenset({"administrator", "creator"})
FSUB_REQUEST_STATUS_TTL = timedelta(hours=24)
FSUB_CONFIG_CACHE_TTL_SECONDS = 30.0
_fsub_config_cache: tuple[float, tuple["FSubChannel", ...]] | None = None

_SLOT_KEYS: dict[int, tuple[str, str, str]] = {
    1: (
        SettingKey.FSUB_CHANNEL_1_ID.value,
        SettingKey.FSUB_CHANNEL_1_TITLE.value,
        SettingKey.FSUB_CHANNEL_1_URL.value,
    ),
    2: (
        SettingKey.FSUB_CHANNEL_2_ID.value,
        SettingKey.FSUB_CHANNEL_2_TITLE.value,
        SettingKey.FSUB_CHANNEL_2_URL.value,
    ),
}

_ALL_FSUB_KEYS: tuple[str, ...] = tuple(
    key for keys in _SLOT_KEYS.values() for key in keys
)


def _secondary_keys(slot: int) -> tuple[str, str, str]:
    return tuple(f"fsub_channel_{slot}_secondary_{part}" for part in ("id", "title", "url"))  # type: ignore[return-value]


def _threshold_key(slot: int) -> str:
    return f"fsub_channel_{slot}_request_threshold"


def _configured_at_key(slot: int) -> str:
    return f"fsub_channel_{slot}_configured_at"


AUTO_FILTER_KEY = "auto_filter_enabled"


def invalidate_fsub_config_cache() -> None:
    """Drop this process's FSub configuration snapshot immediately."""
    global _fsub_config_cache
    _fsub_config_cache = None


@event.listens_for(Session, "after_commit")
def _invalidate_committed_fsub_settings(session: Session) -> None:
    if session.info.pop("fsub_config_changed", False):
        invalidate_fsub_config_cache()


@event.listens_for(Session, "after_rollback")
def _clear_rolled_back_fsub_settings(session: Session) -> None:
    session.info.pop("fsub_config_changed", None)


async def get_auto_filter_enabled(session: AsyncSession) -> bool:
    result = await session.execute(select(Setting).where(Setting.key == AUTO_FILTER_KEY))
    row = result.scalar_one_or_none()
    return (row.value or "true").strip().lower() not in {"0", "false", "off", "no"} if row else True


async def set_auto_filter_enabled(
    session: AsyncSession, enabled: bool, actor_telegram_id: int
) -> None:
    value = "true" if enabled else "false"
    await _upsert_setting(session, AUTO_FILTER_KEY, value, "Private typed movie search", actor_telegram_id)
    await log_audit_event(session=session, actor_telegram_id=actor_telegram_id,
        action="catalogue.set_auto_filter", success=True, details=f"Auto filter {'enabled' if enabled else 'disabled'}")


@dataclass(frozen=True, slots=True)
class FSubChannel:
    """Represents one configured mandatory Force Subscribe channel."""

    slot: int
    channel_id: int
    title: str
    invite_url: str


@dataclass(slots=True)
class SubscriptionCheckResult:
    """Outcome of checking a user's membership across all configured FSub channels."""

    is_subscribed: bool
    missing_channels: list[FSubChannel]
    api_error: bool = False
    error_message: str | None = None


async def create_request_join_link(bot: Bot, channel_id: int) -> str | None:
    """Create an invite link that generates join requests (not instant membership)."""
    try:
        invite = await bot.create_chat_invite_link(
            chat_id=channel_id,
            creates_join_request=True,
        )
        return getattr(invite, "invite_link", None)
    except TelegramAPIError as exc:
        logger.warning("Failed to create request-to-join link for %s: %s", channel_id, exc)
        return None
    except Exception as exc:
        logger.error("Unexpected error creating join request link: %s", exc)
        return None


def _extract_status(member: Any) -> str:
    """Normalize Aiogram ChatMember.status (enum or str) to lowercase string."""
    status = getattr(member, "status", None)
    if status is None:
        return ""
    value = getattr(status, "value", status)
    return str(value).strip().lower()


async def _upsert_setting(
    session: AsyncSession,
    key: str,
    value: str,
    description: str,
    updated_by: int,
) -> None:
    if key.startswith("fsub_channel_"):
        session.info["fsub_config_changed"] = True
    res = await session.execute(select(Setting).where(Setting.key == key))
    row = res.scalar_one_or_none()
    if row is None:
        session.add(
            Setting(
                key=key,
                value=value,
                description=description,
                updated_by=updated_by,
            )
        )
    else:
        row.value = value
        row.description = description
        row.updated_by = updated_by


async def get_configured_channels(session: AsyncSession) -> list[FSubChannel]:
    """Return active Force Subscribe channels (up to 2), ordered by slot."""
    global _fsub_config_cache
    cache_enabled = is_postgresql_session(session)
    now = time.monotonic()
    if cache_enabled and _fsub_config_cache is not None and now - _fsub_config_cache[0] < FSUB_CONFIG_CACHE_TTL_SECONDS:
        return list(_fsub_config_cache[1])
    res = await session.execute(
        select(Setting).where(Setting.key.in_(_ALL_FSUB_KEYS))
    )
    rows = {row.key: (row.value or "").strip() for row in res.scalars().all()}

    channels: list[FSubChannel] = []
    for slot in (1, 2):
        id_key, title_key, url_key = _SLOT_KEYS[slot]
        raw_id = rows.get(id_key, "")
        url = rows.get(url_key, "")
        title = rows.get(title_key, "") or f"Channel {slot}"
        if not raw_id or not url:
            continue
        try:
            channel_id = int(raw_id)
        except ValueError:
            logger.warning("Invalid stored FSub channel id for slot %s: %r", slot, raw_id)
            continue
        if channel_id >= 0:
            continue
        channels.append(
            FSubChannel(
                slot=slot,
                channel_id=channel_id,
                title=title,
                invite_url=url,
            )
        )
    if cache_enabled:
        _fsub_config_cache = (time.monotonic(), tuple(channels))
    return channels


def _parse_channel_id(raw_channel_id: str) -> int | None:
    text = (raw_channel_id or "").strip()
    if not text:
        return None
    try:
        val = int(text)
    except ValueError:
        return None
    # Telegram channels/supergroups have negative IDs (e.g. -1001234567890)
    if -10**15 < val < 0:
        return val
    return None


async def configure_fsub_channel(
    session: AsyncSession,
    bot: Bot,
    slot: int,
    raw_channel_id: str,
    actor_telegram_id: int,
) -> tuple[bool, str, FSubChannel | None]:
    """Validate and persist a Force Subscribe channel (slot 1 or 2)."""
    if slot not in _SLOT_KEYS:
        return False, "Invalid channel slot. Only slots 1 and 2 are supported.", None

    channel_id = _parse_channel_id(raw_channel_id)
    if channel_id is None:
        return (
            False,
            "Invalid channel ID. Provide a negative Telegram channel ID (e.g. -1001234567890).",
            None,
        )

    # 1. Verify bot can access the chat
    try:
        chat = await bot.get_chat(chat_id=channel_id)
    except TelegramAPIError as exc:
        logger.warning(
            "FSub config failed: get_chat(%s) error: %s", channel_id, exc
        )
        return (
            False,
            f"Cannot access channel {channel_id}. Ensure the bot is added as an administrator.",
            None,
        )
    except Exception as exc:
        logger.error("FSub config unexpected get_chat(%s) error: %s", channel_id, exc)
        return False, f"Failed to verify channel {channel_id}.", None

    chat_type = str(getattr(chat, "type", "")).lower()
    if chat_type and chat_type not in {"channel", "supergroup", "group"}:
        return False, "Target chat must be a Telegram channel or group.", None

    # 2. Verify bot is administrator in the channel for reliable get_chat_member checks
    try:
        me = await bot.get_me()
        bot_member = await bot.get_chat_member(chat_id=chat.id, user_id=me.id)
        if _extract_status(bot_member) not in ADMIN_BOT_STATUSES:
            return (
                False,
                "The bot must be an administrator in the channel to verify user subscriptions.",
                None,
            )
    except TelegramAPIError as exc:
        logger.warning(
            "FSub config failed: bot admin check in %s failed: %s", chat.id, exc
        )
        return (
            False,
            "Unable to verify bot administrator status in the channel. Ensure the bot is an admin.",
            None,
        )
    except Exception as exc:
        logger.error("FSub config unexpected bot admin check error: %s", exc)
        return False, "Unable to verify bot administrator permissions in the channel.", None

    # Always use an approval-required link. Public t.me/<username> links and
    # ordinary invite links add members immediately and never emit
    # chat_join_request, which the continuation flow relies on.
    join_url = await create_request_join_link(bot, chat.id)

    if not join_url:
        return (
            False,
            "Failed to create a request-to-join link. Ensure the bot is an admin "
            "with permission to invite users via link.",
            None,
        )

    title = (getattr(chat, "title", None) or f"Channel {slot}").strip()[:256]
    id_key, title_key, url_key = _SLOT_KEYS[slot]

    await _upsert_setting(
        session,
        id_key,
        str(chat.id),
        f"Force Subscribe Channel {slot} ID",
        actor_telegram_id,
    )
    await _upsert_setting(
        session,
        title_key,
        title,
        f"Force Subscribe Channel {slot} Title",
        actor_telegram_id,
    )
    await _upsert_setting(
        session,
        url_key,
        join_url,
        f"Force Subscribe Channel {slot} Join URL",
        actor_telegram_id,
    )
    await _upsert_setting(
        session,
        _configured_at_key(slot),
        datetime.now(timezone.utc).isoformat(),
        f"Force Subscribe Channel {slot} active since",
        actor_telegram_id,
    )

    await log_audit_event(
        session=session,
        actor_telegram_id=actor_telegram_id,
        action=f"fsub.set_channel_{slot}",
        success=True,
        details=f"Configured FSub channel {slot}: {title} ({chat.id})",
    )

    channel = FSubChannel(
        slot=slot,
        channel_id=int(chat.id),
        title=title,
        invite_url=join_url,
    )
    return True, f"Force Subscribe Channel {slot} configured successfully.", channel


async def remove_fsub_channel(
    session: AsyncSession,
    slot: int,
    actor_telegram_id: int,
) -> tuple[bool, str]:
    """Remove a configured Force Subscribe channel (slot 1 or 2)."""
    if slot not in _SLOT_KEYS:
        return False, "Invalid channel slot."

    keys = [*_SLOT_KEYS[slot], *_secondary_keys(slot), _threshold_key(slot), _configured_at_key(slot)]
    res = await session.execute(select(Setting).where(Setting.key.in_(keys)))
    existing = list(res.scalars().all())
    if not existing:
        return False, f"Force Subscribe Channel {slot} is not configured."

    await session.execute(delete(Setting).where(Setting.key.in_(keys)))
    session.sync_session.info["fsub_config_changed"] = True
    await log_audit_event(
        session=session,
        actor_telegram_id=actor_telegram_id,
        action=f"fsub.remove_channel_{slot}",
        success=True,
        details=f"Removed FSub channel {slot}",
    )
    return True, f"Force Subscribe Channel {slot} has been removed."


async def configure_secondary_fsub_channel(
    session: AsyncSession, bot: Bot, slot: int, raw_channel_id: str, actor_telegram_id: int
) -> tuple[bool, str, FSubChannel | None]:
    """Configure an approval-required fallback channel for a primary FSub slot."""
    if slot not in _SLOT_KEYS:
        return False, "Invalid channel slot.", None
    channel_id = _parse_channel_id(raw_channel_id)
    if channel_id is None:
        return False, "Provide a valid negative Telegram channel ID.", None
    try:
        chat = await bot.get_chat(chat_id=channel_id)
        me = await bot.get_me()
        member = await bot.get_chat_member(chat_id=chat.id, user_id=me.id)
    except Exception as exc:
        logger.warning("Unable to validate secondary FSub channel %s: %s", channel_id, exc)
        return False, "Cannot access that channel. Add the bot as an administrator and try again.", None
    if _extract_status(member) not in ADMIN_BOT_STATUSES:
        return False, "The bot must be an administrator in the fallback channel.", None
    join_url = await create_request_join_link(bot, chat.id)
    if not join_url:
        return False, "Could not create a request-to-join link for that channel.", None
    title = (getattr(chat, "title", None) or f"Channel {slot} fallback").strip()[:256]
    keys = _secondary_keys(slot)
    for key, value, label in zip(keys, (str(chat.id), title, join_url), ("ID", "Title", "Join URL")):
        await _upsert_setting(session, key, value, f"Force Subscribe Channel {slot} fallback {label}", actor_telegram_id)
    await log_audit_event(session=session, actor_telegram_id=actor_telegram_id,
        action=f"fsub.set_secondary_{slot}", success=True,
        details=f"Configured fallback FSub channel {slot}: {title} ({chat.id})")
    return True, f"Fallback for Force Subscribe Channel {slot} configured.", FSubChannel(slot, int(chat.id), title, join_url)


async def set_fsub_request_threshold(
    session: AsyncSession, slot: int, threshold: int, actor_telegram_id: int
) -> tuple[bool, str]:
    if slot not in _SLOT_KEYS or threshold < 1:
        return False, "Threshold must be a positive number of join requests."
    await _upsert_setting(session, _threshold_key(slot), str(threshold),
        f"Force Subscribe Channel {slot} rotation threshold", actor_telegram_id)
    await log_audit_event(session=session, actor_telegram_id=actor_telegram_id,
        action=f"fsub.set_threshold_{slot}", success=True, details=f"Set request threshold to {threshold}")
    return True, f"Channel {slot} will rotate after {threshold} confirmed join request(s)."


async def maybe_rotate_fsub_channel(
    session: AsyncSession, slot: int, active_channel_id: int, actor_telegram_id: int = 0
) -> bool:
    """Atomically rotate a slot after its unique confirmed-request count reaches threshold."""
    if slot not in _SLOT_KEYS:
        return False
    primary = _SLOT_KEYS[slot]
    secondary = _secondary_keys(slot)
    since_key = _configured_at_key(slot)
    keys = [*primary, *secondary, _threshold_key(slot), since_key]
    locked = await session.execute(select(Setting).where(Setting.key.in_(keys)).with_for_update())
    rows = {row.key: row for row in locked.scalars().all()}
    id_key, title_key, url_key = primary
    try:
        if int((rows.get(id_key).value or "").strip()) != active_channel_id:
            return False
        threshold = int((rows.get(_threshold_key(slot)).value or "0").strip())
        since = datetime.fromisoformat((rows.get(since_key).value or "").strip())
    except (AttributeError, TypeError, ValueError):
        return False
    if threshold < 1:
        return False
    count = await session.scalar(select(func.count(func.distinct(FSubPendingRequest.telegram_id))).where(
        FSubPendingRequest.channel_id == active_channel_id,
        FSubPendingRequest.state.in_(("CONFIRMED", "COMPLETED")),
        FSubPendingRequest.channel_id != 0,
        FSubPendingRequest.pending_at >= since,
    ))
    if int(count or 0) < threshold:
        return False
    session.sync_session.info["fsub_config_changed"] = True
    secondary_id, secondary_title, secondary_url = secondary
    fallback = rows.get(secondary_id)
    if fallback and fallback.value:
        # Promote fallback and clear fallback fields; this rotation happens once.
        for target_key, source_key in zip(primary, secondary):
            target = rows.get(target_key)
            if target is None:
                target = Setting(key=target_key, updated_by=actor_telegram_id)
                session.add(target)
            target.value = rows[source_key].value if rows.get(source_key) else None
            target.updated_by = actor_telegram_id
        for key in secondary:
            if rows.get(key):
                rows[key].value = ""
                rows[key].updated_by = actor_telegram_id
        config_row = rows.get(since_key)
        if config_row:
            config_row.value = datetime.now(timezone.utc).isoformat()
            config_row.updated_by = actor_telegram_id
    else:
        # Match reference behavior: deactivate the exhausted slot if no fallback exists.
        for key in primary:
            if rows.get(key):
                rows[key].value = ""
                rows[key].updated_by = actor_telegram_id
    logger.info("Rotated Force Subscribe channel slot=%s after threshold=%s", slot, threshold)
    return True


async def check_user_subscription(
    bot: Bot,
    user_id: int,
    channels: list[FSubChannel],
    *,
    requested_channel_ids: set[int] | None = None,
) -> SubscriptionCheckResult:
    """Check whether user_id is subscribed to all given channels.

    Fails closed on any Telegram API error so unverified users are never granted access.
    """
    if not channels:
        return SubscriptionCheckResult(is_subscribed=True, missing_channels=[])

    requested_channel_ids = requested_channel_ids or set()
    # Telegram reports a pending join request as "left". Treat its persisted
    # confirmation as satisfied so FSub is not repeated.
    to_check = [c for c in channels if c.channel_id not in requested_channel_ids]
    members = await _fetch_membership_results(bot, user_id, to_check)
    return _build_subscription_result(channels, to_check, members, user_id=user_id)


async def _fetch_membership_results(
    bot: Bot, user_id: int, channels: list[FSubChannel]
) -> dict[int, Any]:
    """Ask Telegram for each uncached membership concurrently (never cached)."""
    results = await asyncio.gather(
        *(bot.get_chat_member(chat_id=channel.channel_id, user_id=user_id) for channel in channels),
        return_exceptions=True,
    )
    return {channel.channel_id: result for channel, result in zip(channels, results)}


def _build_subscription_result(
    channels: list[FSubChannel],
    checked_channels: list[FSubChannel],
    members: dict[int, Any],
    requested_channel_ids: set[int] | None = None,
    *,
    user_id: int,
) -> SubscriptionCheckResult:
    requested_channel_ids = requested_channel_ids or set()

    missing: list[FSubChannel] = []
    for channel in checked_channels:
        if channel.channel_id in requested_channel_ids:
            continue
        member = members.get(channel.channel_id)
        if isinstance(member, asyncio.CancelledError):
            raise member
        if isinstance(member, TelegramAPIError):
            logger.warning(
                "FSub membership check API error: user_id=%s channel_id=%s err=%s",
                user_id,
                channel.channel_id,
                member,
            )
        elif isinstance(member, BaseException):
            logger.error(
                "FSub membership check unexpected error: user_id=%s channel_id=%s err=%s",
                user_id,
                channel.channel_id,
                member,
            )
        else:
            if _extract_status(member) not in SUBSCRIBED_STATUSES:
                missing.append(channel)
            continue
        return SubscriptionCheckResult(
            is_subscribed=False,
            missing_channels=list(channels),
            api_error=True,
            error_message="Subscription verification is temporarily unavailable. Please try again shortly.",
        )

    return SubscriptionCheckResult(
        is_subscribed=len(missing) == 0,
        missing_channels=missing,
        api_error=False,
    )


async def verify_user_access(
    session: AsyncSession,
    bot: Bot,
    user_id: int,
) -> tuple[list[FSubChannel], SubscriptionCheckResult]:
    """Load configured channels from DB and verify user membership."""
    channels = await get_configured_channels(session)
    if not channels:
        return [], SubscriptionCheckResult(is_subscribed=True, missing_channels=[])
    channel_ids = {channel.channel_id for channel in channels}
    async def _load_confirmed_requests() -> set[int]:
        request_result = await session.execute(
            select(UserFSubStatus.channel_id).where(
                UserFSubStatus.telegram_id == user_id,
                UserFSubStatus.channel_id.in_(channel_ids),
                UserFSubStatus.status == "CONFIRMED",
                UserFSubStatus.updated_at >= datetime.now(timezone.utc) - FSUB_REQUEST_STATUS_TTL,
            )
        )
        return set(request_result.scalars().all())

    # Do not cache either confirmed join-request state or actual membership.
    # Overlap the database lookup with Telegram's independent HTTPS calls.
    request_task = asyncio.create_task(_load_confirmed_requests())
    membership_tasks = {
        channel.channel_id: asyncio.create_task(
            bot.get_chat_member(chat_id=channel.channel_id, user_id=user_id)
        )
        for channel in channels
    }
    try:
        requested_channel_ids = await request_task
    except BaseException:
        for task in membership_tasks.values():
            task.cancel()
        await asyncio.gather(*membership_tasks.values(), return_exceptions=True)
        raise

    # If the DB quickly confirms a join request, cancel that channel's
    # unnecessary membership call and avoid waiting for its network response.
    confirmed_tasks = [
        task
        for channel_id, task in membership_tasks.items()
        if channel_id in requested_channel_ids
    ]
    cancelled_tasks = [task for task in confirmed_tasks if not task.done()]
    for task in cancelled_tasks:
        task.cancel()
    active_channels = [c for c in channels if c.channel_id not in requested_channel_ids]
    active_tasks = [membership_tasks[c.channel_id] for c in active_channels]
    member_results = await asyncio.gather(*active_tasks, return_exceptions=True)
    await asyncio.gather(*confirmed_tasks, return_exceptions=True)
    members = {
        channel.channel_id: result
        for channel, result in zip(active_channels, member_results)
    }
    result = _build_subscription_result(
        channels, channels, members, requested_channel_ids, user_id=user_id
    )
    return channels, result


async def get_fsub_request_counts(
    session: AsyncSession, channel_ids: set[int]
) -> dict[int, int]:
    """Count unique users with recorded requests for configured channels."""
    if not channel_ids:
        return {}
    rows = (await session.execute(
        select(
            FSubPendingRequest.channel_id,
            func.count(func.distinct(FSubPendingRequest.telegram_id)),
        )
        .where(
            FSubPendingRequest.channel_id.in_(channel_ids),
            FSubPendingRequest.state.in_(("CONFIRMED", "COMPLETED")),
        )
        .group_by(FSubPendingRequest.channel_id)
    )).all()
    return {int(channel_id): int(count) for channel_id, count in rows}


