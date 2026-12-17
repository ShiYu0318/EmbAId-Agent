"""Bounded loopback Ollama API client used by the macOS installer adapter."""

from __future__ import annotations

import errno
import http.client
import json
import math
import queue
import socket
import ssl
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from setup_cli.core.http import open_without_redirect, validate_loopback_http_url
from setup_cli.installation.models import (
    ActionStatus,
    CancellationToken,
    ProgressCallback,
    ProgressEvent,
)

_MAX_JSON_BYTES = 1_000_000
_MAX_PULL_LINE = 64 * 1024
_MAX_PULL_EVENTS = 2_000_000
_MAX_NUMBER = 2**63 - 1
_CONNECT_TIMEOUT = 10.0
_PULL_IDLE_TIMEOUT = 120.0
_PULL_DEADLINE = 6 * 60 * 60.0
_PULL_CANCEL_POLL = 0.1
_PULL_READER_JOIN = 2.0
_PULL_READER_SHUTDOWN_GRACE = 0.5
_PROGRESS_INTERVAL = 1.0
_EMBED_TIMEOUT = 30.0


@dataclass(frozen=True)
class OllamaResponse:
    state: str
    models: tuple[str, ...] = ()


class OllamaHTTPClient:
    """HTTP transport pinned to validated loopback URLs, with no proxy or redirects."""

    def __init__(
        self,
        *,
        clock: Callable[[], float] = time.monotonic,
        pull_idle_timeout: float = _PULL_IDLE_TIMEOUT,
        pull_deadline: float = _PULL_DEADLINE,
    ) -> None:
        if not _valid_positive_finite(pull_idle_timeout) or not _valid_positive_finite(
            pull_deadline
        ):
            raise ValueError("pull time limits must be finite positive numbers")
        self._clock = clock
        self._pull_idle_timeout = pull_idle_timeout
        self._pull_deadline = pull_deadline

    def tags(self, endpoint: str) -> OllamaResponse:
        url = self._url(endpoint, "/api/tags")
        if url is None:
            return OllamaResponse("invalid")
        try:
            request = urllib.request.Request(url, method="GET")
            with open_without_redirect(request, timeout=_CONNECT_TIMEOUT) as response:
                raw = response.read(_MAX_JSON_BYTES + 1)
            if len(raw) > _MAX_JSON_BYTES:
                return OllamaResponse("invalid")
            payload = json.loads(raw)
        except urllib.error.HTTPError as error:
            status = error.code
            error.close()
            return OllamaResponse(
                "occupied" if status in {401, 403, 404, 405} else "invalid"
            )
        except urllib.error.URLError as error:
            reason = error.reason
            if isinstance(reason, ConnectionRefusedError) or (
                isinstance(reason, OSError) and reason.errno == errno.ECONNREFUSED
            ):
                return OllamaResponse("unavailable")
            return OllamaResponse("unknown")
        except (OSError, TimeoutError):
            return OllamaResponse("unknown")
        except (ValueError, TypeError, RecursionError):
            return OllamaResponse("invalid")
        models = _parse_model_list(payload)
        if models is None:
            return OllamaResponse("invalid")
        return OllamaResponse("present", models)

    def pull(
        self,
        endpoint: str,
        model: str,
        cancellation: CancellationToken,
        action_id: str,
        on_progress: ProgressCallback | None,
    ) -> str:
        """Consume bounded NDJSON until a terminal success and clean EOF.

        Pull streams can contain an unknown number of layer events. The parser
        retains only one bounded line at a time and reports elapsed heartbeat;
        Ollama layer totals are not a whole-model denominator.
        """
        url = self._url(endpoint, "/api/pull")
        if url is None or not _valid_model_identity(model):
            return "invalid"
        if cancellation.is_cancelled:
            return "cancelled"
        request_body = json.dumps({"name": model, "stream": True}).encode("utf-8")
        started = self._clock()
        deadline = started + self._pull_deadline
        parts = urllib.parse.urlsplit(url)
        host = parts.hostname
        if host is None:
            return "invalid"
        connection_type = (
            http.client.HTTPSConnection
            if parts.scheme == "https"
            else http.client.HTTPConnection
        )
        connection_options: dict[str, Any] = {
            "timeout": _CONNECT_TIMEOUT,
        }
        if parts.scheme == "https":
            connection_options["context"] = ssl.create_default_context()
        connection: http.client.HTTPConnection | None = None
        response: http.client.HTTPResponse | None = None
        owned_socket: socket.socket | None = None
        response_opened = False
        reader_stopped = True
        try:
            connection = connection_type(host, parts.port, **connection_options)
            if cancellation.is_cancelled:
                return "cancelled"
            connection.connect()
            owned_socket = connection.sock
            if owned_socket is None:
                return "unavailable"
            if cancellation.is_cancelled:
                return "cancelled"
            if self._clock() >= deadline:
                return "overall_timeout"
            connection.request(
                "POST",
                parts.path or "/",
                body=request_body,
                headers={
                    "Content-Type": "application/json",
                    "Accept": "application/x-ndjson",
                },
            )
            response = connection.getresponse()
            response_opened = True
            if cancellation.is_cancelled:
                return "cancelled"
            if self._clock() >= deadline:
                return "overall_timeout"
            if response.status != 200:
                return "failed"
            owned_socket.settimeout(self._pull_idle_timeout)
            outcome, reader_stopped = self._consume_pull_response(
                response,
                owned_socket,
                cancellation,
                action_id,
                on_progress,
                started,
                deadline,
            )
            return outcome
        except urllib.error.HTTPError as error:
            error.close()
            return "failed"
        except TimeoutError:
            return "idle_timeout" if response_opened else "connect_timeout"
        except (OSError, http.client.HTTPException):
            return "cancelled" if cancellation.is_cancelled else "unavailable"
        finally:
            if response is not None and reader_stopped:
                try:
                    response.close()
                except OSError:
                    pass
            if connection is not None:
                try:
                    connection.close()
                except OSError:
                    pass

    def _consume_pull_response(
        self,
        response: http.client.HTTPResponse,
        owned_socket: socket.socket,
        cancellation: CancellationToken,
        action_id: str,
        on_progress: ProgressCallback | None,
        started: float,
        deadline: float,
    ) -> tuple[str, bool]:
        """Read one HTTP response on a stoppable worker; never reuse a timed-out reader."""
        chunks: queue.Queue[tuple[str, bytes | None, float]] = queue.Queue(maxsize=2)
        stop_reader = threading.Event()

        def publish(kind: str, data: bytes | None) -> bool:
            while not stop_reader.is_set():
                try:
                    chunks.put((kind, data, self._clock()), timeout=_PULL_CANCEL_POLL)
                    return True
                except queue.Full:
                    continue
            return False

        def read_response() -> None:
            try:
                while not stop_reader.is_set():
                    data = response.read1(16 * 1024)
                    if not publish("data", data):
                        return
                    if not data:
                        return
            except TimeoutError:
                publish("idle", None)
            except Exception:  # noqa: BLE001 - send only a safe category across threads
                publish("read_error", None)

        reader = threading.Thread(
            target=read_response,
            name="ollama-pull-reader",
            daemon=False,
        )
        reader.start()
        outcome = "invalid"
        last_data = self._clock()
        last_progress = float("-inf")
        buffer = bytearray()
        event_count = 0
        terminal_success = False
        try:
            while True:
                if cancellation.is_cancelled:
                    outcome = "cancelled"
                    break
                now = self._clock()
                if now >= deadline:
                    outcome = "overall_timeout"
                    break
                if now - last_data >= self._pull_idle_timeout:
                    outcome = "idle_timeout"
                    break
                try:
                    kind, chunk, arrived = chunks.get(timeout=_PULL_CANCEL_POLL)
                except queue.Empty:
                    continue
                # A blocking read may finish after cancellation or a deadline.
                now = self._clock()
                if cancellation.is_cancelled:
                    outcome = "cancelled"
                    break
                if now >= deadline or arrived >= deadline:
                    outcome = "overall_timeout"
                    break
                if arrived - last_data >= self._pull_idle_timeout:
                    outcome = "idle_timeout"
                    break
                if kind == "idle":
                    outcome = "idle_timeout"
                    break
                if kind == "read_error":
                    outcome = "invalid"
                    break
                if chunk is None:
                    outcome = "invalid"
                    break
                if not chunk:
                    if cancellation.is_cancelled:
                        outcome = "cancelled"
                    elif self._clock() >= deadline:
                        outcome = "overall_timeout"
                    elif self._clock() - last_data >= self._pull_idle_timeout:
                        outcome = "idle_timeout"
                    elif buffer:
                        outcome = "invalid"
                    elif getattr(response, "length", None) not in (None, 0):
                        # A terminal NDJSON event cannot bless a truncated HTTP entity.
                        outcome = "invalid"
                    else:
                        outcome = "success" if terminal_success else "invalid"
                    break
                last_data = arrived
                buffer.extend(chunk)
                if len(buffer) > _MAX_PULL_LINE and b"\n" not in buffer:
                    outcome = "invalid"
                    break
                stop_reading = False
                while True:
                    newline = buffer.find(b"\n")
                    if newline < 0:
                        break
                    raw_record = bytes(buffer[:newline])
                    del buffer[: newline + 1]
                    if len(raw_record) > _MAX_PULL_LINE:
                        outcome = "invalid"
                        stop_reading = True
                        break
                    raw_line = raw_record.strip()
                    if not raw_line:
                        continue
                    if cancellation.is_cancelled:
                        outcome = "cancelled"
                        stop_reading = True
                        break
                    now = self._clock()
                    if now >= deadline:
                        outcome = "overall_timeout"
                        stop_reading = True
                        break
                    event_count += 1
                    if event_count > _MAX_PULL_EVENTS:
                        outcome = "invalid"
                        stop_reading = True
                        break
                    event = _parse_pull_event(raw_line)
                    if event is None:
                        outcome = "invalid"
                        stop_reading = True
                        break
                    status, is_terminal = event
                    if terminal_success:
                        # A terminal success must be the final nonempty event.
                        outcome = "invalid"
                        stop_reading = True
                        break
                    if status == "error":
                        outcome = "failed"
                        stop_reading = True
                        break
                    if is_terminal:
                        terminal_success = True
                    if (
                        on_progress is not None
                        and now - last_progress >= _PROGRESS_INTERVAL
                    ):
                        on_progress(
                            ProgressEvent(
                                action_id,
                                ActionStatus.RUNNING,
                                "ollama.download.progress",
                                elapsed_seconds=max(0.0, now - started),
                            )
                        )
                        last_progress = now
                if stop_reading:
                    break
        finally:
            stop_reader.set()
            if reader.is_alive():
                try:
                    owned_socket.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
            reader.join(timeout=_PULL_READER_SHUTDOWN_GRACE)
            if reader.is_alive():
                # Windows may not wake a blocked recv on shutdown, and close() is deferred
                # while the response still holds a makefile reference to the socket, so
                # close the underlying handle directly to abort the read.
                try:
                    socket.close(owned_socket.detach())
                except OSError:
                    pass
                reader.join(timeout=_PULL_READER_JOIN)
            reader_stopped = not reader.is_alive()
        if not reader_stopped:
            return "reader_cleanup_failed", False
        return outcome, True

    def embedding_dimension(
        self,
        endpoint: str,
        model: str,
        cancellation: CancellationToken | None = None,
    ) -> int | None:
        url = self._url(endpoint, "/api/embed")
        if url is None or not _valid_model_identity(model):
            return None
        if cancellation is not None and cancellation.is_cancelled:
            return None
        request = urllib.request.Request(
            url,
            data=json.dumps(
                {"model": model, "input": "setup_cli embedding dimension check"}
            ).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with open_without_redirect(request, timeout=_EMBED_TIMEOUT) as response:
                raw = response.read(_MAX_JSON_BYTES + 1)
            if cancellation is not None and cancellation.is_cancelled:
                return None
            if len(raw) > _MAX_JSON_BYTES:
                return None
            payload: Any = json.loads(raw)
        except urllib.error.HTTPError as error:
            error.close()
            return None
        except (
            urllib.error.URLError,
            OSError,
            TimeoutError,
            ValueError,
            TypeError,
            RecursionError,
        ):
            return None
        if cancellation is not None and cancellation.is_cancelled:
            return None
        if not isinstance(payload, dict) or payload.get("error"):
            return None
        response_model = payload.get("model")
        if response_model is not None and (
            not isinstance(response_model, str)
            or not _valid_model_identity(response_model)
            or _canonical_model(response_model) != _canonical_model(model)
        ):
            return None
        vectors = payload.get("embeddings")
        if not isinstance(vectors, list) or len(vectors) != 1:
            return None
        vector = vectors[0]
        if not isinstance(vector, list) or not vector:
            return None
        if any(not _valid_number(value) for value in vector):
            return None
        return len(vector)

    @staticmethod
    def _url(endpoint: str, path: str) -> str | None:
        safe, error = validate_loopback_http_url(endpoint)
        return None if error or safe is None else f"{safe}{path}"


def _valid_model_identity(name: str) -> bool:
    return (
        isinstance(name, str)
        and bool(name)
        and name == name.strip()
        and len(name) <= 256
        and not any(
            char.isspace() or ord(char) < 32 or 127 <= ord(char) <= 159 for char in name
        )
    )


def model_identity_valid(name: str) -> bool:
    """Public narrow validation used before treating an identity as evidence."""
    return _valid_model_identity(name)


def model_list_valid(models: tuple[str, ...]) -> bool:
    """Return whether a model listing contains only unambiguous identities."""
    if not isinstance(models, tuple) or any(
        not _valid_model_identity(item) for item in models
    ):
        return False
    canonical = [_canonical_model(item) for item in models]
    return len(canonical) == len(set(canonical))


def _parse_model_list(payload: Any) -> tuple[str, ...] | None:
    if (
        not isinstance(payload, dict)
        or "error" in payload
        or payload.get("error") not in (None, "", False)
        or not isinstance(payload.get("models"), list)
    ):
        return None
    models: list[str] = []
    canonical: set[str] = set()
    for item in payload["models"]:
        if not isinstance(item, dict) or not _valid_model_identity(item.get("name")):
            return None
        name = item["name"]
        identity = _canonical_model(name)
        if identity in canonical:
            return None
        canonical.add(identity)
        models.append(name)
    return tuple(models)


def _valid_number(value: Any) -> bool:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    if isinstance(value, int):
        return abs(value) <= _MAX_NUMBER
    try:
        return math.isfinite(value)
    except (OverflowError, TypeError, ValueError):
        return False


def _valid_positive_finite(value: Any) -> bool:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    try:
        return math.isfinite(value) and value > 0
    except (OverflowError, TypeError, ValueError):
        return False


def _parse_pull_event(raw_line: bytes) -> tuple[str, bool] | None:
    try:
        item = json.loads(raw_line)
    except (ValueError, TypeError, RecursionError):
        return None
    if not isinstance(item, dict):
        return None
    if item.get("error"):
        return ("error", False) if isinstance(item.get("error"), str) else None
    status = item.get("status")
    if (
        not isinstance(status, str)
        or not status
        or status != status.strip()
        or len(status) > 256
    ):
        return None
    if any(ord(char) < 32 for char in status):
        return None
    if status == "error":
        return "error", False
    completed, total = item.get("completed"), item.get("total")
    if completed is not None and (
        isinstance(completed, bool)
        or not isinstance(completed, int)
        or completed < 0
        or completed > _MAX_NUMBER
    ):
        return None
    if total is not None and (
        isinstance(total, bool)
        or not isinstance(total, int)
        or total <= 0
        or total > _MAX_NUMBER
    ):
        return None
    if completed is not None and total is not None and completed > total:
        return None
    terminal = status == "success"
    return status, terminal


def model_is_present(models: tuple[str, ...], target: str) -> bool:
    """Compare exact Ollama identity, normalizing only omitted `:latest` tags."""
    if not _valid_model_identity(target) or not isinstance(models, tuple):
        return False
    if any(not _valid_model_identity(item) for item in models):
        return False
    return _canonical_model(target) in {_canonical_model(item) for item in models}


def _canonical_model(name: str) -> str:
    slash, colon = name.rfind("/"), name.rfind(":")
    return f"{name}:latest" if colon <= slash else name


@dataclass
class OwnedOllamaProcess:
    process: Any
    endpoint: str
    pgid: int
    registered: bool = False
    job_handle: Any = None

    def mark_registered(self, registered: bool = True) -> None:
        """Record atomic transfer to the Executor's per-run ownership table."""
        self.registered = registered
