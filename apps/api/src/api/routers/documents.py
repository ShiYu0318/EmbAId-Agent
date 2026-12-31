import math
import re
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import APIRouter, Query, Response, status
from pydantic import AwareDatetime, BaseModel, Field
from sqlalchemy import Integer, delete, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.sql.compiler import SQLCompiler
from sqlalchemy.sql.functions import FunctionElement

from ...db.models import (
    Document,
    DocumentChunk,
    DocumentTag,
    Organization,
    Project,
    Tag,
)
from ...search.factory import get_search_backend
from ...storage import document_prefix, get_storage
from ..deps import Actor, ManagingActor, SessionDep, owned_project
from ..errors import Conflict, InvalidPeriod, NotFound

router = APIRouter(prefix="/v1", tags=["documents"])


class TagCreate(BaseModel):
    name: str = Field(min_length=1, max_length=80)


class TagUpdate(BaseModel):
    name: str = Field(min_length=1, max_length=80)


class TagPayload(BaseModel):
    id: str
    project_id: str
    name: str
    created_at: datetime


def _tag_payload(tag: Tag) -> TagPayload:
    return TagPayload(
        id=tag.id, project_id=tag.project_id, name=tag.name, created_at=tag.created_at
    )


async def _owned_tag(session: AsyncSession, actor: Actor, tag_id: str) -> Tag:
    result = await session.execute(
        select(Tag)
        .join(Project, Tag.project_id == Project.id)
        .join(Organization, Project.org_id == Organization.id)
        .where(Tag.id == tag_id, actor.owns_project())
    )
    tag = result.scalars().first()
    if tag is None:
        raise NotFound("tag not found")
    return tag


@router.get("/projects/{project_id}/tags", response_model=list[TagPayload])
async def list_tags(project_id: str, actor: ManagingActor, session: SessionDep) -> list[TagPayload]:
    project = await owned_project(session, actor, project_id)
    result = await session.execute(
        select(Tag).where(Tag.project_id == project.id).order_by(Tag.name)
    )
    return [_tag_payload(tag) for tag in result.scalars().all()]


@router.post(
    "/projects/{project_id}/tags", response_model=TagPayload, status_code=status.HTTP_201_CREATED
)
async def create_tag(
    project_id: str, payload: TagCreate, actor: ManagingActor, session: SessionDep
) -> TagPayload:
    project = await owned_project(session, actor, project_id)
    tag = Tag(project_id=project.id, name=payload.name)
    session.add(tag)
    try:
        await session.commit()
    except IntegrityError as exc:
        await session.rollback()
        raise Conflict("a tag with this name already exists in this project") from exc
    return _tag_payload(tag)


@router.patch("/tags/{tag_id}", response_model=TagPayload)
async def update_tag(
    tag_id: str, payload: TagUpdate, actor: ManagingActor, session: SessionDep
) -> TagPayload:
    tag = await _owned_tag(session, actor, tag_id)
    tag.name = payload.name
    try:
        await session.commit()
    except IntegrityError as exc:
        await session.rollback()
        raise Conflict("a tag with this name already exists in this project") from exc
    return _tag_payload(tag)


@router.delete("/tags/{tag_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_tag(tag_id: str, actor: ManagingActor, session: SessionDep) -> Response:
    tag = await _owned_tag(session, actor, tag_id)
    await session.delete(tag)
    await session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


class ChunkPayload(BaseModel):
    id: str
    ordinal: int
    content: str
    trust_score: float
    page: int | None = None
    page_end: int | None = None


class DocumentPayload(BaseModel):
    id: str
    project_id: str
    source_id: str | None
    title: str
    url: str | None
    status: str
    error: str | None
    current_step: str | None = None
    failed_step: str | None = None
    enabled: bool
    chunk_count: int
    token_count: int
    is_stale: bool
    last_verified_at: datetime | None
    valid_from: datetime | None = None
    valid_until: datetime | None = None
    # False before valid_from and from valid_until on: the document is not used in answers.
    in_effect: bool = True
    created_at: datetime
    tags: list[str] = Field(default_factory=list)


class DocumentDetail(DocumentPayload):
    chunks: list[ChunkPayload] = Field(default_factory=list)


def _staleness_cutoff(project: Project) -> datetime:
    return datetime.now(UTC) - timedelta(days=project.staleness_days)


def _is_stale(document: Document, cutoff: datetime) -> bool:
    # Never verified means it never finished indexing: pending or failed, not outdated.
    if document.last_verified_at is None:
        return False
    verified = document.last_verified_at
    if verified.tzinfo is None:
        verified = verified.replace(tzinfo=UTC)
    return verified < cutoff


class Utf8Length(FunctionElement[int]):
    """The size of a text in UTF-8 bytes. SQLite only got octet_length in 3.43."""

    type = Integer()
    inherit_cache = True


@compiles(Utf8Length)
def _octet_length(element: Utf8Length, compiler: SQLCompiler, **kwargs: Any) -> str:
    return f"octet_length({compiler.process(element.clauses, **kwargs)})"


@compiles(Utf8Length, "sqlite")
def _blob_length(element: Utf8Length, compiler: SQLCompiler, **kwargs: Any) -> str:
    return f"length(CAST({compiler.process(element.clauses, **kwargs)} AS BLOB))"


_TEXT_SIZE = (
    func.coalesce(func.sum(func.length(DocumentChunk.content)), 0),
    func.coalesce(func.sum(Utf8Length(DocumentChunk.content)), 0),
)


def _estimate_tokens(chars: int, size: int) -> int:
    """About one token per Chinese character and one per four Latin ones.

    A Chinese character takes three bytes and a Latin one a single byte, so the bytes beyond one
    per character tell how many are Chinese. llama3 used 0.97 to 1.2 tokens per Chinese character
    on three Chinese documents, and 1.8 on a spreadsheet that is mostly numbers.
    """
    wide = (size - chars) / 2
    return math.ceil(wide + (chars - wide) / 4)


async def _chunk_stats(session: AsyncSession, document_id: str) -> tuple[int, int]:
    row = (
        await session.execute(
            select(
                func.count(DocumentChunk.id),
                *_TEXT_SIZE,
            ).where(DocumentChunk.document_id == document_id)
        )
    ).one()
    return int(row[0]), _estimate_tokens(int(row[1]), int(row[2]))


def _as_utc(value: datetime | None) -> datetime | None:
    """SQLite returns the stored UTC time without its zone."""
    return value.replace(tzinfo=UTC) if value is not None and value.tzinfo is None else value


def _document_payload(
    document: Document, chunk_count: int, token_count: int, cutoff: datetime, tags: list[str]
) -> DocumentPayload:
    error = document.error
    # Older workers persisted raw exception strings, which can contain provider credentials.
    if error and document.ingestion_step is None and re.match(r"^[A-Za-z_]\w*:", error):
        error = "A previous ingestion attempt failed. Retry ingestion for updated details."
    now = datetime.now(UTC)
    starts, ends = _as_utc(document.valid_from), _as_utc(document.valid_until)
    return DocumentPayload(
        id=document.id,
        project_id=document.project_id,
        source_id=document.source_id,
        title=document.title,
        url=document.url,
        status=document.status,
        error=error,
        current_step=document.ingestion_step if document.status == "processing" else None,
        failed_step=document.ingestion_step if document.status == "failed" else None,
        enabled=document.enabled,
        chunk_count=chunk_count,
        token_count=token_count,
        is_stale=_is_stale(document, cutoff),
        last_verified_at=document.last_verified_at,
        valid_from=starts,
        valid_until=ends,
        in_effect=(starts is None or starts <= now) and (ends is None or ends > now),
        created_at=document.created_at,
        tags=tags,
    )


async def _owned_document(session: AsyncSession, actor: Actor, document_id: str) -> Document:
    result = await session.execute(
        select(Document)
        .join(Project, Document.project_id == Project.id)
        .join(Organization, Project.org_id == Organization.id)
        .where(Document.id == document_id, actor.owns_project())
    )
    document = result.scalars().first()
    if document is None:
        raise NotFound("document not found")
    return document


async def _tags_for(session: AsyncSession, document_ids: list[str]) -> dict[str, list[str]]:
    if not document_ids:
        return {}
    result = await session.execute(
        select(DocumentTag.document_id, Tag.name)
        .join(Tag, DocumentTag.tag_id == Tag.id)
        .where(DocumentTag.document_id.in_(document_ids))
    )
    mapping: dict[str, list[str]] = {}
    for document_id, name in result.all():
        mapping.setdefault(document_id, []).append(name)
    return mapping


@router.get("/projects/{project_id}/documents", response_model=list[DocumentPayload])
async def list_documents(
    project_id: str,
    actor: ManagingActor,
    session: SessionDep,
    document_status: str | None = Query(default=None, alias="status"),
    stale_only: bool = False,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
) -> list[DocumentPayload]:
    project = await owned_project(session, actor, project_id)
    cutoff = _staleness_cutoff(project)

    query = select(Document).where(Document.project_id == project.id)
    if document_status:
        query = query.where(Document.status == document_status)
    if stale_only:
        # Filter in the query, before paging: filtering a fetched page would hide stale
        # documents that sit beyond it and return short pages.
        query = query.where(Document.last_verified_at < cutoff)

    result = await session.execute(
        query.order_by(Document.created_at.desc()).limit(limit).offset(offset)
    )
    documents = list(result.scalars().all())

    stats = (
        await session.execute(
            select(
                DocumentChunk.document_id,
                func.count(DocumentChunk.id),
                *_TEXT_SIZE,
            )
            .where(DocumentChunk.document_id.in_([d.id for d in documents]))
            .group_by(DocumentChunk.document_id)
        )
    ).all()
    counts = {row[0]: int(row[1]) for row in stats}
    tokens = {row[0]: _estimate_tokens(int(row[2]), int(row[3])) for row in stats}
    tags = await _tags_for(session, [d.id for d in documents])

    return [
        _document_payload(
            document,
            counts.get(document.id, 0),
            tokens.get(document.id, 0),
            cutoff,
            tags.get(document.id, []),
        )
        for document in documents
    ]


@router.get("/documents/{document_id}", response_model=DocumentDetail)
async def get_document(
    document_id: str, actor: ManagingActor, session: SessionDep
) -> DocumentDetail:
    document = await _owned_document(session, actor, document_id)
    project = await session.get(Project, document.project_id)
    if project is None:
        raise NotFound("project not found")

    result = await session.execute(
        select(DocumentChunk)
        .where(DocumentChunk.document_id == document.id)
        .order_by(DocumentChunk.ordinal)
    )
    chunks = list(result.scalars().all())
    tags = await _tags_for(session, [document.id])
    text = "".join(chunk.content for chunk in chunks)
    token_count = _estimate_tokens(len(text), len(text.encode()))

    base = _document_payload(
        document, len(chunks), token_count, _staleness_cutoff(project), tags.get(document.id, [])
    )
    return DocumentDetail(
        **base.model_dump(),
        chunks=[
            ChunkPayload(
                id=chunk.id,
                ordinal=chunk.ordinal,
                content=chunk.content,
                trust_score=chunk.trust_score,
                page=(chunk.meta or {}).get("page"),
                page_end=(chunk.meta or {}).get("page_end"),
            )
            for chunk in chunks
        ],
    )


class DocumentUpdate(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=500)
    enabled: bool | None = None
    # With a time zone, so the period does not depend on where the server runs. Null clears it.
    valid_from: AwareDatetime | None = None
    valid_until: AwareDatetime | None = None


@router.patch("/documents/{document_id}", response_model=DocumentPayload)
async def update_document(
    document_id: str, payload: DocumentUpdate, actor: ManagingActor, session: SessionDep
) -> DocumentPayload:
    document = await _owned_document(session, actor, document_id)
    project = await session.get(Project, document.project_id)
    if project is None:
        raise NotFound("project not found")

    if payload.title is not None:
        document.title = payload.title
    if payload.enabled is not None:
        document.enabled = payload.enabled
    for name in {"valid_from", "valid_until"} & payload.model_fields_set:
        value = getattr(payload, name)
        setattr(document, name, value.astimezone(UTC) if value else None)
    starts, ends = _as_utc(document.valid_from), _as_utc(document.valid_until)
    if starts and ends and starts >= ends:
        raise InvalidPeriod
    await session.commit()

    chunk_count, token_count = await _chunk_stats(session, document.id)
    tags = await _tags_for(session, [document.id])
    return _document_payload(
        document, chunk_count, token_count, _staleness_cutoff(project), tags.get(document.id, [])
    )


async def purge_document(session: AsyncSession, document: Document) -> None:
    # The rows go last, so that after a failure the document is still there to delete again.
    await get_search_backend().delete_document(document.project_id, document.id)
    await get_storage().delete_prefix(document_prefix(document.project_id, document.id))
    await session.execute(delete(DocumentChunk).where(DocumentChunk.document_id == document.id))
    await session.delete(document)


@router.delete("/documents/{document_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_document(document_id: str, actor: ManagingActor, session: SessionDep) -> Response:
    document = await _owned_document(session, actor, document_id)
    await purge_document(session, document)
    await session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/documents/{document_id}/verify", response_model=DocumentPayload)
async def verify_document(
    document_id: str, actor: ManagingActor, session: SessionDep
) -> DocumentPayload:
    document = await _owned_document(session, actor, document_id)
    project = await session.get(Project, document.project_id)
    if project is None:
        raise NotFound("project not found")

    document.last_verified_at = datetime.now(UTC)
    await session.commit()

    chunk_count, token_count = await _chunk_stats(session, document.id)
    tags = await _tags_for(session, [document.id])
    return _document_payload(
        document, chunk_count, token_count, _staleness_cutoff(project), tags.get(document.id, [])
    )


class DocumentTagUpdate(BaseModel):
    tag_ids: list[str] = Field(default_factory=list)


@router.put("/documents/{document_id}/tags", response_model=DocumentPayload)
async def set_document_tags(
    document_id: str, payload: DocumentTagUpdate, actor: ManagingActor, session: SessionDep
) -> DocumentPayload:
    document = await _owned_document(session, actor, document_id)
    project = await session.get(Project, document.project_id)
    if project is None:
        raise NotFound("project not found")

    if payload.tag_ids:
        result = await session.execute(
            select(Tag.id).where(Tag.id.in_(payload.tag_ids), Tag.project_id == document.project_id)
        )
        valid = set(result.scalars().all())
        missing = set(payload.tag_ids) - valid
        if missing:
            raise NotFound("one or more tags do not belong to this project")

    await session.execute(delete(DocumentTag).where(DocumentTag.document_id == document.id))
    session.add_all(
        [DocumentTag(document_id=document.id, tag_id=tag_id) for tag_id in payload.tag_ids]
    )
    await session.commit()

    chunk_count, token_count = await _chunk_stats(session, document.id)
    tags = await _tags_for(session, [document.id])
    return _document_payload(
        document, chunk_count, token_count, _staleness_cutoff(project), tags.get(document.id, [])
    )
