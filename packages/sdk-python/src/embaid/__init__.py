"""Python client for a self-hosted EmbAId agent."""

from ._client import AsyncEmbAId, EmbAId
from ._errors import (
    ApiError,
    ConnectionFailedError,
    EmbAIdError,
    KeyPermissionError,
    RateLimitError,
    StreamError,
)
from ._events import (
    ChatEvent,
    ChatResult,
    Citations,
    Conversation,
    Done,
    Error,
    FollowUps,
    QuickReplies,
    Status,
    Token,
    Trace,
    Unknown,
)

__all__ = [
    "ApiError",
    "AsyncEmbAId",
    "ChatEvent",
    "ChatResult",
    "Citations",
    "ConnectionFailedError",
    "Conversation",
    "Done",
    "EmbAId",
    "EmbAIdError",
    "Error",
    "FollowUps",
    "KeyPermissionError",
    "QuickReplies",
    "RateLimitError",
    "Status",
    "StreamError",
    "Token",
    "Trace",
    "Unknown",
]
