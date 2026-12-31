"""Images an owner uploads for the widget: the bot avatar and the mascot launcher."""

import re
import secrets
from typing import Annotated

from fastapi import APIRouter, File, Response, UploadFile, status

from ...config import get_settings
from ...storage import StorageKeyError, get_storage
from ..deps import ManagingActor, SessionDep, owned_project
from ..errors import ApiError, EmptyFile, NotFound

router = APIRouter(prefix="/v1", tags=["assets"])

MAX_ASSET_BYTES = 2 * 1024 * 1024
READ_CHUNK_BYTES = 256 * 1024
CONTENT_TYPES = {
    "png": "image/png",
    "gif": "image/gif",
    "webp": "image/webp",
    "svg": "image/svg+xml",
}
_ASSET_NAME = re.compile(r"^[A-Za-z0-9_-]{16,64}\.(png|gif|webp|svg)$")
# SVG can carry script; anything that could run, load or navigate is refused outright.
_SVG_UNSAFE = re.compile(
    rb"<\s*(script|foreignobject|iframe|embed|object)\b|\son[a-z]+\s*=|javascript:|data:text/html",
    re.IGNORECASE,
)


class AssetTooLarge(ApiError):
    code = "payload_too_large"

    def __init__(self) -> None:
        super().__init__("Images are limited to 2 MB.", 413)


class UnsupportedAsset(ApiError):
    code = "unsupported_image"

    def __init__(self) -> None:
        super().__init__("Upload a PNG, WebP, GIF or plain SVG image.", 415)


def image_kind(data: bytes) -> str | None:
    """The image format from the file's own bytes, never from its name or declared type."""
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    head = data[:1024].lstrip().lower()
    if (head.startswith(b"<svg") or head.startswith(b"<?xml")) and b"<svg" in head:
        return None if _SVG_UNSAFE.search(data) else "svg"
    return None


async def _read_capped(file: UploadFile) -> bytes:
    buffer = bytearray()
    while chunk := await file.read(READ_CHUNK_BYTES):
        buffer.extend(chunk)
        if len(buffer) > MAX_ASSET_BYTES:
            raise AssetTooLarge()
    return bytes(buffer)


def _storage_key(name: str) -> str:
    return f"assets/{name}"


@router.post("/projects/{project_id}/assets", status_code=status.HTTP_201_CREATED)
async def upload_asset(
    project_id: str,
    session: SessionDep,
    actor: ManagingActor,
    file: Annotated[UploadFile, File()],
) -> dict[str, str]:
    await owned_project(session, actor, project_id)
    data = await _read_capped(file)
    if not data:
        raise EmptyFile("uploaded file is empty")
    kind = image_kind(data)
    if kind is None:
        raise UnsupportedAsset()

    # An unguessable name: assets are public so any site embedding the widget can load them.
    name = f"{secrets.token_urlsafe(18)}.{kind}"
    await get_storage().put(_storage_key(name), data, CONTENT_TYPES[kind])
    base = get_settings().api_public_url.rstrip("/")
    return {"url": f"{base}/v1/assets/{name}"}


@router.get("/assets/{name}")
async def get_asset(name: str) -> Response:
    match = _ASSET_NAME.match(name)
    if not match:
        raise NotFound("asset not found")
    try:
        data = await get_storage().get(_storage_key(name))
    except (KeyError, FileNotFoundError, StorageKeyError):
        raise NotFound("asset not found") from None
    except Exception as exc:
        # S3 reports a missing key with its own error type.
        if "NoSuchKey" in type(exc).__name__ or "NoSuchKey" in str(exc):
            raise NotFound("asset not found") from None
        raise
    headers = {
        # Names are never reused, so a cached copy never goes stale.
        "Cache-Control": "public, max-age=31536000, immutable",
        "X-Content-Type-Options": "nosniff",
        "Cross-Origin-Resource-Policy": "cross-origin",
    }
    if match.group(1) == "svg":
        headers["Content-Security-Policy"] = "default-src 'none'; style-src 'unsafe-inline'"
    return Response(data, media_type=CONTENT_TYPES[match.group(1)], headers=headers)
