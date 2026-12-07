"""Initial schema: all Phase 1 + Phase 2 tables

Revision ID: 000
Revises:
Create Date: 2026-11-27

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = '000'
down_revision: Union[str, None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # --- users table ---
    op.create_table(
        'users',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('telegram_id', sa.Integer(), nullable=False),
        sa.Column('username', sa.String(64), nullable=True),
        sa.Column('first_name', sa.String(128), nullable=True),
        sa.Column('last_name', sa.String(128), nullable=True),
        sa.Column('is_blocked', sa.Boolean(), nullable=False, server_default='false'),
        sa.Column('joined_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.Column('last_active_at', sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint('id')
    )
    op.create_index('ix_users_telegram_id', 'users', ['telegram_id'], unique=True)
    op.create_index('ix_users_last_active', 'users', ['last_active_at'])

    # --- admins table (must be before movies for FK) ---
    op.create_table(
        'admins',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('telegram_id', sa.Integer(), nullable=False),
        sa.Column('username', sa.String(64), nullable=True),
        sa.Column('role', sa.String(32), nullable=False, server_default='ADMIN'),
        sa.Column('is_active', sa.Boolean(), nullable=False, server_default='true'),
        sa.Column('added_by', sa.Integer(), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.ForeignKeyConstraint(['added_by'], ['admins.id'], ondelete='SET NULL'),
        sa.PrimaryKeyConstraint('id')
    )
    op.create_index('ix_admins_telegram_id', 'admins', ['telegram_id'], unique=True)
    op.create_index('ix_admins_role', 'admins', ['role'])

    # --- categories table ---
    op.create_table(
        'categories',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('name', sa.String(128), nullable=False),
        sa.Column('slug', sa.String(128), nullable=False),
        sa.Column('description', sa.Text(), nullable=True),
        sa.Column('is_active', sa.Boolean(), nullable=False, server_default='true'),
        sa.Column('display_order', sa.Integer(), nullable=False, server_default='0'),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.PrimaryKeyConstraint('id')
    )
    op.create_index('ix_categories_slug', 'categories', ['slug'], unique=True)

    # --- movies table (Phase 1 + Phase 2 fields) ---
    op.create_table(
        'movies',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('title', sa.String(256), nullable=False),
        sa.Column('alternate_titles', sa.Text(), nullable=True),
        sa.Column('release_year', sa.Integer(), nullable=True),
        sa.Column('description', sa.Text(), nullable=True),
        sa.Column('category_id', sa.Integer(), nullable=True),
        sa.Column('poster_file_id', sa.String(512), nullable=True),
        sa.Column('poster_storage_reference', sa.String(512), nullable=True),
        sa.Column('movie_group_link', sa.String(512), nullable=True),
        sa.Column('search_bot_link', sa.String(512), nullable=True),
        sa.Column('is_latest', sa.Boolean(), nullable=False, server_default='false'),
        sa.Column('is_featured', sa.Boolean(), nullable=False, server_default='false'),
        sa.Column('is_active', sa.Boolean(), nullable=False, server_default='true'),
        sa.Column('deleted_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('display_order', sa.Integer(), nullable=False, server_default='0'),
        sa.Column('created_by', sa.Integer(), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.ForeignKeyConstraint(['category_id'], ['categories.id'], ondelete='SET NULL'),
        sa.ForeignKeyConstraint(['created_by'], ['admins.id'], ondelete='SET NULL'),
        sa.PrimaryKeyConstraint('id')
    )
    op.create_index('ix_movies_title', 'movies', ['title'])
    op.create_index('ix_movies_category_active', 'movies', ['category_id', 'is_active'])
    op.create_index('ix_movies_display', 'movies', ['display_order', 'id'])
    op.create_index('ix_movies_release_year', 'movies', ['release_year'])

    # --- media_items table ---
    op.create_table(
        'media_items',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('movie_id', sa.Integer(), nullable=False),
        sa.Column('media_type', sa.String(32), nullable=False),
        sa.Column('telegram_file_id', sa.String(512), nullable=False),
        sa.Column('telegram_file_unique_id', sa.String(128), nullable=True),
        sa.Column('storage_channel_id', sa.BigInteger(), nullable=True),
        sa.Column('storage_message_id', sa.BigInteger(), nullable=True),
        sa.Column('caption', sa.Text(), nullable=True),
        sa.Column('file_name', sa.String(256), nullable=True),
        sa.Column('file_size', sa.BigInteger(), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.ForeignKeyConstraint(['movie_id'], ['movies.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id')
    )
    op.create_index('ix_media_movie_type', 'media_items', ['movie_id', 'media_type'])

    # --- bot_instances table ---
    op.create_table(
        'bot_instances',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('bot_token_encrypted', sa.String(1024), nullable=False),
        sa.Column('bot_username', sa.String(64), nullable=True),
        sa.Column('bot_id', sa.Integer(), nullable=True),
        sa.Column('display_name', sa.String(128), nullable=True),
        sa.Column('is_main_bot', sa.Boolean(), nullable=False, server_default='false'),
        sa.Column('is_active', sa.Boolean(), nullable=False, server_default='true'),
        sa.Column('created_by', sa.Integer(), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.Column('last_started_at', sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(['created_by'], ['admins.id'], ondelete='SET NULL'),
        sa.PrimaryKeyConstraint('id')
    )
    op.create_index('ix_bot_instances_bot_username', 'bot_instances', ['bot_username'])
    op.create_index('ix_bot_instances_bot_id', 'bot_instances', ['bot_id'])

    # --- menu_buttons table ---
    op.create_table(
        'menu_buttons',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('button_text', sa.String(128), nullable=False),
        sa.Column('action_type', sa.String(32), nullable=False),
        sa.Column('target', sa.String(256), nullable=True),
        sa.Column('parent_menu', sa.String(128), nullable=True),
        sa.Column('display_order', sa.Integer(), nullable=False, server_default='0'),
        sa.Column('is_active', sa.Boolean(), nullable=False, server_default='true'),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.PrimaryKeyConstraint('id')
    )
    op.create_index('ix_menu_buttons_parent_menu', 'menu_buttons', ['parent_menu'])
    op.create_index('ix_menu_buttons_action_type', 'menu_buttons', ['action_type'])
    op.create_index('uq_menu_buttons_parent_text', 'menu_buttons', ['parent_menu', 'button_text'], unique=True)

    # --- settings table ---
    op.create_table(
        'settings',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('key', sa.String(128), nullable=False),
        sa.Column('value', sa.Text(), nullable=True),
        sa.Column('description', sa.String(256), nullable=True),
        sa.Column('updated_by', sa.Integer(), nullable=True),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.PrimaryKeyConstraint('id')
    )
    op.create_index('ix_settings_key', 'settings', ['key'], unique=True)


def downgrade() -> None:
    # Drop in reverse dependency order
    op.drop_index('ix_settings_key', table_name='settings')
    op.drop_table('settings')

    op.drop_index('uq_menu_buttons_parent_text', table_name='menu_buttons')
    op.drop_index('ix_menu_buttons_action_type', table_name='menu_buttons')
    op.drop_index('ix_menu_buttons_parent_menu', table_name='menu_buttons')
    op.drop_table('menu_buttons')

    op.drop_index('ix_bot_instances_bot_id', table_name='bot_instances')
    op.drop_index('ix_bot_instances_bot_username', table_name='bot_instances')
    op.drop_table('bot_instances')

    # media_items depends on movies, drop first
    op.drop_index('ix_media_movie_type', table_name='media_items')
    op.drop_table('media_items')

    # movies depends on categories and admins, drop before them
    op.drop_index('ix_movies_release_year', table_name='movies')
    op.drop_index('ix_movies_display', table_name='movies')
    op.drop_index('ix_movies_category_active', table_name='movies')
    op.drop_index('ix_movies_title', table_name='movies')
    op.drop_table('movies')

    # categories no longer referenced
    op.drop_index('ix_categories_slug', table_name='categories')
    op.drop_table('categories')

    # admins referenced by bot_instances (via created_by) but bot_instances already dropped
    op.drop_index('ix_admins_role', table_name='admins')
    op.drop_index('ix_admins_telegram_id', table_name='admins')
    op.drop_table('admins')

    op.drop_index('ix_users_last_active', table_name='users')
    op.drop_index('ix_users_telegram_id', table_name='users')
    op.drop_table('users')