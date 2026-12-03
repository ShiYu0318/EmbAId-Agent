"""OCR for PDF pages without a text layer, using a vision-capable chat model.

Scanned pages are rendered to grayscale PNG with pypdfium2 (the optional ``ocr`` extra) and
transcribed one page at a time by the configured chat model. The PNG is encoded with the
standard library, so no image library is needed.
"""

import base64
import struct
import zlib
from collections.abc import Sequence
from typing import Any

from langchain_core.messages import HumanMessage

from .contextual import message_text

RENDER_SCALE = 2.0  # 144 DPI: legible for scanned text without oversized images

OCR_PROMPT = (
    "Transcribe all text on this scanned document page exactly as written, in its original "
    "language. Keep the reading order, paragraphs, and table rows. Do not translate, correct, "
    "summarize, or add any commentary. Write [illegible] for unreadable words. If the page has "
    "no text, reply with nothing."
)


class OcrUnavailableError(RuntimeError):
    """OCR was requested but cannot run: missing extra, model, or image support."""


def render_pages(
    data: bytes, page_indexes: Sequence[int], scale: float = RENDER_SCALE
) -> list[bytes]:
    """Render the given zero-based PDF pages to grayscale PNG images."""
    try:
        import pypdfium2 as pdfium
    except ImportError as exc:
        raise OcrUnavailableError(
            "OCR needs the 'ocr' extra; install it with: uv sync --extra ocr"
        ) from exc

    document = pdfium.PdfDocument(data)
    try:
        images: list[bytes] = []
        for index in page_indexes:
            page = document[index]
            bitmap = page.render(scale=scale, grayscale=True)
            try:
                images.append(
                    encode_grayscale_png(bitmap.buffer, bitmap.width, bitmap.height, bitmap.stride)
                )
            finally:
                bitmap.close()
                page.close()
        return images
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


async def transcribe_pages(model: Any, images: Sequence[bytes]) -> list[str]:
    """Ask the model to transcribe each page image; pages are sent one at a time."""
    texts: list[str] = []
    for image in images:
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
        texts.append(message_text(response))
    return texts


def merge_pages(page_texts: Sequence[str], recognized: dict[int, str]) -> list[str]:
    """Put OCR output back in place of the scanned pages, keeping the page order."""
    return [recognized.get(index, text) for index, text in enumerate(page_texts)]
