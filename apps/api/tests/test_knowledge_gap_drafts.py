from collections.abc import Iterator

import pytest
from httpx import AsyncClient

from src.db.models import Document, DocumentChunk, FlaggedQuestion
from src.db.session import session_scope
from src.search.base import IndexedChunk
from src.search.factory import set_search_backend
from tests.fakes import FakeChatModel, FakeEmbeddings, FakeSearchBackend

REFUND_FACT = "Refunds are issued within 30 days of purchase."


@pytest.fixture
def backend(monkeypatch: pytest.MonkeyPatch) -> Iterator[FakeSearchBackend]:
    search = FakeSearchBackend()
    set_search_backend(search)
    monkeypatch.setattr(
        "src.api.routers.knowledge_gaps.build_embeddings", lambda *a, **k: FakeEmbeddings()
    )
    yield search
    set_search_backend(None)


@pytest.fixture
def model(monkeypatch: pytest.MonkeyPatch) -> FakeChatModel:
    fake = FakeChatModel(reply="draft")
    monkeypatch.setattr("src.api.routers.knowledge_gaps.build_chat_model", lambda *a, **k: fake)
    return fake


async def _seed_passage(backend: FakeSearchBackend, gap_id: str, text: str = REFUND_FACT) -> None:
    async with session_scope() as session:
        gap = await session.get(FlaggedQuestion, gap_id)
        document = Document(project_id=gap.project_id, title="Refund policy", status="indexed")
        session.add(document)
        await session.flush()
        chunk = DocumentChunk(
            document_id=document.id, project_id=gap.project_id, content=text, ordinal=0
        )
        session.add(chunk)
        await session.commit()
        await backend.upsert(
            [
                IndexedChunk(
                    chunk_id=chunk.id,
                    project_id=gap.project_id,
                    document_id=document.id,
                    text=text,
                    embedding=FakeEmbeddings().embed_query(text),
                )
            ]
        )


def _score_passages(monkeypatch: pytest.MonkeyPatch, score: float) -> None:
    async def scored(query: str, chunks: list, trace: object, **_: object) -> list:
        for chunk in chunks:
            chunk.rerank_score = score
        return chunks

    monkeypatch.setattr("src.api.routers.knowledge_gaps.rerank", scored)


async def _gap(client: AsyncClient, locale: str) -> str:
    project = await client.post(
        "/v1/projects", json={"name": "KB", "chat_provider": "openai", "default_locale": locale}
    )
    async with session_scope() as session:
        gap = FlaggedQuestion(
            project_id=project.json()["id"],
            question_text="How do refunds work?",
            normalized_text="how do refunds work",
        )
        session.add(gap)
        await session.commit()
        return gap.id


@pytest.mark.parametrize(
    ("locale", "expected"), [("en", "Answer in English"), ("zh-TW", "繁體中文")]
)
async def test_draft_answer_follows_the_project_locale(
    authed_client: AsyncClient,
    backend: FakeSearchBackend,
    model: FakeChatModel,
    locale: str,
    expected: str,
) -> None:
    gap_id = await _gap(authed_client, locale)
    await _seed_passage(backend, gap_id)

    response = await authed_client.post(f"/v1/knowledge-gaps/{gap_id}/draft-answer")

    assert response.status_code == 200
    assert expected in model.prompts[0][0].content


async def test_draft_answer_is_written_from_passages_the_knowledge_base_now_has(
    authed_client: AsyncClient, backend: FakeSearchBackend, model: FakeChatModel
) -> None:
    gap_id = await _gap(authed_client, "en")
    await _seed_passage(backend, gap_id)

    response = await authed_client.post(f"/v1/knowledge-gaps/{gap_id}/draft-answer")

    assert response.status_code == 200
    prompt = model.prompts[0][-1].content
    assert "How do refunds work?" in prompt
    assert REFUND_FACT in prompt


@pytest.mark.parametrize(
    ("locale", "language", "placeholder"),
    [
        ("zh-TW", "請以繁體中文撰寫", "【待補充："),
        ("en", "Write the draft in English", "[To fill in:"),
    ],
)
async def test_the_draft_request_ends_with_its_language_and_no_invention_rule(
    authed_client: AsyncClient,
    backend: FakeSearchBackend,
    model: FakeChatModel,
    locale: str,
    language: str,
    placeholder: str,
) -> None:
    # Small local models follow the last instruction they read, not the system prompt.
    gap_id = await _gap(authed_client, locale)
    await _seed_passage(backend, gap_id)

    await authed_client.post(f"/v1/knowledge-gaps/{gap_id}/draft-answer")

    request = model.prompts[0][-1].content
    closing = request.rsplit("How do refunds work?", 1)[1]
    assert language in closing
    assert placeholder in closing


@pytest.mark.parametrize(("locale", "placeholder"), [("zh-TW", "【待補充"), ("en", "[To fill in")])
async def test_without_a_relevant_passage_the_draft_is_a_template_not_a_guess(
    authed_client: AsyncClient,
    backend: FakeSearchBackend,
    model: FakeChatModel,
    monkeypatch: pytest.MonkeyPatch,
    locale: str,
    placeholder: str,
) -> None:
    # A gap exists because the knowledge base had too little to answer; a model asked to
    # write anyway invents details (#225).
    gap_id = await _gap(authed_client, locale)
    await _seed_passage(backend, gap_id, "地科中心誠徵工讀生 1 名。")
    _score_passages(monkeypatch, 0.02)

    response = await authed_client.post(f"/v1/knowledge-gaps/{gap_id}/draft-answer")

    assert response.status_code == 200
    assert model.prompts == []
    draft = response.json()["draft_answer"]
    assert placeholder in draft
    assert "工讀生" not in draft


async def test_passages_that_clear_the_answer_threshold_are_drafted_from(
    authed_client: AsyncClient,
    backend: FakeSearchBackend,
    model: FakeChatModel,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gap_id = await _gap(authed_client, "en")
    await _seed_passage(backend, gap_id)
    _score_passages(monkeypatch, 0.9)

    await authed_client.post(f"/v1/knowledge-gaps/{gap_id}/draft-answer")

    assert REFUND_FACT in model.prompts[0][-1].content


@pytest.mark.parametrize("answer", ["Refunds take 【待補充：天數】 days.", "[To fill in: days]"])
async def test_an_answer_with_a_blank_left_is_not_approved(
    authed_client: AsyncClient, answer: str
) -> None:
    gap_id = await _gap(authed_client, "zh-TW")

    response = await authed_client.post(
        f"/v1/knowledge-gaps/{gap_id}/approve", json={"answer": answer}
    )

    assert response.status_code == 400
    async with session_scope() as session:
        assert (await session.get(FlaggedQuestion, gap_id)).status != "resolved"


async def test_the_draft_reranks_a_question_about_us_as_about_the_site(
    authed_client: AsyncClient,
    backend: FakeSearchBackend,
    model: FakeChatModel,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gap_id = await _gap(authed_client, "zh-TW")
    await _seed_passage(backend, gap_id)
    async with session_scope() as session:
        gap = await session.get(FlaggedQuestion, gap_id)
        gap.question_text = "你們的退貨政策是什麼？"
        for page in ("營業時間", "門市地址", "會員方案"):
            session.add(Document(project_id=gap.project_id, title=f"{page} - 光年書店"))
        await session.commit()
    seen: list[str] = []

    async def recording(query: str, chunks: list, trace: object, **_: object) -> list:
        seen.append(query)
        return chunks

    monkeypatch.setattr("src.api.routers.knowledge_gaps.rerank", recording)

    await authed_client.post(f"/v1/knowledge-gaps/{gap_id}/draft-answer")

    assert seen == ["你們的退貨政策是什麼？（光年書店）"]


async def _resolved_gap(client: AsyncClient) -> str:
    gap_id = await _gap(client, "zh-TW")
    response = await client.post(
        f"/v1/knowledge-gaps/{gap_id}/approve", json={"answer": "Refunds take 30 days."}
    )
    assert response.status_code == 200
    return gap_id


async def test_a_resolved_gap_is_not_published_twice(authed_client: AsyncClient) -> None:
    gap_id = await _resolved_gap(authed_client)

    again = await authed_client.post(
        f"/v1/knowledge-gaps/{gap_id}/approve", json={"answer": "Refunds take 30 days."}
    )

    assert again.status_code == 409
    from sqlalchemy import func, select

    async with session_scope() as session:
        gap = await session.get(FlaggedQuestion, gap_id)
        count = await session.scalar(
            select(func.count()).select_from(Document).where(Document.project_id == gap.project_id)
        )
    assert count == 1


async def test_a_resolved_gap_is_not_redrafted(
    authed_client: AsyncClient, model: FakeChatModel
) -> None:
    gap_id = await _resolved_gap(authed_client)

    response = await authed_client.post(f"/v1/knowledge-gaps/{gap_id}/draft-answer")

    assert response.status_code == 409
    assert model.prompts == []
    async with session_scope() as session:
        assert (await session.get(FlaggedQuestion, gap_id)).status == "resolved"
