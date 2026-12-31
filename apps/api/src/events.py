"""Tell a project's webhook endpoints what happened.

Publish an event after committing what it is about: a receiver may ask the API for it at once,
and a worker cannot find a delivery that is not committed yet.
"""

import asyncio
import logging
from collections import deque
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from .db.models import IngestionSource, WebhookDelivery, WebhookEndpoint
from .db.session import session_scope

logger = logging.getLogger(__name__)

SUPPORTED_EVENTS: tuple[str, ...] = (
    "document.indexed",
    "source.failed",
    "conversation.started",
    "knowledge_gap.created",
    "contact_request.created",
    "usage.limit_reached",
)

TEST_EVENT = "webhook.test"

# Without a queue the deliveries run in this process, and a crawl may index hundreds of pages.
MAX_CONCURRENT = 4
FINISH_TIMEOUT_SECONDS = 5

_waiting: deque[str] = deque()
_senders: set[asyncio.Task[None]] = set()


async def create_delivery(
    session: AsyncSession,
    endpoint: WebhookEndpoint,
    event: str,
    payload: dict[str, Any],
) -> WebhookDelivery:
    delivery = WebhookDelivery(endpoint_id=endpoint.id, event=event, payload=payload)
    session.add(delivery)
    await session.flush()
    return delivery


async def publish(project_id: str, event: str, payload: dict[str, Any]) -> None:
    """Record a delivery for every subscribed endpoint and send them in the background.

    The caller waits for neither the queue nor the receiver, and never fails because of them.
    """
    try:
        async with session_scope() as session:
            endpoints = await session.scalars(
                select(WebhookEndpoint).where(
                    WebhookEndpoint.project_id == project_id,
                    WebhookEndpoint.active.is_(True),
                )
            )
            deliveries = [
                await create_delivery(session, endpoint, event, payload)
                for endpoint in endpoints.all()
                if event in endpoint.subscribed_events
            ]
    except Exception:
        logger.exception("could not record %s for project %s", event, project_id)
        return

    _waiting.extend(delivery.id for delivery in deliveries)
    for _ in range(min(len(_waiting), MAX_CONCURRENT - len(_senders))):
        sender = asyncio.create_task(_send_waiting())
        _senders.add(sender)
        sender.add_done_callback(_senders.discard)


async def publish_source_failed(source_id: str) -> None:
    try:
        async with session_scope() as session:
            source = await session.get(IngestionSource, source_id)
    except Exception:
        logger.exception("could not read source %s to report its failure", source_id)
        return
    if source is None:
        return
    await publish(
        source.project_id,
        "source.failed",
        {
            "project_id": source.project_id,
            "source_id": source.id,
            "type": source.type,
            "url": (source.config or {}).get("url"),
            "error": source.last_error,
        },
    )


async def _send_waiting() -> None:
    from .ingestion.jobs import dispatch_webhook

    while _waiting:
        delivery_id = _waiting.popleft()
        try:
            await dispatch_webhook(delivery_id)
        except Exception:
            logger.exception("could not send webhook delivery %s", delivery_id)


async def finish(timeout: float = FINISH_TIMEOUT_SECONDS) -> None:
    """Give the deliveries under way a moment to end, then stop them, before the database closes."""
    senders = list(_senders)
    if senders:
        _, late = await asyncio.wait(senders, timeout=timeout)
        for task in late:
            task.cancel()
        await asyncio.gather(*late, return_exceptions=True)
    if _waiting:
        logger.warning("%d webhook deliveries were not sent before shutdown", len(_waiting))
        _waiting.clear()
