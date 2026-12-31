"""Open knowledge gaps are asked again once the content has changed."""

from collections.abc import Iterator
from typing import Any

import httpx
import pytest
from httpx import AsyncClient
from sqlalchemy import func, select

from src import gaps
from src.config import get_settings
from src.db.models import Document, FlaggedQuestion
from src.db.session import session_scope
from src.ingestion import jobs, runtime
from src.search.base import SearchHit
from src.search.factory import set_search_backend
from tests.fakes import FakeChatModel, FakeEmbeddings, FakeSearchBackend


class Search(FakeSearchBackend):
    """Finds a passage only by a word it shares with the question, and counts the questions."""

    def __init__(self) -> None:
        super().__init__()
        self.asked: list[str] = []

    async def vector_search(self, *args: Any, **kwargs: Any) -> list[SearchHit]:
        return []

    async def lexical_search(
        self, project_id: str, query: str, limit: int, **options: Any
    ) -> list[SearchHit]:
        self.asked.append(query)
        words = {word for word in query.lower().replace("?", "").split() if len(word) > 4}
        return [
            hit
            for hit in self._scored(project_id, 100)
            if words & set(self.chunks[hit.chunk_id].text.lower().replace(".", "").split())
        ]


@pytest.fixture
def search() -> Iterator[Search]:
    fake = Search()
    set_search_backend(fake)
    runtime.set_overrides(
        search_backend=fake, embeddings=FakeEmbeddings(), chat_model=FakeChatModel()
    )
    yield fake
    runtime.clear_overrides()
    set_search_backend(None)


@pytest.fixture
async def project_id(authed_client: AsyncClient, search: Search) -> str:
    project = await authed_client.post("/v1/projects", json={"name": "KB"})
    return project.json()["id"]


async def open_gap(project_id: str, question: str, count: int = 1, **values: Any) -> str:
    async with session_scope() as session:
        gap = FlaggedQuestion(
            project_id=project_id,
            question_text=question,
            normalized_text=question,
            occurrence_count=count,
            **values,
        )
        session.add(gap)
        await session.flush()
        return gap.id


async def read(gap_id: str) -> FlaggedQuestion:
    async with session_scope() as session:
        gap = await session.get(FlaggedQuestion, gap_id)
        assert gap is not None
        return gap


async def upload(client: AsyncClient, project_id: str, text: str) -> str:
    response = await client.post(
        f"/v1/projects/{project_id}/documents/upload",
        files={"file": ("notes.txt", text.encode(), "text/plain")},
    )
    assert response.status_code == 201
    return response.json()["document_id"]


async def test_new_content_marks_the_questions_it_answers(
    authed_client: AsyncClient, project_id: str
) -> None:
    parking = await open_gap(project_id, "Where is parking?")
    refund = await open_gap(project_id, "Is a refund possible?")

    await upload(authed_client, project_id, "Visitors find parking behind the library.")

    listed = (await authed_client.get(f"/v1/projects/{project_id}/knowledge-gaps")).json()
    found = {item["id"]: item for item in listed}
    assert found[parking]["answerable_at"] is not None
    # The owner settles it: nothing leaves the list by itself.
    assert found[parking]["status"] == "open"
    assert found[refund]["answerable_at"] is None and found[refund]["checked_at"] is not None
    # Asking again is not a visitor asking.
    assert found[parking]["occurrence_count"] == found[refund]["occurrence_count"] == 1
    assert len(listed) == 2

    resolved = await authed_client.post(f"/v1/knowledge-gaps/{parking}/resolve")
    assert resolved.json()["status"] == "resolved"
    async with session_scope() as session:
        assert await session.scalar(select(func.count(Document.id))) == 1


async def test_unchanged_content_asks_nothing(
    authed_client: AsyncClient, project_id: str, search: Search
) -> None:
    document_id = await upload(authed_client, project_id, "The library opens at nine.")
    await open_gap(project_id, "Where is parking?")
    await upload(authed_client, project_id, "Lunch is served daily.")
    asked = len(search.asked)
    assert asked

    await jobs.ingest_document({}, document_id)
    await jobs.dispatch_gap_recheck(project_id)

    assert len(search.asked) == asked


async def test_a_batch_is_followed_by_one_check(
    authed_client: AsyncClient, project_id: str, search: Search, monkeypatch: pytest.MonkeyPatch
) -> None:
    checks: list[str] = []

    async def dispatch(project_id: str, *, everything: bool = False) -> None:
        checks.append(project_id)

    ids = [await upload(authed_client, project_id, f"Page number {n}.") for n in range(3)]
    monkeypatch.setattr(jobs, "dispatch_gap_recheck", dispatch)
    async with session_scope() as session:
        for document in await session.scalars(select(Document)):
            document.status = "pending"
            document.content_hash = None

    for document_id in ids:
        await jobs.ingest_document({}, document_id)
    assert checks == [project_id]

    await jobs.reindex_project({}, project_id)
    assert checks == [project_id] * 2


async def test_the_most_asked_questions_come_first_up_to_the_limit(
    authed_client: AsyncClient,
    project_id: str,
    search: Search,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("GAP_RECHECK_LIMIT", "2")
    get_settings.cache_clear()
    await open_gap(project_id, "rarely asked", 1)
    await open_gap(project_id, "often asked", 9)
    await open_gap(project_id, "sometimes asked", 4)
    await open_gap(project_id, "already settled", 20, status="resolved")

    await upload(authed_client, project_id, "Unrelated.")
    assert search.asked == ["often asked", "sometimes asked"]

    # The rest is asked after the next change instead of the same two again.
    await gaps.recheck({}, project_id)
    assert search.asked[2:] == ["rarely asked"]

    monkeypatch.setenv("GAP_RECHECK_LIMIT", "0")
    get_settings.cache_clear()
    await upload(authed_client, project_id, "Something else.")
    assert len(search.asked) == 3


async def test_the_owner_can_check_again_at_any_time(
    authed_client: AsyncClient, project_id: str, search: Search
) -> None:
    gap_id = await open_gap(project_id, "Where is parking?")
    await upload(authed_client, project_id, "Unrelated.")
    asked = len(search.asked)

    started = await authed_client.post(f"/v1/projects/{project_id}/knowledge-gaps/recheck")

    assert (started.status_code, started.json()) == (202, {"questions": 1})
    assert len(search.asked) == asked + 1
    assert (await read(gap_id)).answerable_at is None


async def test_a_visitor_who_is_declined_again_reopens_the_doubt(
    authed_client: AsyncClient, project_id: str
) -> None:
    from src.db.models import Project
    from src.rag.pipeline import flag_question

    gap_id = await open_gap(project_id, "Where is parking?")
    await upload(authed_client, project_id, "Visitors find parking behind the library.")
    assert (await read(gap_id)).answerable_at is not None

    async with session_scope() as session:
        project = await session.get(Project, project_id)
        assert project is not None
        await flag_question(session, project, "Where is parking?")

    gap = await read(gap_id)
    assert (gap.occurrence_count, gap.answerable_at) == (2, None)


async def test_a_provider_failure_leaves_the_questions_for_the_next_check(
    authed_client: AsyncClient,
    project_id: str,
    search: Search,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    gap_id = await open_gap(project_id, "Where is parking?")
    prepare = gaps.pipeline.prepare

    async def unreachable(*args: Any, **kwargs: Any) -> Any:
        raise httpx.ConnectError("Where is parking? could not be sent")

    monkeypatch.setattr(gaps.pipeline, "prepare", unreachable)
    document_id = await upload(authed_client, project_id, "Visitors find parking here.")

    # The document is indexed all the same, and the visitor's text is not logged.
    document = (await authed_client.get(f"/v1/documents/{document_id}")).json()
    assert document["status"] == "ready"
    assert "Where is parking" not in caplog.text
    assert (await read(gap_id)).checked_at is None

    monkeypatch.setattr(gaps.pipeline, "prepare", prepare)
    assert await gaps.recheck({}, project_id) == 1


async def test_two_checks_at_once_ask_each_question_once(
    authed_client: AsyncClient, project_id: str, search: Search
) -> None:
    gap_id = await open_gap(project_id, "Where is parking?")
    seen = await read(gap_id)

    first = await gaps._claim(seen, jobs.utcnow())
    second = await gaps._claim(seen, jobs.utcnow())

    assert (first, second) == (True, False)
