# Model and reranking adapters

Choose chat and embedding models separately. The dashboard accepts model IDs from the provider.
For new projects set `DEFAULT_CHAT_PROVIDER` and `DEFAULT_CHAT_MODEL` in the API environment.
Store the corresponding credential only on the server. Restart the API after changing it.
The status indicator checks local configuration. Account permissions and model availability still need a live check.

| Chat provider | Example model | Credential | API |
| --- | --- | --- | --- |
| anthropic | claude-sonnet-4-5 | ANTHROPIC_API_KEY | [Messages](https://docs.anthropic.com/en/api/messages) |
| gemini | gemini-2.5-flash | GEMINI_API_KEY | [Gemini OpenAI compatibility](https://ai.google.dev/gemini-api/docs/openai) |
| openai | gpt-4o-mini | OPENAI_API_KEY | [Chat completions](https://platform.openai.com/docs/api-reference/chat) |
| openai | gpt-5.3-codex | OPENAI_API_KEY | [Responses](https://platform.openai.com/docs/models/gpt-5.3-codex) |
| mistral | mistral-small-latest | MISTRAL_API_KEY | [Chat completions](https://docs.mistral.ai/getting-started/quickstarts/studio/activate-and-generate-api-key) |

Mistral now has a dedicated chat setting, leaving the generic compatible endpoint free for another service.
The locked OpenAI adapter already routes Codex models to Responses. Selecting a coding model grants no shell access.
Claude and Gemini also use existing adapters. Azure OpenAI, Bedrock and Vertex can now be selected as installation defaults with their existing credentials and optional packages.

## Reranking

Local scoring remains the default. Enabling a hosted provider sends each query and candidate passages including titles to that provider.
For [Voyage](https://docs.voyageai.com/reference/reranker-api), configure `VOYAGE_API_KEY` and set
`RERANK_PROVIDER=voyage`. Leave `RERANK_API_MODEL` unset for `rerank-2.5-lite` or try `rerank-2.5`.
Clear any prior provider's override before switching. Calibrate score thresholds against your own labeled questions.
An incomplete, duplicate, invalid or unavailable hosted ranking retains the original fused order and scores.

## Reproduce the checks

From `apps/api`, run the following commands.

```sh
uv sync --frozen --extra dev --extra bedrock
uv run --frozen pytest -q -rs tests/test_provider_requests.py tests/test_providers.py tests/test_rerank_hosted.py tests/test_rerank_scores.py
```

The streaming tests inspect serialized requests at the HTTP transport and simulate authentication rejection.
The reranking fixtures exercise response parsing and fallback without credentials. These checks measure adapter
correctness only. They establish neither service availability nor relative model quality, cost or latency.
