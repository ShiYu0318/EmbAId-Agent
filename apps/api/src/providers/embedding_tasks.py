"""Task prefixes that some embedding models were trained with.

Asymmetric retrieval models expect the query and the passage to be marked differently. Sent
without the marks, nomic-embed-text and the E5 family place a short question and a long passage
in different regions of the space, so the right passage ranks lower than it should.
"""

from langchain_core.embeddings import Embeddings

# Model name fragment -> (query prefix, document prefix), matched case-insensitively.
TASK_PREFIXES: dict[str, tuple[str, str]] = {
    "nomic-embed-text": ("search_query: ", "search_document: "),
    "e5-": ("query: ", "passage: "),
    "mxbai-embed-large": ("Represent this sentence for searching relevant passages: ", ""),
    "snowflake-arctic-embed": ("Represent this sentence for searching relevant passages: ", ""),
}


def task_prefixes(model: str) -> tuple[str, str] | None:
    name = model.lower()
    for fragment, prefixes in TASK_PREFIXES.items():
        if fragment in name:
            return prefixes
    return None


class TaskPrefixedEmbeddings(Embeddings):
    def __init__(self, inner: Embeddings, query_prefix: str, document_prefix: str) -> None:
        self.inner = inner
        self.query_prefix = query_prefix
        self.document_prefix = document_prefix

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return self.inner.embed_documents([self.document_prefix + text for text in texts])

    def embed_query(self, text: str) -> list[float]:
        return self.inner.embed_query(self.query_prefix + text)

    async def aembed_documents(self, texts: list[str]) -> list[list[float]]:
        return await self.inner.aembed_documents([self.document_prefix + text for text in texts])

    async def aembed_query(self, text: str) -> list[float]:
        return await self.inner.aembed_query(self.query_prefix + text)


def with_task_prefixes(embeddings: Embeddings, model: str) -> Embeddings:
    prefixes = task_prefixes(model)
    if prefixes is None:
        return embeddings
    return TaskPrefixedEmbeddings(embeddings, *prefixes)
