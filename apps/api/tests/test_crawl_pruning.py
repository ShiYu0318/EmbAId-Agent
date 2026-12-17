import asyncio
from collections.abc import Iterator
from typing import Any

import pytest
from httpx import AsyncClient

from src.ingestion import jobs, runtime
from src.search.factory import set_search_backend
from tests.fakes import FakeEmbeddings, FakeSearchBackend

ROOT = "https://example.test"
OLD = ROOT + "/old"


class Website:
    def __init__(self) -> None:
        self.content = {ROOT: article("Index", "/old"), OLD: article("Old")}

    async def fetch(self, url: str) -> str | None:
        return self.content.get(url)


def article(title: str, *paths: str) -> str:
    links = "".join(f'<a href="{path}">Link</a>' for path in paths)
    return f"<title>{title}</title><main>{title * 100}{links}</main>"


@pytest.fixture
def site() -> Iterator[tuple[Website, FakeSearchBackend]]:
    backend = FakeSearchBackend()
    web = Website()
    set_search_backend(backend)
    runtime.set_overrides(page_fetcher=web, search_backend=backend, embeddings=FakeEmbeddings())
    try:
        yield web, backend
    finally:
        runtime.clear_overrides()
        set_search_backend(None)


@pytest.mark.parametrize(
    "case",
    [
        "unavailable",
        "robots",
        "blank",
        "capped",
        "frontier",
        "dispatch",
        "cancel",
        "queue",
        "superseded",
        "exact",
    ],
)
async def test_prune_only_after_complete_recrawl(
    authed_client: AsyncClient,
    site: tuple[Website, FakeSearchBackend],
    monkeypatch: pytest.MonkeyPatch,
    case: str,
) -> None:
    client = authed_client
    web, backend = site
    project = (await client.post("/v1/projects", json={"name": "KB"})).json()["id"]
    base = f"/v1/projects/{project}"
    config = {"url": ROOT, "delay": 0, "max_pages": 3}
    source = await client.post(f"{base}/sources", json={"type": "url_crawl", "config": config})
    path = f"/v1/sources/{source.json()['id']}/reindex"
    docs = (await client.get(f"{base}/documents")).json()
    old = next(d["id"] for d in docs if d["title"] == "Old")

    async def retained() -> bool:
        docs = (await client.get(f"{base}/documents")).json()
        in_db = any(doc["id"] == old for doc in docs)
        in_search = any(chunk.document_id == old for chunk in backend.chunks.values())
        assert in_db == in_search
        return in_db

    assert await retained()
    web.content = {ROOT: article("Index", "/new"), ROOT + "/new": article("New")}
    if case == "unavailable":
        web.content.pop(ROOT + "/new")
    if case == "robots":
        web.content[ROOT + "/robots.txt"] = "User-agent: *\nDisallow: /new"
    if case == "blank":
        web.content[ROOT + "/new"] = "<main></main>"

        async def no_browser(url: str) -> None:
            return None

        monkeypatch.setattr("src.ingestion.web.render_with_playwright", no_browser)
    if case == "exact":
        web.content[ROOT] = article("Index", "/new", "/other")
        web.content[ROOT + "/other"] = article("Other")
    if case == "capped":
        web.content[ROOT] = article("Index", "/new", "/other", "/old")
        web.content[ROOT + "/other"] = article("Other")
    if case == "frontier":
        # Unique URLs with identical text hit the URL budget before the readable-page cap.
        paths = [f"/dup{i}" for i in range(30)]
        web.content = {ROOT + link: article("Duplicate") for link in paths}
        web.content[ROOT] = article("Index", *paths, "/old")

    pending = []

    async def enqueue(name: str, *args: Any) -> str | None:
        if name == "ingest_source" and case == "cancel":
            return "queued"
        if name == "ingest_document":
            pending.append(args)
            if case in {"queue", "superseded"}:
                return "queued"
            if case == "dispatch" and len(pending) == 2:
                raise OSError("unavailable")
            if case == "cancel":
                raise asyncio.CancelledError
        return None

    monkeypatch.setattr(jobs, "enqueue", enqueue)
    if case == "exact":
        assert (await client.post(path)).status_code == 200
        assert not await retained()
        return
    if case == "cancel":
        assert (await client.post(path)).status_code == 200
        with pytest.raises(asyncio.CancelledError):
            await jobs.ingest_source({}, source.json()["id"])
    else:
        assert (await client.post(path)).status_code == 200
    assert await retained()
    if case == "superseded":
        assert len(pending) == 2
        from src.db.session import session_scope
        from src.ingestion import crawl_progress

        # A newer discovery supersedes an indexer that has yet to run cleanup.
        async with session_scope() as session:
            await crawl_progress.reset(session, source.json()["id"])
        await jobs._prune_missing_pages({}, project, source.json()["id"], pending[0][2])
        assert await retained()
    if case == "queue":
        assert len(pending) == 2
        await jobs.ingest_document({}, *pending[1])
        assert await retained()
        await jobs.ingest_document({}, *pending[0])
        assert not await retained()


class RedirectingWebsite(Website):
    """A fake site whose fetcher reports where a redirect landed, like HttpPageFetcher."""

    def __init__(self) -> None:
        super().__init__()
        self.redirects: dict[str, str] = {}
        self.last_url: str | None = None

    async def fetch(self, url: str) -> str | None:
        self.last_url = self.redirects.get(url, url)
        return self.content.get(self.last_url)


async def test_link_that_now_redirects_off_site_is_removed_even_when_capped(
    authed_client: AsyncClient,
) -> None:
    backend = FakeSearchBackend()
    web = RedirectingWebsite()
    ad = ROOT + "/ad"
    web.content = {
        ROOT: article("Index", "/ad", "/more", "/extra"),
        ad: article("Ad"),
        ROOT + "/more": article("More"),
        ROOT + "/extra": article("Extra"),
    }
    set_search_backend(backend)
    runtime.set_overrides(page_fetcher=web, search_backend=backend, embeddings=FakeEmbeddings())
    try:
        project = (await authed_client.post("/v1/projects", json={"name": "Dept"})).json()["id"]
        created = await authed_client.post(
            f"/v1/projects/{project}/sources",
            json={"type": "url_crawl", "config": {"url": ROOT, "delay": 0, "max_pages": 3}},
        )
        source = created.json()["id"]
        listed = await authed_client.get(f"/v1/projects/{project}/documents")
        titles = {doc["title"] for doc in listed.json()}
        assert "Ad" in titles

        # The department turns the link into an ad redirector that lands on a news portal.
        web.redirects[ad] = "https://news.example.org/story"
        web.content["https://news.example.org/story"] = article("Portal")
        await authed_client.post(f"/v1/sources/{source}/reindex")

        docs = (await authed_client.get(f"/v1/projects/{project}/documents")).json()
        titles = {doc["title"] for doc in docs}
        assert "Ad" not in titles and "Portal" not in titles
        ad_id = {doc["url"]: doc["id"] for doc in docs}.get(ad)
        assert ad_id is None
    finally:
        runtime.clear_overrides()
        set_search_backend(None)
