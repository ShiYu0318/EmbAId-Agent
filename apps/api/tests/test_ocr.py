import struct
import zlib
from collections.abc import Iterator
from typing import Any

import pytest
from httpx import AsyncClient
from langchain_core.messages import AIMessage

from src.config import get_settings
from src.ingestion import runtime
from src.ingestion.loaders import load_document
from src.ingestion.ocr import (
    OcrUnavailableError,
    encode_grayscale_png,
    merge_pages,
    transcribe_pages,
)
from src.search.factory import set_search_backend
from tests.fakes import FakeEmbeddings, FakeSearchBackend
from tests.test_pdf_loading import build_pdf


class FakeVisionModel:
    def __init__(
        self, reply: str = "Refunds are accepted within 30 days. 三十天內可退貨。"
    ) -> None:
        self.reply = reply
        self.calls: list[Any] = []

    async def ainvoke(self, messages: Any, **kwargs: Any) -> AIMessage:
        self.calls.append(messages)
        return AIMessage(content=self.reply)


class TextOnlyModel:
    async def ainvoke(self, messages: Any, **kwargs: Any) -> AIMessage:
        raise ValueError("this model does not accept images")


def test_grayscale_png_has_a_valid_header_and_pixels() -> None:
    # 3x2 image stored with a padded stride of 4 bytes per row.
    buffer = bytes([10, 20, 30, 0, 40, 50, 60, 0])

    png = encode_grayscale_png(buffer, width=3, height=2, stride=4)

    assert png.startswith(b"\x89PNG\r\n\x1a\n")
    width, height, depth, color_type = struct.unpack(">IIBB", png[16:26])
    assert (width, height, depth, color_type) == (3, 2, 8, 0)
    idat_length = struct.unpack(">I", png[33:37])[0]
    pixels = zlib.decompress(png[41 : 41 + idat_length])
    assert pixels == bytes([0, 10, 20, 30, 0, 40, 50, 60])


async def test_each_page_is_sent_to_the_model_as_a_png_image() -> None:
    model = FakeVisionModel(reply="  page text  ")

    texts = await transcribe_pages(model, [b"png-1", b"png-2"])

    assert texts == ["page text", "page text"]
    assert len(model.calls) == 2
    blocks = model.calls[0][0].content
    assert blocks[0]["type"] == "text"
    assert blocks[1]["type"] == "image"
    assert blocks[1]["mime_type"] == "image/png"


async def test_a_model_without_image_support_explains_the_failure() -> None:
    with pytest.raises(OcrUnavailableError, match="supports images"):
        await transcribe_pages(TextOnlyModel(), [b"png"])


def test_ocr_text_replaces_only_the_scanned_pages_in_order() -> None:
    pages = merge_pages(["first", "", "third", ""], {1: "second", 3: "fourth"})

    assert pages == ["first", "second", "third", "fourth"]


def test_scanned_pages_are_reported_when_allowed() -> None:
    loaded = load_document(build_pdf([]), filename="scan.pdf", allow_scanned=True)

    assert loaded.scanned_pages == (0,)
    assert loaded.text == ""


def test_blank_pdf_pages_render_to_png() -> None:
    pytest.importorskip("pypdfium2")
    from src.ingestion.ocr import render_pages

    (image,) = render_pages(build_pdf([]), [0])

    assert image.startswith(b"\x89PNG\r\n\x1a\n")


@pytest.fixture
def ocr_env(monkeypatch: pytest.MonkeyPatch) -> Iterator[FakeVisionModel]:
    pytest.importorskip("pypdfium2")
    monkeypatch.setenv("OCR_ENABLED", "true")
    get_settings.cache_clear()
    backend = FakeSearchBackend()
    model = FakeVisionModel()
    set_search_backend(backend)
    runtime.set_overrides(
        search_backend=backend,
        embeddings=FakeEmbeddings(),
        chat_model=None,
        storage=None,
        ocr_model=model,
    )
    yield model
    runtime.clear_overrides()
    set_search_backend(None)


async def _upload_scan(client: AsyncClient) -> dict[str, Any]:
    project = await client.post("/v1/projects", json={"name": "KB"})
    response = await client.post(
        f"/v1/projects/{project.json()['id']}/documents/upload",
        files={"file": ("scan.pdf", build_pdf([]), "application/pdf")},
    )
    assert response.status_code == 201
    detail = await client.get(f"/v1/documents/{response.json()['document_id']}")
    return detail.json()


async def test_a_scanned_pdf_is_indexed_through_ocr(
    authed_client: AsyncClient, ocr_env: FakeVisionModel
) -> None:
    body = await _upload_scan(authed_client)

    assert body["status"] == "ready"
    assert body["chunk_count"] > 0
    assert len(ocr_env.calls) == 1


async def test_ocr_respects_the_page_limit(
    authed_client: AsyncClient, ocr_env: FakeVisionModel, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OCR_MAX_PAGES", "0")
    get_settings.cache_clear()

    body = await _upload_scan(authed_client)

    assert body["status"] == "failed"
    assert "OCR_MAX_PAGES" in body["error"]
    assert ocr_env.calls == []
