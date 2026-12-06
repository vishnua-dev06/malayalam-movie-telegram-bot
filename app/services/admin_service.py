"""Admin authorization and management service.

Centralizes role/permission checks and provides admin management operations
with strict OWNER protection and audit trail logging.
"""

from __future__ import annotations

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import event
from sqlalchemy.orm import Session
import time

from app.core.constants import AdminPermission, AdminRole
from app.core.logging import get_logger
from app.database.models.admin import Admin
from app.database.models.category import Category
from app.database.models.movie import Movie
from app.database.models.user import User
from app.services.audit_service import log_audit_event
from app.services.cache_support import is_postgresql_session

logger = get_logger(__name__)

_MENU_ADMIN_CACHE_TTL = 5.0
_menu_admin_ids: frozenset[int] | None = None
_menu_admin_cache_until = 0.0


def invalidate_menu_admin_cache() -> None:
    """Invalidate the menu-only admin presence snapshot in this process."""
    global _menu_admin_ids, _menu_admin_cache_until
    _menu_admin_ids = None
    _menu_admin_cache_until = 0.0


@event.listens_for(Session, "before_flush")
def _mark_admin_presence_changed(session: Session, flush_context, instances) -> None:
    if any(isinstance(row, Admin) for row in (*session.new, *session.dirty, *session.deleted)):
        session.info["admin_presence_changed"] = True


@event.listens_for(Session, "after_commit")
def _invalidate_admin_presence_after_commit(session: Session) -> None:
    if session.info.pop("admin_presence_changed", False):
        invalidate_menu_admin_cache()


@event.listens_for(Session, "after_rollback")
def _clear_rolled_back_admin_change(session: Session) -> None:
    session.info.pop("admin_presence_changed", None)


# --- Authorization checks ---


async def get_admin(
    session: AsyncSession, telegram_id: int, include_inactive: bool = False
) -> Admin | None:
    """Fetch an admin by Telegram user ID.

    By default, returns only active admins.
    """
    stmt = select(Admin).where(Admin.telegram_id == telegram_id)
    if not include_inactive:
        stmt = stmt.where(Admin.is_active.is_(True))
    result = await session.execute(stmt)
    return result.scalar_one_or_none()


async def is_admin(session: AsyncSession, telegram_id: int) -> bool:
    """True if telegram_id belongs to an active administrator."""
    admin = await get_admin(session, telegram_id, include_inactive=False)
    return admin is not None


async def is_admin_for_menu(session: AsyncSession, telegram_id: int) -> bool:
    """Cached presence check used only to render the non-authoritative menu."""
    global _menu_admin_ids, _menu_admin_cache_until
    if not is_postgresql_session(session):
        return await is_admin(session, telegram_id)
    cached = get_cached_menu_admin_presence(telegram_id)
    if cached is not None:
        return cached
    return await refresh_menu_admin_cache(session, telegram_id)


def get_cached_menu_admin_presence(telegram_id: int) -> bool | None:
    """Return cached menu presence, or None when a DB refresh is required."""
    if _menu_admin_ids is None or time.monotonic() >= _menu_admin_cache_until:
        return None
    return telegram_id in _menu_admin_ids


async def refresh_menu_admin_cache(
    session: AsyncSession, telegram_id: int | None = None
) -> bool:
    """Load active administrator IDs for menu rendering and optionally test one."""
    global _menu_admin_ids, _menu_admin_cache_until
    result = await session.execute(
        select(Admin.telegram_id).where(Admin.is_active.is_(True))
    )
    _menu_admin_ids = frozenset(result.scalars().all())
    _menu_admin_cache_until = time.monotonic() + _MENU_ADMIN_CACHE_TTL
    return telegram_id in _menu_admin_ids if telegram_id is not None else True


async def has_permission(
    session: AsyncSession, telegram_id: int, permission: str
) -> bool:
    """True if active admin exists and possesses the requested permission."""
    admin = await get_admin(session, telegram_id, include_inactive=False)
    if admin is None:
        return False
    return admin.has_permission(permission)


async def is_owner(session: AsyncSession, telegram_id: int) -> bool:
    """True if telegram_id belongs to an active OWNER admin."""
    admin = await get_admin(session, telegram_id, include_inactive=False)
    return admin is not None and admin.is_owner()


async def list_admins(
    session: AsyncSession, include_inactive: bool = True
) -> list[Admin]:
    """Return all admins ordered by role and creation date."""
    stmt = select(Admin).order_by(Admin.id.asc())
    if not include_inactive:
        stmt = stmt.where(Admin.is_active.is_(True))
    result = await session.execute(stmt)
    return list(result.scalars().all())


# --- Administrative Management (OWNER only) ---


async def add_admin(
    session: AsyncSession,
    actor_telegram_id: int,
    target_telegram_id: int,
    role: str | AdminRole,
    username: str | None = None,
    first_name: str | None = None,
) -> tuple[bool, str, Admin | None]:
    """Add a new administrator (ADMIN or CONTENT_ADMIN).

    Strict restrictions:
    - Actor must have admins.manage permission (OWNER).
    - Cannot create another OWNER.
    - Cannot add self.
    - Target ID must be a positive integer.
    """
    # 1. Actor permission check
    actor = await get_admin(session, actor_telegram_id, include_inactive=False)
    if actor is None or not actor.has_permission(AdminPermission.ADMINS_MANAGE):
        await log_audit_event(
            session,
            actor_telegram_id=actor_telegram_id,
            action="unauthorized.admin_add",
            target_telegram_id=target_telegram_id,
            success=False,
            details="Actor lacks admins.manage permission",
        )
        return False, "You do not have permission to manage administrators.", None

    # 2. Target role validation
    role_val = role.value if isinstance(role, AdminRole) else str(role).upper()
    if role_val == AdminRole.OWNER.value:
        await log_audit_event(
            session,
            actor_telegram_id=actor_telegram_id,
            action="admin.add_failed",
            target_telegram_id=target_telegram_id,
            success=False,
            details="Attempted to create another OWNER through UI",
        )
        return False, "Cannot create another OWNER administrator.", None

    if role_val not in (AdminRole.ADMIN.value, AdminRole.CONTENT_ADMIN.value):
        return False, f"Invalid admin role: {role_val}", None

    # 3. Target Telegram ID validation
    if not isinstance(target_telegram_id, int) or target_telegram_id <= 0:
        return False, "Target Telegram ID must be a positive integer.", None

    if target_telegram_id == actor_telegram_id:
        return False, "Cannot add yourself.", None

    # 4. Check if target admin already exists
    existing = await get_admin(session, target_telegram_id, include_inactive=True)
    if existing is not None:
        # Protect existing OWNER from any role changes or reactivation via add_admin
        if existing.role == AdminRole.OWNER.value:
            await log_audit_event(
                session,
                actor_telegram_id=actor_telegram_id,
                action="admin.add_failed",
                target_telegram_id=target_telegram_id,
                success=False,
                details="Attempted to modify or demote an existing OWNER account via add_admin",
            )
            return False, "Cannot modify or demote an existing OWNER account.", existing

        if existing.is_active:
            return False, f"Admin {target_telegram_id} is already active.", existing

        # Reactivate and update role
        existing.is_active = True
        existing.role = role_val
        if username:
            existing.username = username
        if first_name:
            existing.first_name = first_name
        existing.added_by = actor.id

        await log_audit_event(
            session,
            actor_telegram_id=actor_telegram_id,
            action="admin.reactivate_as_new",
            target_telegram_id=target_telegram_id,
            success=True,
            details=f"Reactivated inactive admin with role {role_val}",
        )
        return True, f"Admin reactivated successfully with role {role_val}.", existing

    # 5. Create new admin
    new_admin = Admin(
        telegram_id=target_telegram_id,
        username=username,
        first_name=first_name,
        role=role_val,
        is_active=True,
        added_by=actor.id,
    )
    session.add(new_admin)

    await log_audit_event(
        session,
        actor_telegram_id=actor_telegram_id,
        action="admin.add",
        target_telegram_id=target_telegram_id,
        success=True,
        details=f"Added new admin with role {role_val}",
    )
    return True, f"Admin added successfully with role {role_val}.", new_admin


async def deactivate_admin(
    session: AsyncSession,
    actor_telegram_id: int,
    target_telegram_id: int,
) -> tuple[bool, str]:
    """Deactivate an administrator account.

    Strict restrictions:
    - Actor must have admins.manage permission.
    - Cannot deactivate self.
    - Cannot deactivate OWNER.
    """
    actor = await get_admin(session, actor_telegram_id, include_inactive=False)
    if actor is None or not actor.has_permission(AdminPermission.ADMINS_MANAGE):
        await log_audit_event(
            session,
            actor_telegram_id=actor_telegram_id,
            action="unauthorized.admin_deactivate",
            target_telegram_id=target_telegram_id,
            success=False,
            details="Actor lacks admins.manage permission",
        )
        return False, "You do not have permission to manage administrators."

    if target_telegram_id == actor_telegram_id:
        return False, "You cannot deactivate your own account."

    target = await get_admin(session, target_telegram_id, include_inactive=True)
    if target is None:
        return False, "Target administrator not found."

    if target.role == AdminRole.OWNER.value:
        await log_audit_event(
            session,
            actor_telegram_id=actor_telegram_id,
            action="admin.deactivate_failed",
            target_telegram_id=target_telegram_id,
            success=False,
            details="Attempted to deactivate OWNER account",
        )
        return False, "The OWNER account cannot be deactivated."

    if not target.is_active:
        return False, "Administrator is already deactivated."

    target.is_active = False
    await log_audit_event(
        session,
        actor_telegram_id=actor_telegram_id,
        action="admin.deactivate",
        target_telegram_id=target_telegram_id,
        success=True,
        details=f"Deactivated admin {target_telegram_id}",
    )
    return True, f"Admin {target_telegram_id} has been deactivated."


async def reactivate_admin(
    session: AsyncSession,
    actor_telegram_id: int,
    target_telegram_id: int,
) -> tuple[bool, str]:
    """Reactivate a previously deactivated administrator."""
    actor = await get_admin(session, actor_telegram_id, include_inactive=False)
    if actor is None or not actor.has_permission(AdminPermission.ADMINS_MANAGE):
        await log_audit_event(
            session,
            actor_telegram_id=actor_telegram_id,
            action="unauthorized.admin_reactivate",
            target_telegram_id=target_telegram_id,
            success=False,
            details="Actor lacks admins.manage permission",
        )
        return False, "You do not have permission to manage administrators."

    target = await get_admin(session, target_telegram_id, include_inactive=True)
    if target is None:
        return False, "Target administrator not found."

    if target.is_active:
        return False, "Administrator is already active."

    target.is_active = True
    await log_audit_event(
        session,
        actor_telegram_id=actor_telegram_id,
        action="admin.reactivate",
        target_telegram_id=target_telegram_id,
        success=True,
        details=f"Reactivated admin {target_telegram_id}",
    )
    return True, f"Admin {target_telegram_id} has been reactivated."


async def change_admin_role(
    session: AsyncSession,
    actor_telegram_id: int,
    target_telegram_id: int,
    new_role: str | AdminRole,
) -> tuple[bool, str]:
    """Change role of an administrator (ADMIN <-> CONTENT_ADMIN).

    Strict restrictions:
    - Actor must have admins.manage permission.
    - Cannot promote anyone to OWNER.
    - Cannot demote/change role of OWNER.
    """
    actor = await get_admin(session, actor_telegram_id, include_inactive=False)
    if actor is None or not actor.has_permission(AdminPermission.ADMINS_MANAGE):
        await log_audit_event(
            session,
            actor_telegram_id=actor_telegram_id,
            action="unauthorized.admin_role_change",
            target_telegram_id=target_telegram_id,
            success=False,
            details="Actor lacks admins.manage permission",
        )
        return False, "You do not have permission to manage administrators."

    role_val = new_role.value if isinstance(new_role, AdminRole) else str(new_role).upper()
    if role_val == AdminRole.OWNER.value:
        return False, "Cannot promote an administrator to OWNER."

    if role_val not in (AdminRole.ADMIN.value, AdminRole.CONTENT_ADMIN.value):
        return False, f"Invalid role: {role_val}."

    target = await get_admin(session, target_telegram_id, include_inactive=True)
    if target is None:
        return False, "Target administrator not found."

    if target.role == AdminRole.OWNER.value:
        await log_audit_event(
            session,
            actor_telegram_id=actor_telegram_id,
            action="admin.role_change_failed",
            target_telegram_id=target_telegram_id,
            success=False,
            details="Attempted to change OWNER role",
        )
        return False, "The OWNER role cannot be modified."

    old_role = target.role
    target.role = role_val
    await log_audit_event(
        session,
        actor_telegram_id=actor_telegram_id,
        action="admin.role_change",
        target_telegram_id=target_telegram_id,
        success=True,
        details=f"Role changed from {old_role} to {role_val}",
    )
    return True, f"Admin role changed to {role_val}."


async def get_catalogue_stats(session: AsyncSession) -> dict[str, int]:
    """Aggregate statistics for admin dashboard."""
    movie_count = (await session.execute(select(func.count(Movie.id)))).scalar() or 0
    active_movies = (
        await session.execute(
            select(func.count(Movie.id)).where(Movie.is_active.is_(True))
        )
    ).scalar() or 0
    cat_count = (await session.execute(select(func.count(Category.id)))).scalar() or 0
    user_count = (await session.execute(select(func.count(User.id)))).scalar() or 0
    admin_count = (
        await session.execute(
            select(func.count(Admin.id)).where(Admin.is_active.is_(True))
        )
    ).scalar() or 0

    return {
        "total_movies": movie_count,
        "active_movies": active_movies,
        "categories": cat_count,
        "users": user_count,
        "active_admins": admin_count,
    }
