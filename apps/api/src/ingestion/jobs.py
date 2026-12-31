import asyncio
import hashlib
import json
import logging
import re
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from .. import events, gaps
from ..config import get_settings
from ..db.models import (
    CrawlIndexJob,
    CrawlProgress,
    Document,
    DocumentChunk,
    DocumentTag,
    IngestionSource,
    Project,
    WebhookDelivery,
    WebhookEndpoint,
)
from ..db.session import session_scope
from ..rag import starters
from ..rag.text import with_title
from ..search.base import IndexedChunk
from ..security.api_keys import sign_payload
from ..security.outbound import pinned_client
from ..storage import document_prefix
from ..tasks.queue import enqueue
from . import crawl_progress, runtime, status
from .chunking import chunk_text
from .connectors import build_connector
from .contextual import contextualize, embedding_inputs
from .crawl_errors import CrawlFailure, format_source_error
from .loaders import LoadedDocument, join_pages, load_document
from .locations import locate_chunks
from .ocr import OcrUnavailableError, merge_pages, ocr_pages
from .web import (
    DEFAULT_MAX_PAGES,
    FetchedPage,
    crawl_page_limit,
    crawl_site,
    expand_sitemap,
    fetch_page,
)

logger = logging.getLogger(__name__)

EMBED_BATCH_SIZE = 64
ERROR_MAX_CHARS = 2000
WEBHOOK_MAX_ATTEMPTS = 3
WEBHOOK_BACKOFF_SECONDS = 1.0
WEBHOOK_TIMEOUT_SECONDS = 15.0
WEBHOOK_USER_AGENT = "EmbAId-Chat-Webhooks/0.1"
SIGNATURE_HEADER = "x-embaid-signature"
EVENT_HEADER = "x-embaid-event"
DELIVERY_HEADER = "x-embaid-delivery"


def utcnow() -> datetime:
    return datetime.now(UTC)


def content_digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


_UNSAFE_FILENAME_CHARS = re.compile(r"[^\w.\- ]+")
MAX_FILENAME_CHARS = 120


def safe_filename(filename: str | None) -> str:
    """Reduce a client-supplied name to a single harmless path segment."""
    name = (filename or "").replace("\\", "/").rsplit("/", 1)[-1]
    name = _UNSAFE_FILENAME_CHARS.sub("_", name).strip(" .")
    if len(name) > MAX_FILENAME_CHARS:
        stem, dot, suffix = name.rpartition(".")
        keep = MAX_FILENAME_CHARS - len(suffix) - 1
        if dot and 0 < len(suffix) <= 10:
            name = f"{stem[:keep]}.{suffix}"
        else:
            name = name[:MAX_FILENAME_CHARS]
    return name or "document"


def storage_key_for(project_id: str, document_id: str, filename: str) -> str:
    return f"{document_prefix(project_id, document_id)}{safe_filename(filename)}"


def canonical_payload(payload: dict[str, Any]) -> bytes:
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()


def _truncate(message: str) -> str:
    return message[:ERROR_MAX_CHARS]


async def ingest_document(
    ctx: dict[str, Any], document_id: str, force: bool = False, crawl_run_id: str | None = None
) -> dict[str, Any]:
    if crawl_run_id is None:
        outcome = await _ingest_document(ctx, document_id, force)
        if outcome.get("status") == "ready" and not force:
            await _recheck_gaps_after(document_id)
        return outcome
    if not await crawl_progress.document_pending(crawl_run_id, document_id):
        return {"status": "skipped", "document_id": document_id}
    indexed = False
    duplicate = False
    try:
        outcome = await _ingest_document(ctx, document_id, force)
        duplicate = outcome.get("status") == "processing"
        indexed = outcome.get("status") in {"ready", "skipped"}
        return outcome
    finally:
        if not duplicate:
            await _document_done(ctx, crawl_run_id, document_id, indexed)


async def _ingest_document(ctx: dict[str, Any], document_id: str, force: bool) -> dict[str, Any]:
    # Opaque per-claim token: a stale job whose claim expired and was taken over cannot match.
    lease = uuid4().hex
    step = "fetch"
    owner = (Document.id == document_id, Document.ingestion_lease == lease)
    async with session_scope() as session:
        previous_status = await session.scalar(
            select(Document.status).where(Document.id == document_id)
        )
        if previous_status is None or previous_status == "processing":
            return {
                "status": previous_status or "missing",
                "document_id": document_id,
            }
        claimed = await session.scalar(
            update(Document)
            .where(Document.id == document_id, Document.status == previous_status)
            .values(
                status="processing",
                error=None,
                ingestion_step=step,
                ingestion_deadline=status.deadline(),
                ingestion_lease=lease,
            )
            .returning(Document.id)
        )
        if claimed is None:
            document = await session.get(Document, document_id)
            return {
                "status": "missing" if document is None else "processing",
                "document_id": document_id,
            }

    async def enter(next_step: str) -> None:
        nonlocal step
        async with session_scope() as session:
            active = await session.scalar(
                update(Document)
                .where(*owner)
                .values(ingestion_step=next_step)
                .returning(Document.id)
            )
        if active is None:
            raise RuntimeError("Ingestion claim expired")
        step = next_step

    async def fail(error: str) -> dict[str, Any]:
        async with session_scope() as session:
            await session.execute(
                update(Document)
                .where(*owner)
                .values(status="failed", error=error, ingestion_deadline=None, ingestion_lease=None)
            )
        return {"status": "failed", "document_id": document_id, "error": error, "failed_step": step}

    try:
        async with asyncio.timeout(status.JOB_TIMEOUT_SECONDS):
            async with session_scope() as session:
                document = await session.get(Document, document_id)
                project = await session.get(Project, document.project_id) if document else None
            if document is None:
                return {"status": "missing", "document_id": document_id}
            if project is None:
                raise CrawlFailure("The project for this document no longer exists.")

            title = None
            page_starts: tuple[tuple[int, int], ...] = ()
            if document.storage_key:
                data = await runtime.storage(ctx).get(document.storage_key)
                await enter("parse")
                ocr_enabled = get_settings().ocr_enabled
                loaded = await asyncio.to_thread(
                    load_document,
                    data,
                    filename=document.storage_key,
                    allow_scanned=ocr_enabled,
                )
                text, page_starts = loaded.text, loaded.page_starts
                if ocr_enabled and loaded.scanned_pages:
                    await enter("ocr")
                    text, page_starts = await _ocr_scanned_pages(ctx, project, data, loaded)
            elif document.url:
                page = await fetch_page(
                    document.url, fetcher=runtime.page_fetcher(ctx), on_step=enter
                )
                text, title = page.text, page.title[:500] if page.title else None
            else:
                raise CrawlFailure("This document has no stored file or source URL.")

            if not text.strip():
                raise CrawlFailure(status.EMPTY)
            digest = content_digest(text)
            unchanged = not force and previous_status == "ready" and document.content_hash == digest
            if not unchanged:
                chunks = await asyncio.to_thread(
                    chunk_text, text, strategy=get_settings().chunk_strategy
                )
                if not chunks:
                    raise CrawlFailure(status.EMPTY)
                locations = await asyncio.to_thread(locate_chunks, text, chunks, page_starts)
                await enter("embed")
                contextual = await contextualize(
                    chunks,
                    text,
                    model=runtime.chat_model(ctx, project),
                    enabled=get_settings().contextual_embedding_enabled,
                    locations=locations,
                )
                vectors = await _embed(
                    runtime.embeddings(ctx, project),
                    embedding_inputs(chunks, contextual, title or document.title),
                )
                if len(vectors) != len(chunks):
                    raise CrawlFailure(
                        "The embedding provider returned an unexpected vector count."
                    )

            await enter("store")
            async with session_scope() as session:
                document = await session.scalar(
                    update(Document)
                    .where(*owner)
                    .values(ingestion_step="store")
                    .returning(Document)
                )
                if document is None:
                    return {"status": "missing", "document_id": document_id}
                if title:
                    document.title = title
                count = 0
                if not unchanged:
                    count = await _index_document(
                        ctx, session, project, document, chunks, contextual, vectors, locations
                    )
                document.content_hash = digest
                document.status = "ready"
                document.ingestion_step = None
                document.ingestion_deadline = None
                document.ingestion_lease = None
                document.last_verified_at = utcnow()
                indexed = {
                    "project_id": document.project_id,
                    "document_id": document.id,
                    "source_id": document.source_id,
                    "title": document.title,
                    "url": document.url,
                    "chunks": count,
                }
            if not unchanged:
                await events.publish(project.id, "document.indexed", indexed)
            return {
                "status": "skipped" if unchanged else "ready",
                "document_id": document_id,
                "chunks": count,
            }
    except asyncio.CancelledError:
        await fail(status.INTERRUPTED)
        raise
    except Exception as exc:
        logger.info("Document %s failed at %s (%s)", document_id, step, type(exc).__name__)
        return await fail(status.failure_message(step, exc))


async def _ocr_scanned_pages(
    ctx: dict[str, Any], project: Project, data: bytes, loaded: LoadedDocument
) -> tuple[str, tuple[tuple[int, int], ...]]:
    limit = get_settings().ocr_max_pages
    scanned = loaded.scanned_pages
    if len(scanned) > limit:
        raise OcrUnavailableError(
            f"{len(scanned)} scanned pages exceed OCR_MAX_PAGES={limit}; raise the limit to "
            "OCR this document"
        )
    model = runtime.ocr_model(ctx, project)
    recognized = await ocr_pages(model, data, scanned)
    text, page_starts = join_pages(merge_pages(loaded.page_texts, recognized))
    if not text.strip():
        raise CrawlFailure(status.OCR_EMPTY)
    return text, page_starts


async def _index_document(
    ctx: dict[str, Any],
    session: AsyncSession,
    project: Project,
    document: Document,
    chunks: list[str],
    contextual: list[str | None],
    vectors: list[list[float]],
    locations: list[dict[str, Any]],
) -> int:
    backend = runtime.search_backend(ctx)
    await session.execute(
        delete(DocumentChunk).where(
            DocumentChunk.document_id == document.id,
            DocumentChunk.project_id == project.id,
        )
    )
    await backend.delete_document(project.id, document.id)

    # The database's own clock may have whole seconds only, too coarse to tell whether a
    # knowledge gap was asked before or after these passages were written.
    written_at = utcnow()
    rows = [
        DocumentChunk(
            created_at=written_at,
            document_id=document.id,
            project_id=project.id,
            ordinal=ordinal,
            content=chunk,
            contextual_content=context,
            meta={"title": document.title, "url": document.url, **location},
        )
        for ordinal, (chunk, context, location) in enumerate(
            zip(chunks, contextual, locations, strict=True)
        )
    ]
    session.add_all(rows)
    await session.flush()

    await backend.upsert(
        [
            IndexedChunk(
                chunk_id=row.id,
                project_id=project.id,
                document_id=document.id,
                text=with_title(document.title, row.contextual_content or row.content),
                embedding=vector,
                trust_score=row.trust_score,
                metadata={"title": document.title, "url": document.url, "ordinal": row.ordinal},
            )
            for row, vector in zip(rows, vectors, strict=True)
        ]
    )
    return len(rows)


async def _embed(model: Any, texts: list[str]) -> list[list[float]]:
    vectors: list[list[float]] = []
    for start in range(0, len(texts), EMBED_BATCH_SIZE):
        batch = texts[start : start + EMBED_BATCH_SIZE]
        vectors.extend(await model.aembed_documents(batch))
    return vectors


async def ingest_source(ctx: dict[str, Any], source_id: str) -> dict[str, Any]:
    async with session_scope() as session:
        source_type = await session.scalar(
            select(IngestionSource.type).where(IngestionSource.id == source_id)
        )
    if source_type == "url_crawl":
        return await _ingest_crawl_source(ctx, source_id)

    async with session_scope() as session:
        source = await session.get(IngestionSource, source_id)
        if source is None:
            return {"status": "missing", "source_id": source_id}

        project = await session.get(Project, source.project_id)
        if project is None:
            return {"status": "missing", "source_id": source_id}

        failure: Exception | None = None
        document_ids: list[str] = []
        try:
            document_ids = await _expand_source(ctx, session, source, project)
        except Exception as exc:
            failure = exc
        source.status = "ready" if failure is None else "failed"
        source.last_error = _truncate(format_source_error(failure)) if failure else None
        source.last_run_at = utcnow()

    if failure is not None:
        await events.publish_source_failed(source_id)
        return {"status": "failed", "source_id": source_id, "error": str(failure)}

    for document_id in document_ids:
        await dispatch_document(document_id, ctx)

    return {"status": "ready", "source_id": source_id, "documents": len(document_ids)}


async def _expand_source(
    ctx: dict[str, Any],
    session: AsyncSession,
    source: IngestionSource,
    project: Project,
) -> list[str]:
    if source.type == "upload":
        result = await session.execute(
            select(Document.id).where(
                Document.project_id == project.id,
                Document.source_id == source.id,
            )
        )
        return list(result.scalars().all())

    if source.type == "sitemap":
        return await _expand_sitemap(ctx, session, source, project)

    if source.type in {"notion", "google_docs"}:
        return await _expand_connector(ctx, session, source, project)

    raise ValueError(f"unsupported source type: {source.type}")


async def _ingest_crawl_source(ctx: dict[str, Any], source_id: str) -> dict[str, Any]:
    async with session_scope() as session:
        source = await session.get(IngestionSource, source_id)
        if source is None or await session.get(Project, source.project_id) is None:
            return {"status": "missing", "source_id": source_id}
        config = source.config or {}
        project_id = source.project_id
        run_id = await crawl_progress.start(session, source_id)
    if run_id is None:
        return {"status": "skipped", "source_id": source_id}

    failed = 0
    page_error: str | None = None
    report_after = 0.0

    async def report(pages: int, errors: int, error: str | None) -> None:
        nonlocal failed, page_error, report_after
        failed, page_error = errors, _truncate(error) if error else None
        now = asyncio.get_running_loop().time()
        if now >= report_after:
            await crawl_progress.fetched(run_id, pages, failed, page_error)
            report_after = now + 0.5

    step = "fetch"

    async def enter(next_step: str) -> None:
        nonlocal step
        if step != next_step:
            await crawl_progress.set_step(run_id, next_step)
            step = next_step

    try:
        async with asyncio.timeout(status.JOB_TIMEOUT_SECONDS):
            url = config.get("url")
            if not url:
                raise CrawlFailure("Website crawl requires a URL.")
            # Existing sources may contain a numeric string accepted by older versions.
            configured_limit = config.get("max_pages", DEFAULT_MAX_PAGES)
            if isinstance(configured_limit, str):
                legacy_limit = configured_limit.strip().lstrip("0")
                if re.fullmatch(r"[0-9]{1,3}", legacy_limit):
                    configured_limit = int(legacy_limit)
            excluded: list[str] = []
            pages = await crawl_site(
                str(url),
                max_pages=crawl_page_limit(configured_limit),
                delay=float(config.get("delay", 0.5)),
                fetcher=runtime.page_fetcher(ctx),
                respect_robots=bool(config.get("respect_robots", True)),
                on_progress=report,
                on_step=enter,
                on_excluded=excluded.append,
            )
            await crawl_progress.fetched(run_id, len(pages), failed, page_error)
            await enter("parse")
            if not any(page.text.strip() for page in pages):
                raise CrawlFailure("The crawl found no readable pages.")

            await enter("store")
            async with session_scope() as session:
                if not await crawl_progress.lock_discovery(session, run_id):
                    return {"status": "missing", "source_id": source_id}
                document_ids = await _store_crawled_pages(
                    ctx, session, project_id, source_id, pages
                )
                await _remove_excluded_pages(ctx, session, project_id, source_id, excluded)
                await crawl_progress.start_indexing(session, source_id, run_id, document_ids)
    except asyncio.CancelledError:
        await crawl_progress.fail(run_id, "The crawl stopped before it could finish.")
        raise
    except Exception as exc:
        logger.info("Crawl %s failed at %s (%s)", source_id, step, type(exc).__name__)
        error = _truncate(
            format_source_error(exc)
            if step == "fetch" and not isinstance(exc, TimeoutError)
            else status.failure_message(step, exc)
        )
        await crawl_progress.fail(run_id, error)
        return {"status": "failed", "source_id": source_id, "error": error}

    try:
        for document_id in document_ids:
            try:
                await dispatch_document(document_id, ctx, crawl_run_id=run_id)
            except Exception as exc:
                logger.info(
                    "Crawl page %s could not be dispatched (%s)", document_id, type(exc).__name__
                )
                await _document_done(ctx, run_id, document_id, False, dispatch_failed=True)
    except asyncio.CancelledError:
        await crawl_progress.fail(run_id, "The crawl stopped before it could finish.")
        raise

    async with session_scope() as session:
        result = await session.scalar(
            select(IngestionSource.status).where(IngestionSource.id == source_id)
        )
    return {"status": result or "missing", "source_id": source_id, "documents": len(document_ids)}


async def _store_crawled_pages(
    ctx: dict[str, Any],
    session: AsyncSession,
    project_id: str,
    source_id: str,
    pages: list[FetchedPage],
) -> list[str]:
    store = runtime.storage(ctx)
    document_ids: list[str] = []
    for page in pages:
        if not page.text.strip():
            continue
        document = await _upsert_document(
            session, project_id, source_id, title=page.title, url=page.url
        )
        key = storage_key_for(project_id, document.id, "page.txt")
        await store.put(key, page.text.encode("utf-8"), "text/plain")
        document.storage_key = key
        document_ids.append(document.id)
    return document_ids


async def _remove_documents(
    ctx: dict[str, Any], session: AsyncSession, project_id: str, document_ids: list[str]
) -> None:
    """Delete documents with their chunks, tags, index entries and stored files."""
    if not document_ids:
        return
    backend = runtime.search_backend(ctx)
    store = runtime.storage(ctx)
    for document_id in document_ids:
        await backend.delete_document(project_id, document_id)
        await store.delete_prefix(document_prefix(project_id, document_id))
    # Bulk deletes skip ORM cascades, so remove the dependent rows by hand.
    await session.execute(delete(DocumentTag).where(DocumentTag.document_id.in_(document_ids)))
    await session.execute(delete(DocumentChunk).where(DocumentChunk.document_id.in_(document_ids)))
    await session.execute(delete(Document).where(Document.id.in_(document_ids)))


async def _remove_excluded_pages(
    ctx: dict[str, Any], session: AsyncSession, project_id: str, source_id: str, urls: list[str]
) -> None:
    """Drop pages whose link now leads off the site: that is known, even when a crawl is capped."""
    if not urls:
        return
    gone = (
        await session.scalars(
            select(Document.id).where(
                Document.project_id == project_id,
                Document.source_id == source_id,
                Document.url.in_(urls),
            )
        )
    ).all()
    await _remove_documents(ctx, session, project_id, list(gone))


async def _prune_missing_pages(
    ctx: dict[str, Any], project_id: str, source_id: str, run_id: str
) -> None:
    """Retire missing pages only after a complete discovery and successful indexing."""
    async with session_scope() as session:
        # Acquire the same lock as recovery before inspecting the run. A retry
        # replaces the progress row and receipts, invalidating this cleanup.
        current = await session.scalar(
            update(CrawlProgress)
            .where(
                CrawlProgress.source_id == source_id,
                CrawlProgress.run_id == run_id,
                CrawlProgress.phase == "finished",
                CrawlProgress.pages_failed == 0,
                CrawlProgress.page_error.is_(None),
                CrawlProgress.pages_fetched == CrawlProgress.documents_total,
                CrawlProgress.documents_total > 0,
                CrawlProgress.documents_indexed == CrawlProgress.documents_total,
                CrawlProgress.documents_failed == 0,
            )
            .values(phase=CrawlProgress.phase)
            .returning(CrawlProgress.documents_total)
        )
        if current is None:
            return
        kept = select(CrawlIndexJob.document_id).where(
            CrawlIndexJob.run_id == run_id,
            CrawlIndexJob.source_id == source_id,
            CrawlIndexJob.completed.is_(True),
        )
        ready = await session.scalar(
            select(func.count(Document.id)).where(
                Document.project_id == project_id,
                Document.source_id == source_id,
                Document.status == "ready",
                Document.id.in_(kept),
            )
        )
        if ready != current:
            return
        stale = (
            await session.scalars(
                select(Document.id).where(
                    Document.project_id == project_id,
                    Document.source_id == source_id,
                    Document.id.not_in(kept),
                )
            )
        ).all()
        if not stale:
            return
        await _remove_documents(ctx, session, project_id, list(stale))
    logger.info("Crawl %s removed %d pages no longer on the site", source_id, len(stale))


async def _expand_sitemap(
    ctx: dict[str, Any],
    session: AsyncSession,
    source: IngestionSource,
    project: Project,
) -> list[str]:
    config = source.config or {}
    url = config.get("url")
    if not url:
        raise ValueError("sitemap source requires a url in config")

    urls = await expand_sitemap(
        str(url),
        fetcher=runtime.page_fetcher(ctx),
        max_urls=int(config.get("max_pages", 25)),
    )

    document_ids: list[str] = []
    for page_url in urls:
        document = await _upsert_document(
            session, project.id, source.id, title=page_url, url=page_url
        )
        document_ids.append(document.id)
    return document_ids


async def _expand_connector(
    ctx: dict[str, Any],
    session: AsyncSession,
    source: IngestionSource,
    project: Project,
) -> list[str]:
    connector = build_connector(source.type, source.config or {}, runtime.connector_client(ctx))
    store = runtime.storage(ctx)

    document_ids: list[str] = []
    for entry in await connector.fetch():
        url = entry.url or f"{source.type}://{entry.external_id}"
        document = await _upsert_document(
            session, project.id, source.id, title=entry.title, url=url
        )
        key = storage_key_for(project.id, document.id, "content.txt")
        await store.put(key, entry.text.encode("utf-8"), "text/plain")
        document.storage_key = key
        document_ids.append(document.id)
    return document_ids


async def _upsert_document(
    session: AsyncSession,
    project_id: str,
    source_id: str,
    title: str,
    url: str,
) -> Document:
    result = await session.execute(
        select(Document).where(
            Document.project_id == project_id,
            Document.source_id == source_id,
            Document.url == url,
        )
    )
    document = result.scalars().first()
    if document is None:
        document = Document(
            project_id=project_id,
            source_id=source_id,
            title=title[:500],
            url=url,
            status="pending",
        )
        session.add(document)
        await session.flush()
        return document

    document.title = title[:500]
    return document


async def reindex_project(ctx: dict[str, Any], project_id: str) -> dict[str, Any]:
    async with session_scope() as session:
        project = await session.get(Project, project_id)
        if project is None:
            return {"status": "missing", "project_id": project_id}
        result = await session.execute(select(Document.id).where(Document.project_id == project_id))
        document_ids = list(result.scalars().all())

    reindexed = 0
    for document_id in document_ids:
        outcome = await ingest_document(ctx, document_id, force=True)
        if outcome.get("status") == "ready":
            reindexed += 1
    if reindexed:
        await _recheck_gaps(project_id)

    return {
        "status": "ready",
        "project_id": project_id,
        "documents": len(document_ids),
        "reindexed": reindexed,
    }


class _HttpxWebhookClient:
    async def post(self, url: str, content: bytes, headers: dict[str, str]) -> Any:
        # The target is checked at send time, because DNS can change after the endpoint
        # was saved, and the connection is pinned to the address that was checked.
        # Redirects are never followed.
        async with pinned_client(timeout=WEBHOOK_TIMEOUT_SECONDS) as client:
            return await client.post(url, content=content, headers=headers)


async def deliver_webhook(ctx: dict[str, Any], delivery_id: str) -> dict[str, Any]:
    # No session stays open while the receiver answers or between attempts: that can take most
    # of a minute, and the connection is needed to answer visitors.
    async with session_scope() as session:
        delivery = await session.get(WebhookDelivery, delivery_id)
        if delivery is None:
            return {"status": "missing", "delivery_id": delivery_id}
        endpoint = await session.get(WebhookEndpoint, delivery.endpoint_id)
        if endpoint is None:
            delivery.error = "endpoint no longer exists"
            return {"status": "failed", "delivery_id": delivery_id}

    body = canonical_payload(delivery.payload or {})
    headers = {
        "content-type": "application/json",
        "user-agent": WEBHOOK_USER_AGENT,
        EVENT_HEADER: delivery.event,
        DELIVERY_HEADER: delivery.id,
        SIGNATURE_HEADER: sign_payload(endpoint.secret, body),
    }
    client = runtime.webhook_client(ctx) or _HttpxWebhookClient()

    status_code: int | None = None
    attempt = 0
    while True:
        attempt += 1
        try:
            response = await client.post(endpoint.url, content=body, headers=headers)
            status_code = int(response.status_code)
            error = None if 200 <= status_code < 300 else f"http {status_code}"
        except Exception as exc:
            error = _truncate(f"{type(exc).__name__}: {exc}")

        async with session_scope() as session:
            await session.execute(
                update(WebhookDelivery)
                .where(WebhookDelivery.id == delivery_id)
                .values(attempts=attempt, status_code=status_code, error=error)
            )
        if error is None or attempt >= WEBHOOK_MAX_ATTEMPTS:
            return {
                "status": "failed" if error else "delivered",
                "delivery_id": delivery_id,
                "status_code": status_code,
                "attempts": attempt,
            }
        await asyncio.sleep(WEBHOOK_BACKOFF_SECONDS * 2 ** (attempt - 1))


async def _document_done(
    ctx: dict[str, Any],
    run_id: str,
    document_id: str,
    indexed: bool,
    *,
    dispatch_failed: bool = False,
) -> None:
    finished = await crawl_progress.document_done(
        run_id, document_id, indexed, dispatch_failed=dispatch_failed
    )
    if finished is not None:
        project_id, source_id = finished
        try:
            await _prune_missing_pages(ctx, project_id, source_id, run_id)
        except Exception:
            logger.warning("could not prune stale pages for %s", source_id, exc_info=True)
        try:
            await dispatch_starter_questions(project_id, source_id)
        except Exception:
            logger.warning("could not queue starter questions for %s", project_id, exc_info=True)
        await _recheck_gaps(project_id)


async def _recheck_gaps(project_id: str) -> None:
    """Indexing is done by now, so nothing that goes wrong here may count as its failure."""
    try:
        await dispatch_gap_recheck(project_id)
    except Exception:
        logger.warning("could not queue a gap recheck for %s", project_id, exc_info=True)


async def _recheck_gaps_after(document_id: str) -> None:
    """Once per batch: a sitemap or connector run indexes its documents one job at a time."""
    async with session_scope() as session:
        project_id = await session.scalar(
            select(Document.project_id).where(Document.id == document_id)
        )
        waiting = await session.scalar(
            select(Document.id)
            .where(
                Document.project_id == project_id,
                Document.status.in_(("pending", "processing")),
            )
            .limit(1)
        )
    if project_id is not None and waiting is None:
        await _recheck_gaps(project_id)


async def recheck_gaps(ctx: dict[str, Any], project_id: str, everything: bool = False) -> int:
    return await gaps.recheck(ctx, project_id, everything=everything)


async def dispatch_gap_recheck(project_id: str, *, everything: bool = False) -> None:
    if not await gaps.waiting(project_id, everything=everything):
        return
    if await enqueue("recheck_gaps", project_id, everything) is None:
        await recheck_gaps({}, project_id, everything)


async def generate_starters(ctx: dict[str, Any], project_id: str, source_id: str) -> None:
    await starters.generate_after_crawl(project_id, source_id)


async def dispatch_starter_questions(project_id: str, source_id: str) -> str | None:
    """Write starter questions from a finished crawl: on the queue, or right here without one."""
    job_id = await enqueue("generate_starters", project_id, source_id)
    if job_id is None:
        await starters.generate_after_crawl(project_id, source_id)
    return job_id


async def dispatch_document(
    document_id: str, ctx: dict[str, Any] | None = None, *, crawl_run_id: str | None = None
) -> str | None:
    args = (document_id,) if crawl_run_id is None else (document_id, False, crawl_run_id)
    job_id = await enqueue("ingest_document", *args)
    if job_id is None:
        await ingest_document(ctx or {}, document_id, crawl_run_id=crawl_run_id)
    return job_id


async def dispatch_source(source_id: str, ctx: dict[str, Any] | None = None) -> str | None:
    job_id = await enqueue("ingest_source", source_id)
    if job_id is None:
        await ingest_source(ctx or {}, source_id)
    return job_id


async def dispatch_reindex(project_id: str, ctx: dict[str, Any] | None = None) -> str | None:
    job_id = await enqueue("reindex_project", project_id)
    if job_id is None:
        await reindex_project(ctx or {}, project_id)
    return job_id


async def dispatch_webhook(delivery_id: str, ctx: dict[str, Any] | None = None) -> str | None:
    job_id = await enqueue("deliver_webhook", delivery_id)
    if job_id is None:
        await deliver_webhook(ctx or {}, delivery_id)
    return job_id
