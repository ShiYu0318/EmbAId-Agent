"""Remove source ids the model was told not to write.

The prompt labels each passage S1, S2... and asks the model never to echo them, but small
local models still write things like "根據公告（S2）". The reader sees sources in their own
list, so a bracketed id in the text is noise. Only bracketed ids are removed: a bare "S2"
may be part of a product name.
"""

import re

_OPEN = "[(（【"
_CLOSE = "])）】"
_ID_LIST = r"S\d+(?:\s*[,，、]\s*S\d+)*"
_MARKER = re.compile(rf"\s*[{re.escape(_OPEN)}]\s*{_ID_LIST}\s*[{re.escape(_CLOSE)}]")
# What a marker can look like before its closing bracket has arrived.
_PARTIAL = re.compile(rf"[{re.escape(_OPEN)}]\s*(?:S\d*(?:\s*[,，、]\s*S?\d*)*)?\s*")
_MAX_HELD = 32


class SourceMarkerFilter:
    def __init__(self) -> None:
        self._pending = ""

    def feed(self, text: str) -> str:
        """Return the part of the stream that can be shown now."""
        buffer = self._pending + text
        hold = self._hold_from(buffer)
        self._pending = buffer[hold:]
        return _MARKER.sub("", buffer[:hold])

    def finish(self) -> str:
        """Return whatever is still held back once the stream ends."""
        tail, self._pending = self._pending, ""
        return _MARKER.sub("", tail)

    @staticmethod
    def _hold_from(buffer: str) -> int:
        end = len(buffer)
        start = max(buffer.rfind(bracket) for bracket in _OPEN)
        if start >= 0 and end - start <= _MAX_HELD and _PARTIAL.fullmatch(buffer, start):
            end = start
        # Whitespace before a marker goes with it, so it waits too.
        while end > 0 and buffer[end - 1].isspace():
            end -= 1
        return end
