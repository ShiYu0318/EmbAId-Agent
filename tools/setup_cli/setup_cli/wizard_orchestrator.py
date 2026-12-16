"""UI-independent coordinator for one or more explicitly approved setup runs."""

from __future__ import annotations

import json
import os
import shutil
import stat
import tomllib
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Protocol

from setup_cli.core.models import CheckResult, DoctorReport, Status
from setup_cli.deployments.local import (
    diagnose_ollama_installation_target,
    run_diagnostics,
)
from setup_cli.installation.bootstrap import cli_bootstrap_ready
from setup_cli.installation.configuration import (
    ConfigurationManager,
    ConfigurationPreview,
    ConfigurationRequest,
)
from setup_cli.installation.context import ExecutionContext
from setup_cli.installation.executor import (
    ExecutionAuthorization,
    execute_installation,
    planning_fingerprint,
)
from setup_cli.installation.factory import default_installer_adapter
from setup_cli.installation.macos import _widget_artifact_state
from setup_cli.installation.models import (
    ActionCondition,
    ActionStatus,
    ActionType,
    CancellationToken,
    ConfirmationType,
    InstallationResult,
    InstallationStatus,
    ProgressEvent,
    SetupMode,
    WizardExitCode,
)
from setup_cli.installation.planner import (
    ConfigurationState,
    PlannerOptions,
    PlanningResult,
    plan_installation,
)
from setup_cli.installation.requirements import read_repository_requirements
from setup_cli.locales import localize_check


class WizardCancelled(Exception):
    """A user cancelled an interaction before or during execution."""


class WizardInteraction(Protocol):
    """Small interaction boundary; implementations must not infer action status."""

    def choose_language(self) -> str: ...

    def choose_mode(self, language: str) -> SetupMode: ...

    def collect_options(
        self,
        mode: SetupMode,
        report: DoctorReport,
        facts,
        widget_bundle_present: bool,
        bootstrap_ready: bool,
        language: str,
    ) -> PlannerOptions: ...

    def show_diagnostics(self, report: DoctorReport, language: str) -> None: ...

    def show_plan(
        self,
        planning: PlanningResult,
        language: str,
        preview: ConfigurationPreview | None,
    ) -> None: ...

    def confirm_plan(self, language: str) -> bool: ...

    def confirm_action(self, action, language: str) -> bool: ...

    def begin_progress(self, language: str) -> None: ...

    def progress(self, event: ProgressEvent, language: str) -> None: ...

    def end_progress(self) -> None: ...

    def show_result(
        self, result: InstallationResult, language: str, verbose: bool = False
    ) -> None: ...

    def show_message(self, key: str, language: str) -> None: ...

    def choose_rediagnosis(self, language: str) -> bool: ...


@dataclass(frozen=True)
class WizardOutcome:
    exit_code: WizardExitCode
    planning_result: PlanningResult | None = None
    installation_result: InstallationResult | None = None
    effective_context: ExecutionContext | None = field(default=None, repr=False)
    preview: ConfigurationPreview | None = field(default=None, repr=False)
    message_key: str | None = None


def repository_root(explicit: Path | None = None) -> Path:
    """Resolve and validate the source repository without relying on cwd."""
    candidate = (
        explicit if explicit is not None else Path(__file__).resolve().parents[3]
    )
    candidate = candidate.expanduser()
    if explicit is not None and not candidate.is_absolute():
        raise ValueError("explicit repository root must be absolute")
    if candidate.is_symlink():
        raise ValueError("repository root must not be a symbolic link")
    root = candidate.resolve(strict=True)
    for relative in (
        Path("apps"),
        Path("apps/api"),
        Path("apps/widget"),
        Path("tools"),
        Path("tools/setup_cli"),
    ):
        _require_directory(root / relative)
    package_path = root / "package.json"
    cli_manifest = root / "tools/setup_cli/pyproject.toml"
    api_manifest = root / "apps/api/pyproject.toml"
    for path in (package_path, cli_manifest, api_manifest):
        _require_regular_file(path)
    package = json.loads(package_path.read_text(encoding="utf-8"))
    cli_project = tomllib.loads(cli_manifest.read_text(encoding="utf-8"))
    api_project = tomllib.loads(api_manifest.read_text(encoding="utf-8"))
    if (
        not isinstance(package, dict)
        or package.get("name") != "embaid-agent"
        or cli_project.get("project", {}).get("name") != "embaid-environment-doctor"
        or api_project.get("project", {}).get("name") != "embaid-api"
    ):
        raise ValueError("repository identity does not match EmbAId-Agent")
    # Use the same version declaration parser as Planner and Installer.
    read_repository_requirements(root)
    return root


def _require_directory(path: Path) -> None:
    try:
        metadata = path.lstat()
    except OSError as error:
        raise ValueError("repository structure is incomplete") from error
    if not stat.S_ISDIR(metadata.st_mode):
        raise ValueError("repository structure contains an unsafe directory")


def _require_regular_file(path: Path) -> None:
    try:
        metadata = path.lstat()
    except OSError as error:
        raise ValueError("repository manifest is missing") from error
    if not stat.S_ISREG(metadata.st_mode):
        raise ValueError("repository manifest is not a regular file")


def bootstrap_readiness(context: ExecutionContext) -> bool:
    """Read-only readiness for the currently installed CLI environment."""
    return cli_bootstrap_ready(context)


def _target_scoped_ollama_report(
    report: DoctorReport,
    facts,
    context: ExecutionContext,
    diagnose: Callable[[ExecutionContext], CheckResult],
) -> DoctorReport:
    """Add fresh Ollama tool evidence for a missing local configuration target.

    The original Doctor report remains untouched and is still what the
    diagnostics screen renders. Only the planner-facing copy receives the
    independent tool-only result.
    """
    if facts.state not in {ConfigurationState.MISSING, ConfigurationState.INCOMPLETE}:
        return report
    if any(
        provider not in {None, "ollama"}
        for provider in (facts.chat_provider, facts.embedding_provider)
    ):
        return report
    if "unknown" in facts.configuration_sources:
        return report

    original = next(
        (check for check in report.checks if check.check_id == "ollama.installed"),
        None,
    )
    if (
        original is None
        or original.status != Status.SKIPPED
        or original.message_key != "ollama.installation.not_selected"
    ):
        return report

    target_check = diagnose(context)
    if (
        not isinstance(target_check, CheckResult)
        or target_check.check_id != "ollama.installed"
        or target_check.category != "provider"
        or target_check.required is not True
        or not isinstance(target_check.status, Status)
    ):
        target_check = CheckResult(
            "ollama.installed",
            "provider",
            Status.ERROR,
            "The selected Ollama target could not be safely diagnosed.",
            required=True,
            message_key="ollama.installation.error",
        )
    return DoctorReport(
        dict(report.platform),
        [
            target_check if check.check_id == "ollama.installed" else check
            for check in report.checks
        ],
    )


def _check_evidence_signature(check: CheckResult | None) -> tuple | None:
    if check is None:
        return None
    return (
        check.check_id,
        check.category,
        check.status,
        check.required,
        check.detected_version,
        check.required_version,
        check.message_key,
    )


def _tool_executable_identity(context: ExecutionContext, tool: str) -> tuple | None:
    """Return a private filesystem identity for the selected probe executable."""
    selected = getattr(context, f"{tool}_path", None)
    path_value = next(
        (
            value
            for key, value in context.subprocess_environment().items()
            if key.casefold() == "path"
        ),
        "",
    )
    candidate = Path(selected) if selected is not None else None
    if candidate is None:
        found = shutil.which("brew" if tool == "homebrew" else tool, path=path_value)
        candidate = Path(found) if found else None
    if candidate is None:
        return None
    try:
        link_stat = candidate.lstat()
        target = candidate.resolve(strict=True)
        target_stat = target.stat()
    except OSError:
        return (os.path.abspath(os.fspath(candidate)), "unavailable")
    return (
        os.path.abspath(os.fspath(candidate)),
        os.path.abspath(os.fspath(target)),
        link_stat.st_dev,
        link_stat.st_ino,
        link_stat.st_mode,
        target_stat.st_dev,
        target_stat.st_ino,
        target_stat.st_mode,
        target_stat.st_size,
        target_stat.st_mtime_ns,
    )


def _widget_present(root: Path) -> bool:
    artifact = root / "apps" / "widget" / "dist" / "widget.js"
    safe, identity = _widget_artifact_state(root, artifact)
    return bool(safe and identity is not None)


def _configuration_request(planning: PlanningResult) -> ConfigurationRequest:
    action = next(
        (
            item
            for item in planning.plan.actions
            if item.action_id
            in {"config.configure", "config.models.configure", "config.reuse"}
        ),
        None,
    )
    final = next(
        (
            item
            for item in planning.plan.actions
            if item.action_id == "installation.verify"
        ),
        None,
    )
    params = dict(action.description_params) if action is not None else {}
    target = dict(final.description_params) if final is not None else {}
    try:
        dimension = int(
            params.get("embedding_dimension") or target.get("embedding_dimension") or ""
        )
    except ValueError as error:
        raise ValueError("configuration target is incomplete") from error
    chat_model = params.get("chat_model") or target.get("chat_model")
    embedding_model = params.get("embedding_model") or target.get("embedding_model")
    endpoint = params.get("ollama_base_url") or target.get("ollama_base_url")
    queue_text = params.get("queue_enabled")
    if queue_text is not None and queue_text not in {"true", "false"}:
        raise ValueError("configuration target is incomplete")
    if not chat_model or not embedding_model or not endpoint or dimension <= 0:
        raise ValueError("configuration target is incomplete")
    return ConfigurationRequest(
        chat_provider=params.get("chat_provider")
        or target.get("chat_provider", "ollama"),
        chat_model=chat_model,
        embedding_provider=params.get("embedding_provider")
        or target.get("embedding_provider", "ollama"),
        embedding_model=embedding_model,
        embedding_dimension=dimension,
        ollama_base_url=endpoint,
        queue_enabled=None if queue_text is None else queue_text == "true",
        replace_invalid_jwt=params.get("jwt_action") == "replace",
    )


class WizardOrchestrator:
    """Build fresh plans and approvals, then delegate all changes to Executor."""

    def __init__(
        self,
        *,
        root: Path,
        interaction: WizardInteraction,
        context_factory: Callable[[Path], ExecutionContext] = ExecutionContext,
        diagnostics: Callable = run_diagnostics,
        configuration_factory: Callable = ConfigurationManager,
        planner: Callable = plan_installation,
        adapter_factory: Callable = default_installer_adapter,
        executor: Callable = execute_installation,
        readiness: Callable[[ExecutionContext], bool] = bootstrap_readiness,
        ollama_target_diagnostics: Callable[
            [ExecutionContext], CheckResult
        ] = diagnose_ollama_installation_target,
    ) -> None:
        self.root = repository_root(root)
        self.interaction = interaction
        self.context_factory = context_factory
        self.diagnostics = diagnostics
        self.configuration_factory = configuration_factory
        self.planner = planner
        self.adapter_factory = adapter_factory
        self.executor = executor
        self.readiness = readiness
        self.ollama_target_diagnostics = ollama_target_diagnostics

    def run(
        self,
        *,
        language: str | None = None,
        mode: SetupMode | None = None,
        dry_run: bool = False,
        verbose: bool = False,
        cancellation: CancellationToken | None = None,
    ) -> WizardOutcome:
        preview_leases = []
        try:
            return self._run_with_preview_leases(
                language=language,
                mode=mode,
                dry_run=dry_run,
                verbose=verbose,
                cancellation=cancellation,
                preview_leases=preview_leases,
            )
        finally:
            for manager, preview in reversed(preview_leases):
                _discard_preview(manager, preview)

    def _run_with_preview_leases(
        self,
        *,
        language: str | None,
        mode: SetupMode | None,
        dry_run: bool,
        verbose: bool,
        cancellation: CancellationToken | None,
        preview_leases: list[tuple[ConfigurationManager, ConfigurationPreview]],
    ) -> WizardOutcome:
        try:
            if language is None:
                language = self.interaction.choose_language()
        except (WizardCancelled, KeyboardInterrupt):
            return WizardOutcome(WizardExitCode.CANCELLED)
        if language not in {"en", "zh-TW"}:
            raise ValueError("unsupported language")
        try:
            if mode is None:
                mode = self.interaction.choose_mode(language)
        except (WizardCancelled, KeyboardInterrupt):
            return WizardOutcome(WizardExitCode.CANCELLED)
        if not isinstance(mode, SetupMode):
            raise TypeError("mode must be SetupMode")
        token = cancellation or CancellationToken()
        context = self.context_factory(self.root)

        while True:
            if token.is_cancelled:
                return WizardOutcome(
                    WizardExitCode.CANCELLED, effective_context=context
                )
            try:
                platform_info, checks = self.diagnostics(
                    self.root, execution_context=context
                )
                report = DoctorReport(
                    platform_info,
                    [localize_check(check, language) for check in checks],
                )
                manager = self.configuration_factory(context)
                inspection = manager.inspect()
                planning_report = _target_scoped_ollama_report(
                    report,
                    inspection.facts,
                    context,
                    self.ollama_target_diagnostics,
                )
                original_ollama_check = next(
                    (
                        check
                        for check in report.checks
                        if check.check_id == "ollama.installed"
                    ),
                    None,
                )
                planning_ollama_check = next(
                    (
                        check
                        for check in planning_report.checks
                        if check.check_id == "ollama.installed"
                    ),
                    None,
                )
                target_probe_used = _check_evidence_signature(
                    original_ollama_check
                ) != _check_evidence_signature(planning_ollama_check)
                initial_homebrew_check = next(
                    (
                        check
                        for check in report.checks
                        if check.check_id == "tool.homebrew"
                    ),
                    None,
                )
                initial_ollama_identity = _tool_executable_identity(context, "ollama")
                initial_homebrew_identity = _tool_executable_identity(
                    context, "homebrew"
                )
                widget_present = _widget_present(self.root)
                is_ready = self.readiness(context)
                self.interaction.show_diagnostics(report, language)
                selected = self.interaction.collect_options(
                    mode,
                    planning_report,
                    inspection.facts,
                    widget_present,
                    is_ready,
                    language,
                )
                if not isinstance(selected, PlannerOptions):
                    raise TypeError("interaction must return PlannerOptions")
                options = replace(
                    selected,
                    mode=mode,
                    configuration=inspection.facts,
                    widget_bundle_present=widget_present,
                    bootstrap_ready=is_ready,
                )
                planning = self.planner(planning_report, self.root, options)
            except WizardCancelled:
                return WizardOutcome(
                    WizardExitCode.CANCELLED, effective_context=context
                )
            except KeyboardInterrupt:
                return WizardOutcome(
                    WizardExitCode.CANCELLED, effective_context=context
                )
            except Exception:  # noqa: BLE001 - no raw exception reaches terminal output
                self.interaction.show_message("wizard.diagnostic_error", language)
                return WizardOutcome(
                    WizardExitCode.FAILED,
                    effective_context=context,
                    message_key="wizard.diagnostic_error",
                )

            preview = None
            config_action_ids = tuple(
                item.action_id
                for item in planning.plan.actions
                if item.action_id.startswith("config.")
            )
            if config_action_ids:
                try:
                    preview = manager.preview(_configuration_request(planning))
                except Exception:  # noqa: BLE001 - safe block on preview failures
                    preview = None
                if preview is not None:
                    preview_leases.append((manager, preview))
                if preview is None or preview.blocked or preview.snapshot_id is None:
                    self.interaction.show_message("wizard.preview_failed", language)
                else:
                    try:
                        # A blocked plan cannot pass the manager's executable-plan
                        # binding check. Preserve its actual blocking diagnostics;
                        # no authorization or mutation path is reachable below.
                        preview_consistent = not planning.is_executable or (
                            not planning.blocking_issues
                            and manager.inspect().facts == inspection.facts
                            and manager.preview_matches_plan(planning, preview)
                        )
                    except Exception:  # noqa: BLE001 - configuration preflight fails closed
                        preview_consistent = False
                    if not preview_consistent:
                        self.interaction.show_message(
                            "wizard.configuration_changed_reinspect", language
                        )
                        _discard_preview(manager, preview, preview_leases)
                        return WizardOutcome(
                            WizardExitCode.INCOMPLETE,
                            planning,
                            effective_context=context,
                            preview=preview,
                            message_key="wizard.configuration_changed_reinspect",
                        )
            self.interaction.show_plan(planning, language, preview)

            if dry_run:
                self.interaction.show_message("wizard.dry_run", language)
                _discard_preview(manager, preview, preview_leases)
                return WizardOutcome(
                    WizardExitCode.INCOMPLETE,
                    planning,
                    effective_context=context,
                    preview=preview,
                    message_key="wizard.dry_run",
                )
            if not planning.is_executable or planning.blocking_issues:
                self.interaction.show_message("wizard.blocked", language)
                _discard_preview(manager, preview, preview_leases)
                return WizardOutcome(
                    WizardExitCode.INCOMPLETE,
                    planning,
                    effective_context=context,
                    preview=preview,
                    message_key="wizard.blocked",
                )
            if preview is None or preview.blocked or preview.snapshot_id is None:
                self.interaction.show_message("wizard.blocked", language)
                _discard_preview(manager, preview, preview_leases)
                return WizardOutcome(
                    WizardExitCode.INCOMPLETE,
                    planning,
                    effective_context=context,
                    preview=preview,
                    message_key="wizard.blocked",
                )

            try:
                if self.interaction.confirm_plan(language) is not True:
                    self.interaction.show_message("wizard.plan_declined", language)
                    _discard_preview(manager, preview, preview_leases)
                    return WizardOutcome(
                        WizardExitCode.CANCELLED,
                        planning,
                        effective_context=context,
                        preview=preview,
                    )
                individually_confirmed: set[str] = set()
                denied_required: list[str] = []
                for action in planning.plan.actions:
                    if (
                        action.confirmation_type == ConfirmationType.INDIVIDUAL
                        and action.action_type != ActionType.STOP_TEMPORARY_SERVICE
                    ):
                        approved = self.interaction.confirm_action(action, language)
                        if approved is True:
                            individually_confirmed.add(action.action_id)
                        elif action.required and not (
                            action.action_type == ActionType.DOWNLOAD
                            and action.condition == ActionCondition.IF_CHECKS_FAIL
                        ):
                            denied_required.append(action.action_id)
                if denied_required:
                    refusal_reporter = getattr(
                        self.interaction, "show_required_action_refusals", None
                    )
                    if callable(refusal_reporter):
                        refusal_reporter(tuple(denied_required), language)
                    else:
                        self.interaction.show_message(
                            "wizard.required_consent_missing", language
                        )
                    _discard_preview(manager, preview, preview_leases)
                    return WizardOutcome(
                        WizardExitCode.INCOMPLETE,
                        planning,
                        effective_context=context,
                        preview=preview,
                        message_key="wizard.required_consent_missing",
                    )
                bindings = frozenset(
                    (action_id, preview.snapshot_id)
                    for action_id in config_action_ids
                    if preview.snapshot_id is not None
                )
                authorization = ExecutionAuthorization(
                    planning_fingerprint(planning, context),
                    True,
                    frozenset(individually_confirmed),
                    bindings,
                )
                requires_ollama_install = any(
                    item.action_id == "ollama.install" for item in planning.plan.actions
                )
                if target_probe_used or requires_ollama_install:
                    try:
                        current_ollama_check = self.ollama_target_diagnostics(context)
                        ollama_evidence_current = (
                            isinstance(current_ollama_check, CheckResult)
                            and _check_evidence_signature(current_ollama_check)
                            == _check_evidence_signature(planning_ollama_check)
                            and _tool_executable_identity(context, "ollama")
                            == initial_ollama_identity
                        )
                        homebrew_evidence_current = True
                        if (
                            requires_ollama_install
                            and platform_info.get("operating_system") == "Darwin"
                        ):
                            _fresh_platform, fresh_checks = self.diagnostics(
                                self.root, execution_context=context
                            )
                            current_homebrew_check = next(
                                (
                                    check
                                    for check in fresh_checks
                                    if check.check_id == "tool.homebrew"
                                ),
                                None,
                            )
                            homebrew_evidence_current = (
                                _check_evidence_signature(current_homebrew_check)
                                == _check_evidence_signature(initial_homebrew_check)
                                and _tool_executable_identity(context, "homebrew")
                                == initial_homebrew_identity
                            )
                        if not ollama_evidence_current or not homebrew_evidence_current:
                            self.interaction.show_message(
                                "wizard.environment_evidence_changed_reinspect",
                                language,
                            )
                            _discard_preview(manager, preview, preview_leases)
                            return WizardOutcome(
                                WizardExitCode.INCOMPLETE,
                                planning,
                                effective_context=context,
                                preview=preview,
                                message_key="wizard.environment_evidence_changed_reinspect",
                            )
                    except Exception:  # noqa: BLE001 - stale or unknown probe fails closed
                        self.interaction.show_message(
                            "wizard.environment_evidence_changed_reinspect", language
                        )
                        _discard_preview(manager, preview, preview_leases)
                        return WizardOutcome(
                            WizardExitCode.INCOMPLETE,
                            planning,
                            effective_context=context,
                            preview=preview,
                            message_key="wizard.environment_evidence_changed_reinspect",
                        )
                adapter = self.adapter_factory(
                    configuration_manager=manager,
                    configuration_preview=preview,
                    planning_result=planning,
                    authorization=authorization,
                )
            except (WizardCancelled, KeyboardInterrupt):
                _discard_preview(manager, preview, preview_leases)
                return WizardOutcome(
                    WizardExitCode.CANCELLED,
                    planning,
                    effective_context=context,
                    preview=preview,
                )
            except Exception:  # noqa: BLE001 - fail closed before mutation
                self.interaction.show_message("wizard.diagnostic_error", language)
                _discard_preview(manager, preview, preview_leases)
                return WizardOutcome(
                    WizardExitCode.FAILED,
                    planning,
                    effective_context=context,
                    preview=preview,
                    message_key="wizard.diagnostic_error",
                )

            effective_context = [context]
            progress_attempted = False
            executor_started = False
            progress_display_failed = False
            result_display_failed = False
            result_display_cancelled = False
            result: InstallationResult | None = None

            def render_progress(event: ProgressEvent) -> None:
                nonlocal progress_display_failed
                try:
                    self.interaction.progress(event, language)
                except KeyboardInterrupt:
                    raise
                except Exception:  # noqa: BLE001 - presentation cannot own execution
                    progress_display_failed = True

            try:
                progress_attempted = True
                self.interaction.begin_progress(language)
                executor_started = True
                result = self.executor(
                    planning,
                    context,
                    adapter,
                    authorization,
                    on_progress=render_progress,
                    cancellation=token,
                    on_effective_context=effective_context.append,
                )
            except KeyboardInterrupt:
                token.cancel()
                if not executor_started:
                    _discard_preview(manager, preview, preview_leases)
                    return WizardOutcome(
                        WizardExitCode.CANCELLED,
                        planning,
                        effective_context=effective_context[-1],
                        preview=preview,
                    )
            except Exception:  # noqa: BLE001 - no raw exception reaches display
                _safe_show_message(
                    self.interaction,
                    "wizard.execution_result_unavailable",
                    language,
                )
            finally:
                if progress_attempted:
                    try:
                        self.interaction.end_progress()
                    except KeyboardInterrupt:
                        token.cancel()
                        progress_display_failed = True
                    except Exception:  # noqa: BLE001 - preserve recorded result
                        progress_display_failed = True

            if result is None:
                _discard_preview(manager, preview, preview_leases)
                return WizardOutcome(
                    WizardExitCode.FAILED,
                    planning,
                    effective_context=effective_context[-1],
                    preview=preview,
                    message_key="wizard.execution_result_unavailable",
                )

            context = effective_context[-1]
            _discard_preview(manager, preview, preview_leases)
            try:
                self.interaction.show_result(result, language, verbose)
            except KeyboardInterrupt:
                # Rendering is post-execution; preserve the authoritative result.
                result_display_cancelled = True
            except Exception:  # noqa: BLE001 - preserve the Executor result
                result_display_failed = True
            if result_display_cancelled:
                return WizardOutcome(
                    result.exit_code,
                    planning,
                    result,
                    context,
                    preview,
                )
            if progress_display_failed:
                _safe_post_result_message(
                    self.interaction, "wizard.progress_display_failed", language
                )
            if result_display_failed:
                _safe_post_result_message(
                    self.interaction, "wizard.result_display_failed", language
                )
            if result.status == InstallationStatus.SUCCESS:
                return WizardOutcome(
                    result.exit_code,
                    planning,
                    result,
                    context,
                    preview,
                )
            if token.is_cancelled or result.status == InstallationStatus.CANCELLED:
                return WizardOutcome(
                    result.exit_code,
                    planning,
                    result,
                    context,
                    preview,
                )
            if not installation_cleanup_confirmed(result):
                _safe_post_result_message(
                    self.interaction, "wizard.cleanup_requires_attention", language
                )
                return WizardOutcome(
                    WizardExitCode.FAILED,
                    planning,
                    result,
                    context,
                    preview,
                    "wizard.cleanup_requires_attention",
                )
            try:
                if self.interaction.choose_rediagnosis(language) is not True:
                    return WizardOutcome(
                        result.exit_code,
                        planning,
                        result,
                        context,
                        preview,
                    )
            except (WizardCancelled, KeyboardInterrupt):
                return WizardOutcome(
                    result.exit_code, planning, result, context, preview
                )
            except Exception:  # noqa: BLE001 - keep the completed result authoritative
                return WizardOutcome(
                    result.exit_code, planning, result, context, preview
                )
            # Each iteration creates a new report, plan, manager, preview and approval.
            context = _fresh_context(context)


def _fresh_context(context: ExecutionContext) -> ExecutionContext:
    """Do not carry paths that disappeared between this run and re-diagnosis."""
    updates = {}
    for name in (
        "node_path",
        "pnpm_path",
        "uv_path",
        "api_python_path",
        "ollama_path",
    ):
        executable = getattr(context, name)
        if executable is not None and (
            not executable.is_file() or not os.access(executable, os.X_OK)
        ):
            updates[name] = None
    if context.api_venv_path is not None and not context.api_venv_path.is_dir():
        updates["api_venv_path"] = None
    return replace(context, **updates) if updates else context


def _discard_preview(
    manager: ConfigurationManager,
    preview: ConfigurationPreview | None,
    leases: list[tuple[ConfigurationManager, ConfigurationPreview]] | None = None,
) -> None:
    if preview is not None:
        manager.discard_preview(preview)
        if leases is not None:
            leases[:] = [
                lease
                for lease in leases
                if not (lease[0] is manager and lease[1] is preview)
            ]


def _safe_show_message(interaction: WizardInteraction, key: str, language: str) -> None:
    try:
        interaction.show_message(key, language)
    except Exception:  # noqa: BLE001, S110 - terminal failure must not rewrite a result
        pass


def _safe_post_result_message(
    interaction: WizardInteraction, key: str, language: str
) -> None:
    """A terminal message cannot supersede an already authoritative result."""
    try:
        interaction.show_message(key, language)
    except (KeyboardInterrupt, Exception):  # noqa: BLE001, S110 - preserve result
        pass


def _cleanup_allows_rediagnosis(result: InstallationResult) -> bool:
    """Do not offer a normal retry while this run may still own a service."""
    return installation_cleanup_confirmed(result)


def installation_cleanup_confirmed(result: InstallationResult) -> bool:
    """Read-only shared policy for whether an installation left cleanup duties."""
    if {
        "executor.cleanup.incomplete",
        "executor.cleanup.resource_still_owned",
    }.intersection(result.known_limitations):
        return False
    uncertain_cleanup_errors = {
        "installer.process_cleanup_failed",
        "installer.ollama_stream_cleanup_failed",
        "installer.ollama_cleanup_failed",
    }
    if any(
        item.error_code in uncertain_cleanup_errors for item in result.action_results
    ):
        return False
    results = {item.action_id: item for item in result.action_results}
    for action in result.plan.actions:
        if action.action_type != ActionType.STOP_TEMPORARY_SERVICE:
            continue
        start = results.get(action.condition_action_id or "")
        cleanup = results.get(action.action_id)
        if (
            start is not None
            and start.owned_service_started is True
            and (cleanup is None or cleanup.status != ActionStatus.SUCCESS)
        ):
            return False
    return True


__all__ = [
    "WizardCancelled",
    "WizardInteraction",
    "WizardOrchestrator",
    "WizardOutcome",
    "bootstrap_readiness",
    "installation_cleanup_confirmed",
    "repository_root",
]
