"""Read scheduled sources again when they are due (#273).

Runs inside the API process, with or without a worker. Several API processes may run it at once:
a source is claimed by an update that only one of them can win.
"""

import asyncio
import logging
from datetime import UTC, datetime, timedelta
from typing import Literal

from sqlalchemy import and_, func, or_, select, update

from ..db.models import IngestionSource
from ..db.session import session_scope
from . import crawl_progress, jobs

logger = logging.getLogger(__name__)

Schedule = Literal["daily", "weekly"]
INTERVALS: dict[str, timedelta] = {"daily": timedelta(days=1), "weekly": timedelta(weeks=1)}
CHECK_INTERVAL_SECONDS = 60
# Without a queue the crawls run in this process, so they take turns.
MAX_CONCURRENT = 2


async def claim_due_sources(now: datetime | None = None) -> list[str]:
    """Mark the sources whose interval has passed as pending, and return the ones we got.

    The interval counts from the last run whether it succeeded or not, so a site that is down
    is tried again at the next interval rather than every minute.
    """
    now = now or datetime.now(UTC)
    last_run = func.coalesce(IngestionSource.last_run_at, IngestionSource.created_at)
    due = and_(
        # A source still pending after a whole interval was claimed by a process that stopped.
        IngestionSource.status != "processing",
        or_(
            *(
                and_(IngestionSource.schedule == name, last_run <= now - interval)
                for name, interval in INTERVALS.items()
            )
        ),
    )
    claimed = []
    async with session_scope() as session:
        for source_id in (await session.scalars(select(IngestionSource.id).where(due))).all():
            won = await session.scalar(
                update(IngestionSource)
                .where(IngestionSource.id == source_id, due)
                .values(status="pending", last_error=None, ingestion_step=None, last_run_at=now)
                .returning(IngestionSource.id)
                .execution_options(synchronize_session=False)
            )
            if won is not None:
                await crawl_progress.reset(session, source_id)
                claimed.append(source_id)
    return claimed


async def run_due_sources(now: datetime | None = None) -> list[str]:
    slots = asyncio.Semaphore(MAX_CONCURRENT)

    async def run(source_id: str) -> None:
        async with slots:
            try:
                await jobs.dispatch_source(source_id)
            except Exception:
                logger.exception("Scheduled run of source %s failed", source_id)

    claimed = await claim_due_sources(now)
    await asyncio.gather(*(run(source_id) for source_id in claimed))
    return claimed


async def run_periodically() -> None:
    while True:
        await asyncio.sleep(CHECK_INTERVAL_SECONDS)
        try:
            await run_due_sources()
        except Exception:
            logger.exception("Could not check for scheduled sources")
