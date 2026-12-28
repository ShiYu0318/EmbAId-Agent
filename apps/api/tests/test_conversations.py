"""How the conversation history reads a stored trace: answering model and duration."""

import pytest
from httpx import AsyncClient

from src.api.routers.conversations import _chat_model, _duration_ms, _thinking_ms
from src.rag.types import RetrievalTrace
from tests.fakes import FakeChatModel, FakeSearchBackend
from tests.test_chat import (  # noqa: F401
    _project_with_key,
    backend,
    parse_sse,
    stub_providers,
)

CHAT = "anthropic/claude-sonnet-5"


def _direct_trace() -> dict:
    """Small talk answered without retrieval: only the route and generate timings."""
    trace = RetrievalTrace(
        original_query="Hello!",
        route="direct",
        route_method="rule",
        chat_model=CHAT,
        embedding_model="openai/text-embedding-3-small",
        timings_ms={"route": 0.4, "generate": 812.3},
    )
    return trace.as_dict()


def _adaptive_trace(answered: bool) -> dict:
    """Two retrieval rounds; each round also keeps its own timings under ``rounds``."""
    trace = RetrievalTrace(
        original_query="What did Sukayo get after the storm?",
        rewritten_query="What did Sukayo get after the storm?",
        confidence_score=0.9 if answered else 0.1,
        confidence_threshold=0.35,
        answered=answered,
        refusal_reason=None if answered else "low_confidence",
        chat_model=CHAT,
        timings_ms={
            "rewrite": 0.1,
            "embed": 20.0,
            "search": 10.0,
            "fuse": 0.5,
            "load": 4.4,
            "rerank": 60.0,
            "reformulate": 300.0,
            "retry": 95.0,
            **({"generate": 900.0} if answered else {}),
        },
        rounds=[
            {
                "round": 1,
                "timings_ms": {"embed": 20.0, "search": 10.0, "rerank": 60.0},
            },
            {
                "round": 2,
                "timings_ms": {"embed": 18.0, "search": 9.0, "rerank": 30.0, "rerank_query": 25.0},
            },
        ],
    )
    return trace.as_dict()


def test_direct_route_trace() -> None:
    trace = _direct_trace()

    assert trace["confidence_score"] is None
    assert _chat_model(trace) == CHAT
    assert _duration_ms(trace) == pytest.approx(812.7)


def test_adaptive_trace_counts_the_retry_once() -> None:
    trace = _adaptive_trace(answered=True)

    assert _chat_model(trace) == CHAT
    # Top-level stages only: a round's own timings are already inside "retry".
    assert _duration_ms(trace) == pytest.approx(1390.0)


def test_adaptive_refusal_names_no_answering_model() -> None:
    trace = _adaptive_trace(answered=False)

    assert _chat_model(trace) is None
    assert _duration_ms(trace) == pytest.approx(490.0)


@pytest.mark.parametrize("trace", [None, {}, {"timings_ms": {}}, {"timings_ms": "broken"}])
def test_missing_timings_have_no_duration(trace: dict | None) -> None:
    assert _duration_ms(trace) is None
    assert _chat_model(trace) is None


def test_thinking_time_leaves_out_writing_the_answer() -> None:
    trace = {"timings_ms": {"route": 1.0, "rerank": 1800.0, "generate": 9000.0}}

    assert _thinking_ms(trace) == pytest.approx(1801.0)
    assert _duration_ms(trace) == pytest.approx(10801.0)


def test_thinking_time_of_a_refusal_is_the_whole_duration() -> None:
    trace = {"timings_ms": {"route": 1.0, "rerank": 1800.0}}

    assert _thinking_ms(trace) == _duration_ms(trace)
    assert _thinking_ms(None) is None


def test_thinking_time_includes_waiting_for_the_first_token() -> None:
    trace = {
        "timings_ms": {"route": 1.0, "rerank": 1800.0, "generate": 9000.0},
        "first_token_ms": 6200.0,
    }

    assert _thinking_ms(trace) == pytest.approx(8001.0)


async def test_a_follow_up_moves_the_conversation_to_the_top(
    authed_client: AsyncClient,
    backend: FakeSearchBackend,  # noqa: F811
    stub_providers: FakeChatModel,  # noqa: F811
) -> None:
    project_id, raw_key = await _project_with_key(authed_client)
    headers = {"X-API-Key": raw_key}

    async def ask(message: str, conversation_id: str | None = None) -> str:
        response = await authed_client.post(
            "/v1/chat",
            json={"message": message, "conversation_id": conversation_id},
            headers=headers,
        )
        return str(dict(parse_sse(response.text))["conversation"]["conversation_id"])

    async def listed() -> list[dict]:
        response = await authed_client.get("/v1/conversations", params={"project_id": project_id})
        return response.json()["items"]

    first = await ask("第一位訪客")
    second = await ask("第二位訪客")
    assert [item["id"] for item in await listed()] == [second, first]

    await ask("再問一題", first)

    items = await listed()
    assert [item["id"] for item in items] == [first, second]
    assert items[0]["last_message_at"] > items[0]["started_at"]
