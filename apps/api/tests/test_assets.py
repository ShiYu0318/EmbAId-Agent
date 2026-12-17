import pytest
from httpx import AsyncClient

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64
GIF = b"GIF89a" + b"\x00" * 64
WEBP = b"RIFF\x24\x00\x00\x00WEBPVP8 " + b"\x00" * 64
SVG = b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 10 10"><circle r="4"/></svg>'


class MemoryStorage:
    def __init__(self) -> None:
        self.objects: dict[str, tuple[bytes, str]] = {}

    async def put(self, key: str, data: bytes, content_type: str) -> None:
        self.objects[key] = (data, content_type)

    async def get(self, key: str) -> bytes:
        return self.objects[key][0]

    async def delete(self, key: str) -> None:
        self.objects.pop(key, None)


@pytest.fixture
def storage(monkeypatch: pytest.MonkeyPatch) -> MemoryStorage:
    memory = MemoryStorage()
    monkeypatch.setattr("src.api.routers.assets.get_storage", lambda: memory)
    return memory


async def _project(client: AsyncClient) -> str:
    response = await client.post("/v1/projects", json={"name": "Look"})
    return response.json()["id"]


@pytest.mark.parametrize(
    ("filename", "data", "content_type"),
    [
        ("bot.png", PNG, "image/png"),
        ("mascot.gif", GIF, "image/gif"),
        ("mascot.webp", WEBP, "image/webp"),
        ("bot.svg", SVG, "image/svg+xml"),
    ],
)
async def test_uploaded_image_is_served_publicly(
    authed_client: AsyncClient,
    client: AsyncClient,
    storage: MemoryStorage,
    filename: str,
    data: bytes,
    content_type: str,
) -> None:
    project_id = await _project(authed_client)

    upload = await authed_client.post(
        f"/v1/projects/{project_id}/assets", files={"file": (filename, data, "image/whatever")}
    )

    assert upload.status_code == 201
    url = upload.json()["url"]
    assert url.startswith("http://localhost:8000/v1/assets/")
    served = await client.get(url.removeprefix("http://localhost:8000"), headers={})
    assert served.status_code == 200
    assert served.content == data
    assert served.headers["content-type"] == content_type
    assert served.headers["x-content-type-options"] == "nosniff"
    assert "immutable" in served.headers["cache-control"]
    if content_type == "image/svg+xml":
        assert "default-src 'none'" in served.headers["content-security-policy"]


@pytest.mark.parametrize(
    ("filename", "data", "status"),
    [
        ("notes.txt", b"hello there", 415),
        ("fake.png", b"<html>not an image</html>", 415),
        ("big.png", PNG + b"\x00" * (2 * 1024 * 1024), 413),
        ("empty.png", b"", 400),
        (
            "evil.svg",
            b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>',
            415,
        ),
        ("evil2.svg", b'<svg xmlns="http://www.w3.org/2000/svg" onload="alert(1)"></svg>', 415),
        ("evil3.svg", b'<svg><a href="javascript:alert(1)"><text>x</text></a></svg>', 415),
    ],
)
async def test_rejects_files_that_are_not_safe_images(
    authed_client: AsyncClient, storage: MemoryStorage, filename: str, data: bytes, status: int
) -> None:
    project_id = await _project(authed_client)

    upload = await authed_client.post(
        f"/v1/projects/{project_id}/assets", files={"file": (filename, data, "image/png")}
    )

    assert upload.status_code == status
    if status == 400:
        assert upload.json()["detail"]["code"] == "empty_file"
    assert storage.objects == {}


async def test_only_the_owner_uploads(
    authed_client: AsyncClient, client: AsyncClient, storage: MemoryStorage
) -> None:
    project_id = await _project(authed_client)
    other = await client.post(
        "/auth/signup", json={"email": "intruder@example.com", "password": "sup3r-secret-pass"}
    )
    headers = {"Authorization": f"Bearer {other.json()['access_token']}"}

    upload = await client.post(
        f"/v1/projects/{project_id}/assets",
        files={"file": ("bot.png", PNG, "image/png")},
        headers=headers,
    )

    assert upload.status_code == 404


async def test_unknown_asset_is_not_found(client: AsyncClient, storage: MemoryStorage) -> None:
    assert (await client.get("/v1/assets/missing.png")).status_code == 404
    assert (await client.get("/v1/assets/..%2Fsecret.png")).status_code == 404
