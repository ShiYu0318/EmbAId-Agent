"""Ask a project's saved questions again and compare the outcome with what the owner expects.

A run goes through the same pipeline as a visitor's question, but leaves no conversation and no
knowledge gap behind. It checks two things that need no judgement: whether the question was
answered or declined, and whether the expected document is among the sources.
"""

import logging
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import func, select, update

from .api.model_failures import EmptyAnswer, classify_model_failure, is_provider_error
from .config import get_settings
from .db.models import Document, Project, QualityCase, QualityResult, QualityRun
from .db.session import session_scope
from .ingestion import runtime
from .providers.registry import ProviderNotConfiguredError
from .rag import pipeline
from .rag.markers import CitationMarkers
from .rag.options import OptionsFilter
from .rag.support import SourceCheck
from .rag.timing import elapsed_ms
from .rag.validity import usable

logger = logging.getLogger(__name__)

MAX_CASES = 50
KEPT_RUNS = 20
RUN_TIMEOUT_SECONDS = 3600
# A run that has finished no question for this long lost its process.
STALE_AFTER = timedelta(minutes=15)
# The provider is down or misconfigured: the remaining questions would fail the same way.
MAX_FAILURES_IN_A_ROW = 3

ACTIVE = ("queued", "running")


@dataclass(slots=True)
class Outcome:
    answered: bool = False
    text: str = ""
    confidence: float | None = None
    sources: list[dict[str, Any]] = field(default_factory=list)
    # The code of a model failure; nothing can be said about the answer then.
    failure: str | None = None


def verdict(case: QualityCase, outcome: Outcome) -> str | None:
    """Why the outcome is not the expected one, or None when it is."""
    if outcome.failure:
        return outcome.failure
    if case.expected == "refuse":
        return "answered" if outcome.answered else None
    if not outcome.answered:
        return "refused"
    if case.document_title and case.document_id is None:
        return "source_missing"
    if case.document_id and case.document_id not in {
        source["document_id"] for source in outcome.sources
    }:
        return "wrong_source"
    return None


async def ask(project: Project, rag: pipeline.RagRuntime, question: str) -> Outcome:
    """The answer a visitor would get as the first message of a conversation."""
    try:
        async with session_scope() as session:
            prepared = await pipeline.prepare(session, project, rag, question, record_gap=False)
    except Exception as exc:
        if not is_provider_error(exc):
            raise
        return Outcome(failure=classify_model_failure(exc).code)

    inline = get_settings().inline_citations_enabled
    choices = OptionsFilter()
    markers = CitationMarkers(
        len(prepared.citations),
        inline=inline,
        check=SourceCheck([chunk.content for chunk in prepared.chunks]),
    )
    parts: list[str] = []
    try:
        async for token in pipeline.stream_answer(rag, prepared):
            parts.append(markers.feed(choices.feed(token)))
        tail, options = choices.finish()
        parts.append(markers.feed(tail) + markers.finish())
        if not "".join(parts).strip() and not options:
            raise EmptyAnswer
    except Exception as exc:
        return Outcome(failure=classify_model_failure(exc).code)

    # The same sources the visitor is shown: the cited ones, or all when none was cited.
    citations = prepared.citations
    if markers.cited and inline:
        citations = [prepared.citations[position] for position in markers.cited]
    titles = {citation.document_id: citation.title for citation in citations}
    return Outcome(
        answered=prepared.trace.answered,
        text="".join(parts).strip(),
        confidence=prepared.confidence,
        sources=[{"document_id": key, "title": title} for key, title in titles.items()],
    )


async def snapshot(project: Project) -> dict[str, Any]:
    """What a run's answers depended on, so two runs can be told apart later."""
    params = pipeline.retrieval_params(project)
    async with session_scope() as session:
        documents = await session.scalar(
            select(func.count(Document.id)).where(
                Document.project_id == project.id, usable()
            )
        )
    return {
        "chat_model": f"{project.chat_provider}/{project.chat_model}",
        "embedding_model": f"{project.embedding_provider}/{project.embedding_model}",
        "confidence_threshold": project.confidence_threshold,
        "candidates": params.candidates,
        "top_k": params.top_k,
        "system_prompt": project.system_prompt or "",
        "documents": documents or 0,
    }


async def close_interrupted(project_id: str) -> None:
    """Mark runs whose process is gone as failed, so that they stop blocking a new one."""
    async with session_scope() as session:
        await session.execute(
            update(QualityRun)
            .where(
                QualityRun.project_id == project_id,
                QualityRun.status.in_(ACTIVE),
                QualityRun.updated_at < datetime.now(UTC) - STALE_AFTER,
            )
            .values(status="failed", error="interrupted")
        )


async def _finish(run_id: str, status: str, error: str | None = None) -> None:
    async with session_scope() as session:
        run = await session.get(QualityRun, run_id)
        if run is not None:
            run.status = status
            run.error = error


async def run_quality(ctx: dict[str, Any], run_id: str) -> None:
    async with session_scope() as session:
        run = await session.get(QualityRun, run_id)
        # A queue may deliver a job twice; the second must not ask everything again.
        if run is None or run.status != "queued":
            return
        run.status = "running"
        project = await session.get(Project, run.project_id)
        cases = (
            await session.scalars(
                select(QualityCase)
                .where(QualityCase.project_id == run.project_id)
                .order_by(QualityCase.created_at, QualityCase.id)
            )
        ).all()
        run.total = len(cases)
    if project is None:
        return

    try:
        error = await _ask_all(ctx, project, run_id, list(cases))
    except Exception:
        logger.exception("quality run %s failed", run_id)
        error = "internal"
    await _finish(run_id, "failed" if error else "done", error)


async def _ask_all(
    ctx: dict[str, Any], project: Project, run_id: str, cases: list[QualityCase]
) -> str | None:
    """Store a result per case; the code of the failure that stopped the run, if one did."""
    chat_model = runtime.chat_model(ctx, project)
    if chat_model is None:
        return "provider_not_configured"
    try:
        embeddings = runtime.embeddings(ctx, project)
    except ProviderNotConfiguredError:
        return "provider_not_configured"
    rag = pipeline.RagRuntime(
        search=runtime.search_backend(ctx), embeddings=embeddings, chat_model=chat_model
    )

    failures = 0
    for ordinal, case in enumerate(cases):
        started = time.perf_counter()
        outcome = await ask(project, rag, case.question)
        reason = verdict(case, outcome)
        async with session_scope() as session:
            run = await session.get(QualityRun, run_id, with_for_update=True)
            if run is None or run.status != "running":
                return None  # deleted with its project, or already closed as interrupted
            # A case deleted meanwhile keeps its result, without the link.
            present = await session.get(QualityCase, case.id)
            session.add(
                QualityResult(
                    run_id=run_id,
                    case_id=case.id if present is not None else None,
                    ordinal=ordinal,
                    question=case.question,
                    expected=case.expected,
                    expected_title=case.document_title,
                    passed=reason is None,
                    reason=reason,
                    answer=outcome.text,
                    confidence=outcome.confidence,
                    sources={"items": outcome.sources},
                    duration_ms=elapsed_ms(started),
                )
            )
            run.passed += reason is None
            run.updated_at = datetime.now(UTC)
        failures = failures + 1 if outcome.failure else 0
        if outcome.failure and failures == MAX_FAILURES_IN_A_ROW:
            return outcome.failure
    return None


async def dispatch_run(run_id: str) -> None:
    from .tasks.queue import enqueue

    if await enqueue("run_quality", run_id) is None:
        await run_quality({}, run_id)
