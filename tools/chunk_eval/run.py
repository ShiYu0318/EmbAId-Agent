"""Run from apps/api with PYTHONPATH=. .venv/bin/python ../../tools/chunk_eval/run.py."""

import sqlite3
import statistics
import time
from pathlib import Path

from src.ingestion.chunking import chunk_text
from src.rag.text import lexical_query
from src.search.sqlite_faiss import _match_expression

ROOT = Path(__file__).resolve().parents[2]
CASES = {
    "README.md": [
        ("scanned document page limit", "OCR_MAX_PAGES"),
        ("Qdrant server in-process", ":memory:"),
        ("sitemap download size", "5000000"),
        ("refusal gate per project", "CONFIDENCE_THRESHOLD"),
        ("multilingual hosted Jina", "jina-reranker-v2-base-multilingual"),
        ("adaptive retrieval rounds", "MAX_RETRIEVAL_ROUNDS"),
        ("password hashing", "argon2"),
        ("rotate access token", "/auth/refresh"),
        ("Vertex cloud credentials", "GOOGLE_CLOUD_PROJECT"),
        ("embedding model dimensions mismatch", "EMBEDDING_DIMENSIONS"),
    ],
    "README.zh-TW.md": [
        ("一份文件最多掃描幾頁", "OCR_MAX_PAGES"),
        ("Qdrant 在 API 程序執行", ":memory:"),
        ("爬蟲下載頁面大小上限", "5000000"),
        ("專案拒答門檻設定", "CONFIDENCE_THRESHOLD"),
        ("重排序後段落數", "RETRIEVAL_TOP_K"),
        ("自適應檢索輪數上限", "MAX_RETRIEVAL_ROUNDS"),
        ("密碼雜湊", "argon2"),
        ("更換多語重排序模型", "RERANK_MODEL"),
        ("向量模型維度不一致", "EMBEDDING_DIMENSIONS"),
        ("爬蟲不能指向哪些網址", "loopback"),
    ],
}


def evaluate(chunks, cases):
    db = sqlite3.connect(":memory:")
    db.execute("CREATE VIRTUAL TABLE docs USING fts5(tokens)")
    db.executemany("INSERT INTO docs VALUES (?)", [(lexical_query(c),) for c in chunks])
    ranks = []
    for query, target in cases:
        rows = db.execute(
            "SELECT rowid FROM docs WHERE docs MATCH ? ORDER BY rank, rowid LIMIT 5",
            (_match_expression(query),),
        )
        rank = next((i for i, (j,) in enumerate(rows, 1) if target in chunks[j - 1]), 0)
        ranks.append(rank)
    db.close()
    return {
        "hits@1": ranks.count(1),
        "hits@5": sum(bool(r) for r in ranks),
        "MRR@5": round(statistics.mean(1 / r if r else 0 for r in ranks), 3),
        "ranks": ranks,
    }


def department_fixture():
    """Synthetic contrast set. Each long department section has identical policy vocabulary."""
    sections = []
    cases = []
    for i in range(20):
        department = f"Dept{i:02d}"
        code = f"FORM-{(i * 31 + 19) % 101:03d}"
        sections.append(
            f"## {department}\n"
            + "Applications must include a signed copy of all supporting documents. " * 20
            + f"\n\nThe required fellowship renewal form is {code}."
        )
        cases.append((f"{department} fellowship renewal form", code))
    return "\n\n".join(sections), cases


if __name__ == "__main__":
    for filename, cases in CASES.items():
        text = (ROOT / filename).read_text(encoding="utf-8")
        if any(label not in text for _, label in cases):
            raise ValueError("README changed, verify labels")
        for strategy in ("recursive", "adaptive"):
            samples = []
            for _ in range(51):
                start = time.perf_counter_ns()
                chunks = chunk_text(text, strategy=strategy)
                samples.append((time.perf_counter_ns() - start) / 1e6)
            print(
                filename,
                strategy,
                len(chunks),
                sum(map(len, chunks)),
                round(statistics.median(samples[1:]), 3),
                evaluate(chunks, cases),
            )

    text, cases = department_fixture()
    for strategy in ("recursive", "adaptive"):
        chunks = chunk_text(text, strategy=strategy)
        print("Synthetic", strategy, len(chunks), sum(map(len, chunks)), evaluate(chunks, cases))
