"""What can go wrong, all of it an EmbAIdError."""

from __future__ import annotations

from typing import Any

import httpx


class EmbAIdError(Exception):
    """Base of every error this package raises."""


class KeyPermissionError(EmbAIdError):
    """The call needs a secret key. Raised before anything is sent."""


class ConnectionFailedError(EmbAIdError):
    """The API could not be reached, or stopped answering."""


class StreamError(EmbAIdError):
    """An answer could not be finished. `code` is the API's, or "incomplete" for a cut stream."""

    def __init__(self, message: str, code: str) -> None:
        super().__init__(message)
        self.code = code


class ApiError(EmbAIdError):
    """The API answered with an error. `code` is one of the codes in the API's documentation."""

    def __init__(self, message: str, *, status: int, code: str, body: Any = None) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.body = body


class RateLimitError(ApiError):
    """Too many requests. `retry_after` is how many seconds to wait, when the API said."""

    retry_after: float | None = None


def seconds_to_wait(response: httpx.Response) -> float | None:
    try:
        return max(0.0, float(response.headers.get("retry-after", "")))
    except ValueError:
        return None


def error_from(response: httpx.Response) -> ApiError:
    """Build the error for a response whose body has been read."""
    try:
        body = response.json()
    except ValueError:
        body = None
    detail = body.get("detail") if isinstance(body, dict) else None
    code, message = "error", f"request failed with status {response.status_code}"
    if isinstance(detail, dict):
        code, message = str(detail.get("code") or code), str(detail.get("message") or message)
    elif isinstance(detail, str):
        message = detail
    elif isinstance(detail, list):
        # The API's validation errors: one entry for each field.
        code = "invalid_request"
        fields = [item for item in detail if isinstance(item, dict)]
        message = "; ".join(
            f"{'.'.join(map(str, item.get('loc', ())))}: {item.get('msg', 'invalid')}"
            for item in fields
        )
    if response.status_code == 429:
        limited = RateLimitError(message, status=429, code=code, body=body)
        limited.retry_after = seconds_to_wait(response)
        return limited
    return ApiError(message, status=response.status_code, code=code, body=body)
