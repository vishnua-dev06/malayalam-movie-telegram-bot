"""Store shared-channel broadcast media and initial recipient offset."""

from typing import Union

import sqlalchemy as sa
from alembic import op

revision: str = "018"
down_revision: Union[str, None] = "017"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "broadcast_jobs",
        sa.Column("skip_count", sa.Integer(), nullable=False, server_default="0"),
    )
    op.add_column(
        "broadcast_jobs", sa.Column("source_chat_id", sa.BigInteger(), nullable=True)
    )
    op.add_column(
        "broadcast_jobs", sa.Column("source_message_id", sa.BigInteger(), nullable=True)
    )


def downgrade() -> None:
    op.drop_column("broadcast_jobs", "source_message_id")
    op.drop_column("broadcast_jobs", "source_chat_id")
    op.drop_column("broadcast_jobs", "skip_count")
