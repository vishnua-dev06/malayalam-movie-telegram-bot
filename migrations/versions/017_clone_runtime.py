"""Prepare managed clone records for one isolated active runtime."""

from typing import Union

import sqlalchemy as sa
from alembic import op

revision: str = "017"
down_revision: Union[str, None] = "016"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.alter_column(
        "bot_instances",
        "bot_id",
        existing_type=sa.Integer(),
        type_=sa.BigInteger(),
        existing_nullable=True,
    )
    # Earlier clone fields were only scaffolding. Start any pre-existing clone
    # records in standby, then let the owner choose the first active public bot.
    op.execute(
        sa.text(
            "UPDATE bot_instances SET is_active = FALSE "
            "WHERE is_main_bot IS FALSE AND is_active IS TRUE"
        )
    )
    op.create_index(
        "uq_bot_instances_one_active_clone",
        "bot_instances",
        ["is_active"],
        unique=True,
        postgresql_where=sa.text("is_active IS TRUE AND is_main_bot IS FALSE"),
    )


def downgrade() -> None:
    op.drop_index("uq_bot_instances_one_active_clone", table_name="bot_instances")
    op.alter_column(
        "bot_instances",
        "bot_id",
        existing_type=sa.BigInteger(),
        type_=sa.Integer(),
        existing_nullable=True,
    )
