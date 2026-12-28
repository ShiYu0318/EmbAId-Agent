"""Delete visitors' conversations: on request, and once they are older than the owner keeps them."""

import asyncio
import logging
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from .db.models import Conversation, Message, Project, WebhookDelivery, WebhookEndpoint
from .db.session import session_scope

logger = logging.getLogger(__name__)

CHECK_INTERVAL_SECONDS = 3600
# Small transactions, so answers being written never wait long for the database.
BATCH = 200


async def delete_conversations(session: AsyncSession, project_id: str, ids: Sequence[str]) -> None:
    """Delete them with everything that quotes them.

    Messages and contact requests go with the conversation. Webhook deliveries can repeat a
    visitor's question and do not refer to the conversation by key.
    """
    if not ids:
        return
    endpoints = select(WebhookEndpoint.id).where(WebhookEndpoint.project_id == project_id)
    await session.execute(
        delete(WebhookDelivery)
        .where(
            WebhookDelivery.endpoint_id.in_(endpoints),
            WebhookDelivery.payload["conversation_id"].as_string().in_(ids),
        )
        .execution_options(synchronize_session=False)
    )
    await session.execute(
        delete(Conversation)
        .where(Conversation.project_id == project_id, Conversation.id.in_(ids))
        .execution_options(synchronize_session=False)
    )


async def delete_visitor(project_id: str, visitor_id: str) -> int:
    """Delete every conversation of one visitor and return how many there were."""
    deleted = 0
    while True:
        async with session_scope() as session:
            ids = (
                await session.scalars(
                    select(Conversation.id)
                    .where(
                        Conversation.project_id == project_id,
                        Conversation.visitor_id == visitor_id,
                    )
                    .limit(BATCH)
                )
            ).all()
            await delete_conversations(session, project_id, ids)
        deleted += len(ids)
        if len(ids) < BATCH:
            return deleted


async def _expired(session: AsyncSession, project_id: str, before: datetime) -> Sequence[str]:
    # Conversations from before last_message_at was kept up to date are judged by their messages.
    recent = (
        select(Message.id)
        .where(Message.conversation_id == Conversation.id, Message.created_at >= before)
        .exists()
    )
    found = await session.scalars(
        select(Conversation.id)
        .where(
            Conversation.project_id == project_id,
            Conversation.last_message_at < before,
            ~recent,
        )
        .limit(BATCH)
    )
    return found.all()


async def delete_expired(now: datetime | None = None) -> int:
    now = now or datetime.now(UTC)
    async with session_scope() as session:
        projects = (
            await session.execute(
                select(Project.id, Project.conversation_retention_days).where(
                    Project.conversation_retention_days.is_not(None)
                )
            )
        ).all()
    deleted = 0
    for project_id, days in projects:
        while True:
            async with session_scope() as session:
                # Read again: the owner may have changed it since.
                kept = await session.scalar(
                    select(Project.conversation_retention_days).where(Project.id == project_id)
                )
                if kept != days:
                    break
                ids = await _expired(session, project_id, now - timedelta(days=days))
                await delete_conversations(session, project_id, ids)
            deleted += len(ids)
            if len(ids) < BATCH:
                break
    return deleted


async def run_periodically() -> None:
    while True:
        await asyncio.sleep(CHECK_INTERVAL_SECONDS)
        try:
            deleted = await delete_expired()
            if deleted:
                logger.info("Deleted %d conversations past their retention period", deleted)
        except Exception:
            logger.exception("Could not delete expired conversations")
