"""Add database-level partial unique indexes on media_items for concurrency safety.

Revision ID: 011
Revises: 010
Create Date: 2026-11-28 11:20:00.000000

"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "011"
down_revision: Union[str, None] = "010"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_index(
        "uq_media_items_movie_file_unique_id",
        "media_items",
        ["movie_id", "telegram_file_unique_id"],
        unique=True,
        postgresql_where=sa.text("is_active = true AND telegram_file_unique_id IS NOT NULL"),
        sqlite_where=sa.text("is_active = 1 AND telegram_file_unique_id IS NOT NULL"),
    )
    op.create_index(
        "uq_media_items_movie_file_id",
        "media_items",
        ["movie_id", "telegram_file_id"],
        unique=True,
        postgresql_where=sa.text("is_active = true"),
        sqlite_where=sa.text("is_active = 1"),
    )
    op.create_index(
        "uq_media_items_movie_storage_msg",
        "media_items",
        ["movie_id", "storage_channel_id", "storage_message_id"],
        unique=True,
        postgresql_where=sa.text(
            "is_active = true AND storage_channel_id IS NOT NULL AND storage_message_id IS NOT NULL"
        ),
        sqlite_where=sa.text(
            "is_active = 1 AND storage_channel_id IS NOT NULL AND storage_message_id IS NOT NULL"
        ),
    )


def downgrade() -> None:
    op.drop_index("uq_media_items_movie_storage_msg", table_name="media_items")
    op.drop_index("uq_media_items_movie_file_id", table_name="media_items")
    op.drop_index("uq_media_items_movie_file_unique_id", table_name="media_items")
