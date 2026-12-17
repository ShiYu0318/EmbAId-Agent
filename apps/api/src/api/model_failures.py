"""Name why a chat model call failed, for page chat and guest chat alike (#177).

A cause is read from the exception's type and HTTP status only, never its message:
a provider error can quote the text a visitor submitted.
"""

import httpx
import openai

from ..providers.registry import ProviderNotConfiguredError
from .errors import ModelFailure


class EmptyAnswer(Exception):
    """The model returned no text."""


def classify_model_failure(exc: BaseException, timeout_seconds: float) -> ModelFailure:
    if isinstance(exc, TimeoutError | openai.APITimeoutError | httpx.TimeoutException):
        return ModelFailure(
            "model_timeout", f"The model did not answer within {timeout_seconds:g} seconds.", 504
        )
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
