"""gap recheck

Revision ID: 0009
Revises: 0008
Create Date: 2026-12-28

When a knowledge gap was last asked again after a content change, and since when the knowledge
base answers it.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0009"
down_revision: str | None = "0008"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

COLUMNS = ("checked_at", "answerable_at")


def upgrade() -> None:
    with op.batch_alter_table("flagged_questions") as batch_op:
        for name in COLUMNS:
            batch_op.add_column(sa.Column(name, sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("flagged_questions") as batch_op:
        for name in reversed(COLUMNS):
            batch_op.drop_column(name)
