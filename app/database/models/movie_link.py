"""MovieLink model — multiple links per movie with type and label."""

from __future__ import annotations

import re
from datetime import datetime

from sqlalchemy import (
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship, validates

from app.database.base import Base


# Supported link types
VALID_LINK_TYPES = {"WATCH", "DOWNLOAD", "TELEGRAM", "SEARCH_BOT", "OTHER"}

# URL validation regex - allows HTTPS only (and Telegram URLs which are HTTPS)
URL_REGEX = re.compile(
    r"^https://"  # https:// only
    r"(?:(?:[A-Za-z0-9-]+\.)+[A-Za-z]{2,}|"  # domain
    r"t\.me/"  # or t.me/
    r")"  # end group
    r"(?:/[\w\-./?%&=~+#:!$'()*+,;=@]*)?$"  # path
)


def validate_url(url: str) -> str:
    """Validate URL format and scheme."""
    if not URL_REGEX.match(url):
        raise ValueError(f"Invalid URL format: {url}. Only HTTP/HTTPS and Telegram URLs allowed.")
    if url.startswith("javascript:") or url.startswith("file:") or url.startswith("data:"):
        raise ValueError(f"Unsafe URL scheme: {url}")
    return url


def validate_link_type(link_type: str) -> str:
    """Validate link type against allowed values."""
    upper_type = link_type.upper()
    if upper_type not in VALID_LINK_TYPES:
        raise ValueError(f"Invalid link_type: {link_type}. Must be one of: {', '.join(sorted(VALID_LINK_TYPES))}")
    return upper_type


class MovieLink(Base):
    __tablename__ = "movie_links"
    __table_args__ = (
        Index("ix_movie_links_movie_active", "movie_id", "is_active"),
    )

    def __init__(self, **kwargs: object) -> None:
        # Python-side construction defaults
        kwargs.setdefault("is_active", True)
        super().__init__(**kwargs)

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    movie_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("movies.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    link_type: Mapped[str] = mapped_column(String(32), nullable=False)
    label: Mapped[str] = mapped_column(String(128), nullable=False)
    url: Mapped[str] = mapped_column(String(1024), nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default="now()", nullable=False
    )

    movie: Mapped["Movie"] = relationship(  # noqa: F821
        "Movie", back_populates="links"
    )

    @validates("url")
    def validate_url_field(self, key: str, value: str) -> str:
        return validate_url(value)

    @validates("link_type")
    def validate_link_type_field(self, key: str, value: str) -> str:
        return validate_link_type(value)

    def __repr__(self) -> str:  # pragma: no cover
        return f"<MovieLink id={self.id} movie_id={self.movie_id} type={self.link_type} label={self.label!r}>"