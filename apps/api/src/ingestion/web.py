import asyncio
import hashlib
import re
from collections import Counter, deque
from collections.abc import Awaitable, Callable, Collection
from contextlib import aclosing, suppress
from dataclasses import dataclass, field
from typing import Any, Protocol
from urllib.parse import urldefrag, urljoin, urlsplit
from urllib.robotparser import RobotFileParser

from bs4 import BeautifulSoup, Tag
from lxml import etree
from lxml.html import HTMLParser, document_fromstring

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

# Site headers often contain navigation, but article headers carry the headline.
_CHROME = (
    "//*[self::script or self::style or self::nav or self::footer or "
    "(self::header and not(ancestor::article or ancestor::main)) or "
    "self::aside or self::form or self::noscript or self::iframe or self::svg or "
    "self::template or @role='navigation' or @role='banner' or @role='contentinfo' "
    "or @role='search' or @aria-hidden='true' or @hidden]"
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
    _visible_chars: int | None = field(default=None, repr=False, compare=False)

    @property
    def visible_chars(self) -> int:
        return len(self.text) if self._visible_chars is None else self._visible_chars


class PageFetcher(Protocol):
    async def fetch(self, url: str) -> str | None: ...


class HttpPageFetcher:
    def __init__(
        self,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
        user_agent: str = USER_AGENT,
        *,
        follow_redirects: bool = True,
    ) -> None:
        self.follow_redirects = follow_redirects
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
        return await self.fetch_checked(url, None)

    async def fetch_checked(
        self, url: str, check_redirect: Callable[[str], Awaitable[None]] | None
    ) -> str | None:
        client = self._ensure_client()
        limit = get_settings().crawl_max_response_bytes
        current = url
        self.last_url = None
        try:
            for _ in range(MAX_REDIRECTS + 1):
                await assert_public_url(current)
                async with client.stream("GET", current) as response:  # type: ignore[attr-defined]
                    if response.is_redirect:
                        if not self.follow_redirects:
                            return None
                        location = response.headers.get("location")
                        if not location:
                            return None
                        current = urljoin(current, location)
                        if check_redirect:
                            await check_redirect(current)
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
    # Only the origin root is equivalent with or without its slash. Removing
    # directory slashes changes both relative link resolution and robots matching.
    parts = urlsplit(cleaned)
    if parts.netloc and parts.path == "/" and not parts.query:
        return origin_of(cleaned)
    return cleaned


def _is_crawlable(url: str) -> bool:
    parts = urlsplit(url)
    if parts.scheme not in {"http", "https"}:
        return False
    return not parts.path.lower().endswith(_SKIP_SUFFIXES)


def extract_readable(
    html: str, url: str = "", boilerplate: Collection[str] = frozenset()
) -> FetchedPage:
    # The HTTP layer already decoded the response. Ignore stale charset declarations.
    try:
        doc = document_fromstring(
            html.encode("utf-8"), parser=HTMLParser(encoding="utf-8", no_network=True)
        )
    except etree.ParserError:
        return FetchedPage(url, url or "Untitled", "")

    title = doc.findtext(".//title", "").strip()
    links: dict[str, None] = {}
    if url:
        base = url
        base_tag = doc.find(".//base[@href]")
        if base_tag is not None:
            with suppress(ValueError):
                base = urljoin(url, base_tag.get("href"))
        # Follow navigation links even though the menu isn't useful as evidence.
        for href in dict.fromkeys(doc.xpath("//a/@href", smart_strings=False)):
            with suppress(ValueError):
                candidate = normalize_url(urljoin(base, href))
                if _is_crawlable(candidate):
                    links[candidate] = None

    contact = []
    for el in doc.xpath("//footer|//*[@role='contentinfo' or @id or @class]"):
        if (
            el.tag == "footer"
            or el.get("role") == "contentinfo"
            or "footer" in ((el.get("id") or "") + (el.get("class") or "")).lower()
        ):
            fragment = BeautifulSoup(etree.tostring(el, encoding="unicode", method="html"), "lxml")
            contact.extend(_footer_contact_lines(fragment))
    for element in reversed(doc.xpath(_CHROME)):
        if element is doc:
            return FetchedPage(url, title or url or "Untitled", "", list(links))
        element.drop_tree()
    menus: list[str] = []
    for el in doc.xpath("//a|//*[@id or @class]"):
        if el.getparent() is None:
            continue
        if el.tag == "a" and el.text_content().strip() == _REGION_ANCHOR:
            el.drop_tree()
        elif _MENU_NAME.search((el.get("id") or "") + " " + (el.get("class") or "")):
            fingerprint = "".join(el.text_content().split())
            linked = sum(len("".join(a.text_content().split())) for a in el.iterdescendants("a"))
            if fingerprint and linked / len(fingerprint) >= _MENU_LINK_SHARE:
                if fingerprint in boilerplate:
                    el.drop_tree()
                else:
                    menus.append(fingerprint)

    if not title:
        title = doc.xpath("normalize-space((//h1)[1])")

    roots = doc.xpath("//main[not(ancestor::main)]") or doc.xpath(
        "//article[not(ancestor::article)]"
    )
    if not roots and doc.body is not None:
        roots = [doc.body]

    # Discover links and remove repeated menus before selecting what enters the index.
    settings = get_settings()
    css = settings.crawl_content_selectors.get(urlsplit(url).hostname or "")
    text = ""
    visible_chars = None
    if css or settings.crawl_structured_content:
        from scrapling import Selector

        selected = Selector(root=doc).css(css) if css else []
        if settings.crawl_structured_content:
            from markdownify import markdownify

            selected = selected or [Selector(root=root) for root in roots]
            visible_chars = len(
                _collapse(
                    "\n".join(node.get_all_text(separator="\n", strip=False) for node in selected)
                )
            )
            text = "\n\n".join(
                markdownify(node.html_content, heading_style="ATX", strip=["a", "img"]).strip()
                for node in selected
            ).strip()
        elif selected:
            body = _collapse("\n".join(node.get_all_text(strip=True) for node in selected))
            if body:
                return FetchedPage(
                    url,
                    title or url or "Untitled",
                    body,
                    list(links),
                    tuple(menus),
                    html if menus else "",
                )

    if not text:
        text = _collapse(
            "\n".join(
                node for root in roots for node in root.xpath(".//text()", smart_strings=False)
            )
        )
    text = "\n".join([text, *(line for line in dict.fromkeys(contact) if line not in text)]).strip()
    return FetchedPage(
        url,
        title or url or "Untitled",
        text,
        list(links),
        tuple(menus),
        html if menus else "",
        _visible_chars=visible_chars if text and visible_chars else None,
    )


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
    check_redirect: Callable[[str], Awaitable[None]] | None = None,
) -> FetchedPage:
    if fetcher is None:
        async with aclosing(HttpPageFetcher()) as client:
            html = await client.fetch(url)
            fetcher = client
    elif check_redirect and (checked := getattr(fetcher, "fetch_checked", None)):
        html = await checked(url, check_redirect)
    else:
        html = await fetcher.fetch(url)
    if html is None:
        raise FetchError(f"could not fetch {url}")

    # After a redirect the page lives at its final address: cite that, and resolve links from it.
    url = getattr(fetcher, "last_url", None) or url
    if on_step is not None:
        await on_step("parse")
    page = await asyncio.to_thread(extract_readable, html, url)
    if allow_render and page.visible_chars < MIN_STATIC_TEXT_CHARS:
        if on_step is not None:
            await on_step("fetch")
        rendered = await render_with_playwright(url)
        if on_step is not None:
            await on_step("parse")
        if rendered:
            candidate = await asyncio.to_thread(extract_readable, rendered, url)
            if candidate.visible_chars > page.visible_chars:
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

    if fetcher is None:
        async with aclosing(HttpPageFetcher()) as client:
            return await crawl_site(
                start_url,
                max_pages,
                delay,
                client,
                respect_robots,
                allow_render,
                on_progress,
                on_step,
                on_excluded,
            )
    start = normalize_url(start_url)
    robots = (
        await load_robots(origin_of(start), fetcher)
        if respect_robots
        else RobotsPolicy(parser=None)
    )
    polite_delay = max(delay, robots.crawl_delay or 0.0)

    policies = {origin_of(start): robots}

    async def check_redirect(target: str) -> None:
        if url != start and not same_origin(start, target):
            if on_excluded:
                on_excluded(url)
            raise CrawlFailure("Redirect outside the crawl site.")
        if not respect_robots:
            return
        origin = origin_of(target)
        if origin not in policies:
            policies[origin] = await load_robots(origin, fetcher)
        if not policies[origin].allows(target):
            raise RobotsDeniedError()

    queue = deque([start])
    seen: set[str] = {start}
    pages: list[FetchedPage] = []
    # Sites often serve one page at several addresses (/, /index.php, /app/index.php); keep
    # the first copy so a citation never repeats the same page under three URLs.
    contents: set[str] = set()
    failed = 0
    last_error: str | None = None

    truncated = False
    while queue and len(pages) < max_pages:
        url = queue.popleft()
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
            page = await fetch_page(
                url,
                fetcher=fetcher,
                allow_render=allow_render,
                on_step=on_step,
                check_redirect=check_redirect,
            )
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
                # site's content, even though its first address was.
                if on_excluded:
                    on_excluded(url)
                continue
            # The start page moved to its canonical host (apex to www): crawl that site instead.
            await check_redirect(page.url)
            robots = policies.get(origin_of(page.url), robots)
            polite_delay = max(delay, robots.crawl_delay or 0.0)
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
    if fetcher is None:
        async with aclosing(HttpPageFetcher()) as client:
            return await expand_sitemap(sitemap_url, client, max_urls, _depth)
    body = await fetcher.fetch(sitemap_url)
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
                        fetcher=fetcher,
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
