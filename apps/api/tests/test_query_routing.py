"""Routing small talk past retrieval, end to end through POST /v1/chat."""

import asyncio
import time
from typing import Any

import pytest
from httpx import AsyncClient
from langchain_core.messages import AIMessageChunk
from sqlalchemy import func, select

from src.config import get_settings
from src.db.models import FlaggedQuestion, Message
from src.db.session import session_scope
from src.rag.pipeline import RagRuntime, _route_while_searching
from src.rag.router import MODEL_CHECK_PROMPT
from src.rag.types import ChatTurn, RetrievalTrace
from src.rag.usage import TokenUsage, UsageCountingModel
from tests.fakes import FakeChatModel, FakeEmbeddings, FakeSearchBackend, reply_with_usage
from tests.test_chat import _project_with_key, _seed_chunk, backend, parse_sse  # noqa: F401


@pytest.fixture
def embeddings() -> FakeEmbeddings:
    return FakeEmbeddings()


@pytest.fixture
def chat_model(monkeypatch: pytest.MonkeyPatch, embeddings: FakeEmbeddings) -> FakeChatModel:
    model = FakeChatModel(reply="Hi! What can I help you with?")
    monkeypatch.setattr("src.api.routers.chat.build_chat_model", lambda *a, **k: model)
    monkeypatch.setattr("src.api.routers.chat.build_embeddings", lambda *a, **k: embeddings)
    return model


@pytest.fixture
def routing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("QUERY_ROUTING_ENABLED", "true")
    get_settings.cache_clear()


async def _ask(
    client: AsyncClient, key: str, message: str, conversation_id: str | None = None
) -> dict[str, list[dict]]:
    body = {"message": message, "conversation_id": conversation_id}
    response = await client.post("/v1/chat", json=body, headers={"X-API-Key": key})
    assert response.status_code == 200
    events: dict[str, list[dict]] = {}
    for name, data in parse_sse(response.text):
        events.setdefault(name, []).append(data)
    return events


async def _flag_count(project_id: str) -> int:
    async with session_scope() as session:
        result = await session.execute(
            select(func.count())
            .select_from(FlaggedQuestion)
            .where(FlaggedQuestion.project_id == project_id)
        )
        return result.scalar_one()


async def test_routing_off_keeps_greetings_on_the_retrieval_path(
    authed_client: AsyncClient,
    backend: FakeSearchBackend,  # noqa: F811
    chat_model: FakeChatModel,
    embeddings: FakeEmbeddings,
) -> None:
    project_id, key = await _project_with_key(authed_client)
    backend.vector_results = []
    backend.lexical_results = []

    events = await _ask(authed_client, key, "Hello")

    stages = [status["stage"] for status in events["status"]]
    assert stages == ["understand", "search", "rerank", "abstain"]
    assert events["trace"][0]["route"] is None
    assert events["done"][0]["flagged"] is True
    assert embeddings.calls == ["Hello"]
    assert await _flag_count(project_id) == 1


async def test_greeting_gets_a_direct_reply_without_retrieval(
    authed_client: AsyncClient,
    backend: FakeSearchBackend,  # noqa: F811
    chat_model: FakeChatModel,
    embeddings: FakeEmbeddings,
    routing: None,
) -> None:
    project_id, key = await _project_with_key(authed_client)
    await _seed_chunk(backend, authed_client, project_id)

    events = await _ask(authed_client, key, "Hello!")

    assert [status["stage"] for status in events["status"]] == ["understand", "direct"]
    assert events["status"][-1]["intent"] == "greeting"
    assert "".join(token["text"] for token in events["token"]) == chat_model.reply
    assert events["citations"][0]["items"] == []

    trace = events["trace"][0]
    assert (trace["route"], trace["route_method"]) == ("direct", "rule")
    assert trace["answered"] is True
    assert trace["confidence_score"] is None
    assert trace["fused_hits"] == []
    assert "route" in trace["timings_ms"]

    done = events["done"][0]
    assert done == {"answered": True, "confidence": None, "flagged": False}
    assert embeddings.calls == []
    assert await _flag_count(project_id) == 0

    async with session_scope() as session:
        stored = (
            await session.execute(select(Message).where(Message.role == "assistant"))
        ).scalar_one()
        assert stored.confidence_score is None
        assert stored.retrieval_trace["route"] == "direct"


async def test_direct_reply_prompt_has_no_reference_documents(
    authed_client: AsyncClient,
    backend: FakeSearchBackend,  # noqa: F811
    chat_model: FakeChatModel,
    routing: None,
) -> None:
    project_id, key = await _project_with_key(authed_client)
    await _seed_chunk(backend, authed_client, project_id)

    await _ask(authed_client, key, "謝謝！")

    assert len(chat_model.prompts) == 1  # the reply itself; phrase rules need no model call
    system, *_, latest = chat_model.prompts[0]
    assert "small talk" in system.content
    assert "<reference_documents>" not in latest.content
    assert "<user_question>\n謝謝！\n</user_question>" in latest.content


async def test_real_question_still_retrieves_when_routing_is_on(
    authed_client: AsyncClient,
    backend: FakeSearchBackend,  # noqa: F811
    chat_model: FakeChatModel,
    embeddings: FakeEmbeddings,
    routing: None,
) -> None:
    project_id, key = await _project_with_key(authed_client)
    await _seed_chunk(backend, authed_client, project_id)

    events = await _ask(authed_client, key, "請問退貨政策是什麼？")

    stages = [status["stage"] for status in events["status"]]
    assert stages == ["understand", "search", "rerank", "compose"]
    trace = events["trace"][0]
    assert (trace["route"], trace["route_method"]) == ("retrieve", "default")
    assert events["citations"][0]["items"]
    assert isinstance(events["done"][0]["confidence"], float)
    assert embeddings.calls == ["請問退貨政策是什麼？"]


class DirectCheckChatModel(FakeChatModel):
    """Answers the routing check with DIRECT and streams the reply as usual."""

    async def ainvoke(self, messages: Any, **kwargs: Any) -> AIMessageChunk:
        self.prompts.append(messages)
        return AIMessageChunk(content="DIRECT")


async def test_reaction_after_a_greeting_reply_is_not_sent_to_retrieval(
    authed_client: AsyncClient,
    backend: FakeSearchBackend,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    embeddings: FakeEmbeddings,
    routing: None,
) -> None:
    model = DirectCheckChatModel(reply="你好！有什麼我可以幫忙的嗎？")
    monkeypatch.setattr("src.api.routers.chat.build_chat_model", lambda *a, **k: model)
    monkeypatch.setattr("src.api.routers.chat.build_embeddings", lambda *a, **k: embeddings)
    project_id, key = await _project_with_key(authed_client)
    await _seed_chunk(backend, authed_client, project_id)

    first = await _ask(authed_client, key, "嗨")
    conversation_id = first["conversation"][0]["conversation_id"]
    # "meh" is in no phrase list, so it reaches the model check; the greeting reply ended
    # in "？" but came from the direct route, so it must not force retrieval.
    second = await _ask(authed_client, key, "meh", conversation_id)

    assert first["trace"][0]["route"] == "direct"
    assert [status["stage"] for status in second["status"]] == ["understand", "direct"]
    assert second["trace"][0]["route_method"] == "model"
    assert embeddings.calls == []
    assert await _flag_count(project_id) == 0


class GatedEmbeddings(FakeEmbeddings):
    """Signals when the search has started; optionally never finishes until cancelled."""

    def __init__(self, block: bool = False) -> None:
        super().__init__()
        self.started = asyncio.Event()
        self.block = block
        self.cancelled = False

    async def aembed_query(self, text: str) -> list[float]:
        vector = self.embed_query(text)
        self.started.set()
        if self.block:
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                self.cancelled = True
                raise
        return vector


class SlowRoutingCheckModel(FakeChatModel):
    """Answers the routing check only once the concurrent search has started."""

    def __init__(self, embeddings: GatedEmbeddings, verdict: str | Exception) -> None:
        super().__init__(reply="Refunds are free within thirty days.")
        self.embeddings = embeddings
        self.verdict = verdict

    async def ainvoke(self, messages: Any, **kwargs: Any) -> AIMessageChunk:
        self.prompts.append(messages)
        await asyncio.wait_for(self.embeddings.started.wait(), timeout=2)
        if isinstance(self.verdict, Exception):
            raise self.verdict
        return AIMessageChunk(content=self.verdict)


def _use(monkeypatch: pytest.MonkeyPatch, model: FakeChatModel, embeddings: FakeEmbeddings) -> None:
    monkeypatch.setattr("src.api.routers.chat.build_chat_model", lambda *a, **k: model)
    monkeypatch.setattr("src.api.routers.chat.build_embeddings", lambda *a, **k: embeddings)


def _leftover_search_tasks() -> list[asyncio.Task[Any]]:
    return [
        task
        for task in asyncio.all_tasks()
        if not task.done() and "_route_while_searching" in task.get_coro().__qualname__
    ]


async def test_direct_model_route_cancels_the_concurrent_search(
    authed_client: AsyncClient,
    backend: FakeSearchBackend,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    routing: None,
) -> None:
    embeddings = GatedEmbeddings(block=True)
    model = SlowRoutingCheckModel(embeddings, "DIRECT")
    _use(monkeypatch, model, embeddings)
    project_id, key = await _project_with_key(authed_client)
    await _seed_chunk(backend, authed_client, project_id)

    events = await _ask(authed_client, key, "meh")

    # The search ran while the model decided, but the visitor never sees it.
    assert embeddings.calls == ["meh"]
    assert embeddings.cancelled is True
    assert [status["stage"] for status in events["status"]] == ["understand", "direct"]
    trace = events["trace"][0]
    assert (trace["route"], trace["route_method"]) == ("direct", "model")
    assert trace["vector_hits"] == [] and trace["fused_hits"] == []
    assert trace["rewritten_query"] is None
    assert set(trace["timings_ms"]) >= {"route"}
    assert not {"rewrite", "embed", "search", "load"} & set(trace["timings_ms"])
    assert events["citations"][0]["items"] == []
    assert await _flag_count(project_id) == 0
    assert _leftover_search_tasks() == []


async def test_retrieve_model_route_reuses_the_concurrent_search(
    authed_client: AsyncClient,
    backend: FakeSearchBackend,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    routing: None,
) -> None:
    embeddings = GatedEmbeddings()
    model = SlowRoutingCheckModel(embeddings, "RETRIEVE")
    _use(monkeypatch, model, embeddings)
    project_id, key = await _project_with_key(authed_client)
    await _seed_chunk(backend, authed_client, project_id)

    events = await _ask(authed_client, key, "refund policy")

    assert embeddings.calls == ["refund policy"]  # searched once, while routing
    stages = [status["stage"] for status in events["status"]]
    assert stages == ["understand", "search", "rerank", "compose"]
    assert events["status"][1]["query"] == "refund policy"
    trace = events["trace"][0]
    assert (trace["route"], trace["route_method"]) == ("retrieve", "model")
    assert trace["rewritten_query"] == "refund policy"
    assert trace["vector_hits"] and trace["fused_hits"]
    assert {"route", "rewrite", "embed", "search", "fuse", "load"} <= set(trace["timings_ms"])
    assert events["citations"][0]["items"]
    assert _leftover_search_tasks() == []


async def test_failed_model_check_keeps_the_concurrent_search(
    authed_client: AsyncClient,
    backend: FakeSearchBackend,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    routing: None,
) -> None:
    embeddings = GatedEmbeddings()
    model = SlowRoutingCheckModel(embeddings, RuntimeError("model unavailable"))
    _use(monkeypatch, model, embeddings)
    project_id, key = await _project_with_key(authed_client)
    await _seed_chunk(backend, authed_client, project_id)

    events = await _ask(authed_client, key, "pricing")

    assert embeddings.calls == ["pricing"]
    stages = [status["stage"] for status in events["status"]]
    assert stages == ["understand", "search", "rerank", "compose"]
    assert events["trace"][0]["route"] == "retrieve"
    assert events["citations"][0]["items"]
    assert _leftover_search_tasks() == []


async def test_search_errors_during_a_direct_route_are_discarded(
    authed_client: AsyncClient,
    backend: FakeSearchBackend,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    routing: None,
) -> None:
    embeddings = GatedEmbeddings()
    model = SlowRoutingCheckModel(embeddings, "DIRECT")
    _use(monkeypatch, model, embeddings)

    async def broken_search(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("search backend down")

    monkeypatch.setattr(backend, "vector_search", broken_search)
    _, key = await _project_with_key(authed_client)

    events = await _ask(authed_client, key, "meh")

    assert [status["stage"] for status in events["status"]] == ["understand", "direct"]
    assert "error" not in events
    assert _leftover_search_tasks() == []


class BilledRoutingCheckModel(FakeChatModel):
    """Answers the routing check with a verdict and reports the check's token usage."""

    def __init__(self, verdict: str, reply: str) -> None:
        super().__init__(reply=reply, usage=(120, 30))
        self.verdict = verdict

    async def ainvoke(self, messages: Any, **kwargs: Any) -> AIMessageChunk:
        self.prompts.append(messages)
        return reply_with_usage(self.verdict, (10, 1))


@pytest.mark.parametrize("verdict", ["DIRECT", "RETRIEVE"])
async def test_tokens_include_the_routing_check(
    authed_client: AsyncClient,
    backend: FakeSearchBackend,  # noqa: F811
    embeddings: FakeEmbeddings,
    monkeypatch: pytest.MonkeyPatch,
    routing: None,
    verdict: str,
) -> None:
    model = BilledRoutingCheckModel(verdict, reply="Refunds are free within thirty days.")
    _use(monkeypatch, model, embeddings)
    project_id, key = await _project_with_key(authed_client)
    await _seed_chunk(backend, authed_client, project_id)

    events = await _ask(authed_client, key, "meh")

    expected_route = "direct" if verdict == "DIRECT" else "retrieve"
    assert events["trace"][0]["route"] == expected_route
    async with session_scope() as session:
        stored = (
            await session.execute(select(Message).where(Message.role == "assistant"))
        ).scalar_one()
    # The routing check (10 + 1) plus the streamed reply (120 + 30).
    assert (stored.prompt_tokens, stored.completion_tokens) == (130, 31)


class RacingRewriteModel:
    """The routing check says DIRECT; the concurrent rewrite finishes first or never."""

    def __init__(self, rewrite_finishes: bool) -> None:
        self.rewrite_finishes = rewrite_finishes
        self.rewritten = asyncio.Event()

    async def ainvoke(self, messages: Any, **kwargs: Any) -> AIMessageChunk:
        if messages[0].content == MODEL_CHECK_PROMPT:
            if self.rewrite_finishes:
                await asyncio.wait_for(self.rewritten.wait(), timeout=2)
            return reply_with_usage("DIRECT", (10, 1))
        if not self.rewrite_finishes:
            await asyncio.Event().wait()  # still running when the route is decided
        self.rewritten.set()
        return reply_with_usage("And what does shipping cost?", (50, 8))


class HangingRetriever:
    async def find(self, query: str, trace: RetrievalTrace) -> list[Any]:
        await asyncio.Event().wait()
        return []


@pytest.mark.parametrize(
    ("rewrite_finishes", "expected"),
    [(True, (60, 9)), (False, (10, 1))],
    ids=["rewrite-completed", "rewrite-cancelled"],
)
async def test_direct_route_counts_only_a_rewrite_that_completed(
    rewrite_finishes: bool, expected: tuple[int, int]
) -> None:
    usage = TokenUsage()
    model = UsageCountingModel(RacingRewriteModel(rewrite_finishes), usage)
    history = [
        ChatTurn(role="user", content="How much is the kit?"),
        ChatTurn(role="assistant", content="It is 30 dollars."),
    ]

    async def stage(name: str, **detail: Any) -> None:
        pass

    decision, searched = await _route_while_searching(
        RagRuntime(search=None, embeddings=None, chat_model=model),  # type: ignore[arg-type]
        HangingRetriever(),  # type: ignore[arg-type]
        "and shipping?",
        history,
        RetrievalTrace(original_query="and shipping?"),
        stage,
        time.perf_counter(),
    )

    assert (decision.route, searched) == ("direct", None)
    assert (usage.prompt_tokens, usage.completion_tokens) == expected
    assert _leftover_search_tasks() == []
