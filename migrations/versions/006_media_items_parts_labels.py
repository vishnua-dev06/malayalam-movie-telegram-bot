"""Add label, sort_order, and is_active columns to media_items table.

Revision ID: 006
Revises: 005
Create Date: 2026-11-28

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "006"
down_revision: Union[str, None] = "005"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "media_items",
        sa.Column("label", sa.String(length=128), nullable=True),
    )
    op.add_column(
        "media_items",
        sa.Column("sort_order", sa.Integer(), server_default="0", nullable=False),
    )
    op.add_column(
        "media_items",
        sa.Column("is_active", sa.Boolean(), server_default="true", nullable=False),
    )


def downgrade() -> None:
    op.drop_column("media_items", "is_active")
    op.drop_column("media_items", "sort_order")
    op.drop_column("media_items", "label")
