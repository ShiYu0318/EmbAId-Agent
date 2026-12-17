# Selecting a crawler for EmbAId

For targeted extraction we chose [Scrapling](https://github.com/D4Vinci/Scrapling).
It had the shortest cold batches among the three packages in both modes and
recovered all labelled evidence. [Crawlee](https://github.com/apify/crawlee)
also passed the fixtures, using less browser memory. [Crawl4AI](https://github.com/unclecode/crawl4ai)
produced Markdown including navigation and rejected both tiny synthetic pages as
minimal text. All three preserved 28/28 labelled spans across 12 campus pages.
These are local workload measurements. They cannot establish a universal winner.

| Adapter | Static seconds / peak MiB | Browser seconds / peak MiB | Static links | Browser links | Hydrated text |
|---|---:|---:|---:|---:|---|
| Scrapling 0.5.4 | 0.147 / 55 | 1.626 / 1030 | 3/3 | 4/4 | yes |
| Crawlee 3.18.3 | 1.525 / 184 | 4.005 / 914 | 3/3 | 4/4 | yes |
| Crawl4AI 0.9.6 | 0.742 / 144 | 2.534 / 1068 | 0/3 | 0/4 | no |
| EmbAId HTTPX + lxml replay | 0.253 / 56 | — | 3/3 | — | — |

Medians of three serial fresh-process batches on Apple Silicon, including imports,
one session per batch, against loopback. See [21 observations](results.jsonl).
Static batches include 12 sanitized NCU snapshots and one link fixture.
Browser batches add one local page that requests JSON after 120 ms. Only the
fixtures retain hrefs. Labels measure whitespace-insensitive substring recall,
not completeness, precision, or generated-answer quality. Output formats differ
and short batches heavily weight startup. RSS sums processes every ~25 ms,
potentially double-counting shared pages and missing inaccessible samples.
The benchmark does not test distributed crawling, real network throughput, or
browser equivalence across engines.

## Production decision

Keep the guarded HTTP client and Playwright proxy. No third-party transport
is allowed to fetch operator URLs. Install the optional selector in the API
and worker environments with `uv sync --extra scrapling`. Configure exact
lowercase hostnames in the environment, for example

```dotenv
CRAWL_CONTENT_SELECTORS='{"www.cc.ncu.edu.tw":".breadcrumb .active, .mpgdetail"}'
```

Rules operate on the cleaned DOM after link discovery. A missing or empty match
uses normal extraction. Missing dependencies or invalid rules fail configuration.
Do not enable a rule globally based on isolated examples. In the integration
replay the 12 pages took 15.71 ms with default lxml. Applying only .mpgdetail
on three hosts lost the 學生專區 label. Adding the active breadcrumb for the
computing center restored it. This tuned case took 17.44 ms with 8,239 non-space
characters versus 8,405 by default. The two rules were tested on the same pages
used to design them. There is no evidence for a default speed improvement.

## Reproduce

Prepare the cache and replay folder using [the NCU instructions](../ncu_eval/README.md).
Run on a machine with Chrome, Node 22 and Python 3.13. Use isolated packages
because the comparison libraries include full browser and model stacks.
Use only the generated, trusted local replay folder.

```sh
cd tools/crawler_comparison
bench=$(mktemp -d)
uv venv --python 3.13 "$bench/venv"
uv pip install --python "$bench/venv/bin/python" 'scrapling[fetchers]==0.5.4' crawl4ai==0.9.6 psutil==7.2.2
npm install --prefix "$bench" crawlee@3.18.3 playwright@1.66.0
NODE_PATH="$bench/node_modules" "$bench/venv/bin/python" compare.py "$data/replay" 3
cd ../../apps/api
uv sync --frozen --extra scrapling
PYTHONPATH=. .venv/bin/python ../../tools/crawler_comparison/integration.py "$data/replay"
```

## Structure-aware local ingestion

Install the Scrapling extra in the API and worker, set
`CRAWL_STRUCTURED_CONTENT=true`, and reindex website sources. The crawler
selects from its cleaned DOM with Scrapling and generates Markdown with ATX
headings for the auto chunker. Link labels remain in the content while link
destinations stay in the crawl frontier. Headings, lists and table rows flow to
the normal indexing path.

Re-run the integration measurement above to include the structured mode. To
compare answers, build both corpora from the same private HTML cache and run
the same model, reranker and thresholds on both. From `apps/api`:

```sh
cache=/absolute/path/to/.html-cache
output=$(mktemp -d)
for structured in false true; do
  CRAWL_STRUCTURED_CONTENT="$structured" PYTHONPATH=. .venv/bin/python \
    ../../tools/ncu_eval/build.py "$output/$structured" \
    --cache "$cache" --audit --remove-repeated-menus
  PYTHONPATH=. .venv/bin/python ../../tools/ncu_eval/pipeline.py \
    "$output/$structured" --model qwen3.5:4b --strategy auto \
    --rerank --negatives --threshold .1 --top-k 3 --min-score .3 --compress \
    > "$output/$structured.jsonl"
  .venv/bin/python ../../tools/ncu_eval/grade.py \
    --negatives "$output/$structured.jsonl" > "$output/$structured-grade.json"
done
```

### NCU replay results

The same 16 cached pages and per-origin repeated-menu filtering were used in
both runs. All labeled evidence remained on its designated page. Structured
output emitted 16 heading lines, 93 list markers and 57 table lines
(including Markdown separators).

| Metric | Plain text | Structured Markdown |
|---|---:|---:|
| Answerable prompts with top-ranked source match | 23/24 | 24/24 |
| Complete fact match with designated URL | 15/24 | 16/24 |
| Automatically detected abstentions on negative controls | 11/12 | 12/12 |
| Median end-to-end query latency, including gate refusals | 2.962 s | 2.193 s |

These are single runs on one small bilingual fixture. The timing includes
generation and varies with model warm-up, answer length and machine load.
The 12-page extraction replay preserved all 28 labeled spans in both
modes. Its timing varied across runs, so a crawl speed improvement is
unproven. Full fact matches use source-derived patterns and verify returned
URLs. They do not establish entailment for every claim.
