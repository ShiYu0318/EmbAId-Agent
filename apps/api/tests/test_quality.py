"""Saved questions are asked again, and a run says what changed since the one before."""

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from httpx import AsyncClient
from sqlalchemy import func, select

from src import quality
from src.db.models import (
    Conversation,
    Document,
    FlaggedQuestion,
    Project,
    QualityResult,
    QualityRun,
)
from src.db.session import session_scope
from src.ingestion import runtime
from tests.fakes import FakeChatModel, FakeEmbeddings, FakeSearchBackend
from tests.test_chat import _project_with_key, _seed_chunk

RETURNS = "請問退貨政策是什麼？"


class Setup:
    def __init__(self) -> None:
        self.search = FakeSearchBackend()
        self.model = FakeChatModel(reply="三十天內可以免費退貨 [S1]。")

    def nothing_found(self) -> None:
        self.search.vector_results = []
        self.search.lexical_results = []


@pytest.fixture
def rag() -> Iterator[Setup]:
    setup = Setup()
    runtime.set_overrides(
        search_backend=setup.search, embeddings=FakeEmbeddings(), chat_model=setup.model
    )
    yield setup
    runtime.clear_overrides()


@pytest.fixture
async def project_id(authed_client: AsyncClient, rag: Setup) -> str:
    project_id, _ = await _project_with_key(authed_client)
    await _seed_chunk(rag.search, authed_client, project_id)
    return project_id


async def document(project_id: str, title: str | None = None) -> str:
    async with session_scope() as session:
        if title is not None:
            session.add(Document(project_id=project_id, title=title, status="ready"))
            await session.flush()
        query = select(Document.id).where(Document.project_id == project_id)
        found = await session.scalar(query.where(Document.title == (title or "退貨政策")))
        assert found
        return found


async def save(client: AsyncClient, project_id: str, question: str, **body: Any) -> dict[str, Any]:
    response = await client.post(
        f"/v1/projects/{project_id}/quality-cases", json={"question": question, **body}
    )
    assert response.status_code == 201, response.text
    return response.json()


async def run(client: AsyncClient, project_id: str) -> dict[str, Any]:
    started = await client.post(f"/v1/projects/{project_id}/quality-runs")
    assert started.status_code == 202, started.text
    # Without a queue the run ends before the test client gets its response.
    return (await client.get(f"/v1/quality-runs/{started.json()['id']}")).json()


async def test_a_run_checks_the_outcome_and_the_source(
    authed_client: AsyncClient, project_id: str
) -> None:
    returns = await document(project_id)
    shipping = await document(project_id, "運送方式")
    await save(authed_client, project_id, RETURNS, document_id=returns)
    await save(authed_client, project_id, "退貨要多久？", document_id=shipping)
    await save(authed_client, project_id, "可以退貨嗎？", expected="refuse")
    await save(authed_client, project_id, "怎麼退貨？")

    detail = await run(authed_client, project_id)

    assert (detail["status"], detail["error"]) == ("done", None)
    assert (detail["passed"], detail["total"]) == (2, 4)
    assert [(r["question"], r["passed"], r["reason"]) for r in detail["results"]] == [
        (RETURNS, True, None),
        ("退貨要多久？", False, "wrong_source"),
        ("可以退貨嗎？", False, "answered"),
        ("怎麼退貨？", True, None),
    ]
    first = detail["results"][0]
    assert first["answer"] == "三十天內可以免費退貨[1]。"
    assert first["sources"] == [{"document_id": returns, "title": "退貨政策"}]
    assert first["change"] is None and detail["compared_with"] is None
    assert detail["settings"]["documents"] == 2


async def test_a_run_leaves_no_conversation_and_no_knowledge_gap(
    authed_client: AsyncClient, project_id: str, rag: Setup
) -> None:
    rag.nothing_found()
    await save(authed_client, project_id, "沒有答案的問題", expected="refuse")

    detail = await run(authed_client, project_id)

    assert detail["passed"] == 1
    async with session_scope() as session:
        assert await session.scalar(select(func.count(Conversation.id))) == 0
        assert await session.scalar(select(func.count(FlaggedQuestion.id))) == 0


async def test_a_run_shows_what_changed_since_the_last_finished_one(
    authed_client: AsyncClient, project_id: str, rag: Setup
) -> None:
    await save(authed_client, project_id, RETURNS)
    await save(authed_client, project_id, "可以退貨嗎？", expected="refuse")
    first = await run(authed_client, project_id)
    rag.nothing_found()
    await authed_client.patch(f"/v1/projects/{project_id}", json={"confidence_threshold": 0.8})
    await save(authed_client, project_id, "新的問題", expected="refuse")

    second = await run(authed_client, project_id)

    assert second["compared_with"]["id"] == first["id"]
    assert [(r["change"], r["reason"]) for r in second["results"]] == [
        ("broken", "refused"),
        ("fixed", None),
        ("new", None),
    ]
    assert second["results"][0]["previous_answer"] == first["results"][0]["answer"]
    assert first["settings"]["confidence_threshold"] != 0.8
    assert second["settings"]["confidence_threshold"] == 0.8

    # Any two runs can be compared, in either order.
    back = await authed_client.get(
        f"/v1/quality-runs/{first['id']}", params={"compare_to": second["id"]}
    )
    assert [r["change"] for r in back.json()["results"]] == ["fixed", "broken"]
    runs = (await authed_client.get(f"/v1/projects/{project_id}/quality-runs")).json()
    assert [item["id"] for item in runs] == [second["id"], first["id"]]


async def test_deleting_the_expected_document_fails_the_question(
    authed_client: AsyncClient, project_id: str
) -> None:
    shipping = await document(project_id, "運送方式")
    await save(authed_client, project_id, RETURNS, document_id=shipping)
    async with session_scope() as session:
        await session.delete(await session.get(Document, shipping))

    [result] = (await run(authed_client, project_id))["results"]

    assert (result["passed"], result["reason"]) == (False, "source_missing")
    assert result["expected_title"] == "運送方式"


async def test_a_run_stops_when_the_provider_keeps_failing(
    authed_client: AsyncClient, project_id: str, rag: Setup, monkeypatch: pytest.MonkeyPatch
) -> None:
    def unreachable(*args: Any, **kwargs: Any) -> Any:
        raise httpx.ConnectError("a message that may quote the question")

    monkeypatch.setattr(rag.model, "astream", unreachable)
    for number in range(5):
        await save(authed_client, project_id, f"退貨問題 {number}")

    detail = await run(authed_client, project_id)

    assert (detail["status"], detail["error"]) == ("failed", "provider_unreachable")
    assert len(detail["results"]) == quality.MAX_FAILURES_IN_A_ROW
    assert "quote" not in str(detail)


async def test_an_internal_error_ends_the_run(
    authed_client: AsyncClient, project_id: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def broken(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("index file is missing")

    monkeypatch.setattr(quality.pipeline, "prepare", broken)
    await save(authed_client, project_id, RETURNS)

    detail = await run(authed_client, project_id)

    assert (detail["status"], detail["error"], detail["results"]) == ("failed", "internal", [])


async def test_only_one_run_at_a_time_until_its_process_is_gone(
    authed_client: AsyncClient, project_id: str
) -> None:
    await save(authed_client, project_id, RETURNS)
    async with session_scope() as session:
        active = QualityRun(project_id=project_id, status="running")
        session.add(active)
        await session.flush()
        active_id = active.id
    url = f"/v1/projects/{project_id}/quality-runs"
    assert (await authed_client.post(url)).status_code == 409

    async with session_scope() as session:
        stored = await session.get(QualityRun, active_id)
        assert stored is not None
        stored.updated_at = datetime.now(UTC) - quality.STALE_AFTER - timedelta(minutes=1)

    assert (await authed_client.post(url)).status_code == 202
    closed = (await authed_client.get(f"/v1/quality-runs/{active_id}")).json()
    assert (closed["status"], closed["error"]) == ("failed", "interrupted")


async def test_a_job_delivered_twice_asks_once(authed_client: AsyncClient, project_id: str) -> None:
    await save(authed_client, project_id, RETURNS)
    detail = await run(authed_client, project_id)

    await quality.run_quality({}, detail["id"])

    async with session_scope() as session:
        assert await session.scalar(select(func.count(QualityResult.id))) == 1


async def test_old_runs_are_dropped(
    authed_client: AsyncClient, project_id: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(quality, "KEPT_RUNS", 2)
    await save(authed_client, project_id, RETURNS)
    ids = []
    for age in (3, 2, 1):
        detail = await run(authed_client, project_id)
        ids.append(detail["id"])
        async with session_scope() as session:
            stored = await session.get(QualityRun, detail["id"])
            assert stored is not None
            stored.created_at = datetime.now(UTC) - timedelta(hours=age)

    runs = (await authed_client.get(f"/v1/projects/{project_id}/quality-runs")).json()

    assert [item["id"] for item in runs] == [ids[2], ids[1]]
    async with session_scope() as session:
        assert await session.scalar(select(func.count(QualityResult.id))) == 2


async def test_what_a_test_set_refuses(
    authed_client: AsyncClient, project_id: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    url = f"/v1/projects/{project_id}/quality-cases"
    empty = await authed_client.post(f"/v1/projects/{project_id}/quality-runs")
    assert empty.status_code == 400

    returns = await document(project_id)
    other = await authed_client.post("/v1/projects", json={"name": "Other"})
    foreign = await document(other.json()["id"], "別的專案")
    await save(authed_client, project_id, RETURNS)

    async def refused(**body: Any) -> int:
        return (await authed_client.post(url, json=body)).status_code

    assert await refused(question="  ") == 422
    assert await refused(question=f" {RETURNS} ") == 409
    assert await refused(question="?", document_id=foreign) == 404
    assert await refused(question="?", document_id=returns, expected="refuse") == 400
    monkeypatch.setattr(quality, "MAX_CASES", 1)
    assert await refused(question="另一題") == 409


async def test_a_deleted_question_stays_in_old_runs(
    authed_client: AsyncClient, project_id: str
) -> None:
    case = await save(authed_client, project_id, RETURNS)
    detail = await run(authed_client, project_id)

    assert (await authed_client.delete(f"/v1/quality-cases/{case['id']}")).status_code == 204

    cases = await authed_client.get(f"/v1/projects/{project_id}/quality-cases")
    assert cases.json() == []
    kept = (await authed_client.get(f"/v1/quality-runs/{detail['id']}")).json()
    assert [(r["question"], r["case_id"]) for r in kept["results"]] == [(RETURNS, None)]


async def test_a_run_cannot_be_compared_with_another_projects(
    authed_client: AsyncClient, project_id: str
) -> None:
    await save(authed_client, project_id, RETURNS)
    detail = await run(authed_client, project_id)
    async with session_scope() as session:
        project = await session.get(Project, project_id)
        assert project is not None
        other = Project(org_id=project.org_id, name="Other")
        session.add(other)
        await session.flush()
        foreign = QualityRun(project_id=other.id, status="done")
        session.add(foreign)
        await session.flush()
        foreign_id = foreign.id

    response = await authed_client.get(
        f"/v1/quality-runs/{detail['id']}", params={"compare_to": foreign_id}
    )

    assert response.status_code == 404
