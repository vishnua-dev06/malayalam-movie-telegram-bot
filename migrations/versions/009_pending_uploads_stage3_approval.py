"""Add Stage 3 admin approval and movie association fields to pending_uploads.

Revision ID: 009
Revises: 008
Create Date: 2026-11-28 11:00:00.000000

"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "009"
down_revision: Union[str, None] = "008"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "pending_uploads",
        sa.Column(
            "approval_status",
            sa.String(length=32),
            nullable=False,
            server_default="PENDING_APPROVAL",
        ),
    )
    op.add_column(
        "pending_uploads",
        sa.Column(
            "processing_status",
            sa.String(length=32),
            nullable=False,
            server_default="PENDING",
        ),
    )
    op.add_column(
        "pending_uploads",
        sa.Column("approved_by_admin_id", sa.Integer(), nullable=True),
    )
    op.add_column(
        "pending_uploads",
        sa.Column("approved_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "pending_uploads",
        sa.Column("rejected_by_admin_id", sa.Integer(), nullable=True),
    )
    op.add_column(
        "pending_uploads",
        sa.Column("rejected_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "pending_uploads",
        sa.Column("movie_id", sa.Integer(), nullable=True),
    )

    op.create_foreign_key(
        "fk_pending_uploads_approved_by_admin_id",
        "pending_uploads",
        "admins",
        ["approved_by_admin_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_foreign_key(
        "fk_pending_uploads_rejected_by_admin_id",
        "pending_uploads",
        "admins",
        ["rejected_by_admin_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_foreign_key(
        "fk_pending_uploads_movie_id",
        "pending_uploads",
        "movies",
        ["movie_id"],
        ["id"],
        ondelete="SET NULL",
    )

    op.create_index(
        "ix_pending_uploads_approval_status",
        "pending_uploads",
        ["approval_status"],
        unique=False,
    )
    op.create_index(
        "ix_pending_uploads_processing_status",
        "pending_uploads",
        ["processing_status"],
        unique=False,
    )
    op.create_index(
        "ix_pending_uploads_approved_by_admin_id",
        "pending_uploads",
        ["approved_by_admin_id"],
        unique=False,
    )
    op.create_index(
        "ix_pending_uploads_rejected_by_admin_id",
        "pending_uploads",
        ["rejected_by_admin_id"],
        unique=False,
    )
    op.create_index(
        "ix_pending_uploads_movie_id",
        "pending_uploads",
        ["movie_id"],
        unique=False,
    )
    op.create_index(
        "ix_pending_uploads_approval_group",
        "pending_uploads",
        ["approval_status", "group_key"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("ix_pending_uploads_approval_group", table_name="pending_uploads")
    op.drop_index("ix_pending_uploads_movie_id", table_name="pending_uploads")
    op.drop_index("ix_pending_uploads_rejected_by_admin_id", table_name="pending_uploads")
    op.drop_index("ix_pending_uploads_approved_by_admin_id", table_name="pending_uploads")
    op.drop_index("ix_pending_uploads_processing_status", table_name="pending_uploads")
    op.drop_index("ix_pending_uploads_approval_status", table_name="pending_uploads")

    op.drop_constraint("fk_pending_uploads_movie_id", "pending_uploads", type_="foreignkey")
    op.drop_constraint("fk_pending_uploads_rejected_by_admin_id", "pending_uploads", type_="foreignkey")
    op.drop_constraint("fk_pending_uploads_approved_by_admin_id", "pending_uploads", type_="foreignkey")

    op.drop_column("pending_uploads", "movie_id")
    op.drop_column("pending_uploads", "rejected_at")
    op.drop_column("pending_uploads", "rejected_by_admin_id")
    op.drop_column("pending_uploads", "approved_at")
    op.drop_column("pending_uploads", "approved_by_admin_id")
    op.drop_column("pending_uploads", "processing_status")
    op.drop_column("pending_uploads", "approval_status")
