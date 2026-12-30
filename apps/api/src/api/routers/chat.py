import asyncio
import json
import logging
from collections.abc import AsyncGenerator, AsyncIterator
from contextlib import aclosing
from datetime import UTC, datetime, timedelta
from typing import Annotated
from urllib.parse import urlsplit

from anyio import CancelScope
from fastapi import APIRouter, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ... import events, usage
from ...config import get_settings
from ...db.models import Conversation, Message, Project
from ...db.session import session_scope
from ...providers.registry import ProviderNotConfiguredError, build_chat_model, build_embeddings
from ...rag import pipeline
from ...rag.fallback import MAX_PASSAGES, passages_reply
from ...rag.figures import unsupported_figures
from ...rag.follow_ups import suggest_follow_ups
from ...rag.markers import CitationMarkers, strip_citations
from ...rag.options import OptionsFilter, clarification_text
from ...rag.support import SourceCheck
from ...rag.text import with_title
from ...rag.types import ChatTurn
from ...search.factory import get_search_backend
from ..deps import KeyDep, SessionDep
from ..errors import ModelFailure, NotFound, ProviderUnavailable
from ..model_failures import EmptyAnswer, classify_model_failure, is_provider_error
from ..validation import allowed_origin

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/v1", tags=["chat"])

HISTORY_LIMIT = 10


@router.get("/widget-config")
async def public_widget_config(context: KeyDep) -> dict[str, object]:
    project = context.project
    config = project.widget_config or {}
    return {
        "primary_color": config.get("accent_color") or "#0033ff",
        "greeting": config.get("greeting") or "",
        "starter_questions": config.get("suggested_questions") or [],
        "bot_name": config.get("bot_name") or "",
        "bot_avatar_url": config.get("bot_avatar_url"),
        "theme": config.get("theme") or "auto",
        "position": config.get("position") or "bottom-right",
        "locale": project.default_locale,
        "panel_background": config.get("panel_background"),
        "launcher": {
            "kind": config.get("launcher_kind") or "icon",
            "icon": config.get("launcher_icon") or "chat",
            "emoji": config.get("launcher_emoji") or "",
            "color": config.get("launcher_color"),
            "mascot_url": config.get("mascot_url"),
            "mascot_size": config.get("mascot_size") or 120,
        },
        "window_size": {
            "width": config.get("window_width") or 400,
            "height": config.get("window_height") or 640,
        },
        "conversation_memory": config.get("conversation_memory") or "tab",
        "contact_form": {
            "enabled": bool(config.get("contact_form_enabled")),
            "privacy_notice": config.get("contact_privacy_notice") or "",
            "privacy_url": config.get("contact_privacy_url"),
        },
    }


class ChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=4000)
    conversation_id: str | None = None
    visitor_id: str | None = Field(default=None, max_length=80)
    locale: str | None = Field(default=None, max_length=10)
    # Answer only from documents carrying all of these tags. The caller chooses them, so they
    # narrow an answer and do not protect a document.
    tags: list[Annotated[str, Field(min_length=1, max_length=80)]] = Field(
        default_factory=list, max_length=10
    )


def _frame(event: str, payload: dict[str, object]) -> str:
    return f"event: {event}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"


def _build_runtime(project: Project) -> pipeline.RagRuntime:
    try:
        return pipeline.RagRuntime(
            search=get_search_backend(),
            embeddings=build_embeddings(project.embedding_provider, project.embedding_model),
            chat_model=build_chat_model(project.chat_provider, project.chat_model),
        )
    except ProviderNotConfiguredError as exc:
        raise ProviderUnavailable(str(exc)) from exc


_LOOPBACK = frozenset({"localhost", "127.0.0.1", "::1"})


def is_dashboard_origin(origin: str, dashboard_url: str) -> bool:
    """Whether a request comes from the dashboard, which may be opened as localhost or 127.0.0.1.

    Testing in the dashboard must not count as the website going live.
    """

    def parts(url: str) -> tuple[str, str, int | None] | None:
        try:
            parsed = urlsplit(url.rstrip("/"))
            port = parsed.port
        except ValueError:
            return None
        host = (parsed.hostname or "").lower()
        return parsed.scheme, "localhost" if host in _LOOPBACK else host, port

    found, wanted = parts(origin), parts(dashboard_url)
    return found is not None and found == wanted and bool(found[1])


def _channel(key_type: str, origin: str | None) -> str:
    """Separate dashboard testing, website widgets, and direct API calls."""
    if key_type == "sandbox" or not origin:
        return "api"

    if is_dashboard_origin(origin, get_settings().dashboard_url):
        return "dashboard"
    if key_type == "publishable" and "://" in origin:
        try:
            allowed_origin(origin)
        except ValueError:
            return "api"
        return "widget"
    return "api"


async def _resolve_conversation(
    session: AsyncSession,
    project: Project,
    payload: ChatRequest,
    key_type: str,
    origin: str | None = None,
) -> Conversation:
    if payload.conversation_id:
        result = await session.execute(
            select(Conversation).where(
                Conversation.id == payload.conversation_id,
                Conversation.project_id == project.id,
            )
        )
        conversation = result.scalars().first()
        if conversation is None:
            raise NotFound("conversation not found")
        return conversation

    conversation = Conversation(
        project_id=project.id,
        channel=_channel(key_type, origin),
        visitor_id=payload.visitor_id,
        is_sandbox=key_type == "sandbox",
        locale=payload.locale or project.default_locale,
        title=payload.message[:120],
    )
    session.add(conversation)
    await session.flush()
    return conversation


async def _load_history(session: AsyncSession, conversation_id: str) -> list[ChatTurn]:
    result = await session.execute(
        select(Message)
        .where(Message.conversation_id == conversation_id, Message.content != "")
        .order_by(Message.created_at.desc(), Message.id.desc())
        .limit(HISTORY_LIMIT)
    )
    rows = list(result.scalars().all())
    rows.reverse()
    return [
        ChatTurn(
            role=row.role,
            content=strip_citations(row.content) if row.role == "assistant" else row.content,
            route=(row.retrieval_trace or {}).get("route") if row.role == "assistant" else None,
        )
        for row in rows
    ]


@router.post("/chat")
async def chat(
    payload: ChatRequest, request: Request, session: SessionDep, context: KeyDep
) -> StreamingResponse:
    project = context.project
    await usage.ensure_available(session, project)
    runtime = _build_runtime(project)

    conversation = await _resolve_conversation(
        session, project, payload, context.api_key.type, request.headers.get("origin")
    )
    history = await _load_history(session, conversation.id)

    # Database defaults can give both messages the same timestamp in a transaction.
    sent_at = datetime.now(UTC)
    conversation.last_message_at = sent_at
    session.add(
        Message(
            conversation_id=conversation.id,
            role="user",
            content=payload.message,
            created_at=sent_at,
        )
    )
    assistant = Message(
        conversation_id=conversation.id,
        role="assistant",
        content="",
        created_at=sent_at + timedelta(microseconds=1),
    )
    session.add(assistant)
    await session.flush()

    conversation_id = conversation.id
    assistant_id = assistant.id
    conversation_locale = conversation.locale
    chat_provider, chat_model = project.chat_provider, project.chat_model
    project_id = project.id
    token_limit = project.monthly_token_limit
    started = {
        "project_id": project_id,
        "conversation_id": conversation_id,
        "channel": conversation.channel,
        "is_sandbox": conversation.is_sandbox,
        "locale": conversation_locale,
    }
    await session.commit()
    if payload.conversation_id is None:
        await events.publish(project_id, "conversation.started", started)

    collected: list[str] = []
    ready: pipeline.PreparedAnswer | None = None
    cited: list[int] = []
    saved = False

    async def count_tokens(database: AsyncSession) -> bool:
        if ready is None:
            return False
        return await usage.record(
            database, project_id, token_limit, ready.prompt_tokens, ready.completion_tokens
        )

    async def count_failed() -> None:
        """The tokens of an answer that failed are spent all the same."""
        await session.rollback()
        if saved:
            return
        try:
            reached = await count_tokens(session)
            await session.commit()
        except Exception:
            # The visitor still has to hear that the answer failed.
            logger.exception("could not count the tokens of a failed answer")
            return
        if reached:
            await usage.announce_limit(project_id, token_limit)

    async def keep_partial() -> None:
        """Store what was sent before the visitor stopped the answer or left."""
        if saved:
            return
        await session.rollback()
        # The request's own session may already be closed when the client is gone.
        async with session_scope() as own:
            reached = await count_tokens(own)
            stored = await own.get(Message, assistant_id)
            if stored is None:
                return
            stored.content = "".join(collected).rstrip()
            stored.retrieval_trace = (ready.trace.as_dict() if ready else {}) | {"stopped": True}
            if ready is not None:
                stored.prompt_tokens = ready.prompt_tokens
                stored.completion_tokens = ready.completion_tokens
                shown = [ready.citations[position] for position in cited] or ready.citations
                stored.citations = {
                    "items": [citation.as_dict() for citation in shown] if stored.content else []
                }
        if reached:
            await usage.announce_limit(project_id, token_limit)

    async def event_stream() -> AsyncIterator[str]:
        # A failure after the response has started cannot change the status code, so it
        # is reported in-band and the client can tell it from a normal end of stream.
        try:
            async with aclosing(answer_stream()) as frames:
                async for frame in frames:
                    yield frame
        except (asyncio.CancelledError, GeneratorExit):
            with CancelScope(shield=True):
                try:
                    await keep_partial()
                except Exception:
                    logger.exception("could not store a stopped answer: %s", conversation_id)
            raise
        except ModelFailure as failure:
            # Only the cause is logged: a provider's message can quote the visitor's text.
            logger.warning(
                "chat model call failed: code=%s provider=%s model=%s conversation=%s",
                failure.code,
                chat_provider,
                chat_model,
                conversation_id,
            )
            await count_failed()
            yield _frame("error", {"code": failure.code, "message": failure.message})
        except Exception:
            logger.exception("chat stream failed for conversation %s", conversation_id)
            await count_failed()
            yield _frame(
                "error",
                {
                    "code": "stream_failed",
                    "message": "the assistant could not finish this answer",
                },
            )

    async def answer_stream() -> AsyncGenerator[str]:
        nonlocal ready, cited, saved
        yield _frame(
            "conversation",
            {"conversation_id": conversation_id, "message_id": assistant_id},
        )

        # Run retrieval in the background and relay each stage as it starts, so the
        # client can show the assistant thinking instead of a silent wait.
        stages: asyncio.Queue[tuple[str, dict[str, object]] | None] = asyncio.Queue()

        async def report(name: str, detail: dict[str, object]) -> None:
            stages.put_nowait((name, detail))

        async def prepare() -> pipeline.PreparedAnswer:
            try:
                return await pipeline.prepare(
                    session=session,
                    project=project,
                    runtime=runtime,
                    question=payload.message,
                    history=history,
                    locale=payload.locale,
                    conversation_locale=conversation_locale,
                    on_stage=report,
                    tags=payload.tags,
                )
            finally:
                stages.put_nowait(None)

        task = asyncio.create_task(prepare())
        try:
            while (stage := await stages.get()) is not None:
                name, detail = stage
                yield _frame("status", {"stage": name, **detail})
            try:
                prepared = ready = task.result()
            except Exception as exc:
                if is_provider_error(exc):
                    raise classify_model_failure(exc) from None
                raise
        finally:
            # The task shares the request session. Let it exit before the session closes.
            task.cancel()
            with CancelScope(shield=True):
                await asyncio.gather(task, return_exceptions=True)

        stored = await session.get(Message, assistant_id)
        if stored is not None:
            stored.citations = {"items": [citation.as_dict() for citation in prepared.citations]}
            stored.confidence_score = prepared.confidence
            stored.retrieval_trace = prepared.trace.as_dict()
        await session.commit()
        if (gap := prepared.new_gap) is not None:
            await events.publish(
                project_id,
                "knowledge_gap.created",
                {
                    "project_id": project_id,
                    "knowledge_gap_id": gap.id,
                    "question": gap.question_text,
                    "conversation_id": conversation_id,
                },
            )

        choices = OptionsFilter()
        markers = CitationMarkers(
            len(prepared.citations),
            inline=get_settings().inline_citations_enabled,
            check=SourceCheck([chunk.content for chunk in prepared.chunks]),
        )
        cited = markers.cited
        options: list[str] = []
        failure: ModelFailure | None = None
        try:
            async for token in pipeline.stream_answer(runtime, prepared):
                visible = markers.feed(choices.feed(token))
                if visible:
                    collected.append(visible)
                    yield _frame("token", {"text": visible})
            tail, options = choices.finish()
            tail = markers.feed(tail) + markers.finish()
            if tail:
                collected.append(tail)
                yield _frame("token", {"text": tail})
            if not "".join(collected).strip() and not options:
                raise EmptyAnswer
        except Exception as exc:
            failure = classify_model_failure(exc)
            # Text already shown cannot be taken back, and without passages there is nothing
            # to show instead. Otherwise the visitor still gets what was found.
            if "".join(collected).strip() or not prepared.chunks:
                raise failure from None

        answer = "".join(collected).rstrip()
        if failure is not None:
            logger.warning(
                "chat model call failed, showing passages: code=%s provider=%s model=%s "
                "conversation=%s",
                failure.code,
                chat_provider,
                chat_model,
                conversation_id,
            )
            prepared.trace.answered = False
            prepared.trace.refusal_reason = "model_failed"
            prepared.trace.model_failure = failure.code
            answer = passages_reply(prepared.chunks, prepared.locale)
            yield _frame("token", {"text": answer})
        elif not answer:
            answer = clarification_text(prepared.locale)
            yield _frame("token", {"text": answer})
        if options:
            yield _frame("quick_replies", {"items": options})
        citations = prepared.citations
        if markers.cited and failure is None and get_settings().inline_citations_enabled:
            # Item n is what [n] in the text refers to. An answer without a single usable id
            # keeps the full list: the visitor still needs a way to check it.
            citations = [prepared.citations[position] for position in markers.cited]
        elif failure is not None:
            citations = prepared.citations[:MAX_PASSAGES]
        items = [citation.as_dict() for citation in citations]
        yield _frame("citations", {"items": items})
        # For the owner reviewing the conversation, so it is stored and not streamed.
        checks = unsupported_figures(
            answer,
            {
                number: with_title(chunk.document_title, chunk.content)
                for number, position in enumerate(markers.cited, start=1)
                for chunk in [prepared.chunks[position]]
            },
        )
        yield _frame("trace", prepared.trace.as_dict())

        stored = await session.get(Message, assistant_id)
        if stored is not None:
            stored.content = answer
            stored.citations = {"items": items, "checks": checks} if checks else {"items": items}
            stored.retrieval_trace = prepared.trace.as_dict()
            stored.prompt_tokens = prepared.prompt_tokens
            stored.completion_tokens = prepared.completion_tokens

        reached = await count_tokens(session)
        await session.commit()
        saved = True
        if reached:
            await usage.announce_limit(project_id, token_limit)

        yield _frame(
            "done",
            {
                "answered": prepared.trace.answered,
                # None for a direct reply to small talk, which ran no retrieval
                "confidence": (
                    round(prepared.confidence, 2) if prepared.confidence is not None else None
                ),
                # a low-confidence refusal is logged as a knowledge gap (pipeline.flag_question)
                "flagged": prepared.trace.refusal_reason == "low_confidence",
            },
        )

        # After done, so the answer and its footer never wait for this extra model call.
        if prepared.trace.answered and prepared.chunks and prepared.needs_model and not options:
            follow_ups = await suggest_follow_ups(
                runtime.chat_model,
                question=payload.message,
                answer=strip_citations(answer),
                passages=[chunk.content for chunk in prepared.chunks],
                locale=prepared.locale,
            )
            if follow_ups:
                yield _frame("follow_ups", {"items": follow_ups})

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
