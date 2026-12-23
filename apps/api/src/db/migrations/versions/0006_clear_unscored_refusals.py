"""clear unscored refusals

Revision ID: 0006
Revises: 0005
Create Date: 2026-12-24

A refusal was stored with confidence 0 when retrieval had found no passage at all, although
nothing had been scored (#294). The trace lists what was found, so only refusals whose lists are
present and empty are cleared; older traces without the lists are left alone.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0006"
down_revision: str | None = "0005"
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
        sa.select(messages.c.id, messages.c.retrieval_trace).where(messages.c.confidence_score == 0)
    ).all()
    for message_id, trace in rows:
        if not trace or trace.get("fused_hits") != [] or trace.get("reranked_hits") != []:
            continue
        connection.execute(
            messages.update()
            .where(messages.c.id == message_id)
            .values(confidence_score=None, retrieval_trace={**trace, "confidence_score": None})
        )


def downgrade() -> None:
    """The removed zeros were never scores, so there is nothing to restore."""
