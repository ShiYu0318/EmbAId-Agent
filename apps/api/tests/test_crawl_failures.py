from collections.abc import Iterator

import pytest
from httpx import AsyncClient

from src.ingestion import jobs, runtime, web
from src.ingestion.crawl_errors import INTERNAL_ERROR_MESSAGE, CrawlFailure
from src.ingestion.web import HttpPageFetcher, crawl_site
from src.search.factory import set_search_backend
from tests.fakes import FakeEmbeddings, FakeSearchBackend


@pytest.fixture
def ingestion_env() -> Iterator[FakeSearchBackend]:
    backend = FakeSearchBackend()
    set_search_backend(backend)
    runtime.set_overrides(
        search_backend=backend, embeddings=FakeEmbeddings(), chat_model=None, storage=None
    )
    yield backend
    runtime.clear_overrides()
    set_search_backend(None)


async def _project(client: AsyncClient) -> str:
    response = await client.post("/v1/projects", json={"name": "KB"})
    return response.json()["id"]


class _StaticFetcher:
    def __init__(self, responses: dict[str, str]) -> None:
        self.responses = responses
        self.requested_urls: list[str] = []

    async def fetch(self, url: str) -> str | None:
        self.requested_urls.append(url)
        return self.responses.get(url)


class _StubResponse:
    def __init__(self, status_code: int, body: bytes = b"") -> None:
        self.status_code = status_code
        self.is_redirect = False
        self.headers: dict[str, str] = {}
        self.encoding = "utf-8"
        self._body = body

    async def aiter_bytes(self):  # type: ignore[no-untyped-def]
        if self._body:
            yield self._body

    async def __aenter__(self) -> "_StubResponse":
        return self

    async def __aexit__(self, *args: object) -> None:
        return None


def _patch_http_routes(
    monkeypatch: pytest.MonkeyPatch, routes: dict[str, _StubResponse | Exception]
) -> list[str]:
    requested: list[str] = []

    class _Client:
        def stream(self, method: str, url: str) -> _StubResponse:
            requested.append(url)
            target = routes.get(url, _StubResponse(404))
            if isinstance(target, Exception):
                raise target
            return target

        async def aclose(self) -> None:
            return None

    async def _allow_url(url: str) -> None:
        return None

    monkeypatch.setattr(web, "pinned_client", lambda **kwargs: _Client())
    monkeypatch.setattr(web, "assert_public_url", _allow_url)
    return requested


async def test_robots_denial_is_saved_and_returned_by_api(
    authed_client: AsyncClient, ingestion_env: FakeSearchBackend
) -> None:
    project_id = await _project(authed_client)
    fetcher = _StaticFetcher({"https://example.test/robots.txt": "User-agent: *\nDisallow: /"})
    runtime.set_overrides(page_fetcher=fetcher)

    created = await authed_client.post(
        f"/v1/projects/{project_id}/sources",
        json={"type": "url_crawl", "config": {"url": "https://example.test/"}},
    )
    assert created.status_code == 201
    source = (await authed_client.get(f"/v1/projects/{project_id}/sources")).json()[0]
    assert source["status"] == "failed"
    assert source["failed_step"] == "fetch"
    assert "robots.txt" in source["last_error"]
    assert "disallowed" in source["last_error"]
    assert fetcher.requested_urls == ["https://example.test/robots.txt"]
    detail = await authed_client.get(f"/v1/sources/{source['id']}")
    assert detail.json()["last_error"] == source["last_error"]


@pytest.mark.parametrize(
    ("status_code", "expected"),
    [
        (401, "HTTP 401"),
        (403, "403 Forbidden"),
        (404, "HTTP 404"),
        (429, "HTTP 429"),
        (502, "HTTP 502"),
    ],
)
async def test_http_failure_reason_is_saved_through_real_fetcher_pipeline(
    authed_client: AsyncClient,
    ingestion_env: FakeSearchBackend,
    monkeypatch: pytest.MonkeyPatch,
    status_code: int,
    expected: str,
) -> None:
    project_id = await _project(authed_client)
    requested = _patch_http_routes(
        monkeypatch,
        {
            "https://example.test/robots.txt": _StubResponse(200, b""),
            "https://example.test": _StubResponse(status_code),
        },
    )

    created = await authed_client.post(
        f"/v1/projects/{project_id}/sources",
        json={"type": "url_crawl", "config": {"url": "https://example.test/"}},
    )
    assert created.status_code == 201
    source = (await authed_client.get(f"/v1/projects/{project_id}/sources")).json()[0]
    assert source["status"] == "failed"
    assert expected in source["last_error"]
    assert requested == ["https://example.test/robots.txt", "https://example.test"]


async def test_connection_error_masks_raw_exception_details(
    authed_client: AsyncClient,
    ingestion_env: FakeSearchBackend,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project_id = await _project(authed_client)
    _patch_http_routes(
        monkeypatch,
        {
            "https://example.test/robots.txt": _StubResponse(200, b""),
            "https://example.test": RuntimeError("internal-socket-secret-token"),
        },
    )

    await authed_client.post(
        f"/v1/projects/{project_id}/sources",
        json={"type": "url_crawl", "config": {"url": "https://example.test/"}},
    )
    source = (await authed_client.get(f"/v1/projects/{project_id}/sources")).json()[0]
    assert source["status"] == "failed"
    assert "connection or timeout error" in source["last_error"]
    assert "internal-socket-secret-token" not in source["last_error"]


async def test_unexpected_internal_error_is_masked_in_source_last_error(
    authed_client: AsyncClient,
    ingestion_env: FakeSearchBackend,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project_id = await _project(authed_client)

    async def explode(*args: object, **kwargs: object) -> list[object]:
        raise RuntimeError("sensitive stack detail")

    monkeypatch.setattr(jobs, "crawl_site", explode)

    await authed_client.post(
        f"/v1/projects/{project_id}/sources",
        json={"type": "url_crawl", "config": {"url": "https://example.test/"}},
    )
    source = (await authed_client.get(f"/v1/projects/{project_id}/sources")).json()[0]
    assert source["status"] == "failed"
    assert source["last_error"] == INTERNAL_ERROR_MESSAGE


async def test_crawl_site_skips_failing_subpages_and_blocked_robots(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    home_html = (
        "<html><title>Home</title><main>"
        '<a href="/blocked">Blocked</a>' + "Useful home content. " * 20 + "</main></html>"
    ).encode()
    _patch_http_routes(
        monkeypatch,
        {
            "https://example.test/robots.txt": _StubResponse(403),
            "https://example.test": _StubResponse(200, home_html),
            "https://example.test/blocked": _StubResponse(403),
        },
    )

    pages = await crawl_site(
        "https://example.test/", fetcher=HttpPageFetcher(), allow_render=False, delay=0
    )
    assert len(pages) == 1
    assert "Useful home content" in pages[0].text


async def test_crawl_site_keeps_one_copy_of_a_page_served_at_several_urls() -> None:
    home = (
        "<html><title>Home</title><main>"
        '<a href="/index.php">Home</a><a href="/app/index.php">Home</a><a href="/news">News</a>'
        + "Department home. " * 20
        + "</main></html>"
    )
    news = "<html><title>News</title><main>" + "Latest news. " * 20 + "</main></html>"
    fetcher = _StaticFetcher(
        {
            "https://example.test": home,
            "https://example.test/index.php": home,
            "https://example.test/app/index.php": home,
            "https://example.test/news": news,
        }
    )

    pages = await crawl_site(
        "https://example.test/",
        max_pages=2,
        fetcher=fetcher,
        respect_robots=False,
        allow_render=False,
        delay=0,
    )

    # The two duplicates do not use up the page limit, so the news page still fits.
    assert [page.url for page in pages] == ["https://example.test", "https://example.test/news"]


@pytest.mark.parametrize(
    ("status_code", "message"),
    [(401, "HTTP 401"), (403, "403 Forbidden"), (404, "HTTP 404"), (429, "HTTP 429"), (503, "503")],
)
async def test_http_fetcher_reports_status_without_network(
    monkeypatch: pytest.MonkeyPatch, status_code: int, message: str
) -> None:
    _patch_http_routes(monkeypatch, {"https://example.test/": _StubResponse(status_code)})
    with pytest.raises(CrawlFailure, match=message):
        await HttpPageFetcher().fetch("https://example.test/")


@pytest.mark.parametrize("max_pages", [0, 501, 1.5, True, "12"])
async def test_crawl_page_limit_rejects_out_of_range_or_non_integer(
    authed_client: AsyncClient, max_pages: object
) -> None:
    project_id = await _project(authed_client)
    created = await authed_client.post(
        f"/v1/projects/{project_id}/sources",
        json={
            "type": "url_crawl",
            "config": {"url": "https://example.test/", "max_pages": max_pages},
        },
    )
    assert created.status_code == 400
    assert "between 1 and 500" in created.text


@pytest.mark.parametrize("queued", [False, True])
async def test_crawl_progress_tracks_discovery_and_indexing(
    authed_client: AsyncClient,
    ingestion_env: FakeSearchBackend,
    monkeypatch: pytest.MonkeyPatch,
    queued: bool,
) -> None:
    project_id = await _project(authed_client)
    base = f"/v1/projects/{project_id}/sources"
    snapshots = []

    class Fetcher(_StaticFetcher):
        async def fetch(self, url: str) -> str | None:
            if url == "https://example.test/second":
                listing = await authed_client.get(base)
                snapshots.append(listing.json()[0])
            return await super().fetch(url)

    fetcher = Fetcher(
        {
            "https://example.test": '<main>First document. <a href="/second">Read next</a>'
            '<a href="/broken">Broken link</a></main>',
            "https://example.test/second": "<main>Second document.</main>",
        }
    )
    runtime.set_overrides(page_fetcher=fetcher)
    queued_jobs = []

    async def enqueue(name, *args):
        if queued:
            queued_jobs.append((name, args))
            return name
        return None

    monkeypatch.setattr(jobs, "enqueue", enqueue)
    response = await authed_client.post(
        base,
        json={
            "type": "url_crawl",
            "config": {"url": "https://example.test/", "delay": 0},
        },
    )
    assert response.status_code == 201
    source_id = response.json()["id"]
    path = f"/v1/sources/{source_id}"
    if queued:
        assert queued_jobs.pop(0) == ("ingest_source", (source_id,))
        await jobs.ingest_source({}, source_id)
        indexing = (await authed_client.get(path)).json()
        assert indexing["status"] == "processing"
        assert indexing["progress"]["phase"] == "indexing"
        assert indexing["progress"]["documents_total"] == 2
        assert indexing["progress"]["documents_indexed"] == 0
        documents = [args for job, args in queued_jobs if job == "ingest_document"]
        assert len(documents) == 2
        for args in documents:
            await jobs.ingest_document({}, *args)
            assert (await jobs.ingest_document({}, *args))["status"] == "skipped"
        # The page that finished the crawl queued the starter questions, once.
        assert [entry for entry in queued_jobs if entry[0] != "ingest_document"] == [
            ("generate_starters", (project_id, source_id))
        ]

    assert snapshots[0]["status"] == "processing"
    assert snapshots[0]["progress"]["phase"] == "crawling"
    assert snapshots[0]["progress"]["pages_fetched"] == 1
    done = (await authed_client.get(path)).json()
    assert done["status"] == "ready"
    assert done["progress"]["phase"] == "finished"
    assert done["progress"]["pages_failed"] == 1
    assert done["progress"]["page_error"]
    assert done["progress"]["documents_indexed"] == 2
    assert done["progress"]["documents_failed"] == 0


async def test_crawl_reports_partial_indexing_when_dispatch_fails(
    authed_client: AsyncClient,
    ingestion_env: FakeSearchBackend,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project_id = await _project(authed_client)
    base = f"/v1/projects/{project_id}"
    runtime.set_overrides(
        page_fetcher=_StaticFetcher(
            {
                "https://example.test": '<main>First document. <a href="/next">Next</a></main>',
                "https://example.test/next": "<main>Second document.</main>",
            }
        )
    )
    dispatches = 0

    async def enqueue(name, *args):
        nonlocal dispatches
        if name == "ingest_document":
            dispatches += 1
            if dispatches == 2:
                raise OSError("Queue connection lost")
        return None

    monkeypatch.setattr(jobs, "enqueue", enqueue)
    created = await authed_client.post(
        f"{base}/sources",
        json={"type": "url_crawl", "config": {"url": "https://example.test/", "delay": 0}},
    )
    source_id = created.json()["id"]
    source = (await authed_client.get(f"/v1/sources/{source_id}")).json()
    assert source["status"] == "ready"
    assert source["progress"]["phase"] == "finished"
    assert source["progress"]["documents_indexed"] == 1
    assert source["progress"]["documents_failed"] == 1
    docs = (await authed_client.get(f"{base}/documents")).json()
    assert {doc["status"] for doc in docs} == {"ready", "failed"}


async def test_crawl_fetch_failure_keeps_existing_document_and_index(
    authed_client: AsyncClient, ingestion_env: FakeSearchBackend
) -> None:
    project_id = await _project(authed_client)
    base = f"/v1/projects/{project_id}"
    fetcher = _StaticFetcher({"https://example.test": "<main>Original content.</main>"})
    runtime.set_overrides(page_fetcher=fetcher)
    created = await authed_client.post(
        f"{base}/sources",
        json={"type": "url_crawl", "config": {"url": "https://example.test/", "delay": 0}},
    )
    source_id = created.json()["id"]
    original_chunks = ingestion_env.chunks.copy()
    assert original_chunks

    fetcher.responses.clear()
    rerun = await authed_client.post(f"/v1/sources/{source_id}/reindex")
    assert rerun.status_code == 200
    failed = (await authed_client.get(f"/v1/sources/{source_id}")).json()
    assert failed["status"] == "failed"
    assert failed["progress"]["phase"] == "finished"
    assert ingestion_env.chunks == original_chunks
    docs = (await authed_client.get(f"{base}/documents")).json()
    assert len(docs) == 1
    assert docs[0]["status"] == "ready"


async def test_recovery_finishes_legacy_processing_crawl(
    authed_client: AsyncClient,
    ingestion_env: FakeSearchBackend,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from src.db.models import IngestionSource
    from src.db.session import session_scope
    from src.ingestion import crawl_progress, status

    async def queued(*args, **kwargs):
        return "queued"

    monkeypatch.setattr(jobs, "dispatch_source", queued)
    project_id = await _project(authed_client)
    created = await authed_client.post(
        f"/v1/projects/{project_id}/sources",
        json={"type": "url_crawl", "config": {"url": "https://example.test/"}},
    )
    source_id = created.json()["id"]
    async with session_scope() as session:
        assert await crawl_progress.start(session, source_id)
        source = await session.get(IngestionSource, source_id)
        assert source is not None
        source.ingestion_deadline = None
        source.ingestion_step = None

    await status.recover_stale_jobs()
    detail = (await authed_client.get(f"/v1/sources/{source_id}")).json()
    assert detail["status"] == "failed"
    assert detail["failed_step"] is None
    assert detail["last_error"] == status.EXPIRED
    assert detail["progress"]["phase"] == "finished"


def _redirect(location: str) -> _StubResponse:
    response = _StubResponse(302)
    response.is_redirect = True
    response.headers = {"location": location}
    return response


def _html(title: str, body: str, links: str = "") -> _StubResponse:
    html = f"<html><title>{title}</title><main>{links}{body * 20}</main></html>"
    return _StubResponse(200, html.encode())


async def test_crawl_site_drops_links_that_redirect_to_another_site(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Department sites link news through their own ad redirector, which lands on a news portal.
    _patch_http_routes(
        monkeypatch,
        {
            "https://csie.example.test": _html(
                "Home",
                "Department home. ",
                '<a href="/ad?id=1">News</a><a href="/old-admissions">Admissions</a>',
            ),
            "https://csie.example.test/ad?id=1": _redirect("https://news.example.org/story"),
            "https://news.example.org/story": _html("Portal", "Someone else's story. "),
            "https://csie.example.test/old-admissions": _redirect("/admissions"),
            "https://csie.example.test/admissions": _html("Admissions", "Apply by March. "),
        },
    )

    pages = await crawl_site(
        "https://csie.example.test/",
        max_pages=10,
        respect_robots=False,
        allow_render=False,
        delay=0,
    )

    assert [page.url for page in pages] == [
        "https://csie.example.test",
        "https://csie.example.test/admissions",
    ]
    assert all("Someone else's story" not in page.text for page in pages)


async def test_crawl_site_follows_the_start_page_to_its_canonical_host(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_http_routes(
        monkeypatch,
        {
            "https://csie.example.test": _redirect("https://www.csie.example.test/"),
            "https://www.csie.example.test/": _html(
                "Home", "Department home. ", '<a href="/faculty">Faculty</a>'
            ),
            "https://www.csie.example.test/faculty": _html("Faculty", "Our professors. "),
        },
    )

    pages = await crawl_site(
        "https://csie.example.test/",
        max_pages=10,
        respect_robots=False,
        allow_render=False,
        delay=0,
    )

    assert [page.url for page in pages] == [
        "https://www.csie.example.test/",
        "https://www.csie.example.test/faculty",
    ]


async def test_recrawl_removes_pages_the_site_no_longer_has(
    authed_client: AsyncClient, ingestion_env: FakeSearchBackend
) -> None:
    project_id = await _project(authed_client)
    base = f"/v1/projects/{project_id}"
    home = (
        '<html><title>Home</title><main><a href="/notice">Notice</a>'
        + "Department home. " * 20
        + "</main></html>"
    )
    notice = "<html><title>Notice</title><main>" + "Exam deadline moved. " * 20 + "</main></html>"
    fetcher = _StaticFetcher({"https://example.test": home, "https://example.test/notice": notice})
    runtime.set_overrides(page_fetcher=fetcher)
    created = await authed_client.post(
        f"{base}/sources",
        json={"type": "url_crawl", "config": {"url": "https://example.test/", "delay": 0}},
    )
    source_id = created.json()["id"]
    docs = (await authed_client.get(f"{base}/documents")).json()
    assert sorted(doc["title"] for doc in docs) == ["Home", "Notice"]
    notice_id = next(doc["id"] for doc in docs if doc["title"] == "Notice")

    # The notice is taken down: the next crawl must stop answering from it.
    fetcher.responses = {"https://example.test": home.replace('<a href="/notice">Notice</a>', "")}
    rerun = await authed_client.post(f"/v1/sources/{source_id}/reindex")
    assert rerun.status_code == 200

    docs = (await authed_client.get(f"{base}/documents")).json()
    assert [doc["title"] for doc in docs] == ["Home"]
    assert all(chunk.document_id != notice_id for chunk in ingestion_env.chunks.values())


async def test_redirects_respect_destination_robots_and_origin_before_request(monkeypatch):
    original = "https://csie.example.test"
    host = "https://www.csie.example.test"
    requested = _patch_http_routes(
        monkeypatch,
        {
            original + "/robots.txt": _StubResponse(200),
            original: _redirect(host + "/home"),
            host + "/robots.txt": _StubResponse(200, b"User-agent: *\nDisallow: /blocked"),
            host + "/home": _html("Home", "News", '<a href="/go">Go</a><a href="/out">Out</a>'),
            host + "/go": _redirect("/blocked"),
            host + "/out": _redirect("https://elsewhere.example.test/"),
        },
    )
    pages = await crawl_site(original, allow_render=False, delay=0)
    assert [page.url for page in pages] == [host + "/home"]
    assert requested == [
        original + "/robots.txt",
        original,
        host + "/robots.txt",
        host + "/home",
        host + "/go",
        host + "/out",
    ]


async def test_redirected_start_can_be_denied_by_destination(monkeypatch):
    original = "https://csie.example.test"
    host = "https://www.csie.example.test"
    requested = _patch_http_routes(
        monkeypatch,
        {
            original + "/robots.txt": _StubResponse(200),
            original: _redirect(host + "/private"),
            host + "/robots.txt": _StubResponse(200, b"User-agent: *\nDisallow: /private"),
        },
    )
    with pytest.raises(web.RobotsDeniedError):
        await crawl_site(original, allow_render=False, delay=0)
    assert host + "/private" not in requested


_SITE_MENU = (
    '<div class="module module-menu"><ul class="cgmenu">'
    '<li><a href="/about">認識中大</a></li><li><a href="/teaching">教學</a></li>'
    '<li><a href="/life">校園生活</a></li><li><a href="/contact">聯絡我們</a></li>'
    "</ul></div>"
)


def _campus_page(title: str, body: str) -> str:
    return f"<html><title>{title}</title><main>{_SITE_MENU}{body}</main></html>"


@pytest.mark.parametrize("structured", [False, True])
async def test_crawl_drops_the_menu_every_page_repeats_but_keeps_one_page_lists(
    monkeypatch: pytest.MonkeyPatch, structured: bool
) -> None:
    if structured:
        pytest.importorskip("scrapling")
        pytest.importorskip("markdownify")
    monkeypatch.setattr(web.get_settings(), "crawl_structured_content", structured)
    departments = (
        '<div class="module module-menu"><ul class="cgmenu">'
        '<li><a href="/chinese">中國文學系</a></li><li><a href="/physics">物理學系</a></li>'
        "</ul></div>"
    )
    fetcher = _StaticFetcher(
        {
            "https://ncu.test": _campus_page("首頁", "<p>歡迎來到中央大學。</p>"),
            "https://ncu.test/about": _campus_page("認識中大", "<p>創校於 1915 年。</p>"),
            "https://ncu.test/teaching": _campus_page("教學", "<h2>教學單位</h2>" + departments),
            "https://ncu.test/life": _campus_page("校園生活", "<p>社團超過一百個。</p>"),
            "https://ncu.test/contact": _campus_page("聯絡我們", "<p>電話 03-422-7151</p>"),
        }
    )

    pages = await crawl_site(
        "https://ncu.test/", fetcher=fetcher, allow_render=False, delay=0, respect_robots=False
    )

    by_title = {page.title: page.text for page in pages}
    assert len(by_title) == 5
    for text in by_title.values():
        assert "校園生活" not in text
        assert "聯絡我們" not in text
    assert "中國文學系" in by_title["教學"]
    assert "物理學系" in by_title["教學"]
    if structured:
        assert "## 教學單位" in by_title["教學"]
    assert "創校於 1915 年" in by_title["認識中大"]
    # The pages' raw HTML is only needed while the crawl runs.
    assert all(not page.html for page in pages)
