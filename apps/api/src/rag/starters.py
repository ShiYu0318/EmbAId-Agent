"""Starter questions written from a crawled website, for the widget's suggestion chips.

After a crawl finishes indexing, the chat model reads the opening passage of a handful of the
crawled pages and writes one visitor question per page. A question is kept only when the
reranker agrees that its own page answers it, so a suggestion never leads to a refusal.
Questions are written in the project's language, like the widget around them (#296).
The questions are stored as drafts in ``widget_config["generated_questions"]``; when the widget
has no suggestions yet, the first few are applied so a new project starts with useful chips.
"""

import logging
import re
from dataclasses import replace
from datetime import UTC, datetime

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import HumanMessage, SystemMessage
from sqlalchemy import func, select
from sqlalchemy.orm.attributes import flag_modified

from ..config import get_settings
from ..db.models import Document, DocumentChunk, Project
from ..db.session import session_scope
from ..providers.registry import build_chat_model
from .prompt import sanitize
from .rerank import rerank
from .text import message_text
from .types import RetrievalTrace, RetrievedChunk
from .validity import usable

logger = logging.getLogger(__name__)

GENERATED_KEY = "generated_questions"
MAX_PAGES = 8
MAX_QUESTIONS = 6
AUTO_APPLIED = 3
PASSAGE_CHARS = 700
MIN_PASSAGE_CHARS = 120
MAX_QUESTION_CHARS = 60

_CJK = re.compile(r"[぀-ヿ㐀-䶿一-鿿]")
# Numbering, bullets and stray punctuation ("？什麼是…") that small models put first.
_LEADING_MARKER = re.compile(
    r"^[\s?？:：、。.,，]*(?:(?:[-*•]|\d+[.)、:]|[Qq]\d*[:：.])[\s?？:：]*)?"
)
_QUOTES = "\"'“”‘’「」『』"
# A Chinese chip must actually ask something ("碩士班招生快訊？" is a headline, not a question).
_CJK_QUESTION = re.compile(
    r"什麼|什么|哪|如何|怎麼|怎么|怎樣|嗎|吗|幾|几|多少|是否|何時|何时|誰|谁|為什麼|为什么|有沒有|能否|可以"
)
# Questions about the website itself, or echoes of the prompt, help no visitor.
_META = re.compile(
    r"<|>|title=|本站|本網站|網站導覽|无障碍|無障礙|this page|this site|website", re.I
)
# Navigation pages describe the site, not the organisation.
_SKIPPED_TITLES = re.compile(r"網站導覽|网站导览|sitemap|site map|accessibility|無障礙", re.I)

# One page per call, with the instructions in the language to write in: small local models
# (llama3) given several pages at once ignore the format and answer in English.
PROMPTS = {
    True: """你負責為網站客服聊天視窗撰寫「建議提問」按鈕。閱讀 <page> 裡這一頁的內容，
寫出一個訪客可能會問、而且這一頁能回答的具體問題。

規則：
- 只問這一頁寫明的具體事實，例如日期、期限、資格、流程、費用、地點或聯絡方式。
- 直接點出主題（例如「碩士班學位考試」），不要說「這一頁」或「本站」。
- 不超過 25 個字，以「？」結尾。這一頁是其他語言時，仍然用繁體中文提問。
- 只輸出這一個問題，不要編號、引號或任何說明。""",
    False: """You write a starter question shown as a button in a website's help chat. Read the
page in <page> and write one question that a visitor would plausibly ask and this page answers.

Rules:
- Ask about a concrete fact the page states: a date, deadline, requirement, procedure, fee,
  place or contact. Never ask what a page or section "is" or "contains".
- Name the specific subject (for example "the refund policy"), never "this page".
- At most 12 words, in English even when the page is in another language, ending with "?".
- Output only the question: no numbering, quotes or explanation.""",
}


def _is_cjk(text: str) -> bool:
    """Whether the text is mostly Chinese."""
    letters = [char for char in text if char.isalpha()]
    return bool(letters) and len(_CJK.findall(text)) / len(letters) > 0.3


def _clean(line: str, cjk: bool) -> str | None:
    question = _LEADING_MARKER.sub("", line).strip().strip(_QUOTES).strip()
    if not question or len(question) > MAX_QUESTION_CHARS or _META.search(question):
        return None
    if cjk:
        # llama-class models drift into English; such a chip would not match the site.
        if not _CJK.search(question) or not _CJK_QUESTION.search(question):
            return None
        question = question.rstrip("?？。.") + "？"
    elif _is_cjk(question):
        return None
    elif not question.endswith("?"):
        question = question.rstrip(".") + "?"
    return question


def parse_questions(reply: str, cjk: bool) -> list[str]:
    questions: list[str] = []
    seen: set[str] = set()
    for line in reply.splitlines():
        question = _clean(line, cjk)
        key = re.sub(r"\W", "", question or "").casefold()
        if question and key and key not in seen:
            seen.add(key)
            questions.append(question)
    return questions


async def _passages(project_id: str, source_id: str | None) -> list[RetrievedChunk]:
    """The opening passage of up to MAX_PAGES pages, richest pages first.

    Pages with more chunks say more (regulations, announcements, admissions); short ones are
    mostly navigation and headlines, which make vague questions.
    """
    sizes = (
        select(DocumentChunk.document_id, func.count().label("chunks"))
        .group_by(DocumentChunk.document_id)
        .subquery()
    )
    async with session_scope() as session:
        query = (
            select(Document, DocumentChunk)
            .join(DocumentChunk, DocumentChunk.document_id == Document.id)
            .join(sizes, sizes.c.document_id == Document.id)
            .where(
                Document.project_id == project_id,
                Document.status == "ready",
                usable(),
                DocumentChunk.ordinal == 0,
            )
            .order_by(sizes.c.chunks.desc(), Document.created_at, Document.id)
        )
        if source_id is not None:
            query = query.where(Document.source_id == source_id)
        rows = (await session.execute(query)).all()

    passages: list[RetrievedChunk] = []
    titles: set[str] = set()
    for document, chunk in rows:
        text = chunk.content.strip()
        if (
            len(text) < MIN_PASSAGE_CHARS
            or document.title in titles
            or _SKIPPED_TITLES.search(document.title)
        ):
            continue
        titles.add(document.title)
        passages.append(
            RetrievedChunk(
                chunk_id=chunk.id,
                document_id=document.id,
                document_title=document.title,
                document_url=document.url,
                content=text[:PASSAGE_CHARS],
                score=0.0,
            )
        )
        if len(passages) == MAX_PAGES:
            break
    return passages


async def write_questions(
    chat_model: BaseChatModel, passages: list[RetrievedChunk], locale: str
) -> list[str]:
    """One question per page, in page order, skipping pages whose reply is unusable."""
    language = locale.split("-")[0].lower()
    # There are instructions for Chinese and English; other projects follow their pages.
    cjk = (
        language == "zh"
        if language in ("zh", "en")
        else _is_cjk("\n".join(passage.content for passage in passages))
    )
    questions: list[str] = []
    for passage in passages:
        page = (
            f'<page title="{sanitize(passage.document_title)}">\n'
            f"{sanitize(passage.content)}\n</page>"
        )
        try:
            response = await chat_model.ainvoke([SystemMessage(PROMPTS[cjk]), HumanMessage(page)])
        except Exception as exc:
            logger.info("starter question for %s failed (%s)", passage.document_id, exc)
            continue
        written = parse_questions(message_text(response.content), cjk=cjk)
        fresh = [question for question in written if question not in questions]
        if fresh:
            questions.append(fresh[0])
    return questions


async def answerable(
    questions: list[str], passages: list[RetrievedChunk], threshold: float
) -> list[str]:
    """Keep the questions some crawled passage answers well enough to clear the threshold.

    Without a reranker there is nothing to check against, so every question is kept.
    """
    settings = get_settings()
    if not settings.rerank_enabled:
        return questions
    kept: list[str] = []
    for question in questions:
        scored = await rerank(
            question,
            [replace(passage) for passage in passages],
            RetrievalTrace(original_query=question),
            model_name=settings.rerank_model,
        )
        best = max((chunk.rerank_score or 0.0 for chunk in scored), default=0.0)
        if best >= threshold or all(chunk.rerank_score is None for chunk in scored):
            kept.append(question)
    return kept


async def generate_starter_questions(
    project_id: str, source_id: str | None = None, *, chat_model: BaseChatModel | None = None
) -> list[str]:
    """Write, check and store starter questions for a project; returns what was stored."""
    async with session_scope() as session:
        project = await session.get(Project, project_id)
        if project is None:
            return []
        threshold = project.confidence_threshold
        locale = project.default_locale
        model = chat_model or build_chat_model(project.chat_provider, project.chat_model)

    passages = await _passages(project_id, source_id)
    if not passages:
        return []
    questions = await write_questions(model, passages, locale)
    questions = (await answerable(questions, passages, threshold))[:MAX_QUESTIONS]
    if not questions:
        return []

    async with session_scope() as session:
        project = await session.get(Project, project_id)
        if project is None:
            return []
        config = dict(project.widget_config or {})
        config[GENERATED_KEY] = {
            "questions": questions,
            "source_id": source_id,
            "generated_at": datetime.now(UTC).isoformat(),
        }
        # Fill an empty widget so a new project starts with chips; never replace ones the
        # owner wrote.
        if not [q for q in config.get("suggested_questions") or [] if str(q).strip()]:
            config["suggested_questions"] = questions[:AUTO_APPLIED]
        project.widget_config = config
        flag_modified(project, "widget_config")
        await session.commit()
    return questions


async def generate_after_crawl(project_id: str, source_id: str) -> None:
    """Run after a crawl finishes; a failure here must never fail the crawl."""
    try:
        await generate_starter_questions(project_id, source_id)
    except Exception:
        logger.warning("could not write starter questions for %s", project_id, exc_info=True)
