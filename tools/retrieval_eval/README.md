# Retrieval ablations

We used the complete BEIR test qrels and corpus for each public collection.
Each record is one retrieval unit with its title prepended. We used local Ollama
nomic-embed-text (digest 0a109f422b47), application query/document prefixes,
30 hits per channel, and the real adapters. No reranking, trust weighting,
chunking, or generation is included. Timings exclude embedding and database
model loading. See [published comparisons](COMPARISON.md).

| Dataset | Documents / queries | Dense nDCG@10 | Lexical | RRF60 | RRF10 | RRF1 |
|---|---:|---:|---:|---:|---:|---:|
| [SciFact](scifact.jsonl) | 5183 / 300 | .70283 | .66832 | .71257 | .71704 | .72249 |
| [NFCorpus](nfcorpus.jsonl) | 3633 / 323 | .34652 | .30718 | .35209 | .35485 | .35207 |
| [NCU](ncu.jsonl) | 16 / 24 | .75882 | .67072 | .84215 | .83669 | .80752 |

These are SQLite FTS5 + FAISS results. Gains from lowering RRF k fail to
generalize to the small bilingual set. Keep k=60. Repeated bootstrap draws
use seed 42 and 10,000 paired samples. The hybrid vs dense nDCG@10 interval
includes zero for all three. Recall@30 on NCU is trivial at this corpus size.
We use linear graded gains for nDCG and any positive judgment for recall/MRR.

| Backend | SciFact p50 ms / RRF60 | NFCorpus p50 ms / RRF60 |
|---|---:|---:|
| SQLite FTS5 + FAISS | 8.44 / .71257 | 1.87 / .35209 |
| sqlite-vec + FTS5 | 20.23 / .71257 | 7.15 / .35262 |
| Qdrant in-process | 107.12 / .71662 | 63.83 / .35132 |

Keep FAISS as default. Choose SEARCH_BACKEND=sqlite_vec for atomic local
lexical/vector writes in one search-vec.sqlite file under FAISS_INDEX_DIR.
Install the sqlite-vec extra on API and worker with loadable extension support.
It scans the project's vectors for cosine similarity. Reindex after switching.
Qdrant uses a different sparse scoring function. The Python in-memory emulator
does not predict dedicated Qdrant server performance. A separate PostgreSQL 16.2 / pgvector 0.6.2 run used the same cached embeddings. Timings are illustrative single runs on Apple Silicon.

An isolated refresh of 1,000 out of 10,000 synthetic 128-dimensional chunks
took 1.045 s on 2019ffa and 0.019 s on ea9c083. Median vector-only latency
over 300 queries moved from 0.432 ms to 0.195 ms. End-to-end SciFact hybrid
p50 moved from 7.39 to 8.44 ms, so a general latency benefit is unproven.

## Best rank against RRF

Some systems order fused hits by their best rank in either channel and use the RRF sum only to
break ties, so that an exact keyword match is not pushed down by passages that are average in both.
`best_rank` in evaluate.py measures that on the same sets.

| Dataset | Dense nDCG@10 | RRF60 | Best rank | Best rank − RRF60, 95% interval |
|---|---:|---:|---:|---:|
| SciFact | .70104 | .70946 | .71476 | −.0101 to +.0198 |
| NFCorpus | .34502 | .34822 | .34376 | −.0124 to +.0035 |
| NCU | .67466 | .82058 | .74925 | −.1499 to −.0055 |

Keep RRF60: best rank shows no difference on the public sets and is worse on the small bilingual
one. This run (2026-12-23) used the FAISS backend and nomic-embed-text v1.5 quantized to Q8_0 in
llama.cpp, so its scores differ from the table at the top. Compare within a table only.

## Reproduce

Use [BEIR](https://github.com/beir-cellar/beir) archives and a local Ollama
instance with nomic-embed-text installed. Cache and dataset are private local
directories. Run from apps/api. For NCU use [these instructions](../ncu_eval/README.md)
and pass the generated directory as the first argument to evaluate.py.

```sh
uv sync --frozen --extra qdrant --extra sqlite-vec
work=$(mktemp -d)
for set in scifact nfcorpus; do
  curl -fsSL "https://public.ukp.informatik.tu-darmstadt.de/thakur/BEIR/datasets/$set.zip" -o "$work/$set.zip"
  unzip -q "$work/$set.zip" -d "$work"
  PYTHONPATH=. .venv/bin/python ../../tools/retrieval_eval/evaluate.py "$work/$set" "$work/cache" faiss sqlite_vec qdrant
done
PYTHONPATH=. .venv/bin/python ../../tools/retrieval_eval/refresh.py
```

PostgreSQL scifact hybrid nDCG@10 was 0.67641 with p50 28.09 ms. [Measurements](postgres-scifact.jsonl).

PostgreSQL nfcorpus hybrid nDCG@10 was 0.33604 with p50 14.44 ms. [Measurements](postgres-nfcorpus.jsonl).
