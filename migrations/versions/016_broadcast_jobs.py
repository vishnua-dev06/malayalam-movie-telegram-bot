"""Add durable broadcast jobs and recipient snapshots."""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "016"
down_revision: Union[str, None] = "015"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "broadcast_jobs",
        sa.Column("job_id", sa.String(36), primary_key=True, nullable=False),
        sa.Column("message_text", sa.Text(), nullable=False),
        sa.Column("created_by", sa.BigInteger(), nullable=False),
        sa.Column("status", sa.String(16), nullable=False, server_default="DRAFT"),
        sa.Column("active_slot", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint("active_slot", name="uq_broadcast_jobs_active_slot"),
    )
    op.create_index(
        "ix_broadcast_jobs_status_created", "broadcast_jobs", ["status", "created_at"]
    )
    op.create_table(
        "broadcast_recipients",
        sa.Column(
            "job_id", sa.String(36), sa.ForeignKey("broadcast_jobs.job_id", ondelete="CASCADE"),
            primary_key=True, nullable=False,
        ),
        sa.Column("telegram_id", sa.BigInteger(), primary_key=True, nullable=False),
        sa.Column("status", sa.String(16), nullable=False, server_default="PENDING"),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("claimed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("sent_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
    )
    op.create_index(
        "ix_broadcast_recipients_job_status_user",
        "broadcast_recipients", ["job_id", "status", "telegram_id"],
    )
    op.create_index(
        "ix_broadcast_recipients_status_claimed",
        "broadcast_recipients", ["status", "claimed_at"],
    )


def downgrade() -> None:
    op.drop_index("ix_broadcast_recipients_status_claimed", table_name="broadcast_recipients")
    op.drop_index("ix_broadcast_recipients_job_status_user", table_name="broadcast_recipients")
    op.drop_table("broadcast_recipients")
    op.drop_index("ix_broadcast_jobs_status_created", table_name="broadcast_jobs")
    op.drop_table("broadcast_jobs")
