"""Create pending_uploads table for storage channel monitoring (Stage 1).

Revision ID: 007
Revises: 006
Create Date: 2026-11-28

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "007"
down_revision: Union[str, None] = "006"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "pending_uploads",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("channel_id", sa.BigInteger(), nullable=False),
        sa.Column("message_id", sa.BigInteger(), nullable=False),
        sa.Column("media_group_id", sa.String(length=128), nullable=True),
        sa.Column("telegram_file_id", sa.String(length=512), nullable=False),
        sa.Column("telegram_file_unique_id", sa.String(length=128), nullable=True),
        sa.Column("media_type", sa.String(length=32), nullable=False),
        sa.Column("file_name", sa.String(length=256), nullable=True),
        sa.Column("caption", sa.Text(), nullable=True),
        sa.Column("mime_type", sa.String(length=128), nullable=True),
        sa.Column("file_size", sa.BigInteger(), nullable=True),
        sa.Column("group_key", sa.String(length=256), nullable=True),
        sa.Column("status", sa.String(length=32), server_default="DETECTED", nullable=False),
        sa.Column("uploaded_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "detected_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("channel_id", "message_id", name="uq_pending_uploads_channel_message"),
    )
    op.create_index("ix_pending_uploads_channel_id", "pending_uploads", ["channel_id"])
    op.create_index("ix_pending_uploads_media_group_id", "pending_uploads", ["media_group_id"])
    op.create_index(
        "ix_pending_uploads_telegram_file_unique_id",
        "pending_uploads",
        ["telegram_file_unique_id"],
    )
    op.create_index("ix_pending_uploads_media_type", "pending_uploads", ["media_type"])
    op.create_index("ix_pending_uploads_group_key", "pending_uploads", ["group_key"])
    op.create_index("ix_pending_uploads_status", "pending_uploads", ["status"])
    op.create_index(
        "ix_pending_uploads_status_detected",
        "pending_uploads",
        ["status", "detected_at"],
    )


def downgrade() -> None:
    op.drop_index("ix_pending_uploads_status_detected", table_name="pending_uploads")
    op.drop_index("ix_pending_uploads_status", table_name="pending_uploads")
    op.drop_index("ix_pending_uploads_group_key", table_name="pending_uploads")
    op.drop_index("ix_pending_uploads_media_type", table_name="pending_uploads")
    op.drop_index("ix_pending_uploads_telegram_file_unique_id", table_name="pending_uploads")
    op.drop_index("ix_pending_uploads_media_group_id", table_name="pending_uploads")
    op.drop_index("ix_pending_uploads_channel_id", table_name="pending_uploads")
    op.drop_table("pending_uploads")
