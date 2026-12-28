"""contact requests

Revision ID: 0007
Revises: 0006
Create Date: 2026-12-28

Visitors can leave a way to reach them when a question is declined. Each request belongs to the
declined answer and is deleted with its conversation.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0007"
down_revision: str | None = "0006"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _owner(name: str, table: str) -> sa.Column:
    return sa.Column(
        name, sa.String(40), sa.ForeignKey(f"{table}.id", ondelete="CASCADE"), nullable=False
    )


def _now(name: str) -> sa.Column:
    return sa.Column(name, sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False)


def upgrade() -> None:
    op.create_table(
        "contact_requests",
        sa.Column("id", sa.String(40), primary_key=True),
        _owner("project_id", "projects"),
        _owner("conversation_id", "conversations"),
        _owner("message_id", "messages"),
        sa.Column("question_text", sa.Text(), nullable=False),
        sa.Column("contact", sa.String(200), nullable=False),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column("status", sa.String(20), nullable=False),
        _now("created_at"),
        _now("updated_at"),
    )
    op.create_index("ix_contact_requests_project_id", "contact_requests", ["project_id"])
    op.create_index("ix_contact_requests_conversation_id", "contact_requests", ["conversation_id"])
    op.create_index(
        "ix_contact_requests_message_id", "contact_requests", ["message_id"], unique=True
    )


def downgrade() -> None:
    op.drop_table("contact_requests")
