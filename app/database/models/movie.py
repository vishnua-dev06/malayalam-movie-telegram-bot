"""Movie model — soft-deleted catalogue entries with enhanced details, poster, links, and media."""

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
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database.base import Base, TimestampMixin


class Movie(TimestampMixin, Base):
    __tablename__ = "movies"

    def __init__(self, **kwargs: object) -> None:
        # Python-side construction defaults (column defaults only apply at
        # flush time otherwise).
        kwargs.setdefault("is_active", True)
        kwargs.setdefault("is_latest", False)
        kwargs.setdefault("is_featured", False)
        kwargs.setdefault("display_order", 0)
        super().__init__(**kwargs)

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    title: Mapped[str] = mapped_column(String(256), nullable=False)
    # Comma-separated alternate titles; searchable alongside title.
    alternate_titles: Mapped[str | None] = mapped_column(Text, nullable=True)
    release_year: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)

    category_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("categories.id", ondelete="SET NULL"), nullable=True, index=True
    )

    # Poster: Telegram file_id prioritized; URL as fallback.
    poster_file_id: Mapped[str | None] = mapped_column(String(512), nullable=True)
    poster_storage_reference: Mapped[str | None] = mapped_column(String(512), nullable=True)
    poster_url: Mapped[str | None] = mapped_column(String(1024), nullable=True)

    # Enhanced movie details
    genre: Mapped[str | None] = mapped_column(String(256), nullable=True)
    language: Mapped[str | None] = mapped_column(String(128), nullable=True)
    quality: Mapped[str | None] = mapped_column(String(64), nullable=True)

    # Legacy single-link fields (kept for backward compatibility)
    movie_group_link: Mapped[str | None] = mapped_column(String(512), nullable=True)
    search_bot_link: Mapped[str | None] = mapped_column(String(512), nullable=True)

    # Media delivery fields
    media_file_id: Mapped[str | None] = mapped_column(String(512), nullable=True)
    media_type: Mapped[str | None] = mapped_column(String(32), nullable=True)
    storage_message_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    storage_channel_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)

    is_latest: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False, index=True)
    is_featured: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False, index=True)
    # Soft deletion: inactive movies are hidden, never destroyed by default.
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False, index=True)
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    display_order: Mapped[int] = mapped_column(Integer, default=0, nullable=False)

    created_by: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("admins.id", ondelete="SET NULL"), nullable=True
    )

    category: Mapped["Category | None"] = relationship(  # noqa: F821
        "Category", back_populates="movies", lazy="selectin"
    )
    media_items: Mapped[list["MediaItem"]] = relationship(  # noqa: F821
        "MediaItem", back_populates="movie", lazy="selectin"
    )
    links: Mapped[list["MovieLink"]] = relationship(  # noqa: F821
        "MovieLink", back_populates="movie", lazy="selectin", cascade="all, delete-orphan"
    )

    __table_args__ = (
        Index("ix_movies_title", "title"),
        Index("ix_movies_category_active", "category_id", "is_active"),
        Index("ix_movies_cat_year_active", "category_id", "release_year", "is_active"),
        Index("ix_movies_display", "display_order", "id"),
    )

    def __repr__(self) -> str:  # pragma: no cover
        return f"<Movie id={self.id} title={self.title!r}>"
