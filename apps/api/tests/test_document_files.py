from collections.abc import Iterator
from pathlib import Path

import pytest
from httpx import AsyncClient

from src.ingestion import runtime
from src.search.factory import set_search_backend
from src.storage import LocalStorage
from tests.fakes import FakeEmbeddings, FakeSearchBackend

ROOT = "https://example.test"


class Website:
    def __init__(self) -> None:
        self.content = {ROOT: _article("Index", "/old"), f"{ROOT}/old": _article("Old")}

    async def fetch(self, url: str) -> str | None:
        return self.content.get(url)


def _article(title: str, *paths: str) -> str:
    links = "".join(f'<a href="{path}">Link</a>' for path in paths)
    return f"<title>{title}</title><main>{title * 100}{links}</main>"


@pytest.fixture
def website() -> Website:
    return Website()


@pytest.fixture
def storage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, website: Website
) -> Iterator[LocalStorage]:
    local = LocalStorage(str(tmp_path / "objects"))
    for module in ("api.routers.documents", "api.routers.sources", "ingestion.runtime"):
        monkeypatch.setattr(f"src.{module}.get_storage", lambda: local)
    backend = FakeSearchBackend()
    set_search_backend(backend)
    runtime.set_overrides(
        page_fetcher=website, search_backend=backend, embeddings=FakeEmbeddings(), chat_model=None
    )
    yield local
    runtime.clear_overrides()
    set_search_backend(None)


async def _project(client: AsyncClient) -> str:
    return (await client.post("/v1/projects", json={"name": "KB"})).json()["id"]


async def _upload(client: AsyncClient, project: str, name: str) -> str:
    response = await client.post(
        f"/v1/projects/{project}/documents/upload",
        files={"file": (name, f"Contents of {name}.".encode(), "text/plain")},
    )
    return response.json()["document_id"]


async def _crawl(client: AsyncClient, project: str) -> str:
    response = await client.post(
        f"/v1/projects/{project}/sources",
        json={"type": "url_crawl", "config": {"url": ROOT, "delay": 0, "max_pages": 5}},
    )
    return response.json()["id"]


async def _titles(client: AsyncClient, project: str) -> dict[str, str]:
    documents = (await client.get(f"/v1/projects/{project}/documents")).json()
    return {document["title"]: document["id"] for document in documents}


def _stored(storage: LocalStorage) -> set[str]:
    """The ids of the documents that have a file."""
    return {path.parent.name for path in storage.root.rglob("*") if path.is_file()}


async def test_deleting_a_document_removes_its_file_only(
    authed_client: AsyncClient, storage: LocalStorage
) -> None:
    project = await _project(authed_client)
    doomed = await _upload(authed_client, project, "doomed.txt")
    kept = await _upload(authed_client, project, "kept.txt")
    assert _stored(storage) == {doomed, kept}

    assert (await authed_client.delete(f"/v1/documents/{doomed}")).status_code == 204

    assert _stored(storage) == {kept}


async def test_another_owner_cannot_remove_the_file(
    authed_client: AsyncClient, storage: LocalStorage
) -> None:
    document = await _upload(authed_client, await _project(authed_client), "mine.txt")
    other = await authed_client.post(
        "/auth/signup", json={"email": "intruder@example.com", "password": "an0ther-secret-pass"}
    )
    headers = {"Authorization": f"Bearer {other.json()['access_token']}"}

    response = await authed_client.delete(f"/v1/documents/{document}", headers=headers)

    assert response.status_code == 404
    assert _stored(storage) == {document}


async def test_a_failed_file_removal_keeps_the_document_so_it_can_be_deleted_again(
    authed_client: AsyncClient, storage: LocalStorage, monkeypatch: pytest.MonkeyPatch
) -> None:
    document = await _upload(authed_client, await _project(authed_client), "retry.txt")

    async def unavailable(prefix: str) -> None:
        raise OSError("storage is down")

    with monkeypatch.context() as patch:
        patch.setattr(storage, "delete_prefix", unavailable)
        with pytest.raises(OSError, match="storage is down"):
            await authed_client.delete(f"/v1/documents/{document}")
    assert (await authed_client.get(f"/v1/documents/{document}")).status_code == 200

    assert (await authed_client.delete(f"/v1/documents/{document}")).status_code == 204
    assert _stored(storage) == set()


async def test_deleting_a_source_removes_the_files_of_its_pages_only(
    authed_client: AsyncClient, storage: LocalStorage
) -> None:
    project = await _project(authed_client)
    upload = await _upload(authed_client, project, "kept.txt")
    source = await _crawl(authed_client, project)
    assert len(_stored(storage)) == 3

    assert (await authed_client.delete(f"/v1/sources/{source}")).status_code == 204

    assert _stored(storage) == {upload}


async def test_a_recrawl_removes_the_files_of_pages_that_are_gone(
    authed_client: AsyncClient, storage: LocalStorage, website: Website
) -> None:
    project = await _project(authed_client)
    source = await _crawl(authed_client, project)
    before = await _titles(authed_client, project)
    assert _stored(storage) == {before["Index"], before["Old"]}

    website.content = {ROOT: _article("Index", "/new"), f"{ROOT}/new": _article("New")}
    assert (await authed_client.post(f"/v1/sources/{source}/reindex")).status_code == 200

    after = await _titles(authed_client, project)
    assert set(after) == {"Index", "New"}
    assert _stored(storage) == {after["Index"], after["New"]}
