# BEIR retrieval comparison

The local hybrid retriever scores above the original BM25 baseline and below the published E5-base results on both test sets. The local comparison with dense retrieval alone is inconclusive.

| System | SciFact nDCG@10 | NFCorpus nDCG@10 |
| --- | ---: | ---: |
| BM25, [Thakur et al., Table 2](https://arxiv.org/pdf/2104.08663#page=7) | 0.665 | 0.325 |
| BM25 + cross-encoder, [Thakur et al., Table 2](https://arxiv.org/pdf/2104.08663#page=7) | 0.688 | 0.350 |
| E5-base, supervised fine-tuning, [Wang et al., Table 2](https://arxiv.org/pdf/2212.03533#page=6) | 0.731 | 0.366 |
| EmbAId local FAISS dense | 0.70283 | 0.34652 |
| EmbAId local FAISS + SQLite lexical, RRF with k = 60 | **0.71257** | **0.35209** |

All figures use the 0–1 scale. Wang et al. report percentages, divided here by 100. The first three rows come from the papers. Training data, indexing, tokenization and candidate budgets can differ. The small gap of 0.00209 over BM25 + cross-encoder on NFCorpus is descriptive only. Published means alone do not allow paired significance testing.

## Verification

The downloaded archives matched the [BEIR dataset checksums and test sizes](https://github.com/beir-cellar/beir#beir-available-datasets).

| Dataset | Test queries | Documents | Archive MD5 |
| --- | ---: | ---: | --- |
| SciFact | 300 | 5,183 | `5f7d1de60b170fc8027bb7898e2efca1` |
| NFCorpus | 323 | 3,633 | `a89dba18a62ef92f7d323ec890a0d38d` |

[embed.py](embed.py) uses the entire corpus, one entry per document with title, and the positive grades in `qrels/test.tsv`. The local Ollama model was `nomic-embed-text:latest` with digest `0a109f422b47e3a30ba2b10eca18548e944e8a23073ee3f3e947efcf3c45e59f`. [evaluate.py](evaluate.py) combines up to 30 hits from each retriever without reranking. It averages per-query nDCG@10 with linear relevance gains, preserving NFCorpus grades. In a separate rerun using cached vectors, every query across all five rankings matched `pytrec_eval` (`pytrec-eval-terrier`, `ndcg_cut.10`) within 1e-9 using negative zero-based rank as the score to preserve order.

With 10,000 paired query bootstrap samples (seed 42), the 95% percentile intervals for hybrid minus dense were **[−0.01249, +0.03289]** on SciFact and **[−0.00637, +0.01776]** on NFCorpus. Both include zero. Keep the default fusion constant pending independent validation. Selecting a different constant from these test results would bias future comparisons.

These two English datasets measure document ranking. They do not establish generation quality, citation accuracy, performance on Chinese university sites, or a state-of-the-art result.
