"""Answer "what is this document about" from the document itself (#270).

Such a question resembles no passage in particular, so retrieval returns fragments that happen
to share a word with it. When the visitor names one document, or the project has only one, its
opening and its summary sections are the evidence.
"""

import re
import unicodedata
from collections.abc import Sequence

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..db.models import Document, DocumentChunk, Project
from .types import RetrievedChunk, chunk_location

MAX_DOCUMENTS = 2000
MIN_TITLE_CHARS = 2
_OPENING_PASSAGES = 2

_KIND_ZH = r"(?:文件|文章|論文|论文|報告|报告|手冊|手册|簡報|简报|檔案|档案|公告|頁面|页面)"
_THIS_ZH = rf"(?:這|这|該|该)(?:一)?(?:份|篇|個|个|本|則|则)?{_KIND_ZH}"
_KIND_EN = r"(?:document|paper|article|report|file|handbook|manual|guide|page|presentation)"
_THIS_EN = rf"(?:this|the)\s+{_KIND_EN}"
_NAMED = r"[《「『“\"](?P<{0}>[^》」』”\"]+)[》」』”\"]"
_POLITE_ZH = r"(?:(?:請|请)(?:問|问)?|(?:幫|帮)我|(?:可以|能)?(?:請|请)?你?(?:幫|帮)?我?)?"



def _document_zh(group: str) -> str:
    return rf"(?:{_THIS_ZH}|{_NAMED.format(group)}(?:這|这)?(?:份|篇|個|个|本)?{_KIND_ZH}?)"


def _document_en(group: str) -> str:
    return rf"(?:{_THIS_EN}|(?:the\s+)?{_NAMED.format(group)}(?:\s+{_KIND_EN})?)"


# The whole message must be the request: "總結這份文件的退款規定" asks about a detail.
_PATTERNS = [
    re.compile(pattern, re.IGNORECASE)
    for pattern in (
        rf"{_POLITE_ZH}(?:總結|总结|摘要|概述|簡介|简介|介紹|介绍)(?:一下)?{_document_zh('a')}"
        r"(?:的)?(?:內容|内容|重點|重点|大意)?",
        rf"{_POLITE_ZH}{_document_zh('b')}(?:主要|大概|到底)?(?:是)?(?:在)?"
        r"(?:講|讲|說|说|談|谈|寫|写|介紹|介绍)(?:些|了)?(?:什麼|什么|甚麼)(?:內容|内容)?",
        rf"{_POLITE_ZH}{_document_zh('c')}的(?:重點|重点|摘要|大意|內容|内容)"
        r"(?:是(?:什麼|什么|甚麼))?",
        rf"(?:please\s+|can you\s+|could you\s+)?summari[sz]e\s+{_document_en('d')}",
        rf"what\s+is\s+{_document_en('e')}\s+about",
        rf"(?:please\s+)?(?:give\s+me\s+)?(?:a|an)\s+(?:summary|overview)\s+of\s+"
        rf"{_document_en('f')}",
        rf"what\s+are\s+the\s+(?:main|key)\s+(?:points|findings|ideas)\s+(?:of|in)\s+"
        rf"{_document_en('g')}",
    )
]
_SECTION = re.compile(
    r"^\s*(?:#{1,6}\s*)?(?:[\d.]+\s*|[一二三四五六七八九十]+、\s*)?"
    r"(?P<name>abstract|summary|executive summary|overview|introduction|conclusions?|key points|"
    r"摘要|概要|總結|总结|結論|结论|結語|结语|前言|緒論|绪论|簡介|简介|重點整理|重点整理)\s*[:：]?\s*$",
    re.IGNORECASE | re.MULTILINE,
)
_TRAILING = " \t\n。．.？?！!~～"


def _plain(text: str) -> str:
    return re.sub(r"[\W_]+", "", unicodedata.normalize("NFKC", text)).casefold()


def overview_request(question: str) -> str | None:
    """The document named in a whole-document request, "" for "this document", else None."""
    text = " ".join(question.split()).strip(_TRAILING)
    for pattern in _PATTERNS:
        if match := pattern.fullmatch(text):
            return next((name for name in match.groupdict().values() if name), "")
    return None


async def _requested_document(
    session: AsyncSession, project: Project, name: str
) -> Document | None:
    """The one document meant, or None when it is unknown or could be several."""
    documents = (
        await session.scalars(
            select(Document)
            .where(
                Document.project_id == project.id,
                Document.enabled.isnot(False),
                select(DocumentChunk.id).where(DocumentChunk.document_id == Document.id).exists(),
            )
            .limit(MAX_DOCUMENTS if name else 2)
        )
    ).all()
    if not name:
        return documents[0] if len(documents) == 1 else None
    wanted = _plain(name)
    if len(wanted) < MIN_TITLE_CHARS:
        return None
    exact = [document for document in documents if _plain(document.title) == wanted]
    found = exact or [document for document in documents if wanted in _plain(document.title)]
    return found[0] if len(found) == 1 else None


def _pick(chunks: Sequence[DocumentChunk], limit: int) -> list[DocumentChunk]:
    """The opening, the summary sections, then passages spread over the rest, in order."""
    positions = list(range(min(_OPENING_PASSAGES, len(chunks))))
    for index, chunk in enumerate(chunks):
        if _SECTION.search(chunk.content):
            positions += [index, index + 1]
    chosen = list(dict.fromkeys(p for p in positions if p < len(chunks)))[:limit]
    rest = [index for index in range(len(chunks)) if index not in chosen]
    missing = min(limit - len(chosen), len(rest))
    chosen += [rest[(2 * step + 1) * len(rest) // (2 * missing)] for step in range(missing)]
    return [chunks[index] for index in sorted(chosen)]


async def overview_passages(
    session: AsyncSession, project: Project, question: str, limit: int
) -> list[RetrievedChunk]:
    """Passages to summarise a document from; empty when normal retrieval should answer."""
    name = overview_request(question)
    if name is None:
        return []
    document = await _requested_document(session, project, name)
    if document is None:
        return []
    chunks = (
        await session.scalars(
            select(DocumentChunk)
            .where(
                DocumentChunk.document_id == document.id,
                DocumentChunk.project_id == project.id,
            )
            .order_by(DocumentChunk.ordinal)
        )
    ).all()
    return [
        RetrievedChunk(
            chunk_id=chunk.id,
            document_id=document.id,
            document_title=document.title,
            document_url=document.url,
            content=chunk.content,
            score=1.0,
            trust_score=chunk.trust_score,
            is_stale=False,
            **chunk_location(chunk.meta),
        )
        for chunk in _pick(chunks, limit)
    ]
