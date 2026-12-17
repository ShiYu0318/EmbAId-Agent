"""Measure incremental updates on an existing local knowledge base."""

import asyncio
import json
from tempfile import TemporaryDirectory
from time import perf_counter

import numpy as np

from src.search.base import IndexedChunk
from src.search.sqlite_faiss import SqliteFaissBackend


async def run(folder):
    backend = SqliteFaissBackend(folder)
    vectors = np.random.default_rng(42).standard_normal((10000, 128)).tolist()
    chunks = [
        IndexedChunk(str(i), "demo", str(i), f"document number {i}", v)
        for i, v in enumerate(vectors)
    ]
    try:
        await backend.upsert(chunks)
        start = perf_counter()
        await backend.upsert(chunks[:1000])
        refresh = perf_counter() - start
        times = []
        for vector in vectors[:300]:
            start = perf_counter()
            await backend.vector_search("demo", vector, 30)
            times.append((perf_counter() - start) * 1000)
        print(
            json.dumps({"refresh_s": refresh, "vector_ms": np.percentile(times, [50, 95]).tolist()})
        )
    finally:
        await backend.aclose()


if __name__ == "__main__":
    with TemporaryDirectory() as folder:
        asyncio.run(run(folder))
