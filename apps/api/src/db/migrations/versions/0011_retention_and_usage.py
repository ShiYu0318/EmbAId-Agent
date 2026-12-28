"""conversation retention and token usage

Revision ID: 0011
Revises: 0010
Create Date: 2026-12-28

How long a project keeps conversations, how many tokens its answers may use in a month, and what
they have used. Usage has its own table, so deleting conversations does not give tokens back.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0011"
down_revision: str | None = "0010"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("projects") as batch_op:
        batch_op.add_column(sa.Column("conversation_retention_days", sa.Integer(), nullable=True))
        batch_op.add_column(sa.Column("monthly_token_limit", sa.BigInteger(), nullable=True))
    op.create_table(
        "token_usage",
        sa.Column(
            "project_id",
            sa.String(40),
            sa.ForeignKey("projects.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("month", sa.String(7), primary_key=True),
        sa.Column("prompt_tokens", sa.BigInteger(), nullable=False),
        sa.Column("completion_tokens", sa.BigInteger(), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("token_usage")
    with op.batch_alter_table("projects") as batch_op:
        batch_op.drop_column("monthly_token_limit")
        batch_op.drop_column("conversation_retention_days")
