"""Phase 4A: Audit log table and admin model enhancements

Revision ID: 002
Revises: 001
Create Date: 2026-11-27

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = '002'
down_revision: Union[str, None] = '001'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # --- Create audit_logs table ---
    op.create_table(
        'audit_logs',
        sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
        sa.Column('actor_telegram_id', sa.BigInteger(), nullable=False),
        sa.Column('action', sa.String(length=64), nullable=False),
        sa.Column('target_telegram_id', sa.BigInteger(), nullable=True),
        sa.Column('success', sa.Boolean(), nullable=False, server_default='true'),
        sa.Column('details', sa.Text(), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.PrimaryKeyConstraint('id')
    )
    op.create_index('ix_audit_logs_actor_telegram_id', 'audit_logs', ['actor_telegram_id'])
    op.create_index('ix_audit_logs_action', 'audit_logs', ['action'])
    op.create_index('ix_audit_logs_target_telegram_id', 'audit_logs', ['target_telegram_id'])
    op.create_index('ix_audit_logs_created_at', 'audit_logs', ['created_at'])

    # --- Add first_name to admins table (nullable) ---
    op.add_column('admins', sa.Column('first_name', sa.String(length=128), nullable=True))


def downgrade() -> None:
    # --- Drop first_name from admins table ---
    op.drop_column('admins', 'first_name')

    # --- Drop audit_logs table and indexes ---
    op.drop_index('ix_audit_logs_created_at', table_name='audit_logs')
    op.drop_index('ix_audit_logs_target_telegram_id', table_name='audit_logs')
    op.drop_index('ix_audit_logs_action', table_name='audit_logs')
    op.drop_index('ix_audit_logs_actor_telegram_id', table_name='audit_logs')
    op.drop_table('audit_logs')
