"""Numbered citations: what [n] in an answer refers to (#264, #265, #266)."""

import pytest
from httpx import AsyncClient

from src.config import get_settings
from src.db.models import Document, DocumentChunk
from src.db.session import session_scope
from src.rag.figures import unsupported_figures
from src.search.base import IndexedChunk
from tests.fakes import FakeChatModel, FakeSearchBackend
from tests.test_chat import (  # noqa: F401
    _project_with_key,
    backend,
    parse_sse,
    stub_providers,
)

PAGES = ["退貨期限是 7 天。", "運費是 120 元。", "門市每天營業到晚上九點。"]


async def _seed(search: FakeSearchBackend, project_id: str) -> None:
    async with session_scope() as session:
        document = Document(project_id=project_id, title="購物須知", status="ready")
        session.add(document)
        await session.flush()
        for ordinal, content in enumerate(PAGES):
            location = {"page": ordinal + 1, "page_end": ordinal + 1, "start": 0, "end": 5}
            chunk = DocumentChunk(
                document_id=document.id,
                project_id=project_id,
                content=content,
                ordinal=ordinal,
                meta=location if ordinal else {},
            )
            session.add(chunk)
            await session.flush()
            await search.upsert(
                [IndexedChunk(chunk.id, project_id, document.id, content, [0.0] * 8)]
            )


async def _ask(client: AsyncClient, key: str, conversation: str | None = None) -> dict[str, dict]:
    response = await client.post(
        "/v1/chat",
        json={"message": "退貨和運費怎麼算？", "conversation_id": conversation},
        headers={"X-API-Key": key},
    )
    events = parse_sse(response.text)
    text = "".join(data["text"] for name, data in events if name == "token")
    return {**dict(events), "text": text}


@pytest.fixture
async def key(
    authed_client: AsyncClient,
    backend: FakeSearchBackend,  # noqa: F811
    stub_providers: FakeChatModel,  # noqa: F811
) -> str:
    project_id, raw_key = await _project_with_key(authed_client)
    await _seed(backend, project_id)
    return raw_key


async def test_only_cited_passages_are_listed_in_the_order_of_their_numbers(
    authed_client: AsyncClient,
    stub_providers: FakeChatModel,  # noqa: F811
    key: str,
) -> None:
    stub_providers.reply = "運費 120 元 [S2]。七天內可退 [S1][S7]。"
    events = await _ask(authed_client, key)

    assert events["text"] == "運費 120 元[1]。七天內可退[2]。"
    items = events["citations"]["items"]
    assert [item["snippet"] for item in items] == [PAGES[1], PAGES[0]]
    assert [item["page"] for item in items] == [2, None]  # the second was indexed without pages
    messages = await authed_client.get(
        f"/v1/conversations/{events['conversation']['conversation_id']}"
    )
    stored = messages.json()["messages"][-1]
    assert stored["content"] == events["text"]
    assert stored["citations"] == {"items": items}


async def test_an_answer_without_ids_still_lists_what_it_was_given(
    authed_client: AsyncClient,
    stub_providers: FakeChatModel,  # noqa: F811
    key: str,
) -> None:
    stub_providers.reply = "七天內可以退貨。"
    events = await _ask(authed_client, key)
    assert len(events["citations"]["items"]) == len(PAGES)


async def test_inline_citations_can_be_turned_off(
    authed_client: AsyncClient,
    stub_providers: FakeChatModel,  # noqa: F811
    key: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("INLINE_CITATIONS_ENABLED", "false")
    get_settings.cache_clear()
    stub_providers.reply = "七天內可以退貨 [S1]。"
    events = await _ask(authed_client, key)

    assert events["text"] == "七天內可以退貨。"
    assert len(events["citations"]["items"]) == len(PAGES)
    assert "never add citations" in stub_providers.prompts[-1][0].content


async def test_the_next_question_does_not_see_the_old_numbers(
    authed_client: AsyncClient,
    stub_providers: FakeChatModel,  # noqa: F811
    key: str,
) -> None:
    stub_providers.reply = "運費 120 元 [S2]。"
    first = await _ask(authed_client, key)
    await _ask(authed_client, key, first["conversation"]["conversation_id"])
    assert "運費 120 元。" in [message.content for message in stub_providers.prompts[-1]]


async def test_a_figure_the_cited_passage_lacks_is_kept_for_the_owner(
    authed_client: AsyncClient,
    stub_providers: FakeChatModel,  # noqa: F811
    key: str,
) -> None:
    stub_providers.reply = "運費是 150 元 [S2]。退貨期限是 7 天 [S1]。"
    events = await _ask(authed_client, key)

    assert "checks" not in events["citations"]
    conversation = await authed_client.get(
        f"/v1/conversations/{events['conversation']['conversation_id']}"
    )
    assert conversation.json()["messages"][-1]["citations"]["checks"] == [
        {"sentence": "運費是 150 元。", "citations": [1], "figures": ["150"]}
    ]


@pytest.mark.parametrize(
    ("answer", "passage"),
    [
        ("中心在 1995 年 2 月成立[1]。", "成立於民國八十四年二月"),
        ("民國 115 年開始[1]。", "自 2026 年起"),
        ("有 3 間討論室[1]。", "三間研究討論室"),
        ("Founded in February 1995 with 3 rooms[1].", "opened 1995-02 with three rooms"),
        ("The fee is $1,200.50[1].", "收費 1200.5 元"),
        ("開到 17:00[1]。", "08:00-17:00"),
        ("補助 35000 元[1]。", "補助三萬五千元"),
        ("1. 先填表[1]\n2. 再繳費[1]", "先填表，再繳費"),
        ("第１０條[1]。", "第 10 條"),
    ],
)
def test_the_same_figure_written_another_way_is_not_flagged(answer: str, passage: str) -> None:
    assert unsupported_figures(answer, {1: passage}) == []


def test_only_cited_sentences_are_checked_against_all_their_passages() -> None:
    passages = {1: "費用 100 元", 2: "期限 30 天"}
    assert unsupported_figures("費用 100 元、期限 30 天[1][2]。", passages) == []
    assert unsupported_figures("大約 999 人。", passages) == []
    found = unsupported_figures("It costs 100.5 dollars[1]. It lasts 31 days[2].", passages)
    assert [(item["citations"], item["figures"]) for item in found] == [
        ([1], ["100.5"]),
        ([2], ["31"]),
    ]
