"""clear model verdict scores

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-24

When the chat model judged the evidence, a refusal was stored with confidence 0 although nothing
had been scored, which pulled the average confidence to 0 (#284). The trace says who decided, so
only those rows are cleared; scores from a reranker, zero included, are kept.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0005"
down_revision: str | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

messages = sa.table(
    "messages",
    sa.column("id", sa.String),
    sa.column("confidence_score", sa.Float),
    sa.column("retrieval_trace", sa.JSON),
)


def upgrade() -> None:
    connection = op.get_bind()
    rows = connection.execute(
        sa.select(messages.c.id, messages.c.retrieval_trace).where(
            messages.c.confidence_score.is_not(None),
            messages.c.retrieval_trace["evidence_check"].as_string() == "model",
        )
    ).all()
    for message_id, trace in rows:
        connection.execute(
            messages.update()
            .where(messages.c.id == message_id)
            .values(confidence_score=None, retrieval_trace={**trace, "confidence_score": None})
        )


def downgrade() -> None:
    """The removed zeros were never scores, so there is nothing to restore."""
