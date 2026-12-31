"""A document answers questions only inside its validity period."""

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import select

from src.db.models import Document, DocumentChunk, Project
from src.db.session import session_scope
from src.rag.validity import usable
from src.search.base import IndexedChunk
from tests.fakes import FakeChatModel, FakeSearchBackend
from tests.test_chat import (  # noqa: F401
    _project_with_key,
    _seed_chunk,
    backend,
    parse_sse,
    stub_providers,
)

NOW = datetime(2027, 1, 15, 12, tzinfo=UTC)


def _iso(**delta: int) -> str:
    return (datetime.now(UTC) + timedelta(**delta)).isoformat()


async def _document_id(project_id: str) -> str:
    async with session_scope() as session:
        found = await session.scalar(select(Document.id).where(Document.project_id == project_id))
    assert found is not None
    return found


async def _patch(client: AsyncClient, document_id: str, **body: Any) -> dict[str, Any]:
    response = await client.patch(f"/v1/documents/{document_id}", json=body)
    assert response.status_code == 200, response.text
    return response.json()


async def _ask(client: AsyncClient, key: str, question: str) -> dict[str, dict]:
    response = await client.post("/v1/chat", json={"message": question}, headers={"X-API-Key": key})
    return dict(parse_sse(response.text))


@pytest.mark.parametrize(
    ("starts", "ends", "expected"),
    [
        (None, None, True),
        (NOW, None, True),
        (NOW + timedelta(seconds=1), None, False),
        (None, NOW, False),
        (None, NOW + timedelta(seconds=1), True),
        (NOW - timedelta(days=1), NOW + timedelta(days=1), True),
    ],
)
async def test_a_period_includes_its_start_and_not_its_end(
    authed_client: AsyncClient, starts: datetime | None, ends: datetime | None, expected: bool
) -> None:
    project_id, _ = await _project_with_key(authed_client)
    async with session_scope() as session:
        session.add(
            Document(project_id=project_id, title="Fees", valid_from=starts, valid_until=ends)
        )
    async with session_scope() as session:
        found = await session.scalar(
            select(Document.id).where(Document.project_id == project_id, usable(NOW))
        )
    assert (found is not None) is expected


@pytest.mark.parametrize("period", [{"valid_from": 1}, {"valid_until": -1}])
async def test_a_document_outside_its_period_is_not_used_in_answers(
    authed_client: AsyncClient,
    backend: FakeSearchBackend,  # noqa: F811
    stub_providers: FakeChatModel,  # noqa: F811
    period: dict[str, int],
) -> None:
    project_id, key = await _project_with_key(authed_client)
    await _seed_chunk(backend, authed_client, project_id)
    document_id = await _document_id(project_id)
    name, days = next(iter(period.items()))

    changed = await _patch(authed_client, document_id, **{name: _iso(days=days)})
    assert changed["in_effect"] is False
    events = await _ask(authed_client, key, "請問退貨政策是什麼？")
    assert events["done"]["answered"] is False
    assert stub_providers.prompts == []

    cleared = await _patch(authed_client, document_id, **{name: None})
    assert (cleared[name], cleared["in_effect"]) == (None, True)
    events = await _ask(authed_client, key, "請問退貨政策是什麼？")
    assert events["done"]["answered"] is True


async def test_an_overview_leaves_out_documents_outside_their_period(
    authed_client: AsyncClient,
    backend: FakeSearchBackend,  # noqa: F811
    stub_providers: FakeChatModel,  # noqa: F811
) -> None:
    project_id, key = await _project_with_key(authed_client)
    now = datetime.now(UTC)
    async with session_scope() as session:
        for title, ends in (("Current fees", None), ("Last year fees", now - timedelta(days=1))):
            document = Document(
                project_id=project_id, title=title, status="ready", valid_until=ends
            )
            session.add(document)
            await session.flush()
            session.add(
                DocumentChunk(
                    document_id=document.id, project_id=project_id, content=title, ordinal=0
                )
            )

    current = await _ask(authed_client, key, "總結《Current fees》")
    past = await _ask(authed_client, key, "總結《Last year fees》")

    assert current["trace"]["evidence_check"] == "document"
    assert past["trace"]["evidence_check"] != "document"


async def test_a_period_is_stored_in_utc_and_other_changes_keep_it(
    authed_client: AsyncClient,
    backend: FakeSearchBackend,  # noqa: F811
) -> None:
    project_id, _ = await _project_with_key(authed_client)
    await _seed_chunk(backend, authed_client, project_id)
    document_id = await _document_id(project_id)

    await _patch(
        authed_client,
        document_id,
        valid_from="2026-01-01T00:00:00+08:00",
        valid_until="2099-01-01T00:00:00+08:00",
    )
    renamed = await _patch(authed_client, document_id, title="Returns")

    assert renamed["title"] == "Returns"
    assert datetime.fromisoformat(renamed["valid_from"]) == datetime(2025, 12, 31, 16, tzinfo=UTC)
    assert datetime.fromisoformat(renamed["valid_until"]) == datetime(2098, 12, 31, 16, tzinfo=UTC)
    listed = await authed_client.get(f"/v1/projects/{project_id}/documents")
    assert listed.json()[0]["valid_from"] == renamed["valid_from"]


async def test_a_period_that_ends_before_it_starts_is_refused(
    authed_client: AsyncClient,
    backend: FakeSearchBackend,  # noqa: F811
) -> None:
    project_id, _ = await _project_with_key(authed_client)
    await _seed_chunk(backend, authed_client, project_id)
    document_id = await _document_id(project_id)
    await _patch(authed_client, document_id, valid_from="2027-02-01T00:00:00Z")

    for ends in ("2027-01-01T00:00:00Z", "2027-02-01T00:00:00Z"):
        response = await authed_client.patch(
            f"/v1/documents/{document_id}", json={"title": "Changed", "valid_until": ends}
        )
        assert (response.status_code, response.json()["detail"]["code"]) == (422, "invalid_period")

    unzoned = await authed_client.patch(
        f"/v1/documents/{document_id}", json={"valid_until": "2027-03-01T00:00:00"}
    )
    assert unzoned.status_code == 422
    detail = (await authed_client.get(f"/v1/documents/{document_id}")).json()
    assert detail["valid_until"] is None
    assert detail["title"] != "Changed"


async def test_unusable_documents_do_not_take_the_places_of_usable_ones(
    authed_client: AsyncClient,
    backend: FakeSearchBackend,  # noqa: F811
    stub_providers: FakeChatModel,  # noqa: F811
) -> None:
    project_id, key = await _project_with_key(authed_client)
    now = datetime.now(UTC)
    chunks = []
    async with session_scope() as session:
        project = await session.get(Project, project_id)
        assert project is not None
        project.retrieval_candidates = 5
        fields: list[dict[str, Any]] = [
            *({"enabled": False} for _ in range(5)),
            *({"valid_until": now - timedelta(days=1)} for _ in range(5)),
            {},
        ]
        for number, field in enumerate(fields):
            document = Document(
                project_id=project_id, title=f"Fees {number}", status="ready", **field
            )
            session.add(document)
            await session.flush()
            chunk = DocumentChunk(
                document_id=document.id, project_id=project_id, content="學費是一萬元", ordinal=0
            )
            session.add(chunk)
            await session.flush()
            chunks.append(
                IndexedChunk(chunk.id, project_id, document.id, chunk.content, [1.0, 0.0])
            )
    await backend.upsert(chunks)

    events = await _ask(authed_client, key, "學費是多少？")

    assert events["done"]["answered"] is True
    assert [item["title"] for item in events["citations"]["items"]] == ["Fees 10"]
