"""Foreground Runtime Session lifecycle for the fixed local deployment."""

from __future__ import annotations

import threading
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from enum import StrEnum

from setup_cli.installation.context import ExecutionContext
from setup_cli.runtime.macos import CleanupFailure, MacOSRuntimeAdapter
from setup_cli.runtime.models import (
    InstallationReadiness,
    RuntimeResult,
    RuntimeSessionStatus,
    ServiceId,
    ServiceOwnership,
    ServiceResult,
    ServiceResultStatus,
    ServiceState,
)
from setup_cli.runtime.preflight import (
    RuntimePreflightResult,
    evaluate_runtime_preflight,
)
from setup_cli.runtime.readiness import (
    InstallationReadinessReport,
    evaluate_installation_readiness,
)
from setup_cli.runtime.services import (
    RuntimeServiceCoordinator,
    ServiceIntegrationReport,
)

_REQUIRED = (ServiceId.OLLAMA, ServiceId.BACKEND_API, ServiceId.DASHBOARD)


class SessionPhase(StrEnum):
    NEW = "new"
    STARTING = "starting"
    ACTIVE = "active"
    DEGRADED = "degraded"
    STOPPING = "stopping"
    STOPPED = "stopped"
    FAILED = "failed"
    CANCELLED = "cancelled"


@dataclass(frozen=True)
class RuntimeSessionSnapshot:
    public_session_id: str
    generation: int
    process_session_id: str | None
    phase: SessionPhase
    execution_context: ExecutionContext = field(repr=False, compare=False)
    approved_baseline: RuntimePreflightResult | None = field(
        default=None, repr=False, compare=False
    )
    integration: ServiceIntegrationReport | None = field(
        default=None, repr=False, compare=False
    )
    startup_evidence: ServiceIntegrationReport | None = field(
        default=None, repr=False, compare=False
    )
    result: RuntimeResult | None = None
    cleanup_obligations: tuple[ServiceId, ...] = ()


class RuntimeSessionController:
    """Serialize start, inspect, stop and explicit restart for one foreground session.

    Restart uses a new in-memory process Session ID (`<public-id>-gN`). The
    adapter registry remains generation-scoped and never transfers ownership.
    """

    def __init__(
        self,
        *,
        execution_context: ExecutionContext,
        adapter: MacOSRuntimeAdapter,
        readiness_evaluator: Callable[
            [ExecutionContext], InstallationReadinessReport
        ] = evaluate_installation_readiness,
        preflight_evaluator: Callable[..., RuntimePreflightResult] = (
            evaluate_runtime_preflight
        ),
        preflight_options: Mapping[str, object] | None = None,
        coordinator_factory: Callable[[MacOSRuntimeAdapter], RuntimeServiceCoordinator]
        | None = None,
    ) -> None:
        if not isinstance(execution_context, ExecutionContext):
            raise TypeError("execution_context must be an ExecutionContext")
        self.context = execution_context
        self.adapter = adapter
        self._readiness_evaluator = readiness_evaluator
        self._preflight_evaluator = preflight_evaluator
        self._preflight_options = dict(preflight_options or {})
        self._coordinator_factory = coordinator_factory or (
            lambda runtime_adapter: RuntimeServiceCoordinator(
                adapter=runtime_adapter,
                readiness_evaluator=self._readiness_evaluator,
                preflight_options=self._preflight_options,
            )
        )
        self._coordinator: RuntimeServiceCoordinator | None = None
        self._operation_lock = threading.Lock()
        self._public_id: str | None = None
        self._generation = 0
        self._process_session_id: str | None = None
        self._phase = SessionPhase.NEW
        self._baseline: RuntimePreflightResult | None = None
        self._startup_integration: ServiceIntegrationReport | None = None
        self._integration: ServiceIntegrationReport | None = None
        self._result: RuntimeResult | None = None
        self._cleanup_complete = False

    @property
    def snapshot(self) -> RuntimeSessionSnapshot:
        obligations = (
            self.adapter.cleanup_evidence(self._process_session_id)
            if self._process_session_id is not None
            else ()
        )
        return RuntimeSessionSnapshot(
            self._public_id or "unstarted",
            self._generation,
            self._process_session_id,
            self._phase,
            self.context,
            self._baseline,
            self._integration,
            self._startup_integration,
            self._result,
            obligations,
        )

    def start(
        self,
        *,
        session_id: str | None = None,
        cancelled: Callable[[], bool] = lambda: False,
    ) -> RuntimeResult:
        with self._operation("start"):
            if self._phase not in {
                SessionPhase.NEW,
                SessionPhase.STOPPED,
                SessionPhase.CANCELLED,
            } or (
                self._phase == SessionPhase.CANCELLED
                and self._process_session_id is not None
                and not self._cleanup_complete
            ):
                return self._result or self._incomplete(
                    "runtime.session_already_started"
                )
            self._public_id = session_id or f"launcher-{uuid.uuid4().hex}"
            self._generation = 1 if self._generation == 0 else self._generation + 1
            return self._start_generation(cancelled, establish_baseline=True)

    def inspect(
        self, *, cancelled: Callable[[], bool] = lambda: False
    ) -> RuntimeResult:
        with self._operation("inspect"):
            if (
                self._phase not in {SessionPhase.ACTIVE, SessionPhase.DEGRADED}
                or self._baseline is None
                or self._integration is None
                or self._coordinator is None
            ):
                return self._result or self._incomplete("runtime.session_not_active")
            try:
                report = self._coordinator.verify_runtime(
                    self._baseline,
                    self._startup_integration or self._integration,
                    cancelled=cancelled,
                    refresh_readiness=False,
                )
            except KeyboardInterrupt:
                report = _inspection_failure_report(
                    self._startup_integration or self._integration,
                    "runtime.startup_cancelled",
                    cancelled=True,
                )
            except Exception:  # noqa: BLE001 - keep inspection failures structured
                report = _inspection_failure_report(
                    self._startup_integration or self._integration,
                    "runtime.verification_failed",
                )
            self._integration = report
            ready = report.startup_gates_passed
            self._phase = SessionPhase.ACTIVE if ready else SessionPhase.DEGRADED
            self._result = self._aggregate(
                report,
                RuntimeSessionStatus.ACTIVE,
                runtime_ready=ready,
                error_code=report.failure_code,
            )
            return self._result

    def stop(self) -> RuntimeResult:
        with self._operation("stop"):
            return self._stop_generation()

    def restart(
        self, *, cancelled: Callable[[], bool] = lambda: False
    ) -> RuntimeResult:
        with self._operation("restart"):
            if self._phase not in {
                SessionPhase.ACTIVE,
                SessionPhase.DEGRADED,
                SessionPhase.FAILED,
                SessionPhase.CANCELLED,
            }:
                return self._result or self._incomplete(
                    "runtime.session_not_restartable"
                )
            stopped = self._stop_generation()
            if stopped.cleanup_failed or self.adapter.cleanup_evidence(
                self._process_session_id or ""
            ):
                return stopped
            if _cancellation_requested(cancelled):
                self._phase = SessionPhase.CANCELLED
                self._result = RuntimeResult(
                    stopped.readiness,
                    RuntimeSessionStatus.CANCELLED,
                    stopped.services,
                    error_code="runtime.startup_cancelled",
                    expected_required_services=_REQUIRED,
                )
                return self._result
            self._generation += 1
            return self._start_generation(cancelled, establish_baseline=False)

    def _start_generation(
        self, cancelled: Callable[[], bool], *, establish_baseline: bool
    ) -> RuntimeResult:
        process_session_id = f"{self._public_id}-g{self._generation}"
        self._process_session_id = process_session_id
        self._cleanup_complete = False
        self._startup_integration = None
        self._integration = None
        self._phase = SessionPhase.STARTING
        is_cancelled = _cancellation_requested(cancelled)
        if is_cancelled:
            return self._finish_without_start(
                InstallationReadiness.UNVERIFIED,
                RuntimeSessionStatus.CANCELLED,
                "runtime.startup_cancelled",
            )
        try:
            readiness = self._readiness_evaluator(self.context)
        except KeyboardInterrupt:
            return self._finish_without_start(
                InstallationReadiness.UNVERIFIED,
                RuntimeSessionStatus.CANCELLED,
                "runtime.startup_cancelled",
            )
        except Exception:  # noqa: BLE001 - diagnostics remain machine-readable
            return self._finish_without_start(
                InstallationReadiness.ERROR,
                RuntimeSessionStatus.FAILED,
                "runtime.readiness_evaluation_failed",
            )
        was_cancelled = _cancellation_requested(cancelled)
        if was_cancelled:
            return self._finish_without_start(
                InstallationReadiness.UNVERIFIED,
                RuntimeSessionStatus.CANCELLED,
                "runtime.startup_cancelled",
            )
        if (
            not isinstance(readiness, InstallationReadinessReport)
            or readiness.execution_context is not self.context
        ):
            return self._finish_without_start(
                InstallationReadiness.ERROR,
                RuntimeSessionStatus.FAILED,
                "runtime.readiness_context_mismatch",
            )
        if readiness.readiness in {
            InstallationReadiness.NOT_READY,
            InstallationReadiness.ERROR,
        }:
            status = (
                RuntimeSessionStatus.FAILED
                if readiness.readiness == InstallationReadiness.ERROR
                else RuntimeSessionStatus.INCOMPLETE
            )
            return self._finish_without_start(
                readiness.readiness,
                status,
                "runtime.installation_not_ready"
                if status == RuntimeSessionStatus.INCOMPLETE
                else "runtime.readiness_error",
            )
        try:
            if _cancellation_requested(cancelled):
                return self._finish_without_start(
                    readiness.readiness,
                    RuntimeSessionStatus.CANCELLED,
                    "runtime.startup_cancelled",
                )
            preflight = self._preflight_evaluator(
                self.context, readiness, **self._preflight_options
            )
        except KeyboardInterrupt:
            return self._finish_without_start(
                readiness.readiness,
                RuntimeSessionStatus.CANCELLED,
                "runtime.startup_cancelled",
            )
        except Exception:  # noqa: BLE001 - avoid raw configuration/probe errors
            return self._finish_without_start(
                readiness.readiness,
                RuntimeSessionStatus.FAILED,
                "runtime.preflight_evaluation_failed",
            )
        if _cancellation_requested(cancelled):
            return self._finish_without_start(
                readiness.readiness,
                RuntimeSessionStatus.CANCELLED,
                "runtime.startup_cancelled",
            )
        if not isinstance(preflight, RuntimePreflightResult) or not preflight.allowed:
            code = (
                preflight.blockers[0].code
                if isinstance(preflight, RuntimePreflightResult) and preflight.blockers
                else "runtime.preflight_blocked"
            )
            return self._finish_without_start(
                readiness.readiness, RuntimeSessionStatus.INCOMPLETE, code
            )
        if preflight.execution_context is not self.context:
            return self._finish_without_start(
                readiness.readiness,
                RuntimeSessionStatus.FAILED,
                "runtime.preflight_context_mismatch",
            )
        if establish_baseline:
            self._baseline = preflight
        elif (
            self._baseline is None
            or preflight.evidence_fingerprint != self._baseline.evidence_fingerprint
        ):
            return self._finish_without_start(
                readiness.readiness,
                RuntimeSessionStatus.INCOMPLETE,
                "runtime.launch_baseline_changed",
            )
        try:
            if _cancellation_requested(cancelled):
                return self._finish_without_start(
                    readiness.readiness,
                    RuntimeSessionStatus.CANCELLED,
                    "runtime.startup_cancelled",
                )
            self._coordinator = self._coordinator_factory(self.adapter)
            report = self._coordinator.start(
                preflight, process_session_id, cancelled=cancelled
            )
            self._integration = report
            if report.startup_gates_passed:
                self._startup_integration = report
                report = self._coordinator.verify_runtime(
                    preflight, report, cancelled=cancelled
                )
                self._integration = report
        except KeyboardInterrupt:
            report = self._integration
            if report is None:
                report = ServiceIntegrationReport(
                    process_session_id,
                    (),
                    readiness.readiness,
                    preflight.mode,
                    "runtime.startup_cancelled",
                    True,
                )
            else:
                report = ServiceIntegrationReport(
                    report.session_id,
                    report.services,
                    report.readiness,
                    report.preflight_mode,
                    "runtime.startup_cancelled",
                    True,
                    report.cleanup_failures,
                )
            return self._cleanup_failed_start(report, RuntimeSessionStatus.CANCELLED)
        except Exception:  # noqa: BLE001 - expose only stable internal error codes
            report = self._integration
            if report is None:
                report = ServiceIntegrationReport(
                    process_session_id,
                    (),
                    readiness.readiness,
                    preflight.mode,
                    "runtime.startup_failed",
                )
            else:
                report = ServiceIntegrationReport(
                    report.session_id,
                    report.services,
                    report.readiness,
                    report.preflight_mode,
                    "runtime.startup_failed",
                    cleanup_failures=report.cleanup_failures,
                )
            return self._cleanup_failed_start(report, RuntimeSessionStatus.FAILED)
        ready = report.startup_gates_passed
        if ready:
            self._startup_integration = report
            self._phase = SessionPhase.ACTIVE
            self._result = self._aggregate(
                report, RuntimeSessionStatus.ACTIVE, runtime_ready=True
            )
            return self._result
        status = (
            RuntimeSessionStatus.CANCELLED
            if report.cancelled
            else RuntimeSessionStatus.INCOMPLETE
            if report.readiness != InstallationReadiness.READY
            else RuntimeSessionStatus.FAILED
        )
        self._phase = (
            SessionPhase.CANCELLED
            if status == RuntimeSessionStatus.CANCELLED
            else SessionPhase.FAILED
        )
        return self._cleanup_failed_start(report, status)

    def _cleanup_failed_start(
        self,
        report: ServiceIntegrationReport,
        original_status: RuntimeSessionStatus,
    ) -> RuntimeResult:
        """Clean a failed initial generation while retaining every unresolved duty."""
        try:
            cleanup = self.adapter.cleanup_session(report.session_id)
            interrupted = False
        except KeyboardInterrupt:
            cleanup = None
            interrupted = True
        except Exception:  # noqa: BLE001 - preserve unresolved cleanup obligations
            cleanup = None
            interrupted = False
        obligations = self.adapter.cleanup_evidence(report.session_id)
        cleaned = set(cleanup.cleaned if cleanup is not None else ())
        failures = (
            {item.service_id: item.code for item in cleanup.failures}
            if cleanup is not None
            else {}
        )
        cleanup_failed = cleanup is None or not cleanup.succeeded or bool(obligations)
        services: list[ServiceResult] = []
        for item in report.services:
            if item.ownership != ServiceOwnership.OWNED:
                services.append(item)
            elif item.service_id in obligations or item.service_id in failures:
                services.append(
                    ServiceResult(
                        item.service_id,
                        ServiceResultStatus.CLEANUP_FAILED,
                        ServiceState.FAILED,
                        ServiceOwnership.OWNED,
                        item.required,
                        failures.get(
                            item.service_id,
                            "runtime.cleanup_interrupted"
                            if interrupted
                            else "runtime.cleanup_unconfirmed",
                        ),
                        item.handle,
                    )
                )
            elif (
                item.service_id in cleaned
                or (cleanup is not None and cleanup.succeeded)
                or _owned_service_is_stopped(self.adapter, item)
            ):
                services.append(
                    ServiceResult(
                        item.service_id,
                        ServiceResultStatus.STOPPED,
                        ServiceState.STOPPED,
                        ServiceOwnership.OWNED,
                        item.required,
                        item.error_code,
                        item.handle,
                    )
                )
            elif cleanup_failed:
                services.append(
                    ServiceResult(
                        item.service_id,
                        ServiceResultStatus.CLEANUP_FAILED,
                        ServiceState.FAILED,
                        ServiceOwnership.OWNED,
                        item.required,
                        failures.get(item.service_id, "runtime.cleanup_unconfirmed"),
                        item.handle,
                    )
                )
            else:
                services.append(item)
        known_ids = {item.service_id for item in services}
        handles = self.adapter.registry.handles(report.session_id)
        handles_by_id = {item.service_id: item for item in handles}
        for service_id in dict.fromkeys((*obligations, *cleaned)):
            if service_id in known_ids:
                continue
            if service_id in obligations:
                services.append(
                    ServiceResult(
                        service_id,
                        ServiceResultStatus.CLEANUP_FAILED,
                        ServiceState.FAILED,
                        ServiceOwnership.OWNED,
                        error_code=failures.get(
                            service_id, "runtime.cleanup_unconfirmed"
                        ),
                        handle=handles_by_id.get(service_id),
                    )
                )
            else:
                services.append(
                    ServiceResult(
                        service_id,
                        ServiceResultStatus.STOPPED,
                        ServiceState.STOPPED,
                        ServiceOwnership.OWNED,
                        handle=handles_by_id.get(service_id),
                    )
                )
        cleanup_failure_ids = set(failures)
        for service_id in obligations:
            if service_id not in cleanup_failure_ids:
                failures[service_id] = (
                    "runtime.cleanup_interrupted"
                    if interrupted
                    else "runtime.cleanup_unconfirmed"
                )
        if cleanup_failed and not failures:
            owner = next(
                (
                    item.service_id
                    for item in report.services
                    if item.ownership == ServiceOwnership.OWNED
                ),
                ServiceId.OLLAMA,
            )
            failures[owner] = (
                "runtime.cleanup_interrupted"
                if interrupted
                else "runtime.cleanup_failed"
            )
        cleanup_failures = tuple(
            CleanupFailure(service_id, code) for service_id, code in failures.items()
        )
        status = RuntimeSessionStatus.FAILED if cleanup_failed else original_status
        self._phase = (
            SessionPhase.FAILED
            if status == RuntimeSessionStatus.FAILED
            else SessionPhase.CANCELLED
            if status == RuntimeSessionStatus.CANCELLED
            else SessionPhase.FAILED
        )
        code = report.failure_code or "runtime.startup_failed"
        self._result = RuntimeResult(
            report.readiness or InstallationReadiness.UNVERIFIED,
            status,
            tuple(services),
            cleanup_failed=cleanup_failed,
            error_code=code,
            expected_required_services=_REQUIRED,
        )
        self._integration = ServiceIntegrationReport(
            report.session_id,
            tuple(services),
            report.readiness,
            report.preflight_mode,
            report.failure_code,
            report.cancelled or interrupted,
            cleanup_failures,
        )
        self._startup_integration = None
        self._cleanup_complete = not cleanup_failed
        return self._result

    def _stop_generation(self) -> RuntimeResult:
        if self._process_session_id is None:
            self._phase = SessionPhase.STOPPED
            self._result = RuntimeResult(
                InstallationReadiness.UNVERIFIED,
                RuntimeSessionStatus.COMPLETED,
                expected_required_services=_REQUIRED,
            )
            return self._result
        if self._phase == SessionPhase.STOPPED:
            return self._result or RuntimeResult(
                InstallationReadiness.UNVERIFIED,
                RuntimeSessionStatus.COMPLETED,
                expected_required_services=_REQUIRED,
            )
        if self._cleanup_complete:
            return self._result or RuntimeResult(
                InstallationReadiness.UNVERIFIED,
                RuntimeSessionStatus.COMPLETED,
                expected_required_services=_REQUIRED,
            )
        historical_failure_code = (
            self._integration.failure_code if self._integration is not None else None
        )
        self._phase = SessionPhase.STOPPING
        if self._result is not None:
            self._result = RuntimeResult(
                self._result.readiness,
                self._result.session_status,
                self._result.services,
                runtime_ready=False,
                cleanup_failed=self._result.cleanup_failed,
                error_code=self._result.error_code,
                expected_required_services=_REQUIRED,
            )
        if self._integration is not None:
            stopping_services = tuple(
                ServiceResult(
                    item.service_id,
                    ServiceResultStatus.INCOMPLETE,
                    ServiceState.STOPPING,
                    item.ownership,
                    item.required,
                    "runtime.session_stopping",
                    item.handle,
                )
                if item.ownership == ServiceOwnership.OWNED and item.handle is not None
                else item
                for item in self._integration.services
            )
            self._integration = ServiceIntegrationReport(
                self._integration.session_id,
                stopping_services,
                self._integration.readiness,
                self._integration.preflight_mode,
                "runtime.session_stopping",
                self._integration.cancelled,
                self._integration.cleanup_failures,
            )
        session_id = self._process_session_id
        interrupted = False
        try:
            cleanup = self.adapter.cleanup_session(session_id)
        except KeyboardInterrupt:
            cleanup = None
            interrupted = True
        except Exception:  # noqa: BLE001 - retain structured unresolved duties
            cleanup = None
        obligations = self.adapter.cleanup_evidence(session_id)
        cleanup_failed = cleanup is None or not cleanup.succeeded or bool(obligations)
        previous_result = self._result
        services = list(
            previous_result.services
            if previous_result is not None
            else self._integration.services
            if self._integration
            else ()
        )
        cleaned = set(cleanup.cleaned if cleanup is not None else ())
        failures = (
            {item.service_id: item.code for item in cleanup.failures}
            if cleanup is not None
            else {}
        )
        for service_id in obligations:
            failures.setdefault(
                service_id,
                "runtime.cleanup_interrupted"
                if interrupted
                else "runtime.cleanup_unconfirmed",
            )
        if cleanup_failed and not failures:
            owner = next(
                (
                    item.service_id
                    for item in services
                    if item.ownership == ServiceOwnership.OWNED
                ),
                ServiceId.OLLAMA,
            )
            failures[owner] = (
                "runtime.cleanup_interrupted"
                if interrupted
                else "runtime.cleanup_failed"
            )
        for index, item in enumerate(services):
            if item.ownership != ServiceOwnership.OWNED:
                continue
            if item.service_id in failures or item.service_id in obligations:
                services[index] = ServiceResult(
                    item.service_id,
                    ServiceResultStatus.CLEANUP_FAILED,
                    ServiceState.FAILED,
                    ServiceOwnership.OWNED,
                    item.required,
                    failures.get(item.service_id, "runtime.cleanup_unconfirmed"),
                    item.handle,
                )
            elif item.service_id in cleaned or (
                cleanup is not None
                and cleanup.succeeded
                and item.service_id not in obligations
            ):
                services[index] = ServiceResult(
                    item.service_id,
                    ServiceResultStatus.STOPPED,
                    ServiceState.STOPPED,
                    ServiceOwnership.OWNED,
                    item.required,
                    item.error_code,
                    item.handle,
                )
        known = {item.service_id for item in services}
        handles = {
            item.service_id: item for item in self.adapter.registry.handles(session_id)
        }
        for service_id in dict.fromkeys((*cleaned, *obligations)):
            if service_id in known:
                continue
            if service_id in obligations:
                services.append(
                    ServiceResult(
                        service_id,
                        ServiceResultStatus.CLEANUP_FAILED,
                        ServiceState.FAILED,
                        ServiceOwnership.OWNED,
                        error_code=failures.get(
                            service_id, "runtime.cleanup_unconfirmed"
                        ),
                        handle=handles.get(service_id),
                    )
                )
            else:
                services.append(
                    ServiceResult(
                        service_id,
                        ServiceResultStatus.STOPPED,
                        ServiceState.STOPPED,
                        ServiceOwnership.OWNED,
                        handle=handles.get(service_id),
                    )
                )
        prior_status = previous_result.session_status if previous_result else None
        status = (
            RuntimeSessionStatus.FAILED
            if cleanup_failed
            else prior_status
            if prior_status
            in {
                RuntimeSessionStatus.FAILED,
                RuntimeSessionStatus.INCOMPLETE,
                RuntimeSessionStatus.CANCELLED,
            }
            else RuntimeSessionStatus.COMPLETED
        )
        self._phase = (
            SessionPhase.FAILED
            if status == RuntimeSessionStatus.FAILED
            else SessionPhase.CANCELLED
            if status == RuntimeSessionStatus.CANCELLED
            else SessionPhase.STOPPED
        )
        readiness = (
            self._result.readiness if self._result else InstallationReadiness.UNVERIFIED
        )
        self._result = RuntimeResult(
            readiness,
            status,
            tuple(services),
            cleanup_failed=cleanup_failed,
            error_code=(
                previous_result.error_code
                if previous_result is not None and previous_result.error_code
                else "runtime.cleanup_failed"
                if cleanup_failed
                else None
            ),
            expected_required_services=_REQUIRED,
        )
        if self._integration is not None:
            cleanup_failures = tuple(
                CleanupFailure(service_id, code)
                for service_id, code in failures.items()
            )
            self._integration = ServiceIntegrationReport(
                self._integration.session_id,
                tuple(services),
                self._integration.readiness,
                self._integration.preflight_mode,
                historical_failure_code
                if historical_failure_code != "runtime.session_stopping"
                else None,
                self._integration.cancelled or interrupted,
                cleanup_failures,
            )
        self._cleanup_complete = not cleanup_failed
        return self._result

    def _finish_without_start(
        self,
        readiness: InstallationReadiness,
        status: RuntimeSessionStatus,
        code: str,
    ) -> RuntimeResult:
        self._phase = {
            RuntimeSessionStatus.CANCELLED: SessionPhase.CANCELLED,
            RuntimeSessionStatus.INCOMPLETE: SessionPhase.FAILED,
            RuntimeSessionStatus.FAILED: SessionPhase.FAILED,
        }[status]
        self._result = RuntimeResult(
            readiness,
            status,
            error_code=code,
            expected_required_services=_REQUIRED,
        )
        self._cleanup_complete = True
        return self._result

    def _aggregate(
        self,
        report: ServiceIntegrationReport,
        status: RuntimeSessionStatus,
        *,
        runtime_ready: bool,
        cleanup_failed: bool = False,
        error_code: str | None = None,
    ) -> RuntimeResult:
        return RuntimeResult(
            report.readiness or InstallationReadiness.UNVERIFIED,
            status,
            report.services,
            runtime_ready,
            cleanup_failed,
            error_code,
            _REQUIRED,
        )

    def _incomplete(self, code: str) -> RuntimeResult:
        return RuntimeResult(
            InstallationReadiness.UNVERIFIED,
            RuntimeSessionStatus.INCOMPLETE,
            error_code=code,
            expected_required_services=_REQUIRED,
        )

    class _Operation:
        def __init__(self, controller: RuntimeSessionController, name: str) -> None:
            self.controller = controller
            self.name = name

        def __enter__(self):
            if not self.controller._operation_lock.acquire(blocking=False):
                raise RuntimeError("runtime.operation_already_in_progress")
            return self

        def __exit__(self, *_exc):
            self.controller._operation_lock.release()

    def _operation(self, name: str):
        return self._Operation(self, name)


def _inspection_failure_report(
    integration: ServiceIntegrationReport,
    code: str,
    *,
    cancelled: bool = False,
) -> ServiceIntegrationReport:
    """Mark current evidence unknown while retaining historical handles."""
    services = tuple(
        ServiceResult(
            item.service_id,
            ServiceResultStatus.INCOMPLETE,
            ServiceState.UNKNOWN,
            item.ownership,
            item.required,
            code,
            item.handle,
        )
        if item.required
        else item
        for item in integration.services
    )
    return ServiceIntegrationReport(
        integration.session_id,
        services,
        integration.readiness,
        integration.preflight_mode,
        code,
        cancelled,
        integration.cleanup_failures,
    )


def _cancellation_requested(cancelled: Callable[[], bool]) -> bool:
    try:
        return bool(cancelled())
    except KeyboardInterrupt:
        return True
    except Exception:  # noqa: BLE001 - failed cancellation probe fails closed
        return True


def _owned_service_is_stopped(
    adapter: MacOSRuntimeAdapter, item: ServiceResult
) -> bool:
    if item.ownership != ServiceOwnership.OWNED or item.handle is None:
        return False
    try:
        return adapter.state(item.service_id, item.handle) == ServiceState.STOPPED
    except Exception:  # noqa: BLE001 - state uncertainty retains cleanup responsibility
        return False
