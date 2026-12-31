from datetime import datetime
from typing import Any

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

from . import ids


class Base(DeclarativeBase):
    type_annotation_map = {dict[str, Any]: JSON, list[str]: JSON}


def _now_column(**kwargs: Any) -> Mapped[datetime]:
    return mapped_column(DateTime(timezone=True), server_default=func.now(), **kwargs)


class User(Base):
    __tablename__ = "users"

    id: Mapped[str] = mapped_column(String(40), primary_key=True, default=ids.user_id)
    email: Mapped[str] = mapped_column(String(320), unique=True, index=True)
    password_hash: Mapped[str | None] = mapped_column(String(255), default=None)
    google_sub: Mapped[str | None] = mapped_column(
        String(64), unique=True, index=True, default=None
    )
    display_name: Mapped[str | None] = mapped_column(String(120), default=None)
    avatar_url: Mapped[str | None] = mapped_column(String(500), default=None)
    locale: Mapped[str] = mapped_column(String(10), default="zh-TW")
    created_at: Mapped[datetime] = _now_column()

    organizations: Mapped[list["Organization"]] = relationship(back_populates="owner")


class Organization(Base):
    __tablename__ = "organizations"

    id: Mapped[str] = mapped_column(String(40), primary_key=True, default=ids.org_id)
    name: Mapped[str] = mapped_column(String(160))
    owner_user_id: Mapped[str] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    created_at: Mapped[datetime] = _now_column()

    owner: Mapped[User] = relationship(back_populates="organizations")
    projects: Mapped[list["Project"]] = relationship(
        back_populates="organization", cascade="all, delete-orphan"
    )


class Project(Base):
    __tablename__ = "projects"

    id: Mapped[str] = mapped_column(String(40), primary_key=True, default=ids.project_id)
    org_id: Mapped[str] = mapped_column(
        ForeignKey("organizations.id", ondelete="CASCADE"), index=True
    )
    name: Mapped[str] = mapped_column(String(160))
    template: Mapped[str | None] = mapped_column(String(40), default=None)
    system_prompt: Mapped[str | None] = mapped_column(Text, default=None)
    chat_provider: Mapped[str] = mapped_column(String(40), default="anthropic")
    chat_model: Mapped[str] = mapped_column(String(120), default="claude-sonnet-5-5")
    embedding_provider: Mapped[str] = mapped_column(String(40), default="openai")
    embedding_model: Mapped[str] = mapped_column(String(120), default="text-embedding-3-small")
    default_locale: Mapped[str] = mapped_column(String(10), default="zh-TW")
    widget_config: Mapped[dict[str, Any]] = mapped_column(default=dict)
    confidence_threshold: Mapped[float] = mapped_column(Float, default=0.35)
    staleness_days: Mapped[int] = mapped_column(Integer, default=180)
    # Retrieval overrides; None follows the server's RETRIEVAL_* and RERANK_MIN_SCORE settings.
    retrieval_candidates: Mapped[int | None] = mapped_column(Integer, default=None)
    retrieval_top_k: Mapped[int | None] = mapped_column(Integer, default=None)
    rerank_min_score: Mapped[float | None] = mapped_column(Float, default=None)
    # None keeps conversations until they are deleted by hand.
    conversation_retention_days: Mapped[int | None] = mapped_column(Integer, default=None)
    # None sets no limit.
    monthly_token_limit: Mapped[int | None] = mapped_column(BigInteger, default=None)
    created_at: Mapped[datetime] = _now_column()

    organization: Mapped[Organization] = relationship(back_populates="projects")


class TokenUsage(Base):
    """Tokens a project's answers used in one calendar month, UTC."""

    __tablename__ = "token_usage"

    project_id: Mapped[str] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), primary_key=True
    )
    month: Mapped[str] = mapped_column(String(7), primary_key=True)
    prompt_tokens: Mapped[int] = mapped_column(BigInteger, default=0)
    completion_tokens: Mapped[int] = mapped_column(BigInteger, default=0)


class ApiKey(Base):
    __tablename__ = "api_keys"

    id: Mapped[str] = mapped_column(String(40), primary_key=True, default=ids.api_key_id)
    project_id: Mapped[str] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), index=True
    )
    name: Mapped[str] = mapped_column(String(120), default="default")
    type: Mapped[str] = mapped_column(String(20))
    key_hash: Mapped[str] = mapped_column(String(255), unique=True, index=True)
    key_prefix: Mapped[str] = mapped_column(String(24), index=True)
    allowed_origins: Mapped[list[str]] = mapped_column(default=list)
    rate_limit_per_minute: Mapped[int] = mapped_column(Integer, default=20)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    created_at: Mapped[datetime] = _now_column()


class IngestionSource(Base):
    __tablename__ = "ingestion_sources"

    id: Mapped[str] = mapped_column(String(40), primary_key=True, default=ids.source_id)
    project_id: Mapped[str] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), index=True
    )
    type: Mapped[str] = mapped_column(String(40))
    config: Mapped[dict[str, Any]] = mapped_column(default=dict)
    schedule: Mapped[str | None] = mapped_column(String(40), default=None)
    status: Mapped[str] = mapped_column(String(20), default="pending")
    last_run_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    last_error: Mapped[str | None] = mapped_column(Text, default=None)
    ingestion_step: Mapped[str | None] = mapped_column(String(5), default=None)
    ingestion_deadline: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), default=None
    )
    created_at: Mapped[datetime] = _now_column()


class CrawlProgress(Base):
    __tablename__ = "crawl_progress"

    source_id: Mapped[str] = mapped_column(
        ForeignKey("ingestion_sources.id", ondelete="CASCADE"), primary_key=True
    )
    run_id: Mapped[str] = mapped_column(String(36), unique=True)
    phase: Mapped[str] = mapped_column(String(16), default="crawling")
    pages_fetched: Mapped[int] = mapped_column(Integer, default=0)
    pages_failed: Mapped[int] = mapped_column(Integer, default=0)
    page_error: Mapped[str | None] = mapped_column(Text, default=None)
    documents_total: Mapped[int] = mapped_column(Integer, default=0)
    documents_indexed: Mapped[int] = mapped_column(Integer, default=0)
    documents_failed: Mapped[int] = mapped_column(Integer, default=0)


class CrawlIndexJob(Base):
    __tablename__ = "crawl_index_jobs"

    source_id: Mapped[str] = mapped_column(
        ForeignKey("ingestion_sources.id", ondelete="CASCADE"), index=True
    )
    run_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    document_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    completed: Mapped[bool] = mapped_column(Boolean, default=False)


class Document(Base):
    __tablename__ = "documents"

    id: Mapped[str] = mapped_column(String(40), primary_key=True, default=ids.document_id)
    project_id: Mapped[str] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), index=True
    )
    source_id: Mapped[str | None] = mapped_column(
        ForeignKey("ingestion_sources.id", ondelete="SET NULL"), default=None, index=True
    )
    title: Mapped[str] = mapped_column(String(500))
    url: Mapped[str | None] = mapped_column(String(2000), default=None)
    storage_key: Mapped[str | None] = mapped_column(String(500), default=None)
    content_hash: Mapped[str | None] = mapped_column(String(64), default=None, index=True)
    status: Mapped[str] = mapped_column(String(20), default="pending")
    error: Mapped[str | None] = mapped_column(Text, default=None)
    ingestion_step: Mapped[str | None] = mapped_column(String(5), default=None)
    ingestion_deadline: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), default=None
    )
    # Opaque token of the job that claimed this document; the deadline only marks expiry.
    ingestion_lease: Mapped[str | None] = mapped_column(String(32), default=None)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    last_verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    # Outside this period the document is kept but not used in answers. None leaves it open.
    valid_from: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    valid_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    created_at: Mapped[datetime] = _now_column()
    updated_at: Mapped[datetime] = _now_column(onupdate=func.now())

    chunks: Mapped[list["DocumentChunk"]] = relationship(
        back_populates="document", cascade="all, delete-orphan"
    )


class Tag(Base):
    __tablename__ = "tags"
    __table_args__ = (UniqueConstraint("project_id", "name", name="uq_tag_project_name"),)

    id: Mapped[str] = mapped_column(String(40), primary_key=True, default=ids.tag_id)
    project_id: Mapped[str] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), index=True
    )
    name: Mapped[str] = mapped_column(String(80))
    created_at: Mapped[datetime] = _now_column()


class DocumentTag(Base):
    __tablename__ = "document_tags"

    document_id: Mapped[str] = mapped_column(
        ForeignKey("documents.id", ondelete="CASCADE"), primary_key=True
    )
    tag_id: Mapped[str] = mapped_column(ForeignKey("tags.id", ondelete="CASCADE"), primary_key=True)


class DocumentChunk(Base):
    __tablename__ = "document_chunks"

    id: Mapped[str] = mapped_column(String(40), primary_key=True, default=ids.chunk_id)
    document_id: Mapped[str] = mapped_column(
        ForeignKey("documents.id", ondelete="CASCADE"), index=True
    )
    project_id: Mapped[str] = mapped_column(String(40), index=True)
    ordinal: Mapped[int] = mapped_column(Integer, default=0)
    content: Mapped[str] = mapped_column(Text)
    contextual_content: Mapped[str | None] = mapped_column(Text, default=None)
    trust_score: Mapped[float] = mapped_column(Float, default=1.0)
    meta: Mapped[dict[str, Any]] = mapped_column("metadata", default=dict)
    created_at: Mapped[datetime] = _now_column()

    document: Mapped[Document] = relationship(back_populates="chunks")


class Conversation(Base):
    __tablename__ = "conversations"

    id: Mapped[str] = mapped_column(String(40), primary_key=True, default=ids.conversation_id)
    project_id: Mapped[str] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), index=True
    )
    channel: Mapped[str] = mapped_column(String(20), default="widget")
    visitor_id: Mapped[str | None] = mapped_column(String(80), default=None, index=True)
    is_sandbox: Mapped[bool] = mapped_column(Boolean, default=False)
    title: Mapped[str | None] = mapped_column(String(300), default=None)
    locale: Mapped[str] = mapped_column(String(10), default="zh-TW")
    started_at: Mapped[datetime] = _now_column()
    last_message_at: Mapped[datetime] = _now_column(onupdate=func.now())

    messages: Mapped[list["Message"]] = relationship(
        back_populates="conversation", cascade="all, delete-orphan"
    )


class Message(Base):
    __tablename__ = "messages"

    id: Mapped[str] = mapped_column(String(40), primary_key=True, default=ids.message_id)
    conversation_id: Mapped[str] = mapped_column(
        ForeignKey("conversations.id", ondelete="CASCADE"), index=True
    )
    role: Mapped[str] = mapped_column(String(20))
    content: Mapped[str] = mapped_column(Text)
    citations: Mapped[dict[str, Any]] = mapped_column(default=dict)
    confidence_score: Mapped[float | None] = mapped_column(Float, default=None)
    retrieval_trace: Mapped[dict[str, Any]] = mapped_column(default=dict)
    feedback: Mapped[str | None] = mapped_column(String(10), default=None)
    # Only with a thumbs down, and only when the visitor gave one.
    feedback_reason: Mapped[str | None] = mapped_column(String(20), default=None)
    prompt_tokens: Mapped[int] = mapped_column(Integer, default=0)
    completion_tokens: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = _now_column()

    conversation: Mapped[Conversation] = relationship(back_populates="messages")


class FlaggedQuestion(Base):
    __tablename__ = "flagged_questions"

    id: Mapped[str] = mapped_column(String(40), primary_key=True, default=ids.flagged_question_id)
    project_id: Mapped[str] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), index=True
    )
    question_text: Mapped[str] = mapped_column(Text)
    normalized_text: Mapped[str] = mapped_column(String(500), index=True)
    occurrence_count: Mapped[int] = mapped_column(Integer, default=1)
    draft_answer: Mapped[str | None] = mapped_column(Text, default=None)
    status: Mapped[str] = mapped_column(String(20), default="open")
    # When the question was last asked again after the content changed, and since when the
    # knowledge base answers it. A visitor who is declined again clears the second.
    checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    answerable_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    created_at: Mapped[datetime] = _now_column()
    updated_at: Mapped[datetime] = _now_column(onupdate=func.now())


class ContactRequest(Base):
    """A visitor who asked for a person after an answer was declined.

    Deleting the conversation deletes it too, so a visitor's details never outlive the
    conversation they were left in.
    """

    __tablename__ = "contact_requests"

    id: Mapped[str] = mapped_column(String(40), primary_key=True, default=ids.contact_request_id)
    project_id: Mapped[str] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), index=True
    )
    conversation_id: Mapped[str] = mapped_column(
        ForeignKey("conversations.id", ondelete="CASCADE"), index=True
    )
    # The declined answer; one request each, so sending the form twice changes the first.
    message_id: Mapped[str] = mapped_column(
        ForeignKey("messages.id", ondelete="CASCADE"), unique=True, index=True
    )
    question_text: Mapped[str] = mapped_column(Text)
    contact: Mapped[str] = mapped_column(String(200))
    note: Mapped[str | None] = mapped_column(Text, default=None)
    status: Mapped[str] = mapped_column(String(20), default="open")
    created_at: Mapped[datetime] = _now_column()
    updated_at: Mapped[datetime] = _now_column(onupdate=func.now())


class QualityCase(Base):
    """A question whose outcome the owner wants to stay the same."""

    __tablename__ = "quality_cases"

    id: Mapped[str] = mapped_column(String(40), primary_key=True, default=ids.quality_case_id)
    project_id: Mapped[str] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), index=True
    )
    question: Mapped[str] = mapped_column(Text)
    # "answer" or "refuse"
    expected: Mapped[str] = mapped_column(String(10), default="answer")
    # The document the answer has to cite, if any. The title stays when the document is
    # deleted, so that the case fails instead of quietly asking for less.
    document_id: Mapped[str | None] = mapped_column(
        ForeignKey("documents.id", ondelete="SET NULL"), index=True, default=None
    )
    document_title: Mapped[str | None] = mapped_column(String(500), default=None)
    created_at: Mapped[datetime] = _now_column()


class QualityRun(Base):
    """Every case asked once, with the settings it was asked under."""

    __tablename__ = "quality_runs"

    id: Mapped[str] = mapped_column(String(40), primary_key=True, default=ids.quality_run_id)
    project_id: Mapped[str] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), index=True
    )
    # "queued", "running", "done" or "failed"
    status: Mapped[str] = mapped_column(String(20), default="queued")
    error: Mapped[str | None] = mapped_column(String(60), default=None)
    settings: Mapped[dict[str, Any]] = mapped_column(default=dict)
    total: Mapped[int] = mapped_column(Integer, default=0)
    passed: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = _now_column()
    # Moves with every finished case, which is how an interrupted run is recognised.
    updated_at: Mapped[datetime] = _now_column(onupdate=func.now())


class QualityResult(Base):
    __tablename__ = "quality_results"

    id: Mapped[str] = mapped_column(String(40), primary_key=True, default=ids.quality_result_id)
    run_id: Mapped[str] = mapped_column(
        ForeignKey("quality_runs.id", ondelete="CASCADE"), index=True
    )
    case_id: Mapped[str | None] = mapped_column(
        ForeignKey("quality_cases.id", ondelete="SET NULL"), index=True, default=None
    )
    ordinal: Mapped[int] = mapped_column(Integer, default=0)
    question: Mapped[str] = mapped_column(Text)
    expected: Mapped[str] = mapped_column(String(10))
    expected_title: Mapped[str | None] = mapped_column(String(500), default=None)
    passed: Mapped[bool] = mapped_column(Boolean, default=False)
    # Why it did not pass: "refused", "answered", "wrong_source", "source_missing" or the code
    # of a model failure.
    reason: Mapped[str | None] = mapped_column(String(60), default=None)
    answer: Mapped[str] = mapped_column(Text, default="")
    confidence: Mapped[float | None] = mapped_column(Float, default=None)
    sources: Mapped[dict[str, Any]] = mapped_column(default=dict)
    duration_ms: Mapped[float | None] = mapped_column(Float, default=None)
    created_at: Mapped[datetime] = _now_column()


class WebhookEndpoint(Base):
    __tablename__ = "webhook_endpoints"

    id: Mapped[str] = mapped_column(String(40), primary_key=True, default=ids.webhook_id)
    project_id: Mapped[str] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), index=True
    )
    url: Mapped[str] = mapped_column(String(2000))
    secret: Mapped[str] = mapped_column(String(120))
    subscribed_events: Mapped[list[str]] = mapped_column(default=list)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = _now_column()


class WebhookDelivery(Base):
    __tablename__ = "webhook_deliveries"

    id: Mapped[str] = mapped_column(String(40), primary_key=True, default=ids.delivery_id)
    endpoint_id: Mapped[str] = mapped_column(
        ForeignKey("webhook_endpoints.id", ondelete="CASCADE"), index=True
    )
    event: Mapped[str] = mapped_column(String(60))
    payload: Mapped[dict[str, Any]] = mapped_column(default=dict)
    status_code: Mapped[int | None] = mapped_column(Integer, default=None)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    error: Mapped[str | None] = mapped_column(Text, default=None)
    created_at: Mapped[datetime] = _now_column()
