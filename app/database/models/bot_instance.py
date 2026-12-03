"""BotInstance model — clone bots sharing the central catalogue (Phase-later feature)."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import BigInteger, Boolean, DateTime, ForeignKey, Index, Integer, String, text
from sqlalchemy.orm import Mapped, mapped_column

from app.database.base import Base


class BotInstance(Base):
    __tablename__ = "bot_instances"

    __table_args__ = (
        Index(
            "uq_bot_instances_one_active_clone",
            "is_active",
            unique=True,
            postgresql_where=text("is_active IS TRUE AND is_main_bot IS FALSE"),
            sqlite_where=text("is_active = 1 AND is_main_bot = 0"),
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    # Encrypted at rest with Fernet (key from TOKEN_ENCRYPTION_KEY).
    # Never stored or logged in plaintext.
    bot_token_encrypted: Mapped[str] = mapped_column(String(1024), nullable=False)
    bot_username: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    bot_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True, index=True)
    display_name: Mapped[str | None] = mapped_column(String(128), nullable=True)
    is_main_bot: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    created_by: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("admins.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default="now()", nullable=False
    )
    last_started_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    def __repr__(self) -> str:  # pragma: no cover
        return f"<BotInstance id={self.id} is_main_bot={self.is_main_bot}>"
