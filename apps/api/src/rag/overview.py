"""Answer "what is this document about" from the document itself (#270).

Such a question resembles no passage in particular, so retrieval returns fragments that happen
to share a word with it. When the visitor names one document, or the project has only one, its
opening and its summary sections are the evidence. When it is unclear which one is meant, the
visitor is asked, because "not in the knowledge base" would be wrong (#291).
"""

import re
import unicodedata
from collections.abc import Collection, Sequence

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..db.models import Document, DocumentChunk, Project
from .options import MAX_OPTION_CHARS, MAX_OPTIONS
from .prompt import OPTIONS_CLOSE, OPTIONS_OPEN
from .types import RetrievedChunk, chunk_location
from .validity import usable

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
# Without quotes nothing in the wording marks where a title starts, so these only propose a name
# and the project's own titles decide. "這份文件" or "document" after it says a document is meant.
_SAID_ZH = rf"(?P<said>(?:這|这)(?:份|篇|個|个|本)?{_KIND_ZH})?"
_SAID_EN = r"(?P<said>\s+(?:document|paper|article|report|file|page))?"
_UNQUOTED = [
    re.compile(pattern, re.IGNORECASE)
    for pattern in (
        rf"{_POLITE_ZH}(?:總結|总结|摘要|概述|簡介|简介|介紹|介绍)(?:一下)?(?P<name>.+?){_SAID_ZH}"
        r"(?:(?:的)?(?:內容|内容|重點|重点|大意))?",
        rf"{_POLITE_ZH}(?P<name>.+?){_SAID_ZH}(?:主要|大概|到底)?(?:是)?(?:在)?"
        r"(?:講|讲|說|说|談|谈|寫|写|介紹|介绍)(?:些|了)?(?:什麼|什么|甚麼)(?:內容|内容)?",
        rf"{_POLITE_ZH}(?P<name>.+?){_SAID_ZH}的(?:重點|重点|摘要|大意|內容|内容)"
        r"(?:是(?:什麼|什么|甚麼))?",
        rf"(?:please\s+|can you\s+|could you\s+)?summari[sz]e\s+(?:the\s+)?(?P<name>.+?){_SAID_EN}",
        rf"what\s+is\s+(?:the\s+)?(?P<name>.+?){_SAID_EN}\s+about",
    )
]
_EXTENSION = re.compile(r"\.(?:pdf|docx?|pptx?|xlsx?|csv|txt|md|markdown|html?)$", re.IGNORECASE)
_SECTION = re.compile(
    r"^\s*(?:#{1,6}\s*)?(?:[\d.]+\s*|[一二三四五六七八九十]+、\s*)?"
    r"(?P<name>abstract|summary|executive summary|overview|introduction|conclusions?|key points|"
    r"摘要|概要|總結|总结|結論|结论|結語|结语|前言|緒論|绪论|簡介|简介|重點整理|重点整理)\s*[:：]?\s*$",
    re.IGNORECASE | re.MULTILINE,
)
_TRAILING = " \t\n。．.？?！!~～"


def _plain(text: str) -> str:
    return re.sub(r"[\W_]+", "", unicodedata.normalize("NFKC", text)).casefold()


def _plain_title(title: str) -> str:
    return _plain(_EXTENSION.sub("", title.strip()))


def _request_text(question: str) -> str:
    return " ".join(question.split()).strip(_TRAILING)


def overview_request(question: str) -> str | None:
    """The document named in a whole-document request, "" for "this document", else None."""
    text = _request_text(question)
    for pattern in _PATTERNS:
        if match := pattern.fullmatch(text):
            return next((name for name in match.groupdict().values() if name), "")
    return None


def _unquoted_names(question: str) -> list[tuple[str, bool]]:
    """Possible titles written without quotes, and whether the visitor called them a document."""
    matches = (pattern.fullmatch(_request_text(question)) for pattern in _UNQUOTED)
    return [(match["name"], bool(match["said"])) for match in matches if match]


async def _documents(
    session: AsyncSession, project: Project, limit: int, tags: Collection[str]
) -> Sequence[Document]:
    return (
        await session.scalars(
            select(Document)
            .where(
                Document.project_id == project.id,
                usable(tags=tags),
                select(DocumentChunk.id).where(DocumentChunk.document_id == Document.id).exists(),
            )
            .order_by(Document.created_at, Document.id)
            .limit(limit)
        )
    ).all()


def _find(documents: Sequence[Document], name: str, *, partial: bool = True) -> Document | None:
    """The one document with this title, or None when it is unknown or could be several."""
    wanted = _plain_title(name)
    if len(wanted) < MIN_TITLE_CHARS:
        return None
    found = [document for document in documents if _plain_title(document.title) == wanted]
    if not found and partial:
        found = [document for document in documents if wanted in _plain(document.title)]
    return found[0] if len(found) == 1 else None


async def _requested_document(
    session: AsyncSession, project: Project, question: str, tags: Collection[str]
) -> Document | None:
    name = overview_request(question)
    if name == "":
        documents = await _documents(session, project, 2, tags)
        return documents[0] if len(documents) == 1 else None
    if name is not None:
        return _find(await _documents(session, project, MAX_DOCUMENTS, tags), name)
    names = _unquoted_names(question)
    if not names:
        return None
    documents = await _documents(session, project, MAX_DOCUMENTS, tags)
    # "介紹退款" is a question about refunds even when one title contains the word, so a part of a
    # title only counts when the visitor said it is a document.
    for name, said in names:
        if document := _find(documents, name, partial=said):
            return document
    return None


_ASK = {
    "zh": ("請問你想了解哪一份文件？", "請告訴我文件名稱。", "「{}」在講什麼？"),
    "en": ("Which document do you mean?", " Please tell me its title.", "Summarize “{}”"),
}
# Characters that would end the quoted title or the list of choices early.
_TITLE_BREAK = re.compile(r"[|｜\[\]《》「」『』“”\"]")


async def ask_which_document(
    session: AsyncSession,
    project: Project,
    question: str,
    locale: str,
    tags: Collection[str] = (),
) -> str | None:
    """A question back when "this document" could be several, with the titles when they are few.

    The choices are complete requests, so tapping one is answered like any other message.
    """
    if overview_request(question) != "":
        return None
    documents = await _documents(session, project, MAX_OPTIONS + 1, tags)
    if len(documents) < 2:
        return None
    text, ask_title, choice = _ASK.get(locale.split("-")[0].lower(), _ASK["en"])
    room = MAX_OPTION_CHARS - len(choice.format(""))
    names = [
        next((part.strip() for part in _TITLE_BREAK.split(document.title) if part.strip()), "")
        [:room].strip()
        for document in documents
    ]
    resolved = [_find(documents, name) for name in names]
    if len(documents) > MAX_OPTIONS or resolved != list(documents):
        return text + ask_title
    return text + OPTIONS_OPEN + " | ".join(choice.format(name) for name in names) + OPTIONS_CLOSE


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
    session: AsyncSession,
    project: Project,
    question: str,
    limit: int,
    tags: Collection[str] = (),
) -> list[RetrievedChunk]:
    """Passages to summarise a document from; empty when normal retrieval should answer."""
    document = await _requested_document(session, project, question, tags)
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
