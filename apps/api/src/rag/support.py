"""Check a source id against the sentence it follows before the reader sees it (#288).

Small models often write the right fact with the wrong id, most of all when another passage is
about the same thing. The passages are at hand, so the sentence's figures and words can tell. An
id is only changed when its passage clearly does not hold the sentence and another one clearly
does; anything less certain stays as the model wrote it (tools/citation_eval).
"""

import math
import re
import unicodedata
from collections.abc import Sequence

from .figures import figures, known_figures

# Shares of the sentence's distinctive words and figures found in a passage.
MIN_SUPPORT = 0.6
MAX_CITED_RATIO = 0.5
# Two passages that hold the sentence about equally well cannot be told apart.
MAX_RUNNER_UP_RATIO = 0.8
# A long figure such as 8,000, a short one with a word, or four words are enough to judge.
MIN_EVIDENCE = 4.0
FIGURE_WEIGHT = 3.0
LONG_FIGURE_WEIGHT = 4.0
_LONG_FIGURE = 3
# "根據會員手冊[S1]，…" names a source instead of stating what it holds.
_ATTRIBUTION = re.compile(
    r"^\W*(?:根據|根据|依據|依据|依照|按照|according to|based on)[^,，:：]*(?:[,，:：]|$)",
    re.IGNORECASE,
)
_CJK_RUN = re.compile(r"[\u3040-\u30ff\u3400-\u9fff]+")
_WORD = re.compile(r"[a-z][a-z0-9-]{2,}")


def _words(text: str) -> set[str]:
    """Latin words and pairs of neighbouring Chinese characters."""
    text = unicodedata.normalize("NFKC", text).lower()
    pairs = {run[i : i + 2] for run in _CJK_RUN.findall(text) for i in range(len(run) - 1)}
    return pairs | set(_WORD.findall(text))


class SourceCheck:
    """Tells which passage a sentence comes from, by position."""

    def __init__(self, passages: Sequence[str]) -> None:
        self._words = [_words(passage) for passage in passages]
        self._figures = [known_figures(passage) for passage in passages]

    def __call__(self, sentence: str, cited: int) -> int:
        """The position to cite: ``cited`` unless another passage is clearly the source."""
        sentence = _ATTRIBUTION.sub("", sentence)
        features = [(self._words, word, 1.0) for word in _words(sentence)]
        for figure in figures(sentence):
            weight = LONG_FIGURE_WEIGHT if len(figure) >= _LONG_FIGURE else FIGURE_WEIGHT
            features.append((self._figures, figure, weight))
        support = [0.0] * len(self._words)
        evidence = [0.0] * len(self._words)
        total = 0.0
        for index, feature, weight in features:
            holders = [position for position, known in enumerate(index) if feature in known]
            if not holders:
                continue
            # A word every passage holds tells nothing apart.
            distinct = weight * math.log(len(index) / len(holders))
            total += distinct
            for position in holders:
                support[position] += distinct
                evidence[position] += weight if distinct else 0.0
        if not total:
            return cited
        ranked = sorted(range(len(support)), key=support.__getitem__, reverse=True)
        best = ranked[0]
        runner_up = support[ranked[1]] if len(ranked) > 1 else 0.0
        clear = (
            evidence[best] >= MIN_EVIDENCE
            and support[best] >= MIN_SUPPORT * total
            and support[cited] <= MAX_CITED_RATIO * support[best]
            and runner_up <= MAX_RUNNER_UP_RATIO * support[best]
        )
        return best if clear else cited
