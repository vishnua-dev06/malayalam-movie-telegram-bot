"""MovieRequest model — user-submitted movie requests with status tracking."""

from __future__ import annotations

from sqlalchemy import (
    BigInteger,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.core.constants import MovieRequestStatus
from app.database.base import Base, TimestampMixin


class MovieRequest(TimestampMixin, Base):
    __tablename__ = "movie_requests"

    def __init__(self, **kwargs: object) -> None:
        kwargs.setdefault("status", MovieRequestStatus.PENDING.value)
        super().__init__(**kwargs)

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    user_telegram_id: Mapped[int] = mapped_column(BigInteger, nullable=False, index=True)
    username: Mapped[str | None] = mapped_column(String(64), nullable=True)

    movie_title: Mapped[str] = mapped_column(String(256), nullable=False)
    normalized_title: Mapped[str] = mapped_column(String(256), nullable=False, index=True)
    release_year: Mapped[int | None] = mapped_column(Integer, nullable=True)
    language: Mapped[str | None] = mapped_column(String(64), nullable=True)
    additional_details: Mapped[str | None] = mapped_column(Text, nullable=True)

    status: Mapped[str] = mapped_column(
        String(32),
        default=MovieRequestStatus.PENDING.value,
        nullable=False,
        index=True,
    )
    handled_by_admin_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("admins.id", ondelete="SET NULL"), nullable=True
    )

    __table_args__ = (
        Index("ix_movie_requests_user_title_created", "user_telegram_id", "normalized_title", "created_at"),
        Index("ix_movie_requests_status_created", "status", "created_at"),
    )

    def __repr__(self) -> str:  # pragma: no cover
        return f"<MovieRequest id={self.id} title={self.movie_title!r} status={self.status!r}>"
