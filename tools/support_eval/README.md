# Checking cited sentences against their source

An answer can cite the right page and still get a figure wrong. This measures which cheap check
notices, using nine topics of the [campus corpus](../ncu_eval/README.md). `statements.json` holds
one correct statement per topic in Traditional Chinese and English (18), written in our own words,
and 14 copies with one figure changed.

| Check | Correct statements flagged | Changed figures caught |
| --- | ---: | ---: |
| Figures missing from the cited passage (`src/rag/figures.py`) | 0 / 18 | 12 / 14 |

The two misses state a wrong year that happens to occur elsewhere in the same passage.

Embedding similarity, which OpenNotebookLM uses for this, was measured first and not adopted. The
table gives the chance that a correct statement scores higher than the alternative against the
same passage; 0.5 is a coin flip.

| Embedding model | than its changed copy | than the closest passage of another page |
| --- | ---: | ---: |
| nomic-embed-text v1.5 | 0.49 | 0.44 |
| multilingual-e5-small | 0.50 | 0.59 |
| paraphrase-multilingual-MiniLM-L12-v2 | 0.50 | 0.34 |
| bge-m3 (quantized) | 0.48 | 0.77 |

Our passages are up to 800 characters, so one changed figure hardly moves their similarity, and
half of the statements are English about Chinese pages. The three multilingual models ran through
ONNX with a separate script; `run.py` repeats the nomic row with any provider the API supports.

This is a small developer fixture with one author. The check finds figures only: it says nothing
about a wrong name, a missing condition or a reversed meaning. That is why it is a hint for owners
in the dashboard and never shown to visitors as a verdict.

```sh
cd apps/api
PYTHONPATH=. .venv/bin/python ../../tools/support_eval/run.py "$data" nomic-embed-text
```

`$data` is the directory written by `tools/ncu_eval/build.py`.
