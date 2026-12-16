"""Bounded, UI-independent startup gates for the fixed local service plan."""

from __future__ import annotations

import ipaddress
import json
import math
import os
import re
import subprocess
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from urllib.parse import urlsplit

from setup_cli.core.http import open_without_redirect, validate_loopback_http_url
from setup_cli.installation.context import ExecutionContext
from setup_cli.installation.ollama import OllamaHTTPClient, OllamaResponse
from setup_cli.providers.ollama import canonical_model_name
from setup_cli.runtime.macos import (
    CleanupFailure,
    MacOSRuntimeAdapter,
    RuntimeLifecycleError,
    SessionCleanupReport,
)
from setup_cli.runtime.models import (
    InstallationReadiness,
    ProcessIdentityEvidence,
    RuntimeProgressEvent,
    RuntimeProgressKind,
    ServiceHandle,
    ServiceId,
    ServiceOwnership,
    ServiceResult,
    ServiceResultStatus,
    ServiceState,
)
from setup_cli.runtime.preflight import (
    EndpointEvidence,
    PortState,
    RuntimePreflightMode,
    RuntimePreflightResult,
    _evaluate_session_runtime_preflight,
)
from setup_cli.runtime.readiness import (
    InstallationReadinessReport,
    evaluate_installation_readiness,
)

_DEFAULT_STARTUP_SECONDS = 90.0
_DEFAULT_POLL_SECONDS = 0.25
_OLLAMA_TAGS_TIMEOUT = 10.0
_OLLAMA_EMBED_TIMEOUT = 30.0
_OLLAMA_EVIDENCE_TTL = 15.0
_HTTP_BODY_LIMIT = 32_768
_LFS_PID = re.compile(r"[1-9][0-9]*\Z")


@dataclass(frozen=True)
class _OllamaDimensionEvidence:
    endpoint: str
    model: str
    dimension: int
    observed_at: float
    ownership: ServiceOwnership
    session_id: str | None = None
    identity_evidence: ProcessIdentityEvidence | None = field(default=None, repr=False)


class ListenerEvidence(StrEnum):
    SESSION_OWNED = "session_owned"
    OTHER = "other"
    ABSENT = "absent"
    UNKNOWN = "unknown"


class ListenerInspector:
    """Read-only check that a listener belongs to a verified child process group."""

    def __init__(
        self,
        *,
        runner: Callable[..., subprocess.CompletedProcess] = subprocess.run,
        lsof_path: Path = Path("/usr/sbin/lsof"),
        getpgid: Callable[[int], int] | None = None,
        getsid: Callable[[int], int] | None = None,
    ) -> None:
        self._runner = runner
        self._lsof_path = lsof_path
        self._getpgid = getpgid
        self._getsid = getsid

    def inspect(
        self, endpoint: str, handle: ServiceHandle, *, timeout: float = 1.5
    ) -> ListenerEvidence:
        safe_url, error = validate_loopback_http_url(endpoint)
        if (
            error
            or safe_url is None
            or handle.ownership != ServiceOwnership.OWNED
            or type(timeout) not in {int, float}
            or not math.isfinite(timeout)
            or timeout <= 0
        ):
            return ListenerEvidence.UNKNOWN
        getpgid = self._getpgid or getattr(os, "getpgid", None)
        getsid = self._getsid or getattr(os, "getsid", None)
        if not callable(getpgid) or not callable(getsid):
            return ListenerEvidence.UNKNOWN
        process = handle.platform_control
        pid = getattr(process, "pid", None)
        if type(pid) is not int or pid <= 0:
            return ListenerEvidence.UNKNOWN
        parts = urlsplit(safe_url)
        host = parts.hostname
        port = parts.port
        if host is None or port is None:
            return ListenerEvidence.UNKNOWN
        expected_host = "127.0.0.1" if host == "localhost" else host
        try:
            expected_host = ipaddress.ip_address(expected_host).compressed
            if getpgid(pid) != pid or getsid(pid) != pid:
                return ListenerEvidence.UNKNOWN
        except (OSError, ValueError):
            return ListenerEvidence.UNKNOWN
        try:
            if not self._lsof_path.is_absolute() or not self._lsof_path.is_file():
                return ListenerEvidence.UNKNOWN
            result = self._runner(
                [
                    str(self._lsof_path),
                    "-nP",
                    "-F0pfn",
                    f"-iTCP:{port}",
                    "-sTCP:LISTEN",
                ],
                shell=False,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
                timeout=timeout,
                env={"PATH": "/usr/bin:/bin", "LC_ALL": "C"},
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            return ListenerEvidence.UNKNOWN
        if result.returncode not in {0, 1}:
            return ListenerEvidence.UNKNOWN
        listeners, malformed = _parse_lsof_listener_fields(result.stdout)
        if malformed:
            return ListenerEvidence.UNKNOWN
        if result.returncode == 1 and listeners:
            return ListenerEvidence.UNKNOWN
        if not listeners:
            return (
                ListenerEvidence.ABSENT
                if result.returncode == 1
                else ListenerEvidence.UNKNOWN
            )
        owned = True
        for listener_pid, address in listeners:
            observed_host, observed_port = _parse_listener_address(address)
            if observed_host is None or observed_port is None:
                return ListenerEvidence.UNKNOWN
            if observed_host != expected_host or observed_port != port:
                return ListenerEvidence.OTHER
            try:
                if getpgid(listener_pid) != pid or getsid(listener_pid) != pid:
                    owned = False
            except ProcessLookupError:
                return ListenerEvidence.UNKNOWN
            except OSError:
                return ListenerEvidence.UNKNOWN
        return ListenerEvidence.SESSION_OWNED if owned else ListenerEvidence.OTHER


def _parse_lsof_listener_fields(output: str) -> tuple[list[tuple[int, str]], bool]:
    if type(output) is not str:
        return [], True
    current_pid: int | None = None
    file_open = False
    listeners: list[tuple[int, str]] = []
    for token in output.split("\0"):
        if not token:
            continue
        if token.startswith("\r\n"):
            token = token[2:]
        elif token.startswith("\n"):
            token = token[1:]
        if not token:
            continue
        if "\n" in token or "\r" in token:
            return [], True
        field, value = token[0], token[1:]
        if field == "p":
            if file_open:
                return [], True
            if not _LFS_PID.fullmatch(value):
                return [], True
            current_pid = int(value)
            file_open = False
        elif field == "f":
            if current_pid is None or not value or file_open:
                return [], True
            file_open = True
        elif field == "n":
            if current_pid is None or not file_open or not value:
                return [], True
            listeners.append((current_pid, value))
            file_open = False
        else:
            return [], True
    if file_open:
        return [], True
    return listeners, False


def _parse_listener_address(value: str) -> tuple[str | None, int | None]:
    if value.startswith("["):
        closing = value.find("]")
        if closing < 0 or value[closing + 1 : closing + 2] != ":":
            return None, None
        host, port_text = value[1:closing], value[closing + 2 :]
    else:
        host, separator, port_text = value.rpartition(":")
        if not separator:
            return None, None
    try:
        address = ipaddress.ip_address(host)
        port = int(port_text)
    except ValueError:
        return None, None
    if address.is_unspecified or not address.is_loopback or not 1 <= port <= 65535:
        return None, None
    return address.compressed, port


ReadinessEvaluator = Callable[[ExecutionContext], InstallationReadinessReport]
PreflightEvaluator = Callable[..., RuntimePreflightResult]
CancellationCheck = Callable[[], bool]
HealthProbe = Callable[[str, str, float], bool | None]
ProgressCallback = Callable[[RuntimeProgressEvent], None]
DependencyGate = Callable[[RuntimePreflightResult, ServiceId], str | None]


class TrustedServicePreflightRevalidator:
    """Recollect readiness, settings, tools and ports before each owned spawn."""

    def __init__(
        self,
        *,
        context: ExecutionContext,
        session_id: str,
        baseline: RuntimePreflightResult,
        adapter: MacOSRuntimeAdapter,
        readiness_evaluator: ReadinessEvaluator = evaluate_installation_readiness,
        preflight_evaluator: PreflightEvaluator = _evaluate_session_runtime_preflight,
        listener_inspector: ListenerInspector | None = None,
        preflight_options: Mapping[str, object] | None = None,
        deadline: float | None = None,
        clock: Callable[[], float] = time.monotonic,
        cancelled: CancellationCheck = lambda: False,
    ) -> None:
        if (
            not isinstance(context, ExecutionContext)
            or not isinstance(baseline, RuntimePreflightResult)
            or not baseline.allowed
            or baseline.execution_context is not context
        ):
            raise ValueError("trusted revalidation needs a matching allowed baseline")
        self.context = context
        self.session_id = session_id
        self.baseline = baseline
        self.adapter = adapter
        self._readiness_evaluator = readiness_evaluator
        self._preflight_evaluator = preflight_evaluator
        self._listener_inspector = listener_inspector or ListenerInspector()
        self._preflight_options = dict(preflight_options or {})
        self._deadline = deadline
        self._clock = clock
        self._cancelled = cancelled
        self.latest_readiness: InstallationReadinessReport | None = None
        self._dependency_gate: DependencyGate | None = None

    def bind_dependency_gate(self, gate: DependencyGate) -> None:
        """Bind the coordinator's fresh dependency check to the final spawn boundary."""
        if not callable(gate) or self._dependency_gate is not None:
            raise RuntimeLifecycleError("runtime.dependency_gate_invalid")
        self._dependency_gate = gate

    def before_spawn(
        self,
        preflight: RuntimePreflightResult,
        service_id: ServiceId,
        session_id: str,
    ) -> None:
        """Recheck dependencies after preflight refresh and immediately before spawn."""
        self._check_boundary()
        if (
            session_id != self.session_id
            or preflight.execution_context is not self.context
            or preflight.evidence_fingerprint != self.baseline.evidence_fingerprint
            or not preflight.allowed
        ):
            raise RuntimeLifecycleError("runtime.launch_baseline_changed")
        if self._dependency_gate is not None:
            failure = self._dependency_gate(preflight, service_id)
            self._check_boundary()
            if failure is not None:
                raise RuntimeLifecycleError(failure)

    def __call__(
        self,
        previous: RuntimePreflightResult,
        service_id: ServiceId,
        handles: tuple[ServiceHandle, ...],
    ) -> RuntimePreflightResult:
        _report, fresh = self.refresh(previous, service_id, handles)
        return fresh

    def refresh(
        self,
        previous: RuntimePreflightResult,
        service_id: ServiceId,
        handles: tuple[ServiceHandle, ...],
        *,
        refresh_readiness: bool = True,
        deadline: float | None = None,
        cancelled: CancellationCheck | None = None,
    ) -> tuple[InstallationReadinessReport, RuntimePreflightResult]:
        if type(refresh_readiness) is not bool:
            raise TypeError("refresh_readiness must be a boolean")
        operation_deadline = self._deadline if deadline is None else deadline
        operation_cancelled = self._cancelled if cancelled is None else cancelled
        if operation_deadline is not None and (
            type(operation_deadline) not in {int, float}
            or not math.isfinite(operation_deadline)
        ):
            raise ValueError("deadline must be finite")
        if not callable(operation_cancelled):
            raise TypeError("cancelled must be callable")
        self._check_boundary(operation_deadline, operation_cancelled)
        if (
            previous.execution_context is not self.context
            or previous.evidence_fingerprint != self.baseline.evidence_fingerprint
            or not previous.allowed
        ):
            raise RuntimeLifecycleError("runtime.launch_baseline_changed")
        if any(
            handle.ownership != ServiceOwnership.OWNED
            or handle.session_id != self.session_id
            or self.adapter.verify_ownership(handle) is not handle.identity_evidence
            for handle in handles
        ):
            raise RuntimeLifecycleError("runtime.dependency_identity_unverified")

        if refresh_readiness:
            try:
                report = self._readiness_evaluator(self.context)
            except Exception:  # noqa: BLE001 - only expose stable readiness codes
                raise RuntimeLifecycleError(
                    "runtime.readiness_evaluation_failed"
                ) from None
            self._check_boundary(operation_deadline, operation_cancelled)
        else:
            report = self.latest_readiness
        if (
            not isinstance(report, InstallationReadinessReport)
            or report.execution_context is not self.context
        ):
            raise RuntimeLifecycleError("runtime.readiness_context_mismatch")
        if refresh_readiness:
            self.latest_readiness = report
        if report.readiness == InstallationReadiness.ERROR:
            raise RuntimeLifecycleError("runtime.readiness_error")
        if report.readiness == InstallationReadiness.NOT_READY:
            if any(
                item.state.value == "missing"
                and item.requirement_id.startswith("ollama.")
                for item in report.requirements
            ):
                raise RuntimeLifecycleError("runtime.ollama_requirement_missing")
            raise RuntimeLifecycleError("runtime.installation_not_ready")
        if report.readiness == InstallationReadiness.UNVERIFIED and any(
            item.state.value == "unverified"
            and not item.requirement_id.startswith("ollama.")
            for item in report.requirements
        ):
            raise RuntimeLifecycleError("runtime.installation_unverified")
        owned_endpoints = self._owned_endpoint_evidence(
            previous, handles, operation_deadline, operation_cancelled
        )
        self._check_boundary(operation_deadline, operation_cancelled)
        try:
            fresh = self._preflight_evaluator(
                self.context,
                report,
                session_id=self.session_id,
                owned_endpoints=owned_endpoints,
                **self._preflight_options,
            )
        except Exception:  # noqa: BLE001 - do not publish local config or tool errors
            raise RuntimeLifecycleError("runtime.preflight_evaluation_failed") from None
        self._check_boundary(operation_deadline, operation_cancelled)
        if not isinstance(fresh, RuntimePreflightResult) or not fresh.allowed:
            code = (
                fresh.blockers[0].code
                if isinstance(fresh, RuntimePreflightResult) and fresh.blockers
                else "runtime.preflight_blocked"
            )
            raise RuntimeLifecycleError(code)
        self._recheck_owned_endpoints(
            previous, handles, operation_deadline, operation_cancelled
        )
        if (
            fresh.execution_context is not self.context
            or fresh.evidence_fingerprint != self.baseline.evidence_fingerprint
            or not _same_launch_plan(self.baseline, fresh)
            or service_id not in fresh.service_plan.authorized_services
        ):
            raise RuntimeLifecycleError("runtime.launch_baseline_changed")
        return report, fresh

    def _recheck_owned_endpoints(
        self,
        previous: RuntimePreflightResult,
        handles: tuple[ServiceHandle, ...],
        deadline: float | None,
        cancelled: CancellationCheck,
    ) -> None:
        if not handles:
            return
        plan = previous.service_plan
        if plan is None:
            raise RuntimeLifecycleError("runtime.preflight_required")
        endpoints = {
            ServiceId.OLLAMA: plan.ollama_endpoint,
            ServiceId.BACKEND_API: plan.api_endpoint,
            ServiceId.DASHBOARD: plan.dashboard_endpoint,
        }
        for handle in handles:
            self._check_boundary(deadline, cancelled)
            if (
                handle.session_id != self.session_id
                or handle.ownership != ServiceOwnership.OWNED
                or not any(
                    registered is handle
                    for registered in self.adapter.registry.handles(self.session_id)
                )
                or self.adapter.verify_ownership(handle) is not handle.identity_evidence
            ):
                raise RuntimeLifecycleError("runtime.dependency_identity_unverified")
            endpoint = endpoints.get(handle.service_id)
            if endpoint is None:
                raise RuntimeLifecycleError("runtime.dependency_unknown")
            remaining = 1.5 if deadline is None else min(1.5, deadline - self._clock())
            if remaining <= 0:
                raise RuntimeLifecycleError("runtime.startup_timeout")
            listener = self._listener_inspector.inspect(
                endpoint, handle, timeout=remaining
            )
            self._check_boundary(deadline, cancelled)
            if listener != ListenerEvidence.SESSION_OWNED:
                raise RuntimeLifecycleError("runtime.owned_listener_changed")

    def _check_boundary(
        self,
        deadline: float | None = None,
        cancelled: CancellationCheck | None = None,
    ) -> None:
        operation_deadline = self._deadline if deadline is None else deadline
        operation_cancelled = self._cancelled if cancelled is None else cancelled
        if operation_cancelled():
            raise RuntimeLifecycleError("runtime.startup_cancelled")
        if operation_deadline is not None and self._clock() >= operation_deadline:
            raise RuntimeLifecycleError("runtime.startup_timeout")

    def _owned_endpoint_evidence(
        self,
        previous: RuntimePreflightResult,
        handles: tuple[ServiceHandle, ...],
        deadline: float | None,
        cancelled: CancellationCheck,
    ) -> dict[ServiceId, EndpointEvidence]:
        if previous.service_plan is None:
            return {}
        endpoints = {
            ServiceId.OLLAMA: previous.service_plan.ollama_endpoint,
            ServiceId.BACKEND_API: previous.service_plan.api_endpoint,
            ServiceId.DASHBOARD: previous.service_plan.dashboard_endpoint,
        }
        result: dict[ServiceId, EndpointEvidence] = {}
        for handle in handles:
            endpoint = endpoints.get(handle.service_id)
            if endpoint is None:
                raise RuntimeLifecycleError("runtime.dependency_unknown")
            remaining = 1.5 if deadline is None else min(1.5, deadline - self._clock())
            if remaining <= 0:
                raise RuntimeLifecycleError("runtime.startup_timeout")
            state = self._listener_inspector.inspect(
                endpoint, handle, timeout=remaining
            )
            self._check_boundary(deadline, cancelled)
            if state != ListenerEvidence.SESSION_OWNED:
                raise RuntimeLifecycleError("runtime.listener_identity_unverified")
            result[handle.service_id] = EndpointEvidence(
                handle.service_id,
                endpoint,
                PortState.SESSION_OWNED,
                "port.session_owned",
                self.session_id,
                handle,
            )
        return result


def _same_launch_plan(
    baseline: RuntimePreflightResult, fresh: RuntimePreflightResult
) -> bool:
    old = baseline.service_plan
    new = fresh.service_plan
    if old is None or new is None:
        return False
    if (
        old.execution_context is not new.execution_context
        or old.ollama_endpoint != new.ollama_endpoint
        or old.ollama_bind_host != new.ollama_bind_host
        or old.ollama_bind_port != new.ollama_bind_port
        or old.ollama_host_environment != new.ollama_host_environment
        or old.api_endpoint != new.api_endpoint
        or old.dashboard_endpoint != new.dashboard_endpoint
        or old.api_bind_host != new.api_bind_host
        or old.dashboard_bind_host != new.dashboard_bind_host
    ):
        return False
    return all(
        left.service_id == right.service_id
        and left.command == right.command
        and left.working_directory == right.working_directory
        and left.endpoint == right.endpoint
        and left.dependencies == right.dependencies
        and left.required == right.required
        and left.execution_context is right.execution_context
        for left, right in zip(old.services, new.services, strict=True)
    )


@dataclass(frozen=True)
class ServiceIntegrationReport:
    session_id: str
    services: tuple[ServiceResult, ...]
    readiness: InstallationReadiness | None
    preflight_mode: RuntimePreflightMode
    failure_code: str | None = None
    cancelled: bool = False
    cleanup_failures: tuple[CleanupFailure, ...] = ()

    def __post_init__(self) -> None:
        if type(self.session_id) is not str or not self.session_id.strip():
            raise ValueError("session_id must be non-empty")
        if type(self.services) is not tuple or any(
            not isinstance(item, ServiceResult) for item in self.services
        ):
            raise TypeError("services must contain ServiceResult values")

    @property
    def startup_gates_passed(self) -> bool:
        if (
            self.readiness != InstallationReadiness.READY
            or self.preflight_mode != RuntimePreflightMode.FULL_STARTUP
            or self.failure_code is not None
            or self.cancelled
            or self.cleanup_failures
            or tuple(item.service_id for item in self.services)
            != (ServiceId.OLLAMA, ServiceId.BACKEND_API, ServiceId.DASHBOARD)
        ):
            return False
        for item in self.services:
            if not item.required or item.state != ServiceState.HEALTHY:
                return False
            if item.service_id == ServiceId.OLLAMA:
                if item.ownership == ServiceOwnership.EXTERNAL:
                    if item.status != ServiceResultStatus.REUSED:
                        return False
                elif (
                    item.ownership != ServiceOwnership.OWNED
                    or item.status != ServiceResultStatus.STARTED
                    or item.handle is None
                    or item.handle.session_id != self.session_id
                ):
                    return False
            elif (
                item.ownership != ServiceOwnership.OWNED
                or item.status != ServiceResultStatus.STARTED
                or item.handle is None
                or item.handle.session_id != self.session_id
            ):
                return False
        return True


class RuntimeServiceCoordinator:
    """Start the fixed Ollama -> API -> Dashboard plan and stop on first failure."""

    def __init__(
        self,
        *,
        adapter: MacOSRuntimeAdapter,
        readiness_evaluator: ReadinessEvaluator = evaluate_installation_readiness,
        preflight_evaluator: PreflightEvaluator = _evaluate_session_runtime_preflight,
        ollama_client: OllamaHTTPClient | None = None,
        listener_inspector: ListenerInspector | None = None,
        health_probe: HealthProbe | None = None,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
        startup_timeout: float = _DEFAULT_STARTUP_SECONDS,
        poll_interval: float = _DEFAULT_POLL_SECONDS,
        preflight_options: Mapping[str, object] | None = None,
        progress: ProgressCallback | None = None,
    ) -> None:
        if any(
            type(value) not in {int, float} or not math.isfinite(value) or value <= 0
            for value in (startup_timeout, poll_interval)
        ):
            raise ValueError("startup time limits must be finite and positive")
        self.adapter = adapter
        self._readiness_evaluator = readiness_evaluator
        self._preflight_evaluator = preflight_evaluator
        self._ollama = ollama_client or OllamaHTTPClient()
        self._listener_inspector = listener_inspector or ListenerInspector()
        self._health_probe = health_probe or _http_health_probe
        self._clock = clock
        self._sleep = sleep
        self._startup_timeout = startup_timeout
        self._poll_interval = poll_interval
        self._preflight_options = dict(preflight_options or {})
        self._progress = progress
        self._revalidator: TrustedServicePreflightRevalidator | None = None
        self._ollama_dimension_evidence: _OllamaDimensionEvidence | None = None

    def start(
        self,
        preflight: RuntimePreflightResult,
        session_id: str,
        *,
        cancelled: CancellationCheck = lambda: False,
    ) -> ServiceIntegrationReport:
        self._ollama_dimension_evidence = None
        if (
            not isinstance(preflight, RuntimePreflightResult)
            or not preflight.allowed
            or preflight.execution_context is None
            or preflight.service_plan is None
            or type(session_id) is not str
            or not session_id.strip()
        ):
            raise ValueError("an allowed preflight and Session ID are required")
        startup_deadline = self._clock() + self._startup_timeout
        if cancelled():
            return ServiceIntegrationReport(
                session_id,
                (),
                None,
                preflight.mode,
                "runtime.startup_cancelled",
                True,
            )
        if self._clock() >= startup_deadline:
            return ServiceIntegrationReport(
                session_id,
                (),
                None,
                preflight.mode,
                "runtime.startup_timeout",
            )
        if not self.adapter.supports():
            return ServiceIntegrationReport(
                session_id,
                (_failed(ServiceId.OLLAMA, "runtime.platform_unsupported"),),
                None,
                preflight.mode,
                "runtime.platform_unsupported",
            )
        try:
            _check_startup_boundary(cancelled, startup_deadline, self._clock)
        except RuntimeLifecycleError as error:
            return ServiceIntegrationReport(
                session_id,
                (),
                None,
                preflight.mode,
                error.code,
                error.code.endswith("cancelled"),
            )
        context = preflight.execution_context
        self._revalidator = TrustedServicePreflightRevalidator(
            context=context,
            session_id=session_id,
            baseline=preflight,
            adapter=self.adapter,
            readiness_evaluator=self._readiness_evaluator,
            preflight_evaluator=self._preflight_evaluator,
            listener_inspector=self._listener_inspector,
            preflight_options=self._preflight_options,
            deadline=startup_deadline,
            clock=self._clock,
            cancelled=cancelled,
        )
        self.adapter.bind_preflight_revalidator(self._revalidator)
        results: list[ServiceResult] = []
        self._active_results: dict[ServiceId, ServiceResult] = {}
        self._revalidator.bind_dependency_gate(
            lambda fresh, service: self._verify_dependencies(
                service, session_id, fresh, startup_deadline, cancelled
            )
        )
        latest_readiness: InstallationReadinessReport | None = None
        current_service = ServiceId.OLLAMA
        try:
            self._emit(
                RuntimeProgressEvent(
                    RuntimeProgressKind.SERVICE_START,
                    "runtime.service.start",
                    ServiceId.OLLAMA,
                    ServiceState.STARTING,
                )
            )
            latest_readiness, fresh = self._revalidator.refresh(
                preflight, ServiceId.OLLAMA, self.adapter.registry.handles(session_id)
            )
            ollama_result = self._ensure_ollama(
                fresh, session_id, deadline=startup_deadline, cancelled=cancelled
            )
            results.append(ollama_result)
            self._active_results[ServiceId.OLLAMA] = ollama_result
            if ollama_result.state != ServiceState.HEALTHY:
                raise RuntimeLifecycleError(
                    ollama_result.error_code or "runtime.ollama_startup_failed"
                )

            latest_readiness, full = self._revalidator.refresh(
                fresh, ServiceId.OLLAMA, self.adapter.registry.handles(session_id)
            )
            if (
                latest_readiness.readiness != InstallationReadiness.READY
                or full.mode != RuntimePreflightMode.FULL_STARTUP
            ):
                raise RuntimeLifecycleError("runtime.installation_not_ready")
            if not _same_launch_plan(preflight, full):
                raise RuntimeLifecycleError("runtime.launch_baseline_changed")
            if ollama_result.ownership == ServiceOwnership.OWNED:
                previous_handle = ollama_result.handle
                if (
                    previous_handle is None
                    or previous_handle not in self.adapter.registry.handles(session_id)
                    or self.adapter.verify_ownership(previous_handle)
                    is not previous_handle.identity_evidence
                ):
                    raise RuntimeLifecycleError("runtime.owned_service_changed")

            current_service = ServiceId.BACKEND_API
            self._emit(
                RuntimeProgressEvent(
                    RuntimeProgressKind.SERVICE_START,
                    "runtime.service.start",
                    current_service,
                    ServiceState.STARTING,
                )
            )
            api_result = self._start_owned_http(
                full,
                current_service,
                session_id,
                path="/health",
                deadline=startup_deadline,
                cancelled=cancelled,
            )
            results.append(api_result)
            self._active_results[ServiceId.BACKEND_API] = api_result
            if api_result.state != ServiceState.HEALTHY:
                raise RuntimeLifecycleError(
                    api_result.error_code or "runtime.api_startup_failed"
                )

            current_service = ServiceId.DASHBOARD
            self._emit(
                RuntimeProgressEvent(
                    RuntimeProgressKind.SERVICE_START,
                    "runtime.service.start",
                    current_service,
                    ServiceState.STARTING,
                )
            )
            dashboard_result = self._start_owned_http(
                full,
                current_service,
                session_id,
                path="/login",
                deadline=startup_deadline,
                cancelled=cancelled,
            )
            results.append(dashboard_result)
            self._active_results[ServiceId.DASHBOARD] = dashboard_result
            if dashboard_result.state != ServiceState.HEALTHY:
                raise RuntimeLifecycleError(
                    dashboard_result.error_code or "runtime.dashboard_startup_failed"
                )
            return ServiceIntegrationReport(
                session_id,
                tuple(results),
                self._revalidator.latest_readiness.readiness
                if self._revalidator.latest_readiness is not None
                else None,
                RuntimePreflightMode.FULL_STARTUP,
            )
        except KeyboardInterrupt:
            cancelled_flag = True
            failure_code = "runtime.startup_cancelled"
        except RuntimeLifecycleError as error:
            cancelled_flag = error.code.endswith("cancelled")
            failure_code = error.code
        except Exception:  # noqa: BLE001 - keep external diagnostics private
            cancelled_flag = False
            failure_code = "runtime.service_integration_failed"

        self._append_failure_result(results, current_service, failure_code)
        try:
            cleanup = self.adapter.cleanup_session(session_id)
        except KeyboardInterrupt:
            cancelled_flag = True
            unresolved = self.adapter.cleanup_evidence(session_id)
            cleanup = SessionCleanupReport(
                session_id,
                failures=tuple(
                    CleanupFailure(service_id, "runtime.cleanup_interrupted")
                    for service_id in unresolved
                ),
            )
        except Exception:  # noqa: BLE001 - retain a structured unresolved-duty result
            unresolved = self.adapter.cleanup_evidence(session_id)
            cleanup = SessionCleanupReport(
                session_id,
                failures=tuple(
                    CleanupFailure(service_id, "runtime.cleanup_failed")
                    for service_id in unresolved
                )
                or (CleanupFailure(current_service, "runtime.cleanup_failed"),),
            )
        cleanup = _complete_cleanup_report(cleanup, results, session_id)
        results = self._apply_cleanup_failures(results, cleanup)
        return ServiceIntegrationReport(
            session_id,
            tuple(results),
            latest_readiness.readiness if latest_readiness is not None else None,
            preflight.mode,
            failure_code,
            cancelled_flag,
            cleanup.failures,
        )

    def verify_runtime(
        self,
        baseline: RuntimePreflightResult,
        integration: ServiceIntegrationReport,
        *,
        cancelled: CancellationCheck = lambda: False,
        verification_timeout: float = 45.0,
        refresh_readiness: bool = True,
    ) -> ServiceIntegrationReport:
        """Perform one fresh, bounded aggregate verification of a started generation.

        A failed live check revokes readiness but deliberately retains OWNED
        resources for an explicit Stop or Restart operation.
        """
        if (
            not isinstance(baseline, RuntimePreflightResult)
            or not isinstance(integration, ServiceIntegrationReport)
            or not integration.startup_gates_passed
            or type(refresh_readiness) is not bool
            or type(verification_timeout) not in {int, float}
            or not math.isfinite(verification_timeout)
            or verification_timeout <= 0
        ):
            raise ValueError("a started generation and finite timeout are required")
        deadline = self._clock() + verification_timeout
        session_id = integration.session_id
        self._active_results = {item.service_id: item for item in integration.services}
        services = {item.service_id: item for item in integration.services}
        observed_failure_ids: set[ServiceId] = set()
        failure: str | None = None
        readiness = integration.readiness
        try:
            if self._revalidator is None or self._revalidator.session_id != session_id:
                raise RuntimeLifecycleError("runtime.session_generation_mismatch")
            readiness_report, fresh = self._revalidator.refresh(
                baseline,
                ServiceId.DASHBOARD,
                self.adapter.registry.handles(session_id),
                refresh_readiness=refresh_readiness,
                deadline=deadline,
                cancelled=cancelled,
            )
            readiness = readiness_report.readiness
            if (
                readiness != InstallationReadiness.READY
                or fresh.mode != RuntimePreflightMode.FULL_STARTUP
                or not _same_launch_plan(baseline, fresh)
            ):
                raise RuntimeLifecycleError("runtime.launch_baseline_changed")
            for service_id in (
                ServiceId.OLLAMA,
                ServiceId.BACKEND_API,
                ServiceId.DASHBOARD,
            ):
                _check_startup_boundary(cancelled, deadline, self._clock)
                result = services.get(service_id)
                if result is None or not result.required:
                    raise RuntimeLifecycleError("runtime.required_service_missing")
                if result.ownership == ServiceOwnership.OWNED:
                    handle = result.handle
                    if (
                        handle is None
                        or handle.session_id != session_id
                        or not any(
                            registered is handle
                            for registered in self.adapter.registry.handles(session_id)
                        )
                        or self.adapter.verify_ownership(handle)
                        is not handle.identity_evidence
                        or self.adapter.state(service_id, handle)
                        not in {ServiceState.STARTING, ServiceState.HEALTHY}
                    ):
                        services[service_id] = _runtime_current_unknown(
                            result,
                            "runtime.process_identity_unverified",
                            self.adapter,
                        )
                        observed_failure_ids.add(service_id)
                        raise RuntimeLifecycleError(
                            "runtime.process_identity_unverified"
                        )
                    endpoint = _service_endpoint(fresh, service_id)
                    if (
                        endpoint is None
                        or self._listener_inspector.inspect(
                            endpoint,
                            handle,
                            timeout=min(1.5, max(0.001, deadline - self._clock())),
                        )
                        != ListenerEvidence.SESSION_OWNED
                    ):
                        services[service_id] = _runtime_current_unknown(
                            result,
                            "runtime.listener_identity_unverified",
                            self.adapter,
                        )
                        observed_failure_ids.add(service_id)
                        raise RuntimeLifecycleError(
                            "runtime.listener_identity_unverified"
                        )
                if service_id == ServiceId.OLLAMA:
                    ollama_failure = self._verify_ollama_dependency(
                        fresh, result, deadline, cancelled
                    )
                    if ollama_failure is not None:
                        services[service_id] = (
                            _runtime_current_unknown(
                                result, ollama_failure, self.adapter
                            )
                            if any(
                                marker in ollama_failure
                                for marker in ("identity", "listener", "ownership")
                            )
                            else _runtime_unhealthy(result, ollama_failure)
                        )
                        observed_failure_ids.add(service_id)
                        raise RuntimeLifecycleError(ollama_failure)
                else:
                    endpoint = _service_endpoint(fresh, service_id)
                    path = (
                        "/health" if service_id == ServiceId.BACKEND_API else "/login"
                    )
                    remaining = deadline - self._clock()
                    if endpoint is None or remaining <= 0:
                        raise RuntimeLifecycleError("runtime.startup_timeout")
                    _check_startup_boundary(cancelled, deadline, self._clock)
                    try:
                        healthy = self._health_probe(
                            endpoint, path, min(2.0, remaining)
                        )
                    except Exception:  # noqa: BLE001 - response details stay private
                        healthy = False
                    _check_startup_boundary(cancelled, deadline, self._clock)
                    if not healthy:
                        services[service_id] = _runtime_unhealthy(
                            result, "runtime.health_check_failed"
                        )
                        observed_failure_ids.add(service_id)
                        raise RuntimeLifecycleError("runtime.health_check_failed")
                    handle = result.handle
                    if (
                        handle is None
                        or self.adapter.verify_ownership(handle)
                        is not handle.identity_evidence
                        or self.adapter.state(service_id, handle)
                        not in {ServiceState.STARTING, ServiceState.HEALTHY}
                        or self._listener_inspector.inspect(
                            endpoint,
                            handle,
                            timeout=min(1.5, max(0.001, deadline - self._clock())),
                        )
                        != ListenerEvidence.SESSION_OWNED
                    ):
                        services[service_id] = _runtime_current_unknown(
                            result,
                            "runtime.listener_identity_unverified",
                            self.adapter,
                        )
                        observed_failure_ids.add(service_id)
                        raise RuntimeLifecycleError(
                            "runtime.listener_identity_unverified"
                        )
                _check_startup_boundary(cancelled, deadline, self._clock)
            return ServiceIntegrationReport(
                session_id,
                tuple(
                    services[item]
                    for item in (
                        ServiceId.OLLAMA,
                        ServiceId.BACKEND_API,
                        ServiceId.DASHBOARD,
                    )
                ),
                readiness,
                RuntimePreflightMode.FULL_STARTUP,
            )
        except KeyboardInterrupt:
            failure = "runtime.startup_cancelled"
        except RuntimeLifecycleError as error:
            failure = error.code
        except Exception:  # noqa: BLE001 - preserve structured, secret-safe outcome
            failure = "runtime.verification_failed"
        if failure is not None:
            services = {
                service_id: (
                    result
                    if service_id in observed_failure_ids
                    else _runtime_current_unknown(result, failure, self.adapter)
                )
                for service_id, result in services.items()
            }
        return ServiceIntegrationReport(
            session_id,
            tuple(
                services[item]
                for item in (
                    ServiceId.OLLAMA,
                    ServiceId.BACKEND_API,
                    ServiceId.DASHBOARD,
                )
                if item in services
            ),
            readiness,
            RuntimePreflightMode.FULL_STARTUP,
            failure_code=failure,
            cancelled=bool(failure and failure.endswith("cancelled")),
        )

    def _ensure_ollama(
        self,
        preflight: RuntimePreflightResult,
        session_id: str,
        *,
        deadline: float,
        cancelled: CancellationCheck,
    ) -> ServiceResult:
        if preflight.service_plan is None:
            return _failed(ServiceId.OLLAMA, "runtime.preflight_required")
        try:
            _check_startup_boundary(cancelled, deadline, self._clock)
        except RuntimeLifecycleError as error:
            return _failed(ServiceId.OLLAMA, error.code)
        evidence = next(
            item
            for item in preflight.endpoint_evidence
            if item.service_id == ServiceId.OLLAMA
        )
        if evidence.state == PortState.OCCUPIED:
            return self._reuse_external_ollama(preflight, deadline, cancelled)
        if evidence.state == PortState.SESSION_OWNED:
            handle = next(
                (
                    item
                    for item in self.adapter.registry.handles(session_id)
                    if item.service_id == ServiceId.OLLAMA
                ),
                None,
            )
            if handle is None or self.adapter.verify_ownership(handle) is None:
                return _failed(ServiceId.OLLAMA, "runtime.ownership_unverified")
        else:
            try:
                _check_startup_boundary(cancelled, deadline, self._clock)
                handle = self.adapter.start(preflight, ServiceId.OLLAMA, session_id)
            except RuntimeLifecycleError as error:
                return _failed(ServiceId.OLLAMA, error.code)
        try:
            healthy, code = self._wait_for_ollama(
                preflight, handle, deadline, cancelled
            )
        except KeyboardInterrupt:
            healthy, code = False, "runtime.startup_cancelled"
        return ServiceResult(
            ServiceId.OLLAMA,
            ServiceResultStatus.STARTED
            if healthy
            else ServiceResultStatus.CANCELLED
            if code == "runtime.startup_cancelled"
            else ServiceResultStatus.HEALTH_CHECK_FAILED,
            ServiceState.HEALTHY if healthy else ServiceState.UNHEALTHY,
            ServiceOwnership.OWNED,
            handle=handle,
            error_code=None if healthy else code,
        )

    def _reuse_external_ollama(
        self,
        preflight: RuntimePreflightResult,
        deadline: float,
        cancelled: CancellationCheck,
    ) -> ServiceResult:
        plan = preflight.service_plan
        report = self._revalidator.latest_readiness if self._revalidator else None
        facts = report.configuration_facts if report is not None else None
        if (
            plan is None
            or facts is None
            or facts.chat_model is None
            or facts.embedding_model is None
            or facts.embedding_dimension is None
            or facts.chat_provider != "ollama"
            or facts.embedding_provider != "ollama"
        ):
            return _failed(ServiceId.OLLAMA, "runtime.ollama_configuration_unverified")
        try:
            _check_startup_boundary(cancelled, deadline, self._clock)
        except RuntimeLifecycleError as error:
            return _failed(ServiceId.OLLAMA, error.code)
        if deadline - self._clock() < _OLLAMA_TAGS_TIMEOUT + 0.1:
            return _failed(ServiceId.OLLAMA, "runtime.startup_timeout")
        try:
            tags = self._ollama.tags(plan.ollama_endpoint)
        except Exception:  # noqa: BLE001 - do not expose external response details
            return _failed(ServiceId.OLLAMA, "runtime.ollama_probe_failed")
        try:
            _check_startup_boundary(cancelled, deadline, self._clock)
        except RuntimeLifecycleError as error:
            return _failed(ServiceId.OLLAMA, error.code)
        if tags.state != "present":
            return _failed(ServiceId.OLLAMA, "runtime.ollama_protocol_unverified")
        if not _models_match(tags, facts.chat_model, facts.embedding_model):
            return _failed(ServiceId.OLLAMA, "runtime.ollama_required_model_missing")
        try:
            _check_startup_boundary(cancelled, deadline, self._clock)
        except RuntimeLifecycleError as error:
            return _failed(ServiceId.OLLAMA, error.code)
        if deadline - self._clock() < _OLLAMA_EMBED_TIMEOUT + 0.1:
            return _failed(ServiceId.OLLAMA, "runtime.startup_timeout")
        try:
            dimension = self._ollama.embedding_dimension(
                plan.ollama_endpoint, facts.embedding_model
            )
        except Exception:  # noqa: BLE001 - do not expose provider output
            return _failed(ServiceId.OLLAMA, "runtime.ollama_dimension_probe_failed")
        try:
            _check_startup_boundary(cancelled, deadline, self._clock)
        except RuntimeLifecycleError as error:
            return _failed(ServiceId.OLLAMA, error.code)
        if dimension != facts.embedding_dimension:
            return _failed(ServiceId.OLLAMA, "runtime.ollama_dimension_mismatch")
        self._ollama_dimension_evidence = _OllamaDimensionEvidence(
            plan.ollama_endpoint,
            facts.embedding_model,
            dimension,
            self._clock(),
            ServiceOwnership.EXTERNAL,
        )
        handle = ServiceHandle(
            ServiceId.OLLAMA,
            None,
            ServiceOwnership.EXTERNAL,
        )
        return ServiceResult(
            ServiceId.OLLAMA,
            ServiceResultStatus.REUSED,
            ServiceState.HEALTHY,
            ServiceOwnership.EXTERNAL,
            handle=handle,
        )

    def _wait_for_ollama(
        self,
        preflight: RuntimePreflightResult,
        handle: ServiceHandle,
        deadline: float,
        cancelled: CancellationCheck,
    ) -> tuple[bool, str | None]:
        plan = preflight.service_plan
        report = self._revalidator.latest_readiness if self._revalidator else None
        facts = report.configuration_facts if report is not None else None
        if (
            plan is None
            or facts is None
            or facts.chat_model is None
            or facts.embedding_model is None
            or facts.embedding_dimension is None
            or facts.chat_provider != "ollama"
            or facts.embedding_provider != "ollama"
        ):
            return False, "runtime.ollama_configuration_unverified"
        while self._clock() < deadline:
            if cancelled():
                return False, "runtime.startup_cancelled"
            if self.adapter.verify_ownership(handle) is not handle.identity_evidence:
                return False, "runtime.ownership_unverified"
            if self.adapter.state(ServiceId.OLLAMA, handle) in {
                ServiceState.STOPPED,
                ServiceState.FAILED,
                ServiceState.UNKNOWN,
            }:
                return False, "runtime.process_exited"
            remaining = deadline - self._clock()
            if remaining <= 0:
                return False, "runtime.startup_timeout"
            listener = self._listener_inspector.inspect(
                plan.ollama_endpoint, handle, timeout=min(1.5, remaining)
            )
            try:
                _check_startup_boundary(cancelled, deadline, self._clock)
            except RuntimeLifecycleError as error:
                return False, error.code
            if listener == ListenerEvidence.UNKNOWN:
                return False, "runtime.listener_identity_unverified"
            if listener == ListenerEvidence.OTHER:
                return False, "runtime.listener_identity_mismatch"
            remaining = deadline - self._clock()
            if (
                listener == ListenerEvidence.SESSION_OWNED
                and remaining >= _OLLAMA_TAGS_TIMEOUT + 0.1
            ):
                try:
                    _check_startup_boundary(cancelled, deadline, self._clock)
                except RuntimeLifecycleError as error:
                    return False, error.code
                try:
                    response = self._ollama.tags(plan.ollama_endpoint)
                except Exception:  # noqa: BLE001 - keep Ollama response private
                    return False, "runtime.ollama_probe_failed"
                try:
                    _check_startup_boundary(cancelled, deadline, self._clock)
                except RuntimeLifecycleError as error:
                    return False, error.code
                if response.state == "invalid" or response.state == "occupied":
                    return False, "runtime.ollama_protocol_invalid"
                if response.state == "present":
                    if not _models_match(
                        response, facts.chat_model, facts.embedding_model
                    ):
                        return False, "runtime.ollama_required_model_missing"
                    if deadline - self._clock() < _OLLAMA_EMBED_TIMEOUT + 0.1:
                        return False, "runtime.startup_timeout"
                    try:
                        _check_startup_boundary(cancelled, deadline, self._clock)
                    except RuntimeLifecycleError as error:
                        return False, error.code
                    try:
                        dimension = self._ollama.embedding_dimension(
                            plan.ollama_endpoint, facts.embedding_model
                        )
                    except Exception:  # noqa: BLE001 - keep provider output private
                        return False, "runtime.ollama_dimension_probe_failed"
                    try:
                        _check_startup_boundary(cancelled, deadline, self._clock)
                    except RuntimeLifecycleError as error:
                        return False, error.code
                    if dimension != facts.embedding_dimension:
                        return False, "runtime.ollama_dimension_mismatch"
                    self._ollama_dimension_evidence = _OllamaDimensionEvidence(
                        plan.ollama_endpoint,
                        facts.embedding_model,
                        dimension,
                        self._clock(),
                        ServiceOwnership.OWNED,
                        handle.session_id,
                        handle.identity_evidence,
                    )
                    if self.adapter.verify_ownership(
                        handle
                    ) is not handle.identity_evidence or self.adapter.state(
                        ServiceId.OLLAMA, handle
                    ) not in {ServiceState.STARTING, ServiceState.HEALTHY}:
                        return False, "runtime.ownership_unverified"
                    final_listener = self._listener_inspector.inspect(
                        plan.ollama_endpoint,
                        handle,
                        timeout=min(1.5, max(0.001, deadline - self._clock())),
                    )
                    if final_listener != ListenerEvidence.SESSION_OWNED:
                        return False, "runtime.listener_identity_unverified"
                    try:
                        _check_startup_boundary(cancelled, deadline, self._clock)
                    except RuntimeLifecycleError as error:
                        return False, error.code
                    return True, None
            self._sleep(min(self._poll_interval, max(0.0, deadline - self._clock())))
        return False, "runtime.startup_timeout"

    def _start_owned_http(
        self,
        preflight: RuntimePreflightResult,
        service_id: ServiceId,
        session_id: str,
        *,
        path: str,
        deadline: float,
        cancelled: CancellationCheck,
    ) -> ServiceResult:
        plan = preflight.service_plan
        if plan is None or preflight.mode != RuntimePreflightMode.FULL_STARTUP:
            return _failed(service_id, "runtime.full_preflight_required")
        try:
            _check_startup_boundary(cancelled, deadline, self._clock)
        except RuntimeLifecycleError as error:
            return _failed(service_id, error.code)
        dependency_failure = self._verify_dependencies(
            service_id, session_id, preflight, deadline, cancelled
        )
        if dependency_failure is not None:
            return _failed(service_id, dependency_failure)
        try:
            _check_startup_boundary(cancelled, deadline, self._clock)
            handle = self.adapter.start(preflight, service_id, session_id)
        except RuntimeLifecycleError as error:
            return _failed(service_id, error.code)
        endpoint = (
            plan.api_endpoint
            if service_id == ServiceId.BACKEND_API
            else plan.dashboard_endpoint
        )
        try:
            healthy, code = self._wait_for_owned_http(
                service_id,
                endpoint,
                path,
                handle,
                deadline,
                cancelled,
            )
        except KeyboardInterrupt:
            healthy, code = False, "runtime.startup_cancelled"
        return ServiceResult(
            service_id,
            ServiceResultStatus.STARTED
            if healthy
            else ServiceResultStatus.CANCELLED
            if code == "runtime.startup_cancelled"
            else ServiceResultStatus.HEALTH_CHECK_FAILED,
            ServiceState.HEALTHY if healthy else ServiceState.UNHEALTHY,
            ServiceOwnership.OWNED,
            handle=handle,
            error_code=None if healthy else code,
        )

    def _wait_for_owned_http(
        self,
        service_id: ServiceId,
        endpoint: str,
        path: str,
        handle: ServiceHandle,
        deadline: float,
        cancelled: CancellationCheck,
    ) -> tuple[bool, str | None]:
        while self._clock() < deadline:
            if cancelled():
                return False, "runtime.startup_cancelled"
            if self.adapter.verify_ownership(handle) is not handle.identity_evidence:
                return False, "runtime.ownership_unverified"
            state = self.adapter.state(service_id, handle)
            if state in {
                ServiceState.STOPPED,
                ServiceState.FAILED,
                ServiceState.UNKNOWN,
            }:
                return False, "runtime.process_exited"
            remaining = deadline - self._clock()
            if remaining <= 0:
                return False, "runtime.startup_timeout"
            listener = self._listener_inspector.inspect(
                endpoint, handle, timeout=min(1.5, remaining)
            )
            try:
                _check_startup_boundary(cancelled, deadline, self._clock)
            except RuntimeLifecycleError as error:
                return False, error.code
            if listener == ListenerEvidence.UNKNOWN:
                return False, "runtime.listener_identity_unverified"
            if listener == ListenerEvidence.OTHER:
                return False, "runtime.listener_identity_mismatch"
            remaining = deadline - self._clock()
            if listener == ListenerEvidence.SESSION_OWNED and remaining > 0.05:
                try:
                    _check_startup_boundary(cancelled, deadline, self._clock)
                except RuntimeLifecycleError as error:
                    return False, error.code
                try:
                    healthy = self._health_probe(endpoint, path, min(2.0, remaining))
                except Exception:  # noqa: BLE001 - external response details stay private
                    healthy = None
                try:
                    _check_startup_boundary(cancelled, deadline, self._clock)
                except RuntimeLifecycleError as error:
                    return False, error.code
                if healthy:
                    if self.adapter.verify_ownership(
                        handle
                    ) is not handle.identity_evidence or self.adapter.state(
                        service_id, handle
                    ) not in {ServiceState.STARTING, ServiceState.HEALTHY}:
                        return False, "runtime.ownership_unverified"
                    final_listener = self._listener_inspector.inspect(
                        endpoint,
                        handle,
                        timeout=min(1.5, max(0.001, deadline - self._clock())),
                    )
                    if final_listener != ListenerEvidence.SESSION_OWNED:
                        return False, "runtime.listener_identity_unverified"
                    try:
                        _check_startup_boundary(cancelled, deadline, self._clock)
                    except RuntimeLifecycleError as error:
                        return False, error.code
                    return True, None
            remaining = deadline - self._clock()
            self._sleep(min(self._poll_interval, max(0.0, remaining)))
        return False, "runtime.startup_timeout"

    def _verify_dependencies(
        self,
        service_id: ServiceId,
        session_id: str,
        preflight: RuntimePreflightResult,
        deadline: float,
        cancelled: CancellationCheck,
    ) -> str | None:
        required = {
            ServiceId.BACKEND_API: (ServiceId.OLLAMA,),
            ServiceId.DASHBOARD: (ServiceId.OLLAMA, ServiceId.BACKEND_API),
        }.get(service_id, ())
        for dependency in required:
            try:
                _check_startup_boundary(cancelled, deadline, self._clock)
            except RuntimeLifecycleError as error:
                return error.code
            result = self._active_results.get(dependency)
            if (
                result is None
                or result.state != ServiceState.HEALTHY
                or result.required is not True
            ):
                return "runtime.dependency_not_healthy"
            if result.ownership == ServiceOwnership.OWNED:
                if (
                    result.handle is None
                    or result.handle.session_id != session_id
                    or self.adapter.verify_ownership(result.handle)
                    is not result.handle.identity_evidence
                    or self.adapter.state(dependency, result.handle)
                    not in {ServiceState.STARTING, ServiceState.HEALTHY}
                ):
                    return "runtime.dependency_identity_unverified"
                endpoint = _service_endpoint(preflight, dependency)
                if endpoint is None:
                    return "runtime.dependency_unknown"
                remaining = deadline - self._clock()
                if remaining <= 0:
                    return "runtime.startup_timeout"
                listener = self._listener_inspector.inspect(
                    endpoint, result.handle, timeout=min(1.5, remaining)
                )
                if listener != ListenerEvidence.SESSION_OWNED:
                    return "runtime.listener_identity_unverified"
            elif (
                dependency != ServiceId.OLLAMA
                or result.ownership != ServiceOwnership.EXTERNAL
            ):
                return "runtime.external_dependency_not_allowed"
            if dependency == ServiceId.OLLAMA:
                error = self._verify_ollama_dependency(
                    preflight, result, deadline, cancelled
                )
                if error is not None:
                    return error
            elif dependency == ServiceId.BACKEND_API:
                plan = preflight.service_plan
                if plan is None:
                    return "runtime.preflight_required"
                remaining = deadline - self._clock()
                if remaining <= 0:
                    return "runtime.startup_timeout"
                try:
                    _check_startup_boundary(cancelled, deadline, self._clock)
                except RuntimeLifecycleError as error:
                    return error.code
                try:
                    healthy = self._health_probe(
                        plan.api_endpoint, "/health", min(2.0, remaining)
                    )
                except Exception:  # noqa: BLE001 - keep response details private
                    healthy = None
                try:
                    _check_startup_boundary(cancelled, deadline, self._clock)
                except RuntimeLifecycleError as error:
                    return error.code
                if not healthy:
                    return "runtime.dependency_not_healthy"
                if (
                    result.handle is None
                    or self.adapter.verify_ownership(result.handle)
                    is not result.handle.identity_evidence
                    or self.adapter.state(dependency, result.handle)
                    not in {ServiceState.STARTING, ServiceState.HEALTHY}
                ):
                    return "runtime.dependency_identity_unverified"
                listener = self._listener_inspector.inspect(
                    plan.api_endpoint,
                    result.handle,
                    timeout=min(1.5, max(0.001, deadline - self._clock())),
                )
                try:
                    _check_startup_boundary(cancelled, deadline, self._clock)
                except RuntimeLifecycleError as error:
                    return error.code
                if listener != ListenerEvidence.SESSION_OWNED:
                    return "runtime.listener_identity_unverified"
        return None

    def _verify_ollama_dependency(
        self,
        preflight: RuntimePreflightResult,
        result: ServiceResult,
        deadline: float,
        cancelled: CancellationCheck,
    ) -> str | None:
        plan = preflight.service_plan
        report = self._revalidator.latest_readiness if self._revalidator else None
        facts = report.configuration_facts if report is not None else None
        if (
            plan is None
            or facts is None
            or facts.chat_model is None
            or facts.embedding_model is None
            or facts.embedding_dimension is None
        ):
            return "runtime.ollama_configuration_unverified"
        try:
            _check_startup_boundary(cancelled, deadline, self._clock)
        except RuntimeLifecycleError as error:
            return error.code
        if result.ownership == ServiceOwnership.OWNED:
            handle = result.handle
            if (
                handle is None
                or handle.session_id != self._revalidator.session_id
                or self.adapter.verify_ownership(handle) is not handle.identity_evidence
                or self.adapter.state(ServiceId.OLLAMA, handle)
                not in {ServiceState.STARTING, ServiceState.HEALTHY}
            ):
                return "runtime.dependency_identity_unverified"
            listener = self._listener_inspector.inspect(
                plan.ollama_endpoint,
                handle,
                timeout=min(1.5, max(0.001, deadline - self._clock())),
            )
            if listener != ListenerEvidence.SESSION_OWNED:
                return "runtime.listener_identity_unverified"
        elif result.ownership != ServiceOwnership.EXTERNAL:
            return "runtime.external_dependency_not_allowed"
        remaining = deadline - self._clock()
        if remaining < _OLLAMA_TAGS_TIMEOUT + 0.1:
            return "runtime.startup_timeout"
        try:
            tags = self._ollama.tags(plan.ollama_endpoint)
        except Exception:  # noqa: BLE001 - keep provider response private
            return "runtime.ollama_probe_failed"
        try:
            _check_startup_boundary(cancelled, deadline, self._clock)
        except RuntimeLifecycleError as error:
            return error.code
        if tags.state != "present" or not _models_match(
            tags, facts.chat_model, facts.embedding_model
        ):
            return "runtime.ollama_required_model_missing"
        cached = self._ollama_dimension_evidence
        if not (
            cached is not None
            and cached.endpoint == plan.ollama_endpoint
            and cached.model == facts.embedding_model
            and cached.dimension == facts.embedding_dimension
            and self._clock() - cached.observed_at <= _OLLAMA_EVIDENCE_TTL
            and (
                result.ownership == ServiceOwnership.EXTERNAL
                and cached.ownership == ServiceOwnership.EXTERNAL
                or result.ownership == ServiceOwnership.OWNED
                and cached.ownership == ServiceOwnership.OWNED
                and result.handle is not None
                and cached.session_id == result.handle.session_id
                and cached.identity_evidence is result.handle.identity_evidence
            )
        ):
            if deadline - self._clock() < _OLLAMA_EMBED_TIMEOUT + 0.1:
                return "runtime.startup_timeout"
            try:
                dimension = self._ollama.embedding_dimension(
                    plan.ollama_endpoint, facts.embedding_model
                )
            except Exception:  # noqa: BLE001 - keep provider response private
                return "runtime.ollama_dimension_probe_failed"
            try:
                _check_startup_boundary(cancelled, deadline, self._clock)
            except RuntimeLifecycleError as error:
                return error.code
            if dimension != facts.embedding_dimension:
                return "runtime.ollama_dimension_mismatch"
            self._ollama_dimension_evidence = _OllamaDimensionEvidence(
                plan.ollama_endpoint,
                facts.embedding_model,
                dimension,
                self._clock(),
                result.ownership,
                result.handle.session_id if result.handle is not None else None,
                result.handle.identity_evidence if result.handle is not None else None,
            )
        if result.ownership == ServiceOwnership.OWNED:
            handle = result.handle
            if (
                handle is None
                or self.adapter.verify_ownership(handle) is not handle.identity_evidence
                or self.adapter.state(ServiceId.OLLAMA, handle)
                not in {ServiceState.STARTING, ServiceState.HEALTHY}
            ):
                return "runtime.dependency_identity_unverified"
            listener = self._listener_inspector.inspect(
                plan.ollama_endpoint,
                handle,
                timeout=min(1.5, max(0.001, deadline - self._clock())),
            )
            if listener != ListenerEvidence.SESSION_OWNED:
                return "runtime.listener_identity_unverified"
        try:
            _check_startup_boundary(cancelled, deadline, self._clock)
        except RuntimeLifecycleError as error:
            return error.code
        return None

    def _append_failure_result(
        self, results: list[ServiceResult], service_id: ServiceId, code: str
    ) -> None:
        if results and results[-1].service_id == service_id:
            if code.endswith("cancelled"):
                current = results[-1]
                results[-1] = ServiceResult(
                    current.service_id,
                    ServiceResultStatus.CANCELLED,
                    ServiceState.UNKNOWN,
                    current.ownership,
                    current.required,
                    code,
                    current.handle,
                )
            return
        if code.endswith("cancelled"):
            results.append(
                ServiceResult(
                    service_id,
                    ServiceResultStatus.CANCELLED,
                    ServiceState.UNKNOWN,
                    error_code=code,
                )
            )
            return
        results.append(_failed(service_id, code))

    def _apply_cleanup_failures(
        self, results: list[ServiceResult], cleanup: SessionCleanupReport
    ) -> list[ServiceResult]:
        failures = {item.service_id: item.code for item in cleanup.failures}
        cleaned = set(cleanup.cleaned)
        for index, result in enumerate(results):
            if result.ownership != ServiceOwnership.OWNED or result.handle is None:
                continue
            if result.service_id in failures:
                results[index] = ServiceResult(
                    result.service_id,
                    ServiceResultStatus.CLEANUP_FAILED,
                    ServiceState.FAILED,
                    ServiceOwnership.OWNED,
                    error_code=failures[result.service_id],
                    handle=result.handle,
                )
            elif result.service_id in cleaned:
                results[index] = ServiceResult(
                    result.service_id,
                    ServiceResultStatus.STOPPED,
                    ServiceState.STOPPED,
                    ServiceOwnership.OWNED,
                    error_code=result.error_code,
                    handle=result.handle,
                )
        return results

    def _emit(self, event: RuntimeProgressEvent) -> None:
        if self._progress is not None:
            self._progress(event)


def _models_match(
    response: OllamaResponse, chat_model: str, embedding_model: str
) -> bool:
    available = {canonical_model_name(item) for item in response.models}
    return (
        canonical_model_name(chat_model) in available
        and canonical_model_name(embedding_model) in available
    )


def _complete_cleanup_report(
    cleanup: SessionCleanupReport,
    results: list[ServiceResult],
    session_id: str,
) -> SessionCleanupReport:
    if cleanup.session_id != session_id:
        return SessionCleanupReport(
            session_id,
            failures=(
                CleanupFailure(ServiceId.OLLAMA, "runtime.cleanup_session_mismatch"),
            ),
        )
    failures = list(cleanup.failures)
    accounted = set(cleanup.cleaned) | {item.service_id for item in failures}
    for result in results:
        if (
            result.ownership == ServiceOwnership.OWNED
            and result.handle is not None
            and result.handle.session_id == session_id
            and result.service_id not in accounted
        ):
            failures.append(
                CleanupFailure(result.service_id, "runtime.cleanup_unconfirmed")
            )
            accounted.add(result.service_id)
    return SessionCleanupReport(session_id, cleanup.cleaned, tuple(failures))


def _service_endpoint(
    preflight: RuntimePreflightResult, service_id: ServiceId
) -> str | None:
    plan = preflight.service_plan
    if plan is None:
        return None
    return {
        ServiceId.OLLAMA: plan.ollama_endpoint,
        ServiceId.BACKEND_API: plan.api_endpoint,
        ServiceId.DASHBOARD: plan.dashboard_endpoint,
    }.get(service_id)


def _check_startup_boundary(
    cancelled: CancellationCheck,
    deadline: float,
    clock: Callable[[], float],
) -> None:
    if cancelled():
        raise RuntimeLifecycleError("runtime.startup_cancelled")
    if clock() >= deadline:
        raise RuntimeLifecycleError("runtime.startup_timeout")


def _failed(service_id: ServiceId, error_code: str) -> ServiceResult:
    return ServiceResult(
        service_id,
        ServiceResultStatus.FAILED,
        ServiceState.FAILED,
        ServiceOwnership.UNKNOWN,
        error_code=error_code,
    )


def _runtime_unhealthy(result: ServiceResult, code: str) -> ServiceResult:
    return ServiceResult(
        result.service_id,
        ServiceResultStatus.HEALTH_CHECK_FAILED,
        ServiceState.UNHEALTHY,
        result.ownership,
        result.required,
        code,
        result.handle,
    )


def _runtime_current_unknown(
    result: ServiceResult,
    code: str,
    adapter: MacOSRuntimeAdapter,
) -> ServiceResult:
    state = ServiceState.UNKNOWN
    if result.ownership == ServiceOwnership.OWNED and result.handle is not None:
        try:
            observed = adapter.state(result.service_id, result.handle)
        except Exception:  # noqa: BLE001 - inability to inspect remains UNKNOWN
            observed = ServiceState.UNKNOWN
        if observed in {ServiceState.STOPPED, ServiceState.FAILED}:
            status = (
                ServiceResultStatus.STOPPED
                if observed == ServiceState.STOPPED
                else ServiceResultStatus.FAILED
            )
            return ServiceResult(
                result.service_id,
                status,
                observed,
                result.ownership,
                result.required,
                code,
                result.handle,
            )
        if observed == ServiceState.STOPPING:
            state = ServiceState.STOPPING
    return ServiceResult(
        result.service_id,
        ServiceResultStatus.INCOMPLETE,
        state,
        result.ownership,
        result.required,
        code,
        result.handle,
    )


def _http_health_probe(endpoint: str, path: str, timeout: float) -> bool | None:
    safe, error = validate_loopback_http_url(endpoint)
    if (
        error
        or safe is None
        or type(timeout) not in {int, float}
        or not math.isfinite(timeout)
        or timeout <= 0
    ):
        return False
    request = urllib.request.Request(f"{safe}{path}", method="GET")
    try:
        with open_without_redirect(request, timeout=timeout) as response:
            if response.status != 200:
                return False
            body = response.read(_HTTP_BODY_LIMIT + 1)
            if len(body) > _HTTP_BODY_LIMIT:
                return False
            if path == "/health":
                payload = json.loads(body)
                return isinstance(payload, dict) and payload == {"status": "ok"}
            return response.headers.get_content_type() == "text/html" and bool(body)
    except urllib.error.HTTPError:
        return False
    except (OSError, TimeoutError, urllib.error.URLError, ValueError, TypeError):
        return None
