"""Local one-passage HyDE experiment. See README.md for the import paths."""

import asyncio
import hashlib
import json
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter

import httpx
import numpy as np
from embed import MODEL, dataset
from evaluate import metrics

from src.providers.embedding_tasks import task_prefixes
from src.rag.retriever import fuse
from src.rag.text import lexical_query
from src.search.base import IndexedChunk
from src.search.sqlite_faiss import SqliteFaissBackend

GENERATOR = "llama3.2:3b"
PROMPT = (
    "Write one plausible passage from a National Central University (Taiwan) website "
    "that would answer the question below. Use the question's language. "
    "Return only the passage, in one or two short sentences.\n\nQuestion: "
)


def hypothetical(client, question):
    response = client.post(
        "/api/generate",
        json={
            "model": GENERATOR,
            "prompt": PROMPT + question,
            "stream": False,
            "options": {"temperature": 0, "seed": 42, "num_predict": 96},
        },
    )
    response.raise_for_status()
    passage = response.json()["response"].strip()
    if not passage:
        raise ValueError("No passage returned")
    return passage


def embed(client, texts):
    response = client.post("/api/embed", json={"model": MODEL, "input": texts})
    response.raise_for_status()
    vectors = response.json()["embeddings"]
    if len(vectors) != len(texts) or not np.isfinite(vectors).all():
        raise ValueError("Invalid embedding batch")
    return vectors


async def evaluate(root, client, backend):
    docs, queries, positives = dataset(root)
    prefix_q, prefix_d = task_prefixes(MODEL)
    vectors = embed(client, [prefix_d + text for text in docs.values()])
    await backend.upsert(
        [
            IndexedChunk(d, "eval", d, text, vector)
            for (d, text), vector in zip(docs.items(), vectors, strict=True)
        ]
    )
    hypothetical(client, "Where is the campus?")
    await backend.lexical_search("eval", lexical_query("Where is the campus?"), 30)
    await backend.vector_search("eval", vectors[0], 30)
    results = {}
    for i, (qid, question) in enumerate(queries.items()):
        row = {}
        for method in ["base", "hyde"] if i % 2 == 0 else ["hyde", "base"]:
            start = perf_counter()
            text = (
                prefix_d + hypothetical(client, question)
                if method == "hyde"
                else prefix_q + question
            )
            generation_ms = (perf_counter() - start) * 1000 if method == "hyde" else 0
            [vector] = embed(client, [text])
            dense, sparse = await asyncio.gather(
                backend.vector_search("eval", vector, 30),
                backend.lexical_search("eval", lexical_query(question), 30),
            )
            ids = [h.chunk_id for h in fuse(dense, sparse, k=60)]
            elapsed = (perf_counter() - start) * 1000
            ndcg, recall, _, mrr = metrics(ids, positives[qid])
            row[method] = [
                ndcg,
                recall,
                mrr,
                float(ids[0] in positives[qid]),
                elapsed,
                generation_ms,
            ]
        results[qid] = row
        print(qid, file=sys.stderr, flush=True)
    return results


def summary(results):
    totals = {}
    for lang in ("all", "zh", "en"):
        subset = [row for qid, row in results.items() if lang == "all" or qid.endswith("-" + lang)]
        totals[lang] = {}
        for method in ("base", "hyde"):
            matrix = np.array([row[method] for row in subset])
            totals[lang][method] = {
                "n": len(subset),
                "ndcg10_recall5_mrr10_hit1": matrix[:, :4].mean(axis=0).tolist(),
                "retrieval_ms_p50_p95": np.percentile(matrix[:, 4], [50, 95]).tolist(),
                "generation_ms_p50": np.median(matrix[:, 5]).item(),
            }
    topics = {}
    for qid, row in results.items():
        topics.setdefault(qid.rsplit("-", 1)[0], []).append(row["hyde"][0] - row["base"][0])
    delta = np.array([np.mean(v) for v in topics.values()])
    samples = np.random.default_rng(42).choice(delta, (10000, len(delta))).mean(axis=1)
    totals["hyde_minus_base_topic_bootstrap_ndcg95"] = np.percentile(samples, [2.5, 97.5]).tolist()
    return totals


async def main(root):
    with (
        TemporaryDirectory() as folder,
        httpx.Client(base_url="http://127.0.0.1:11434", trust_env=False, timeout=180) as client,
    ):
        tags = client.get("/api/tags").json()["models"]
        digests = {m["name"]: m["digest"] for m in tags if m["name"] in (MODEL, GENERATOR)}
        backend = SqliteFaissBackend(folder)
        try:
            rows = await evaluate(root, client, backend)
        finally:
            await backend.aclose()
    hashes = {
        name: hashlib.sha256((root / name).read_bytes()).hexdigest()
        for name in ("corpus.jsonl", "queries.jsonl", "qrels/test.tsv")
    }
    print(
        json.dumps(
            {
                "models": digests,
                "sha256": hashes,
                "summary": summary(rows),
                "columns": ["ndcg10", "recall5", "mrr10", "hit1", "retrieval_ms", "generation_ms"],
                "queries": rows,
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    asyncio.run(main(Path(sys.argv[1])))
