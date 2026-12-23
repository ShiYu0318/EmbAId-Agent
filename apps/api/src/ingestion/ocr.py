"""OCR for PDF pages without a text layer, with a vision-capable chat model or on this machine.

Scanned pages are rendered to grayscale PNG with pypdfium2 (the optional ``ocr`` extra) and
transcribed by the configured chat model, or by RapidOCR (the ``ocr-local`` extra) when
OCR_PROVIDER=local, which keeps the pages on the API host. Each page is rendered, transcribed, and
released as one unit, and at most ``MAX_CONCURRENCY`` units run at once, so no more than that many
page images are held in memory. The PNG is encoded with the standard library, so no image library
is needed.

PDFium is not thread-safe, so every call into it goes through one process-wide lock, even for
different documents rendered from different threads.
"""

import asyncio
import base64
import struct
import threading
import zlib
from collections.abc import Sequence
from typing import Any

from langchain_core.messages import HumanMessage

from ..rag.text import message_text

MAX_CONCURRENCY = 4  # matches contextual.MAX_CONCURRENCY; also caps page images held in memory
RENDER_SCALE = 2.0  # 144 DPI: legible for scanned text without oversized images
MAX_RENDER_SIDE = 2000  # pixels; caps oversized pages such as posters or large scans

_PDFIUM_LOCK = threading.Lock()

OCR_PROMPT = (
    "Transcribe all text on this scanned document page exactly as written, in its original "
    "language. Keep the reading order, paragraphs, and table rows. Do not translate, correct, "
    "summarize, or add any commentary. Write [illegible] for unreadable words. If the page has "
    "no text, reply with nothing."
)


class OcrUnavailableError(RuntimeError):
    """OCR was requested but cannot run: missing extra, model, or image support."""


def _pdfium() -> Any:
    try:
        import pypdfium2 as pdfium
    except ImportError as exc:
        raise OcrUnavailableError(
            "OCR needs the 'ocr' extra; install it with: uv sync --extra ocr"
        ) from exc
    return pdfium


def render_scale(width_pt: float, height_pt: float, max_side: int = MAX_RENDER_SIDE) -> float:
    """The render scale for a page, capped so its longer side fits within ``max_side`` pixels."""
    longest = max(width_pt, height_pt, 1.0)
    return min(RENDER_SCALE, max_side / longest)


def render_page(data: bytes, index: int, max_side: int = MAX_RENDER_SIDE) -> bytes:
    """Render one zero-based PDF page to a grayscale PNG, holding the PDFium lock throughout."""
    pdfium = _pdfium()
    with _PDFIUM_LOCK:
        document = pdfium.PdfDocument(data)
        try:
            page = document[index]
            try:
                width, height = page.get_size()
                bitmap = page.render(scale=render_scale(width, height, max_side), grayscale=True)
                try:
                    return encode_grayscale_png(
                        bitmap.buffer, bitmap.width, bitmap.height, bitmap.stride
                    )
                finally:
                    bitmap.close()
            finally:
                page.close()
        finally:
            document.close()


def encode_grayscale_png(buffer: Any, width: int, height: int, stride: int) -> bytes:
    """Encode 8-bit grayscale pixels, ``stride`` bytes per row, as a PNG file."""
    raw = bytes(buffer)
    rows = b"".join(b"\x00" + raw[row * stride : row * stride + width] for row in range(height))

    def chunk(tag: bytes, body: bytes) -> bytes:
        crc = zlib.crc32(tag + body) & 0xFFFFFFFF
        return struct.pack(">I", len(body)) + tag + body + struct.pack(">I", crc)

    header = struct.pack(">IIBBBBB", width, height, 8, 0, 0, 0, 0)  # 8-bit grayscale
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", header)
        + chunk(b"IDAT", zlib.compress(rows, 6))
        + chunk(b"IEND", b"")
    )


class LocalOcr:
    """Reads page images on this machine. The recognition models come with the package."""

    # The engine uses every core for one page already, and its sessions are shared.
    _lock = threading.Lock()
    _engine: Any = None

    def __init__(self) -> None:
        try:
            from rapidocr import RapidOCR
        except ImportError as exc:
            raise OcrUnavailableError(
                "OCR_PROVIDER=local needs the 'ocr-local' extra; install it with: "
                "uv sync --extra ocr-local"
            ) from exc
        with LocalOcr._lock:
            if LocalOcr._engine is None:
                LocalOcr._engine = RapidOCR(params={"Global.log_level": "warning"})

    def read(self, image: bytes) -> str:
        with LocalOcr._lock:
            result = LocalOcr._engine(image)
        if result.boxes is None or result.txts is None:
            return ""
        return reading_order(
            [
                (min(p[0] for p in box), min(p[1] for p in box), max(p[1] for p in box), text)
                for box, text in zip(result.boxes, result.txts, strict=True)
            ]
        )


def reading_order(lines: Sequence[tuple[float, float, float, str]]) -> str:
    """Join (left, top, bottom, text) boxes into rows, so table cells stay on their row."""
    rows: list[tuple[float, float, list[tuple[float, str]]]] = []
    for left, top, bottom, text in sorted(lines, key=lambda line: line[1] + line[2]):
        middle = (top + bottom) / 2
        if rows and rows[-1][0] <= middle <= rows[-1][1]:
            rows[-1][2].append((left, text))
        else:
            rows.append((top, bottom, [(left, text)]))
    return "\n".join(" ".join(text for _, text in sorted(cells)) for _, _, cells in rows)


async def transcribe_page(model: Any, image: bytes) -> str:
    """Transcribe one page image."""
    if isinstance(model, LocalOcr):
        try:
            return (await asyncio.to_thread(model.read, image)).strip()
        except Exception as exc:
            raise OcrUnavailableError(f"local OCR failed ({type(exc).__name__})") from exc
    message = HumanMessage(
        content=[
            {"type": "text", "text": OCR_PROMPT},
            {
                "type": "image",
                "base64": base64.b64encode(image).decode("ascii"),
                "mime_type": "image/png",
            },
        ]
    )
    try:
        response = await model.ainvoke([message])
    except Exception as exc:
        raise OcrUnavailableError(
            f"the OCR model could not read a page image ({type(exc).__name__}: {exc}); "
            "check that the model supports images"
        ) from exc
    return message_text(response.content).strip()


async def ocr_pages(
    model: Any,
    data: bytes,
    page_indexes: Sequence[int],
    concurrency: int = MAX_CONCURRENCY,
) -> dict[int, str]:
    """OCR the given pages with at most ``concurrency`` pages in flight.

    Rendering stays serialized behind the PDFium lock; only the model calls overlap. A page's
    image lives only while it holds a slot, which bounds memory. The first failure cancels the
    remaining pages.
    """
    semaphore = asyncio.Semaphore(max(1, concurrency))

    async def recognize(index: int) -> str:
        async with semaphore:
            image = await asyncio.to_thread(render_page, data, index)
            return await transcribe_page(model, image)

    tasks = [asyncio.ensure_future(recognize(index)) for index in page_indexes]
    try:
        texts = await asyncio.gather(*tasks)
    except BaseException:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        raise
    return dict(zip(page_indexes, texts, strict=True))


def merge_pages(page_texts: Sequence[str], recognized: dict[int, str]) -> list[str]:
    """Put OCR output back in place of the scanned pages, keeping the page order."""
    return [recognized.get(index, text) for index, text in enumerate(page_texts)]
