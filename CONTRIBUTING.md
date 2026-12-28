# Contributing to EmbAId Agent

**English** · [繁體中文](CONTRIBUTING.zh-TW.md)

EmbAId Agent is an open-source, self-hostable website assistant. Read the
[README](README.md) for the product and architecture, then use this guide for the development
workflow. Internal collaborators can branch in this repository; external contributors should fork it.

## Your first contribution

1. Read an existing Issue, or open one describing the problem and the intended outcome; see
   [Issues first](#issues-first). Agree on
   API, data-model, provider, or retrieval changes before implementing them.
2. Claim a focused task in the Issue. Name the affected module and coordinate with anyone editing
   the same interfaces. A small end-to-end change is easier to review than a broad cleanup.
3. Follow [Getting started](README.md#getting-started), then run the checks below. You do not need
   a paid model account to run the unit tests.
4. Open a Draft PR early, link the Issue, and request a reviewer from the affected area.
5. Address review feedback and make the PR ready once its checks and explanation are complete.

## Repository map

| Area | Location | Main responsibility |
| --- | --- | --- |
| API | `apps/api` | Authentication, projects, ingestion, retrieval, providers and persistence |
| Dashboard | `apps/dashboard` | Administration, knowledge management, configuration and traces |
| Widget | `apps/widget` | Embeddable visitor interface and streaming client |
| SDK | `packages/sdk-js` | Public JavaScript and TypeScript client |
| Python SDK | `packages/sdk-python` | Public Python client |
| Landing | `apps/landing` | Product website and demo entry point |
| Browser journey | `e2e` | One end-to-end path through the dashboard, API and widget |
| Operations | `docker`, `.github/workflows` | Deployment images, service configuration and CI |

[AGENTS.md](AGENTS.md) is a one-page summary of the layout, the commands and the rules the code
depends on, written for coding agents and useful to anyone new. Update it when one of them changes.

Public guidance belongs at the repository root or in `.github/`. The local `docs/` folder is
ignored and is not delivered to someone who clones the repository. Keep private notes, recordings,
experiments and credentials out of tracked files.

## Development environment

Use Python 3.13, Node.js 20 or newer, and the pnpm version pinned in `package.json`.
`.nvmrc` selects the Node version used in CI. Install from the committed lockfiles:

```sh
nvm install
nvm use
corepack enable
pnpm install --frozen-lockfile
cd apps/api
uv sync --frozen --extra dev
```

Model setup and the local services are described in the README. Build the widget before testing
the API's `/widget.js` endpoint. Keep `.env` files local; update `.env.example` when introducing
configuration, without including working keys or personal endpoints.

## Issues first

Every piece of work starts as an Issue, however small: a bug, a feature, a refactor, a security
fix, a documentation correction. Open the Issue before writing the change, and give it one bounded
outcome that can be checked. When a review turns up several problems, open one Issue per problem
instead of one Issue for the whole review. Split an Issue that grows a second outcome.

Commits follow the Issues. Each commit addresses one Issue and names it in the subject, so the
history can be read Issue by Issue:

```text
fix: block internal addresses in crawler and sitemap fetches (#3)
feat: expose widget theme and position in the widget config api (#16)
```

An Issue may take more than one commit, for example an API change followed by the dashboard change
that uses it. Do not fold unrelated Issues into one commit; if two changes cannot be separated,
name both Issues and say why in the PR.

A pull request exists to close Issues. Its description lists every Issue it resolves with a closing
keyword (`Closes #12`), one per line, so merging closes them. A PR may close several related Issues
when they belong to one theme and are easier to review together; it must not contain work that no
Issue describes. If you find something new while working, open an Issue for it first, then either
add a commit for it or leave it for a later PR. Vulnerabilities that are not yet fixed are the one
exception to public Issues: report them through [SECURITY.md](SECURITY.md) instead.

### Writing an Issue

Pick the template that fits: **Bug report** for something that behaves wrongly, **Feature or
design proposal** for new behavior or a change to a public contract, and **Task** for refactors,
documentation, tests, CI, dependencies and other chores. Search open and closed Issues first, and
comment on an existing one instead of opening a duplicate.

Write the Issue in English or Traditional Chinese, whichever lets you describe the problem most
precisely. Keep code, commands, error messages and identifiers as they are. Pull requests and
commit messages stay in English.

Title the Issue with the problem as it appears today, not the fix you have in mind, so it still
reads correctly if a different solution is chosen. Name the affected component and be specific
enough to tell it apart from similar Issues:

```text
[Bug]: Widget drops the last token when a stream frame is split
[Proposal]: Let projects choose the reranker per knowledge source
[Task]: API tests do not cover deleting a project with active ingestion jobs
```

In the body, state the current behavior and the outcome that would close the Issue, with enough
detail that someone else could pick it up. Link related Issues and PRs by number. Use synthetic or
redacted data only.

## Branches and commits

Start from an updated `main` and create one branch per Issue:

```sh
git switch main
git pull --ff-only
git switch -c feat/123-document-sync
```

Use `feat/`, `fix/`, `refactor/`, `docs/`, `test/`, `ci/`, or `chore/` with a short descriptive
suffix. Include the number of the Issue the branch starts with. Do not push directly to `main`, rewrite shared
history, or mix unrelated formatting changes into a functional PR. Rebase only a branch you own;
coordinate before rewriting a branch someone else uses.

Write commit messages in English using Conventional Commits:

```text
feat(ingestion): add source synchronization status
fix(widget): preserve partial stream frames
docs: explain local model configuration
```

Format: `type(scope): imperative description`; scope is optional. Types are `feat`, `fix`,
`refactor`, `docs`, `test`, `ci`, `build`, `perf`, `style`, `chore`, and `revert`. Useful scopes
include `api`, `auth`, `ingestion`, `rag`, `search`, `providers`, `dashboard`, `widget`, `sdk`,
`landing`, and `docker`. Use `!` and a `BREAKING CHANGE:` footer for incompatible public changes,
and explain migration steps in the PR. Preserve meaningful development commits; do not rewrite
history merely to make the implementation look different.

## Pull requests and review

Write PR titles and descriptions in English so contributors can review work across teams.
Use a concise title describing the change. The template follows the structure used by Apache Spark:
proposed changes, motivation, user impact and compatibility, testing, and generative AI disclosure.
List every Issue the PR closes with a closing keyword, explain observable behavior and migration requirements, and
report actual checks and any checks you could not run. Include screenshots for visible interface
changes and an API example when a public contract changes. Disclose generative AI assistance in
the designated section, including the tool version when known, and explain how its output was checked.

Normal changes need at least one approval from someone other than the author. Authentication,
tenant isolation, deletion, schema, or credential changes also need a reviewer familiar with that
boundary. A maintainer performs the merge after discussion is resolved and CI succeeds. Drafts
are for discussion and must not be merged. See [MAINTAINERS.md](MAINTAINERS.md) for ownership,
merge choices, and repository settings that enforce this workflow.

## Checks before review

Run web commands from the repository root:

```sh
pnpm -r build
node apps/landing/build.mjs
pnpm -r lint
pnpm -r typecheck
pnpm -r test
```

Run Python commands from `apps/api`:

```sh
uv run --frozen ruff check .
uv run --frozen mypy src
uv run --frozen pytest -q
```

The API suite isolates application settings from developer `.env` files and exported model
credentials, and uses an in-memory application database. Tests may load an explicit temporary
configuration file when configuration loading is what they exercise. Unit tests use fake model
providers; passing them does not establish live-model quality or production readiness.

PostgreSQL integration cases require `TEST_DATABASE_URL` pointing to a disposable database with
pgvector. They delete their own test records and must never point at a production database.
Optional Qdrant and Bedrock tests need their corresponding extras:

```sh
uv sync --frozen --extra dev --extra qdrant --extra bedrock
TEST_DATABASE_URL=postgresql+asyncpg://embaid:embaid@localhost:5432/embaid uv run pytest -q
```

CI provisions PostgreSQL and installs these extras. Missing extras or an unset integration URL
can skip cases locally; include that limitation in the PR results. Provider, crawler, and model
changes may also need a separate live smoke test with your own authorized services. Do not add a
paid or network-dependent test to the default suite without discussing its execution conditions.

CI also runs one [browser journey](e2e/README.md) with scripted models when the API, dashboard or
widget changes. When a lockfile or manifest changes, and every night, it checks locked production
dependencies for known vulnerabilities; run the same check with
`bash .github/scripts/audit_dependencies.sh`. Upgrade a reported package. An exception is added to
that script only when no fixed release exists, with the reason it does not affect this project.

The landing page has a standalone build script and is not part of the pnpm workspace list. Its
build command above runs from the repository root and also builds the widget bundle it embeds.

For pull requests and pushes to `main`, CI selects jobs based on the changed files. Shared build
inputs and unrecognized changes run the full suite. The `CI result` check reports whether every
selected job passed. If branch protection requires a check, use `CI result` so PRs with different
sets of jobs share one check name.

Setup CLI changes normally run on Ubuntu 24.04 with Python 3.13 and 3.14, Windows with Python 3.13,
and macOS with Python 3.14. Changes to interpreter discovery, platform adapters, or process
handling run the full Setup CLI matrix. A nightly CI run and **Actions → CI → Run workflow**
run all jobs and matrix combinations.

## Implementation standards

- Follow existing module boundaries and type conventions. Keep provider-specific work in provider
  adapters and search-specific work behind the search interface.
- Add regression coverage for behavior changes, especially permissions, streaming, ingestion
  lifecycle and retrieval decisions. Documentation-only changes do not need artificial tests.
- Preserve public API fields, SSE events, SDK exports, widget attributes and localization keys
  unless the PR explicitly documents a compatibility change.
- Describe why a non-obvious constraint exists in comments. Remove stale planning references,
  commented-out experiments and narration that merely repeats the code. Keep useful security,
  compatibility, and algorithm explanations.
- Keep the English and Traditional Chinese versions of the README and this guide aligned, and
  keep both languages in the Issue and PR templates. The English guide is authoritative. Add
  visible UI strings to both locale catalogs. Distinguish implemented behavior, simulated demos
  and planned capabilities.
- Commit lockfile changes with dependency changes. Do not commit generated builds, local data,
  virtual environments, recordings, keys, tokens or customer/student documents.

Tools may assist development, including AI tools. The contributor remains responsible for
understanding the change, checking licensing and dependencies, and reporting real verification.
Preserve attribution and required notices; do not fabricate authorship, tests, benchmarks, or
review approvals. Keep confidential material out of tools that are not authorized to receive it.

Report security issues through [SECURITY.md](SECURITY.md). Participation follows the
[Code of Conduct](CODE_OF_CONDUCT.md).
