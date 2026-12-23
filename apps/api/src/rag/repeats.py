"""Leave out passages that repeat a better-ranked one (#267)."""

import re
from collections.abc import Sequence

from .figures import figures
from .text import tokenize
from .types import RetrievedChunk

# Share of common tokens above which two passages count as the same text. The same notice on
# two pages usually differs only in its header.
SIMILARITY = 0.95
_WORD = re.compile(r"\w")
# One such word turns a rule around, so passages that differ in it are both evidence.
_TURNS_MEANING = re.compile(
    r"[不未無无非免沒没勿莫]|^(?:no|not|never|without|except|unless|cannot)$"
)


def _repeats(tokens: set[str], better: set[str]) -> bool:
    if not tokens or not better:
        return tokens == better
    if len(tokens & better) / len(tokens | better) < SIMILARITY:
        return False
    return not any(_TURNS_MEANING.search(token) for token in tokens ^ better)


def drop_repeats(chunks: Sequence[RetrievedChunk], limit: int) -> tuple[list[RetrievedChunk], int]:
    """The best ``limit`` passages without near copies, and how many copies were skipped.

    Two versions of a page that differ in a date or an amount are both kept: that difference is
    often the answer, or the conflict the reader should hear about.
    """
    kept: list[RetrievedChunk] = []
    seen: list[tuple[set[str], set[str]]] = []
    skipped = 0
    for chunk in chunks:
        if len(kept) == limit:
            break
        tokens = {token.lower() for token in tokenize(chunk.content) if _WORD.search(token)}
        numbers = figures(chunk.content)
        if any(numbers == other and _repeats(tokens, words) for words, other in seen):
            skipped += 1
            continue
        kept.append(chunk)
        seen.append((tokens, numbers))
    return kept, skipped
