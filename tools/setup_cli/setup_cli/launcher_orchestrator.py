"""UI-independent Launcher startup and Setup authorization orchestration."""

from __future__ import annotations

import platform
from collections.abc import Callable, Mapping
from contextlib import suppress
from dataclasses import dataclass, field

from setup_cli.installation.context import ExecutionContext
from setup_cli.installation.models import (
    CancellationToken,
)
from setup_cli.runtime.macos import MacOSRuntimeAdapter
from setup_cli.runtime.models import (
    InstallationReadiness,
    RuntimeProgressEvent,
    RuntimeResult,
    RuntimeSessionStatus,
    ServiceId,
)
from setup_cli.runtime.readiness import (
    InstallationReadinessReport,
    evaluate_installation_readiness,
)
from setup_cli.runtime.services import RuntimeServiceCoordinator
from setup_cli.runtime.session import RuntimeSessionController
from setup_cli.runtime.setup_integration import (
    SetupAuthorization,
    SetupIntegrationResult,
    SetupIntegrationStatus,
    enter_setup_wizard,
)
from setup_cli.wizard_orchestrator import (
    WizardOutcome,
    installation_cleanup_confirmed,
    repository_root,
)

_REQUIRED = (ServiceId.OLLAMA, ServiceId.BACKEND_API, ServiceId.DASHBOARD)


@dataclass(frozen=True)
class LauncherRun:
    """Structured outcome of the pre-runtime gates and initial startup."""

    result: RuntimeResult
    controller: RuntimeSessionController | None = field(default=None, repr=False)
    readiness: InstallationReadinessReport | None = field(default=None, repr=False)
    setup: SetupIntegrationResult | None = field(default=None, repr=False)


WizardRunner = Callable[[ExecutionContext, str, CancellationToken], WizardOutcome]
SetupApproval = Callable[[InstallationReadinessReport], bool]
ReadinessObserver = Callable[[InstallationReadinessReport], None]
ProgressObserver = Callable[[RuntimeProgressEvent], None]
ControllerFactory = Callable[
    [ExecutionContext, MacOSRuntimeAdapter], RuntimeSessionController
]


class LauncherOrchestrator:
    """Apply explicit readiness/Setup policy, then delegate runtime ownership."""

    def __init__(
        self,
        *,
        context: ExecutionContext,
        wizard_runner: WizardRunner,
        readiness_evaluator: Callable[
            [ExecutionContext], InstallationReadinessReport
        ] = evaluate_installation_readiness,
        setup_revalidator: Callable[
            [ExecutionContext], InstallationReadinessReport
        ] = evaluate_installation_readiness,
        adapter_factory: Callable[[], MacOSRuntimeAdapter] = MacOSRuntimeAdapter,
        controller_factory: ControllerFactory | None = None,
        progress_observer: ProgressObserver | None = None,
        preflight_options: Mapping[str, object] | None = None,
        platform_probe: Callable[[], tuple[str, str]] | None = None,
    ) -> None:
        if not isinstance(context, ExecutionContext):
            raise TypeError("context must be an ExecutionContext")
        self.context = context
        self._wizard_runner = wizard_runner
        self._readiness_evaluator = readiness_evaluator
        self._setup_revalidator = setup_revalidator
        self._adapter_factory = adapter_factory
        self._controller_factory = controller_factory
        self._progress_observer = progress_observer
        self._preflight_options = dict(preflight_options or {})
        self._platform_probe = platform_probe or (
            lambda: (platform.system(), platform.machine())
        )

    def start(
        self,
        *,
        language: str,
        approve_setup: SetupApproval,
        cancellation: CancellationToken,
        session_id: str | None = None,
        readiness_observer: ReadinessObserver | None = None,
    ) -> LauncherRun:
        """Run preflight policy once and start one foreground Runtime session."""
        if cancellation.is_cancelled:
            return self._failed(
                InstallationReadiness.UNVERIFIED,
                "runtime.startup_cancelled",
                cancelled=True,
            )
        try:
            operating_system, architecture = self._platform_probe()
            if operating_system != "Darwin" or architecture.lower() not in {
                "arm64",
                "aarch64",
            }:
                return self._failed(
                    InstallationReadiness.UNVERIFIED, "launcher.platform_unsupported"
                )
            root = repository_root(self.context.repo_root)
            if root != self.context.repo_root:
                return self._failed(
                    InstallationReadiness.ERROR, "launcher.repository_invalid"
                )
        except KeyboardInterrupt:
            cancellation.cancel()
            return self._failed(
                InstallationReadiness.UNVERIFIED,
                "runtime.startup_cancelled",
                cancelled=True,
            )
        except Exception:  # noqa: BLE001 - keep paths and parser data out of UI
            return self._failed(
                InstallationReadiness.ERROR, "launcher.repository_invalid"
            )

        if cancellation.is_cancelled:
            return self._failed(
                InstallationReadiness.UNVERIFIED,
                "runtime.startup_cancelled",
                cancelled=True,
            )
        try:
            assessment = self._readiness_evaluator(self.context)
        except KeyboardInterrupt:
            cancellation.cancel()
            return self._failed(
                InstallationReadiness.UNVERIFIED,
                "runtime.startup_cancelled",
                cancelled=True,
            )
        except Exception:  # noqa: BLE001 - diagnostic internals are not UI text
            return self._failed(
                InstallationReadiness.ERROR, "runtime.readiness_evaluation_failed"
            )
        if (
            not isinstance(assessment, InstallationReadinessReport)
            or assessment.execution_context is not self.context
        ):
            return self._failed(
                InstallationReadiness.ERROR, "runtime.readiness_context_mismatch"
            )

        if readiness_observer is not None:
            with suppress(Exception):
                readiness_observer(assessment)
        if cancellation.is_cancelled:
            return LauncherRun(
                self._failed_result(
                    assessment.readiness,
                    "runtime.startup_cancelled",
                    cancelled=True,
                ),
                readiness=assessment,
            )

        setup_result = None
        context = self.context
        if assessment.readiness == InstallationReadiness.ERROR:
            return LauncherRun(
                self._failed_result(
                    InstallationReadiness.ERROR, "runtime.readiness_error"
                ),
                readiness=assessment,
            )
        if assessment.readiness == InstallationReadiness.NOT_READY:
            if cancellation.is_cancelled:
                return LauncherRun(
                    self._failed_result(
                        assessment.readiness,
                        "runtime.startup_cancelled",
                        cancelled=True,
                    ),
                    readiness=assessment,
                )
            try:
                approved = approve_setup(assessment)
            except KeyboardInterrupt:
                cancellation.cancel()
                return LauncherRun(
                    self._failed_result(
                        assessment.readiness,
                        "runtime.startup_cancelled",
                        cancelled=True,
                    ),
                    readiness=assessment,
                )
            if cancellation.is_cancelled:
                return LauncherRun(
                    self._failed_result(
                        assessment.readiness,
                        "runtime.startup_cancelled",
                        cancelled=True,
                    ),
                    readiness=assessment,
                )
            authorization = (
                SetupAuthorization.AUTHORIZED
                if approved
                else SetupAuthorization.DECLINED
            )
            try:
                setup_result = enter_setup_wizard(
                    assessment,
                    authorization,
                    context=context,
                    revalidate=self._setup_revalidator,
                    wizard_runner=lambda current: self._wizard_runner(
                        current, language, cancellation
                    ),
                )
            except KeyboardInterrupt:
                cancellation.cancel()
                return LauncherRun(
                    self._failed_result(
                        assessment.readiness,
                        "runtime.startup_cancelled",
                        cancelled=True,
                    ),
                    readiness=assessment,
                )
            outcome = setup_result.wizard_outcome
            if (
                outcome is not None
                and outcome.installation_result is not None
                and not installation_cleanup_confirmed(outcome.installation_result)
            ):
                return LauncherRun(
                    self._failed_result(
                        InstallationReadiness.ERROR,
                        "runtime.setup_cleanup_unconfirmed",
                    ),
                    readiness=setup_result.readiness,
                    setup=setup_result,
                )
            if setup_result.status != SetupIntegrationStatus.WIZARD_SUCCESS_READY:
                status, code = _setup_failure(setup_result.status)
                return LauncherRun(
                    self._failed_result(
                        setup_result.readiness.readiness,
                        code,
                        status=status,
                    ),
                    readiness=setup_result.readiness,
                    setup=setup_result,
                )
            context = (
                outcome.effective_context
                if outcome is not None and outcome.effective_context is not None
                else setup_result.readiness.execution_context
            )
            assessment = setup_result.readiness
        elif assessment.readiness not in {
            InstallationReadiness.READY,
            InstallationReadiness.UNVERIFIED,
        }:
            return LauncherRun(
                self._failed_result(
                    InstallationReadiness.ERROR, "runtime.readiness_error"
                ),
                readiness=assessment,
            )

        if cancellation.is_cancelled:
            return LauncherRun(
                self._failed_result(
                    assessment.readiness, "runtime.startup_cancelled", cancelled=True
                ),
                readiness=assessment,
                setup=setup_result,
            )
        controller = None
        try:
            adapter = self._adapter_factory()
            if not adapter.supports():
                return LauncherRun(
                    self._failed_result(
                        assessment.readiness, "launcher.platform_unsupported"
                    ),
                    readiness=assessment,
                    setup=setup_result,
                )
            controller = (
                self._controller_factory(context, adapter)
                if self._controller_factory is not None
                else RuntimeSessionController(
                    execution_context=context,
                    adapter=adapter,
                    readiness_evaluator=self._readiness_evaluator,
                    preflight_options=self._preflight_options,
                    coordinator_factory=lambda runtime_adapter: (
                        RuntimeServiceCoordinator(
                            adapter=runtime_adapter,
                            readiness_evaluator=self._readiness_evaluator,
                            preflight_options=self._preflight_options,
                            progress=self._safe_progress,
                        )
                    ),
                )
            )
            result = controller.start(
                session_id=session_id,
                cancelled=lambda: cancellation.is_cancelled,
            )
            return LauncherRun(result, controller, assessment, setup_result)
        except KeyboardInterrupt:
            cancellation.cancel()
            return LauncherRun(
                self._failed_result(
                    assessment.readiness, "runtime.startup_cancelled", cancelled=True
                ),
                controller,
                readiness=assessment,
                setup=setup_result,
            )
        except Exception:  # noqa: BLE001 - safe CLI boundary
            return LauncherRun(
                self._failed_result(assessment.readiness, "runtime.startup_failed"),
                controller,
                readiness=assessment,
                setup=setup_result,
            )

    @staticmethod
    def _failed_result(
        readiness: InstallationReadiness,
        code: str,
        *,
        status: RuntimeSessionStatus = RuntimeSessionStatus.FAILED,
        cancelled: bool = False,
    ) -> RuntimeResult:
        if cancelled:
            status = RuntimeSessionStatus.CANCELLED
        elif (
            status == RuntimeSessionStatus.FAILED
            and readiness == InstallationReadiness.NOT_READY
        ):
            status = RuntimeSessionStatus.INCOMPLETE
        return RuntimeResult(
            readiness,
            status,
            error_code=code,
            expected_required_services=_REQUIRED,
        )

    def _failed(
        self,
        readiness: InstallationReadiness,
        code: str,
        *,
        cancelled: bool = False,
    ) -> LauncherRun:
        status = (
            RuntimeSessionStatus.INCOMPLETE
            if code == "launcher.platform_unsupported"
            else RuntimeSessionStatus.FAILED
        )
        return LauncherRun(
            self._failed_result(
                readiness,
                code,
                status=status,
                cancelled=cancelled,
            )
        )

    def _safe_progress(self, event: RuntimeProgressEvent) -> None:
        if self._progress_observer is None:
            return
        with suppress(Exception):
            self._progress_observer(event)


def _setup_failure(
    status: SetupIntegrationStatus,
) -> tuple[RuntimeSessionStatus, str]:
    if status in {
        SetupIntegrationStatus.CANCELLED,
        SetupIntegrationStatus.WIZARD_CANCELLED,
    }:
        return RuntimeSessionStatus.CANCELLED, "runtime.startup_cancelled"
    if status in {
        SetupIntegrationStatus.DECLINED,
        SetupIntegrationStatus.AUTHORIZATION_REQUIRED,
        SetupIntegrationStatus.WIZARD_INCOMPLETE,
        SetupIntegrationStatus.WIZARD_SUCCESS_NOT_READY,
        SetupIntegrationStatus.WIZARD_SUCCESS_UNVERIFIED,
    }:
        return RuntimeSessionStatus.INCOMPLETE, "runtime.setup_incomplete"
    if status == SetupIntegrationStatus.CONTEXT_INVALID:
        return RuntimeSessionStatus.FAILED, "runtime.readiness_context_mismatch"
    if status == SetupIntegrationStatus.REVALIDATION_FAILED:
        return RuntimeSessionStatus.FAILED, "runtime.readiness_revalidation_failed"
    if status == SetupIntegrationStatus.WIZARD_SUCCESS_ERROR:
        return RuntimeSessionStatus.FAILED, "runtime.readiness_error"
    return RuntimeSessionStatus.FAILED, "runtime.setup_failed"
