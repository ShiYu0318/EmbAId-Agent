"""A question with tags is answered only from documents carrying all of them."""

import pytest
from httpx import AsyncClient

from src.db.models import Document, DocumentChunk, DocumentTag, Tag
from src.db.session import session_scope
from src.search.base import IndexedChunk
from tests.fakes import FakeChatModel, FakeSearchBackend
from tests.test_chat import (  # noqa: F401
    _project_with_key,
    backend,
    parse_sse,
    stub_providers,
)


async def _add(
    search: FakeSearchBackend, project_id: str, title: str, tags: dict[str, Tag]
) -> None:
    async with session_scope() as session:
        document = Document(project_id=project_id, title=title, status="ready")
        session.add(document)
        await session.flush()
        chunk = DocumentChunk(
            document_id=document.id, project_id=project_id, content=title, ordinal=0
        )
        session.add(chunk)
        session.add_all(DocumentTag(document_id=document.id, tag_id=t.id) for t in tags.values())
        await session.flush()
    await search.upsert([IndexedChunk(chunk.id, project_id, document.id, title, [1.0, 0.0])])


@pytest.fixture
async def key(
    authed_client: AsyncClient,
    backend: FakeSearchBackend,  # noqa: F811
    stub_providers: FakeChatModel,  # noqa: F811
) -> str:
    project_id, raw_key = await _project_with_key(authed_client)
    fees, staff = Tag(project_id=project_id, name="fees"), Tag(project_id=project_id, name="staff")
    async with session_scope() as session:
        session.add_all([fees, staff])
    await _add(backend, project_id, "Untagged page", {})
    await _add(backend, project_id, "Public fees", {"fees": fees})
    await _add(backend, project_id, "Staff fees", {"fees": fees, "staff": staff})
    return raw_key


async def _ask(client: AsyncClient, key: str, question: str, tags: list[str]) -> dict[str, dict]:
    response = await client.post(
        "/v1/chat", json={"message": question, "tags": tags}, headers={"X-API-Key": key}
    )
    assert response.status_code == 200, response.text
    return dict(parse_sse(response.text))


@pytest.mark.parametrize(
    ("tags", "titles"),
    [
        ([], {"Untagged page", "Public fees", "Staff fees"}),
        (["fees"], {"Public fees", "Staff fees"}),
        (["fees", "staff"], {"Staff fees"}),
    ],
)
async def test_only_documents_with_every_tag_are_used(
    authed_client: AsyncClient,
    stub_providers: FakeChatModel,  # noqa: F811
    key: str,
    tags: list[str],
    titles: set[str],
) -> None:
    events = await _ask(authed_client, key, "How much is it?", tags)

    prompt = stub_providers.prompts[-1][-1].content
    assert {t for t in ("Untagged page", "Public fees", "Staff fees") if t in prompt} == titles
    assert events["done"]["answered"] is True


async def test_an_unknown_tag_finds_nothing(
    authed_client: AsyncClient,
    stub_providers: FakeChatModel,  # noqa: F811
    key: str,
) -> None:
    events = await _ask(authed_client, key, "How much is it?", ["fees", "nope"])
    assert events["done"]["answered"] is False
    assert stub_providers.prompts == []


async def test_a_document_without_the_tag_cannot_be_summarized(
    authed_client: AsyncClient, key: str
) -> None:
    allowed = await _ask(authed_client, key, "總結《Staff fees》", ["staff"])
    refused = await _ask(authed_client, key, "總結《Untagged page》", ["staff"])
    assert allowed["trace"]["evidence_check"] == "document"
    assert refused["trace"]["evidence_check"] != "document"
    cited = {item["title"] for item in refused["citations"]["items"]}
    assert "Untagged page" not in cited

    # Only one document carries both tags, so "this document" can mean only that one.
    single = await _ask(authed_client, key, "What is this document about?", ["staff"])
    assert {item["title"] for item in single["citations"]["items"]} == {"Staff fees"}


@pytest.mark.parametrize("tags", [[""], ["x" * 81], ["x"] * 11])
async def test_tags_have_limits(authed_client: AsyncClient, key: str, tags: list[str]) -> None:
    response = await authed_client.post(
        "/v1/chat", json={"message": "Hi", "tags": tags}, headers={"X-API-Key": key}
    )
    assert response.status_code == 422
