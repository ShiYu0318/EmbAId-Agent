"""A private, short-lived search index for one guest's questions about one website.

Pages arrive from the guest's own browser. They are chunked and scored lexically
(BM25 over words and CJK bigrams), so no embedding call is spent on throwaway text.
Nothing here is written to the database, and an index nobody touched for the idle
timeout is dropped.
"""

from __future__ import annotations

import math
import re
import time
from collections import Counter
from dataclasses import dataclass, field

MAX_PAGES_PER_SITE = 20
MAX_PAGE_CHARS = 20_000
MAX_SITES = 5_000
CHUNK_CHARS = 700
CHUNK_OVERLAP = 120

_WORD = re.compile(r"[a-z0-9]+(?:['.-][a-z0-9]+)*")
_CJK = re.compile(r"[぀-ヿ㐀-䶿一-鿿가-힯]+")


def tokenize(text: str) -> list[str]:
    """Latin words, plus character bigrams (and lone characters) for CJK runs."""
    lowered = text.lower()
    tokens = _WORD.findall(lowered)
    for run in _CJK.findall(lowered):
        if len(run) == 1:
            tokens.append(run)
        tokens.extend(run[i : i + 2] for i in range(len(run) - 1))
    return tokens


def chunk_text(text: str) -> list[str]:
    """Overlapping windows that prefer to end at a paragraph or sentence break."""
    text = re.sub(r"[ \t]+", " ", text).strip()
    chunks: list[str] = []
    start = 0
    while start < len(text):
        end = min(len(text), start + CHUNK_CHARS)
        if end < len(text):
            window = text[start:end]
            cut = max(window.rfind("\n"), window.rfind("。"), window.rfind(". "))
            if cut > CHUNK_CHARS // 2:
                end = start + cut + 1
        piece = text[start:end].strip()
        if piece:
            chunks.append(piece)
        if end >= len(text):
            break
        start = max(end - CHUNK_OVERLAP, start + 1)
    return chunks


@dataclass(slots=True)
class Passage:
    url: str
    title: str
    text: str
    tokens: Counter[str]
    length: int


@dataclass(slots=True)
class SiteIndex:
    pages: dict[str, list[Passage]] = field(default_factory=dict)
    used_at: float = field(default_factory=time.monotonic)

    def passages(self) -> list[Passage]:
        return [passage for chunks in self.pages.values() for passage in chunks]


def make_passages(url: str, title: str, text: str) -> list[Passage]:
    passages = []
    for piece in chunk_text(text[:MAX_PAGE_CHARS]):
        tokens = tokenize(f"{title} {piece}")
        passages.append(Passage(url, title, piece, Counter(tokens), len(tokens)))
    return passages


def rank(passages: list[Passage], query: str, limit: int) -> list[tuple[Passage, float]]:
    """BM25 scores; passages that share no term with the query are left out."""
    terms = set(tokenize(query))
    if not passages or not terms:
        return []
    average = sum(p.length for p in passages) / len(passages) or 1.0
    k1, b = 1.4, 0.75
    scored = []
    for passage in passages:
        score = 0.0
        for term in terms:
            tf = passage.tokens.get(term, 0)
            if not tf:
                continue
            df = sum(1 for p in passages if term in p.tokens)
            idf = math.log(1 + (len(passages) - df + 0.5) / (df + 0.5))
            score += idf * tf * (k1 + 1) / (tf + k1 * (1 - b + b * passage.length / average))
        if score > 0:
            scored.append((passage, score))
    scored.sort(key=lambda item: item[1], reverse=True)
    return scored[:limit]


class GuestIndex:
    """Per (device, site) indexes held in memory, dropped after an idle timeout."""

    def __init__(self, idle_seconds: float, clock=time.monotonic) -> None:
        self.idle_seconds = idle_seconds
        self.clock = clock
        self._sites: dict[tuple[str, str], SiteIndex] = {}

    def __len__(self) -> int:
        return len(self._sites)

    def _prune(self) -> None:
        now = self.clock()
        for key in [k for k, v in self._sites.items() if now - v.used_at > self.idle_seconds]:
            del self._sites[key]

    def _touch(self, device: str, site: str, create: bool) -> SiteIndex | None:
        self._prune()
        key = (device, site)
        index = self._sites.get(key)
        if index is None and create:
            if len(self._sites) >= MAX_SITES:
                # Evict the least recently used index rather than refuse a new guest.
                oldest = min(self._sites, key=lambda k: self._sites[k].used_at)
                del self._sites[oldest]
            index = self._sites[key] = SiteIndex()
        if index is not None:
            index.used_at = self.clock()
        return index

    def add_pages(self, device: str, site: str, pages: list[tuple[str, str, str]]) -> int:
        """Store pages (url, title, text); a site keeps at most MAX_PAGES_PER_SITE."""
        index = self._touch(device, site, create=True)
        assert index is not None
        for url, title, text in pages:
            if url not in index.pages and len(index.pages) >= MAX_PAGES_PER_SITE:
                continue
            index.pages[url] = make_passages(url, title, text)
        return len(index.pages)

    def search(
        self, device: str, site: str, query: str, limit: int = 4
    ) -> list[tuple[Passage, float]]:
        index = self._touch(device, site, create=False)
        return rank(index.passages(), query, limit) if index else []

    def forget(self, device: str, site: str | None = None) -> None:
        for key in [k for k in self._sites if k[0] == device and (site is None or k[1] == site)]:
            del self._sites[key]
