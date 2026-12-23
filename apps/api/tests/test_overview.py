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


@pytest.mark.parametrize(
    ("question", "title"),
    [
        ("登山安全指南這份文件在講什麼？", "登山安全指南.pdf"),
        ("請問登山安全指南在講什麼？", "登山安全指南.pdf"),
        ("幫我總結登山安全指南的重點", "登山安全指南.pdf"),
        ("安全指南這份文件的重點是什麼？", "登山安全指南.pdf"),
        ("What is the Safety Guide about?", "Safety Guide.pdf"),
        ("Summarize the Safety Guide", "Safety Guide.pdf"),
        ("What is the safety document about?", "Safety Guide.pdf"),
    ],
)
async def test_a_title_without_quotes_names_the_document(
    authed_client: AsyncClient,
    backend: FakeSearchBackend,  # noqa: F811
    stub_providers: FakeChatModel,  # noqa: F811
    question: str,
    title: str,
) -> None:
    project_id, key = await _project_with_key(authed_client)
    await _add(project_id, title, ["要找的內容"])
    await _add(project_id, "會員手冊.pdf", ["別的內容"])

    events = await _ask(authed_client, key, question)

    assert events["trace"]["evidence_check"] == "document"
    assert {item["title"] for item in events["citations"]["items"]} == {title}


@pytest.mark.parametrize(
    "question",
    ["介紹退款", "退款在講什麼？", "總結退款規定的例外", "What is the refund about?"],
)
async def test_a_word_from_a_title_does_not_name_the_document(
    authed_client: AsyncClient,
    backend: FakeSearchBackend,  # noqa: F811
    stub_providers: FakeChatModel,  # noqa: F811
    question: str,
) -> None:
    project_id, key = await _project_with_key(authed_client)
    await _add(project_id, "退款規定.pdf", ["內容"])
    await _add(project_id, "Refund rules.pdf", ["內容"])
    events = await _ask(authed_client, key, question)
    assert events["trace"]["evidence_check"] != "document"
    assert events["trace"]["rewritten_query"]


async def test_an_unnamed_document_is_asked_for(
    authed_client: AsyncClient,
    backend: FakeSearchBackend,  # noqa: F811
    stub_providers: FakeChatModel,  # noqa: F811
) -> None:
    project_id, key = await _project_with_key(authed_client)
    long_title = "二〇二七年春季登山活動" * 5 + ".pdf"
    await _add(project_id, "入學指南.pdf", ["入學的內容"])
    await _add(project_id, "住宿手冊 | 學務處「宿舍」", ["住宿的內容"])
    await _add(project_id, long_title, ["活動的內容"])
    await _add(project_id, "停用文件", ["停用的內容"], enabled=False)

    events = await _ask(authed_client, key, "這份文件在講什麼？")

    assert events["done"] == {"answered": True, "confidence": None, "flagged": False}
    assert events["citations"]["items"] == []
    assert "哪一份文件" in events["token"]["text"]
    assert not stub_providers.prompts
    gaps = await authed_client.get(f"/v1/projects/{project_id}/knowledge-gaps")
    assert gaps.json() == []

    # Each choice is a complete question, so tapping it answers from that document.
    choices = events["quick_replies"]["items"]
    assert len(choices) == 3 and all(len(choice) <= 40 for choice in choices)
    titles = ["入學指南.pdf", "住宿手冊 | 學務處「宿舍」", long_title]
    for choice in choices:
        answered = await _ask(authed_client, key, choice)
        assert answered["trace"]["evidence_check"] == "document"
        titles.remove(answered["citations"]["items"][0]["title"])
    assert titles == []


async def test_many_documents_are_not_listed(
    authed_client: AsyncClient,
    backend: FakeSearchBackend,  # noqa: F811
    stub_providers: FakeChatModel,  # noqa: F811
) -> None:
    project_id, key = await _project_with_key(authed_client)
    for number in range(5):
        await _add(project_id, f"文件{number}", ["內容"])
    events = await _ask(authed_client, key, "What is this document about?")
    assert "Which document" in events["token"]["text"]
    assert "quick_replies" not in events


async def test_the_conversation_can_tell_which_document_is_meant(
    authed_client: AsyncClient,
    backend: FakeSearchBackend,  # noqa: F811
    stub_providers: FakeChatModel,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def rewrite(model: object, question: str, history: object) -> str:
        return "入學指南在講什麼？" if history else question

    monkeypatch.setattr("src.rag.pipeline.rewrite_query", rewrite)
    project_id, key = await _project_with_key(authed_client)
    await _add(project_id, "入學指南.pdf", ["入學的內容"])
    await _add(project_id, "住宿手冊.pdf", ["住宿的內容"])

    first = await _ask(authed_client, key, "總結《入學指南》")
    response = await authed_client.post(
        "/v1/chat",
        json={
            "message": "這份文件在講什麼？",
            "conversation_id": first["conversation"]["conversation_id"],
        },
        headers={"X-API-Key": key},
    )
    events = dict(parse_sse(response.text))
    assert events["trace"]["evidence_check"] == "document"
    assert events["citations"]["items"][0]["title"] == "入學指南.pdf"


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
