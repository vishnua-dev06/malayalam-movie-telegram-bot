"""Models for Force Subscribe request-to-join tracking."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from sqlalchemy import BigInteger, Boolean, DateTime, Integer, String, Text, UniqueConstraint, Index, func
from sqlalchemy.orm import Mapped, mapped_column

from app.database.base import Base


class FSubPendingRequest(Base):
    """Tracks users who submitted a join request to an FSub channel, with persistent session management."""

    __tablename__ = "fsub_pending_requests"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    telegram_id: Mapped[int] = mapped_column(BigInteger, nullable=False, index=True)
    channel_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    session_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    request_message_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    state: Mapped[str] = mapped_column(String(32), nullable=False, server_default="PENDING")
    pending_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    original_request: Mapped[str | None] = mapped_column(Text, nullable=True)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    __table_args__ = (
        UniqueConstraint("telegram_id", "channel_id", "session_id", name="uq_fsub_pending_session"),
        Index("ix_fsub_pending_telegram_channel_session", "telegram_id", "channel_id", "session_id"),
    )


class UserFSubStatus(Base):
    """Records which FSub channels each user has requested to join."""

    __tablename__ = "user_fsub_status"

    telegram_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    channel_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    session_id: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, server_default="REQUESTED")
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class FSubContinuationJob(Base):
    """Durable work item for resuming a user's request after FSub is satisfied."""

    __tablename__ = "fsub_continuation_jobs"

    job_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    telegram_id: Mapped[int] = mapped_column(BigInteger, nullable=False, index=True)
    session_id: Mapped[str] = mapped_column(String(64), nullable=False)
    original_request: Mapped[str] = mapped_column(Text, nullable=False)
    channel_ids: Mapped[str] = mapped_column(Text, nullable=False)
    state: Mapped[str] = mapped_column(String(32), nullable=False, server_default="PENDING")
    created_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), server_default=func.now())
    claimed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    max_attempts: Mapped[int] = mapped_column(Integer, nullable=False, server_default="3")

    __table_args__ = (
        Index("ix_fsub_continuation_jobs_state_created", "state", "created_at"),
    )


class FSubOutbox(Base):
    """Durable record for side effects that need recovery after a process crash."""

    __tablename__ = "fsub_outbox"

    outbox_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    telegram_id: Mapped[int] = mapped_column(BigInteger, nullable=False, index=True)
    session_id: Mapped[str] = mapped_column(String(64), nullable=False)
    original_request: Mapped[str] = mapped_column(Text, nullable=False)
    channel_ids: Mapped[str] = mapped_column(Text, nullable=False)
    state: Mapped[str] = mapped_column(String(32), nullable=False, server_default="PENDING")
    created_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), server_default=func.now())
    processed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    success: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="False")

    __table_args__ = (
        Index("ix_fsub_outbox_state_created", "state", "created_at"),
    )
