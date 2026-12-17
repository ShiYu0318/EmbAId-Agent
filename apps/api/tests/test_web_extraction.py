import pytest

from src.ingestion import web

HOME = "https://example.org"


def test_discover_navigation_but_keep_only_visible_article_text() -> None:
    html = """
    <title>校園資訊</title>
    <nav><a href="news/">News</a></nav>
    <article><header><h1>徵才</h1></header>第一份
    <span hidden>內部</span>公告<!-- ignore me --></article>
    <article>第二份公告</article>
    <footer><a href="news/#list">Other</a></footer>
    """
    page = web.extract_readable(html, HOME + "/dept/")
    assert page.links == [HOME + "/dept/news/"]
    assert page.title == "校園資訊"
    assert "".join(page.text.split()) == "徵才第一份公告第二份公告"


def test_directory_links_base_and_invalid_anchors() -> None:
    page = web.extract_readable(
        '<base href="/catalog/"><a href="http://[">Bad link</a>'
        '<a href="items/?q=a/#b">List</a><a href="file.pdf">PDF</a>'
        '<a href="mailto:a@example.org">Contact</a>',
        HOME,
    )
    assert page.links == [HOME + "/catalog/items/?q=a/"]


@pytest.mark.parametrize("html", ["", "  ", "<!-- none -->"])
def test_empty_document(html: str) -> None:
    assert web.extract_readable(html, HOME) == web.FetchedPage(HOME, HOME, "")


async def test_directory_slash_preserves_robots_rules_and_relative_paths() -> None:
    urls = []

    class Site:
        async def fetch(self, url: str) -> str:
            urls.append(url)
            if url.endswith("robots.txt"):
                return "User-agent: *\nDisallow: /dept/private/"
            return '<a href="private/">Private</a><a href="info">Info</a>'

    await web.crawl_site(HOME + "/dept/", fetcher=Site(), allow_render=False, delay=0)
    assert urls == [HOME + "/robots.txt", HOME + "/dept/", HOME + "/dept/info"]


async def test_owned_client_closed_on_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    closed = []

    class Site:
        async def fetch(self, url: str) -> None:
            return None

        async def aclose(self) -> None:
            closed.append(self)

    site = Site()
    monkeypatch.setattr(web, "HttpPageFetcher", lambda: site)
    with pytest.raises(web.FetchError):
        await web.crawl_site(HOME)
    assert closed == [site]
    with pytest.raises(web.FetchError):
        await web.fetch_page(HOME, fetcher=site)
    assert closed == [site]


@pytest.mark.parametrize("tag", ["html", "body"])
def test_hidden_document_does_not_become_evidence(tag: str) -> None:
    assert web.extract_readable(f"<{tag} hidden>private</{tag}>").text == ""


def test_site_specific_extraction_preserves_links_and_fallback(monkeypatch):
    pytest.importorskip("scrapling")
    monkeypatch.setattr(web.get_settings(), "crawl_content_selectors", {"example.org": ".notice"})
    html = """<title>招生</title><nav><a href="/next">繼續</a></nav>
        <main>一般資訊<div class="notice">簡章<span hidden>密</span></div>
        <div class="notice">名額</div></main>"""
    page = web.extract_readable(html, HOME)
    assert page.text.split() == ["簡章", "名額"]
    assert page.title == "招生"
    assert page.links == [HOME + "/next"]
    assert "一般資訊" in web.extract_readable(html, "https://other.example.org").text
    assert "一般資訊" in web.extract_readable(html.replace("notice", "old"), HOME).text


def test_selector_configuration(monkeypatch):
    pytest.importorskip("scrapling")
    from src.config import Settings

    monkeypatch.setenv("CRAWL_CONTENT_SELECTORS", '{"Example.org":".notice"}')
    assert Settings().crawl_content_selectors == {"example.org": ".notice"}
    monkeypatch.setenv("CRAWL_CONTENT_SELECTORS", '{"Example.org":"["}')
    with pytest.raises(ValueError, match="Invalid content selector"):
        Settings()


def test_structured_extraction_feeds_headings_and_table_rows_to_chunking(monkeypatch):
    pytest.importorskip("scrapling")
    pytest.importorskip("markdownify")
    from src.ingestion.chunking import chunk_text

    monkeypatch.setattr(web.get_settings(), "crawl_structured_content", True)
    html = """
    <nav><a href="/next">導覽</a></nav>
    <main><h2>申請指南</h2><ul><li>物理學系</li><li>中國文學系</li></ul>
    <table><tr><th>系所</th><th>截止日</th></tr>
    <tr><td>物理學系</td><td>12 月 31 日</td></tr></table>
    <a href="/form">申請表</a><p hidden>隱藏資料</p></main>
    <footer><p>電話 03-4227151</p></footer>
    """
    page = web.extract_readable(html, HOME)
    assert page.links == [HOME + "/next", HOME + "/form"]
    assert "## 申請指南" in page.text
    assert "* 物理學系" in page.text
    assert "| 系所 | 截止日 |" in page.text
    assert "| 物理學系 | 12 月 31 日 |" in page.text
    assert "電話 03-4227151" in page.text
    assert "/form" not in page.text
    assert "隱藏資料" not in page.text
    assert chunk_text(page.text, 80, 5)[0].startswith("## 申請指南")
