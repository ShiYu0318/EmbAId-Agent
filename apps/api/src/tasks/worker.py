from typing import Any

from arq import cron, func

from .. import events
from ..db.session import dispose_engine, migrate
from ..ingestion.status import recover_stale_jobs
from ..search.factory import close_search_backend, prepare_search_backend
from .queue import redis_settings


async def startup(ctx: dict[str, Any]) -> None:
    await migrate()
    await prepare_search_backend()


async def shutdown(ctx: dict[str, Any]) -> None:
    await events.finish()
    await close_search_backend()
    await dispose_engine()


def _job_functions() -> list[Any]:
    from .. import quality
    from ..ingestion import jobs

    return [
        jobs.ingest_source,
        jobs.ingest_document,
        jobs.reindex_project,
        jobs.deliver_webhook,
        jobs.generate_starters,
        jobs.recheck_gaps,
        func(quality.run_quality, name="run_quality", timeout=quality.RUN_TIMEOUT_SECONDS),
    ]


async def recover_ingestion(ctx: dict[str, Any]) -> None:
    await recover_stale_jobs()


class WorkerSettings:
    functions = _job_functions()
    cron_jobs = [cron(recover_ingestion, second={0, 30}, run_at_startup=True)]
    on_startup = startup
    on_shutdown = shutdown
    redis_settings = redis_settings()
    max_jobs = 4
    job_timeout = 900
