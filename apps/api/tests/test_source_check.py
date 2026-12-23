"""A source id is corrected only when the passages leave no doubt (#288)."""

import pytest
from httpx import AsyncClient
from sqlalchemy import select

from src.db.models import DocumentChunk
from src.db.session import session_scope
from src.rag.markers import CitationMarkers
from src.rag.support import SourceCheck
from tests.fakes import FakeChatModel, FakeSearchBackend
from tests.test_chat import (  # noqa: F401
    _project_with_key,
    _seed_chunk,
    backend,
    parse_sse,
    stub_providers,
)

HANDBOOK = (
    "四人帳篷每日租金 150 元，押金 1,000 元。\n睡袋每日租金 80 元，押金 500 元。\n"
    "領隊須在七十二小時內提交報告。"
)
STOCK = (
    "品項: 四人帳篷; 總數: 12; 可借數量: 9; 存放位置: A 櫃\n"
    "品項: 睡袋; 總數: 30; 可借數量: 22; 存放位置: B 櫃"
)
PLAN = "合歡群峰領隊：周以安\n裝備組長：陳柏睿\n安全講習 8,000 元"
PASSAGES = [HANDBOOK, STOCK, PLAN]


def _cited(text: str, passages: list[str] = PASSAGES) -> tuple[str, list[int]]:
    results = []
    for tokens in ([text], list(text)):
        markers = CitationMarkers(len(passages), check=SourceCheck(passages))
        shown = "".join(markers.feed(token) for token in tokens) + markers.finish()
        results.append((shown, markers.cited))
    assert results[0] == results[1]
    return results[0]


@pytest.mark.parametrize(
    ("text", "expected", "cited"),
    [
        ("睡袋一天租金是 80 元 [S2]。", "睡袋一天租金是 80 元[1]。", [0]),
        ("合歡群峰的領隊是周以安 [S1]。", "合歡群峰的領隊是周以安[1]。", [2]),
        # The marker may follow the full stop, and names its source before stating the fact.
        ("睡袋一天租金是 80 元。[S2]", "睡袋一天租金是 80 元。[1]", [0]),
        ("根據裝備庫存表，睡袋租金是 80 元 [S2]。", "根據裝備庫存表，睡袋租金是 80 元[1]。", [0]),
        # An English answer about Chinese pages shares only the figure.
        ("Safety training costs NT$8,000 [S1].", "Safety training costs NT$8,000[1].", [2]),
        # The right id is already there, so the wrong one goes.
        ("睡袋一天租金是 80 元 [S1][S2]。", "睡袋一天租金是 80 元[1]。", [0]),
        # Each sentence is judged on its own.
        (
            "睡袋在 B 櫃，可借數量 22 個 [S2]。\n睡袋每日租金 80 元 [S2]。",
            "睡袋在 B 櫃，可借數量 22 個[1]。\n睡袋每日租金 80 元[2]。",
            [1, 0],
        ),
    ],
)
def test_a_wrong_source_is_replaced(text: str, expected: str, cited: list[int]) -> None:
    assert _cited(text) == (expected, cited)


@pytest.mark.parametrize(
    ("text", "cited"),
    [
        ("睡袋一天租金是 80 元 [S1]。", [0]),
        # Nothing to compare, or too little.
        ("根據會員手冊 [S2]，請洽社辦。", [1]),
        ("可以 [S2]。", [1]),
        ("The leader has to hand in a report [S2].", [1]),
        # Both passages contribute to the sentence.
        ("睡袋每日租金 80 元，可借數量 22 個，存放位置 B 櫃 [S1][S2]。", [0, 1]),
    ],
)
def test_other_sources_stay_as_written(text: str, cited: list[int]) -> None:
    assert _cited(text)[1] == cited


def test_passages_that_say_the_same_are_not_told_apart() -> None:
    assert _cited("睡袋一天租金是 80 元 [S3]。", [HANDBOOK, HANDBOOK, PLAN])[1] == [2]
    assert _cited("睡袋一天租金是 80 元 [S1]。", [HANDBOOK])[1] == [0]


async def test_the_chat_cites_the_passage_that_holds_the_fact(
    authed_client: AsyncClient,
    backend: FakeSearchBackend,  # noqa: F811
    stub_providers: FakeChatModel,  # noqa: F811
) -> None:
    project_id, key = await _project_with_key(authed_client)
    await _seed_chunk(backend, authed_client, project_id)
    await _seed_chunk(backend, authed_client, project_id)
    async with session_scope() as session:
        chunks = (await session.scalars(select(DocumentChunk))).all()
        for chunk, content in zip(chunks, (HANDBOOK, STOCK), strict=True):
            chunk.content = content
        handbook = chunks[0].id

    # One of the two ids is wrong, whichever order the passages are in.
    for source_id in ("S1", "S2"):
        stub_providers.reply = f"睡袋每日租金是 80 元 [{source_id}]。"
        response = await authed_client.post(
            "/v1/chat", json={"message": "睡袋租金多少？"}, headers={"X-API-Key": key}
        )
        events = dict(parse_sse(response.text))
        assert [item["chunk_id"] for item in events["citations"]["items"]] == [handbook]
