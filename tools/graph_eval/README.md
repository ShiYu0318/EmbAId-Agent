# Graph reranking on two-source campus questions

**Keep this experimental.** Sharing lexical and host information recovered both required documents in the first three ranks for one more English question. It also lost two net successes at five. A host-only graph gave the best average nDCG@10, but a single additional success at five is weak evidence on this small fixture.

| Ranking | Both@2 | Both@3 | Both@5 | nDCG@10 |
| --- | ---: | ---: | ---: | ---: |
| Hybrid RRF 60 | 6/24 | 11/24 | 15/24 | 0.7878 |
| Hybrid + host graph | 6/24 | 11/24 | 16/24 | 0.8105 |
| Hybrid + host and term graph | 7/24 | 12/24 | 13/24 | 0.7982 |

Both@k requires both labeled pages in the top k. The primary Both@3 gain came entirely from the English visitor lab question. The 95% paired bootstrap interval for the host and term graph minus hybrid was [0, +0.125], resampling 12 bilingual topics 10,000 times with seed 42. At five, the graph helped two questions and hurt four, including the comparison between the help desk and discussion room locations. See the [per-query scores and breakdowns](results.json). The two runs produced identical ranking metrics. Median search and fusion took 1.31 ms, with another 0.055 ms for host and term diffusion on an Apple M5. This excludes model calls, indexing, graph construction and warm-up effects outside the median. The dense transition matrix incurs quadratic storage and these times apply to only 16 pages.

## Design and limits

[The labels](questions.json) contain eight bridge topics and four comparisons, each asked in Traditional Chinese and English. The bridge questions identify an organization or program from one page and request a related fact from another. Some wording may permit shortcuts. Comparisons require facts from two pages. Each evidence list must occur together on exactly its designated page after whitespace removal. The script stops on evidence drift. These manually selected labels are developer checks for evidence retrieval. They do not test whether a model reasons correctly or answers the questions.

We construct the graph before loading the questions. Each node represents an entire page. Hostnames link pages from one site. Shared four-character Chinese spans and uppercase acronyms provide additional connections, including names, abbreviations and boilerplate. We ignore features occurring on more than one third of pages. Edge weights are a shared host indicator plus log(1 + sum of shared term IDFs). This produced 24 undirected host edges and 45 edges using both sources.

The baseline uses local Nomic embeddings, SQLite FTS5 and FAISS with up to 30 hits per channel. We seed a random walk with the first three hybrid hits weighted by reciprocal rank, normalize outgoing edges and restart with probability 0.5 for 20 iterations. Equal probabilities retain the original order. All pages already fit in the retrieval budget, so this experiment measures reranking. It does not evaluate recall from expanding a truncated candidate pool. This lightweight graph has no entity resolution, LLM-extracted relations, community summaries or global synthesis. It cannot establish the effectiveness of full GraphRAG.

## Reproduction

Follow the [NCU fixture instructions](../ncu_eval/README.md) to obtain a private corpus directory. Reuse the existing directory to avoid fetching pages again. With Ollama serving `nomic-embed-text:latest` locally, run from `apps/api` in the same shell.

```sh
PYTHONPATH=.:../../tools/retrieval_eval .venv/bin/python ../../tools/graph_eval/run.py "$data" "$data/.vectors" > /tmp/graph-results.json
```

The runner hashes the corpus and reports the model digest. It accesses only the local embedding endpoint, with disk caching by model digest and input batch. No chat model is invoked.
