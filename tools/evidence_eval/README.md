# Evidence gate without a reranker

A reranker scores how relevant a passage is, and the confidence threshold applies to that score.
Most small installations run without one. This compares what is left to decide whether the
passages can answer a question.

The questions come from the [campus set](../ncu_eval/README.md): 24 answerable ones, 12 about campus
facts that the pages do not contain, and 16 unrelated ones. Half are in Chinese, half in English;
the documents are Chinese. Retrieval is the real hybrid search with `nomic-embed-text`, six passages
per question.

## Chat model check (adopted)

Qwen3.5 4B (Q4, temperature 0, no reasoning) through llama.cpp, one run on 2026-12-23:

| Questions | Fused score ≥ 0.35 | Model says yes |
| --- | ---: | ---: |
| Answerable, evidence among the six passages | 20 of 20 | 19 of 20 |
| Answerable, evidence not retrieved | 4 of 4 | 0 of 4 |
| Same campus, answer not in the documents | 12 of 12 | 0 of 12 |
| Unrelated | 16 of 16 | 0 of 16 |

The first row should pass and the other three should not. The fused score passes everything,
because it only ranks passages against each other. The model wrongly refused one question. It asked
which admissions page lists two programmes.

The four questions without evidence are English ones whose Chinese page was not retrieved. Refusing
them is right, but the answer exists: that is a retrieval limit, not something a gate can fix.

## Cosine similarity (rejected)

The chance that an answerable question has a higher top similarity than one that is not (0.5 is a
coin flip):

| Embedding model | Unrelated | Same campus, not in the documents |
| --- | ---: | ---: |
| `nomic-embed-text` | 0.67 | 0.46 |
| `multilingual-e5-small` | 0.74 | 0.55–0.69* |
| `paraphrase-multilingual-MiniLM-L12-v2` | 0.997 | 0.55–0.69* |
| `bge-m3` | 0.987 | 0.55–0.69* |

\* Range over the three models; none was better than 0.69. These numbers come from a separate script
over the same questions with ONNX versions of the models. `run.py` reports the same measure for the
embedding model it is given.

Even the models that separate unrelated questions need a different threshold each, and none
recognizes a missing fact about a familiar topic.

## Cost and limits

- One more prompt with the six passages per question. On the two CPU cores used here it took a
  median of 46 s (English) to 80 s (Chinese), and the API gives up after 60 s and uses the fused
  order. A machine that slow should set `EVIDENCE_CHECK_ENABLED=false` or install a reranker.
- 52 questions about one site, one chat model, one run. Smaller models were not completed; a partial
  run with a 2B model refused many answerable questions. Measure your own before relying on it.

## Reproduce

Build the campus data first, then run from `apps/api`. Do not publish the generated corpus.

```sh
PYTHONPATH=. .venv/bin/python ../../tools/evidence_eval/run.py "$data" --chat-model qwen3.5:4b
```

Leave out `--chat-model` to measure the scores only. `--chat-provider`, `--chat-url` and
`--embedding-url` accept any OpenAI-compatible server.
