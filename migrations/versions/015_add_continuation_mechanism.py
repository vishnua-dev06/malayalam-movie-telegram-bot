"""Migration: add continuation/outbox tables for crash recovery."""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "015"
down_revision: Union[str, None] = "014"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "fsub_continuation_jobs",
        sa.Column("job_id", sa.String(36), primary_key=True, nullable=False),
        sa.Column("telegram_id", sa.BigInteger(), nullable=False, index=True),
        sa.Column("session_id", sa.String(64), nullable=False),
        sa.Column("original_request", sa.Text(), nullable=False),
        sa.Column("channel_ids", sa.Text(), nullable=False),  # JSON-serialized set
        sa.Column("state", sa.String(32), nullable=False, server_default="PENDING"),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
        sa.Column("claimed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("max_attempts", sa.Integer(), nullable=False, server_default="3"),
    )

    op.create_table(
        "fsub_outbox",
        sa.Column("outbox_id", sa.String(36), primary_key=True, nullable=False),
        sa.Column("telegram_id", sa.BigInteger(), nullable=False, index=True),
        sa.Column("session_id", sa.String(64), nullable=False),
        sa.Column("original_request", sa.Text(), nullable=False),
        sa.Column("channel_ids", sa.Text(), nullable=False),  # JSON-serialized set
        sa.Column("state", sa.String(32), nullable=False, server_default="PENDING"),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
        sa.Column("processed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("success", sa.Boolean(), nullable=False, server_default="False"),
    )

    # Index for finding ready jobs and outbox items awaiting processing
    op.create_index(
        "ix_fsub_continuation_jobs_state_created",
        "fsub_continuation_jobs",
        ["state", "created_at"],
    )
    op.create_index(
        "ix_fsub_outbox_state_created",
        "fsub_outbox",
        ["state", "created_at"],
    )


def downgrade() -> None:
    op.drop_index("ix_fsub_outbox_state_created", table_name="fsub_outbox")
    op.drop_index("ix_fsub_continuation_jobs_state_created", table_name="fsub_continuation_jobs")
    op.drop_table("fsub_outbox")
    op.drop_table("fsub_continuation_jobs")