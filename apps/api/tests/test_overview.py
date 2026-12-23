"""Whole-document requests are answered from the document, not from search (#270)."""

import pytest
from httpx import AsyncClient

from src.db.models import Document, DocumentChunk
from src.db.session import session_scope
from src.rag.overview import overview_request
from tests.fakes import FakeChatModel, FakeSearchBackend
from tests.test_chat import (  # noqa: F401
    _project_with_key,
    backend,
    parse_sse,
    stub_providers,
)


@pytest.mark.parametrize(
    ("question", "name"),
    [
        ("這份文件在講什麼？", ""),
        ("請幫我總結這篇文章", ""),
        ("總結一下《入學指南》", "入學指南"),
        ("「住宿手冊」這份文件主要在說什麼", "住宿手冊"),
        ("《入學指南》的重點是什麼？", "入學指南"),
        ("Summarize this document.", ""),
        ("What is the paper about?", ""),
        ("Can you summarise “Returns policy”?", "Returns policy"),
        ('What are the key points of the "Staff handbook" document?', "Staff handbook"),
    ],
)
def test_whole_document_requests(question: str, name: str) -> None:
    assert overview_request(question) == name


@pytest.mark.parametrize(
    "question",
    [
        "總結這份文件的退款規定",
        "這份文件要寄到哪裡？",
        "申請需要哪些文件？",
        "What is this about?",
        "What is the document fee about to become?",
        "Summarize the refund rules in this document",
        "Where do I submit this document?",
        "你們在講什麼",
    ],
)
def test_questions_about_details_are_left_to_retrieval(question: str) -> None:
    assert overview_request(question) is None


async def _add(project_id: str, title: str, passages: list[str], enabled: bool = True) -> None:
    async with session_scope() as session:
        document = Document(project_id=project_id, title=title, status="ready", enabled=enabled)
        session.add(document)
        await session.flush()
        session.add_all(
            DocumentChunk(
                document_id=document.id, project_id=project_id, content=text, ordinal=ordinal
            )
            for ordinal, text in enumerate(passages)
        )


async def _ask(client: AsyncClient, key: str, question: str) -> dict[str, dict]:
    response = await client.post(
        "/v1/chat", json={"message": question}, headers={"X-API-Key": key}
    )
    return dict(parse_sse(response.text))


LONG = [f"第 {n} 段內容。" for n in range(30)]


async def test_the_opening_and_the_conclusion_are_the_evidence(
    authed_client: AsyncClient,
    backend: FakeSearchBackend,  # noqa: F811
    stub_providers: FakeChatModel,  # noqa: F811
) -> None:
    project_id, key = await _project_with_key(authed_client)
    passages = [*LONG[:20], "## 結論\n\n總之就是要提早申請。", *LONG[21:]]
    await _add(project_id, "入學指南（115 學年度）", passages)
    await _add(project_id, "住宿手冊", ["別的內容"])

    events = await _ask(authed_client, key, "總結《入學指南》")
    prompt = stub_providers.prompts[-1][-1].content

    assert events["trace"]["evidence_check"] == "document"
    assert events["done"] == {"answered": True, "confidence": None, "flagged": False}
    assert "第 0 段內容" in prompt and "提早申請" in prompt
    assert "別的內容" not in prompt
    assert prompt.count("<source ") == 6
    assert {item["title"] for item in events["citations"]["items"]} == {"入學指南（115 學年度）"}


@pytest.mark.parametrize(
    ("question", "titles"),
    [
        ("這份文件在講什麼？", ["入學指南", "住宿手冊"]),
        ("總結《指南》", ["入學指南", "選課指南"]),
        ("總結《不存在的文件》", ["入學指南"]),
    ],
)
async def test_an_unclear_document_falls_back_to_retrieval(
    authed_client: AsyncClient,
    backend: FakeSearchBackend,  # noqa: F811
    stub_providers: FakeChatModel,  # noqa: F811
    question: str,
    titles: list[str],
) -> None:
    project_id, key = await _project_with_key(authed_client)
    for title in titles:
        await _add(project_id, title, ["內容"])
    events = await _ask(authed_client, key, question)
    assert events["trace"]["evidence_check"] != "document"
    assert events["trace"]["rewritten_query"]


async def test_other_projects_and_disabled_documents_stay_out(
    authed_client: AsyncClient,
    backend: FakeSearchBackend,  # noqa: F811
    stub_providers: FakeChatModel,  # noqa: F811
) -> None:
    other, _ = await _project_with_key(authed_client)
    project_id, key = await _project_with_key(authed_client)
    await _add(other, "機密文件", ["別人的內容"])
    await _add(project_id, "停用文件", ["停用的內容"], enabled=False)

    for question in ("總結《機密文件》", "總結《停用文件》", "這份文件在講什麼？"):
        events = await _ask(authed_client, key, question)
        assert events["trace"]["evidence_check"] != "document"
        assert events["done"]["answered"] is False
