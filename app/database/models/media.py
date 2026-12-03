"""MediaItem model — files associated with a movie (trailers, clips, etc.)."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database.base import Base


class MediaItem(Base):
    __tablename__ = "media_items"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    movie_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("movies.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    media_type: Mapped[str] = mapped_column(String(32), nullable=False, index=True)

    telegram_file_id: Mapped[str] = mapped_column(String(512), nullable=False)
    telegram_file_unique_id: Mapped[str | None] = mapped_column(String(128), nullable=True)

    # Storage-channel copy for durability / re-forwarding.
    storage_channel_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    storage_message_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)

    caption: Mapped[str | None] = mapped_column(Text, nullable=True)
    label: Mapped[str | None] = mapped_column(String(128), nullable=True)
    file_name: Mapped[str | None] = mapped_column(String(256), nullable=True)
    file_size: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    sort_order: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default="now()", nullable=False
    )

    movie: Mapped["Movie"] = relationship(  # noqa: F821
        "Movie", back_populates="media_items"
    )

    __table_args__ = (
        Index("ix_media_movie_type", "movie_id", "media_type"),
        Index(
            "uq_media_items_movie_file_unique_id",
            "movie_id",
            "telegram_file_unique_id",
            unique=True,
            postgresql_where=text("is_active = true AND telegram_file_unique_id IS NOT NULL"),
            sqlite_where=text("is_active = 1 AND telegram_file_unique_id IS NOT NULL"),
        ),
        Index(
            "uq_media_items_movie_file_id",
            "movie_id",
            "telegram_file_id",
            unique=True,
            postgresql_where=text("is_active = true"),
            sqlite_where=text("is_active = 1"),
        ),
        Index(
            "uq_media_items_movie_storage_msg",
            "movie_id",
            "storage_channel_id",
            "storage_message_id",
            unique=True,
            postgresql_where=text(
                "is_active = true AND storage_channel_id IS NOT NULL AND storage_message_id IS NOT NULL"
            ),
            sqlite_where=text(
                "is_active = 1 AND storage_channel_id IS NOT NULL AND storage_message_id IS NOT NULL"
            ),
        ),
    )

    def __repr__(self) -> str:  # pragma: no cover
        return f"<MediaItem id={self.id} movie_id={self.movie_id} type={self.media_type}>"
