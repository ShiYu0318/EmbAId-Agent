"""UI-independent Launcher startup and Setup authorization orchestration."""

from __future__ import annotations

import platform
import shutil
import stat
from collections.abc import Callable, Mapping
from contextlib import suppress
from dataclasses import dataclass, field, replace
from pathlib import Path

from setup_cli.core.models import Status
from setup_cli.deployments.local import _python_tool_check
from setup_cli.installation.context import (
    ExecutionContext,
    discover_repository_pnpm,
)
from setup_cli.installation.models import (
    CancellationToken,
    ExecutionContextUpdate,
)
from setup_cli.installation.requirements import read_repository_requirements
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
        context_preparer: Callable[[ExecutionContext], ExecutionContext] | None = None,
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
        self._context_preparer = context_preparer or _prepare_runtime_context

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

        try:
            context = self._context_preparer(self.context)
            if (
                not isinstance(context, ExecutionContext)
                or context.repo_root != self.context.repo_root
            ):
                raise ValueError
            self.context = context
        except Exception:  # noqa: BLE001 - selection failures must stay fail closed
            return self._failed(
                InstallationReadiness.ERROR,
                "runtime.executable_selection_failed",
            )

        if cancellation.is_cancelled:
            return self._failed(
                InstallationReadiness.UNVERIFIED,
                "runtime.startup_cancelled",
                cancelled=True,
            )
        try:
            assessment = self._readiness_evaluator(context)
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
            or assessment.execution_context is not context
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
            if setup_result.status not in {
                SetupIntegrationStatus.WIZARD_SUCCESS_READY,
                SetupIntegrationStatus.WIZARD_SUCCESS_UNVERIFIED,
            }:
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
            try:
                if assessment.execution_context is not context:
                    raise ValueError("Wizard readiness is bound to a stale context")
                prepared_context = self._context_preparer(context)
                if (
                    not isinstance(prepared_context, ExecutionContext)
                    or prepared_context.repo_root != context.repo_root
                ):
                    raise ValueError
                if prepared_context is not context:
                    context = prepared_context
                    assessment = self._readiness_evaluator(context)
                    if (
                        not isinstance(assessment, InstallationReadinessReport)
                        or assessment.execution_context is not context
                    ):
                        raise ValueError
                    setup_result = replace(setup_result, readiness=assessment)
                if assessment.readiness not in {
                    InstallationReadiness.READY,
                    InstallationReadiness.UNVERIFIED,
                }:
                    status = (
                        RuntimeSessionStatus.INCOMPLETE
                        if assessment.readiness == InstallationReadiness.NOT_READY
                        else RuntimeSessionStatus.FAILED
                    )
                    return LauncherRun(
                        self._failed_result(
                            assessment.readiness,
                            "runtime.readiness_error"
                            if status == RuntimeSessionStatus.FAILED
                            else "runtime.installation_not_ready",
                            status=status,
                        ),
                        readiness=assessment,
                        setup=setup_result,
                    )
                self.context = context
            except Exception:  # noqa: BLE001 - retain structured Wizard boundary
                return LauncherRun(
                    self._failed_result(
                        InstallationReadiness.ERROR,
                        "runtime.executable_selection_failed",
                    ),
                    readiness=assessment,
                    setup=setup_result,
                )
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


def _prepare_runtime_context(context: ExecutionContext) -> ExecutionContext:
    """Resolve existing Runtime tools before Readiness, without installing tools.

    Non-empty selections are never replaced. An absent API Python is selected
    only from this repository's API venv; Bootstrap's base Python handoff is
    intentionally not a candidate.
    """
    if not isinstance(context, ExecutionContext):
        raise TypeError("context must be an ExecutionContext")
    root = context.repo_root
    expected_venv = root / "apps" / "api" / ".venv"
    if context.api_venv_path not in {None, expected_venv}:
        raise ValueError("API venv selection is outside this repository")

    for directory in (root / "apps", root / "apps" / "api"):
        if not stat.S_ISDIR(directory.lstat().st_mode):
            raise ValueError("API project directory is unsafe")

    try:
        venv_info = expected_venv.lstat()
    except FileNotFoundError:
        if context.api_python_path is not None or context.api_venv_path is not None:
            raise ValueError("selected API venv is missing") from None
        api_python = None
    else:
        if not stat.S_ISDIR(venv_info.st_mode):
            raise ValueError("API venv is not a repository-owned directory")
        config_info = (expected_venv / "pyvenv.cfg").lstat()
        if not stat.S_ISREG(config_info.st_mode):
            raise ValueError("API venv identity file is unsafe")
        from setup_cli.deployments.local import _api_venv_python

        api_python = _api_venv_python(
            root,
            context.api_python_path,
            expected_venv,
        )
        if (
            context.api_python_path is not None
            and api_python != context.api_python_path
        ):
            raise ValueError("selected API Python does not belong to this venv")
        if api_python is not None and (
            context.api_python_path is None or context.api_venv_path is None
        ):
            requirements = read_repository_requirements(root)
            python_check = _python_tool_check(
                root,
                requirements.python.removeprefix(">=").strip(),
                context.subprocess_environment(),
                api_python,
                expected_venv,
                context.api_base_python_path,
                context.api_base_python_identity,
            )
            if python_check.status != Status.PASS:
                raise ValueError("API venv Python identity is not verified")

    selected = context
    if api_python is not None and (
        selected.api_python_path is None or selected.api_venv_path is None
    ):
        selected = selected.with_update(
            ExecutionContextUpdate(
                "api_python.reuse",
                "api_python",
                api_python,
                expected_venv,
            )
        )

    environment = selected.subprocess_environment()
    path_value = next(
        (value for key, value in environment.items() if key.casefold() == "path"),
        "",
    )
    for field_name, executable_name in (
        ("node", "node"),
        ("pnpm", "pnpm"),
        ("ollama", "ollama"),
    ):
        if getattr(selected, f"{field_name}_path") is not None:
            continue
        candidate = discover_repository_pnpm(root) if field_name == "pnpm" else None
        if candidate is None:
            found = shutil.which(executable_name, path=path_value)
            candidate = Path(found) if found is not None else None
        if candidate is None:
            continue
        if not candidate.is_absolute():
            raise ValueError("discovered executable path is not absolute")
        selected = selected.with_update(
            ExecutionContextUpdate(f"{field_name}.reuse", field_name, candidate)
        )
    return selected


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
