"""Widen settings.updated_by to BIGINT for Telegram user IDs."""
from alembic import op
import sqlalchemy as sa

revision = "013"
down_revision = "012"
branch_labels = None
depends_on = None

def upgrade() -> None:
    op.alter_column("settings", "updated_by", existing_type=sa.Integer(), type_=sa.BigInteger(), existing_nullable=True)

def downgrade() -> None:
    op.alter_column("settings", "updated_by", existing_type=sa.BigInteger(), type_=sa.Integer(), existing_nullable=True)
