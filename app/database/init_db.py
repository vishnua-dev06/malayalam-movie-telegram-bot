"""Database initialization: schema creation, connectivity check, default seeding."""

from __future__ import annotations

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.constants import DEFAULT_CATEGORIES, AdminRole, SettingKey
from app.core.logging import get_logger
from app.database.base import Base
from app.database.connection import get_session_factory, init_engine
from app.database.models import Admin, AuditLog, Category, Setting  # noqa: F401 - registers metadata

logger = get_logger(__name__)


async def check_connection() -> bool:
    """Ping the database. Returns True when reachable."""
    try:
        factory = get_session_factory()
        async with factory() as session:
            await session.execute(text("SELECT 1"))
        return True
    except Exception as exc:
        logger.error("Database connectivity check failed: %s: %s", type(exc).__name__, exc)
        return False


async def create_tables() -> None:
    """Create all tables from model metadata (development convenience).

    Production deployments should use Alembic migrations instead.
    """
    logger.info("Creating database tables")
    async with init_engine().begin() as conn:
        await conn.run_sync(Base.metadata.create_all)


async def init_owner(session: AsyncSession, owner_telegram_id: int | None = None) -> Admin | None:
    """Initialize the OWNER admin idempotently according to Phase 4A rules.

    1. If an active OWNER already exists, do not overwrite or reset them.
    2. If no OWNER exists and owner_telegram_id is provided, seed the OWNER.
    3. If owner_telegram_id is missing/None, log a warning without crashing.
    4. Do not expose the owner Telegram ID in logs or public messages.
    """
    # Check if an active OWNER already exists in the database
    existing_owner_stmt = select(Admin).where(
        Admin.role == AdminRole.OWNER.value,
        Admin.is_active.is_(True),
    )
    res = await session.execute(existing_owner_stmt)
    existing_owner = res.scalar_one_or_none()
    if existing_owner is not None:
        logger.info("Owner admin already initialized (preserved existing owner)")
        return existing_owner

    if owner_telegram_id is None:
        logger.warning(
            "OWNER_TELEGRAM_ID is not configured. Admin features require owner initialization."
        )
        return None

    # Check if an admin record already exists for this telegram_id
    admin_stmt = select(Admin).where(Admin.telegram_id == owner_telegram_id)
    admin_res = await session.execute(admin_stmt)
    admin = admin_res.scalar_one_or_none()

    if admin is not None:
        admin.role = AdminRole.OWNER.value
        admin.is_active = True
        logger.info("Promoted existing admin account to OWNER")
    else:
        admin = Admin(
            telegram_id=owner_telegram_id,
            role=AdminRole.OWNER.value,
            is_active=True,
        )
        session.add(admin)
        logger.info("Seeded initial owner admin")

    audit = AuditLog(
        actor_telegram_id=owner_telegram_id,
        action="owner.init",
        target_telegram_id=owner_telegram_id,
        success=True,
        details="Owner initialized from environment configuration",
    )
    session.add(audit)
    return admin


async def seed_defaults() -> None:
    """Insert the owner admin, default categories and default settings — idempotently."""
    settings = get_settings()
    factory = get_session_factory()

    async with factory() as session:
        # 1. Safe owner initialization (Phase 4A)
        owner_id = settings.owner_telegram_id
        await init_owner(session, owner_id)

        # 2. Default categories.
        for spec in DEFAULT_CATEGORIES:
            existing = await session.execute(
                select(Category).where(Category.slug == spec["slug"])
            )
            if existing.scalar_one_or_none() is None:
                session.add(Category(**spec))  # type: ignore[arg-type]
        logger.info("Seeded default categories (if missing)")

        # 3. Default settings.
        defaults: dict[str, tuple[str, str]] = {
            SettingKey.DEFAULT_SEARCH_BOT_URL: (
                settings.DEFAULT_SEARCH_BOT_URL,
                "Default Search Movie Bot URL used when a movie has no override",
            ),
            SettingKey.MAIN_BOT_NAME: (
                "Malayalam Movie Catalogue",
                "Display name of the main bot",
            ),
            SettingKey.CATALOGUE_PAGE_SIZE: (
                str(settings.CATALOGUE_PAGE_SIZE),
                "Movies shown per catalogue page",
            ),
            SettingKey.MOVIES_PER_ROW: (
                str(settings.MOVIES_PER_ROW),
                "Movie buttons per row (design: 2)",
            ),
        }
        for key, (value, description) in defaults.items():
            existing = await session.execute(select(Setting).where(Setting.key == key))
            if existing.scalar_one_or_none() is None:
                session.add(Setting(key=key, value=value, description=description))
        logger.info("Seeded default settings (if missing)")

        await session.commit()


async def init_database(create_schema: bool = True) -> bool:
    """Full initialization sequence. Returns True when the database is healthy.

    In production, schema must be managed by Alembic (run `alembic upgrade
    head` before deployment); create_schema should be False there.
    """
    if not await check_connection():
        return False
    if create_schema:
        await create_tables()
    await seed_defaults()
    return True
