"""Find figures in an answer that the passages it cites do not contain (#266).

Comparing embeddings of a sentence and its passage was measured first and dropped: a changed
number scored the same as the right one on every model tried, and most models could not even
tell the cited page from another page (tools/support_eval). Figures can be compared exactly.
Dates, prices, limits and counts are also what a wrong answer harms people with most.
"""

import re
import unicodedata

_NUMBER = re.compile(r"\d+(?:[.,]\d+)*")
_DIGITS = {c: i for i, c in enumerate("零一二三四五六七八九")} | {"〇": 0, "兩": 2, "两": 2}
_UNITS = {"十": 10, "百": 100, "千": 1000}
_CHINESE_NUMBER = re.compile("[零〇一二兩两三四五六七八九十百千萬万]+")
_COUNTS = "zero one two three four five six seven eight nine ten eleven twelve"
_ORDINALS = "first second third fourth fifth sixth seventh eighth ninth tenth"
_MONTHS = (
    "january february march april may june july august september october november december"
)
_WORDS: dict[str, set[str]] = {}
for _names, _start in ((_COUNTS, 0), (_ORDINALS, 1), (_MONTHS, 1)):
    for _value, _name in enumerate(_names.split(), start=_start):
        _WORDS.setdefault(_name, set()).add(str(_value))
_WORD = re.compile(r"[a-z]+")
ROC_OFFSET = 1911
_MARKER = re.compile(r"\[\d{1,2}\]")
_SENTENCE = re.compile(r"[^。！？!?\n]+?(?:[。！？!?\n]+|(?<!\d)\.(?=\s|$)|$)(?:\s*\[\d{1,2}\])*")


def _normal(number: str) -> str:
    """The same figure however it is written: 08 -> 8, 1,200 -> 1200, 2.50 -> 2.5."""
    if re.fullmatch(r"\d{1,3}(?:,\d{3})+(?:\.\d+)?", number):
        number = number.replace(",", "")
    whole, dot, fraction = number.partition(".")
    fraction = fraction.rstrip("0") if fraction.isdigit() else fraction
    return (whole.lstrip("0") or "0") + (dot + fraction if fraction else "")


def _chinese(text: str) -> int:
    """The value of 八十四, 二〇二六 or 三千五百."""
    if not any(char in _UNITS or char in "萬万" for char in text):
        return int("".join(str(_DIGITS[char]) for char in text))
    total = section = digit = 0
    for char in text:
        if char in _DIGITS:
            digit = _DIGITS[char]
        elif char in _UNITS:
            section += (digit or 1) * _UNITS[char]
            digit = 0
        else:
            total += (section + digit or 1) * 10_000
            section = digit = 0
    return total + section + digit


def figures(text: str) -> set[str]:
    """Figures written in digits."""
    return {_normal(match) for match in _NUMBER.findall(unicodedata.normalize("NFKC", text))}


def _known_figures(passage: str) -> set[str]:
    """Every way the passage's figures may be written in an answer."""
    text = unicodedata.normalize("NFKC", passage).lower()
    known = figures(text)
    # 3.5 and 1,200 also support an answer that writes a part of them on its own, as in 14:30.
    known |= {_normal(part) for part in re.findall(r"\d+", text)}
    known |= {str(_chinese(match)) for match in _CHINESE_NUMBER.findall(text)}
    for word in _WORD.findall(text):
        known |= _WORDS.get(word, set())
    years = {int(value) for value in known if value.isdigit() and len(value) <= 4}
    known |= {str(year + ROC_OFFSET) for year in years if 1 <= year <= 200}
    known |= {str(year - ROC_OFFSET) for year in years if ROC_OFFSET < year <= ROC_OFFSET + 200}
    return known


def unsupported_figures(answer: str, passages: dict[int, str]) -> list[dict[str, object]]:
    """Cited sentences holding a figure that none of their cited passages contains.

    ``passages`` maps each citation number to the passage with its title. Sentences without a
    citation are skipped: there is nothing to compare them with.
    """
    findings: list[dict[str, object]] = []
    known: dict[int, set[str]] = {}
    for match in _SENTENCE.finditer(answer):
        sentence = match[0].strip()
        cited = sorted(
            {int(marker[1:-1]) for marker in _MARKER.findall(sentence)} & passages.keys()
        )
        if not cited:
            continue
        stated = _MARKER.sub("", sentence).strip()
        # A list item's own number is not a claim.
        stated = re.sub(r"^\s*(?:[-*+]\s+)?\d+[.)、]\s*", "", stated)
        for number in cited:
            known.setdefault(number, _known_figures(passages[number]))
        missing = figures(stated) - set().union(*(known[number] for number in cited))
        if missing:
            findings.append(
                {"sentence": stated[:300], "citations": cited, "figures": sorted(missing)}
            )
    return findings
