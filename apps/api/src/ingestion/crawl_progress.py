from datetime import UTC, datetime
from uuid import uuid4

from sqlalchemy import delete, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from .. import events
from ..db.models import CrawlIndexJob, CrawlProgress, Document, IngestionSource
from ..db.session import session_scope
from . import status
from .crawl_errors import INTERNAL_ERROR_MESSAGE


async def reset(session: AsyncSession, source_id: str) -> None:
    await session.execute(delete(CrawlIndexJob).where(CrawlIndexJob.source_id == source_id))
    await session.execute(delete(CrawlProgress).where(CrawlProgress.source_id == source_id))


async def start(session: AsyncSession, source_id: str) -> str | None:
    claimed = await session.execute(
        update(IngestionSource)
        .where(IngestionSource.id == source_id, IngestionSource.status == "pending")
        .values(
            status="processing",
            last_error=None,
            ingestion_step="fetch",
            ingestion_deadline=status.deadline(),
        )
        .returning(IngestionSource.id)
    )
    if claimed.scalar_one_or_none() is None:
        return None
    await reset(session, source_id)
    run_id = str(uuid4())
    session.add(CrawlProgress(source_id=source_id, run_id=run_id))
    return run_id


async def set_step(run_id: str, step: str) -> None:
    async with session_scope() as session:
        await session.execute(
            update(IngestionSource)
            .where(
                IngestionSource.status == "processing",
                IngestionSource.id
                == select(CrawlProgress.source_id)
                .where(CrawlProgress.run_id == run_id, CrawlProgress.phase == "crawling")
                .scalar_subquery(),
            )
            .values(ingestion_step=step)
        )


async def fetched(run_id: str, pages: int, failed: int, page_error: str | None) -> None:
    async with session_scope() as session:
        await session.execute(
            update(CrawlProgress)
            .where(CrawlProgress.run_id == run_id, CrawlProgress.phase == "crawling")
            .values(pages_fetched=pages, pages_failed=failed, page_error=page_error)
        )


async def lock_discovery(session: AsyncSession, run_id: str) -> bool:
    # The discovery transaction and recovery both acquire the progress row first.
    active = await session.scalar(
        update(CrawlProgress)
        .where(CrawlProgress.run_id == run_id, CrawlProgress.phase == "crawling")
        .values(phase=CrawlProgress.phase)
        .returning(CrawlProgress.run_id)
    )
    return active is not None


async def start_indexing(
    session: AsyncSession,
    source_id: str,
    run_id: str,
    document_ids: list[str],
) -> None:
    await session.execute(
        update(CrawlProgress)
        .where(CrawlProgress.run_id == run_id)
        .values(phase="indexing", documents_total=len(document_ids))
    )
    await session.execute(
        update(IngestionSource)
        .where(IngestionSource.id == source_id)
        .values(ingestion_step=None, ingestion_deadline=status.deadline())
    )
    session.add_all(
        CrawlIndexJob(source_id=source_id, run_id=run_id, document_id=document_id)
        for document_id in document_ids
    )


async def fail(
    run_id: str,
    error: str,
    *,
    expired_at: datetime | None = None,
) -> None:
    async with session_scope() as session:
        # Lock the progress row before checking the lease, in the same order as completion.
        source_id = await session.scalar(
            update(CrawlProgress)
            .where(CrawlProgress.run_id == run_id, CrawlProgress.phase != "finished")
            .values(phase=CrawlProgress.phase)
            .returning(CrawlProgress.source_id)
        )
        if source_id is None:
            return
        source = update(IngestionSource).where(
            IngestionSource.id == source_id, IngestionSource.status == "processing"
        )
        if expired_at is not None:
            source = source.where(
                or_(
                    IngestionSource.ingestion_deadline.is_(None),
                    IngestionSource.ingestion_deadline <= expired_at,
                )
            )
        failed = await session.scalar(
            source.values(
                status="failed",
                last_error=error,
                last_run_at=datetime.now(UTC),
                ingestion_deadline=None,
            ).returning(IngestionSource.id)
        )
        if failed is not None:
            await session.execute(
                update(CrawlProgress).where(CrawlProgress.run_id == run_id).values(phase="finished")
            )
            await session.execute(
                update(Document)
                .where(
                    Document.status == "pending",
                    Document.id.in_(
                        select(CrawlIndexJob.document_id).where(CrawlIndexJob.run_id == run_id)
                    ),
                )
                .values(status="failed", error=error)
            )
    if failed is not None:
        await events.publish_source_failed(source_id)


async def document_pending(run_id: str, document_id: str) -> bool:
    async with session_scope() as session:
        receipt = await session.get(CrawlIndexJob, (run_id, document_id))
        if receipt is None or receipt.completed:
            return False
        progress = await session.get(CrawlProgress, receipt.source_id)
        return progress is not None and progress.run_id == run_id and progress.phase == "indexing"


async def document_done(
    run_id: str,
    document_id: str,
    indexed: bool,
    *,
    dispatch_failed: bool = False,
) -> tuple[str, str] | None:
    """Record one crawled page as indexed or failed.

    Returns (project_id, source_id) when this page finished the crawl with at least one page
    indexed, so the caller can start the work that follows a successful crawl.
    """
    finished = await _record_document(run_id, document_id, indexed, dispatch_failed)
    if finished is None:
        return None
    project_id, source_id, succeeded = finished
    if not succeeded:
        await events.publish_source_failed(source_id)
        return None
    return project_id, source_id


async def _record_document(
    run_id: str, document_id: str, indexed: bool, dispatch_failed: bool
) -> tuple[str, str, bool] | None:
    """(project_id, source_id, succeeded) once the last page of the crawl is recorded."""
    async with session_scope() as session:
        claimed = await session.execute(
            update(CrawlIndexJob)
            .where(
                CrawlIndexJob.run_id == run_id,
                CrawlIndexJob.document_id == document_id,
                CrawlIndexJob.completed.is_(False),
            )
            .values(completed=True)
            .returning(CrawlIndexJob.source_id)
        )
        source_id = claimed.scalar_one_or_none()
        if source_id is None:
            return None

        field = CrawlProgress.documents_indexed if indexed else CrawlProgress.documents_failed
        incremented = await session.execute(
            update(CrawlProgress)
            .where(CrawlProgress.run_id == run_id, CrawlProgress.phase == "indexing")
            .values({field: field + 1})
            .returning(
                CrawlProgress.documents_total,
                CrawlProgress.documents_indexed,
                CrawlProgress.documents_failed,
            )
        )
        counts = incremented.one_or_none()
        if counts is None:
            return None
        if not indexed:
            error = (
                "Could not queue this page for indexing. Check the job queue and retry."
                if dispatch_failed
                else INTERNAL_ERROR_MESSAGE
            )
            await session.execute(
                update(Document)
                .where(Document.id == document_id, Document.status == "pending")
                .values(status="failed", error=error)
            )
        total, indexed_count, failed_count = counts
        if indexed_count + failed_count < total:
            await session.execute(
                update(IngestionSource)
                .where(IngestionSource.id == source_id)
                .values(ingestion_deadline=status.deadline())
            )
            return None

        failure = None
        if not indexed_count:
            failure = (
                await session.execute(
                    select(Document.ingestion_step, Document.error)
                    .join(CrawlIndexJob, CrawlIndexJob.document_id == Document.id)
                    .where(CrawlIndexJob.run_id == run_id, Document.status == "failed")
                    .order_by(Document.id)
                    .limit(1)
                )
            ).one_or_none()

        await session.execute(
            update(CrawlProgress).where(CrawlProgress.run_id == run_id).values(phase="finished")
        )
        await session.execute(
            update(IngestionSource)
            .where(IngestionSource.id == source_id)
            .values(
                status="ready" if indexed_count else "failed",
                last_error=None
                if indexed_count
                else ((failure.error if failure else None) or INTERNAL_ERROR_MESSAGE),
                ingestion_step=failure.ingestion_step if failure else None,
                ingestion_deadline=None,
                last_run_at=datetime.now(UTC),
            )
        )
        project_id = await session.scalar(
            select(IngestionSource.project_id).where(IngestionSource.id == source_id)
        )
        return (project_id, source_id, indexed_count > 0) if project_id else None
