"""Admin model — multi-admin support with role-based foundations."""

from __future__ import annotations

from datetime import datetime

import sqlalchemy as sa
from sqlalchemy import BigInteger, Boolean, DateTime, ForeignKey, Integer, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.constants import AdminRole, role_has_permission
from app.database.base import Base


class Admin(Base):
    __tablename__ = "admins"
    __table_args__ = (UniqueConstraint("telegram_id", name="uq_admins_telegram_id"),)

    def __init__(self, **kwargs: object) -> None:
        kwargs.setdefault("is_active", True)
        super().__init__(**kwargs)

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    telegram_id: Mapped[int] = mapped_column(BigInteger, nullable=False, index=True, unique=True)
    username: Mapped[str | None] = mapped_column(String(64), nullable=True)
    first_name: Mapped[str | None] = mapped_column(String(128), nullable=True)
    role: Mapped[str] = mapped_column(
        String(32), default=AdminRole.ADMIN.value, nullable=False, index=True
    )
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    added_by: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("admins.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=sa.text("now()"), onupdate=sa.text("now()"), nullable=False
    )

    # Self-referential: which admin added this one.
    added_by_admin: Mapped["Admin | None"] = relationship(
        "Admin", remote_side=[id], lazy="selectin"
    )

    def has_role(self, role: AdminRole | str) -> bool:
        expected = role.value if isinstance(role, AdminRole) else role
        return self.role == expected

    def at_least(self, role: AdminRole | str) -> bool:
        try:
            target = AdminRole(role) if isinstance(role, str) else role
            own = AdminRole(self.role)
        except ValueError:
            return False
        return own.at_least(target)

    def has_permission(self, permission: str) -> bool:
        if not self.is_active:
            return False
        return role_has_permission(self.role, permission)

    def is_owner(self) -> bool:
        return self.is_active and self.role == AdminRole.OWNER.value

    def is_admin(self) -> bool:
        return self.is_active and self.role in (AdminRole.OWNER.value, AdminRole.ADMIN.value)

    def is_content_admin(self) -> bool:
        return self.is_active and self.role == AdminRole.CONTENT_ADMIN.value

    def __repr__(self) -> str:  # pragma: no cover
        return f"<Admin id={self.id} telegram_id={self.telegram_id} role={self.role} active={self.is_active}>"

