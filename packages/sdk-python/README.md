# embaid

Python client for a self-hosted [EmbAId](https://github.com/ShiYu0318/EmbAId-Agent) agent: streamed,
cited answers and management of one project. It needs Python 3.10 or later; its only dependency is
`httpx`.

It is not on PyPI yet. Install it from a clone of the repository:

```bash
pip install ./packages/sdk-python
```

## Ask a question

```python
import os

from embaid import Citations, Done, EmbAId, Token

with EmbAId(os.environ["EMBAID_KEY"], os.environ["EMBAID_PROJECT_ID"]) as client:
    for event in client.stream("What is the refund window?"):
        if isinstance(event, Token):
            print(event.text, end="", flush=True)
        elif isinstance(event, Citations):
            print("\nSources:", [item["title"] for item in event.items])
        elif isinstance(event, Done) and event.flagged:
            print("\nDeclined and logged as a knowledge gap.")
```

`base_url` defaults to `http://localhost:8000`. `ask()` waits for the whole answer instead:

```python
first = client.ask("What is the refund window?")
print(first.answer, first.citations, first.answered)
client.ask("And for digital goods?", conversation_id=first.conversation_id)
client.ask("What does it cost?", tags=["fees"])  # only documents carrying all of these tags
client.feedback(first.message_id, "down", reason="outdated")
```

`AsyncEmbAId` has the same calls for asyncio:

```python
async with AsyncEmbAId(key, project_id) as client:
    result = await client.ask("What is the refund window?")
    async for event in client.stream("And for digital goods?"):
        ...
    await client.documents.list()
```

## Manage the project

These calls need a secret key (`sk_`) and must run on a server. With another key they raise
`KeyPermissionError` before anything is sent. They return the API's JSON as dicts and lists.

```python
from datetime import datetime, timezone

admin = EmbAId(os.environ["EMBAID_SECRET_KEY"], os.environ["EMBAID_PROJECT_ID"])

admin.sources.create("url_crawl", {"url": "https://example.com/docs", "max_pages": 25})
uploaded = admin.documents.upload("fees-2027.pdf", title="Fees 2027")
admin.documents.update(
    uploaded["document_id"], valid_from=datetime(2027, 1, 1, tzinfo=timezone.utc)
)
```

| Group | Calls |
| --- | --- |
| `project` | `get`, `update`, `widget_config`, `replace_widget_config`, `usage`, `analytics`, `delete_visitor` |
| `sources` | `list`, `get`, `create`, `set_schedule`, `reindex`, `delete` |
| `documents` | `list`, `get`, `upload`, `update`, `verify`, `set_tags`, `delete` |
| `tags` | `list`, `create`, `delete` |
| `knowledge_gaps` | `list`, `draft_answer`, `approve`, `resolve`, `recheck`, `dismiss` |
| `contact_requests` | `list`, `get`, `set_status`, `delete` |
| `quality` | `cases`, `add_case`, `delete_case`, `runs`, `start`, `run` |
| `webhooks` | `list`, `create`, `test`, `delete` |
| `api_keys` | `list`, `revoke` |

`client.trace(message_id)` also needs a secret key.

## Errors

Every error is an `EmbAIdError`:

| Error | When |
| --- | --- |
| `ApiError` | The API refused the request; see `status` and `code` |
| `RateLimitError` | An `ApiError` for too many requests, with `retry_after` in seconds |
| `StreamError` | `ask()` got an answer that could not be finished; `stream()` yields an `Error` event instead |
| `ConnectionFailedError` | The API could not be reached or stopped answering |
| `KeyPermissionError` | A management call without a secret key |

Requests are sent up to two more times (`max_retries`). A question, and any other request that could do
something twice, is repeated only when it never reached the API or was refused for its rate. A rate limit
that asks for more than 30 seconds is raised at once.

## Develop

```bash
(cd ../../apps/api && uv sync)   # the tests compare every call with the API's own schema
uv run ruff check . && uv run mypy && uv run pytest
```
