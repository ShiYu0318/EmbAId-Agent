import asyncio

import pytest

from src.db.models import Project
from src.rag.retriever import Retriever
from src.rag.types import RetrievalTrace
from src.search.base import SearchHit
from tests.fakes import FakeEmbeddings, FakeSearchBackend


async def test_lexical_search_overlaps_embedding_and_keeps_fusion():
    started = asyncio.Event()

    class Backend(FakeSearchBackend):
        async def lexical_search(self, project_id, query, limit, **options):
            started.set()
            return [SearchHit("c", "d", 0.5, 1)]

        async def vector_search(self, project_id, embedding, limit, **options):
            assert embedding == [1.0]
            return [SearchHit("c", "d", 1.0, 1)]

    class Embeddings(FakeEmbeddings):
        async def aembed_query(self, text):
            await asyncio.wait_for(started.wait(), 1)
            return [1.0]

    trace = RetrievalTrace("query")
    retriever = Retriever(None, Project(id="p"), Backend(), Embeddings(), candidates=5)
    hits = await retriever.find("query", trace)
    assert [(h.chunk_id, h.rrf_score) for h in hits] == [("c", 1.0)]
    assert {"embed", "search", "fuse"} == trace.timings_ms.keys()


@pytest.mark.parametrize("failure", ["embed", "vector", "request"])
async def test_interrupted_search_finishes_lexical_task(failure):
    started = asyncio.Event()
    closed = asyncio.Event()

    class Backend(FakeSearchBackend):
        async def lexical_search(self, project_id, query, limit, **options):
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                closed.set()

        async def vector_search(self, project_id, embedding, limit, **options):
            raise RuntimeError("vector")

    class Embeddings(FakeEmbeddings):
        async def aembed_query(self, text):
            await started.wait()
            if failure == "embed":
                raise RuntimeError("embed")
            if failure == "request":
                await asyncio.Event().wait()
            return [1.0]

    retriever = Retriever(None, Project(id="p"), Backend(), Embeddings(), candidates=5)
    async with asyncio.timeout(2):
        task = asyncio.create_task(retriever.find("query", RetrievalTrace("query")))
        await started.wait()
        if failure == "request":
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        else:
            with pytest.raises(RuntimeError, match=failure):
                await task
    assert closed.is_set()
