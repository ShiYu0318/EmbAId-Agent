"""Conversations go when the owner says so: after a number of days, or for one visitor."""

from datetime import UTC, datetime, timedelta

from httpx import AsyncClient
from sqlalchemy import select

from src import retention
from src.db.models import (
    ContactRequest,
    Conversation,
    FlaggedQuestion,
    Message,
    WebhookDelivery,
    WebhookEndpoint,
)
from src.db.session import session_scope

NOW = datetime(2026, 12, 28, 12, tzinfo=UTC)


async def new_project(client: AsyncClient, days: int | None = None) -> str:
    created = (await client.post("/v1/projects", json={"name": "KB"})).json()
    if days is not None:
        url = f"/v1/projects/{created['id']}"
        updated = await client.patch(url, json={"conversation_retention_days": days})
        assert updated.json()["conversation_retention_days"] == days
    return str(created["id"])


async def talk(
    project_id: str, age_days: float, *, reply_days: float | None = None, visitor: str | None = None
) -> str:
    """A conversation last active ``age_days`` ago, whose answer may be newer than that says."""
    active = NOW - timedelta(days=age_days)
    replied = active if reply_days is None else NOW - timedelta(days=reply_days)
    async with session_scope() as session:
        conversation = Conversation(
            project_id=project_id, visitor_id=visitor, started_at=active, last_message_at=active
        )
        session.add(conversation)
        await session.flush()
        message = Message(
            conversation_id=conversation.id, role="assistant", content="a", created_at=replied
        )
        endpoint = WebhookEndpoint(project_id=project_id, url="https://example.com", secret="s")
        session.add_all([message, endpoint])
        await session.flush()
        session.add_all(
            [
                ContactRequest(
                    project_id=project_id,
                    conversation_id=conversation.id,
                    message_id=message.id,
                    question_text="q",
                    contact="visitor@example.com",
                ),
                WebhookDelivery(
                    endpoint_id=endpoint.id,
                    event="contact_request.created",
                    payload={"conversation_id": conversation.id, "question": "q"},
                ),
            ]
        )
        return conversation.id


async def left() -> set[str]:
    """The conversations that remain; everything that quotes one has to go with it."""
    async with session_scope() as session:
        kept = set((await session.scalars(select(Conversation.id))).all())
        assert set((await session.scalars(select(Message.conversation_id))).all()) == kept
        assert set((await session.scalars(select(ContactRequest.conversation_id))).all()) == kept
        payloads = (await session.scalars(select(WebhookDelivery.payload))).all()
        assert {payload["conversation_id"] for payload in payloads} == kept
        return kept


async def test_only_expired_conversations_are_deleted(authed_client: AsyncClient) -> None:
    month = await new_project(authed_client, days=30)
    forever = await new_project(authed_client)
    await talk(month, 31)
    kept = {
        await talk(month, 29),
        # Continued before last_message_at was kept up to date.
        await talk(month, 40, reply_days=5),
        await talk(forever, 4000),
    }
    async with session_scope() as session:
        session.add(FlaggedQuestion(project_id=month, question_text="q", normalized_text="q"))

    assert await retention.delete_expired(NOW) == 1

    assert await left() == kept
    assert await retention.delete_expired(NOW) == 0
    async with session_scope() as session:
        assert len((await session.scalars(select(FlaggedQuestion))).all()) == 1


async def test_more_than_one_batch(authed_client: AsyncClient, monkeypatch: object) -> None:
    monkeypatch.setattr(retention, "BATCH", 2)  # type: ignore[attr-defined]
    project_id = await new_project(authed_client, days=1)
    for _ in range(5):
        await talk(project_id, 3)
    assert await retention.delete_expired(NOW) == 5
    assert await left() == set()


async def test_the_period_can_be_cleared_and_has_bounds(authed_client: AsyncClient) -> None:
    project_id = await new_project(authed_client, days=30)
    url = f"/v1/projects/{project_id}"
    assert (
        await authed_client.patch(url, json={"conversation_retention_days": 0})
    ).status_code == 422
    cleared = await authed_client.patch(url, json={"conversation_retention_days": None})
    assert cleared.json()["conversation_retention_days"] is None
    kept = await talk(project_id, 4000)
    assert await retention.delete_expired(NOW) == 0
    assert await left() == {kept}


async def test_one_visitor_is_forgotten(authed_client: AsyncClient) -> None:
    mine, other = await new_project(authed_client), await new_project(authed_client)
    await talk(mine, 1, visitor="users/42")
    await talk(mine, 2, visitor="users/42")
    kept = {
        await talk(mine, 1, visitor="users/4"),
        await talk(mine, 1),
        await talk(other, 1, visitor="users/42"),
    }

    url = f"/v1/projects/{mine}/visitors/users/42"
    deleted = await authed_client.delete(url)

    assert deleted.json() == {"conversations": 2}
    assert await left() == kept
    assert (await authed_client.delete(url)).json() == {"conversations": 0}


async def test_deleting_one_conversation_takes_its_deliveries(authed_client: AsyncClient) -> None:
    project_id = await new_project(authed_client)
    gone, kept = await talk(project_id, 1), await talk(project_id, 1)
    assert (await authed_client.delete(f"/v1/conversations/{gone}")).status_code == 204
    assert await left() == {kept}
