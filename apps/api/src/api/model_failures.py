"""Name why a chat model call failed, for website, page and guest chat alike (#177, #263).

A cause is read from the exception's type and HTTP status only, never its message:
a provider error can quote the text a visitor submitted.
"""

import httpx
import openai

from ..providers.registry import ProviderNotConfiguredError
from .errors import ModelFailure


class EmptyAnswer(Exception):
    """The model returned no text."""


# Packages whose exceptions come from talking to a model provider.
_PROVIDER_PACKAGES = frozenset(
    {"anthropic", "botocore", "google", "httpcore", "httpx", "langchain_aws", "ollama", "openai"}
)


def is_provider_error(exc: BaseException) -> bool:
    """Whether an exception raised while preparing an answer came from a model provider.

    Preparing also touches the database and the search index; their failures are ours, and
    blaming the model for them would send the owner after a setting that is fine.
    """
    if isinstance(exc, TimeoutError | ProviderNotConfiguredError):
        return True
    return type(exc).__module__.partition(".")[0] in _PROVIDER_PACKAGES


def classify_model_failure(
    exc: BaseException, timeout_seconds: float | None = None
) -> ModelFailure:
    if isinstance(exc, TimeoutError | openai.APITimeoutError | httpx.TimeoutException):
        limit = "in time" if timeout_seconds is None else f"within {timeout_seconds:g} seconds"
        return ModelFailure("model_timeout", f"The model did not answer {limit}.", 504)
    if isinstance(exc, ProviderNotConfiguredError):
        return ModelFailure(
            "provider_not_configured", "The chat model provider is not configured.", 503
        )
    if isinstance(exc, EmptyAnswer):
        return ModelFailure("empty_answer", "The model returned an empty answer.", 502)
    status = getattr(exc, "status_code", None)
    if status in (401, 403):
        return ModelFailure("provider_auth_failed", "The model provider rejected the API key.", 503)
    if status == 429:
        return ModelFailure(
            "provider_rate_limited", "The model provider's rate limit or quota was reached.", 503
        )
    if status == 404:
        return ModelFailure(
            "model_not_found", "The model provider does not recognize the configured model.", 503
        )
    if isinstance(exc, openai.APIConnectionError | httpx.TransportError | ConnectionError):
        return ModelFailure("provider_unreachable", "Could not reach the model provider.", 503)
    return ModelFailure("provider_error", "The model could not answer this question.", 503)
