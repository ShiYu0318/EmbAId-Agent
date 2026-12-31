import asyncio
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Collection, Sequence
from dataclasses import dataclass, field, replace
from typing import Any, cast

from langchain_core.embeddings import Embeddings
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import BaseMessage
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..config import get_settings
from ..db.models import Document, FlaggedQuestion, Project
from ..search.base import SearchBackend
from .evidence import passages_answer
from .grounding import grounded_query, site_name_from_titles
from .injection import overrides_instructions
from .overview import ask_which_document, overview_passages
from .prompt import (
    build_citations,
    build_direct_messages,
    build_messages,
    resolve_reply_locale,
)
from .repeats import drop_repeats
from .rerank import drop_weak_passages, rerank
from .retriever import FusedHit, Retriever
from .rewrite import reformulate_query, rewrite_query
from .router import RouteDecision, route_by_model, route_by_rules
from .text import message_text, normalize
from .timing import elapsed_ms
from .types import ChatTurn, Citation, RetrievalTrace, RetrievedChunk
from .usage import TokenUsage, UsageCountingModel
from .validity import unusable_documents

MAX_NORMALIZED_CHARS = 500
# Hard ceiling on retrieval rounds per question, whatever MAX_RETRIEVAL_ROUNDS says.
MAX_RETRIEVAL_ROUNDS_CAP = 3
_ROUND_TIMINGS = ("embed", "search", "fuse", "load", "rerank")
# In a retry round a passage may count with its score against the reformulated query, but
# only while it still scores at least this fraction of the threshold against the visitor's
# question. That rescues badly worded questions without letting a drifting query pass
# unrelated passages through the gate.
QUESTION_RELEVANCE_FLOOR = 0.5

# Reports a pipeline stage as it starts, so clients can show what the assistant is doing.
StageCallback = Callable[[str, dict[str, object]], Awaitable[None]]

REFUSALS = {
    "zh": (
        "抱歉，目前的知識庫裡沒有足夠的資料可以回答這個問題，我不想給你不確定的答案。"
        "我已經把這個問題記下來，網站管理員補上資料後就能回答。"
    ),
    "en": (
        "I could not find enough information in the knowledge base to answer that "
        "confidently, so I would rather not guess. I have noted the question so the "
        "site team can add the missing information."
    ),
    "ja": (
        "申し訳ありませんが、現在のナレッジベースにはこの質問に答えるための十分な情報がありません。"
        "この質問は記録しましたので、サイト管理者が情報を追加すればお答えできるようになります。"
    ),
}

# For questions deliberately not logged as gaps, so promise no follow-up.
OFF_SCOPE_REFUSALS = {
    "zh": "抱歉，這個問題我沒辦法回答。我只根據這個網站的資料回答相關問題。",
    "en": "Sorry, I can't help with that. I only answer questions using this site's content.",
    "ja": (
        "申し訳ありませんが、その質問にはお答えできません。"
        "このサイトの情報に基づく質問のみお答えします。"
    ),
}


@dataclass(frozen=True, slots=True)
class RetrievalParams:
    candidates: int
    top_k: int
    rerank_min_score: float


def retrieval_params(project: Project) -> RetrievalParams:
    """The project's retrieval overrides, each falling back to the server setting."""
    settings = get_settings()

    def pick(value: Any, default: Any) -> Any:
        return default if value is None else value

    return RetrievalParams(
        candidates=pick(project.retrieval_candidates, settings.retrieval_candidates),
        top_k=pick(project.retrieval_top_k, settings.retrieval_top_k),
        rerank_min_score=pick(project.rerank_min_score, settings.rerank_min_score),
    )


def refusal_text(locale: str, *, logged: bool = True) -> str:
    """The refusal copy; only a logged question may promise that someone follows up."""
    texts = REFUSALS if logged else OFF_SCOPE_REFUSALS
    language = locale.split("-")[0].lower()
    return texts.get(language, texts["zh"])


@dataclass(slots=True)
class RagRuntime:
    search: SearchBackend
    embeddings: Embeddings
    chat_model: BaseChatModel


@dataclass(slots=True)
class PreparedAnswer:
    trace: RetrievalTrace
    locale: str
    chunks: list[RetrievedChunk] = field(default_factory=list)
    # One per passage the model was given, in the order of their S ids.
    citations: list[Citation] = field(default_factory=list)
    messages: list[BaseMessage] | None = None
    answer: str | None = None
    # None when no retrieval ran (small talk, or a request to summarise one document), when it
    # found nothing, or when the chat model rather than a reranker judged the evidence
    confidence: float | None = 0.0
    # Token usage the chat model reported for this reply: the helper calls made while
    # preparing it (routing check, query rewrite, reformulated searches), which a refusal
    # may also have made, plus the streamed answer. Zero when no model call was made or the
    # provider reported none.
    prompt_tokens: int = 0
    completion_tokens: int = 0

    # Set when this question opened a knowledge gap, and not when it was counted on an open one.
    new_gap: FlaggedQuestion | None = None

    @property
    def needs_model(self) -> bool:
        return self.messages is not None


# Enough titles to see the suffix they share without reading a large site's whole list.
SITE_NAME_SAMPLE = 200


async def site_name(session: AsyncSession, project: Project) -> str | None:
    titles = await session.scalars(
        select(Document.title).where(Document.project_id == project.id).limit(SITE_NAME_SAMPLE)
    )
    return site_name_from_titles(titles)


async def flag_question(session: AsyncSession, project: Project, question: str) -> FlaggedQuestion:
    normalized = normalize(question)[:MAX_NORMALIZED_CHARS]
    result = await session.execute(
        select(FlaggedQuestion).where(
            FlaggedQuestion.project_id == project.id,
            FlaggedQuestion.normalized_text == normalized,
        )
    )
    existing = result.scalars().first()
    if existing is not None:
        existing.occurrence_count += 1
        existing.answerable_at = None
        return existing

    flagged = FlaggedQuestion(
        project_id=project.id,
        question_text=question,
        normalized_text=normalized,
    )
    session.add(flagged)
    await session.flush()
    return flagged


async def _judge(
    runtime: RagRuntime, question: str, chunks: list[RetrievedChunk], trace: RetrievalTrace
) -> float:
    """How well the passages answer the question, on the scale of the confidence threshold.

    Rerank scores are used as they are. Without them the chat model decides and the result is
    1 or 0: fused scores only order the passages, so they must not pass for relevance.
    """
    best = max((chunk.score for chunk in chunks), default=0.0)
    if not chunks:
        return best
    if any(chunk.rerank_score is not None for chunk in chunks):
        trace.evidence_check = "reranker"
        return best
    if get_settings().evidence_check_enabled:
        started = time.perf_counter()
        verdict = await passages_answer(runtime.chat_model, question, chunks)
        trace.timings_ms["evidence"] = trace.timings_ms.get("evidence", 0.0) + elapsed_ms(started)
        if verdict is not None:
            trace.evidence_check = "model"
            return 1.0 if verdict else 0.0
    trace.evidence_check = "fused"
    return best


def _reported(confidence: float, trace: RetrievalTrace) -> float | None:
    """The confidence as a number to store, stream or show.

    The chat model's yes or no is 1 or 0 only so that the gate can compare it with the threshold,
    and the 0 of a search that found nothing (no evidence_check) stands for no passage at all.
    Neither is a score, so neither may reach an average or a visitor.
    """
    return None if trace.evidence_check in (None, "model") else confidence


def _rounded(value: float | None) -> float | None:
    return None if value is None else round(value, 2)


async def _retry_rounds(
    runtime: RagRuntime,
    project: Project,
    retriever: Retriever,
    trace: RetrievalTrace,
    stage: Callable[..., Awaitable[None]],
    *,
    rewritten: str,
    pool: dict[str, RetrievedChunk],
    chunks: list[RetrievedChunk],
    confidence: float,
    max_rounds: int,
    question_scores: dict[str, float] | None = None,
    judged_question: str | None = None,
) -> tuple[list[RetrievedChunk], float]:
    """Retrieve again with reformulated queries while the evidence stays below the threshold.

    The code decides whether another round runs; the model only writes the query. Every
    round's candidates are pooled and scored twice: against the visitor's question and
    against the reformulated query. A passage counts with the better of the two scores only
    if it is still relevant to the question (QUESTION_RELEVANCE_FLOOR); otherwise only its
    score against the question counts.

    A passage's score against the question never changes, so it is reranked once and kept in
    ``question_scores`` (chunk id -> rerank score, seeded with round 1's): each round reranks
    only the new candidates against the question, and only the passages above the floor, the
    ones that may use it, against the reformulated query.
    """
    settings = get_settings()
    question_scores = {} if question_scores is None else question_scores
    tried = [rewritten]
    round_number = 1
    while confidence < project.confidence_threshold and round_number < max_rounds:
        # Report the round before the model writes its query, the slowest step of the
        # round; the query itself follows with the "search" stage.
        await stage(
            "retry",
            round=round_number + 1,
            confidence=_rounded(_reported(confidence, trace)),
            threshold=project.confidence_threshold,
        )
        started = time.perf_counter()
        query = await reformulate_query(runtime.chat_model, rewritten, tried)
        trace.timings_ms["reformulate"] = trace.timings_ms.get("reformulate", 0.0) + elapsed_ms(
            started
        )
        if query is None:
            break
        round_number += 1
        tried.append(query)

        started = time.perf_counter()
        await stage("search", query=query, round=round_number)
        # A fresh trace per round keeps round 1's hits and timings intact.
        round_trace = RetrievalTrace(original_query=trace.original_query)
        found = await retriever.retrieve(query, round_trace)
        new_candidates = 0
        for chunk in found:
            kept = pool.get(chunk.chunk_id)
            if kept is None:
                new_candidates += 1
            if kept is None or chunk.score > kept.score:
                pool[chunk.chunk_id] = replace(chunk)

        await stage("rerank", candidates=len(pool), round=round_number)
        merged = sorted(
            (replace(chunk) for chunk in pool.values()),
            key=lambda chunk: chunk.score,
            reverse=True,
        )
        unscored = [chunk for chunk in merged if chunk.chunk_id not in question_scores]
        if unscored:
            for chunk in await rerank(
                rewritten,
                [replace(chunk) for chunk in unscored],
                round_trace,
                model_name=settings.rerank_model,
                enabled=settings.rerank_enabled,
            ):
                if chunk.rerank_score is not None:
                    question_scores[chunk.chunk_id] = chunk.rerank_score
        # Passages the reranker could not score keep their fused score, as rerank() leaves
        # them when it is off or unavailable.
        for chunk in merged:
            if chunk.chunk_id in question_scores:
                chunk.score = chunk.rerank_score = question_scores[chunk.chunk_id]
        by_question = sorted(merged, key=lambda chunk: chunk.score, reverse=True)
        if question_scores:
            round_trace.reranked_hits = [
                {
                    "chunk_id": chunk.chunk_id,
                    "document_id": chunk.document_id,
                    "rerank_score": chunk.rerank_score,
                }
                for chunk in by_question
            ]

        floor = project.confidence_threshold * QUESTION_RELEVANCE_FLOOR
        eligible = [replace(chunk) for chunk in by_question if chunk.score >= floor]
        query_scores: dict[str, float] = {}
        if eligible:
            query_trace = RetrievalTrace(original_query=trace.original_query)
            by_query = await rerank(
                query,
                eligible,
                query_trace,
                model_name=settings.rerank_model,
                enabled=settings.rerank_enabled,
            )
            if "rerank" in query_trace.timings_ms:
                round_trace.timings_ms["rerank_query"] = query_trace.timings_ms["rerank"]
            query_scores = {chunk.chunk_id: chunk.score for chunk in by_query}
        question_confidence = max((chunk.score for chunk in by_question), default=0.0)
        # Best score against the reformulated query among the passages allowed to use it.
        query_confidence = max(query_scores.values(), default=0.0)

        for chunk in by_question:
            query_score = query_scores.get(chunk.chunk_id, 0.0)
            if chunk.score >= floor and query_score > chunk.score:
                chunk.score = query_score
                if chunk.rerank_score is not None:
                    chunk.rerank_score = query_score
        chunks = sorted(by_question, key=lambda chunk: chunk.score, reverse=True)
        params = retrieval_params(project)
        chunks, trace.repeats_skipped = drop_repeats(chunks, params.top_k)
        chunks = drop_weak_passages(chunks, params.rerank_min_score)
        confidence = await _judge(runtime, judged_question or rewritten, chunks, trace)

        trace.vector_hits = round_trace.vector_hits
        trace.lexical_hits = round_trace.lexical_hits
        trace.fused_hits = round_trace.fused_hits
        trace.reranked_hits = round_trace.reranked_hits
        trace.rounds.append(
            {
                "round": round_number,
                "query": query,
                "new_candidates": new_candidates,
                "pool": len(pool),
                "confidence": _reported(confidence, trace),
                "question_confidence": question_confidence,
                "query_confidence": query_confidence,
                "timings_ms": dict(round_trace.timings_ms),
            }
        )
        trace.timings_ms["retry"] = trace.timings_ms.get("retry", 0.0) + elapsed_ms(started)
    return chunks, confidence


async def _route_while_searching(
    runtime: RagRuntime,
    retriever: Retriever,
    question: str,
    history: Sequence[ChatTurn],
    trace: RetrievalTrace,
    stage: Callable[..., Awaitable[None]],
    started: float,
) -> tuple[RouteDecision, tuple[str, list[FusedHit]] | None]:
    """Ask the routing model while the search already runs.

    Only short messages the rules cannot place reach the model check, and most of them are
    keyword queries ("pricing") that retrieve anyway, so they should not wait a model round
    trip before searching. The search records into a scratch trace and stays out of the
    request session (Retriever.find), so a direct route cancels it cleanly and leaves no
    trace of it. Returns the decision and, when retrieving, the query and its fused hits.
    """
    scratch = RetrievalTrace(original_query=question)

    async def rewrite() -> str:
        began = time.perf_counter()
        rewritten = await rewrite_query(runtime.chat_model, question, history)
        scratch.timings_ms["rewrite"] = elapsed_ms(began)
        return rewritten

    async def search() -> list[FusedHit]:
        return await retriever.find(await rewrite_task, scratch)

    rewrite_task = asyncio.create_task(rewrite())
    search_task = asyncio.create_task(search())
    try:
        decision = await route_by_model(runtime.chat_model, question, history)
        trace.timings_ms["route"] = elapsed_ms(started)
        if decision.route == "direct":
            return decision, None
        rewritten = await rewrite_task
        # Only now, once the search is kept, does the client hear about it.
        await stage("search", query=rewritten)
        fused = await search_task
    finally:
        # Cancel whatever still runs (a direct route, an error, or the request going away)
        # and collect every outcome so no task leaks or logs an unretrieved exception. A
        # rewrite the model already answered has counted its tokens (runtime.chat_model
        # counts usage); one cancelled mid-call reports none.
        for task in (rewrite_task, search_task):
            task.cancel()
        await asyncio.gather(rewrite_task, search_task, return_exceptions=True)

    trace.timings_ms.update(scratch.timings_ms)
    trace.vector_hits = scratch.vector_hits
    trace.lexical_hits = scratch.lexical_hits
    return decision, (rewritten, fused)


async def prepare(
    session: AsyncSession,
    project: Project,
    runtime: RagRuntime,
    question: str,
    history: Sequence[ChatTurn] = (),
    locale: str | None = None,
    on_stage: StageCallback | None = None,
    *,
    conversation_locale: str | None = None,
    record_gap: bool = True,
    tags: Collection[str] = (),
) -> PreparedAnswer:
    """Find the evidence for an answer, only in documents carrying all of `tags`."""

    async def stage(name: str, **detail: object) -> None:
        if on_stage is not None:
            await on_stage(name, detail)

    settings = get_settings()
    resolved_locale = resolve_reply_locale(project, question, locale, conversation_locale)
    trace = RetrievalTrace(
        original_query=question,
        confidence_threshold=project.confidence_threshold,
        chat_model=f"{project.chat_provider}/{project.chat_model}",
        embedding_model=f"{project.embedding_provider}/{project.embedding_model}",
    )
    # Count the tokens of every model call made before the answer is generated.
    usage = TokenUsage()
    runtime = replace(
        runtime, chat_model=cast(BaseChatModel, UsageCountingModel(runtime.chat_model, usage))
    )

    def prepared(**fields: Any) -> PreparedAnswer:
        return PreparedAnswer(
            trace=trace,
            locale=resolved_locale,
            prompt_tokens=usage.prompt_tokens,
            completion_tokens=usage.completion_tokens,
            **fields,
        )

    await stage("understand")

    top_k = retrieval_params(project).top_k
    summary = await overview_passages(session, project, question, top_k, tags)
    if not summary and (
        ask := await ask_which_document(session, project, question, resolved_locale, tags)
    ):
        # The conversation may already have named the document.
        started = time.perf_counter()
        trace.rewritten_query = await rewrite_query(runtime.chat_model, question, history)
        trace.timings_ms["rewrite"] = elapsed_ms(started)
        summary = await overview_passages(session, project, trace.rewritten_query, top_k, tags)
        if not summary:
            return prepared(answer=ask, confidence=None)
    if summary:
        trace.evidence_check = "document"
        await stage("compose", sources=len(summary))
        return prepared(
            chunks=summary,
            citations=build_citations(summary),
            messages=build_messages(project, summary, question, history, resolved_locale),
            confidence=None,
        )

    retriever = Retriever(
        session,
        project,
        runtime.search,
        runtime.embeddings,
        candidates=retrieval_params(project).candidates,
        skip=await unusable_documents(session, project.id, tags),
    )
    searched: tuple[str, list[FusedHit]] | None = None
    if settings.query_routing_enabled:
        started = time.perf_counter()
        decision = route_by_rules(question, history, model_check=settings.query_routing_model_check)
        if decision is None:
            decision, searched = await _route_while_searching(
                runtime, retriever, question, history, trace, stage, started
            )
        else:
            trace.timings_ms["route"] = elapsed_ms(started)
        trace.route = decision.route
        trace.route_method = decision.method
        if decision.route == "direct":
            await stage("direct", intent=decision.intent)
            return prepared(
                messages=build_direct_messages(project, question, history, resolved_locale),
                confidence=None,
            )

    if searched is None:
        started = time.perf_counter()
        rewritten = await rewrite_query(runtime.chat_model, question, history)
        trace.timings_ms["rewrite"] = elapsed_ms(started)
        await stage("search", query=rewritten)
        fused = await retriever.find(rewritten, trace)
    else:
        rewritten, fused = searched
    trace.rewritten_query = rewritten
    chunks = await retriever.load(fused, trace)

    max_rounds = 1
    if settings.adaptive_retrieval_enabled:
        max_rounds = min(max(settings.max_retrieval_rounds, 1), MAX_RETRIEVAL_ROUNDS_CAP)
    # Fused candidates from every round, copied before rerank() overwrites their scores.
    pool = {chunk.chunk_id: replace(chunk) for chunk in chunks} if max_rounds > 1 else {}

    await stage("rerank", candidates=len(chunks))
    grounded = grounded_query(rewritten, await site_name(session, project))
    chunks = await rerank(
        grounded,
        chunks,
        trace,
        model_name=settings.rerank_model,
        enabled=settings.rerank_enabled,
    )
    # Scores against the question, reused by the retry rounds instead of reranking again.
    question_scores = {
        chunk.chunk_id: chunk.rerank_score for chunk in chunks if chunk.rerank_score is not None
    }
    params = retrieval_params(project)
    chunks, trace.repeats_skipped = drop_repeats(chunks, params.top_k)
    chunks = drop_weak_passages(chunks, params.rerank_min_score)

    confidence = await _judge(runtime, grounded, chunks, trace)

    if max_rounds > 1:
        trace.rounds.append(
            {
                "round": 1,
                "query": rewritten,
                "new_candidates": len(pool),
                "pool": len(pool),
                "confidence": _reported(confidence, trace),
                "timings_ms": {
                    key: trace.timings_ms[key] for key in _ROUND_TIMINGS if key in trace.timings_ms
                },
            }
        )
        chunks, confidence = await _retry_rounds(
            runtime,
            project,
            retriever,
            trace,
            stage,
            rewritten=rewritten,
            pool=pool,
            chunks=chunks,
            confidence=confidence,
            max_rounds=max_rounds,
            question_scores=question_scores,
            judged_question=grounded,
        )

    reported = _reported(confidence, trace)
    trace.confidence_score = reported
    if confidence < project.confidence_threshold:
        await stage(
            "abstain",
            confidence=_rounded(reported),
            threshold=project.confidence_threshold,
        )
        trace.answered = False
        logged = not overrides_instructions(question)
        gap: FlaggedQuestion | None = None
        if not logged:
            # Refused the same way, but there is no answer to add, so it is not a gap.
            trace.refusal_reason = "instruction_override"
        else:
            trace.refusal_reason = "low_confidence"
            # A follow-up such as "那要準備哪些文件？" means nothing on the gaps page; the
            # rewritten query carries the topic it was about (the rewrite only runs on follow-ups).
            if record_gap:
                gap = await flag_question(session, project, rewritten.strip() or question)
        return prepared(
            new_gap=gap if gap is not None and gap.occurrence_count == 1 else None,
            chunks=chunks,
            answer=refusal_text(resolved_locale, logged=logged),
            confidence=reported,
        )

    await stage("compose", sources=len(chunks), confidence=_rounded(reported))
    return prepared(
        chunks=chunks,
        citations=build_citations(chunks),
        messages=build_messages(project, chunks, question, history, resolved_locale),
        confidence=reported,
    )


async def stream_answer(runtime: RagRuntime, prepared: PreparedAnswer) -> AsyncIterator[str]:
    if prepared.messages is None:
        if prepared.answer:
            yield prepared.answer
        return

    started = time.perf_counter()
    # Usage of the calls made while preparing; the stream's own usage is added on top.
    base_prompt, base_completion = prepared.prompt_tokens, prepared.completion_tokens
    stream_prompt = stream_completion = 0
    async for chunk in runtime.chat_model.astream(prepared.messages):
        usage = getattr(chunk, "usage_metadata", None)
        if usage:
            # Most providers report usage once, on one chunk, but some send running totals on
            # several (Gemini's OpenAI-compatible endpoint), so keep the largest value seen
            # instead of adding them up.
            stream_prompt = max(stream_prompt, int(usage.get("input_tokens") or 0))
            stream_completion = max(stream_completion, int(usage.get("output_tokens") or 0))
            prepared.prompt_tokens = base_prompt + stream_prompt
            prepared.completion_tokens = base_completion + stream_completion
        text = message_text(chunk.content)
        if text:
            if prepared.trace.first_token_ms is None:
                prepared.trace.first_token_ms = elapsed_ms(started)
            yield text
    prepared.trace.timings_ms["generate"] = elapsed_ms(started)
