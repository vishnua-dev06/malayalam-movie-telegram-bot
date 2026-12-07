"""Durable broadcast jobs and their snapshotted recipients."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import BigInteger, DateTime, ForeignKey, Index, Integer, String, Text, UniqueConstraint, func
from sqlalchemy.orm import Mapped, mapped_column

from app.database.base import Base


class BroadcastJob(Base):
    __tablename__ = "broadcast_jobs"

    job_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    message_text: Mapped[str] = mapped_column(Text, nullable=False)
    created_by: Mapped[int] = mapped_column(BigInteger, nullable=False)
    skip_count: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    source_chat_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    source_message_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    status: Mapped[str] = mapped_column(String(16), nullable=False, server_default="DRAFT")
    active_slot: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    __table_args__ = (
        UniqueConstraint("active_slot", name="uq_broadcast_jobs_active_slot"),
        Index("ix_broadcast_jobs_status_created", "status", "created_at"),
    )


class BroadcastRecipient(Base):
    __tablename__ = "broadcast_recipients"

    job_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("broadcast_jobs.job_id", ondelete="CASCADE"), primary_key=True
    )
    telegram_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    status: Mapped[str] = mapped_column(String(16), nullable=False, server_default="PENDING")
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    claimed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)

    __table_args__ = (
        Index("ix_broadcast_recipients_job_status_user", "job_id", "status", "telegram_id"),
        Index("ix_broadcast_recipients_status_claimed", "status", "claimed_at"),
    )
