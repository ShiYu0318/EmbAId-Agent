"""Evaluate the actual retrieval adapters. No production indexes or API keys needed."""

import asyncio
import json
import math
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter

import numpy as np
from embed import vectors

from src.rag.retriever import fuse
from src.rag.text import lexical_query
from src.search.base import IndexedChunk
from src.search.qdrant import QdrantBackend
from src.search.sqlite_faiss import SqliteFaissBackend
from src.search.sqlite_vec import SqliteVecBackend


def best_rank(dense, sparse):
    """OpenNotebookLM's order: the best rank in any list first, the RRF sum as tie-break (#268)."""
    return sorted(
        fuse(dense, sparse),
        key=lambda hit: (min(r for r in (hit.vector_rank, hit.lexical_rank) if r), -hit.rrf_score),
    )


def interval(rng, delta):
    return np.percentile(rng.choice(delta, (10000, len(delta))).mean(axis=1), [2.5, 97.5]).tolist()


def metrics(ids, positive):
    ranks = [i for i, d in enumerate(ids, 1) if d in positive]

    def discount(rank):
        return 1 / math.log2(1 + rank)

    ideal = sum(
        gain * discount(i) for i, gain in enumerate(sorted(positive.values(), reverse=True)[:10], 1)
    )
    return [
        sum(positive[ids[r - 1]] * discount(r) for r in ranks if r <= 10) / ideal,
        sum(r <= 5 for r in ranks) / len(positive),
        sum(r <= 30 for r in ranks) / len(positive),
        1 / ranks[0] if ranks and ranks[0] <= 10 else 0,
    ]


async def run(backend, data):
    docs, queries, relevant, dv, qv = data
    chunks = [IndexedChunk(d, "eval", d, t, dv[d].tolist()) for d, t in docs.items()]
    start = perf_counter()
    await backend.upsert(chunks)
    build = perf_counter() - start
    rows = []
    times = []
    for qid, text in queries.items():
        vector = qv[qid].tolist()
        start = perf_counter()
        dense, sparse = await asyncio.gather(
            backend.vector_search("eval", vector, 30),
            backend.lexical_search("eval", lexical_query(text), 30),
        )
        hybrid = fuse(dense, sparse)
        times.append((perf_counter() - start) * 1000)
        methods = [
            dense,
            sparse,
            hybrid,
            fuse(dense, sparse, k=10),
            fuse(dense, sparse, k=1),
            best_rank(dense, sparse),
        ]
        rows.append([metrics([h.chunk_id for h in hits], relevant[qid]) for hits in methods])
    values = np.array(rows)
    rng = np.random.default_rng(42)
    return {
        "documents": len(docs),
        "queries": len(rows),
        "build_s": build,
        "hybrid_ms_p50_p95": np.percentile(times, [50, 95]).tolist(),
        "rrf60_minus_dense_ndcg95": interval(rng, values[:, 2, 0] - values[:, 0, 0]),
        "best_rank_minus_rrf60_ndcg95": interval(rng, values[:, 5, 0] - values[:, 2, 0]),
        "metrics": ["ndcg10", "recall5", "recall30", "mrr10"],
        "scores": dict(
            zip(
                ["dense", "lexical", "rrf60", "rrf10", "rrf1", "best_rank"],
                values.mean(axis=0).tolist(),
                strict=True,
            )
        ),
    }


async def main():
    data = vectors(Path(sys.argv[1]), Path(sys.argv[2]))
    for name in sys.argv[3:] or ["faiss", "qdrant"]:
        with TemporaryDirectory() as folder:
            backend = {
                "faiss": lambda: SqliteFaissBackend(folder),
                "sqlite_vec": lambda: SqliteVecBackend(folder),
                "qdrant": lambda: QdrantBackend(url=":memory:"),
            }[name]()
            try:
                print(json.dumps({name: await run(backend, data)}), flush=True)
            finally:
                await backend.aclose()


if __name__ == "__main__":
    asyncio.run(main())
