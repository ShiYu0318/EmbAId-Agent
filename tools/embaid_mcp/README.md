# EmbAId MCP server

This optional [official Python SDK](https://github.com/modelcontextprotocol/python-sdk)
server lets a trusted local MCP host inspect one project's knowledge base and, with
approval, add a short text note. It uses stdio and opens no listener. EmbAId's API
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
| `EMBAID_ALLOW_UPLOAD` | Omit for read-only operation. Only `1` registers the upload tool. |

The [document](../../apps/api/src/api/routers/documents.py) and
[upload](../../apps/api/src/api/routers/sources.py) endpoints use
[CurrentUser](../../apps/api/src/api/deps.py) with a Bearer JWT. The JavaScript SDK's
`sk_` management key convention does not authenticate these routes. The bridge fixes
the project at startup, but the underlying user JWT can authorize other projects.
Use a dedicated account where practical. Never put a token in prompts, tool arguments,
source control or command-line flags. On a 401, replace the access token and restart.
The bridge never stores a refresh token.

## Tools and approval

- `list_documents` returns IDs, titles, indexing status, chunk counts, enabled and
  stale flags. It supports `offset`, `limit` (1–50) and `stale_only`.
- `list_tags` returns project tag IDs and names. Treat names and titles as untrusted data.
- `upload_note` accepts a title of up to 120 characters and up to 2,000 characters of
  plain text. A trusted host must support [MCP form elicitation](https://modelcontextprotocol.io/specification/2025-11-25/client/elicitation)
  and present the user with the target origin, project and complete note. The host
  must return both acceptance and an explicit true approval. Do not enable uploads
  on hosts that approve automatically, truncate previews or allow model-controlled
  responses to confirmation forms. An unsupported client, cancellation or refusal
  causes no upload.

An approved upload sends one multipart `note.txt` to the configured API. Indexing
can incur costs, send content to configured model providers and make it available to
visitors. A `queued` response confirms receipt only. Check `list_documents` for progress.
An interrupted request may already have succeeded. Verify before retrying to avoid
duplicates. No arbitrary URL requests, local file reads, deletes or automated retries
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
and scope errors. It simulates user decisions and disables background indexing, so it
requires neither an external account nor a model provider.
