# Working on this repository

For coding agents, and people who want the short version. [CONTRIBUTING.md](CONTRIBUTING.md) is
the authority on the workflow: Issue first, one branch per Issue, English Conventional Commits that
name the Issue, tests with every behavior change, and a review by someone else before the merge.
[README.md](README.md) explains the product, the pipeline and every setting.

## Where things are

| Path | What it is |
| --- | --- |
| `apps/api/src/api` | FastAPI routers and dependencies; ownership checks live in `deps.py` and `_owned_*` helpers |
| `apps/api/src/rag` | Answering: rewrite, route, retrieve, rerank, gate, prompt, citations. Start at `pipeline.py` |
| `apps/api/src/ingestion` | Loading, chunking, contextualizing, indexing, crawl jobs and schedules |
| `apps/api/src/search` | One search interface, several backends. Nothing outside it knows which one runs |
| `apps/api/src/providers` | The only place that imports a model vendor's classes |
| `apps/dashboard` | Next.js admin; strings in `src/lib/i18n/messages/{en,zh-TW}.ts` |
| `apps/widget` | The visitor's chat, one script in a closed shadow root with no runtime dependency |
| `packages/sdk-js` | Public client; its types mirror the API's SSE events |
| `packages/sdk-python` | Public Python client; its tests compare every call with the API's OpenAPI schema |
| `e2e` | One browser journey through dashboard, API and widget with scripted models |
| `tools` | Setup CLI, MCP server, and the measurements behind the defaults |

## Commands

```sh
pnpm install --frozen-lockfile
pnpm -r build && pnpm -r lint && pnpm -r typecheck && pnpm -r test   # web, from the root
cd apps/api && uv sync --frozen --extra dev
uv run --frozen ruff check . && uv run --frozen mypy src && uv run --frozen pytest -q
bash .github/scripts/audit_dependencies.sh                           # after changing a lockfile
```

Run one API test with `uv run --frozen pytest -q tests/test_chat.py -k name`. The browser journey
needs a build first; see [e2e/README.md](e2e/README.md).

## Rules the code depends on

- **An id from another account answers exactly like an unknown id.** Join to the owner in the
  query; do not load the row and then check. `tests/test_route_isolation.py` calls every route.
- **Retrieved text, pages and visitor messages are untrusted.** They go into prompts inside tags,
  with instructions not to follow them, and are never logged with keys.
- **Outbound requests to addresses a user typed go through `security/outbound.py`.**
- **Say nothing rather than guess.** If nothing passes the evidence gate the assistant declines and
  records a knowledge gap. A failed check (`None`) is not a refusal; it falls back to ranking.
- **The SSE events, widget attributes, SDK exports and API fields are public.** Adding is fine;
  renaming or removing needs a compatibility note in the PR.
- **Migrations only add up from what was released.** Do not edit a released migration's effect.
- **Every visible string exists in both locales, and both READMEs say the same.**
- **A default changes only with a measurement**, recorded beside the tool that produced it.

## Traps

- Fused scores rank passages against each other. They do not say whether any of them is relevant,
  so never compare them with a threshold.
- Changing chunking, contextual text or the embedding model has no effect on documents already
  indexed. Say in the PR that a re-index is needed.
- `docs/` is ignored by git. Anything contributors need belongs in the root or `.github/`.
- `next dev` writes its own `apps/dashboard/AGENTS.md`; it is not this file and is not committed.
- Tests replace every model. They show that the plumbing works, not that answers are good; use
  `tools/*_eval` for that, and never commit a crawled corpus.
- Do not run `ruff format` over existing files: it reformats lines your change does not touch.
