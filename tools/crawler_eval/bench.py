"""Offline extraction replay with optional public campus pages. Run from apps/api."""

import argparse
import asyncio
import hashlib
import importlib.util
import statistics
import sys
import time
from contextlib import aclosing
from pathlib import Path

from lxml.html import HTMLParser, document_fromstring
from parsel import Selector
from selectolax.lexbor import LexborHTMLParser

from src.ingestion import web


def fixtures():
    menu = "".join(f'<a href="/news/{i}">Item {i}</a>' for i in range(100))
    entries = "".join(
        f"<article><header><h2>Headline {i}</h2></header><p>Announcement #{i}</p>"
        "<span hidden>HIDDEN</span></article>"
        for i in range(100)
    )
    yield "news", f"<nav>{menu}</nav>{entries}", ["Headline 99", "Announcement #99"]
    yield "main", f"<main>{entries}</main>", ["Headline 99", "Announcement #99"]
    yield "short", "<h1>課程</h1><p>微積分</p>", ["課程", "微積分"]


async def campus_pages():
    # Fetch exactly once per site. No browser fallback, caching or redistribution.
    async with aclosing(web.HttpPageFetcher()) as client:
        for host in ["www.ncu.edu.tw", "www.csie.ncu.edu.tw"]:
            origin = f"https://{host}"
            policy = await web.load_robots(origin, client)
            if not policy.parser or not policy.allows(origin + "/"):
                print(f"skip {host}: robots unavailable or denied")
                continue
            await asyncio.sleep(max(1, policy.crawl_delay or 0))
            page = await client.fetch(origin + "/")
            if page:
                yield host, page, []


def baseline(path: Path):
    spec = importlib.util.spec_from_file_location("src.ingestion.previous", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module.extract_readable


def parse_lxml(html):
    root = document_fromstring(html.encode(), parser=HTMLParser(encoding="utf-8", no_network=True))
    return root.xpath("//a/@href", smart_strings=False)


def parse_lexbor(html):
    return [node.attributes["href"] for node in LexborHTMLParser(html).css("a[href]")]


def parse_parsel(html):
    return Selector(text=html).xpath("//a/@href").getall()


def timed(fn, *args):
    result = fn(*args)
    samples = []
    for _ in range(21):
        start = time.perf_counter_ns()
        fn(*args)
        samples.append((time.perf_counter_ns() - start) / 1e6)
    return result, round(statistics.median(samples), 3)


async def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("reference", type=Path)
    parser.add_argument("--campus", action="store_true")
    args = parser.parse_args()
    previous = baseline(args.reference)
    corpus = list(fixtures())
    if args.campus:
        corpus += [row async for row in campus_pages()]
    for name, html, expected in corpus:
        print(name, len(html), hashlib.sha256(html.encode()).hexdigest())
        for fn in (parse_lxml, parse_lexbor, parse_parsel):
            links, ms = timed(fn, html)
            print(fn.__name__, ms, "ms", len(links), "hrefs")
        for label, fn in (("before", previous), ("after", web.extract_readable)):
            page, ms = timed(fn, html, f"https://{name}/")
            print(label, ms, "ms", len(page.text), "chars", len(page.links), "links")
            if expected:
                passed = all(token in page.text for token in expected) and "HIDDEN" not in page.text
                print("content checks:", passed)
                if label == "after" and not passed:
                    raise AssertionError(name)


if __name__ == "__main__":
    asyncio.run(main())
