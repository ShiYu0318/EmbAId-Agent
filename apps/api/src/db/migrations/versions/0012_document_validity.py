"""document validity

Revision ID: 0012
Revises: 0011
Create Date: 2026-12-28

From when and until when a document may be used in answers.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0012"
down_revision: str | None = "0011"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

COLUMNS = ("valid_from", "valid_until")


def upgrade() -> None:
    with op.batch_alter_table("documents") as batch_op:
        for name in COLUMNS:
            batch_op.add_column(sa.Column(name, sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("documents") as batch_op:
        for name in reversed(COLUMNS):
            batch_op.drop_column(name)
