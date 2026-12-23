"""baseline schema

Revision ID: 0001
Revises:
Create Date: 2026-12-14

The schema as of #135, frozen here so later model changes do not alter it. Databases from
before versioned migrations were built by ``create_all`` and have no ``alembic_version`` table,
so this revision must also run on them: it only creates missing tables and adds the #135
ingestion tracking columns where they are missing.
"""

from collections.abc import Sequence
from typing import Any

import sqlalchemy as sa
from alembic import op

revision: str = "0001"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

metadata = sa.MetaData()


def _id(**kwargs: Any) -> sa.Column:
    return sa.Column("id", sa.String(40), primary_key=True, **kwargs)


def _project_id() -> sa.Column:
    return sa.Column(
        "project_id",
        sa.String(40),
        sa.ForeignKey("projects.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )


def _now(name: str = "created_at") -> sa.Column:
    return sa.Column(name, sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False)


def _ingestion_columns() -> list[sa.Column]:
    return [
        sa.Column("ingestion_step", sa.String(5), nullable=True),
        sa.Column("ingestion_deadline", sa.DateTime(timezone=True), nullable=True),
    ]


sa.Table(
    "users",
    metadata,
    _id(),
    sa.Column("email", sa.String(320), nullable=False, unique=True, index=True),
    sa.Column("password_hash", sa.String(255), nullable=True),
    sa.Column("google_sub", sa.String(64), nullable=True, unique=True, index=True),
    sa.Column("display_name", sa.String(120), nullable=True),
    sa.Column("avatar_url", sa.String(500), nullable=True),
    sa.Column("locale", sa.String(10), nullable=False),
    _now(),
)
sa.Table(
    "organizations",
    metadata,
    _id(),
    sa.Column("name", sa.String(160), nullable=False),
    sa.Column(
        "owner_user_id",
        sa.String(40),
        sa.ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    ),
    _now(),
)
sa.Table(
    "projects",
    metadata,
    _id(),
    sa.Column(
        "org_id",
        sa.String(40),
        sa.ForeignKey("organizations.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    ),
    sa.Column("name", sa.String(160), nullable=False),
    sa.Column("template", sa.String(40), nullable=True),
    sa.Column("system_prompt", sa.Text(), nullable=True),
    sa.Column("chat_provider", sa.String(40), nullable=False),
    sa.Column("chat_model", sa.String(120), nullable=False),
    sa.Column("embedding_provider", sa.String(40), nullable=False),
    sa.Column("embedding_model", sa.String(120), nullable=False),
    sa.Column("default_locale", sa.String(10), nullable=False),
    sa.Column("widget_config", sa.JSON(), nullable=False),
    sa.Column("confidence_threshold", sa.Float(), nullable=False),
    sa.Column("staleness_days", sa.Integer(), nullable=False),
    _now(),
)
sa.Table(
    "api_keys",
    metadata,
    _id(),
    _project_id(),
    sa.Column("name", sa.String(120), nullable=False),
    sa.Column("type", sa.String(20), nullable=False),
    sa.Column("key_hash", sa.String(255), nullable=False, unique=True, index=True),
    sa.Column("key_prefix", sa.String(24), nullable=False, index=True),
    sa.Column("allowed_origins", sa.JSON(), nullable=False),
    sa.Column("rate_limit_per_minute", sa.Integer(), nullable=False),
    sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
    _now(),
)
sa.Table(
    "ingestion_sources",
    metadata,
    _id(),
    _project_id(),
    sa.Column("type", sa.String(40), nullable=False),
    sa.Column("config", sa.JSON(), nullable=False),
    sa.Column("schedule", sa.String(40), nullable=True),
    sa.Column("status", sa.String(20), nullable=False),
    sa.Column("last_run_at", sa.DateTime(timezone=True), nullable=True),
    sa.Column("last_error", sa.Text(), nullable=True),
    *_ingestion_columns(),
    _now(),
)
sa.Table(
    "crawl_progress",
    metadata,
    sa.Column(
        "source_id",
        sa.String(40),
        sa.ForeignKey("ingestion_sources.id", ondelete="CASCADE"),
        primary_key=True,
    ),
    sa.Column("run_id", sa.String(36), nullable=False, unique=True),
    sa.Column("phase", sa.String(16), nullable=False),
    sa.Column("pages_fetched", sa.Integer(), nullable=False),
    sa.Column("pages_failed", sa.Integer(), nullable=False),
    sa.Column("page_error", sa.Text(), nullable=True),
    sa.Column("documents_total", sa.Integer(), nullable=False),
    sa.Column("documents_indexed", sa.Integer(), nullable=False),
    sa.Column("documents_failed", sa.Integer(), nullable=False),
)
sa.Table(
    "crawl_index_jobs",
    metadata,
    sa.Column(
        "source_id",
        sa.String(40),
        sa.ForeignKey("ingestion_sources.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    ),
    sa.Column("run_id", sa.String(36), primary_key=True),
    sa.Column("document_id", sa.String(40), primary_key=True),
    sa.Column("completed", sa.Boolean(), nullable=False),
)
sa.Table(
    "documents",
    metadata,
    _id(),
    _project_id(),
    sa.Column(
        "source_id",
        sa.String(40),
        sa.ForeignKey("ingestion_sources.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    ),
    sa.Column("title", sa.String(500), nullable=False),
    sa.Column("url", sa.String(2000), nullable=True),
    sa.Column("storage_key", sa.String(500), nullable=True),
    sa.Column("content_hash", sa.String(64), nullable=True, index=True),
    sa.Column("status", sa.String(20), nullable=False),
    sa.Column("error", sa.Text(), nullable=True),
    *_ingestion_columns(),
    sa.Column("enabled", sa.Boolean(), nullable=False),
    sa.Column("last_verified_at", sa.DateTime(timezone=True), nullable=True),
    _now(),
    _now("updated_at"),
)
sa.Table(
    "tags",
    metadata,
    _id(),
    _project_id(),
    sa.Column("name", sa.String(80), nullable=False),
    _now(),
    sa.UniqueConstraint("project_id", "name", name="uq_tag_project_name"),
)
sa.Table(
    "document_tags",
    metadata,
    sa.Column(
        "document_id",
        sa.String(40),
        sa.ForeignKey("documents.id", ondelete="CASCADE"),
        primary_key=True,
    ),
    sa.Column(
        "tag_id", sa.String(40), sa.ForeignKey("tags.id", ondelete="CASCADE"), primary_key=True
    ),
)
sa.Table(
    "document_chunks",
    metadata,
    _id(),
    sa.Column(
        "document_id",
        sa.String(40),
        sa.ForeignKey("documents.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    ),
    sa.Column("project_id", sa.String(40), nullable=False, index=True),
    sa.Column("ordinal", sa.Integer(), nullable=False),
    sa.Column("content", sa.Text(), nullable=False),
    sa.Column("contextual_content", sa.Text(), nullable=True),
    sa.Column("trust_score", sa.Float(), nullable=False),
    sa.Column("metadata", sa.JSON(), nullable=False),
    _now(),
)
sa.Table(
    "conversations",
    metadata,
    _id(),
    _project_id(),
    sa.Column("channel", sa.String(20), nullable=False),
    sa.Column("visitor_id", sa.String(80), nullable=True, index=True),
    sa.Column("is_sandbox", sa.Boolean(), nullable=False),
    sa.Column("title", sa.String(300), nullable=True),
    sa.Column("locale", sa.String(10), nullable=False),
    _now("started_at"),
    _now("last_message_at"),
)
sa.Table(
    "messages",
    metadata,
    _id(),
    sa.Column(
        "conversation_id",
        sa.String(40),
        sa.ForeignKey("conversations.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    ),
    sa.Column("role", sa.String(20), nullable=False),
    sa.Column("content", sa.Text(), nullable=False),
    sa.Column("citations", sa.JSON(), nullable=False),
    sa.Column("confidence_score", sa.Float(), nullable=True),
    sa.Column("retrieval_trace", sa.JSON(), nullable=False),
    sa.Column("feedback", sa.String(10), nullable=True),
    sa.Column("prompt_tokens", sa.Integer(), nullable=False),
    sa.Column("completion_tokens", sa.Integer(), nullable=False),
    _now(),
)
sa.Table(
    "flagged_questions",
    metadata,
    _id(),
    _project_id(),
    sa.Column("question_text", sa.Text(), nullable=False),
    sa.Column("normalized_text", sa.String(500), nullable=False, index=True),
    sa.Column("occurrence_count", sa.Integer(), nullable=False),
    sa.Column("draft_answer", sa.Text(), nullable=True),
    sa.Column("status", sa.String(20), nullable=False),
    _now(),
    _now("updated_at"),
)
sa.Table(
    "semantic_cache",
    metadata,
    _id(),
    _project_id(),
    sa.Column("question", sa.Text(), nullable=False),
    sa.Column("answer", sa.Text(), nullable=False),
    sa.Column("citations", sa.JSON(), nullable=False),
    sa.Column("hit_count", sa.Integer(), nullable=False),
    _now(),
)
sa.Table(
    "webhook_endpoints",
    metadata,
    _id(),
    _project_id(),
    sa.Column("url", sa.String(2000), nullable=False),
    sa.Column("secret", sa.String(120), nullable=False),
    sa.Column("subscribed_events", sa.JSON(), nullable=False),
    sa.Column("active", sa.Boolean(), nullable=False),
    _now(),
)
sa.Table(
    "webhook_deliveries",
    metadata,
    _id(),
    sa.Column(
        "endpoint_id",
        sa.String(40),
        sa.ForeignKey("webhook_endpoints.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    ),
    sa.Column("event", sa.String(60), nullable=False),
    sa.Column("payload", sa.JSON(), nullable=False),
    sa.Column("status_code", sa.Integer(), nullable=True),
    sa.Column("attempts", sa.Integer(), nullable=False),
    sa.Column("error", sa.Text(), nullable=True),
    _now(),
)


def upgrade() -> None:
    bind = op.get_bind()
    # Creates only the tables a create_all database is missing, with their indexes.
    metadata.create_all(bind, checkfirst=True)
    # Databases created before #135 lack the nullable ingestion tracking columns.
    inspector = sa.inspect(bind)
    for table in ("ingestion_sources", "documents"):
        existing = {column["name"] for column in inspector.get_columns(table)}
        for column in _ingestion_columns():
            if column.name not in existing:
                op.add_column(table, column)


def downgrade() -> None:
    metadata.drop_all(op.get_bind())
