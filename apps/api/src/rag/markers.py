"""Turn the source ids a model writes into citation numbers (#265).

The prompt labels each passage S1, S2... and asks for the ids after each fact. Models are not
consistent about it: small local ones write "根據公告（S2）", "【S1、S3】" or "[1]". The reader
must see one form only, and only numbers that lead to a passage, so ids are rewritten while the
answer streams. Passages are numbered in the order the answer first cites them, which makes the
numbers match the source list under the answer.
"""

import re

_OPEN = "[(（【"
_CLOSE = "])）】"
_ID_LIST = r"[Ss]\d+(?:\s*[,，、;]\s*[Ss]?\d+)*"
# Without its S an id is only recognised in square brackets and up to two digits: "(1)" is
# usually a list number and "[2024]" a year.
_BARE_LIST = r"\d{1,2}(?:\s*[,，、]\s*\d{1,2})*"
_MARKER = re.compile(
    rf"(?P<space>\s*)(?:[{re.escape(_OPEN)}]\s*(?P<ids>{_ID_LIST})\s*[{re.escape(_CLOSE)}]"
    rf"|[\[【]\s*(?P<bare>{_BARE_LIST})\s*[\]】](?!\())"
)
# What a marker can look like before its closing bracket has arrived.
_PARTIAL = re.compile(rf"[{re.escape(_OPEN)}]\s*(?:[Ss]?\d*(?:\s*[,，、;]\s*[Ss]?\d*)*)?\s*")
# A closed bare marker may still turn out to be the label of a link: "[1](https://...)".
_CLOSED_BARE = re.compile(rf"[\[【]\s*{_BARE_LIST}\s*[\]】]$")
_MAX_HELD = 32
_CITATION = re.compile(r"\s*\[\d{1,2}\]")


def strip_citations(text: str) -> str:
    """An earlier answer without its numbers, which refer to that answer's own passages."""
    return _CITATION.sub("", text)


class CitationMarkers:
    """Rewrites source ids in a streamed answer and remembers which passages were cited."""

    def __init__(self, passages: int, *, inline: bool = True) -> None:
        self._passages = passages
        self._inline = inline
        self._pending = ""
        self._last = ""
        self._in_code = False
        # Passage positions (0-based) in the order they were first cited.
        self.cited: list[int] = []

    def feed(self, text: str) -> str:
        """Return the part of the stream that can be shown now."""
        buffer = self._pending + text
        hold = self._hold_from(buffer)
        self._pending = buffer[hold:]
        return self._rewrite(buffer[:hold])

    def finish(self) -> str:
        """Return whatever is still held back once the stream ends."""
        tail, self._pending = self._pending, ""
        return self._rewrite(tail)

    def _rewrite(self, text: str) -> str:
        shown = _MARKER.sub(self._number, text)
        if text:
            self._last = text[-1]
            self._in_code ^= bool(text.count("`") % 2)
        return shown

    def _number(self, match: re.Match[str]) -> str:
        bare = match["bare"]
        if bare is not None:
            before = match.string[match.start() - 1] if match.start() else self._last
            attached = not match["space"] and before.isascii()
            index_like = attached and (before.isalnum() or before in "_)")
            in_code = self._in_code ^ bool(match.string.count("`", 0, match.start()) % 2)
            if not self._inline or index_like or in_code:
                return match[0]
        numbers: list[int] = []
        for digits in re.findall(r"\d+", match["ids"] or bare or ""):
            position = int(digits) - 1
            if not 0 <= position < self._passages:
                continue
            if position not in self.cited:
                self.cited.append(position)
            number = self.cited.index(position) + 1
            if number not in numbers:
                numbers.append(number)
        if bare is not None and not numbers:
            return match[0]
        if not self._inline:
            return ""
        return "".join(f"[{number}]" for number in numbers)

    def _hold_from(self, buffer: str) -> int:
        end = len(buffer)
        start = max(buffer.rfind(bracket) for bracket in _OPEN)
        if (
            start >= 0
            and end - start <= _MAX_HELD
            and _PARTIAL.fullmatch(buffer, start)
        ):
            end = start
        if closed := _CLOSED_BARE.search(buffer, max(0, end - _MAX_HELD), end):
            end = closed.start()
        # Whitespace before a marker goes with it, so it waits too.
        while end > 0 and buffer[end - 1].isspace():
            end -= 1
        return end
