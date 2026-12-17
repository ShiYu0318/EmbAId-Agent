"""Owned, session-scoped process lifecycle for macOS Apple Silicon."""

from __future__ import annotations

import errno
import ipaddress
import math
import os
import platform
import re
import signal
import stat
import subprocess
import threading
import time
import webbrowser
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

from setup_cli.core.http import validate_loopback_http_url
from setup_cli.installation.context import ExecutionContext
from setup_cli.runtime.models import (
    ProcessIdentityEvidence,
    ServiceHandle,
    ServiceId,
    ServiceOwnership,
    ServiceSpec,
    ServiceState,
)
from setup_cli.runtime.preflight import (
    RuntimePreflightMode,
    RuntimePreflightResult,
)

_GRACE_SECONDS = 5.0
_FORCE_SECONDS = 2.0
_POLL_INTERVAL = 0.05


class RuntimeLifecycleError(RuntimeError):
    """Safe lifecycle error with a stable code and explicit cleanup outcome."""

    def __init__(self, code: str, *, cleanup_failed: bool = False) -> None:
        super().__init__(code)
        self.code = code
        self.cleanup_failed = cleanup_failed


@dataclass(frozen=True)
class ProcessStateEvidence:
    service_id: ServiceId
    state: ServiceState
    return_code: int | None = None
    descendants_unverified: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.service_id, ServiceId):
            raise TypeError("service_id must be a ServiceId")
        if not isinstance(self.state, ServiceState):
            raise TypeError("state must be a ServiceState")
        if type(self.descendants_unverified) is not bool:
            raise TypeError("descendants_unverified must be a boolean")
        if self.return_code is not None and type(self.return_code) is not int:
            raise TypeError("return_code must be an integer or None")


@dataclass(frozen=True)
class CleanupFailure:
    service_id: ServiceId
    code: str


@dataclass(frozen=True)
class SessionCleanupReport:
    session_id: str
    cleaned: tuple[ServiceId, ...] = ()
    failures: tuple[CleanupFailure, ...] = ()

    @property
    def succeeded(self) -> bool:
        return not self.failures


@dataclass
class _OwnedProcess:
    session_id: str
    service_id: ServiceId
    process: subprocess.Popen
    process_group_id: int
    launch_spec: ServiceSpec
    identity_snapshot: tuple[int, int, int] | None = None
    identity: ProcessIdentityEvidence | None = None
    handle: ServiceHandle | None = None
    stopping: bool = False
    cleanup_failure: str | None = None


class RuntimeProcessRegistry:
    """In-memory ownership registry; entries never authorize by PID alone."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._entries: dict[tuple[str, ServiceId], _OwnedProcess] = {}
        self._completed: dict[tuple[str, ServiceId], ServiceHandle] = {}
        self._failures: dict[tuple[str, ServiceId], str] = {}

    def _reserve(
        self,
        session_id: str,
        service_id: ServiceId,
        process: subprocess.Popen,
        launch_spec: ServiceSpec,
    ) -> _OwnedProcess:
        key = (session_id, service_id)
        with self._lock:
            if key in self._entries:
                raise RuntimeLifecycleError("runtime.resource_already_registered")
            self._completed.pop(key, None)
            entry = _OwnedProcess(
                session_id, service_id, process, int(process.pid), launch_spec
            )
            self._entries[key] = entry
            return entry

    def _attach_identity(
        self,
        entry: _OwnedProcess,
        snapshot: tuple[int, int, int],
    ) -> ServiceHandle:
        with self._lock:
            key = (entry.session_id, entry.service_id)
            if self._entries.get(key) is not entry:
                raise RuntimeLifecycleError("runtime.registry_mismatch")
            if entry.identity is not None or snapshot != (
                entry.process.pid,
                entry.process_group_id,
                entry.process_group_id,
            ):
                raise RuntimeLifecycleError("runtime.process_identity_mismatch")
            identity = ProcessIdentityEvidence(
                "macos.process_group",
                _OpaqueIdentityToken(),
            )
            handle = ServiceHandle(
                entry.service_id,
                entry.session_id,
                ServiceOwnership.OWNED,
                entry.process,
                identity,
            )
            entry.identity_snapshot = snapshot
            entry.identity = identity
            entry.handle = handle
            return handle

    def _get(self, session_id: str, service_id: ServiceId) -> _OwnedProcess | None:
        with self._lock:
            return self._entries.get((session_id, service_id))

    def _get_handle(self, handle: ServiceHandle) -> _OwnedProcess | None:
        if handle.session_id is None:
            return None
        with self._lock:
            entry = self._entries.get((handle.session_id, handle.service_id))
            if entry is None or entry.handle is not handle:
                return None
            return entry

    def handles(self, session_id: str) -> tuple[ServiceHandle, ...]:
        with self._lock:
            return tuple(
                item.handle
                for item in self._entries.values()
                if item.session_id == session_id and item.handle is not None
            )

    def entries(self, session_id: str) -> tuple[_OwnedProcess, ...]:
        with self._lock:
            return tuple(
                item for item in self._entries.values() if item.session_id == session_id
            )

    def has_resources(self) -> bool:
        with self._lock:
            return bool(self._entries)

    def _record_failure(self, entry: _OwnedProcess, code: str) -> None:
        with self._lock:
            entry.cleanup_failure = code
            self._failures[(entry.session_id, entry.service_id)] = code

    def _complete(self, entry: _OwnedProcess) -> None:
        with self._lock:
            key = (entry.session_id, entry.service_id)
            if self._entries.get(key) is entry:
                del self._entries[key]
                if entry.handle is not None:
                    self._completed[key] = entry.handle
                self._failures.pop(key, None)

    def _was_completed(
        self,
        handle: ServiceHandle,
        identity: ProcessIdentityEvidence | None = None,
    ) -> bool:
        if handle.session_id is None:
            return False
        with self._lock:
            return (
                self._completed.get((handle.session_id, handle.service_id)) is handle
                and handle.identity_evidence is identity
            )

    def failure(self, session_id: str, service_id: ServiceId) -> str | None:
        with self._lock:
            return self._failures.get((session_id, service_id))


@dataclass(frozen=True)
class _OpaqueIdentityToken:
    nonce: object = field(default_factory=object, repr=False)


PreflightRevalidator = Callable[
    [RuntimePreflightResult, ServiceId, tuple[ServiceHandle, ...]],
    RuntimePreflightResult,
]
IdentityProbe = Callable[[subprocess.Popen, int], tuple[int, int, int] | None]
ProcessFactory = Callable[..., subprocess.Popen]
SignalSender = Callable[[int, int], None]
ProcessGroupProbe = Callable[[int], bool]


class MacOSRuntimeAdapter:
    """Controlled process entrypoint; caller-selected ServiceSpecs are never started."""

    name = "macos-arm64"

    def __init__(
        self,
        *,
        preflight_revalidator: PreflightRevalidator | None = None,
        process_factory: ProcessFactory | None = None,
        identity_probe: IdentityProbe | None = None,
        platform_probe: Callable[[], tuple[str, str]] | None = None,
        signal_sender: SignalSender | None = None,
        process_group_probe: ProcessGroupProbe | None = None,
        termination_signals: tuple[int | None, int | None] | None = None,
        registry: RuntimeProcessRegistry | None = None,
        graceful_timeout: float = _GRACE_SECONDS,
        force_timeout: float = _FORCE_SECONDS,
        monotonic: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._preflight_revalidator = preflight_revalidator
        self._process_factory = process_factory or subprocess.Popen
        self._identity_probe = identity_probe or _default_identity_probe
        self._platform_probe = platform_probe or _platform
        self._signal_sender = signal_sender or getattr(
            os, "killpg", _unsupported_group_signal
        )
        self._process_group_probe = process_group_probe or _process_group_exists
        self._termination_signals = termination_signals or (
            getattr(signal, "SIGTERM", None),
            getattr(signal, "SIGKILL", None),
        )
        self.registry = registry or RuntimeProcessRegistry()
        if type(graceful_timeout) not in {int, float} or type(force_timeout) not in {
            int,
            float,
        }:
            raise ValueError("shutdown timeouts must be finite positive numbers")
        try:
            graceful_value = float(graceful_timeout)
            force_value = float(force_timeout)
        except OverflowError:
            raise ValueError("shutdown timeouts must be finite") from None
        if (
            not math.isfinite(graceful_value)
            or not math.isfinite(force_value)
            or graceful_value <= 0
            or force_value <= 0
        ):
            raise ValueError("shutdown timeouts must be finite positive numbers")
        self._graceful_timeout = graceful_value
        self._force_timeout = force_value
        self._monotonic = monotonic
        self._sleep = sleep
        self._lock = threading.RLock()
        self._pending_controls: list[tuple[str, ServiceId, subprocess.Popen]] = []
        self._pending_failures: dict[int, str] = {}

    def bind_preflight_revalidator(self, revalidator: PreflightRevalidator) -> None:
        """Bind a per-session trusted revalidator before any process is registered."""
        if not callable(revalidator):
            raise TypeError("preflight revalidator must be callable")
        with self._lock:
            if self.registry.has_resources() or self._pending_controls:
                raise RuntimeLifecycleError("runtime.revalidator_bound_too_late")
            self._preflight_revalidator = revalidator

    def supports(self) -> bool:
        try:
            system, machine = self._platform_probe()
        except Exception:  # noqa: BLE001 - platform capability probes fail closed
            return False
        return system == "Darwin" and machine.casefold() in {"arm64", "aarch64"}

    def start(
        self,
        preflight: RuntimePreflightResult,
        service_id: ServiceId,
        session_id: str,
    ) -> ServiceHandle:
        """Revalidate and spawn only the matching service from an approved plan."""
        if not self.supports():
            raise RuntimeLifecycleError("runtime.platform_unsupported")
        if (
            not isinstance(preflight, RuntimePreflightResult)
            or not preflight.allowed
            or preflight.execution_context is None
            or preflight.service_plan is None
        ):
            raise RuntimeLifecycleError("runtime.preflight_required")
        if not isinstance(service_id, ServiceId):
            raise TypeError("service_id must be a ServiceId")
        if type(session_id) is not str or not session_id.strip():
            raise ValueError("session_id must be non-empty")
        context = preflight.execution_context
        plan = preflight.service_plan
        if plan.execution_context is not context:
            raise RuntimeLifecycleError("runtime.context_mismatch")
        if service_id not in plan.authorized_services:
            raise RuntimeLifecycleError("runtime.service_not_authorized")
        if (
            preflight.mode == RuntimePreflightMode.OLLAMA_DEFERRED
            and service_id != ServiceId.OLLAMA
        ):
            raise RuntimeLifecycleError("runtime.deferred_service_not_authorized")
        spec = next(
            (item for item in plan.services if item.service_id == service_id), None
        )
        if spec is None or spec.execution_context is not context:
            raise RuntimeLifecycleError("runtime.service_spec_invalid")
        with self._lock:
            if self._preflight_revalidator is None:
                raise RuntimeLifecycleError("runtime.preflight_revalidator_required")
            environment_before = context.subprocess_environment()
            try:
                fresh = self._preflight_revalidator(
                    preflight, service_id, self.registry.handles(session_id)
                )
            except KeyboardInterrupt:
                raise
            except RuntimeLifecycleError as error:
                if re.fullmatch(r"[a-z][a-z0-9_.-]*", error.code):
                    raise
                raise RuntimeLifecycleError(
                    "runtime.preflight_revalidation_failed"
                ) from None
            except Exception:  # noqa: BLE001 - do not expose injected probe errors
                raise RuntimeLifecycleError(
                    "runtime.preflight_revalidation_failed"
                ) from None
            if not self._fresh_preflight_matches(
                preflight,
                fresh,
                context,
                service_id,
            ):
                raise RuntimeLifecycleError("runtime.preflight_revalidation_failed")
            environment_after = context.subprocess_environment()
            if environment_after != environment_before:
                raise RuntimeLifecycleError("runtime.environment_changed")
            if not self._validate_launch_intent(fresh, service_id, spec, context):
                raise RuntimeLifecycleError("runtime.launch_intent_changed")
            registered = self.registry._get(session_id, service_id)
            if registered is not None:
                handle = registered.handle
                if (
                    registered.launch_spec != spec
                    or registered.launch_spec.execution_context is not context
                    or handle is None
                    or self.verify_ownership(handle) is None
                ):
                    raise RuntimeLifecycleError("runtime.ownership_unverified")
                return handle
            if any(
                pending_session == session_id and pending_service == service_id
                for pending_session, pending_service, _process in self._pending_controls
            ):
                raise RuntimeLifecycleError("runtime.cleanup_pending")
            if (
                service_id == ServiceId.OLLAMA
                and fresh.service_plan.ollama_reuse_candidate
            ):
                raise RuntimeLifecycleError("runtime.ollama_reuse_required")
            command = self._validate_command_and_cwd(spec, context)
            environment = self._process_environment(
                context, fresh, service_id, environment_after
            )
            before_spawn = getattr(self._preflight_revalidator, "before_spawn", None)
            if callable(before_spawn):
                try:
                    before_spawn(fresh, service_id, session_id)
                except KeyboardInterrupt:
                    raise
                except RuntimeLifecycleError as error:
                    if re.fullmatch(r"[a-z][a-z0-9_.-]*", error.code):
                        raise
                    raise RuntimeLifecycleError(
                        "runtime.dependency_revalidation_failed"
                    ) from None
                except Exception:  # noqa: BLE001 - preserve a safe structured result
                    raise RuntimeLifecycleError(
                        "runtime.dependency_revalidation_failed"
                    ) from None
            return self._spawn_registered(fresh, spec, session_id, command, environment)

    def verify_ownership(self, handle: ServiceHandle) -> ProcessIdentityEvidence | None:
        if not isinstance(handle, ServiceHandle):
            return None
        with self._lock:
            entry = self.registry._get_handle(handle)
            if entry is None or not self._entry_is_consistent(entry, handle):
                return None
            try:
                if entry.process.poll() is not None:
                    return None
                snapshot = self._identity_probe(entry.process, entry.process_group_id)
            except Exception:  # noqa: BLE001 - identity failures must fail closed
                return None
            if snapshot is None or snapshot != entry.identity_snapshot:
                return None
            return entry.identity

    def state(
        self, service_id: ServiceId, handle: ServiceHandle | None
    ) -> ServiceState:
        if not isinstance(service_id, ServiceId):
            return ServiceState.UNKNOWN
        if handle is None:
            return ServiceState.UNKNOWN
        if (
            not isinstance(handle, ServiceHandle)
            or handle.service_id != service_id
            or handle.session_id is None
        ):
            return ServiceState.UNKNOWN
        with self._lock:
            entry = self.registry._get_handle(handle)
            if entry is None or not self._entry_is_consistent(entry, handle):
                if self.registry._was_completed(handle, handle.identity_evidence):
                    return ServiceState.STOPPED
                return ServiceState.UNKNOWN
            if entry.stopping:
                return ServiceState.STOPPING
            try:
                return_code = entry.process.poll()
            except Exception:  # noqa: BLE001 - unknown process state is fail-closed
                return ServiceState.UNKNOWN
            if return_code is None:
                if self.verify_ownership(handle) is None:
                    return ServiceState.UNKNOWN
                return ServiceState.STARTING
            group_exists = self._process_group_probe(entry.process_group_id)
            if group_exists:
                self.registry._record_failure(entry, "runtime.descendants_unverified")
                return ServiceState.UNKNOWN
            return ServiceState.STOPPED if return_code == 0 else ServiceState.FAILED

    def process_state(self, handle: ServiceHandle) -> ProcessStateEvidence:
        state = self.state(handle.service_id, handle)
        entry = self.registry._get_handle(handle)
        if entry is None:
            return ProcessStateEvidence(handle.service_id, state)
        try:
            code = entry.process.poll()
        except Exception:  # noqa: BLE001 - avoid publishing process exception text
            return ProcessStateEvidence(handle.service_id, ServiceState.UNKNOWN)
        descendants_unknown = code is not None and self._process_group_probe(
            entry.process_group_id
        )
        if descendants_unknown:
            state = ServiceState.UNKNOWN
        return ProcessStateEvidence(handle.service_id, state, code, descendants_unknown)

    def graceful_shutdown(
        self, handle: ServiceHandle, expected_identity: ProcessIdentityEvidence
    ) -> bool:
        return self._shutdown(handle, expected_identity, force=False)

    def force_cleanup(
        self, handle: ServiceHandle, expected_identity: ProcessIdentityEvidence
    ) -> bool:
        return self._shutdown(handle, expected_identity, force=True)

    def cleanup_session(self, session_id: str) -> SessionCleanupReport:
        """Clean owned resources in reverse registration order; continue on failure."""
        if type(session_id) is not str or not session_id.strip():
            raise ValueError("session_id must be non-empty")
        cleaned: list[ServiceId] = []
        failures: list[CleanupFailure] = []
        interrupted = False
        for entry in reversed(self.registry.entries(session_id)):
            handle = entry.handle
            identity = entry.identity
            try:
                if handle is None or identity is None:
                    ok = self._cleanup_pending_entry(entry)
                else:
                    ok = self.graceful_shutdown(handle, identity)
                    if not ok:
                        ok = self.force_cleanup(handle, identity)
            except KeyboardInterrupt:
                self.registry._record_failure(entry, "runtime.shutdown_interrupted")
                ok = False
                interrupted = True
            except Exception:  # noqa: BLE001 - retain resource and continue session cleanup
                self.registry._record_failure(entry, "runtime.cleanup_failed")
                ok = False
            if ok:
                cleaned.append(entry.service_id)
            else:
                failures.append(
                    CleanupFailure(
                        entry.service_id,
                        entry.cleanup_failure or "runtime.cleanup_failed",
                    )
                )
        registered_processes = {
            id(entry.process) for entry in self.registry.entries(session_id)
        }
        for pending_session, service_id, process in tuple(self._pending_controls):
            if pending_session != session_id:
                continue
            if id(process) in registered_processes:
                continue
            deadline = self._monotonic() + self._force_timeout
            try:
                ok = _terminate_direct(process, self._force_timeout)
            except KeyboardInterrupt:
                ok = False
                interrupted = True
                self._pending_failures[id(process)] = "runtime.shutdown_interrupted"
            except Exception:  # noqa: BLE001 - retain pending control and continue
                ok = False
                self._pending_failures[id(process)] = "runtime.partial_cleanup_failed"
            if ok and self._wait_for_process_group_gone(process, process.pid, deadline):
                self._remove_pending(process)
                self._pending_failures.pop(id(process), None)
                cleaned.append(service_id)
            else:
                self._pending_failures[id(process)] = "runtime.partial_cleanup_failed"
                failures.append(
                    CleanupFailure(service_id, self._pending_failures[id(process)])
                )
        if interrupted:
            raise KeyboardInterrupt
        return SessionCleanupReport(session_id, tuple(cleaned), tuple(failures))

    def cleanup_evidence(self, session_id: str) -> tuple[ServiceId, ...]:
        """Return service IDs whose cleanup responsibility is still registered."""
        active = [entry.service_id for entry in self.registry.entries(session_id)]
        active.extend(
            service_id
            for pending_session, service_id, _process in self._pending_controls
            if pending_session == session_id
        )
        return tuple(dict.fromkeys(active))

    def open_browser(self, endpoint: str) -> bool:
        """Open only a numeric loopback HTTP endpoint supplied by the UI gate."""
        safe, error = validate_loopback_http_url(endpoint)
        if error is not None or safe is None:
            return False
        parsed = urlsplit(safe)
        if (
            parsed.scheme != "http"
            or parsed.path not in {"", "/"}
            or parsed.query
            or parsed.fragment
            or parsed.port is None
        ):
            return False
        try:
            return bool(webbrowser.open(safe, new=2, autoraise=True))
        except Exception:  # noqa: BLE001 - browser failures never affect Runtime
            return False

    def _spawn_registered(
        self,
        preflight: RuntimePreflightResult,
        spec: ServiceSpec,
        session_id: str,
        command: tuple[str, ...],
        environment: dict[str, str],
    ) -> ServiceHandle:
        process: subprocess.Popen | None = None
        entry: _OwnedProcess | None = None
        try:
            process = self._process_factory(
                command,
                cwd=spec.working_directory,
                env=environment,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                shell=False,
                start_new_session=True,
            )
            self._pending_controls.append((session_id, spec.service_id, process))
            entry = self.registry._reserve(session_id, spec.service_id, process, spec)
            snapshot = self._identity_probe(process, entry.process_group_id)
            if snapshot is None:
                raise RuntimeLifecycleError("runtime.process_identity_unverified")
            handle = self.registry._attach_identity(entry, snapshot)
            self._remove_pending(process)
            return handle
        except (KeyboardInterrupt, Exception) as error:
            if process is None:
                if isinstance(error, KeyboardInterrupt):
                    raise
                if isinstance(error, RuntimeLifecycleError):
                    raise
                raise RuntimeLifecycleError("runtime.process_start_failed") from None
            if entry is None:
                registered_entry = self.registry._get(session_id, spec.service_id)
                if registered_entry is not None and registered_entry.process is process:
                    entry = registered_entry
            try:
                deadline = self._monotonic() + self._force_timeout
                cleanup_ok = (
                    self._cleanup_pending_entry(entry)
                    if entry is not None
                    else _terminate_direct(process, self._force_timeout)
                )
            except KeyboardInterrupt:
                cleanup_ok = False
                cleanup_interrupted = True
            except Exception:  # noqa: BLE001 - retain cleanup duty on failure
                cleanup_ok = False
                cleanup_interrupted = False
            else:
                cleanup_interrupted = False
            if entry is None:
                group_gone = self._wait_for_process_group_gone(
                    process, process.pid, deadline
                )
                if cleanup_ok and group_gone:
                    self._remove_pending(process)
                else:
                    cleanup_ok = False
                if not cleanup_ok and process not in [
                    item[2] for item in self._pending_controls
                ]:
                    self._pending_controls.append(
                        (session_id, spec.service_id, process)
                    )
                if cleanup_ok:
                    self._pending_failures.pop(id(process), None)
                else:
                    self._pending_failures[id(process)] = (
                        "runtime.partial_cleanup_failed"
                    )
            if not cleanup_ok:
                if entry is not None:
                    self.registry._record_failure(
                        entry, "runtime.partial_cleanup_failed"
                    )
                code = "runtime.partial_cleanup_failed"
            elif isinstance(error, KeyboardInterrupt):
                code = "runtime.start_interrupted"
            elif isinstance(error, RuntimeLifecycleError):
                code = error.code
            else:
                code = "runtime.partial_start_failed"
            if isinstance(error, KeyboardInterrupt):
                if not cleanup_ok:
                    raise RuntimeLifecycleError(code, cleanup_failed=True) from None
                raise
            if cleanup_interrupted:
                raise KeyboardInterrupt
            raise RuntimeLifecycleError(code, cleanup_failed=not cleanup_ok) from None

    def _cleanup_pending_entry(self, entry: _OwnedProcess) -> bool:
        deadline = self._monotonic() + self._force_timeout
        ok = _terminate_direct(entry.process, self._force_timeout)
        if ok and self._finalize_if_group_gone(entry, deadline=deadline):
            self._pending_failures.pop(id(entry.process), None)
            return True
        self.registry._record_failure(entry, "runtime.partial_cleanup_failed")
        return False

    def _shutdown(
        self,
        handle: ServiceHandle,
        expected_identity: ProcessIdentityEvidence,
        *,
        force: bool,
    ) -> bool:
        if not isinstance(handle, ServiceHandle) or not isinstance(
            expected_identity, ProcessIdentityEvidence
        ):
            return False
        with self._lock:
            if handle.session_id is None:
                return False
            entry = self.registry._get_handle(handle)
            if entry is None:
                return self.registry._was_completed(handle, expected_identity)
            if expected_identity is not entry.identity:
                self.registry._record_failure(entry, "runtime.identity_mismatch")
                return False
            verified = self.verify_ownership(handle)
            if verified is None or verified is not expected_identity:
                # An exited leader is only clean when its private process group
                # is absent. Never signal an old PGID after leader reaping.
                timeout = self._force_timeout if force else self._graceful_timeout
                deadline = self._monotonic() + timeout
                if self._finalize_if_group_gone(entry, deadline=deadline):
                    return True
                self.registry._record_failure(entry, "runtime.ownership_unverified")
                return False
            try:
                entry.stopping = True
                return self._signal_and_wait(entry, force=force)
            finally:
                entry.stopping = False

    def _signal_and_wait(self, entry: _OwnedProcess, *, force: bool) -> bool:
        graceful_signal, force_signal = self._termination_signals
        sig = force_signal if force else graceful_signal
        if sig is None:
            self.registry._record_failure(entry, "runtime.signal_unsupported")
            return False
        timeout = self._force_timeout if force else self._graceful_timeout
        deadline = self._monotonic() + timeout
        try:
            self._signal_sender(entry.process_group_id, sig)
        except ProcessLookupError:
            if self._finalize_if_group_gone(entry, deadline=deadline):
                return True
            self.registry._record_failure(entry, "runtime.process_group_missing")
            return False
        except PermissionError:
            self.registry._record_failure(entry, "runtime.signal_permission_denied")
            return False
        except OSError as error:
            code = (
                "runtime.process_group_missing"
                if error.errno == errno.ESRCH
                else "runtime.signal_failed"
            )
            if self._finalize_if_group_gone(entry, deadline=deadline):
                return True
            self.registry._record_failure(entry, code)
            return False
        except KeyboardInterrupt:
            self.registry._record_failure(entry, "runtime.shutdown_interrupted")
            raise
        except Exception:  # noqa: BLE001 - arbitrary sender errors fail closed
            self.registry._record_failure(entry, "runtime.signal_failed")
            return False
        try:
            entry.process.wait(timeout=max(0.0, deadline - self._monotonic()))
        except subprocess.TimeoutExpired:
            self.registry._record_failure(
                entry,
                "runtime.force_timeout" if force else "runtime.graceful_timeout",
            )
            return False
        except InterruptedError:
            self.registry._record_failure(entry, "runtime.shutdown_interrupted")
            return False
        except OSError:
            self.registry._record_failure(entry, "runtime.wait_failed")
            return False
        except KeyboardInterrupt:
            self.registry._record_failure(entry, "runtime.shutdown_interrupted")
            raise
        except Exception:  # noqa: BLE001 - arbitrary wait errors fail closed
            self.registry._record_failure(entry, "runtime.wait_failed")
            return False
        if not self._finalize_if_group_gone(entry, deadline=deadline):
            self.registry._record_failure(entry, "runtime.descendants_unverified")
            return False
        return True

    def _finalize_if_group_gone(
        self, entry: _OwnedProcess, *, deadline: float | None = None
    ) -> bool:
        try:
            if entry.process.poll() is None:
                return False
        except Exception:  # noqa: BLE001 - no safe group signal after probe failure
            return False
        if deadline is None:
            deadline = self._monotonic()
        if not self._wait_for_process_group_gone(
            entry.process, entry.process_group_id, deadline
        ):
            return False
        self.registry._complete(entry)
        self._remove_pending(entry.process)
        return True

    def _wait_for_process_group_gone(
        self, process: subprocess.Popen, group_id: int, deadline: float
    ) -> bool:
        """Confirm an exited leader's group is absent within one fixed deadline."""
        while True:
            try:
                if process.poll() is None:
                    return False
            except Exception:  # noqa: BLE001 - unknown leader state stays owned
                return False
            try:
                group_exists = self._process_group_probe(group_id)
            except Exception:  # noqa: BLE001 - an unknown probe is never absence
                group_exists = None
            now = self._monotonic()
            if now > deadline:
                return False
            if group_exists is False:
                try:
                    return process.poll() is not None
                except Exception:  # noqa: BLE001 - unknown leader state stays owned
                    return False
            remaining = deadline - now
            if remaining <= 0:
                return False
            self._sleep(min(_POLL_INTERVAL, remaining))

    def _entry_is_consistent(self, entry: _OwnedProcess, handle: ServiceHandle) -> bool:
        return (
            entry.session_id == handle.session_id
            and entry.service_id == handle.service_id
            and entry.handle is handle
            and entry.identity is handle.identity_evidence
            and entry.process is handle.platform_control
            and entry.process.pid == entry.process_group_id
        )

    def _fresh_preflight_matches(
        self,
        previous: RuntimePreflightResult,
        fresh: RuntimePreflightResult,
        context: ExecutionContext,
        service_id: ServiceId,
    ) -> bool:
        if (
            not isinstance(fresh, RuntimePreflightResult)
            or not fresh.allowed
            or fresh.execution_context is not context
            or fresh.service_plan is None
            or fresh.service_plan.execution_context is not context
            or service_id not in fresh.service_plan.authorized_services
            or fresh is previous
            or fresh.evidence_fingerprint != previous.evidence_fingerprint
        ):
            return False
        if (
            previous.mode == RuntimePreflightMode.OLLAMA_DEFERRED
            and service_id != ServiceId.OLLAMA
            and fresh.mode != RuntimePreflightMode.FULL_STARTUP
        ):
            return False
        return not (
            fresh.mode == RuntimePreflightMode.OLLAMA_DEFERRED
            and (
                service_id != ServiceId.OLLAMA
                or fresh.service_plan.authorized_services != (ServiceId.OLLAMA,)
            )
        )

    def _validate_launch_intent(
        self,
        preflight: RuntimePreflightResult,
        service_id: ServiceId,
        original_spec: ServiceSpec,
        context: ExecutionContext,
    ) -> bool:
        plan = preflight.service_plan
        if plan is None or plan.execution_context is not context:
            return False
        approved = next(
            (item for item in plan.services if item.service_id == service_id), None
        )
        return (
            approved is not None
            and approved.service_id == original_spec.service_id
            and approved.command == original_spec.command
            and approved.working_directory == original_spec.working_directory
            and approved.endpoint == original_spec.endpoint
            and approved.dependencies == original_spec.dependencies
            and approved.required == original_spec.required
            and approved.execution_context is context
        )

    def _validate_command_and_cwd(
        self, spec: ServiceSpec, context: ExecutionContext
    ) -> tuple[str, ...]:
        expected_cwd = {
            ServiceId.OLLAMA: context.repo_root,
            ServiceId.BACKEND_API: context.repo_root / "apps" / "api",
            ServiceId.DASHBOARD: context.repo_root,
        }[spec.service_id]
        if spec.working_directory != expected_cwd or not expected_cwd.is_absolute():
            raise RuntimeLifecycleError("runtime.cwd_invalid")
        try:
            root = context.repo_root.resolve(strict=True)
            cwd = expected_cwd.resolve(strict=True)
            if not cwd.is_dir() or not cwd.is_relative_to(root):
                raise RuntimeLifecycleError("runtime.cwd_invalid")
        except OSError:
            raise RuntimeLifecycleError("runtime.cwd_unavailable") from None
        expected_executable = {
            ServiceId.OLLAMA: context.ollama_path,
            ServiceId.BACKEND_API: context.api_python_path,
            ServiceId.DASHBOARD: context.node_path,
        }[spec.service_id]
        if (
            expected_executable is None
            or not expected_executable.is_absolute()
            or Path(spec.command[0]) != expected_executable
        ):
            raise RuntimeLifecycleError("runtime.executable_mismatch")
        try:
            info = expected_executable.lstat()
            target = expected_executable.resolve(strict=True)
            target_info = target.stat()
        except OSError:
            raise RuntimeLifecycleError("runtime.executable_unavailable") from None
        if (
            not (stat.S_ISREG(info.st_mode) or stat.S_ISLNK(info.st_mode))
            or not stat.S_ISREG(target_info.st_mode)
            or not target.is_file()
            or not os.access(expected_executable, os.X_OK)
        ):
            raise RuntimeLifecycleError("runtime.executable_identity_changed")
        return spec.command

    def _process_environment(
        self,
        context: ExecutionContext,
        preflight: RuntimePreflightResult,
        service_id: ServiceId,
        environment: dict[str, str],
    ) -> dict[str, str]:
        environment = dict(environment)
        plan = preflight.service_plan
        if service_id == ServiceId.OLLAMA:
            if plan is None:
                raise RuntimeLifecycleError("runtime.preflight_required")
            existing = environment.get("OLLAMA_HOST")
            if existing is not None and not _ollama_host_matches_plan(
                existing, plan.ollama_bind_host, plan.ollama_bind_port
            ):
                raise RuntimeLifecycleError("runtime.ollama_bind_mismatch")
            environment["OLLAMA_HOST"] = plan.ollama_host_environment
        return environment

    def _remove_pending(self, process: subprocess.Popen) -> None:
        self._pending_controls[:] = [
            item for item in self._pending_controls if item[2] is not process
        ]


def _platform() -> tuple[str, str]:
    return platform.system(), platform.machine()


def _default_identity_probe(
    process: subprocess.Popen, expected_group: int
) -> tuple[int, int, int] | None:
    try:
        if process.poll() is not None:
            return None
        pid = int(process.pid)
        group = os.getpgid(pid)
        session = os.getsid(pid)
    except (OSError, TypeError, ValueError, ProcessLookupError):
        return None
    if pid <= 0 or pid != expected_group or group != expected_group or session != pid:
        return None
    return pid, group, session


def _process_group_exists(group_id: int) -> bool:
    if type(group_id) is not int or group_id <= 0:
        return False
    killpg = getattr(os, "killpg", None)
    if killpg is None:
        return True
    try:
        killpg(group_id, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError as error:
        return error.errno != errno.ESRCH
    return True


def _terminate_direct(process: subprocess.Popen, timeout: float) -> bool:
    """Clean a partial spawn through its exact Popen object, never by PID scan."""
    try:
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                if process.poll() is None:
                    process.kill()
                process.wait(timeout=min(timeout, _FORCE_SECONDS))
        return process.poll() is not None
    except Exception:  # noqa: BLE001 - cleanup failures remain explicit to caller
        return False


def _ollama_host_matches_plan(value: str, host: str, port: int) -> bool:
    if type(value) is not str or "://" in value:
        return False
    try:
        parsed = urlsplit(f"http://{value}")
        parsed_port = parsed.port
        hostname = parsed.hostname
        if (
            parsed.username is not None
            or parsed.password is not None
            or parsed.path not in {"", "/"}
            or parsed.query
            or parsed.fragment
            or parsed_port != port
            or hostname is None
        ):
            return False
        try:
            address = ipaddress.ip_address(hostname)
            canonical = address.compressed
        except ValueError:
            canonical = "127.0.0.1" if hostname.casefold() == "localhost" else ""
        return canonical == host
    except ValueError:
        return False


def _unsupported_group_signal(_group_id: int, _sig: int) -> None:
    raise OSError("process groups are unsupported on this platform")
