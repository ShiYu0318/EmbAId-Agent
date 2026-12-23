"""Where each chunk sits in its document, so a citation can point at it (#264)."""

from bisect import bisect_right
from collections.abc import Sequence
from typing import Any

from .chunking import CHUNK_OVERLAP


def _find(text: str, chunk: str, start: int) -> tuple[int, int] | None:
    found = text.find(chunk, start)
    if found >= 0:
        return found, found + len(chunk)
    # Section chunking repeats the heading on every fragment of a long section; only the rest
    # is verbatim text.
    heading, newline, body = chunk.partition("\n")
    if newline and heading.lstrip().startswith("#"):
        found = text.find(body, start)
        if found >= 0:
            return found, found + len(body)
    return None


def locate_chunks(
    text: str,
    chunks: Sequence[str],
    page_starts: Sequence[tuple[int, int]] = (),
    overlap: int = CHUNK_OVERLAP,
) -> list[dict[str, Any]]:
    """The character range of each chunk in ``text``, and its pages when they are known.

    ``page_starts`` holds (offset, page number) for each page with text, in order. A chunk
    begins at most ``overlap`` characters before the previous one ended, so searching from
    there keeps repeated text (a running header, a table row) from matching an earlier copy.
    A chunk that cannot be found gets an empty entry rather than a guess.
    """
    offsets = [offset for offset, _ in page_starts]
    located: list[dict[str, Any]] = []
    previous_start, previous_end = -1, 0
    for chunk in chunks:
        span = _find(text, chunk, max(previous_start + 1, previous_end - overlap))
        if span is None:
            located.append({})
            continue
        start, end = previous_start, previous_end = span
        entry: dict[str, Any] = {"start": start, "end": end}
        if offsets:
            entry["page"] = page_starts[max(bisect_right(offsets, start) - 1, 0)][1]
            entry["page_end"] = page_starts[max(bisect_right(offsets, end - 1) - 1, 0)][1]
        located.append(entry)
    return located
