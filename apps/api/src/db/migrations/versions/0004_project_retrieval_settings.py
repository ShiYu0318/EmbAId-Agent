"""project retrieval settings

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-16

Per-project overrides for how many candidates are searched, how many passages reach the
model and the rerank score below which a passage is dropped. Null keeps the server default.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0004"
down_revision: str | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

COLUMNS = (
    sa.Column("retrieval_candidates", sa.Integer(), nullable=True),
    sa.Column("retrieval_top_k", sa.Integer(), nullable=True),
    sa.Column("rerank_min_score", sa.Float(), nullable=True),
)


def upgrade() -> None:
    with op.batch_alter_table("projects") as batch_op:
        for column in COLUMNS:
            batch_op.add_column(column.copy())


def downgrade() -> None:
    with op.batch_alter_table("projects") as batch_op:
        for column in reversed(COLUMNS):
            batch_op.drop_column(column.name)
