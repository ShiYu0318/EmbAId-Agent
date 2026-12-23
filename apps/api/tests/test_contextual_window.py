"""The model situates a passage from the text around it, also late in a long document (#269)."""

import pytest

from src.ingestion.chunking import chunk_text
from src.ingestion.contextual import MAX_DOCUMENT_CHARS, contextualize, document_view
from src.ingestion.locations import locate_chunks
from tests.fakes import FakeChatModel

LONG = "# 手冊\n\n本手冊說明所有規定。\n\n" + "\n\n".join(
    f"第 {n} 條：編號 R{n:04d} 的規定內容，適用於第 {n} 類人員。" for n in range(900)
)


async def test_every_prompt_holds_the_text_around_its_chunk() -> None:
    chunks = chunk_text(LONG)
    model = FakeChatModel(reply="位置說明")
    await contextualize(chunks, LONG, model, locations=locate_chunks(LONG, chunks))

    assert len(LONG) > 3 * MAX_DOCUMENT_CHARS
    documents = {}
    for prompt in model.prompts:
        document, _, chunk = prompt.partition("</document>")
        documents[chunk.partition("<chunk>\n")[2].partition("\n</chunk>")[0]] = document
    assert len(documents) == len(chunks)
    for before, chunk in zip(chunks, chunks[1:], strict=False):
        assert "本手冊說明所有規定" in documents[chunk]
        assert before[-60:].strip() in documents[chunk]
        assert len(documents[chunk]) < MAX_DOCUMENT_CHARS + 500


def test_short_documents_are_read_whole() -> None:
    assert document_view("short", {"start": 0, "end": 5}) == "short"


@pytest.mark.parametrize("location", [{}, {"start": 100, "end": 900}])
def test_the_view_never_repeats_the_opening(location: dict[str, int]) -> None:
    view = document_view(LONG, location)
    assert LONG.startswith(view)


def test_a_chunk_without_a_location_keeps_the_opening() -> None:
    assert document_view(LONG, {}) == LONG[:MAX_DOCUMENT_CHARS]
