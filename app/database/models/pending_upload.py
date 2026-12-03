"""PendingUpload model — tracks media files detected in the monitored upload channel."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import (
    BigInteger,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.core.constants import (
    PendingApprovalStatus,
    PendingProcessingStatus,
    PendingUploadStatus,
)
from app.database.base import Base, TimestampMixin, utcnow


class PendingUpload(TimestampMixin, Base):
    __tablename__ = "pending_uploads"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    channel_id: Mapped[int] = mapped_column(BigInteger, nullable=False, index=True)
    message_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    media_group_id: Mapped[str | None] = mapped_column(String(128), nullable=True, index=True)

    telegram_file_id: Mapped[str] = mapped_column(String(512), nullable=False)
    telegram_file_unique_id: Mapped[str | None] = mapped_column(String(128), nullable=True, index=True)
    media_type: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    file_name: Mapped[str | None] = mapped_column(String(256), nullable=True)
    caption: Mapped[str | None] = mapped_column(Text, nullable=True)
    mime_type: Mapped[str | None] = mapped_column(String(128), nullable=True)
    file_size: Mapped[int | None] = mapped_column(BigInteger, nullable=True)

    # Preliminary grouping key & Stage 2 detection/matching metadata
    group_key: Mapped[str | None] = mapped_column(String(256), nullable=True, index=True)
    detected_title: Mapped[str | None] = mapped_column(String(256), nullable=True, index=True)
    detected_year: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    detected_quality: Mapped[str | None] = mapped_column(String(64), nullable=True)
    detected_language: Mapped[str | None] = mapped_column(String(64), nullable=True)
    detected_part: Mapped[str | None] = mapped_column(String(32), nullable=True)
    detection_confidence: Mapped[str | None] = mapped_column(String(32), nullable=True)
    matching_status: Mapped[str | None] = mapped_column(String(32), nullable=True, index=True)
    matched_movie_id: Mapped[int | None] = mapped_column(
        Integer,
        ForeignKey("movies.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    candidate_matches: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(
        String(32),
        default=PendingUploadStatus.DETECTED.value,
        nullable=False,
        index=True,
    )

    # Stage 3: Admin approval & publishing tracking
    approval_status: Mapped[str] = mapped_column(
        String(32),
        default=PendingApprovalStatus.PENDING_APPROVAL.value,
        nullable=False,
        index=True,
    )
    processing_status: Mapped[str] = mapped_column(
        String(32),
        default=PendingProcessingStatus.PENDING.value,
        nullable=False,
        index=True,
    )
    approved_by_admin_id: Mapped[int | None] = mapped_column(
        Integer,
        ForeignKey("admins.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    rejected_by_admin_id: Mapped[int | None] = mapped_column(
        Integer,
        ForeignKey("admins.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    rejected_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    movie_id: Mapped[int | None] = mapped_column(
        Integer,
        ForeignKey("movies.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )

    # Stage 4: Automatic attachment metadata
    matching_method: Mapped[str | None] = mapped_column(String(64), nullable=True)
    auto_attached_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    uploaded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    detected_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False
    )
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)

    __table_args__ = (
        UniqueConstraint("channel_id", "message_id", name="uq_pending_uploads_channel_message"),
        Index("ix_pending_uploads_status_detected", "status", "detected_at"),
        Index("ix_pending_uploads_approval_group", "approval_status", "group_key"),
    )

    def __repr__(self) -> str:  # pragma: no cover
        return (
            f"<PendingUpload id={self.id} channel={self.channel_id} "
            f"msg={self.message_id} status={self.status}>"
        )
