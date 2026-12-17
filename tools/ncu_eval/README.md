# NCU bilingual retrieval fixture

From the repository root, with the history of the crawler changes checked out:

```sh
cd apps/api
uv sync --frozen --extra dev
data=$(mktemp -d)
PYTHONPATH=. .venv/bin/python ../../tools/ncu_eval/build.py "$data"
echo "$data"
.venv/bin/python ../../tools/crawler_comparison/fixtures.py "$data/.html-cache" "$data/replay"
```

Use a private local directory. Do not publish the site snapshots or generated
corpus. Use a new directory to refresh, or re-run with the same cache to
replay the original responses. The builder checks robots.txt for each origin,
refuses redirects and unknown policies, respects crawl delays with a minimum
one-second pause, and uses the API's public-address checks and size cap.

The BEIR directory contains 16 Chinese documents from the university, admissions,
computing center and EMBA sites. There are 12 manually selected source pages
with Traditional Chinese and English questions, plus four distractors.
The file `sites.json` maps document IDs to URLs. In `questions.json` the
evidence terms must all occur together in exactly the designated page after
whitespace removal. Recheck the questions whenever a site changes. SHA-256
digests of extracted text are included in corpus metadata.

There is one positive judgment per question. This is a small developer
fixture to check cross-language retrieval and confusable campus topics.
The two questions on each topic are related, so treating all 24 as
independent samples understates uncertainty. Recall at 30 is trivial for
this corpus. Prefer rank-sensitive metrics and inspect failures by language.
The labels cover evidence retrieval only. Campus policies may change.

The optional replay generator reads only the local cache. It strips external
assets, scripts and link destinations from the 12 positive pages. Two extra
synthetic pages cover base-relative discovery with duplicate anchors and
delayed same-origin JavaScript hydration. The latter sets `#ready` after
loading the local schedule. Keep replay traffic on loopback.

## Replay after PR 218

The merged extractor removes CMS navigation inside main and retains footer contact details.
Using the original 16 downloaded pages, the strict evidence check detects changes on
ncu-teaching and cc-student. The former lost the institute names, while the latter
retained the services but lost the section label. To replay all 24 questions with
the original source-page labels, run build.py with --audit. Inspect evidence-drift.json
before interpreting results. This mode measures retrieval of the designated URL even
when extraction discarded part of the answer. With all 24 questions, FAISS RRF60
scored 0.76711 nDCG@10 after the merge versus 0.84215 before it. The 56-second video
records the earlier dataset and model.
