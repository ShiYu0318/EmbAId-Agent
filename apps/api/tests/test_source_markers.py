import pytest

from src.rag.markers import SourceMarkerFilter


def _run(tokens: list[str]) -> str:
    stream = SourceMarkerFilter()
    shown = [stream.feed(token) for token in tokens]
    shown.append(stream.finish())
    return "".join(shown)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("根據系辦公告（S2），系辦在中大路。", "根據系辦公告，系辦在中大路。"),
        ("Office hours are 9-5 [S1].", "Office hours are 9-5."),
        ("截止日是 12 月 24 日【S1、S3】。", "截止日是 12 月 24 日。"),
        ("See (S1, S2) for details.", "See for details."),
    ],
)
def test_bracketed_source_ids_are_removed(text: str, expected: str) -> None:
    assert _run([text]) == expected


def test_markers_split_across_tokens_are_removed() -> None:
    shown = _run(["根據公告（", "S", "2", "），電話是 03-422-7151。"])

    assert shown == "根據公告，電話是 03-422-7151。"


def test_ordinary_parentheses_and_model_names_are_kept() -> None:
    text = "支援 Galaxy S2 與 (舊款) 手機 [見附表]，(S 型) 也可以。"

    assert _run(list(text)) == text


def test_an_unclosed_bracket_is_released_at_the_end() -> None:
    assert _run(["電話（分機", " 35200"]) == "電話（分機 35200"
