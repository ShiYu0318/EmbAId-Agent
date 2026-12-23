import asyncio
from collections.abc import Sequence
from typing import Any, Protocol

from ..rag.text import message_text, with_title

MAX_DOCUMENT_CHARS = 8000
MAX_CONCURRENCY = 4

PROMPT = """<document>
{document}
</document>

Here is a chunk taken from that document:
<chunk>
{chunk}
</chunk>

Write one or two short sentences situating this chunk within the whole document so it can be
understood on its own during search. Answer in the same language as the document. Reply with the
situating context only, no preamble."""


class ChatModel(Protocol):
    async def ainvoke(self, input: Any, **kwargs: Any) -> Any: ...


# For documents longer than MAX_DOCUMENT_CHARS: enough of the opening to say what the document is,
# then the text around the chunk. The opening comes first so that providers can cache it.
OPENING_CHARS = 2000
AROUND_CHARS = 2500


def document_view(text: str, location: dict[str, Any], limit: int = MAX_DOCUMENT_CHARS) -> str:
    """The part of the document the model reads to situate one chunk."""
    if len(text) <= limit:
        return text
    start, end = location.get("start"), location.get("end")
    if start is None or end is None:
        return text[:limit]
    begin, finish = start - AROUND_CHARS, end + AROUND_CHARS
    if begin <= OPENING_CHARS:
        return text[: max(finish, OPENING_CHARS)]
    return f"{text[:OPENING_CHARS]}\n[...]\n{text[begin:finish]}"


def combine(context: str, chunk: str) -> str:
    return f"{context}\n\n{chunk}"


async def contextualize(
    chunks: list[str],
    document_text: str,
    model: ChatModel | None,
    enabled: bool = True,
    concurrency: int = MAX_CONCURRENCY,
    max_document_chars: int = MAX_DOCUMENT_CHARS,
    locations: Sequence[dict[str, Any]] | None = None,
) -> list[str | None]:
    if not chunks:
        return []
    if not enabled or model is None:
        return [None] * len(chunks)

    places = locations or [{}] * len(chunks)
    semaphore = asyncio.Semaphore(max(1, concurrency))

    async def describe(chunk: str, location: dict[str, Any]) -> str | None:
        document = document_view(document_text, location, max_document_chars)
        async with semaphore:
            try:
                response = await model.ainvoke(PROMPT.format(document=document, chunk=chunk))
            except Exception:
                return None
        context = message_text(response.content).strip()
        return combine(context, chunk) if context else None

    results = await asyncio.gather(
        *(describe(chunk, place) for chunk, place in zip(chunks, places, strict=True)),
        return_exceptions=True,
    )
    return [None if isinstance(result, BaseException) else result for result in results]


def embedding_inputs(
    chunks: list[str], contextual: list[str | None], title: str | None = None
) -> list[str]:
    return [
        with_title(title, context or chunk)
        for chunk, context in zip(chunks, contextual, strict=True)
    ]
