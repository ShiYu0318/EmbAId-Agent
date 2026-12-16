"""Run the actual SDK serializers, stopping at HTTP transport without network access."""

import json
import socket
from typing import get_args

import httpx
import httpx2
import pytest

from src.config import Settings
from src.providers import registry


def test_default_provider_choices_match_registry() -> None:
    fields = Settings.model_fields
    assert set(get_args(fields["default_chat_provider"].annotation)) == set(registry.CHAT_PROVIDERS)
    assert set(get_args(fields["default_embedding_provider"].annotation)) == set(
        registry.EMBEDDING_PROVIDERS
    )


@pytest.mark.parametrize(
    ("provider", "model", "url"),
    [
        ("openai", "gpt-5.3-codex", "https://api.openai.com/v1/responses"),
        ("openai", "gpt-4o-mini", "https://api.openai.com/v1/chat/completions"),
        ("anthropic", "claude-sonnet-4-5", "https://api.anthropic.com/v1/messages"),
        (
            "gemini",
            "gemini-2.5-flash",
            "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions",
        ),
        ("mistral", "mistral-small-latest", "https://api.mistral.ai/v1/chat/completions"),
    ],
)
async def test_streaming_route(
    monkeypatch: pytest.MonkeyPatch, provider: str, model: str, url: str
) -> None:
    for name in ("OPENAI_BASE_URL", "OPENAI_API_BASE", "ANTHROPIC_BASE_URL", "ANTHROPIC_API_URL"):
        monkeypatch.delenv(name, raising=False)
    settings = Settings(
        mistral_api_key="mistral-key",
        gemini_api_key="gemini-key",
        openai_api_key="openai-key",
        anthropic_api_key="anthropic-key",
    )
    monkeypatch.setattr(registry, "get_settings", lambda: settings)
    requests: list[httpx.Request] = []

    async def capture(transport, request):
        requests.append(request)
        client = httpx2 if isinstance(transport, httpx2.AsyncHTTPTransport) else httpx
        return client.Response(401, request=request, json={"error": {"message": "offline-test"}})

    def reject_network(*args, **kw):
        pytest.fail("unexpected network connection")

    monkeypatch.setattr(socket.socket, "connect", reject_network)
    for client in (httpx, httpx2):
        monkeypatch.setattr(client.AsyncHTTPTransport, "handle_async_request", capture)
    chat = registry.build_chat_model(provider, model)
    with pytest.raises(Exception, match="offline-test"):
        await anext(chat.astream("hello"))
    [request] = requests
    assert str(request.url) == url
    assert request.headers["authorization"] == f"Bearer {provider}-key"
    payload = json.loads(request.content)
    assert payload["model"] == model
    assert payload["stream"] is True
    messages = payload["input" if url.endswith("/responses") else "messages"]
    assert messages[0]["content"] == "hello"
