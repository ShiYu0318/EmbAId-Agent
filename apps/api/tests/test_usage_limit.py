"""A project's answers stop when its tokens for the month are used up."""

from datetime import UTC, datetime
from typing import Any

import pytest
from httpx import AsyncClient

from src import usage
from src.db.models import TokenUsage
from src.db.session import session_scope
from tests.fakes import FakeChatModel, FakeSearchBackend
from tests.test_chat import (  # noqa: F401
    _project_with_key,
    _seed_chunk,
    backend,
    parse_sse,
    stub_providers,
)
from tests.test_webhook_events import (  # noqa: F401
    Receiver,
    file_database,
    receiver,
    subscribe,
)


async def ask(client: AsyncClient, key: str) -> Any:
    return await client.post(
        "/v1/chat", json={"message": "請問退貨政策是什麼？"}, headers={"X-API-Key": key}
    )


async def used(client: AsyncClient, project_id: str) -> dict[str, Any]:
    return (await client.get(f"/v1/projects/{project_id}/usage")).json()


@pytest.fixture
async def shop(
    authed_client: AsyncClient,
    backend: FakeSearchBackend,  # noqa: F811
    stub_providers: FakeChatModel,  # noqa: F811
) -> tuple[str, str]:
    """A project whose every answer uses 100 tokens for its text."""
    stub_providers.usage = (80, 20)
    project_id, key = await _project_with_key(authed_client)
    await _seed_chunk(backend, authed_client, project_id)
    return project_id, key


async def test_answers_stop_at_the_limit(
    authed_client: AsyncClient,
    shop: tuple[str, str],
    receiver: Receiver,  # noqa: F811
) -> None:
    from src import events

    project_id, key = shop
    await subscribe(project_id, "usage.limit_reached")
    url = f"/v1/projects/{project_id}"
    assert (await ask(authed_client, key)).status_code == 200
    first = await used(authed_client, project_id)
    spent = first["prompt_tokens"] + first["completion_tokens"]
    assert spent >= 100
    assert (first["monthly_token_limit"], first["limit_reached"]) == (None, False)

    # The second answer passes the limit: it is finished, and the third is not started.
    await authed_client.patch(url, json={"monthly_token_limit": spent + 1})
    assert "done" in dict(parse_sse((await ask(authed_client, key)).text))
    refused = await ask(authed_client, key)
    assert refused.status_code == 403
    assert refused.json()["detail"]["code"] == "usage_limit_reached"
    assert (await used(authed_client, project_id))["limit_reached"] is True
    assert (await ask(authed_client, key)).status_code == 403
    await events.finish()
    assert receiver.named("usage.limit_reached") == [
        {
            "project_id": project_id,
            "month": usage.current_month(),
            "monthly_token_limit": spent + 1,
        }
    ]

    cleared = await authed_client.patch(url, json={"monthly_token_limit": None})
    assert cleared.json()["monthly_token_limit"] is None
    assert (await ask(authed_client, key)).status_code == 200


async def test_deleting_conversations_gives_no_tokens_back(
    authed_client: AsyncClient, shop: tuple[str, str]
) -> None:
    project_id, key = shop
    events = dict(parse_sse((await ask(authed_client, key)).text))
    before = await used(authed_client, project_id)

    conversation_id = events["conversation"]["conversation_id"]
    assert (await authed_client.delete(f"/v1/conversations/{conversation_id}")).status_code == 204

    assert await used(authed_client, project_id) == before
    assert before["prompt_tokens"] > 0


async def test_a_failed_answer_counts(
    authed_client: AsyncClient,
    shop: tuple[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from langchain_core.messages import AIMessageChunk

    async def astream(*args: Any, **kwargs: Any) -> Any:
        yield AIMessageChunk(
            content="可以",
            usage_metadata={"input_tokens": 80, "output_tokens": 1, "total_tokens": 81},
        )
        raise TimeoutError

    monkeypatch.setattr(FakeChatModel, "astream", astream)
    project_id, key = shop

    assert "error" in dict(parse_sse((await ask(authed_client, key)).text))

    assert (await used(authed_client, project_id))["prompt_tokens"] >= 80


async def test_counting_starts_again_each_month(shop: tuple[str, str]) -> None:
    project_id, _ = shop
    async with session_scope() as session:
        session.add(
            TokenUsage(project_id=project_id, month="2020-01", prompt_tokens=5, completion_tokens=5)
        )
        await session.flush()
        assert await usage.this_month(session, project_id) == (0, 0)
        # Only the tokens that pass the limit announce it.
        assert await usage.record(session, project_id, 10, 6, 0) is False
        assert await usage.record(session, project_id, 10, 0, 4) is True
        assert await usage.record(session, project_id, 10, 1, 0) is False
        assert await usage.this_month(session, project_id) == (7, 4)


def test_next_month() -> None:
    assert usage.next_month(datetime(2026, 12, 28, tzinfo=UTC)) == datetime(2027, 1, 1, tzinfo=UTC)
    assert usage.next_month(datetime(2026, 11, 1, tzinfo=UTC)) == datetime(2026, 12, 1, tzinfo=UTC)
    assert usage.next_month(datetime(2027, 1, 31, tzinfo=UTC)) == datetime(2027, 2, 1, tzinfo=UTC)
