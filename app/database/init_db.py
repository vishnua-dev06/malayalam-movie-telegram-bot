"""MongoDB startup checks, indexes, and idempotent default seeding."""

from __future__ import annotations

from datetime import UTC, datetime

from app.core.config import get_settings
from app.core.constants import DEFAULT_CATEGORIES, AdminRole, SettingKey
from app.core.logging import get_logger
from app.database.connection import get_database, get_client, init_engine
from app.database.documents import as_model, next_id
from app.database.models.admin import Admin

logger = get_logger(__name__)


async def init_owner(session=None, owner_telegram_id: int | None = None) -> Admin | None:
    """Seed an owner idempotently without replacing an existing active owner."""
    db = get_database()
    owner = await db.admins.find_one({"role": AdminRole.OWNER.value, "is_active": True})
    if owner is not None:
        return as_model(Admin, owner)
    if owner_telegram_id is None:
        logger.warning("OWNER_TELEGRAM_ID is not configured. Admin features require owner initialization.")
        return None
    now = datetime.now(UTC)
    row = await db.admins.find_one({"telegram_id": owner_telegram_id})
    if row:
        await db.admins.update_one({"telegram_id": owner_telegram_id},
                                   {"$set": {"role": AdminRole.OWNER.value, "is_active": True,
                                             "updated_at": now}})
        row.update({"role": AdminRole.OWNER.value, "is_active": True, "updated_at": now})
    else:
        row = {"id": await next_id("admins"), "telegram_id": owner_telegram_id,
               "role": AdminRole.OWNER.value, "is_active": True, "created_at": now,
               "updated_at": now}
        await db.admins.insert_one(row)
    await db.audit_logs.insert_one({
        "id": await next_id("audit_logs"), "actor_telegram_id": owner_telegram_id,
        "action": "owner.init", "target_telegram_id": owner_telegram_id,
        "success": True, "details": "Owner initialized from environment configuration",
        "created_at": now,
    })
    return as_model(Admin, row)


async def check_connection() -> bool:
    """Ping MongoDB and return whether the server responds."""
    try:
        await get_client().admin.command("ping")
        return True
    except Exception as exc:
        logger.error("MongoDB connectivity check failed: %s: %s", type(exc).__name__, exc)
        return False


async def create_indexes() -> None:
    """Create indexes used by catalogue, membership, clone, and broadcast paths."""
    db = get_database()
    await db.movies.create_index(
        [("category_id", 1), ("release_year", 1), ("is_active", 1), ("display_order", 1)],
        name="ix_movies_catalogue_category_year_active_order",
    )
    await db.movies.create_index([("is_active", 1), ("title", 1)], name="ix_movies_active_title")
    await db.movies.create_index([("id", 1)], unique=True, sparse=True, name="uq_movies_id")
    await db.categories.create_index([("slug", 1)], unique=True, name="uq_categories_slug")
    await db.categories.create_index([("id", 1)], unique=True, sparse=True, name="uq_categories_id")
    await db.users.create_index([("telegram_id", 1)], unique=True, name="uq_users_telegram_id")
    await db.users.create_index([("last_active_at", 1)], name="ix_users_last_active_at")
    await db.users.create_index([("is_blocked", 1)], name="ix_users_is_blocked")
    await db.user_fsub_status.create_index(
        [("telegram_id", 1), ("channel_id", 1)], unique=True,
        name="uq_user_fsub_status_telegram_channel",
    )
    await db.user_fsub_status.create_index([("updated_at", 1)], name="ix_user_fsub_status_updated")
    await db.broadcast_jobs.create_index(
        [("active_slot", 1)], unique=True, sparse=True, name="uq_broadcast_jobs_active_slot"
    )
    await db.broadcast_jobs.create_index(
        [("status", 1), ("created_at", 1)], name="ix_broadcast_jobs_status_created"
    )
    await db.broadcast_jobs.create_index([("job_id", 1)], unique=True, name="uq_broadcast_jobs_job_id")
    await db.broadcast_recipients.create_index(
        [("job_id", 1), ("telegram_id", 1)], unique=True,
        name="uq_broadcast_recipients_job_user",
    )
    await db.broadcast_recipients.create_index(
        [("job_id", 1), ("status", 1), ("telegram_id", 1)],
        name="ix_broadcast_recipients_job_status_user",
    )
    # Frequently queried supporting collections.
    await db.admins.create_index([("telegram_id", 1)], unique=True, name="uq_admins_telegram_id")
    await db.admins.create_index([("id", 1)], unique=True, sparse=True, name="uq_admins_id")
    await db.settings.create_index([("key", 1)], unique=True, name="uq_settings_key")
    await db.media_items.create_index([("movie_id", 1), ("is_active", 1), ("sort_order", 1)])
    await db.media_items.create_index([("id", 1)], unique=True, sparse=True, name="uq_media_items_id")
    await db.media_items.create_index(
        [("movie_id", 1), ("telegram_file_id", 1)], unique=True,
        partialFilterExpression={"is_active": True}, name="uq_media_movie_file_id",
    )
    await db.media_items.create_index(
        [("movie_id", 1), ("telegram_file_unique_id", 1)], unique=True,
        partialFilterExpression={"is_active": True, "telegram_file_unique_id": {"$type": "string"}},
        name="uq_media_movie_file_unique_id",
    )
    await db.media_items.create_index(
        [("movie_id", 1), ("storage_channel_id", 1), ("storage_message_id", 1)], unique=True,
        partialFilterExpression={"is_active": True, "storage_channel_id": {"$type": "number"},
                                 "storage_message_id": {"$type": "number"}},
        name="uq_media_movie_storage_message",
    )
    await db.movie_links.create_index([("movie_id", 1), ("is_active", 1)])
    await db.pending_uploads.create_index(
        [("channel_id", 1), ("message_id", 1)], unique=True, name="uq_pending_upload_channel_message"
    )
    await db.pending_uploads.create_index([("approval_status", 1), ("group_key", 1)])
    await db.movie_requests.create_index([("status", 1), ("created_at", 1)])
    await db.movie_requests.create_index([("user_telegram_id", 1), ("normalized_title", 1), ("created_at", 1)])
    await db.broadcast_recipients.create_index([("status", 1), ("claimed_at", 1)])
    await db.fsub_pending_requests.create_index(
        [("telegram_id", 1), ("channel_id", 1), ("session_id", 1)], unique=True
    )
    await db.fsub_continuation_jobs.create_index([("state", 1), ("created_at", 1)])
    await db.fsub_continuation_jobs.create_index([("job_id", 1)], unique=True, name="uq_fsub_continuation_job_id")
    await db.fsub_continuation_jobs.create_index(
        [("telegram_id", 1), ("session_id", 1)], unique=True,
        name="uq_fsub_continuation_user_session",
    )
    await db.fsub_outbox.create_index([("state", 1), ("created_at", 1)])
    await db.fsub_outbox.create_index([("outbox_id", 1)], unique=True, name="uq_fsub_outbox_id")
    await db.bot_instances.create_index(
        [("is_active", 1)], unique=True,
        partialFilterExpression={"is_active": True, "is_main_bot": False},
        name="uq_bot_instances_one_active_clone",
    )
    await db.fsm_states.create_index([("key", 1)], unique=True, name="uq_fsm_states_key")
    await db.fsm_states.create_index(
        [("updated_at", 1)], expireAfterSeconds=30 * 86400, name="ix_fsm_states_ttl"
    )


async def seed_defaults() -> None:
    """Idempotently seed the owner, categories, and runtime defaults."""
    settings = get_settings()
    db = get_database()
    now = datetime.now(UTC)
    await init_owner(owner_telegram_id=settings.owner_telegram_id)

    for category in DEFAULT_CATEGORIES:
        current = await db.categories.find_one({"slug": category["slug"]}, {"_id": 0, "id": 1})
        category_id = current.get("id") if current else await next_id("categories")
        await db.categories.update_one(
            {"slug": category["slug"]},
            {"$setOnInsert": {**category, "id": category_id,
                               "is_active": True, "display_order": 0, "created_at": now}},
            upsert=True,
        )
    defaults = {
        SettingKey.DEFAULT_SEARCH_BOT_URL: (settings.DEFAULT_SEARCH_BOT_URL,
            "Default Search Movie Bot URL used when a movie has no override"),
        SettingKey.MAIN_BOT_NAME: ("Malayalam Movie Catalogue", "Display name of the main bot"),
        SettingKey.CATALOGUE_PAGE_SIZE: (str(settings.CATALOGUE_PAGE_SIZE), "Movies shown per catalogue page"),
        SettingKey.MOVIES_PER_ROW: (str(settings.MOVIES_PER_ROW), "Movie buttons per row (design: 2)"),
    }
    for key, (value, description) in defaults.items():
        current = await db.settings.find_one({"key": str(key)}, {"_id": 0, "id": 1})
        setting_id = current.get("id") if current else await next_id("settings")
        await db.settings.update_one(
            {"key": str(key)},
            {"$setOnInsert": {"key": str(key), "value": value, "description": description,
                               "id": setting_id, "created_at": now, "updated_at": now}},
            upsert=True,
        )


async def init_database(create_schema: bool = True) -> bool:
    """Initialize MongoDB: connect, ping, ensure indexes, and seed defaults."""
    init_engine()
    if not await check_connection():
        return False
    try:
        await create_indexes()
        await seed_defaults()
        return True
    except Exception:
        logger.exception("MongoDB initialization failed")
        return False
