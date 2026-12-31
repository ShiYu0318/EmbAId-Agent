from fastapi import HTTPException, status


class ApiError(HTTPException):
    code = "error"

    def __init__(self, message: str, status_code: int = status.HTTP_400_BAD_REQUEST) -> None:
        super().__init__(status_code=status_code, detail={"code": self.code, "message": message})


class UnsafeUrl(ApiError):
    """An address that points at this machine or a private network, refused to prevent SSRF."""

    code = "unsafe_url"


class WrongPassword(ApiError):
    """The current password given to change it does not match."""

    code = "wrong_password"


class EmptyFile(ApiError):
    code = "empty_file"


class InvalidPeriod(ApiError):
    code = "invalid_period"

    def __init__(self, message: str = "valid_until must be later than valid_from") -> None:
        super().__init__(message, status.HTTP_422_UNPROCESSABLE_CONTENT)


class InvalidWebhookUrl(ApiError):
    """Not an absolute public http(s) address, or not https in production."""

    code = "invalid_webhook_url"


class NotFound(ApiError):
    code = "not_found"

    def __init__(self, message: str = "resource not found") -> None:
        super().__init__(message, status.HTTP_404_NOT_FOUND)


class Unauthorized(ApiError):
    code = "unauthorized"

    def __init__(self, message: str = "authentication required") -> None:
        super().__init__(message, status.HTTP_401_UNAUTHORIZED)


class Forbidden(ApiError):
    code = "forbidden"

    def __init__(self, message: str = "not permitted") -> None:
        super().__init__(message, status.HTTP_403_FORBIDDEN)


class Conflict(ApiError):
    code = "conflict"

    def __init__(self, message: str = "resource already exists") -> None:
        super().__init__(message, status.HTTP_409_CONFLICT)


class RateLimited(ApiError):
    code = "rate_limited"

    def __init__(self, message: str = "rate limit exceeded") -> None:
        super().__init__(message, status.HTTP_429_TOO_MANY_REQUESTS)


class UsageLimitReached(ApiError):
    """Not a 429: sending the question again shortly would not help."""

    code = "usage_limit_reached"

    def __init__(self, message: str = "this project has used its tokens for the month") -> None:
        super().__init__(message, status.HTTP_403_FORBIDDEN)


class ModelFailure(ApiError):
    """A model call failed. ``code`` names the cause without exposing provider details."""

    def __init__(self, code: str, message: str, status_code: int) -> None:
        self.code = code
        self.message = message
        super().__init__(message, status_code)


class ProviderUnavailable(ApiError):
    code = "provider_unavailable"

    def __init__(self, message: str = "model provider is not configured") -> None:
        super().__init__(message, status.HTTP_503_SERVICE_UNAVAILABLE)
