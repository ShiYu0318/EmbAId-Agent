import asyncio
import logging
from datetime import UTC, datetime, timedelta

import httpx
from sqlalchemy import or_, select, update

from .. import events
from ..db.models import CrawlProgress, Document, IngestionSource
from ..db.session import session_scope
from ..providers.registry import ProviderNotConfiguredError
from .crawl_errors import GENERIC_FETCH_FAILURE_MESSAGE, CrawlFailure, FetchError
from .loaders import ScannedPdfError
from .ocr import OcrUnavailableError

logger = logging.getLogger(__name__)

JOB_TIMEOUT_SECONDS = 780
RECOVERY_GRACE_SECONDS = 60
RECOVERY_INTERVAL_SECONDS = 30
INTERRUPTED = "Ingestion was interrupted before it finished. Retry ingestion."
EXPIRED = "Ingestion timed out or the worker stopped responding. Retry ingestion."
EMPTY = "No readable text was found."
SCANNED = (
    "This PDF has no text layer. Set OCR_ENABLED=true with a vision-capable model, or with "
    "OCR_PROVIDER=local, to read it."
)
OCR_FAILED = (
    "OCR could not read the scanned pages. Check the ocr extra, that the OCR model accepts "
    "images, and OCR_MAX_PAGES."
)
OCR_EMPTY = (
    "OCR found no readable text on the scanned pages. Check the scan quality and the OCR model."
)
OCR_TIMEOUT = (
    "OCR timed out before every scanned page was read. Lower OCR_MAX_PAGES or split the PDF, "
    "then retry."
)
STORE_ERROR = "Could not save the indexed content. Check the database and vector store."


def deadline() -> datetime:
    return datetime.now(UTC) + timedelta(seconds=JOB_TIMEOUT_SECONDS + RECOVERY_GRACE_SECONDS)


def failure_message(step: str, exc: Exception) -> str:
    if isinstance(exc, CrawlFailure):
        return str(exc)
    if isinstance(exc, ScannedPdfError):
        return SCANNED
    if isinstance(exc, OcrUnavailableError):
        return OCR_FAILED
    if isinstance(exc, (TimeoutError, httpx.TimeoutException)):
        if step == "ocr":
            return OCR_TIMEOUT
        return "This ingestion step timed out. Check service connectivity and retry."
    if step == "embed":
        response = getattr(exc, "response", None)
        code = getattr(exc, "status_code", None) or getattr(response, "status_code", None)
        provider_code = getattr(exc, "code", None)
        if isinstance(exc, ProviderNotConfiguredError):
            return "The model provider is not configured. Check the provider settings and API key."
        if code in (401, 403) or provider_code == "invalid_api_key":
            return "The model provider denied access. Check the API key and its permissions."
        if code == 404 or provider_code == "model_not_found":
            return "The embedding model was not found. Check the model name and endpoint."
        if code == 429:
            return "The model provider rate limited this request. Check quota and retry."
        if isinstance(exc, (httpx.TransportError, ConnectionError)) or isinstance(
            exc.__cause__, httpx.TransportError
        ):
            return "Could not reach the model provider. Check the endpoint and network connection."
        return "The embedding request failed. Check the provider, model, and service logs."
    if step == "fetch":
        if isinstance(exc, FetchError):
            return GENERIC_FETCH_FAILURE_MESSAGE
        return "Could not read the source content. Check the URL or upload the file again."
    if step == "parse":
        return "Could not extract text. Check that the source is readable and the file is valid."
    return STORE_ERROR


async def recover_stale_jobs() -> None:
    from . import crawl_progress

    now = datetime.now(UTC)
    async with session_scope() as session:
        await session.execute(
            update(Document)
            .where(
                Document.status == "processing",
                or_(Document.ingestion_deadline.is_(None), Document.ingestion_deadline <= now),
            )
            .values(status="failed", error=EXPIRED, ingestion_deadline=None, ingestion_lease=None)
        )
        stale_sources = (
            IngestionSource.status == "processing",
            or_(
                IngestionSource.ingestion_deadline.is_(None),
                IngestionSource.ingestion_deadline <= now,
            ),
        )
        runs = (
            (
                await session.execute(
                    select(CrawlProgress.run_id)
                    .join(IngestionSource, CrawlProgress.source_id == IngestionSource.id)
                    .where(*stale_sources, CrawlProgress.phase != "finished")
                )
            )
            .scalars()
            .all()
        )
        expired = await session.scalars(
            update(IngestionSource)
            .where(
                *stale_sources,
                ~IngestionSource.id.in_(
                    select(CrawlProgress.source_id).where(CrawlProgress.phase != "finished")
                ),
            )
            .values(status="failed", last_error=EXPIRED, last_run_at=now, ingestion_deadline=None)
            .returning(IngestionSource.id)
            .execution_options(synchronize_session=False)
        )
        expired_ids = expired.all()
    for source_id in expired_ids:
        await events.publish_source_failed(source_id)
    for run_id in runs:
        await crawl_progress.fail(run_id, EXPIRED, expired_at=now)


async def recover_periodically() -> None:
    while True:
        try:
            await recover_stale_jobs()
        except Exception:
            logger.exception("Could not recover expired ingestion jobs")
        await asyncio.sleep(RECOVERY_INTERVAL_SECONDS)
