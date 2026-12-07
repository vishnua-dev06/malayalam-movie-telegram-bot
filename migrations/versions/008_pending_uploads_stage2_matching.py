"""Add Stage 2 detection and matching columns to pending_uploads table.

Revision ID: 008
Revises: 007
Create Date: 2026-11-28

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "008"
down_revision: Union[str, None] = "007"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "pending_uploads",
        sa.Column("detected_title", sa.String(length=256), nullable=True),
    )
    op.add_column(
        "pending_uploads",
        sa.Column("detected_year", sa.Integer(), nullable=True),
    )
    op.add_column(
        "pending_uploads",
        sa.Column("detected_quality", sa.String(length=64), nullable=True),
    )
    op.add_column(
        "pending_uploads",
        sa.Column("detected_language", sa.String(length=64), nullable=True),
    )
    op.add_column(
        "pending_uploads",
        sa.Column("detected_part", sa.String(length=32), nullable=True),
    )
    op.add_column(
        "pending_uploads",
        sa.Column("detection_confidence", sa.String(length=32), nullable=True),
    )
    op.add_column(
        "pending_uploads",
        sa.Column("matching_status", sa.String(length=32), nullable=True),
    )
    op.add_column(
        "pending_uploads",
        sa.Column(
            "matched_movie_id",
            sa.Integer(),
            sa.ForeignKey("movies.id", ondelete="SET NULL"),
            nullable=True,
        ),
    )
    op.add_column(
        "pending_uploads",
        sa.Column("candidate_matches", sa.Text(), nullable=True),
    )
    op.create_index("ix_pending_uploads_detected_title", "pending_uploads", ["detected_title"])
    op.create_index("ix_pending_uploads_detected_year", "pending_uploads", ["detected_year"])
    op.create_index("ix_pending_uploads_matching_status", "pending_uploads", ["matching_status"])
    op.create_index("ix_pending_uploads_matched_movie_id", "pending_uploads", ["matched_movie_id"])


def downgrade() -> None:
    op.drop_index("ix_pending_uploads_matched_movie_id", table_name="pending_uploads")
    op.drop_index("ix_pending_uploads_matching_status", table_name="pending_uploads")
    op.drop_index("ix_pending_uploads_detected_year", table_name="pending_uploads")
    op.drop_index("ix_pending_uploads_detected_title", table_name="pending_uploads")
    op.drop_column("pending_uploads", "candidate_matches")
    op.drop_column("pending_uploads", "matched_movie_id")
    op.drop_column("pending_uploads", "matching_status")
    op.drop_column("pending_uploads", "detection_confidence")
    op.drop_column("pending_uploads", "detected_part")
    op.drop_column("pending_uploads", "detected_language")
    op.drop_column("pending_uploads", "detected_quality")
    op.drop_column("pending_uploads", "detected_year")
    op.drop_column("pending_uploads", "detected_title")
