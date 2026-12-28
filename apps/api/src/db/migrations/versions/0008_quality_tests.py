"""quality tests

Revision ID: 0008
Revises: 0007
Create Date: 2026-12-28

Questions an owner saves, the runs that ask them all again, and what each run answered.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0008"
down_revision: str | None = "0007"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _id() -> sa.Column:
    return sa.Column("id", sa.String(40), primary_key=True)


def _reference(name: str, table: str, *, keep: bool = False) -> sa.Column:
    return sa.Column(
        name,
        sa.String(40),
        sa.ForeignKey(f"{table}.id", ondelete="SET NULL" if keep else "CASCADE"),
        nullable=keep,
    )


def _now(name: str = "created_at") -> sa.Column:
    return sa.Column(name, sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False)


def upgrade() -> None:
    op.create_table(
        "quality_cases",
        _id(),
        _reference("project_id", "projects"),
        sa.Column("question", sa.Text(), nullable=False),
        sa.Column("expected", sa.String(10), nullable=False),
        _reference("document_id", "documents", keep=True),
        sa.Column("document_title", sa.String(500), nullable=True),
        _now(),
    )
    op.create_table(
        "quality_runs",
        _id(),
        _reference("project_id", "projects"),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("error", sa.String(60), nullable=True),
        sa.Column("settings", sa.JSON(), nullable=False),
        sa.Column("total", sa.Integer(), nullable=False),
        sa.Column("passed", sa.Integer(), nullable=False),
        _now(),
        _now("updated_at"),
    )
    op.create_table(
        "quality_results",
        _id(),
        _reference("run_id", "quality_runs"),
        _reference("case_id", "quality_cases", keep=True),
        sa.Column("ordinal", sa.Integer(), nullable=False),
        sa.Column("question", sa.Text(), nullable=False),
        sa.Column("expected", sa.String(10), nullable=False),
        sa.Column("expected_title", sa.String(500), nullable=True),
        sa.Column("passed", sa.Boolean(), nullable=False),
        sa.Column("reason", sa.String(60), nullable=True),
        sa.Column("answer", sa.Text(), nullable=False),
        sa.Column("confidence", sa.Float(), nullable=True),
        sa.Column("sources", sa.JSON(), nullable=False),
        sa.Column("duration_ms", sa.Float(), nullable=True),
        _now(),
    )
    for table, column in (
        ("quality_cases", "project_id"),
        ("quality_cases", "document_id"),
        ("quality_runs", "project_id"),
        ("quality_results", "run_id"),
        ("quality_results", "case_id"),
    ):
        op.create_index(f"ix_{table}_{column}", table, [column])


def downgrade() -> None:
    for table in ("quality_results", "quality_runs", "quality_cases"):
        op.drop_table(table)
