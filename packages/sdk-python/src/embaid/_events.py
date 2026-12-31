"""The events of a streamed answer, and the bytes they are read from."""

from __future__ import annotations

import codecs
import json
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any

from ._errors import StreamError


@dataclass(frozen=True)
class Conversation:
    """First event. Pass `conversation_id` with the next question to continue."""

    conversation_id: str
    message_id: str


@dataclass(frozen=True)
class Status:
    """A stage has started, such as "searching". `detail` is everything sent with it."""

    stage: str
    detail: dict[str, Any]


@dataclass(frozen=True)
class Token:
    """Text to append to what has already been received."""

    text: str


@dataclass(frozen=True)
class QuickReplies:
    """Choices when the agent asks what the visitor meant."""

    items: list[str]


@dataclass(frozen=True)
class FollowUps:
    """Suggested next questions."""

    items: list[str]


@dataclass(frozen=True)
class Citations:
    """Item n, counted from 1, is what `[n]` in the answer refers to."""

    items: list[dict[str, Any]]


@dataclass(frozen=True)
class Trace:
    """How the passages were found and why the question was answered or declined."""

    trace: dict[str, Any]


@dataclass(frozen=True)
class Done:
    """Last event of a finished answer. `answered` is false when the agent declined."""

    answered: bool
    confidence: float | None
    flagged: bool


@dataclass(frozen=True)
class Error:
    """Last event, in place of Done, when the answer could not be finished."""

    code: str
    message: str


@dataclass(frozen=True)
class Unknown:
    """An event this version does not know, so a newer API does not break it."""

    event: str
    data: Any


ChatEvent = (
    Conversation
    | Status
    | Token
    | QuickReplies
    | FollowUps
    | Citations
    | Trace
    | Done
    | Error
    | Unknown
)


@dataclass
class ChatResult:
    """A whole answer, collected from its events."""

    answer: str = ""
    citations: list[dict[str, Any]] = field(default_factory=list)
    conversation_id: str = ""
    message_id: str = ""
    # False when the agent declined; `refusal_reason` then says why.
    answered: bool = False
    # True when the question was logged as a knowledge gap.
    flagged: bool = False
    confidence: float | None = None
    refusal_reason: str | None = None
    quick_replies: list[str] = field(default_factory=list)
    follow_ups: list[str] = field(default_factory=list)
    trace: dict[str, Any] | None = None
    _finished: bool = field(default=False, repr=False, compare=False)

    def _add(self, event: ChatEvent) -> None:
        if isinstance(event, Token):
            self.answer += event.text
        elif isinstance(event, Conversation):
            self.conversation_id, self.message_id = event.conversation_id, event.message_id
        elif isinstance(event, Citations):
            self.citations = event.items
        elif isinstance(event, QuickReplies):
            self.quick_replies = event.items
        elif isinstance(event, FollowUps):
            self.follow_ups = event.items
        elif isinstance(event, Trace):
            self.trace, self.refusal_reason = event.trace, event.trace.get("refusal_reason")
        elif isinstance(event, Done):
            self.answered, self.flagged = event.answered, event.flagged
            self.confidence, self._finished = event.confidence, True
        elif isinstance(event, Error):
            raise StreamError(event.message, event.code)

    def _complete(self) -> ChatResult:
        if not self._finished:
            raise StreamError("the connection closed before the answer was finished", "incomplete")
        return self


def parse(name: str, data: str) -> ChatEvent:
    try:
        payload = json.loads(data)
    except ValueError:
        return Unknown(name, data)
    if not isinstance(payload, dict):
        return Unknown(name, payload)
    if name == "conversation":
        return Conversation(
            str(payload.get("conversation_id", "")), str(payload.get("message_id", ""))
        )
    if name == "status":
        return Status(str(payload.get("stage", "")), payload)
    if name == "token":
        return Token(str(payload.get("text", "")))
    if name == "quick_replies":
        return QuickReplies([str(item) for item in payload.get("items") or []])
    if name == "follow_ups":
        return FollowUps([str(item) for item in payload.get("items") or []])
    if name == "citations":
        return Citations(list(payload.get("items") or []))
    if name == "trace":
        return Trace(payload)
    if name == "done":
        return Done(
            bool(payload.get("answered")), payload.get("confidence"), bool(payload.get("flagged"))
        )
    if name == "error":
        return Error(str(payload.get("code", "error")), str(payload.get("message", "stream error")))
    return Unknown(name, payload)


class Decoder:
    """Turn the bytes of a `text/event-stream` into events, however they were split up.

    Lines end only where the format says. `str.splitlines` and httpx's `iter_lines` also split on
    characters such as U+2028, which an answer may contain.
    """

    def __init__(self) -> None:
        self._utf8 = codecs.getincrementaldecoder("utf-8")("replace")
        self._pending = ""
        self._name = ""
        self._data: list[str] = []

    def feed(self, chunk: bytes, final: bool = False) -> Iterator[ChatEvent]:
        text = self._pending + self._utf8.decode(chunk, final)
        # A \r at the end may be the first half of \r\n.
        held = "\r" if text.endswith("\r") and not final else ""
        text = text[: len(text) - len(held)].replace("\r\n", "\n").replace("\r", "\n")
        *lines, rest = text.split("\n")
        self._pending = rest + held
        if final:
            # The last event counts even when the server closed without a blank line after it.
            lines += [rest, ""]
        for line in lines:
            if line:
                self._field(line)
            elif self._data:
                event = parse(self._name or "message", "\n".join(self._data))
                self._name, self._data = "", []
                yield event
            else:
                self._name = ""

    def _field(self, line: str) -> None:
        name, _, value = line.partition(":")
        value = value[1:] if value.startswith(" ") else value
        if name == "event":
            self._name = value
        elif name == "data":
            self._data.append(value)
