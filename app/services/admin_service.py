"""MongoDB admin authorization, management, and dashboard statistics."""

from __future__ import annotations

import time
import asyncio
from datetime import UTC, datetime

from app.core.constants import AdminPermission, AdminRole
from app.database.connection import get_database
from app.database.documents import as_model, next_id
from app.database.models.admin import Admin
from app.services.audit_service import log_audit_event

_MENU_ADMIN_CACHE_TTL = 5.0
_menu_admin_ids: frozenset[int] | None = None
_menu_admin_cache_until = 0.0


def invalidate_menu_admin_cache() -> None:
    global _menu_admin_ids, _menu_admin_cache_until
    _menu_admin_ids, _menu_admin_cache_until = None, 0.0


async def get_admin(session, telegram_id: int, include_inactive: bool = False) -> Admin | None:
    query = {"telegram_id": telegram_id}
    if not include_inactive:
        query["is_active"] = True
    return as_model(Admin, await get_database().admins.find_one(query))


async def is_admin(session, telegram_id: int) -> bool:
    return await get_admin(session, telegram_id) is not None


def get_cached_menu_admin_presence(telegram_id: int) -> bool | None:
    if _menu_admin_ids is None or time.monotonic() >= _menu_admin_cache_until:
        return None
    return telegram_id in _menu_admin_ids


async def refresh_menu_admin_cache(session=None, telegram_id: int | None = None) -> bool:
    global _menu_admin_ids, _menu_admin_cache_until
    docs = await get_database().admins.find({"is_active": True}, {"_id": 0, "telegram_id": 1}).to_list(None)
    _menu_admin_ids = frozenset(int(row["telegram_id"]) for row in docs)
    _menu_admin_cache_until = time.monotonic() + _MENU_ADMIN_CACHE_TTL
    return telegram_id in _menu_admin_ids if telegram_id is not None else True


async def is_admin_for_menu(session, telegram_id: int) -> bool:
    cached = get_cached_menu_admin_presence(telegram_id)
    return cached if cached is not None else await refresh_menu_admin_cache(session, telegram_id)


async def has_permission(session, telegram_id: int, permission: str) -> bool:
    admin = await get_admin(session, telegram_id)
    return bool(admin and admin.has_permission(permission))


async def is_owner(session, telegram_id: int) -> bool:
    admin = await get_admin(session, telegram_id)
    return bool(admin and admin.is_owner())


async def list_admins(session=None, include_inactive: bool = True) -> list[Admin]:
    query = {} if include_inactive else {"is_active": True}
    cursor = get_database().admins.find(query).sort("id", 1)
    return [as_model(Admin, row) async for row in cursor]


async def add_admin(session, actor_telegram_id: int, target_telegram_id: int,
                    role: str | AdminRole, username: str | None = None,
                    first_name: str | None = None) -> tuple[bool, str, Admin | None]:
    actor = await get_admin(session, actor_telegram_id)
    if not actor or not actor.has_permission(AdminPermission.ADMINS_MANAGE):
        await log_audit_event(session, actor_telegram_id, "unauthorized.admin_add", target_telegram_id,
                              False, "Actor lacks admins.manage permission")
        return False, "You do not have permission to manage administrators.", None
    role_value = role.value if isinstance(role, AdminRole) else str(role).upper()
    if role_value == AdminRole.OWNER.value:
        await log_audit_event(session, actor_telegram_id, "admin.add_failed", target_telegram_id,
                              False, "Attempted to create another OWNER through UI")
        return False, "Cannot create another OWNER administrator.", None
    if role_value not in (AdminRole.ADMIN.value, AdminRole.CONTENT_ADMIN.value):
        return False, f"Invalid admin role: {role_value}", None
    if not isinstance(target_telegram_id, int) or target_telegram_id <= 0:
        return False, "Target Telegram ID must be a positive integer.", None
    if target_telegram_id == actor_telegram_id:
        return False, "Cannot add yourself.", None
    db = get_database()
    existing_doc = await db.admins.find_one({"telegram_id": target_telegram_id})
    now = datetime.now(UTC)
    if existing_doc:
        existing = as_model(Admin, existing_doc)
        if existing.role == AdminRole.OWNER.value:
            await log_audit_event(session, actor_telegram_id, "admin.add_failed", target_telegram_id,
                                  False, "Attempted to modify or demote an existing OWNER")
            return False, "Cannot modify or demote an existing OWNER account.", existing
        if existing.is_active:
            return False, f"Admin {target_telegram_id} is already active.", existing
        values = {"is_active": True, "role": role_value, "added_by": existing.added_by,
                  "updated_at": now}
        if username:
            values["username"] = username
        if first_name:
            values["first_name"] = first_name
        values["added_by"] = actor.id
        await db.admins.update_one({"telegram_id": target_telegram_id, "is_active": False},
                                   {"$set": values})
        await log_audit_event(session, actor_telegram_id, "admin.reactivate_as_new", target_telegram_id,
                              True, f"Reactivated inactive admin with role {role_value}")
    else:
        row = {"id": await next_id("admins"), "telegram_id": target_telegram_id,
               "username": username, "first_name": first_name, "role": role_value,
               "is_active": True, "added_by": actor.id, "created_at": now, "updated_at": now}
        try:
            await db.admins.insert_one(row)
        except Exception:
            return False, f"Admin {target_telegram_id} is already registered.", await get_admin(session, target_telegram_id, True)
        await log_audit_event(session, actor_telegram_id, "admin.add", target_telegram_id,
                              True, f"Added new admin with role {role_value}")
        existing = as_model(Admin, row)
    invalidate_menu_admin_cache()
    return True, f"Admin {'reactivated successfully' if existing_doc else 'added successfully'} with role {role_value}.", existing


async def deactivate_admin(session, actor_telegram_id: int, target_telegram_id: int) -> tuple[bool, str]:
    actor = await get_admin(session, actor_telegram_id)
    if not actor or not actor.has_permission(AdminPermission.ADMINS_MANAGE):
        await log_audit_event(session, actor_telegram_id, "unauthorized.admin_deactivate", target_telegram_id,
                              False, "Actor lacks admins.manage permission")
        return False, "You do not have permission to manage administrators."
    if target_telegram_id == actor_telegram_id:
        return False, "You cannot deactivate your own account."
    target = await get_admin(session, target_telegram_id, True)
    if not target:
        return False, "Target administrator not found."
    if target.role == AdminRole.OWNER.value:
        await log_audit_event(session, actor_telegram_id, "admin.deactivate_failed", target_telegram_id,
                              False, "Attempted to deactivate OWNER account")
        return False, "The OWNER account cannot be deactivated."
    if not target.is_active:
        return False, "Administrator is already deactivated."
    await get_database().admins.update_one({"telegram_id": target_telegram_id, "is_active": True},
                                           {"$set": {"is_active": False}})
    invalidate_menu_admin_cache()
    await log_audit_event(session, actor_telegram_id, "admin.deactivate", target_telegram_id,
                          True, f"Deactivated admin {target_telegram_id}")
    return True, f"Admin {target_telegram_id} has been deactivated."


async def reactivate_admin(session, actor_telegram_id: int, target_telegram_id: int) -> tuple[bool, str]:
    actor = await get_admin(session, actor_telegram_id)
    if not actor or not actor.has_permission(AdminPermission.ADMINS_MANAGE):
        await log_audit_event(session, actor_telegram_id, "unauthorized.admin_reactivate", target_telegram_id,
                              False, "Actor lacks admins.manage permission")
        return False, "You do not have permission to manage administrators."
    target = await get_admin(session, target_telegram_id, True)
    if not target:
        return False, "Target administrator not found."
    if target.is_active:
        return False, "Administrator is already active."
    await get_database().admins.update_one({"telegram_id": target_telegram_id, "is_active": False},
                                           {"$set": {"is_active": True}})
    invalidate_menu_admin_cache()
    await log_audit_event(session, actor_telegram_id, "admin.reactivate", target_telegram_id,
                          True, f"Reactivated admin {target_telegram_id}")
    return True, f"Admin {target_telegram_id} has been reactivated."


async def change_admin_role(session, actor_telegram_id: int, target_telegram_id: int,
                            new_role: str | AdminRole) -> tuple[bool, str]:
    actor = await get_admin(session, actor_telegram_id)
    if not actor or not actor.has_permission(AdminPermission.ADMINS_MANAGE):
        await log_audit_event(session, actor_telegram_id, "unauthorized.admin_role_change", target_telegram_id,
                              False, "Actor lacks admins.manage permission")
        return False, "You do not have permission to manage administrators."
    role_value = new_role.value if isinstance(new_role, AdminRole) else str(new_role).upper()
    if role_value == AdminRole.OWNER.value:
        return False, "Cannot promote an administrator to OWNER."
    if role_value not in (AdminRole.ADMIN.value, AdminRole.CONTENT_ADMIN.value):
        return False, f"Invalid role: {role_value}."
    target = await get_admin(session, target_telegram_id, True)
    if not target:
        return False, "Target administrator not found."
    if target.role == AdminRole.OWNER.value:
        await log_audit_event(session, actor_telegram_id, "admin.role_change_failed", target_telegram_id,
                              False, "Attempted to change OWNER role")
        return False, "The OWNER role cannot be modified."
    old_role = target.role
    await get_database().admins.update_one({"telegram_id": target_telegram_id},
                                           {"$set": {"role": role_value}})
    await log_audit_event(session, actor_telegram_id, "admin.role_change", target_telegram_id,
                          True, f"Role changed from {old_role} to {role_value}")
    return True, f"Admin role changed to {role_value}."


async def get_catalogue_stats(session=None) -> dict[str, int]:
    db = get_database()
    total_movies, active_movies, categories, users, admins = await asyncio.gather(
        db.movies.count_documents({}), db.movies.count_documents({"is_active": True}),
        db.categories.count_documents({}), db.users.count_documents({}),
        db.admins.count_documents({"is_active": True}),
    )
    return {"total_movies": total_movies, "active_movies": active_movies,
            "categories": categories, "users": users, "active_admins": admins}
