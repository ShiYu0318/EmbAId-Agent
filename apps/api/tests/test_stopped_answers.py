"""A visitor stops an answer, or leaves while it is written: what was sent is kept."""

import asyncio
import contextlib
import json
from collections.abc import AsyncIterator
from typing import Any

import pytest
import uvicorn
from fastapi import Request
from httpx import AsyncClient
from langchain_core.messages import AIMessageChunk

from src.api.deps import key_context
from src.api.routers.chat import ChatRequest, chat
from src.db.session import session_scope
from src.rag import pipeline
from tests.fakes import FakeChatModel, FakeSearchBackend
from tests.test_chat import (  # noqa: F401
    _project_with_key,
    _seed_chunk,
    backend,
    stub_providers,
)
from tests.test_webhook_events import file_database  # noqa: F401

QUESTION = "請問退貨政策是什麼？"


@pytest.fixture
def endless(monkeypatch: pytest.MonkeyPatch) -> FakeChatModel:
    """Writes two pieces and then keeps the visitor waiting."""

    async def astream(*args: Any, **kwargs: Any) -> AsyncIterator[AIMessageChunk]:
        yield AIMessageChunk(content="可以在三十天內")
        yield AIMessageChunk(content="退貨。")
        await asyncio.Future()

    monkeypatch.setattr(FakeChatModel, "astream", astream)
    return FakeChatModel()


async def answer_of(client: AsyncClient, project_id: str) -> dict[str, Any]:
    listed = await client.get("/v1/conversations", params={"project_id": project_id})
    conversation_id = listed.json()["items"][0]["id"]
    detail = (await client.get(f"/v1/conversations/{conversation_id}")).json()
    return detail["messages"][1]


async def read_until(stream: AsyncIterator[Any], text: str) -> None:
    while text not in str(await anext(stream)):
        pass


@pytest.mark.parametrize("closed", [False, True], ids=["while waiting", "between two events"])
async def test_what_was_sent_is_stored(
    authed_client: AsyncClient,
    backend: FakeSearchBackend,  # noqa: F811
    stub_providers: FakeChatModel,  # noqa: F811
    endless: FakeChatModel,
    closed: bool,
) -> None:
    project_id, raw_key = await _project_with_key(authed_client)
    await _seed_chunk(backend, authed_client, project_id)

    async with session_scope() as session:
        request = Request({"type": "http", "headers": []})
        context = await key_context(request, session, raw_key)
        response = await chat(ChatRequest(message=QUESTION), request, session, context)
        stream = aiter(response.body_iterator)
        await read_until(stream, "退貨。")
        if closed:
            await stream.aclose()  # type: ignore[attr-defined]
        else:
            waiting = asyncio.ensure_future(anext(stream))
            await asyncio.sleep(0.05)
            waiting.cancel()
            with pytest.raises(asyncio.CancelledError):
                await waiting

    answer = await answer_of(authed_client, project_id)
    assert answer["content"] == "可以在三十天內退貨。"
    assert answer["stopped"] is True
    assert answer["refused"] is False
    assert [item["title"] for item in answer["citations"]["items"]] == ["退貨政策"]


async def test_an_answer_stopped_during_retrieval_is_marked(
    authed_client: AsyncClient,
    backend: FakeSearchBackend,  # noqa: F811
    stub_providers: FakeChatModel,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project_id, raw_key = await _project_with_key(authed_client)

    async def prepare(*args: object, **kwargs: object) -> None:
        await asyncio.Future()

    monkeypatch.setattr(pipeline, "prepare", prepare)
    async with session_scope() as session:
        request = Request({"type": "http", "headers": []})
        context = await key_context(request, session, raw_key)
        response = await chat(ChatRequest(message=QUESTION), request, session, context)
        stream = aiter(response.body_iterator)
        await anext(stream)
        waiting = asyncio.ensure_future(anext(stream))
        await asyncio.sleep(0.05)
        waiting.cancel()
        with pytest.raises(asyncio.CancelledError):
            await waiting

    answer = await answer_of(authed_client, project_id)
    assert (answer["content"], answer["stopped"]) == ("", True)
    assert not answer["citations"].get("items")


async def test_a_finished_answer_is_not_marked(
    authed_client: AsyncClient,
    backend: FakeSearchBackend,  # noqa: F811
    stub_providers: FakeChatModel,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Leaving while follow-up questions are written changes nothing about the answer."""
    project_id, raw_key = await _project_with_key(authed_client)
    await _seed_chunk(backend, authed_client, project_id)

    async def never(*args: object, **kwargs: object) -> list[str]:
        await asyncio.Future()
        return []

    monkeypatch.setattr("src.api.routers.chat.suggest_follow_ups", never)
    async with session_scope() as session:
        request = Request({"type": "http", "headers": []})
        context = await key_context(request, session, raw_key)
        response = await chat(ChatRequest(message=QUESTION), request, session, context)
        stream = aiter(response.body_iterator)
        await read_until(stream, "event: done")
        waiting = asyncio.ensure_future(anext(stream))
        await asyncio.sleep(0.05)
        waiting.cancel()
        with pytest.raises(asyncio.CancelledError):
            await waiting

    answer = await answer_of(authed_client, project_id)
    assert answer["content"] == stub_providers.reply
    assert answer["stopped"] is False


async def test_closing_the_connection_stops_the_answer(
    authed_client: AsyncClient,
    backend: FakeSearchBackend,  # noqa: F811
    stub_providers: FakeChatModel,  # noqa: F811
    endless: FakeChatModel,
) -> None:
    """Over a real connection, through every middleware."""
    from src.main import create_app

    project_id, raw_key = await _project_with_key(authed_client)
    await _seed_chunk(backend, authed_client, project_id)
    server = uvicorn.Server(
        uvicorn.Config(create_app(), host="127.0.0.1", port=0, lifespan="off", log_level="error")
    )
    running = asyncio.create_task(server.serve())
    try:
        while not server.started:
            await asyncio.sleep(0.01)
        port = server.servers[0].sockets[0].getsockname()[1]
        async with (
            AsyncClient(base_url=f"http://127.0.0.1:{port}") as visitor,
            visitor.stream(
                "POST", "/v1/chat", json={"message": QUESTION}, headers={"X-API-Key": raw_key}
            ) as response,
        ):
            async for line in response.aiter_lines():
                if line.startswith("data: ") and "退貨。" in json.loads(line[6:]).get("text", ""):
                    break

        answer: dict[str, Any] = {}
        with contextlib.suppress(TimeoutError):
            async with asyncio.timeout(5):
                while not answer.get("stopped"):
                    await asyncio.sleep(0.05)
                    answer = await answer_of(authed_client, project_id)
        assert answer["stopped"] is True
        assert answer["content"] == "可以在三十天內退貨。"
    finally:
        server.should_exit = True
        await running
