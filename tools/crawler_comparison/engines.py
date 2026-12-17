"""Adapters for local replay only. Never pass live or user-supplied URLs here."""

import asyncio
import json
import sys
from pathlib import Path
from urllib.parse import urljoin, urlsplit


def scrapling(urls, browser):
    from scrapling.fetchers import FetcherSession, StealthySession

    session = (
        StealthySession(real_chrome=True, headless=True, timeout=8000)
        if browser
        else FetcherSession(impersonate=None, stealthy_headers=False, retries=1)
    )
    result = {}
    with session as client:
        for key, url in urls.items():
            if browser:
                page = client.fetch(url, wait_selector="#ready" if key == "hydration" else None)
            else:
                page = client.get(url)
            main = page.css("main,article").first
            if main is None:
                main = page.css("body").first
            base = urljoin(url, page.css("base::attr(href)").get() or "")
            result[key] = {
                "text": main.get_all_text(separator=" ", strip=True),
                "links": [urljoin(base, h) for h in page.css("a::attr(href)").getall()],
            }
    return result


async def crawl4ai(urls, browser):
    from crawl4ai import AsyncWebCrawler, BrowserConfig, CacheMode, CrawlerRunConfig
    from crawl4ai.async_crawler_strategy import AsyncHTTPCrawlerStrategy
    from lxml import html

    result = {}
    async with AsyncWebCrawler(
        config=BrowserConfig(
            channel="chrome", chrome_channel="chrome", headless=True, verbose=False
        ),
        crawler_strategy=None if browser else AsyncHTTPCrawlerStrategy(),
        verbose=False,
    ) as client:
        for key, url in urls.items():
            config = CrawlerRunConfig(
                cache_mode=CacheMode.BYPASS,
                verbose=False,
                wait_for="css:#ready" if key == "hydration" and browser else None,
                page_timeout=8000,
                delay_before_return_html=0,
            )
            page = await client.arun(url=url, config=config)
            if not page.success:
                result[key] = {"text": "", "links": [], "error": page.error_message}
                continue
            tree = html.fromstring(page.html)
            base = urljoin(url, tree.xpath("string(//base/@href)"))
            result[key] = {
                "text": page.markdown.raw_markdown,
                "links": [urljoin(base, h) for h in tree.xpath("//a/@href")],
            }
    return result


if __name__ == "__main__":
    mode, source, dest, engine = sys.argv[1:]
    urls = json.loads(Path(source).read_text())
    if not all(urlsplit(url).hostname == "127.0.0.1" for url in urls.values()):
        raise ValueError("Local replay only")
    browser = mode == "browser"
    data = (
        scrapling(urls, browser) if engine == "scrapling" else asyncio.run(crawl4ai(urls, browser))
    )
    Path(dest).write_text(json.dumps(data, ensure_ascii=False))
