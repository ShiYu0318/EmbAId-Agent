import re
from collections.abc import Iterator
from typing import Literal

from langchain_text_splitters import RecursiveCharacterTextSplitter

ChunkStrategy = Literal["auto", "recursive", "adaptive"]

CHUNK_SIZE = 800
CHUNK_OVERLAP = 120
MIN_CHUNK_CHARS = 12

SEPARATORS = [
    "\n\n",
    "\n",
    "。",
    "！",
    "？",
    "；",
    "：",
    "、",
    "，",
    "．",
    ". ",
    "! ",
    "? ",
    "; ",
    ", ",
    " ",
    "",
]


def build_splitter(
    chunk_size: int = CHUNK_SIZE,
    chunk_overlap: int = CHUNK_OVERLAP,
) -> RecursiveCharacterTextSplitter:
    return RecursiveCharacterTextSplitter(
        separators=SEPARATORS,
        chunk_size=chunk_size,
        chunk_overlap=chunk_overlap,
        keep_separator="end",
        strip_whitespace=True,
    )


def chunk_text(
    text: str,
    chunk_size: int = CHUNK_SIZE,
    chunk_overlap: int = CHUNK_OVERLAP,
    *,
    strategy: ChunkStrategy = "auto",
) -> list[str]:
    if not text or not text.strip():
        return []

    splitter = build_splitter(chunk_size, chunk_overlap)
    if strategy != "recursive":
        sections = list(_sections(text))
        if strategy == "adaptive" or any(heading for heading, _ in sections):
            return _adaptive(sections, splitter, chunk_size, chunk_overlap)
    chunks = [chunk.strip() for chunk in splitter.split_text(text)]
    kept = [chunk for chunk in chunks if len(chunk) >= MIN_CHUNK_CHARS]
    if kept:
        return kept
    return [chunk for chunk in chunks if chunk]


_HEADING = re.compile(r"^ {0,3}#{1,6}[ \t]+\S")
_FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})")


def _sections(text: str) -> Iterator[tuple[str, str]]:
    """Find Markdown ATX headings, ignoring e.g. shell comments inside fenced code."""
    heading = fence = ""
    start = offset = 0
    for line in text.splitlines(keepends=True):
        if match := _FENCE.match(line):
            marker = match[1]
            if not fence:
                fence = marker
            elif marker.startswith(fence) and not line[match.end() :].strip():
                fence = ""
        elif not fence and _HEADING.match(line):
            if offset > start:
                yield heading, text[start:offset]
            heading, start = line.strip(), offset
        offset += len(line)
    yield heading, text[start:]


def _adaptive(
    sections: list[tuple[str, str]],
    splitter: RecursiveCharacterTextSplitter,
    size: int,
    overlap: int,
) -> list[str]:
    # Pack adjacent small sections whole. Never discard a short final fact or identifier.
    chunks: list[str] = []
    pending = ""
    for heading, section in sections:
        if pending and len(pending) + len(section) > size:
            chunks.append(pending.strip())
            pending = ""
        if len(section) <= size:
            if pending or section.strip():
                pending += section
            continue

        # Limit repeated context to 20% and leave the configured overlap intact.
        prefix = heading + "\n"
        capacity = size - len(prefix)
        if heading and len(prefix) <= size // 5 and capacity > overlap:
            body = section.lstrip()[len(heading) :].strip()
            if body:
                parts = build_splitter(capacity, overlap).split_text(body)
                chunks.extend(prefix + part for part in parts)
                continue
        chunks.extend(splitter.split_text(section))
    if pending:
        chunks.append(pending.strip())
    return chunks
