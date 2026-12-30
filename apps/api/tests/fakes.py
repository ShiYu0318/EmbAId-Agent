from collections.abc import AsyncIterator, Callable, Collection, Sequence
from typing import Any

from langchain_core.embeddings import Embeddings
from langchain_core.messages import AIMessageChunk, BaseMessage

from src.search.base import IndexedChunk, SearchHit


class FakeEmbeddings(Embeddings):
    def __init__(self, dimensions: int = 8) -> None:
        self.dimensions = dimensions
        self.calls: list[str] = []

    def _vector(self, text: str) -> list[float]:
        vector = [0.0] * self.dimensions
        for index, char in enumerate(text):
            vector[index % self.dimensions] += (ord(char) % 17) / 17
        norm = sum(value * value for value in vector) ** 0.5 or 1.0
        return [value / norm for value in vector]

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return [self._vector(text) for text in texts]

    def embed_query(self, text: str) -> list[float]:
        self.calls.append(text)
        return self._vector(text)

    async def aembed_documents(self, texts: list[str]) -> list[list[float]]:
        return self.embed_documents(texts)

    async def aembed_query(self, text: str) -> list[float]:
        return self.embed_query(text)


def reply_with_usage(content: str, usage: tuple[int, int] | None) -> AIMessageChunk:
    """A non-streamed reply that reports (input, output) token usage, like real providers."""
    message = AIMessageChunk(content=content)
    if usage is not None:
        message.usage_metadata = {
            "input_tokens": usage[0],
            "output_tokens": usage[1],
            "total_tokens": usage[0] + usage[1],
        }
    return message


class FakeChatModel:
    def __init__(
        self,
        reply: str = "這是根據知識庫的回答。",
        tokens: int = 4,
        usage: tuple[int, int] | None = None,
        running_totals: bool = False,
    ) -> None:
        self.reply = reply
        self.tokens = tokens
        # (input, output) tokens, reported like real providers: input on the first chunk,
        # output on the last one.
        self.usage = usage
        # Like Gemini's OpenAI-compatible endpoint: every chunk carries the totals so far.
        self.running_totals = running_totals
        self.prompts: list[list[BaseMessage]] = []

    async def astream(self, messages: list[BaseMessage], **kwargs: Any) -> AsyncIterator[Any]:
        self.prompts.append(messages)
        size = max(1, len(self.reply) // self.tokens)
        starts = list(range(0, len(self.reply), size))
        for index, start in enumerate(starts):
            chunk = AIMessageChunk(content=self.reply[start : start + size])
            if self.usage is not None:
                if self.running_totals:
                    input_tokens = self.usage[0]
                    output_tokens = self.usage[1] * (index + 1) // len(starts)
                else:
                    input_tokens = self.usage[0] if index == 0 else 0
                    output_tokens = self.usage[1] if index == len(starts) - 1 else 0
                chunk.usage_metadata = {
                    "input_tokens": input_tokens,
                    "output_tokens": output_tokens,
                    "total_tokens": input_tokens + output_tokens,
                }
            yield chunk

    async def ainvoke(self, messages: Any, **kwargs: Any) -> AIMessageChunk:
        self.prompts.append(messages)
        return AIMessageChunk(content=self.reply)


class FakeSearchBackend:
    def __init__(self) -> None:
        self.chunks: dict[str, IndexedChunk] = {}
        self.vector_results: list[SearchHit] | None = None
        self.lexical_results: list[SearchHit] | None = None
        # Lexical results that depend on the (tokenized) query text.
        self.lexical_for: Callable[[str], list[SearchHit]] | None = None

    async def upsert(self, chunks: list[IndexedChunk]) -> None:
        for chunk in chunks:
            self.chunks[chunk.chunk_id] = chunk

    async def delete_document(self, project_id: str, document_id: str) -> None:
        self.chunks = {
            key: value
            for key, value in self.chunks.items()
            if not (value.project_id == project_id and value.document_id == document_id)
        }

    async def delete_project(self, project_id: str) -> None:
        self.chunks = {
            key: value for key, value in self.chunks.items() if value.project_id != project_id
        }

    def _scored(
        self, project_id: str, limit: int, skip: Collection[str] = ()
    ) -> list[SearchHit]:
        hits = []
        for rank, chunk in enumerate(
            [
                c
                for c in self.chunks.values()
                if c.project_id == project_id and c.document_id not in skip
            ][:limit]
        ):
            hits.append(
                SearchHit(
                    chunk_id=chunk.chunk_id,
                    document_id=chunk.document_id,
                    score=1.0 - rank * 0.1,
                    rank=rank,
                )
            )
        return hits

    async def vector_search(
        self,
        project_id: str,
        embedding: Sequence[float],
        limit: int,
        *,
        skip: Collection[str] = (),
    ) -> list[SearchHit]:
        if self.vector_results is not None:
            return self.vector_results
        return self._scored(project_id, limit, skip)

    async def lexical_search(
        self, project_id: str, query: str, limit: int, *, skip: Collection[str] = ()
    ) -> list[SearchHit]:
        if self.lexical_for is not None:
            return self.lexical_for(query)
        if self.lexical_results is not None:
            return self.lexical_results
        return self._scored(project_id, limit, skip)
