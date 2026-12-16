# HyDE on NCU website retrieval

**Keep the existing hybrid path.** In this trial, one hypothetical passage cost about 805 ms to generate at the median and did not improve overall retrieval. The English subset gained 0.023 nDCG@10 but still placed the target first for only 6 of 12 questions. The Chinese subset dropped from 11 to 9 first-place hits.

| Method | nDCG@10 | Chinese | English | Recall@5 | MRR@10 | Hits@1 | p50 / p95 ms |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Hybrid | 0.8422 | 0.9692 | 0.7151 | 0.9167 | 0.8046 | 17/24 | 10.8 / 12.8 |
| Hybrid with HyDE | 0.8147 | 0.8910 | 0.7384 | 0.9167 | 0.7549 | 15/24 | 816.4 / 1400.7 |

Chinese and English columns report nDCG@10. The paired difference was −0.0274 overall. Its 95% percentile interval [−0.0774, +0.0242] includes zero, so a quality regression remains uncertain. We resampled 12 topics with replacement 10,000 times (seed 42), keeping the Chinese and English questions together. The corpus has 16 pages with one designated positive per question. For example, the English transport question moved from rank 2 to 1 while the Chinese master's admission question fell from 1 to 4.

## Method

This variant of [Gao et al.'s HyDE](https://aclanthology.org/2023.acl-long.99/) uses one local Llama 3.2 3B passage per question (temperature 0, seed 42, 96-token cap). Only the dense query changes. Nomic embeds the passage with its document prefix in place of the original question with its query prefix. Both methods search the same temporary FAISS index and run SQLite lexical search with the original question. Each retrieves up to 30 candidates per branch and applies reciprocal rank fusion with k = 60. Generated passages are discarded and never used as evidence.

Timings cover local calls for generation when applicable, embedding, search and fusion on an Apple M5 running Ollama 0.40.22. They exclude initialization, indexing, model warm-up and downstream answer generation. Each question runs once per method with alternating order. The small sample limits tail latency estimates. [results.json](results.json) records model digests, fixture hashes and per-query scores. Changing the source pages, model versions or local load may change the results.

## Reproduce

Start a local Ollama server with `llama3.2:3b` and `nomic-embed-text:latest` installed. Follow the [NCU fixture instructions](../ncu_eval/README.md) through the build step. In the same shell from `apps/api`, run

```sh
PYTHONPATH=.:../../tools/retrieval_eval .venv/bin/python ../../tools/hyde_eval/run.py "$data" > /tmp/hyde-results.json
```

This experiment issues only loopback calls and needs no cloud credentials. The separate fixture builder downloads public pages when its cache is empty.
