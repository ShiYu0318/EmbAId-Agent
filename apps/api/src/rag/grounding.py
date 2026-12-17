"""Tell the reranker who "us" is.

Visitors on a site ask "學校總機電話是多少？" or "What are your hours?", never naming the
site. A cross-encoder cannot link "學校" or "your" to the university or shop its passages
describe, so it scores the right passage near zero and the answer is refused (0.012 for the
NCU contact page, 0.989 once the question says 中央大學). Naming the site in such questions
fixes that; questions that do not refer to the site are left alone so unrelated passages
gain nothing.
"""

import re
from collections import Counter
from collections.abc import Iterable

# "Page - Site", "Page | Site", "Page – Site", "Page｜Site".
_TITLE_SEPARATOR = re.compile(r"\s+[-|–—]\s+|\s*｜\s*")
_MIN_TITLES = 3
_MIN_SHARE = 0.5

_ABOUT_US = re.compile(
    r"學校|本校|貴校|你們|妳們|您們|貴公司|本公司|貴單位|本站|這個網站|這間|這所"
    r"|\b(?:you|your|yours|you're|you've)\b",
    re.IGNORECASE,
)
_CJK = re.compile(r"[㐀-鿿]")


def site_name_from_titles(titles: Iterable[str]) -> str | None:
    """The suffix most page titles share ("教學 - 國立中央大學" -> "國立中央大學"), if any."""
    titles = [title.strip() for title in titles if title and title.strip()]
    suffixes = Counter(
        parts[-1].strip()
        for title in titles
        if len(parts := _TITLE_SEPARATOR.split(title)) > 1 and parts[-1].strip()
    )
    if not suffixes:
        return None
    name, count = suffixes.most_common(1)[0]
    if count < _MIN_TITLES or count / len(titles) < _MIN_SHARE:
        return None
    return name


def grounded_query(question: str, site_name: str | None) -> str:
    """The question with the site named, when it refers to the site without naming it."""
    if not site_name or site_name in question or not _ABOUT_US.search(question):
        return question
    if _CJK.search(question):
        return f"{question}（{site_name}）"
    return f"{question} ({site_name})"
