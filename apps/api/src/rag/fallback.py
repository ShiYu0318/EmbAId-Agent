"""Show the retrieved passages when the chat model could not write an answer (#263)."""

import re
from collections.abc import Sequence

from .types import RetrievedChunk

MAX_PASSAGES = 3
MAX_PASSAGE_CHARS = 280

NOTICES = {
    "zh": "目前無法產生完整回答，以下是網站上最相關的內容：",
    "en": "I can't write a full answer right now. This is the most relevant content I found:",
    "ja": "現在、回答を作成できません。サイト内の関連性の高い内容は次のとおりです。",
}

_WHITESPACE = re.compile(r"\s+")
# Markdown that would restyle the notice or turn page text into links and lists of its own.
_MARKUP = re.compile(r"[*_`\[\]#|]+")


def _plain(text: str, limit: int) -> str:
    text = _WHITESPACE.sub(" ", _MARKUP.sub("", text)).strip()
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def passages_reply(chunks: Sequence[RetrievedChunk], locale: str) -> str:
    """The best passages as a short list, under a notice in the visitor's language."""
    notice = NOTICES.get(locale.split("-")[0].lower(), NOTICES["zh"])
    items = [
        f"- **{_plain(chunk.document_title, 80)}**: {_plain(chunk.content, MAX_PASSAGE_CHARS)}"
        for chunk in chunks[:MAX_PASSAGES]
    ]
    return "\n".join([notice, "", *items])
