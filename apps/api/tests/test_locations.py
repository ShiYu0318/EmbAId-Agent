"""Chunk positions and PDF pages behind a citation (#264)."""

import random

import pytest

from src.ingestion.chunking import chunk_text
from src.ingestion.loaders import _clean, join_pages, load_document
from src.ingestion.locations import locate_chunks
from tests.test_ocr import build_multipage_pdf


def _flat(text: str) -> str:
    return "".join(text.split())


@pytest.mark.parametrize("seed", range(30))
def test_joining_pages_keeps_the_text_and_finds_every_page(seed: int) -> None:
    rng = random.Random(seed)
    pages = [
        "".join(rng.choice(["a", "b ", "\n", "\n\n", " ", "\r\n", "甲", "。"]) for _ in range(40))
        if rng.random() > 0.2
        else rng.choice(["", " \n "])
        for _ in range(8)
    ]
    text, starts = join_pages(pages)

    # The content hash decides whether a document is indexed again, so the text must not change.
    assert text == _clean("\n\n".join(page for page in pages if page.strip()))
    assert [number for _, number in starts] == [
        index for index, page in enumerate(pages, start=1) if page.strip()
    ]
    ends = [offset for offset, _ in starts[1:]] + [len(text)]
    for (offset, number), end in zip(starts, ends, strict=True):
        assert _flat(text[offset:end]) == _flat(pages[number - 1])


@pytest.mark.parametrize("strategy", ["recursive", "adaptive"])
def test_every_chunk_is_found_where_it_came_from(strategy: str) -> None:
    rng = random.Random(3)
    rows = [
        f"第 {i % 7} 列：每一頁都重複的欄位名稱，值是 {rng.randint(0, 3)}。" for i in range(400)
    ]
    text = "# 名冊\n\n" + "\n".join(rows[:200]) + "\n\n## 附表\n\n" + "\n".join(rows[200:])
    chunks = chunk_text(text, strategy=strategy)
    located = locate_chunks(text, chunks)

    assert len(chunks) > 10
    assert all(located)
    for chunk, place in zip(chunks, located, strict=True):
        assert chunk.endswith(text[place["start"] : place["end"]])
    starts = [place["start"] for place in located]
    assert starts == sorted(set(starts))
    # Nothing between two chunks but whitespace: a match on an earlier copy would leave a gap.
    # The heading itself is either too short to index alone or repeated on each fragment.
    for before, after in zip(located, located[1:], strict=False):
        assert text[before["end"] : after["start"]].strip() in {"", "## 附表"}


def test_a_repeated_page_points_at_its_own_copy() -> None:
    page = "同一份公告。" * 40
    text, starts = join_pages([page, "", page, page])
    located = locate_chunks(text, chunk_text(text), starts)

    assert located[0]["page"] == 1
    assert located[-1]["page_end"] == 4  # physical page: the blank second page still counts
    assert all(place["page"] <= place["page_end"] for place in located)


def test_a_chunk_that_is_not_in_the_text_gets_no_location() -> None:
    assert locate_chunks("abc", ["xyz", "abc"]) == [{}, {"start": 0, "end": 3}]


def test_pdf_pages_are_numbered_from_the_file() -> None:
    data = build_multipage_pdf([["First page text here"], [], ["Third page text here"]])
    loaded = load_document(data, filename="a.pdf", allow_scanned=True)
    assert [number for _, number in loaded.page_starts] == [1, 3]
