"""The two clients. They differ only in how they wait."""

from __future__ import annotations

import asyncio
import random
import time
from collections.abc import AsyncGenerator, Generator, Sequence
from types import TracebackType
from typing import Any

import httpx

from . import _resources as resources
from ._errors import (
    ConnectionFailedError,
    EmbAIdError,
    KeyPermissionError,
    error_from,
    seconds_to_wait,
)
from ._events import ChatEvent, ChatResult, Decoder

# There is no shared hosted API, so local development is the default.
DEFAULT_BASE_URL = "http://localhost:8000"
KEY_TYPES = {"pub_": "publishable", "sk_": "secret", "sbx_": "sandbox"}
MAX_WAIT_SECONDS = 30.0
# Nothing was sent, so asking again cannot do anything twice.
NOT_SENT = (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout)
REPEATABLE = frozenset({"GET", "PUT", "DELETE"})


def _wait_before_retry(
    method: str, attempt: int, problem: httpx.Response | httpx.TransportError
) -> float | None:
    """Seconds to wait before sending the request again, or None when it must not be."""
    wait = min(0.5 * 2**attempt, 8.0) * random.uniform(0.5, 1.0)
    if isinstance(problem, httpx.TransportError):
        return wait if method in REPEATABLE or isinstance(problem, NOT_SENT) else None
    if problem.status_code == 429:
        asked = seconds_to_wait(problem)
        wait = wait if asked is None else asked
        return wait if wait <= MAX_WAIT_SECONDS else None
    return wait if method in REPEATABLE and problem.status_code in {500, 502, 503, 504} else None


def _question(
    message: str,
    conversation_id: str | None,
    visitor_id: str | None,
    locale: str | None,
    tags: Sequence[str],
) -> dict[str, Any]:
    fields = {
        "message": message,
        "conversation_id": conversation_id,
        "visitor_id": visitor_id,
        "locale": locale,
        "tags": [*tags] or None,
    }
    return {name: value for name, value in fields.items() if value is not None}


def _feedback(value: str, reason: str | None) -> dict[str, str]:
    return {"value": value, "reason": reason} if reason else {"value": value}


def _failed(error: httpx.TransportError) -> ConnectionFailedError:
    return ConnectionFailedError(str(error) or type(error).__name__)


class _Base:
    def __init__(self, api_key: str, project_id: str, max_retries: int) -> None:
        key_type = next((t for prefix, t in KEY_TYPES.items() if api_key.startswith(prefix)), None)
        if key_type is None:
            raise EmbAIdError("api_key must start with pub_, sk_ or sbx_")
        self.key_type = key_type
        self._max_retries = max_retries
        self.project = resources.Project(self._manage, project_id)
        self.api_keys = resources.ApiKeys(self._manage, project_id)
        self.sources = resources.Sources(self._manage, project_id)
        self.documents = resources.Documents(self._manage, project_id)
        self.tags = resources.Tags(self._manage, project_id)
        self.knowledge_gaps = resources.KnowledgeGaps(self._manage, project_id)
        self.contact_requests = resources.ContactRequests(self._manage, project_id)
        self.quality = resources.Quality(self._manage, project_id)
        self.webhooks = resources.Webhooks(self._manage, project_id)

    def _manage(self, method: str, path: str, **options: Any) -> Any:
        if self.key_type != "secret":
            raise KeyPermissionError(
                f"this call needs a secret key (sk_), but the client has a {self.key_type} key"
            )
        params = options.pop("params", None) or {}
        options["params"] = {name: value for name, value in params.items() if value is not None}
        return self._send(method, path, **options)

    def _send(self, method: str, path: str, **options: Any) -> Any:
        raise NotImplementedError

    def trace(self, message_id: str) -> Any:
        """How an answer was found. Needs a secret key."""
        return self._manage("GET", f"/v1/messages/{resources._id(message_id)}/trace")

    def feedback(self, message_id: str, value: str, *, reason: str | None = None) -> Any:
        """Rate an answer "up" or "down".

        A reason goes with "down": "incorrect", "incomplete", "outdated" or "irrelevant".
        """
        path = f"/v1/messages/{resources._id(message_id)}/feedback"
        return self._send("POST", path, json=_feedback(value, reason))


def _settings(api_key: str, base_url: str, timeout: float) -> dict[str, Any]:
    return {"base_url": base_url, "timeout": timeout, "headers": {"X-API-Key": api_key}}


class EmbAId(_Base):
    """Client for one project.

    A publishable (`pub_`) or sandbox (`sbx_`) key can chat; managing the project needs a secret
    key (`sk_`). `timeout` is how many seconds the API may stay silent.
    """

    def __init__(
        self,
        api_key: str,
        project_id: str,
        *,
        base_url: str = DEFAULT_BASE_URL,
        timeout: float = 60.0,
        max_retries: int = 2,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        super().__init__(api_key, project_id, max_retries)
        self._http = httpx.Client(transport=transport, **_settings(api_key, base_url, timeout))

    def __enter__(self) -> EmbAId:
        return self

    def __exit__(
        self,
        kind: type[BaseException] | None,
        error: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.close()

    def close(self) -> None:
        self._http.close()

    def _open(self, method: str, path: str, **options: Any) -> httpx.Response:
        """Send until it works or may not be repeated. The body is still to be read."""
        attempt = 0
        while True:
            problem: httpx.Response | httpx.TransportError
            try:
                request = self._http.build_request(method, path, **options)
                response = self._http.send(request, stream=True)
                if response.is_success:
                    return response
                try:
                    response.read()
                finally:
                    response.close()
                problem = response
            except httpx.TransportError as error:
                problem = error
            wait = _wait_before_retry(method, attempt, problem)
            if wait is None or attempt >= self._max_retries:
                if isinstance(problem, httpx.Response):
                    raise error_from(problem)
                raise _failed(problem) from problem
            attempt += 1
            time.sleep(wait)

    def _send(self, method: str, path: str, **options: Any) -> Any:
        response = self._open(method, path, **options)
        try:
            content = response.read()
        except httpx.TransportError as error:
            raise _failed(error) from error
        finally:
            response.close()
        return response.json() if content else None

    def stream(
        self,
        message: str,
        *,
        conversation_id: str | None = None,
        visitor_id: str | None = None,
        locale: str | None = None,
        tags: Sequence[str] = (),
    ) -> Generator[ChatEvent, None, None]:
        """Ask a question and read the answer as it is written. Closing it stops the answer.

        With `tags`, only documents carrying all of them are used.
        """
        body = _question(message, conversation_id, visitor_id, locale, tags)
        response = self._open("POST", "/v1/chat", json=body)
        decoder = Decoder()
        try:
            for chunk in response.iter_bytes():
                yield from decoder.feed(chunk)
            yield from decoder.feed(b"", final=True)
        except httpx.TransportError as error:
            raise _failed(error) from error
        finally:
            response.close()

    def ask(
        self,
        message: str,
        *,
        conversation_id: str | None = None,
        visitor_id: str | None = None,
        locale: str | None = None,
        tags: Sequence[str] = (),
    ) -> ChatResult:
        """Ask a question and wait for the whole answer. Takes the same options as `stream`."""
        result = ChatResult()
        for event in self.stream(
            message,
            conversation_id=conversation_id,
            visitor_id=visitor_id,
            locale=locale,
            tags=tags,
        ):
            result._add(event)
        return result._complete()


class AsyncEmbAId(_Base):
    """`EmbAId` for asyncio: the same calls, awaited."""

    def __init__(
        self,
        api_key: str,
        project_id: str,
        *,
        base_url: str = DEFAULT_BASE_URL,
        timeout: float = 60.0,
        max_retries: int = 2,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        super().__init__(api_key, project_id, max_retries)
        self._http = httpx.AsyncClient(transport=transport, **_settings(api_key, base_url, timeout))

    async def __aenter__(self) -> AsyncEmbAId:
        return self

    async def __aexit__(
        self,
        kind: type[BaseException] | None,
        error: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        await self.close()

    async def close(self) -> None:
        await self._http.aclose()

    async def _open(self, method: str, path: str, **options: Any) -> httpx.Response:
        attempt = 0
        while True:
            problem: httpx.Response | httpx.TransportError
            try:
                request = self._http.build_request(method, path, **options)
                response = await self._http.send(request, stream=True)
                if response.is_success:
                    return response
                try:
                    await response.aread()
                finally:
                    await response.aclose()
                problem = response
            except httpx.TransportError as error:
                problem = error
            wait = _wait_before_retry(method, attempt, problem)
            if wait is None or attempt >= self._max_retries:
                if isinstance(problem, httpx.Response):
                    raise error_from(problem)
                raise _failed(problem) from problem
            attempt += 1
            await asyncio.sleep(wait)

    async def _send(self, method: str, path: str, **options: Any) -> Any:
        response = await self._open(method, path, **options)
        try:
            content = await response.aread()
        except httpx.TransportError as error:
            raise _failed(error) from error
        finally:
            await response.aclose()
        return response.json() if content else None

    async def stream(
        self,
        message: str,
        *,
        conversation_id: str | None = None,
        visitor_id: str | None = None,
        locale: str | None = None,
        tags: Sequence[str] = (),
    ) -> AsyncGenerator[ChatEvent, None]:
        """Ask a question and read the answer as it is written.

        With `tags`, only documents carrying all of them are used.
        Leaving the loop early stops the answer once the generator is closed: wrap it in
        `contextlib.aclosing` to do that at once.
        """
        body = _question(message, conversation_id, visitor_id, locale, tags)
        response = await self._open("POST", "/v1/chat", json=body)
        decoder = Decoder()
        try:
            async for chunk in response.aiter_bytes():
                for event in decoder.feed(chunk):
                    yield event
            for event in decoder.feed(b"", final=True):
                yield event
        except httpx.TransportError as error:
            raise _failed(error) from error
        finally:
            await response.aclose()

    async def ask(
        self,
        message: str,
        *,
        conversation_id: str | None = None,
        visitor_id: str | None = None,
        locale: str | None = None,
        tags: Sequence[str] = (),
    ) -> ChatResult:
        """Ask a question and wait for the whole answer. Takes the same options as `stream`."""
        result = ChatResult()
        async for event in self.stream(
            message,
            conversation_id=conversation_id,
            visitor_id=visitor_id,
            locale=locale,
            tags=tags,
        ):
            result._add(event)
        return result._complete()
