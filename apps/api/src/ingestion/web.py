import asyncio
import hashlib
import re
from collections import Counter
from collections.abc import Awaitable, Callable, Collection
from dataclasses import dataclass, field
from typing import Any, Protocol
from urllib.parse import urldefrag, urljoin, urlsplit
from urllib.robotparser import RobotFileParser

from bs4 import BeautifulSoup, Tag

from ..config import get_settings
from ..security.outbound import (
    UnsafeUrlError,
    assert_public_url,
    pinned_client,
)
from ..security.proxy import PinningProxy
from .crawl_errors import (
    GENERIC_FETCH_FAILURE_MESSAGE,
    CrawlFailure,
    FetchError,
    RobotsDeniedError,
    classify_fetch_exception,
    classify_http_status,
)

USER_AGENT = "EmbAId-Agent-Ingest/0.1 (+https://github.com/ShiYu0318/EmbAId-Agent)"
DEFAULT_MAX_PAGES = 25
MAX_CRAWL_PAGES = 500
DEFAULT_DELAY_SECONDS = 0.5
DEFAULT_TIMEOUT_SECONDS = 20.0
MIN_STATIC_TEXT_CHARS = 200
MAX_SITEMAP_DEPTH = 2
MAX_REDIRECTS = 5
# Requests that never leave the browser.
_INLINE_SCHEMES = frozenset({"data", "blob", "about"})
# Chromium skips the proxy for loopback unless told otherwise.
PROXY_BYPASS = "<-loopback>"
# WebRTC can send UDP around an HTTP proxy; keep it on the proxied path only.
BROWSER_ARGS = ["--force-webrtc-ip-handling-policy=disable_non_proxied_udp"]

_CHROME_TAGS = (
    "script",
    "style",
    "nav",
    "footer",
    "header",
    "aside",
    "form",
    "noscript",
    "iframe",
    "svg",
    "template",
)

_CHROME_SELECTORS = (
    "[role=navigation]",
    "[role=banner]",
    "[role=contentinfo]",
    "[role=search]",
    "[aria-hidden=true]",
)

# A site footer is mostly links, but it is often the only place the address
# and phone number appear. Lines that look like contact details are kept.
_CONTACT_LINE = re.compile(
    r"[\w.+-]+@[\w-]+\.[\w.-]+"
    r"|\d{2,4}[-\s)]\d{3,4}[-\s]?\d{3,4}"
    r"|(?:tel|fax|phone|e-?mail|address)\b"
    r"|電話|傳真|地址|信箱|\d+\s*號",
    re.IGNORECASE,
)
# Many CMS themes build the footer from divs (id="footer", class="site-footer", ...), so the
# id or class naming it counts as much as the <footer> element does.
_FOOTER_SELECTORS = ("footer", "[role=contentinfo]", "[id*=footer i]", "[class*=footer i]")

# CMS themes (the NCU one among them) build menus from divs and lists, often inside <main>,
# so no <nav> marks them and every page repeats the whole site menu. A block looks like one
# when its class or id says so and it is mostly link text. That still matches content built
# from the same component (NCU's 教學 page lists every department in one), so only a crawl,
# which sees the same block on other pages, drops it.
_MENU_NAME = re.compile(r"menu|navbar|navigation|breadcrumb|dropdown", re.IGNORECASE)
_MENU_LINK_SHARE = 0.6
_REPEATED_ON_PAGES = 2
# Accessibility anchors ("::: ") that Taiwanese government and school sites put before each
# region for keyboard users.
_REGION_ANCHOR = ":::"

_SKIP_SUFFIXES = (
    ".pdf",
    ".zip",
    ".png",
    ".jpg",
    ".jpeg",
    ".gif",
    ".svg",
    ".webp",
    ".mp4",
    ".mp3",
    ".css",
    ".js",
    ".ico",
    ".woff",
    ".woff2",
)


@dataclass(slots=True)
class FetchedPage:
    url: str
    title: str
    text: str
    links: list[str] = field(default_factory=list)
    # Fingerprints of the menu-like blocks the text still holds, and the HTML they came from,
    # so a crawl can drop the ones every page repeats. Empty once the crawl has decided.
    menus: tuple[str, ...] = ()
    html: str = ""


class PageFetcher(Protocol):
    async def fetch(self, url: str) -> str | None: ...


class HttpPageFetcher:
    def __init__(
        self,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
        user_agent: str = USER_AGENT,
    ) -> None:
        self.timeout = timeout
        self.user_agent = user_agent
        self._client: object | None = None
        # Where the last fetch ended up after redirects; pages and their links belong there.
        self.last_url: str | None = None

    def _ensure_client(self) -> object:
        if self._client is None:
            # Redirects are followed by hand so every hop is checked against the
            # outbound guard, and each connection goes to the address that was checked.
            self._client = pinned_client(
                timeout=self.timeout, headers={"user-agent": self.user_agent}
            )
        return self._client

    async def fetch(self, url: str) -> str | None:
        client = self._ensure_client()
        limit = get_settings().crawl_max_response_bytes
        current = url
        self.last_url = None
        try:
            for _ in range(MAX_REDIRECTS + 1):
                await assert_public_url(current)
                async with client.stream("GET", current) as response:  # type: ignore[attr-defined]
                    if response.is_redirect:
                        location = response.headers.get("location")
                        if not location:
                            return None
                        current = urljoin(current, location)
                        continue
                    failure = classify_http_status(response.status_code)
                    if failure is not None:
                        raise failure
                    body = bytearray()
                    async for chunk in response.aiter_bytes():
                        body.extend(chunk)
                        if len(body) > limit:
                            return None
                    self.last_url = current
                    return bytes(body).decode(response.encoding or "utf-8", errors="replace")
        except CrawlFailure:
            raise
        except UnsafeUrlError as exc:
            raise classify_fetch_exception(exc) from None
        except Exception as exc:
            raise classify_fetch_exception(exc) from exc
        return None

    async def aclose(self) -> None:
        if self._client is not None:
            await self._client.aclose()  # type: ignore[attr-defined]
            self._client = None


def origin_of(url: str) -> str:
    parts = urlsplit(url)
    return f"{parts.scheme}://{parts.netloc}"


def same_origin(first: str, second: str) -> bool:
    left, right = urlsplit(first), urlsplit(second)
    return (left.scheme, left.netloc) == (right.scheme, right.netloc)


def normalize_url(url: str) -> str:
    cleaned, _ = urldefrag(url.strip())
    return cleaned.rstrip("/") or cleaned


def _is_crawlable(url: str) -> bool:
    parts = urlsplit(url)
    if parts.scheme not in {"http", "https"}:
        return False
    return not parts.path.lower().endswith(_SKIP_SUFFIXES)


def extract_readable(
    html: str, url: str = "", boilerplate: Collection[str] = frozenset()
) -> FetchedPage:
    soup = BeautifulSoup(html, "lxml")

    title = ""
    if soup.title and soup.title.string:
        title = soup.title.string.strip()

    links: list[str] = []
    if url:
        for anchor in soup.find_all("a", href=True):
            candidate = normalize_url(urljoin(url, anchor["href"]))
            if candidate and _is_crawlable(candidate):
                links.append(candidate)

    contact = _footer_contact_lines(soup)
    for tag in soup.find_all(_CHROME_TAGS):
        tag.decompose()
    for selector in _CHROME_SELECTORS:
        for element in soup.select(selector):
            element.decompose()
    menus = _drop_menus(soup, boilerplate)

    if not title:
        heading = soup.find("h1")
        if heading:
            title = heading.get_text(strip=True)

    root = soup.find("main") or soup.find("article") or soup.body or soup
    text = _collapse(root.get_text("\n"))
    extra = [line for line in contact if line not in text]
    if extra:
        text = "\n\n".join(part for part in (text, "\n".join(extra)) if part)

    return FetchedPage(
        url=url,
        title=title or url or "Untitled",
        text=text,
        links=list(dict.fromkeys(links)),
        menus=tuple(menus),
        html=html if menus else "",
    )


def _looks_like_menu(element: Tag) -> bool:
    names = " ".join([*element.get_attribute_list("class"), str(element.get("id") or "")])
    if not _MENU_NAME.search(names):
        return False
    text = _fingerprint(element.get_text())
    if not text:
        return False
    linked = "".join(_fingerprint(a.get_text()) for a in element.find_all("a"))
    return len(linked) / len(text) >= _MENU_LINK_SHARE


def _fingerprint(text: str) -> str:
    return "".join(text.split())


def _drop_menus(soup: BeautifulSoup, boilerplate: Collection[str]) -> list[str]:
    """Drops region anchors and the menus in boilerplate; returns the menus left in place."""
    for anchor in soup.find_all("a"):
        if anchor.get_text(strip=True) == _REGION_ANCHOR:
            anchor.decompose()
    kept: list[str] = []
    for element in soup.find_all(True):
        # An outer menu already took this one with it.
        if element.decomposed or not _looks_like_menu(element):
            continue
        fingerprint = _fingerprint(element.get_text())
        if fingerprint in boilerplate:
            element.decompose()
        else:
            kept.append(fingerprint)
    return kept


def drop_repeated_menus(pages: list[FetchedPage]) -> list[FetchedPage]:
    """Re-extracts pages without the menu blocks that two or more of them share."""
    counts = Counter(menu for page in pages for menu in set(page.menus))
    boilerplate = {menu for menu, seen in counts.items() if seen >= _REPEATED_ON_PAGES}
    cleaned: list[FetchedPage] = []
    for page in pages:
        text = page.text
        if boilerplate.intersection(page.menus):
            text = extract_readable(page.html, page.url, boilerplate).text
        cleaned.append(FetchedPage(url=page.url, title=page.title, text=text, links=page.links))
    return cleaned


_BLOCK_TAGS = (
    "address",
    "dd",
    "div",
    "dl",
    "dt",
    "h1",
    "h2",
    "h3",
    "h4",
    "h5",
    "h6",
    "li",
    "ol",
    "p",
    "section",
    "table",
    "td",
    "th",
    "tr",
    "ul",
)


def _block_lines(node: Tag) -> list[str]:
    """Text split where the page breaks lines, keeping inline pieces (a <strong> label and
    the number after it) together on one line."""
    fragment = BeautifulSoup(str(node), "html.parser")
    for br in fragment.find_all("br"):
        br.replace_with("\n")
    for block in fragment.find_all(_BLOCK_TAGS):
        block.insert_before("\n")
        block.insert_after("\n")
    return [" ".join(line.split()) for line in fragment.get_text("").split("\n")]


def _footer_contact_lines(soup: BeautifulSoup) -> list[str]:
    lines: list[str] = []
    for selector in _FOOTER_SELECTORS:
        for footer in soup.select(selector):
            lines.extend(
                line for line in _block_lines(footer) if line and _CONTACT_LINE.search(line)
            )
    return list(dict.fromkeys(lines))


def _collapse(text: str) -> str:
    lines = [line.strip() for line in text.replace("\r", "").split("\n")]
    cleaned: list[str] = []
    blank = 0
    for line in lines:
        if line:
            blank = 0
            cleaned.append(line)
            continue
        blank += 1
        if blank < 2:
            cleaned.append("")
    return "\n".join(cleaned).strip()


async def render_with_playwright(url: str, timeout: float = DEFAULT_TIMEOUT_SECONDS) -> str | None:
    try:
        from playwright.async_api import async_playwright
    except ImportError:
        return None

    try:
        await assert_public_url(url)
        # The browser resolves nothing itself: every connection it makes, to the page's
        # host or any other, is opened by the proxy to an address that passed the check.
        async with PinningProxy() as proxy, async_playwright() as playwright:
            browser = await playwright.chromium.launch(
                proxy={"server": proxy.url, "bypass": PROXY_BYPASS}, args=BROWSER_ARGS
            )
            try:
                page = await browser.new_page(user_agent=USER_AGENT)
                # Refuse unsafe requests before they are sent, and anything not http(s).
                await page.route("**/*", _guard_route)
                await page.goto(url, timeout=timeout * 1000, wait_until="networkidle")
                return await page.content()
            finally:
                await browser.close()
    except Exception:
        return None


async def request_allowed(url: str) -> bool:
    """Whether the headless browser may make this request."""
    if urlsplit(url).scheme.lower() in _INLINE_SCHEMES:
        return True
    try:
        await assert_public_url(url)
    except UnsafeUrlError:
        return False
    return True


async def _guard_route(route: Any) -> None:
    if await request_allowed(route.request.url):
        await route.continue_()
    else:
        await route.abort()


async def fetch_page(
    url: str,
    fetcher: PageFetcher | None = None,
    allow_render: bool = True,
    on_step: Callable[[str], Awaitable[None]] | None = None,
) -> FetchedPage:
    active = fetcher or HttpPageFetcher()
    html = await active.fetch(url)
    if html is None:
        raise FetchError(f"could not fetch {url}")

    # After a redirect the page lives at its final address: cite that, and resolve links from it.
    url = getattr(active, "last_url", None) or url
    if on_step is not None:
        await on_step("parse")
    page = await asyncio.to_thread(extract_readable, html, url)
    if allow_render and len(page.text) < MIN_STATIC_TEXT_CHARS:
        if on_step is not None:
            await on_step("fetch")
        rendered = await render_with_playwright(url)
        if on_step is not None:
            await on_step("parse")
        if rendered:
            candidate = await asyncio.to_thread(extract_readable, rendered, url)
            if len(candidate.text) > len(page.text):
                return candidate
    return page


@dataclass(slots=True)
class RobotsPolicy:
    parser: RobotFileParser | None
    user_agent: str = USER_AGENT

    def allows(self, url: str) -> bool:
        if self.parser is None:
            return True
        return self.parser.can_fetch(self.user_agent, url)

    @property
    def crawl_delay(self) -> float | None:
        if self.parser is None:
            return None
        value = self.parser.crawl_delay(self.user_agent)
        return float(value) if value is not None else None


async def load_robots(
    origin: str,
    fetcher: PageFetcher,
    user_agent: str = USER_AGENT,
) -> RobotsPolicy:
    try:
        body = await fetcher.fetch(f"{origin}/robots.txt")
    except FetchError:
        return RobotsPolicy(parser=None, user_agent=user_agent)
    if not body:
        return RobotsPolicy(parser=None, user_agent=user_agent)

    parser = RobotFileParser()
    parser.parse(body.splitlines())
    return RobotsPolicy(parser=parser, user_agent=user_agent)


def crawl_page_limit(value: object = DEFAULT_MAX_PAGES) -> int:
    if type(value) is not int or not 1 <= value <= MAX_CRAWL_PAGES:
        raise CrawlFailure(f"max_pages must be an integer between 1 and {MAX_CRAWL_PAGES}")
    return value


async def crawl_site(
    start_url: str,
    max_pages: int = DEFAULT_MAX_PAGES,
    delay: float = DEFAULT_DELAY_SECONDS,
    fetcher: PageFetcher | None = None,
    respect_robots: bool = True,
    allow_render: bool = True,
    on_progress: Callable[[int, int, str | None], Awaitable[None]] | None = None,
    on_step: Callable[[str], Awaitable[None]] | None = None,
    on_excluded: Callable[[str], None] | None = None,
) -> list[FetchedPage]:
    if max_pages <= 0:
        return []

    active = fetcher or HttpPageFetcher()
    start = normalize_url(start_url)
    robots = (
        await load_robots(origin_of(start), active) if respect_robots else RobotsPolicy(parser=None)
    )
    polite_delay = max(delay, robots.crawl_delay or 0.0)

    queue: list[str] = [start]
    seen: set[str] = {start}
    pages: list[FetchedPage] = []
    # Sites often serve one page at several addresses (/, /index.php, /app/index.php); keep
    # the first copy so a citation never repeats the same page under three URLs.
    contents: set[str] = set()
    failed = 0
    last_error: str | None = None

    truncated = False
    while queue and len(pages) < max_pages:
        url = queue.pop(0)
        if on_step is not None:
            await on_step("fetch")
        if not robots.allows(url):
            if url == start:
                raise RobotsDeniedError()
            failed += 1
            last_error = str(RobotsDeniedError())
            if on_progress is not None:
                await on_progress(len(pages), failed, last_error)
            continue

        if pages and polite_delay > 0:
            await asyncio.sleep(polite_delay)

        try:
            page = await fetch_page(url, fetcher=active, allow_render=allow_render, on_step=on_step)
        except FetchError as exc:
            if url == start:
                if isinstance(exc, CrawlFailure):
                    raise
                raise CrawlFailure(GENERIC_FETCH_FAILURE_MESSAGE) from None
            failed += 1
            last_error = (
                str(exc) if isinstance(exc, CrawlFailure) else GENERIC_FETCH_FAILURE_MESSAGE
            )
            if on_progress is not None:
                await on_progress(len(pages), failed, last_error)
            continue

        if not same_origin(start, page.url):
            if url != start:
                # A link that redirects off the site (ad and news redirectors do) is not this
                # site's content, even though its first address was. Knowing that is complete
                # information, not a gap in discovery, so the crawl still counts as whole.
                if on_excluded is not None:
                    on_excluded(url)
                continue
            # The start page moved to its canonical host (apex to www): crawl that site instead.
            start = normalize_url(page.url)
            seen.add(start)

        digest = hashlib.sha256(page.text.encode("utf-8")).hexdigest()
        if digest not in contents:
            contents.add(digest)
            pages.append(page)
            if on_progress is not None:
                await on_progress(len(pages), failed, last_error)

        for link in page.links:
            if link in seen or not same_origin(start, link):
                continue
            if len(seen) >= max_pages * 10:
                truncated = True
                break
            seen.add(link)
            queue.append(link)

    if (queue or truncated) and on_progress is not None and not failed:
        # Keep the successful page count accurate. The last diagnostic travels
        # with the run so even an asynchronous indexer knows discovery stopped.
        await on_progress(len(pages), 0, "Discovery was incomplete. Previous pages were kept.")
    return await asyncio.to_thread(drop_repeated_menus, pages)


async def expand_sitemap(
    sitemap_url: str,
    fetcher: PageFetcher | None = None,
    max_urls: int = DEFAULT_MAX_PAGES,
    _depth: int = 0,
) -> list[str]:
    active = fetcher or HttpPageFetcher()
    body = await active.fetch(sitemap_url)
    if not body:
        raise FetchError(f"could not fetch sitemap {sitemap_url}")

    soup = BeautifulSoup(body, "xml")
    locations = [
        loc.get_text(strip=True) for loc in soup.find_all("loc") if loc.get_text(strip=True)
    ]

    if soup.find("sitemapindex") is not None and _depth < MAX_SITEMAP_DEPTH:
        collected: list[str] = []
        for child in locations:
            if len(collected) >= max_urls:
                break
            if not same_origin(sitemap_url, child):
                continue
            try:
                collected.extend(
                    await expand_sitemap(
                        child,
                        fetcher=active,
                        max_urls=max_urls - len(collected),
                        _depth=_depth + 1,
                    )
                )
            except FetchError:
                continue
        return list(dict.fromkeys(collected))[:max_urls]

    unique = list(
        dict.fromkeys(
            normalize_url(url)
            for url in locations
            if _is_crawlable(url) and same_origin(sitemap_url, url)
        )
    )
    return unique[:max_urls]
