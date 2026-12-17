"""Measure two-source retrieval with and without document graph diffusion."""

import asyncio
import hashlib
import json
import re
import sys
from collections import defaultdict
from itertools import combinations
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter
from urllib.parse import urlsplit

import httpx
import numpy as np
from embed import MODEL, encode
from evaluate import metrics
from src.providers.embedding_tasks import task_prefixes
from src.rag.retriever import fuse
from src.rag.text import lexical_query, with_title
from src.search.base import IndexedChunk
from src.search.sqlite_faiss import SqliteFaissBackend


def graph(records, include_terms):
    """Two types of intermediate nodes: hostnames and shared surface forms."""
    postings = defaultdict(set)
    n = len(records)
    for i, record in enumerate(records):
        postings[("host", urlsplit(record["metadata"]["url"]).hostname)].add(i)
        if include_terms:
            text = "".join((record["title"] + "。" + record["text"]).split())
            # Multi-character terms and acronyms. Do not infer named relations.
            for term in re.findall(r"(?=([一-鿿]{4}))|([A-Z]{3,})", text):
                postings[("term", term[0] or term[1])].add(i)
    hosts = np.zeros((n, n))
    terms = np.zeros_like(hosts)
    for (kind, _), ids in postings.items():
        if len(ids) < 2 or len(ids) > n // 3:
            continue
        weight = np.log(n / len(ids))
        for i, j in combinations(sorted(ids), 2):
            if kind == "host":
                hosts[i, j] = 1
            else:
                terms[i, j] += weight
    adj = hosts + np.log1p(terms)
    adj += adj.T
    np.fill_diagonal(adj, adj.sum(axis=1) == 0)
    return adj / adj.sum(axis=1, keepdims=True)


def diffuse(matrix, ordering):
    seed = np.zeros(len(matrix))
    for rank, idx in enumerate(ordering[:3], 1):
        seed[idx] = 1 / rank
    seed /= seed.sum()
    probability = seed
    for _ in range(20):
        probability = 0.5 * seed + 0.5 * (probability @ matrix)
    return sorted(ordering, key=probability.__getitem__, reverse=True)


def load_queries(records):
    pages = {r["_id"]: "".join(r["text"].split()) for r in records}
    labels = json.loads(
        Path(__file__).with_name("questions.json").read_text(encoding="utf8")
    )
    for topic, label in labels.items():
        if len(label["evidence"]) != 2:
            raise ValueError(topic)
        for did, spans in label["evidence"].items():
            matches = [k for k, t in pages.items() if all(s in t for s in spans)]
            if matches != [did]:
                raise ValueError(f"Review {topic}: expected {did}, found {matches}")
        for lang in ("zh", "en"):
            yield topic + "-" + lang, label[lang], dict.fromkeys(label["evidence"], 1)


def score(ids, relevant):
    return [int(set(relevant) <= set(ids[:k])) for k in (2, 3, 5)] + [
        metrics(ids, relevant)[0]
    ]


async def run(root, cache, backend):
    path = root / "corpus.jsonl"
    records = list(map(json.loads, path.read_text(encoding="utf8").splitlines()))
    graphs = {"host": graph(records, False), "host_terms": graph(records, True)}
    ids = [r["_id"] for r in records]
    texts = [with_title(r["title"], r["text"]) for r in records]
    queries = list(load_queries(records))
    q, d = task_prefixes(MODEL)
    with httpx.Client(
        base_url="http://127.0.0.1:11434", timeout=180, trust_env=False
    ) as client:
        digest = next(
            m["digest"]
            for m in client.get("/api/tags").json()["models"]
            if m["name"] == MODEL
        )
        dv = list(encode(client, cache, [d + t for t in texts], digest))
        qv = list(encode(client, cache, [q + t for _, t, _ in queries], digest))
    await backend.upsert(
        [
            IndexedChunk(i, "eval", i, t, v.tolist())
            for i, t, v in zip(ids, texts, dv, strict=True)
        ]
    )
    rows = {}
    times = defaultdict(list)
    for (qid, question, relevant), vector in zip(queries, qv, strict=True):
        start = perf_counter()
        dense, sparse = await asyncio.gather(
            backend.vector_search("eval", vector.tolist(), 30),
            backend.lexical_search("eval", lexical_query(question), 30),
        )
        hybrid = [hit.chunk_id for hit in fuse(dense, sparse, k=60)]
        times["hybrid"].append((perf_counter() - start) * 1000)
        ordering = [ids.index(k) for k in hybrid]
        ranked = {"hybrid": hybrid}
        for name, matrix in graphs.items():
            start = perf_counter()
            ranked[name] = [ids[i] for i in diffuse(matrix, ordering)]
            times[name + "_extra"].append((perf_counter() - start) * 1000)
        rows[qid] = {k: score(v, relevant) for k, v in ranked.items()}
    summary = {}
    for group in ("all", "bridge", "comparison", "zh", "en"):
        cohort = [
            r
            for key, r in rows.items()
            if group == "all"
            or key.endswith("-" + group)
            or (group == "comparison" and key.startswith("compare-"))
            or (group == "bridge" and not key.startswith("compare-"))
        ]
        summary[group] = {
            k: np.mean([r[k] for r in cohort], axis=0).tolist()
            for k in ("hybrid", *graphs)
        }
    delta = (
        np.array([r["host_terms"][1] - r["hybrid"][1] for r in rows.values()])
        .reshape(-1, 2)
        .mean(axis=1)
    )
    samples = np.random.default_rng(42).choice(delta, (10000, len(delta))).mean(axis=1)
    return {
        "corpus_sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        "model_digest": digest,
        "undirected_edges": {
            k: int(np.count_nonzero(np.triu(g, 1))) for k, g in graphs.items()
        },
        "columns": ["both@2", "both@3", "both@5", "ndcg10"],
        "means": summary,
        "host_terms_minus_hybrid_both3_topic_ci95": np.percentile(
            samples, [2.5, 97.5]
        ).tolist(),
        "median_ms": {k: float(np.median(v)) for k, v in times.items()},
        "rows": rows,
    }


async def main(root, cache):
    with TemporaryDirectory() as folder:
        backend = SqliteFaissBackend(folder)
        try:
            print(json.dumps(await run(root, cache, backend), indent=2))
        finally:
            await backend.aclose()


if __name__ == "__main__":
    asyncio.run(main(*map(Path, sys.argv[1:])))
