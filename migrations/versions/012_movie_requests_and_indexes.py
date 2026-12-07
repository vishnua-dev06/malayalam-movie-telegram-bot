"""Add movie_requests table and composite movie browsing index.

Revision ID: 012
Revises: 011
Create Date: 2026-11-28 18:05:00.000000

"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "012"
down_revision: Union[str, None] = "011"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "movie_requests",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("user_telegram_id", sa.BigInteger(), nullable=False),
        sa.Column("username", sa.String(length=64), nullable=True),
        sa.Column("movie_title", sa.String(length=256), nullable=False),
        sa.Column("normalized_title", sa.String(length=256), nullable=False),
        sa.Column("release_year", sa.Integer(), nullable=True),
        sa.Column("language", sa.String(length=64), nullable=True),
        sa.Column("additional_details", sa.Text(), nullable=True),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("handled_by_admin_id", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["handled_by_admin_id"], ["admins.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_movie_requests_user_telegram_id", "movie_requests", ["user_telegram_id"], unique=False)
    op.create_index("ix_movie_requests_normalized_title", "movie_requests", ["normalized_title"], unique=False)
    op.create_index("ix_movie_requests_status", "movie_requests", ["status"], unique=False)
    op.create_index(
        "ix_movie_requests_user_title_created",
        "movie_requests",
        ["user_telegram_id", "normalized_title", "created_at"],
        unique=False,
    )
    op.create_index(
        "ix_movie_requests_status_created",
        "movie_requests",
        ["status", "created_at"],
        unique=False,
    )

    op.create_index(
        "ix_movies_cat_year_active",
        "movies",
        ["category_id", "release_year", "is_active"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("ix_movies_cat_year_active", table_name="movies")
    op.drop_index("ix_movie_requests_status_created", table_name="movie_requests")
    op.drop_index("ix_movie_requests_user_title_created", table_name="movie_requests")
    op.drop_index("ix_movie_requests_status", table_name="movie_requests")
    op.drop_index("ix_movie_requests_normalized_title", table_name="movie_requests")
    op.drop_index("ix_movie_requests_user_telegram_id", table_name="movie_requests")
    op.drop_table("movie_requests")
