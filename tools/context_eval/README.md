# Reversible context compression

Set `CONTEXT_COMPRESSION_ENABLED=true` on the API and restart to try this option.
It changes prompt serialization only. The default remains off. No re-indexing is needed.
A later passage may refer to the first passage with matching document ID, title, URL and
freshness via `same_document_as`. A fully identical sanitized passage from that same
document may also use `same_text_as`. References point to the original occurrence.
Every block retains its source number, position and stale marker. The separate citation
payload, including snippet text, is unchanged. Partial overlaps remain verbatim because
retrieved passages have no ordinal and similar wording may contain different exceptions.

## Reproduce

From the repository root on macOS or Linux, run

```sh
cd apps/api
uv sync --frozen --extra dev
PYTHONPATH=.:../.. .venv/bin/python ../../tools/context_eval/run.py
.venv/bin/pytest -q tests/test_context_compression.py tests/test_chat.py
```

The first invocation of tiktoken can download its public tokenizer data. The experiment
uses the [chunk evaluation](../chunk_eval/README.md) queries on the READMEs at `2019ffa`,
recursive splitting, top six SQLite FTS5 results per query and GitHub document URLs.
The script counts reference blocks only with o200k_base and independently expands the
references to verify byte-equivalent rendered evidence. It also checks the citations.
Each query searches only one language's README, so shared metadata is common.

| Input | Original tokens | Compact tokens | Target string present before / after | Adjacent overlap characters |
| --- | ---: | ---: | ---: | ---: |
| English | 11,565 | 10,509 | 10 / 10 | 154 |
| Traditional Chinese | 24,734 | 23,559 | 10 / 10 | 679 |

The measured reduction was 6.15% across the two sets, entirely from metadata. No full
passage repeated in these results. The overlap column totals the longest exact suffix
and prefix match of 20–120 characters per adjacent chunk pair retrieved together, summed
over queries. These characters were left intact. All 20 prompts passed reconstruction.
This verifies evidence preservation only. Model behavior with references, especially
on small local models, still needs evaluation before any default change. Savings depend
on URL length, tokenizer and how many passages share a document.
