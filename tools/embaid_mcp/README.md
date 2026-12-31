# EmbAId MCP server

This optional [official Python SDK](https://github.com/modelcontextprotocol/python-sdk)
server lets a trusted local MCP host inspect one project's knowledge base and, with
approval, add a short text note or start a bounded website crawl. It uses stdio and opens no listener. EmbAId's API
must already be running. This bridge exposes EmbAId tools to the host. It does not
connect the public chat widget to third-party MCP servers.

## Configure a local host

From this directory run `uv sync --frozen --no-dev` with Python 3.13 or newer.
Configure the host's stdio launcher using absolute paths. For example, on macOS or Linux
the server entry can look like this in hosts that support `mcpServers`.

```json
{
  "mcpServers": {
    "embaid": {
      "command": "/absolute/path/to/tools/embaid_mcp/.venv/bin/python",
      "args": ["/absolute/path/to/tools/embaid_mcp/server.py"]
    }
  }
}
```

On Windows select `.venv/Scripts/python.exe`. Use the host's secret manager or trusted
launcher to pass these environment variables to the server process.

| Variable | Meaning |
| --- | --- |
| `EMBAID_API_URL` | Trusted API origin, default `http://127.0.0.1:8000`. Use HTTPS off loopback. No path prefix. Redirects and ambient proxies are disabled. |
| `EMBAID_PROJECT_ID` | One `proj_…` ID from the authenticated user's projects. |
| `EMBAID_ACCESS_TOKEN` | Short-lived user `access_token` returned by `POST /auth/login`, without a Bearer prefix. |
| `EMBAID_ALLOW_UPLOAD` | Only `1` registers the upload tool. |
| `EMBAID_CRAWL_HOSTS` | Comma-separated exact start hostnames, such as `docs.example.org,www.example.org`. Omit to disable crawl creation. |

The [document](../../apps/api/src/api/routers/documents.py) and
[source and upload](../../apps/api/src/api/routers/sources.py) endpoints use
[CurrentUser](../../apps/api/src/api/deps.py) with a Bearer JWT. The JavaScript SDK's
`sk_` management key convention does not authenticate these routes. The bridge fixes
the project at startup, but the underlying user JWT can authorize other projects.
Use a dedicated account where practical. Never put a token in prompts, tool arguments,
source control or command-line flags. On a 401, replace the access token and restart.
The bridge never stores a refresh token.

## Tools and approval

Omit both write settings for a read-only session. Restart the server after changing them.

- `list_documents` returns IDs, titles, indexing status, chunk counts, enabled and
  stale flags, and `in_effect`, which is false outside a document's validity period.
  It supports `offset`, `limit` (1–50) and `stale_only`.
- `list_tags` returns project tag IDs and names. Treat names and titles as untrusted data.
- `crawl_status` returns the latest URL crawl IDs, creation times, status, phase,
  page and indexing counts. Request one `source_id` or the newest `limit` entries
  (1–50). Results omit URLs, credentials, raw configuration and error details.
- `start_crawl` takes a public HTTPS `url` and `max_pages` (1–25, default 1).
  It creates one persistent URL source without a schedule. Inspect the exact
  normalized start URL, project and page budget in the approval dialog. Provide
  only URLs you have permission to crawl, without secrets, query, fragment or
  embedded credentials. The tool submits to EmbAId's project API and the server
  performs discovery with robots checks enabled. The start host list does not
  constrain canonical redirects handled by the server. The budget counts distinct
  pages, so discovery, robots, duplicates and redirects may incur additional requests.
  Use the returned `source_id` with `crawl_status`. Pending status means the
  source was created. Verify the final status and indexing counts separately.
- `upload_note` accepts a title of up to 120 characters and up to 2,000 characters of
  plain text. Inspect the full title and contents before approving.

Both write tools require a trusted host that supports [MCP form elicitation](https://modelcontextprotocol.io/specification/2025-11-25/client/elicitation)
  and presents the user with the target origin, project and complete action. The host
  must return both acceptance and an explicit true approval. Do not enable writes
  on hosts that approve automatically, truncate previews or allow model-controlled
  responses to confirmation forms. An unsupported client, cancellation or refusal
  causes no write.

An approved note upload sends one multipart `note.txt` to the configured API. Indexing
can incur costs, send content to configured model providers and make it available to
visitors. A `queued` response confirms receipt only. Check `list_documents` for progress.
An interrupted request may already have succeeded. Verify before retrying to avoid
duplicates. No general-purpose HTTP requests, local file reads, deletes or automated retries
are exposed as tools.

## Offline protocol test

From this directory prepare both virtual environments once, then run the test offline.

```sh
uv sync --directory ../../apps/api --frozen --extra dev
uv sync --frozen
uv run --offline --frozen pytest -q
uv run --offline --frozen ruff check .
```

The test starts a fresh local instance of the repository's FastAPI app with in-memory
SQLite and temporary object storage. It creates a temporary user and project, runs the
MCP server in a separate process, connects the SDK client over stdio, tests discovery,
reads, declined and approved uploads, verifies stored bytes and checks authentication
and scope errors. It exercises actual crawl and indexing jobs against fixture HTML and
robots rules, substituting the page fetcher, embeddings and search backend. Approval
decisions are simulated. No external accounts or model providers are required.
