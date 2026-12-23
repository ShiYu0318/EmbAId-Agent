import asyncio
import struct
import threading
import time
import zlib
from collections.abc import Iterator
from types import SimpleNamespace
from typing import Any

import pytest
from httpx import AsyncClient
from langchain_core.messages import AIMessage

from src.config import get_settings
from src.ingestion import ocr, runtime, status
from src.ingestion.loaders import load_document
from src.ingestion.ocr import (
    OcrUnavailableError,
    encode_grayscale_png,
    merge_pages,
    ocr_pages,
    render_page,
    render_scale,
    transcribe_page,
)
from src.search.factory import set_search_backend
from tests.fakes import FakeEmbeddings, FakeSearchBackend
from tests.test_pdf_loading import build_pdf

OCR_REPLY = "Scanned page: refunds are accepted within 30 days. 三十天內可退貨。"


def build_multipage_pdf(pages: list[list[str]]) -> bytes:
    """An uncompressed PDF with one page per entry; an empty entry is a page without text."""
    page_count = len(pages)
    kids = " ".join(f"{4 + 2 * i} 0 R" for i in range(page_count))
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        f"<< /Type /Pages /Kids [{kids}] /Count {page_count} >>".encode(),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    for i, lines in enumerate(pages):
        text_ops = " ".join(f"({line}) Tj 0 -18 Td" for line in lines)
        stream = f"BT /F1 12 Tf 72 720 Td {text_ops} ET".encode()
        objects.append(
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            b"/Contents %d 0 R /Resources << /Font << /F1 3 0 R >> >> >>" % (5 + 2 * i)
        )
        objects.append(b"<< /Length %d >>\nstream\n%s\nendstream" % (len(stream), stream))

    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for number, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += b"%d 0 obj\n%s\nendobj\n" % (number, body)
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    for offset in offsets:
        out += b"%010d 00000 n \n" % offset
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\n" % (len(objects) + 1)
    out += b"startxref\n%d\n%%%%EOF\n" % xref
    return bytes(out)


class FakeVisionModel:
    def __init__(self, reply: str = OCR_REPLY) -> None:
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


async def test_a_page_is_sent_to_the_model_as_a_png_image() -> None:
    model = FakeVisionModel(reply="  page text  ")

    text = await transcribe_page(model, b"png-1")

    assert text == "page text"
    blocks = model.calls[0][0].content
    assert blocks[0]["type"] == "text"
    assert blocks[1]["type"] == "image"
    assert blocks[1]["mime_type"] == "image/png"


async def test_a_model_without_image_support_explains_the_failure() -> None:
    with pytest.raises(OcrUnavailableError, match="supports images"):
        await transcribe_page(TextOnlyModel(), b"png")


class SlowVisionModel:
    """Echoes the page image back as its transcription; earlier pages answer more slowly."""

    def __init__(self, pages: int, fail_on: bytes | None = None) -> None:
        self.pages = pages
        self.fail_on = fail_on
        self.active = 0
        self.peak = 0
        self.finished: list[bytes] = []

    async def ainvoke(self, messages: Any, **kwargs: Any) -> AIMessage:
        import base64

        image = base64.b64decode(messages[0].content[1]["base64"])
        self.active += 1
        self.peak = max(self.peak, self.active)
        try:
            if image == self.fail_on:
                raise ValueError("this model does not accept images")
            page = int(image.decode().removeprefix("png-"))
            await asyncio.sleep(0.01 * (self.pages - page))
            self.finished.append(image)
            return AIMessage(content=[{"type": "text", "text": f"text of {image.decode()}"}])
        finally:
            self.active -= 1


async def test_pages_are_transcribed_concurrently_within_the_bound_and_keep_their_order(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rendered: list[int] = []

    def fake_render(data: bytes, index: int) -> bytes:
        rendered.append(index)
        return f"png-{index}".encode()

    monkeypatch.setattr(ocr, "render_page", fake_render)
    model = SlowVisionModel(pages=8)

    recognized = await ocr_pages(model, b"pdf", [0, 2, 3, 5, 6, 7], concurrency=3)

    assert list(recognized.items()) == [(i, f"text of png-{i}") for i in (0, 2, 3, 5, 6, 7)]
    assert model.peak == 3
    assert sorted(rendered) == [0, 2, 3, 5, 6, 7]


async def test_a_failing_page_cancels_the_pages_still_in_flight(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(ocr, "render_page", lambda data, index: f"png-{index}".encode())
    model = SlowVisionModel(pages=10, fail_on=b"png-1")

    with pytest.raises(OcrUnavailableError):
        await ocr_pages(model, b"pdf", list(range(10)), concurrency=2)

    await asyncio.sleep(0.15)
    assert model.active == 0
    assert model.finished == []


def test_an_ocr_timeout_suggests_lowering_the_page_limit() -> None:
    assert status.failure_message("ocr", TimeoutError()) == status.OCR_TIMEOUT
    assert "OCR_MAX_PAGES" in status.OCR_TIMEOUT
    assert status.failure_message("parse", TimeoutError()) != status.OCR_TIMEOUT


def test_the_empty_text_message_no_longer_points_at_ocr() -> None:
    assert "OCR" not in status.EMPTY


def test_ocr_text_replaces_only_the_scanned_pages_in_order() -> None:
    pages = merge_pages(["first", "", "third", ""], {1: "second", 3: "fourth"})

    assert pages == ["first", "second", "third", "fourth"]


def test_scanned_pages_are_reported_when_allowed() -> None:
    loaded = load_document(build_pdf([]), filename="scan.pdf", allow_scanned=True)

    assert loaded.scanned_pages == (0,)
    assert loaded.text == ""


def test_render_scale_keeps_letter_pages_and_shrinks_oversized_ones() -> None:
    assert render_scale(612, 792) == 2.0
    assert render_scale(5000, 3000) == pytest.approx(2000 / 5000)


def test_rendered_pages_stay_within_the_size_limit() -> None:
    pytest.importorskip("pypdfium2")

    image = ocr.render_page(build_pdf([]), 0, max_side=300)

    assert image.startswith(b"\x89PNG\r\n\x1a\n")
    width, height = struct.unpack(">II", png_size(image))
    assert max(width, height) <= 300


def png_size(png: bytes) -> bytes:
    return png[16:24]


def test_pdfium_is_never_entered_from_two_threads_at_once(monkeypatch: pytest.MonkeyPatch) -> None:
    active = 0
    peak = 0
    guard = threading.Lock()

    class FakeDocument:
        def __init__(self, data: bytes) -> None:
            nonlocal active, peak
            with guard:
                active += 1
                peak = max(peak, active)
            time.sleep(0.02)

        def __getitem__(self, index: int) -> Any:
            bitmap = SimpleNamespace(
                buffer=b"\x00", width=1, height=1, stride=1, close=lambda: None
            )
            return SimpleNamespace(
                get_size=lambda: (612, 792), render=lambda **_: bitmap, close=lambda: None
            )

        def close(self) -> None:
            nonlocal active
            with guard:
                active -= 1

    monkeypatch.setattr(ocr, "_pdfium", lambda: SimpleNamespace(PdfDocument=FakeDocument))

    threads = [threading.Thread(target=ocr.render_page, args=(b"pdf", 0)) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert peak == 1


@pytest.fixture
def ocr_env(monkeypatch: pytest.MonkeyPatch) -> Iterator[tuple[FakeVisionModel, FakeSearchBackend]]:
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
    yield model, backend
    runtime.clear_overrides()
    set_search_backend(None)


async def _upload(client: AsyncClient, data: bytes) -> dict[str, Any]:
    project = await client.post("/v1/projects", json={"name": "KB"})
    response = await client.post(
        f"/v1/projects/{project.json()['id']}/documents/upload",
        files={"file": ("scan.pdf", data, "application/pdf")},
    )
    assert response.status_code == 201
    detail = await client.get(f"/v1/documents/{response.json()['document_id']}")
    return detail.json()


async def test_a_scanned_pdf_is_indexed_through_ocr(
    authed_client: AsyncClient, ocr_env: tuple[FakeVisionModel, FakeSearchBackend]
) -> None:
    model, _ = ocr_env

    body = await _upload(authed_client, build_pdf([]))

    assert body["status"] == "ready"
    assert body["chunk_count"] > 0
    assert len(model.calls) == 1


async def test_a_mixed_pdf_keeps_text_pages_and_ocrs_only_scanned_ones(
    authed_client: AsyncClient, ocr_env: tuple[FakeVisionModel, FakeSearchBackend]
) -> None:
    model, backend = ocr_env
    data = build_multipage_pdf([["Shipping takes five days."], [], ["Contact support."]])

    body = await _upload(authed_client, data)

    assert body["status"] == "ready"
    assert len(model.calls) == 1  # only the middle page has no text layer
    indexed = "\n".join(chunk.text for chunk in backend.chunks.values())
    assert "Shipping takes five days." in indexed
    assert "Contact support." in indexed
    assert "三十天內可退貨" in indexed
    assert indexed.index("Shipping") < indexed.index("三十天") < indexed.index("Contact")


async def test_ocr_respects_the_page_limit(
    authed_client: AsyncClient,
    ocr_env: tuple[FakeVisionModel, FakeSearchBackend],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    model, _ = ocr_env
    monkeypatch.setenv("OCR_MAX_PAGES", "0")
    get_settings.cache_clear()

    body = await _upload(authed_client, build_pdf([]))

    assert body["status"] == "failed"
    assert "OCR_MAX_PAGES" in body["error"]
    assert model.calls == []


async def test_ocr_that_reads_nothing_fails_with_an_ocr_message(
    authed_client: AsyncClient, ocr_env: tuple[FakeVisionModel, FakeSearchBackend]
) -> None:
    model, _ = ocr_env
    model.reply = "   "

    body = await _upload(authed_client, build_pdf([]))

    assert body["status"] == "failed"
    assert body["error"] == status.OCR_EMPTY
    assert body["failed_step"] == "ocr"


async def test_an_ocr_timeout_fails_at_the_ocr_step(
    authed_client: AsyncClient,
    ocr_env: tuple[FakeVisionModel, FakeSearchBackend],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class HangingModel:
        async def ainvoke(self, messages: Any, **kwargs: Any) -> AIMessage:
            await asyncio.sleep(30)
            return AIMessage(content="late")

    runtime.set_overrides(ocr_model=HangingModel())
    monkeypatch.setattr(status, "JOB_TIMEOUT_SECONDS", 0.5)

    body = await _upload(authed_client, build_pdf([]))

    assert body["status"] == "failed"
    assert body["error"] == status.OCR_TIMEOUT
    assert body["failed_step"] == "ocr"


def test_recognised_boxes_are_read_row_by_row() -> None:
    from src.ingestion.ocr import reading_order

    boxes = [
        (600.0, 101.0, 139.0, "5,000 元"),
        (60.0, 20.0, 60.0, "收費標準"),
        (60.0, 100.0, 140.0, "住宿費"),
        (60.0, 150.0, 190.0, "保證金"),
    ]
    assert reading_order(boxes) == "收費標準\n住宿費 5,000 元\n保證金"
    assert reading_order([]) == ""


async def test_local_ocr_reads_a_scanned_page_without_a_model_provider(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pytest.importorskip("rapidocr")
    from src.config import get_settings
    from src.db.models import Project
    from src.ingestion import runtime

    monkeypatch.setenv("OCR_PROVIDER", "local")
    get_settings.cache_clear()
    # A page with text, rendered to an image: what a scanner would have produced.
    image = render_page(build_pdf(["Refunds are accepted within 30 days."]), 0)
    model = runtime.ocr_model(None, Project(chat_provider="anthropic", chat_model="x"))
    assert "within30days" in (await transcribe_page(model, image)).replace(" ", "")


def test_local_ocr_names_the_missing_extra(monkeypatch: pytest.MonkeyPatch) -> None:
    import sys

    from src.ingestion.ocr import LocalOcr

    monkeypatch.setitem(sys.modules, "rapidocr", None)
    with pytest.raises(OcrUnavailableError, match="ocr-local"):
        LocalOcr()
