"""From apps/api run PYTHONPATH=.:../.. .venv/bin/python ../../tools/context_eval/run.py."""

import re
import sqlite3
from pathlib import Path

import tiktoken
from tools.chunk_eval.run import CASES

from src.ingestion.chunking import chunk_text
from src.rag.prompt import build_citations, render_context
from src.rag.text import lexical_query
from src.rag.types import RetrievedChunk
from src.search.sqlite_faiss import _match_expression

ROOT = Path(__file__).resolve().parents[2]


def expand(text):
    """Reconstruct the original rendered blocks without access to the raw sources."""
    docs = {}
    bodies = {}

    def resolve(match):
        source, metadata, body = match.groups()
        suffix = ' freshness="stale"' if metadata.endswith(' freshness="stale"') else ""
        metadata = metadata.removesuffix(suffix)
        if metadata.startswith("same_document_as="):
            metadata = docs[metadata.split('"')[1]] + metadata.split('"', 2)[2]
        if " same_text_as=" in metadata:
            metadata, ref = metadata.split(" same_text_as=")
            body = bodies[ref.strip('"')]
        docs[source] = metadata
        bodies[source] = body
        return f'<source id="{source}" {metadata}{suffix}>\n{body}\n</source>'

    return re.sub(r'<source id="(S\d+)" ([^>]*)>\n(.*?)\n</source>', resolve, text, flags=re.S)


enc = tiktoken.get_encoding("o200k_base")
for filename, cases in CASES.items():
    text = (ROOT / filename).read_text(encoding="utf-8")
    chunks = chunk_text(text, strategy="recursive")
    db = sqlite3.connect(":memory:")
    db.execute("CREATE VIRTUAL TABLE docs USING fts5(tokens)")
    db.executemany("INSERT INTO docs VALUES (?)", [(lexical_query(c),) for c in chunks])
    totals = [0, 0]
    hits = [0, 0]
    duplicates = 0
    overlaps = 0
    for query, label in cases:
        rows = db.execute(
            "SELECT rowid FROM docs WHERE docs MATCH ? ORDER BY rank, rowid LIMIT 6",
            (_match_expression(query),),
        )
        sources = [
            RetrievedChunk(
                str(j),
                filename,
                "EmbAId Agent",
                "https://github.com/ShiYu0318/EmbAId-Agent/blob/main/" + filename,
                chunks[j - 1],
                1.0,
            )
            for (j,) in rows
        ]
        citations = build_citations(sources)
        baseline = render_context(sources)
        compact = render_context(sources, compress=True)
        assert expand(compact) == baseline
        assert build_citations(sources) == citations
        duplicates += compact.count("same_text_as=")
        overlaps += sum(
            max(
                (
                    n
                    for n in range(20, min(len(b.content), 120) + 1)
                    if a.content.endswith(b.content[:n])
                ),
                default=0,
            )
            for a in sources
            for b in sources
            if int(a.chunk_id) + 1 == int(b.chunk_id)
        )
        for i, rendered in enumerate((baseline, compact)):
            totals[i] += len(enc.encode_ordinary(rendered))
            hits[i] += int(label in rendered)
    db.close()
    print(filename, totals, hits, duplicates, overlaps)
