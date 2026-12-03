"""Permission guards and Aiogram filters for administrative security.

Enforces server-side authorization on every admin command and message action.
Rejects unauthorized access with a standardized polite message and audit log entry.
"""

from __future__ import annotations

from aiogram.filters import BaseFilter
from aiogram.types import Message
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.constants import AdminPermission, AdminRole
from app.core.logging import get_logger
from app.database.connection import get_session
from app.database.models.admin import Admin
from app.services import admin_service, audit_service

logger = get_logger(__name__)

UNAUTHORIZED_MESSAGE = "⛔ You don't have permission to access this feature."


class IsAdminFilter(BaseFilter):
    """Aiogram filter that allows only active administrators."""

    async def __call__(self, event: Message) -> bool:
        user = event.from_user
        if user is None:
            return False
        async with get_session() as session:
            return await admin_service.is_admin(session, user.id)


class HasPermissionFilter(BaseFilter):
    """Aiogram filter requiring a specific administrative permission."""

    def __init__(self, permission: str | AdminPermission) -> None:
        self.permission = (
            permission.value if isinstance(permission, AdminPermission) else permission
        )

    async def __call__(self, event: Message) -> bool:
        user = event.from_user
        if user is None:
            return False
        async with get_session() as session:
            return await admin_service.has_permission(session, user.id, self.permission)


class HasRoleFilter(BaseFilter):
    """Aiogram filter requiring at least the specified AdminRole."""

    def __init__(self, min_role: AdminRole) -> None:
        self.min_role = min_role

    async def __call__(self, event: Message) -> bool:
        user = event.from_user
        if user is None:
            return False
        async with get_session() as session:
            admin = await admin_service.get_admin(session, user.id, include_inactive=False)
            if admin is None:
                return False
            return admin.at_least(self.min_role)


async def guard_admin(
    event: Message,
    session: AsyncSession,
    required_permission: str | AdminPermission | None = None,
) -> Admin | None:
    """Server-side authorization guard.

    Verifies user identity, active admin status, and permission level.
    If unauthorized:
    - Logs an 'unauthorized.access' audit event.
    - Sends the standard polite rejection message.
    - Returns None to abort handler execution.
    If authorized:
    - Returns the verified Admin model instance.
    """
    user = event.from_user
    if user is None:
        return None

    admin = await admin_service.get_admin(session, user.id, include_inactive=False)

    perm_str = (
        required_permission.value
        if isinstance(required_permission, AdminPermission)
        else required_permission
    )

    is_authorized = True
    rejection_detail = ""

    if admin is None:
        is_authorized = False
        rejection_detail = "Non-admin or inactive account"
    elif perm_str and not admin.has_permission(perm_str):
        is_authorized = False
        rejection_detail = f"Lacks required permission '{perm_str}'"

    if not is_authorized:
        await audit_service.log_audit_event(
            session=session,
            actor_telegram_id=user.id,
            action="unauthorized.access",
            success=False,
            details=rejection_detail,
        )
        await session.commit()
        await event.answer(UNAUTHORIZED_MESSAGE)
        return None

    return admin
