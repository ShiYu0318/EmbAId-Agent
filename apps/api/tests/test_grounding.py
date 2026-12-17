import pytest

from src.rag.grounding import grounded_query, site_name_from_titles

NCU_TITLES = [
    "教學  - 國立中央大學",
    "校長與副校長  - 國立中央大學",
    "聯絡與交通資訊 - 國立中央大學",
    "國立中央大學  - 國立中央大學",
    "National Central University",
]


def test_the_site_name_is_the_suffix_most_page_titles_share() -> None:
    assert site_name_from_titles(NCU_TITLES) == "國立中央大學"


@pytest.mark.parametrize("separator", [" | ", " – ", " — ", "｜"])
def test_common_title_separators_are_recognized(separator: str) -> None:
    titles = [f"{page}{separator}Lightyear Books" for page in ("Hours", "Returns", "Shipping")]
    assert site_name_from_titles(titles) == "Lightyear Books"


@pytest.mark.parametrize(
    "titles",
    [
        [],
        ["退貨政策", "營業時間", "常見問題"],
        # Two pages are not enough to call a suffix the site's name.
        ["A - 光年書店", "B - 光年書店"],
        # Under half the titles agree.
        ["A - 光年書店", "B - 光年書店", "C - 光年書店", "D", "E", "F", "G"],
    ],
)
def test_no_site_name_without_a_suffix_most_titles_share(titles: list[str]) -> None:
    assert site_name_from_titles(titles) is None


@pytest.mark.parametrize(
    "question",
    ["學校總機電話是多少？", "你們的地址在哪？", "貴校校長是誰？", "本校有幾個學院"],
)
def test_a_question_about_us_names_the_site(question: str) -> None:
    assert grounded_query(question, "國立中央大學") == f"{question}（國立中央大學）"


def test_an_english_question_about_you_names_the_site() -> None:
    assert (
        grounded_query("What is your phone number?", "National Central University")
        == "What is your phone number? (National Central University)"
    )


@pytest.mark.parametrize(
    ("question", "site"),
    [
        # No reference to the site: adding its name would only inflate unrelated matches.
        ("今天台北的天氣如何？", "國立中央大學"),
        ("中央大學醫學院在哪一棟？", "國立中央大學"),
        # Already named.
        ("國立中央大學的學校電話？", "國立中央大學"),
        ("學校總機電話是多少？", None),
        ("Where are you located?", ""),
    ],
)
def test_other_questions_are_left_alone(question: str, site: str | None) -> None:
    assert grounded_query(question, site) == question
