"""Phase 3: MovieLink table and enhanced Movie fields

Revision ID: 001
Revises:
Create Date: 2026-11-27

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = '001'
down_revision: Union[str, None] = '000'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # --- Create movie_links table ---
    op.create_table(
        'movie_links',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('movie_id', sa.Integer(), nullable=False),
        sa.Column('link_type', sa.String(32), nullable=False),
        sa.Column('label', sa.String(128), nullable=False),
        sa.Column('url', sa.String(1024), nullable=False),
        sa.Column('is_active', sa.Boolean(), nullable=False, server_default='true'),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.ForeignKeyConstraint(['movie_id'], ['movies.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id')
    )
    op.create_index('ix_movie_links_movie_active', 'movie_links', ['movie_id', 'is_active'])

    # --- Add new columns to movies table (nullable for backward compatibility) ---
    # Enhanced movie details
    op.add_column('movies', sa.Column('genre', sa.String(256), nullable=True))
    op.add_column('movies', sa.Column('language', sa.String(128), nullable=True))
    op.add_column('movies', sa.Column('quality', sa.String(64), nullable=True))

    # Poster URL (Telegram file_id already exists as poster_file_id)
    op.add_column('movies', sa.Column('poster_url', sa.String(1024), nullable=True))

    # Media delivery fields
    op.add_column('movies', sa.Column('media_file_id', sa.String(512), nullable=True))
    op.add_column('movies', sa.Column('media_type', sa.String(32), nullable=True))
    op.add_column('movies', sa.Column('storage_message_id', sa.BigInteger(), nullable=True))
    op.add_column('movies', sa.Column('storage_channel_id', sa.BigInteger(), nullable=True))


def downgrade() -> None:
    # Drop columns from movies table (Phase 3 additions)
    op.drop_column('movies', 'media_file_id')
    op.drop_column('movies', 'media_type')
    op.drop_column('movies', 'storage_message_id')
    op.drop_column('movies', 'storage_channel_id')
    op.drop_column('movies', 'poster_url')
    op.drop_column('movies', 'genre')
    op.drop_column('movies', 'language')
    op.drop_column('movies', 'quality')

    # Drop movie_links table and indexes
    op.drop_index('ix_movie_links_movie_active', table_name='movie_links')
    op.drop_table('movie_links')