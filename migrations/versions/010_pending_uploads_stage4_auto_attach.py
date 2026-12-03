"""Add Stage 4 automatic attachment tracking columns to pending_uploads.

Revision ID: 010
Revises: 009
Create Date: 2026-11-28 11:15:00.000000

"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "010"
down_revision: Union[str, None] = "009"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "pending_uploads",
        sa.Column("matching_method", sa.String(length=64), nullable=True),
    )
    op.add_column(
        "pending_uploads",
        sa.Column("auto_attached_at", sa.DateTime(timezone=True), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("pending_uploads", "auto_attached_at")
    op.drop_column("pending_uploads", "matching_method")
