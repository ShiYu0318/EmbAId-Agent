"""Encode BEIR documents and test queries with the locally installed Ollama model."""

import csv
import hashlib
import json
import sys
from collections import defaultdict
from pathlib import Path

import httpx
import numpy as np

from src.providers.embedding_tasks import task_prefixes
from src.rag.text import with_title

MODEL = "nomic-embed-text:latest"


def dataset(root):
    relevant = defaultdict(dict)
    with (root / "qrels/test.tsv").open(encoding="utf8") as f:
        for qid, did, score in list(csv.reader(f, delimiter="\t"))[1:]:
            if int(score) > 0:
                relevant[qid][did] = int(score)

    def rows(name):
        with (root / name).open(encoding="utf8") as f:
            for line in f:
                row = json.loads(line)
                yield str(row["_id"]), with_title(row.get("title"), row["text"])

    docs = dict(rows("corpus.jsonl"))
    queries = {k: v for k, v in rows("queries.jsonl") if k in relevant}
    if queries.keys() != relevant.keys() or not all(
        ids.keys() <= docs.keys() for ids in relevant.values()
    ):
        raise ValueError("Incomplete BEIR export")
    return docs, queries, relevant


def encode(client, cache, texts, digest):
    cache.mkdir(exist_ok=True, parents=True)
    for i in range(0, len(texts), 16):
        batch = texts[i : i + 16]
        key = hashlib.sha256(json.dumps([digest, batch]).encode()).hexdigest()
        path = cache / f"{key}.npy"
        if not path.exists():
            response = client.post("/api/embed", json={"model": MODEL, "input": batch})
            response.raise_for_status()
            array = np.asarray(response.json()["embeddings"], dtype=np.float32)
            if len(array) != len(batch) or not np.isfinite(array).all():
                raise ValueError("Invalid embedding batch")
            with path.with_suffix(".tmp").open("wb") as f:
                np.save(f, array)
            path.with_suffix(".tmp").replace(path)
        yield from np.load(path, allow_pickle=False)
        if i % 320 == 0:
            print(i, len(texts), file=sys.stderr, flush=True)


def vectors(root, cache):
    docs, queries, relevant = dataset(root)
    query, document = task_prefixes(MODEL)
    with httpx.Client(base_url="http://127.0.0.1:11434", timeout=180, trust_env=False) as client:
        digest = next(
            m["digest"] for m in client.get("/api/tags").json()["models"] if m["name"] == MODEL
        )
        print(digest, file=sys.stderr)
        dv = dict(
            zip(
                docs,
                encode(client, cache, [document + t for t in docs.values()], digest),
                strict=True,
            )
        )
        qv = dict(
            zip(
                queries,
                encode(client, cache, [query + t for t in queries.values()], digest),
                strict=True,
            )
        )
    return docs, queries, relevant, dv, qv


if __name__ == "__main__":
    vectors(*map(Path, sys.argv[1:]))
