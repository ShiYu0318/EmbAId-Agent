import pytest

from src.rag.markers import CitationMarkers, strip_citations


def _run(tokens: list[str], passages: int = 6, inline: bool = True) -> tuple[str, list[int]]:
    stream = CitationMarkers(passages, inline=inline)
    shown = [stream.feed(token) for token in tokens]
    shown.append(stream.finish())
    return "".join(shown), stream.cited


@pytest.mark.parametrize(
    ("text", "expected", "cited"),
    [
        ("系辦在中大路 [S2]。", "系辦在中大路[1]。", [1]),
        ("根據系辦公告（S2），系辦在中大路。", "根據系辦公告[1]，系辦在中大路。", [1]),
        ("截止日是 12 月 24 日【S1、S3】。", "截止日是 12 月 24 日[1][2]。", [0, 2]),
        # Numbers follow the first use, so the list under the answer starts at 1.
        ("B [S3]. A [S1]. B [S3][S1].", "B[1]. A[2]. B[1][2].", [2, 0]),
        # What small models write without being asked to.
        ("每週一到五 [1]。", "每週一到五[1]。", [0]),
        ("Closed on Sunday [S1, 2].", "Closed on Sunday[1][2].", [0, 1]),
        # Ids of passages that do not exist lead nowhere.
        ("Open daily [S9].", "Open daily.", []),
        ("Open daily [S1][S9].", "Open daily[1].", [0]),
    ],
)
def test_source_ids_become_citation_numbers(text: str, expected: str, cited: list[int]) -> None:
    assert _run([text]) == (expected, cited)
    assert _run(list(text)) == (expected, cited)


@pytest.mark.parametrize(
    "text",
    [
        "支援 Galaxy S2 與 (舊款) 手機 [見附表]，(S 型) 也可以。",
        "步驟 (1) 填表，(2) 繳費。",
        "依據 [2024] 年公告辦理。",
        "取出 items[1] 的值",
        "Use `x = [1]` here",
        "請看 [1](https://example.com/a)",
        "第 [12] 條",
    ],
)
def test_text_that_only_looks_like_a_marker_is_kept(text: str) -> None:
    assert _run([text]) == (text, [])
    assert _run(list(text)) == (text, [])


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("根據系辦公告（S2），系辦在中大路。", "根據系辦公告，系辦在中大路。"),
        ("Office hours are 9-5 [S1].", "Office hours are 9-5."),
        ("See (S1, S2) for details.", "See for details."),
        ("每週一到五 [1]。", "每週一到五 [1]。"),
    ],
)
def test_ids_are_removed_when_inline_citations_are_off(text: str, expected: str) -> None:
    assert _run(list(text), inline=False)[0] == expected


def test_an_unclosed_bracket_is_released_at_the_end() -> None:
    assert _run(["電話（分機", " 35200"])[0] == "電話（分機 35200"
    assert _run(["see [S"])[0] == "see [S"


def test_an_earlier_answer_loses_its_numbers() -> None:
    assert strip_citations("七天內可退貨[1][2]。之後收費 [3]。") == "七天內可退貨。之後收費。"
