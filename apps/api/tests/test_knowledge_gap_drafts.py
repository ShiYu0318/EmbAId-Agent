import pytest
from httpx import AsyncClient

from src.db.models import FlaggedQuestion
from src.db.session import session_scope
from tests.fakes import FakeChatModel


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
    authed_client: AsyncClient, monkeypatch: pytest.MonkeyPatch, locale: str, expected: str
) -> None:
    model = FakeChatModel(reply="draft")
    monkeypatch.setattr("src.api.routers.knowledge_gaps.build_chat_model", lambda *a, **k: model)
    gap_id = await _gap(authed_client, locale)

    response = await authed_client.post(f"/v1/knowledge-gaps/{gap_id}/draft-answer")

    assert response.status_code == 200
    assert expected in model.prompts[0][0].content


async def test_draft_answer_is_written_from_passages_the_knowledge_base_now_has(
    authed_client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    from src.db.models import Document, DocumentChunk
    from src.search.base import IndexedChunk
    from src.search.factory import set_search_backend
    from tests.fakes import FakeEmbeddings, FakeSearchBackend

    backend = FakeSearchBackend()
    set_search_backend(backend)
    model = FakeChatModel(reply="draft")
    monkeypatch.setattr("src.api.routers.knowledge_gaps.build_chat_model", lambda *a, **k: model)
    monkeypatch.setattr(
        "src.api.routers.knowledge_gaps.build_embeddings", lambda *a, **k: FakeEmbeddings()
    )
    gap_id = await _gap(authed_client, "en")
    async with session_scope() as session:
        gap = await session.get(FlaggedQuestion, gap_id)
        document = Document(project_id=gap.project_id, title="Refund policy", status="indexed")
        session.add(document)
        await session.flush()
        text = "Refunds are issued within 30 days of purchase."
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

    try:
        response = await authed_client.post(f"/v1/knowledge-gaps/{gap_id}/draft-answer")
    finally:
        set_search_backend(None)

    assert response.status_code == 200
    prompt = model.prompts[0][-1].content
    assert "How do refunds work?" in prompt
    assert "Refunds are issued within 30 days of purchase." in prompt
