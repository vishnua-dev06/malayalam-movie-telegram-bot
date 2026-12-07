"""MenuButton model — dynamic, database-driven menu definitions (rendering later)."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import Boolean, DateTime, Integer, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.database.base import Base, TimestampMixin


class MenuButton(TimestampMixin, Base):
    __tablename__ = "menu_buttons"
    __table_args__ = (
        UniqueConstraint("parent_menu", "button_text", name="uq_menu_buttons_parent_text"),
    )

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    button_text: Mapped[str] = mapped_column(String(128), nullable=False)
    # CATEGORY | YEAR | MOVIE | URL | CALLBACK | MENU
    action_type: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    # Meaning depends on action_type: category slug, year, URL, callback data,
    # or the name of the menu to open.
    target: Mapped[str | None] = mapped_column(String(256), nullable=True)
    # Name of the parent menu; NULL = top-level menu.
    parent_menu: Mapped[str | None] = mapped_column(String(128), nullable=True, index=True)
    display_order: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default="now()", nullable=False
    )

    def __repr__(self) -> str:  # pragma: no cover
        return f"<MenuButton id={self.id} text={self.button_text!r}>"
