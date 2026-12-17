# Section-aware chunking evaluation

The default `CHUNK_STRATEGY=auto` uses section-aware splitting for documents with
recognized Markdown headings and recursive splitting for plain text. To switch
strategies on an existing index, set the strategy in the API and worker environments,
restart both and force re-ingestion of existing documents.
The content hash still describes the source text, so an unchanged crawl may skip re-indexing.
Inspect the resulting chunks and budget for additional embedding inputs and contextual model calls.

The adaptive option recognizes Markdown ATX headings outside backtick and tilde fences.
It packs adjacent short sections and repeats the immediate heading on long-section fragments
when it costs at most 20% of the character budget and leaves room for overlap. The repeated
heading is visible in stored passages. Text without recognized structure still uses recursive
splitting. Adaptive mode keeps short tails such as a final numeric answer even in plain text.
It does not infer visual structure from PDFs, parse all CommonMark syntax, or guarantee intact
code blocks. Compare [Unstructured's by-title approach](https://docs.unstructured.io/open-source/core-functionality/chunking)
for an alternative operating on parsed document elements.

## Reproduce

From the repo root on macOS or Linux, run

```sh
cd apps/api
uv sync --frozen --extra dev
PYTHONPATH=. .venv/bin/python ../../tools/chunk_eval/run.py
.venv/bin/pytest -q tests/test_chunking.py tests/test_documents.py
```

This is a lexical ablation on the READMEs at commit `2019ffa`. Each language has its
own index and ten hand-written queries. Another 20 synthetic questions require matching an
individual department with its unique form identifier in a repeated policy template.
The SQLite FTS5 test uses the API tokenizer and OR query builder, BM25 ranking and row
order to resolve ties. A hit requires the target string anywhere in the retrieved text.
MRR@5 averages the reciprocal of the first matching rank, zero outside the first five.
These proxy labels may reward incidental mentions. No vectors, contextual model, reranker
or generator participate. Median splitting time covers 50 runs after one warm-up on a local
Mac, excluding indexing. Times vary and README edits change the fixture.

| Input | Strategy | Chunks | Characters | Median ms | Hits@1 | Hits@5 | MRR@5 |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| README EN | recursive | 143 | 80,758 | 0.387 | 8 | 10 | 0.900 |
| README EN | adaptive | 156 | 81,952 | 0.882 | 8 | 10 | 0.900 |
| README zh-TW | recursive | 70 | 40,468 | 0.196 | 9 | 10 | 0.950 |
| README zh-TW | adaptive | 79 | 39,922 | 0.439 | 9 | 10 | 0.950 |
| Synthetic | recursive | 60 | 29,920 | — | 1 | 5 | 0.114 |
| Synthetic | adaptive | 60 | 30,520 | — | 20 | 20 | 1.000 |

The synthetic case isolates a failure mode. When the heading falls outside the passage,
all form entries tie and document order determines which one wins. Repeating the heading
fixes that case. Both README rankings remained identical while adaptive generated 22 more
chunks in total. This evidence supports an option for structured manuals, with no claim of
a general gain in answer quality.
