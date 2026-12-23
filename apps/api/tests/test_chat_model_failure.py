"""What a visitor gets from /v1/chat when the chat model fails (#263)."""

import logging

import httpx
import openai
import pytest
from httpx import AsyncClient

from src.rag import pipeline
from src.rag.fallback import passages_reply
from src.rag.types import RetrievedChunk
from tests.fakes import FakeChatModel, FakeSearchBackend
from tests.test_chat import (  # noqa: F401
    _project_with_key,
    _seed_chunk,
    backend,
    parse_sse,
    stub_providers,
)

REQUEST = httpx.Request("POST", "https://provider.test")


def _status_error(cls: type[openai.APIStatusError], status: int) -> openai.APIStatusError:
    return cls("secret visitor text", response=httpx.Response(status, request=REQUEST), body=None)


def _failing_stream(error: Exception, *before: str):
    async def stream(self, messages, **kwargs):
        from langchain_core.messages import AIMessageChunk

        for text in before:
            yield AIMessageChunk(content=text)
        raise error

    return stream


async def _ask(client: AsyncClient, key: str) -> tuple[list[tuple[str, dict]], dict]:
    response = await client.post(
        "/v1/chat", json={"message": "可以退貨嗎？"}, headers={"X-API-Key": key}
    )
    events = parse_sse(response.text)
    conversation = await client.get(f"/v1/conversations/{events[0][1]['conversation_id']}")
    return events, conversation.json()["messages"][-1]


@pytest.mark.parametrize(
    ("error", "code"),
    [
        (_status_error(openai.AuthenticationError, 401), "provider_auth_failed"),
        (_status_error(openai.RateLimitError, 429), "provider_rate_limited"),
        (openai.APITimeoutError(REQUEST), "model_timeout"),
    ],
)
async def test_the_passages_are_shown_when_the_model_writes_nothing(
    authed_client: AsyncClient,
    backend: FakeSearchBackend,  # noqa: F811
    stub_providers: FakeChatModel,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    error: Exception,
    code: str,
) -> None:
    project_id, key = await _project_with_key(authed_client)
    await _seed_chunk(backend, authed_client, project_id)
    monkeypatch.setattr(FakeChatModel, "astream", _failing_stream(error))

    with caplog.at_level(logging.WARNING):
        events, stored = await _ask(authed_client, key)

    by_name = dict(events)
    assert "error" not in by_name
    assert "三十天內免費退貨" in by_name["token"]["text"]
    assert by_name["citations"]["items"][0]["title"] == "退貨政策"
    assert by_name["done"]["answered"] is False
    assert by_name["done"]["flagged"] is False  # the knowledge base did have the answer
    assert by_name["trace"]["refusal_reason"] == "model_failed"
    assert by_name["trace"]["model_failure"] == code
    assert stored["content"] == by_name["token"]["text"]
    assert code in caplog.text
    assert "secret visitor text" not in caplog.text


async def test_an_empty_reply_counts_as_a_failure(
    authed_client: AsyncClient,
    backend: FakeSearchBackend,  # noqa: F811
    stub_providers: FakeChatModel,  # noqa: F811
) -> None:
    project_id, key = await _project_with_key(authed_client)
    await _seed_chunk(backend, authed_client, project_id)
    stub_providers.reply = "   "

    events, _ = await _ask(authed_client, key)
    assert dict(events)["trace"]["model_failure"] == "empty_answer"


async def test_a_failure_in_the_middle_of_an_answer_is_an_error(
    authed_client: AsyncClient,
    backend: FakeSearchBackend,  # noqa: F811
    stub_providers: FakeChatModel,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project_id, key = await _project_with_key(authed_client)
    await _seed_chunk(backend, authed_client, project_id)
    monkeypatch.setattr(
        FakeChatModel,
        "astream",
        _failing_stream(openai.APIConnectionError(request=REQUEST), "可以，"),
    )

    events, _ = await _ask(authed_client, key)
    names = [name for name, _ in events]
    assert events[-1] == (
        "error",
        {"code": "provider_unreachable", "message": "Could not reach the model provider."},
    )
    assert "done" not in names
    assert names.count("token") == 1


@pytest.mark.parametrize(
    ("error", "code"),
    [
        (_status_error(openai.NotFoundError, 404), "model_not_found"),
        (RuntimeError("index file is corrupt"), "stream_failed"),
    ],
)
async def test_a_failure_before_retrieval_finished_blames_the_right_part(
    authed_client: AsyncClient,
    backend: FakeSearchBackend,  # noqa: F811
    stub_providers: FakeChatModel,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    error: Exception,
    code: str,
) -> None:
    async def fail(*args: object, **kwargs: object) -> None:
        raise error

    _, key = await _project_with_key(authed_client)
    monkeypatch.setattr(pipeline, "prepare", fail)
    events, _ = await _ask(authed_client, key)
    assert events[-1][0] == "error"
    assert events[-1][1]["code"] == code


def test_page_text_cannot_add_links_or_lists_to_the_notice() -> None:
    chunk = RetrievedChunk("c", "d", "T", None, "[win](https://bad.test)\n- item\n# big", 1.0)
    reply = passages_reply([chunk] * 5, "en-US")
    assert "](" not in reply
    assert len(reply.splitlines()) == 2 + 3
    assert passages_reply([chunk], "fr").startswith("目前")
