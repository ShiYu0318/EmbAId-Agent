# Browser journey

One test follows the path every installation depends on. An owner signs up, creates a project,
uploads a PDF, allows a website and copies the snippet. A visitor on that website asks one question
the PDF answers, and gets a numbered citation with its page, and one it does not, and is told so.
They leave a contact address with the second one. The owner then finds the open question, the contact
request and the cited answer in the dashboard.

Everything is real except the models: `server.py` starts the API with an embedding that hashes
words and a chat model that answers with the sentence sharing most words with the question. It
needs no key and no network, and uses a temporary database that is separate from yours.

```sh
uv sync --project apps/api --frozen --extra dev
pnpm --filter @embaid/widget build
NEXT_PUBLIC_API_URL=http://localhost:8100 pnpm --filter "@embaid/dashboard..." build
pnpm --filter @embaid/e2e exec playwright install chromium
pnpm --filter @embaid/e2e e2e
```

Ports 3100, 4100 and 8100 must be free. To use a Chromium you already have, set `E2E_CHROMIUM` to
its path. After a failure, `playwright show-trace` replays the steps; CI keeps the traces as the
`e2e-report` artifact. Rebuild the dashboard without the variable before using it with your own API.

Add a step here only when a break would go unnoticed by the faster suites.
