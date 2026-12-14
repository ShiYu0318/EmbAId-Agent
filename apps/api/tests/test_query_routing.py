"""Routing small talk past retrieval, end to end through POST /v1/chat."""

from typing import Any

import pytest
from httpx import AsyncClient
from langchain_core.messages import AIMessageChunk
from sqlalchemy import func, select

from src.config import get_settings
from src.db.models import FlaggedQuestion, Message
from src.db.session import session_scope
from tests.fakes import FakeChatModel, FakeEmbeddings, FakeSearchBackend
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
