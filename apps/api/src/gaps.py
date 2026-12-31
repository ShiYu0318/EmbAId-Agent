"""Ask open knowledge gaps again once the content has changed.

A gap only says that the question could not be answered when it was asked. This finds the ones
the knowledge base answers by now, with the same retrieval and evidence gate a visitor's question
goes through. The gap stays on the list until the owner settles it.
"""

import logging
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import func, select, update

from .api.model_failures import is_provider_error
from .config import get_settings
from .db.models import DocumentChunk, FlaggedQuestion, Project
from .db.session import session_scope
from .ingestion import runtime
from .providers.registry import ProviderNotConfiguredError
from .rag import pipeline

logger = logging.getLogger(__name__)

UNSETTLED = ("open", "draft_ready")


async def waiting(project_id: str, *, everything: bool = False) -> list[str]:
    """Unsettled gaps to ask again, the most asked first.

    Only those not asked since passages were last written, unless ``everything``: indexing a
    page again writes new passages only when its text changed.
    """
    limit = get_settings().gap_recheck_limit
    async with session_scope() as session:
        clauses = [
            FlaggedQuestion.project_id == project_id,
            FlaggedQuestion.status.in_(UNSETTLED),
        ]
        if not everything:
            newest = await session.scalar(
                select(func.max(DocumentChunk.created_at)).where(
                    DocumentChunk.project_id == project_id
                )
            )
            if newest is None:
                return []
            clauses.append(
                func.coalesce(FlaggedQuestion.checked_at, FlaggedQuestion.created_at) <= newest
            )
        found = await session.scalars(
            select(FlaggedQuestion.id)
            .where(*clauses)
            .order_by(FlaggedQuestion.occurrence_count.desc(), FlaggedQuestion.id)
            .limit(limit)
        )
        return list(found.all())


async def recheck(ctx: dict[str, Any], project_id: str, *, everything: bool = False) -> int:
    """How many questions the knowledge base answers now."""
    gap_ids = await waiting(project_id, everything=everything)
    if not gap_ids:
        return 0
    async with session_scope() as session:
        project = await session.get(Project, project_id)
    if project is None:
        return 0
    chat_model = runtime.chat_model(ctx, project)
    if chat_model is None:
        return 0
    try:
        embeddings = runtime.embeddings(ctx, project)
    except ProviderNotConfiguredError:
        return 0
    rag = pipeline.RagRuntime(
        search=runtime.search_backend(ctx), embeddings=embeddings, chat_model=chat_model
    )

    answerable = 0
    for gap_id in gap_ids:
        async with session_scope() as session:
            gap = await session.get(FlaggedQuestion, gap_id)
        if gap is None or gap.status not in UNSETTLED:
            continue
        # Claimed before asking, so that two checks at once do not ask the same question twice.
        now = datetime.now(UTC)
        if not await _claim(gap, now):
            continue
        try:
            async with session_scope() as session:
                prepared = await pipeline.prepare(
                    session, project, rag, gap.question_text, record_gap=False
                )
        except Exception as exc:
            await _release(gap, now)
            if is_provider_error(exc):
                # Its message can quote the question, so only the type is logged.
                logger.warning("gap recheck stopped for %s: %s", project_id, type(exc).__name__)
                return answerable
            raise
        answered = prepared.trace.answered
        answerable += answered
        async with session_scope() as session:
            await session.execute(
                update(FlaggedQuestion)
                # Not if a visitor was declined meanwhile, which is the newer finding.
                .where(
                    FlaggedQuestion.id == gap_id,
                    FlaggedQuestion.occurrence_count == gap.occurrence_count,
                )
                .values(
                    answerable_at=(gap.answerable_at or now) if answered else None,
                    updated_at=FlaggedQuestion.updated_at,
                )
            )
    return answerable


async def _claim(gap: FlaggedQuestion, now: datetime) -> bool:
    before = FlaggedQuestion.checked_at
    async with session_scope() as session:
        claimed = await session.scalar(
            update(FlaggedQuestion)
            .where(
                FlaggedQuestion.id == gap.id,
                before.is_(None) if gap.checked_at is None else before == gap.checked_at,
            )
            .values(checked_at=now, updated_at=FlaggedQuestion.updated_at)
            .returning(FlaggedQuestion.id)
        )
    return claimed is not None


async def _release(gap: FlaggedQuestion, claimed_at: datetime) -> None:
    async with session_scope() as session:
        await session.execute(
            update(FlaggedQuestion)
            .where(FlaggedQuestion.id == gap.id, FlaggedQuestion.checked_at == claimed_at)
            .values(checked_at=gap.checked_at, updated_at=FlaggedQuestion.updated_at)
        )
