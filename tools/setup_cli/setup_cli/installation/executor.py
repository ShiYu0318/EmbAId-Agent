"""Synchronous, UI-independent execution of confirmed installation plans."""

from __future__ import annotations

import hashlib
import json
import platform
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass

from setup_cli.core.http import validate_loopback_http_url
from setup_cli.installation.context import ExecutionContext
from setup_cli.installation.interfaces import InstallerAdapter
from setup_cli.installation.models import (
    ActionCondition,
    ActionResult,
    ActionStatus,
    ActionType,
    CancellationToken,
    CommandFailureDiagnostic,
    CommandFailureReason,
    ConditionEvidence,
    ConditionOutcome,
    ConfirmationType,
    DependencyPolicy,
    InstallAction,
    InstallationPlan,
    InstallationResult,
    InstallationStatus,
    OwnedResource,
    PostInstallDiagnostic,
    PostInstallTool,
    ProgressCallback,
    ProgressEvent,
    ResourceRegistrationCallback,
    topological_actions,
    validate_installation_capabilities,
)
from setup_cli.installation.planner import CHECK_IDS, PlanningResult
from setup_cli.platforms.linux import (
    LinuxPlatformAdapter,
    is_supported_linux_platform,
)
from setup_cli.platforms.windows import (
    WindowsPlatformAdapter,
    is_supported_windows_platform,
)

_MUTATING_TYPES = frozenset(
    {
        ActionType.INSTALL,
        ActionType.SYNC,
        ActionType.CONFIGURE,
        ActionType.BACKUP,
        ActionType.DOWNLOAD,
        ActionType.BUILD,
        ActionType.START_TEMPORARY_SERVICE,
    }
)
_INDIVIDUAL_TYPES = frozenset(
    {
        ActionType.CONFIGURE,
        ActionType.BACKUP,
        ActionType.DOWNLOAD,
        ActionType.START_TEMPORARY_SERVICE,
    }
)
_HOMEBREW_BACKED_INSTALLS = frozenset(
    {"node.install", "uv.install", "api_python.install", "ollama.install"}
)
_SAFE_UNITS = frozenset({"bytes", "items", "steps"})
_SAFE_CONFIGURATION_ERRORS = frozenset(
    {
        "config.action_failed",
        "config.authorization_invalid",
        "config.backup_failed",
        "config.backup_required",
        "config.candidate_validation_failed",
        "config.concurrent_modification",
        "config.dotenv_not_safely_editable",
        "config.embedding_dimension_choice_required",
        "config.interpolation_conflict",
        "config.invalid",
        "config.jwt_secret_invalid",
        "config.other_provider_preserved",
        "config.post_write_validation_failed",
        "config.process_environment_conflict",
        "config.provider_model_association_unknown",
        "config.preview_blocked",
        "config.preview_expired",
        "config.preview_plan_mismatch",
        "config.read_failed",
        "config.replace_failed",
        "config.state_unconfirmed",
        "config.unsafe_endpoint",
        "config.unsafe_path",
        "config.unsupported_action",
        "config.write_failed",
        "config.platform_unsupported",
    }
)
_SAFE_INSTALLER_ERRORS = frozenset(
    {
        "installer.api_tools_missing",
        "installer.api_venv_invalid",
        "installer.api_python_invalid",
        "installer.action_contract_invalid",
        "installer.archive_extractor_unavailable",
        "installer.archive_invalid",
        "installer.bootstrap_not_ready",
        "installer.cancelled",
        "installer.checksum_mismatch",
        "installer.command_failed",
        "installer.command_timeout",
        "installer.download_failed",
        "installer.download_timeout",
        "installer.executable_unavailable",
        "installer.frontend_tools_missing",
        "installer.frontend_tools_invalid",
        "installer.homebrew_required",
        "installer.homebrew_invalid",
        "installer.install_path_invalid",
        "installer.install_route_unsupported",
        "installer.invalid_timeout",
        "installer.node_required",
        "installer.node_preference_unsupported",
        "installer.npm_config_cleanup_failed",
        "installer.npm_config_unsafe",
        "installer.ollama_cleanup_failed",
        "installer.ollama_download_failed",
        "installer.ollama_connect_timeout",
        "installer.ollama_download_idle_timeout",
        "installer.ollama_download_timeout",
        "installer.ollama_download_unverified",
        "installer.ollama_stream_cleanup_failed",
        "installer.ollama_embedding_dimension_mismatch",
        "installer.ollama_embedding_probe_failed",
        "installer.embedding_dimension_mismatch",
        "installer.embedding_probe_failed",
        "installer.embedding_target_invalid",
        "installer.ollama_endpoint_occupied",
        "installer.ollama_model_missing",
        "installer.ollama_probe_invalid",
        "installer.ollama_service_unavailable",
        "installer.ollama_start_failed",
        "installer.ollama_start_timeout",
        "installer.ollama_start_unsupported",
        "installer.ollama_target_invalid",
        "installer.ollama_ownership_invalid",
        "installer.final_verification_failed",
        "installer.output_incomplete",
        "installer.pnpm_requirement_invalid",
        "installer.platform_unsupported",
        "installer.post_install_validation_failed",
        "installer.process_cleanup_failed",
        "installer.process_start_failed",
        "installer.python_requirement_invalid",
        "installer.repository_requirement_mismatch",
        "installer.runner_internal_error",
        "installer.runner_setup_failed",
        "installer.runtime_path_unsafe",
        "installer.unsupported_action",
        "installer.uv_required",
        "installer.validation_failed",
        "installer.widget_bundle_invalid",
        "installer.working_directory_invalid",
    }
)


def _adapter_failure_code(code: str | None) -> str:
    """Preserve only reviewed, stable Configuration Manager error identifiers."""
    return (
        code
        if code in _SAFE_CONFIGURATION_ERRORS or code in _SAFE_INSTALLER_ERRORS
        else "adapter_failed"
    )


def _safe_adapter_message_params(result: ActionResult) -> Mapping[str, str]:
    """Keep only a reviewed stable cause code for command cleanup failures."""
    if result.error_code != "installer.process_cleanup_failed":
        return {}
    cause = result.message_params.get("cause_code")
    if cause in _SAFE_INSTALLER_ERRORS:
        return {"cause_code": cause}
    return {}


def _safe_post_install_diagnostic(
    action: InstallAction, result: ActionResult
) -> PostInstallDiagnostic | None:
    try:
        expected = {
            "node.install": ("node", "tool.node"),
            "ollama.install": ("ollama", "ollama.installed"),
        }.get(action.action_id)
        diagnostic = result.post_install_diagnostic
        if (
            expected is None
            or action.action_type != ActionType.INSTALL
            or action.check_ids != (expected[1],)
            or result.status != ActionStatus.FAILED
            or result.error_code != "installer.post_install_validation_failed"
            or type(diagnostic) is not PostInstallDiagnostic
        ):
            return None
        if diagnostic.tool != PostInstallTool(expected[0]):
            return None
        return PostInstallDiagnostic(
            tool=diagnostic.tool,
            stage=diagnostic.stage,
            check_status=diagnostic.check_status,
            message_key=diagnostic.message_key,
            failure_reason=diagnostic.failure_reason,
            detected_version=diagnostic.detected_version,
            required_version=diagnostic.required_version,
            preferred_major=diagnostic.preferred_major,
            executable_discovery=diagnostic.executable_discovery,
            executable_path_class=diagnostic.executable_path_class,
        )
    except Exception:  # noqa: BLE001 - optional diagnostics cannot mask results
        return None


def _safe_command_failure_diagnostic(
    action: InstallAction, result: ActionResult
) -> CommandFailureDiagnostic | None:
    """Revalidate the narrowly supported pnpm command diagnostic at the boundary."""
    try:
        diagnostic = result.command_failure_diagnostic
        allowed = {
            (ActionStatus.FAILED, "installer.command_failed"),
            (ActionStatus.FAILED, "installer.command_timeout"),
            (ActionStatus.FAILED, "installer.process_start_failed"),
            (ActionStatus.FAILED, "installer.output_incomplete"),
            (ActionStatus.FAILED, "installer.process_cleanup_failed"),
            (ActionStatus.FAILED, "installer.npm_config_cleanup_failed"),
            (ActionStatus.FAILED, "installer.executable_unavailable"),
            (ActionStatus.FAILED, "installer.working_directory_invalid"),
            (ActionStatus.FAILED, "installer.invalid_timeout"),
            (ActionStatus.FAILED, "installer.runner_internal_error"),
            (ActionStatus.FAILED, "installer.runner_setup_failed"),
            (ActionStatus.FAILED, "installer.platform_unsupported"),
            (ActionStatus.CANCELLED, "installer.cancelled"),
            (ActionStatus.CANCELLED, "adapter_cancelled"),
        }
        if (
            action.action_id != "pnpm.install"
            or action.action_type != ActionType.INSTALL
            or action.check_ids != ("tool.pnpm",)
            or (result.status, result.error_code) not in allowed
            or type(diagnostic) is not CommandFailureDiagnostic
            or diagnostic.action_id != action.action_id
        ):
            return None
        safe = CommandFailureDiagnostic(
            action_id=diagnostic.action_id,
            tool=diagnostic.tool,
            stage=diagnostic.stage,
            reason=diagnostic.reason,
            returncode=diagnostic.returncode,
            stdout_complete=diagnostic.stdout_complete,
            stderr_complete=diagnostic.stderr_complete,
            stdout_truncated=diagnostic.stdout_truncated,
            stderr_truncated=diagnostic.stderr_truncated,
            npm_error_code=diagnostic.npm_error_code,
            npm_config_cleanup_failed=diagnostic.npm_config_cleanup_failed,
        )
        if result.error_code == "installer.npm_config_cleanup_failed":
            return safe if safe.npm_config_cleanup_failed else None
        if safe.npm_config_cleanup_failed:
            return None
        expected_reason = {
            "installer.command_failed": CommandFailureReason.NONZERO_EXIT,
            "installer.command_timeout": CommandFailureReason.TIMEOUT,
            "installer.process_start_failed": CommandFailureReason.PROCESS_START_FAILURE,
            "installer.output_incomplete": CommandFailureReason.OUTPUT_INCOMPLETE,
            "installer.process_cleanup_failed": CommandFailureReason.CLEANUP_FAILURE,
            "installer.executable_unavailable": CommandFailureReason.RUNNER_ERROR,
            "installer.working_directory_invalid": CommandFailureReason.RUNNER_ERROR,
            "installer.invalid_timeout": CommandFailureReason.RUNNER_ERROR,
            "installer.runner_internal_error": CommandFailureReason.RUNNER_ERROR,
            "installer.runner_setup_failed": CommandFailureReason.RUNNER_ERROR,
            "installer.platform_unsupported": CommandFailureReason.RUNNER_ERROR,
            "installer.cancelled": CommandFailureReason.CANCELLED,
            "adapter_cancelled": CommandFailureReason.CANCELLED,
        }[result.error_code]
        return safe if safe.reason == expected_reason else None
    except Exception:  # noqa: BLE001 - optional diagnostics cannot mask results
        return None


def _validate_context_update(
    action: InstallAction,
    adapter_result: ActionResult,
    context: ExecutionContext,
) -> ExecutionContext:
    """Apply only a successful, action-scoped tool update with matching evidence."""
    update = adapter_result.context_update
    if update is None:
        return context
    expected = {
        "node.reuse": ("node", ActionType.REUSE, "tool.node"),
        "node.verify": ("node", ActionType.VERIFY, "tool.node"),
        "node.install": ("node", ActionType.INSTALL, "tool.node"),
        "pnpm.reuse": ("pnpm", ActionType.REUSE, "tool.pnpm"),
        "pnpm.verify": ("pnpm", ActionType.VERIFY, "tool.pnpm"),
        "pnpm.install": ("pnpm", ActionType.INSTALL, "tool.pnpm"),
        "uv.reuse": ("uv", ActionType.REUSE, "tool.uv"),
        "uv.verify": ("uv", ActionType.VERIFY, "tool.uv"),
        "uv.install": ("uv", ActionType.INSTALL, "tool.uv"),
        "api_python.reuse": ("api_python", ActionType.REUSE, "tool.python"),
        "api_python.verify": ("api_python", ActionType.VERIFY, "tool.python"),
        "api_python.install": ("api_python", ActionType.INSTALL, "tool.python"),
        "api.sync": ("api_python", ActionType.SYNC, "dependencies.api"),
        "ollama.reuse": ("ollama", ActionType.REUSE, "ollama.installed"),
        "ollama.verify": ("ollama", ActionType.VERIFY, "ollama.installed"),
        "ollama.install": ("ollama", ActionType.INSTALL, "ollama.installed"),
    }.get(action.action_id)
    if (
        expected is None
        or update.action_id != action.action_id
        or update.tool != expected[0]
        or action.action_type != expected[1]
        or expected[2] not in action.check_ids
        or adapter_result.status != ActionStatus.SUCCESS
        or expected[2] not in adapter_result.satisfied_check_ids
    ):
        raise ValueError("context update lacks matching successful action evidence")
    if action.action_type in {ActionType.REUSE, ActionType.VERIFY}:
        field_name = {
            "node": "node_path",
            "pnpm": "pnpm_path",
            "uv": "uv_path",
            "api_python": "api_python_path",
            "ollama": "ollama_path",
        }[update.tool]
        selected = getattr(context, field_name)
        if selected is not None and selected != update.executable:
            raise ValueError("reuse or verification cannot replace a selected tool")
    return context.with_update(update)


@dataclass(frozen=True)
class ExecutionAuthorization:
    """Explicit approval bound to one exact plan and action identifiers."""

    plan_fingerprint: str
    plan_confirmed: bool
    individually_confirmed_action_ids: frozenset[str] = frozenset()
    configuration_preview_bindings: frozenset[tuple[str, str]] = frozenset()

    def __post_init__(self) -> None:
        if not isinstance(self.plan_fingerprint, str) or not re.fullmatch(
            r"[0-9a-f]{64}", self.plan_fingerprint
        ):
            raise ValueError("plan_fingerprint must be a SHA-256 hex digest")
        if not isinstance(self.plan_confirmed, bool):
            raise TypeError("plan_confirmed must be a boolean")
        action_ids = frozenset(self.individually_confirmed_action_ids)
        if any(not isinstance(item, str) or not item.strip() for item in action_ids):
            raise ValueError("individual approvals must be action IDs")
        object.__setattr__(self, "individually_confirmed_action_ids", action_ids)
        bindings = frozenset(self.configuration_preview_bindings)
        if any(
            not isinstance(item, tuple)
            or len(item) != 2
            or any(not isinstance(value, str) or not value.strip() for value in item)
            for item in bindings
        ):
            raise ValueError("configuration preview bindings must be action/id pairs")
        object.__setattr__(self, "configuration_preview_bindings", bindings)


def planning_fingerprint(result: PlanningResult, context: ExecutionContext) -> str:
    """Bind approval to plan and explicit tool selection; not a signature."""
    plan = result.plan
    payload = {
        "repo_root": str(result.repo_root) if result.repo_root is not None else None,
        "execution_context": {
            "repo_root": str(context.repo_root),
            "node_path": str(context.node_path) if context.node_path else None,
            "pnpm_path": str(context.pnpm_path) if context.pnpm_path else None,
            "uv_path": str(context.uv_path) if context.uv_path else None,
            "api_base_python_path": str(context.api_base_python_path)
            if context.api_base_python_path
            else None,
            "api_base_python_identity": context.api_base_python_identity,
            "api_python_path": str(context.api_python_path)
            if context.api_python_path
            else None,
            "ollama_path": str(context.ollama_path) if context.ollama_path else None,
            "api_venv_path": str(context.api_venv_path)
            if context.api_venv_path
            else None,
            "path_entries": [str(path) for path in context.path_entries],
        },
        "mode": plan.mode.value,
        "target_platform": plan.target_platform,
        "platform_supported": plan.platform_supported,
        "deployment": plan.deployment,
        "provider": plan.provider,
        "issues": [
            [issue.code, issue.message_key, issue.check_id, issue.blocking]
            for issue in result.issues
        ],
        "actions": [
            {
                "id": action.action_id,
                "type": action.action_type.value,
                "check_ids": action.check_ids,
                "depends_on": action.depends_on,
                "required": action.required,
                "confirmation": action.confirmation_type.value,
                "privilege": action.requires_privilege,
                "description_key": action.description_key,
                "description_params": dict(action.description_params),
                "condition": action.condition.value,
                "condition_check_ids": action.condition_check_ids,
                "condition_action_id": action.condition_action_id,
                "condition_sources": action.condition_source_action_ids,
                "dependency_policy": action.dependency_policy.value,
                "model_name": action.model_name,
                "service_endpoint": action.service_endpoint,
                "verification_ids": action.verification_ids,
            }
            for action in plan.actions
        ],
    }
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(encoded).hexdigest()


def _safe_result(
    action: InstallAction,
    status: ActionStatus,
    message_key: str,
    *,
    satisfied_check_ids: tuple[str, ...] = (),
    condition_evidence: tuple[ConditionEvidence, ...] = (),
    condition_was_met: bool | None = None,
    owned_service_started: bool | None = None,
    bootstrap_ready: bool | None = None,
    satisfied_verification_ids: tuple[str, ...] = (),
    error_code: str | None = None,
    exit_code: int | None = None,
    message_params: Mapping[str, str] | None = None,
    post_install_diagnostic: PostInstallDiagnostic | None = None,
    command_failure_diagnostic: CommandFailureDiagnostic | None = None,
) -> ActionResult:
    return ActionResult(
        action.action_id,
        status,
        message_key,
        message_params=message_params or {},
        satisfied_check_ids=satisfied_check_ids,
        condition_evidence=condition_evidence,
        condition_was_met=condition_was_met,
        owned_service_started=owned_service_started,
        bootstrap_ready=bootstrap_ready,
        satisfied_verification_ids=satisfied_verification_ids,
        error_code=error_code,
        exit_code=exit_code,
        post_install_diagnostic=post_install_diagnostic,
        command_failure_diagnostic=command_failure_diagnostic,
    )


def _progress_key(status: ActionStatus) -> str:
    return {
        ActionStatus.RUNNING: "executor.action.started",
        ActionStatus.SUCCESS: "executor.action.succeeded",
        ActionStatus.FAILED: "executor.action.failed",
        ActionStatus.SKIPPED: "executor.action.skipped",
        ActionStatus.CANCELLED: "executor.action.cancelled",
        ActionStatus.BLOCKED: "executor.action.blocked",
        ActionStatus.PENDING: "executor.action.blocked",
    }[status]


def _emit(
    callback: ProgressCallback | None,
    action_id: str,
    status: ActionStatus,
    *,
    completed: float | None = None,
    total: float | None = None,
    unit: str | None = None,
    elapsed_seconds: float | None = None,
    speed: float | None = None,
    eta_seconds: float | None = None,
) -> bool:
    if callback is None:
        return True
    try:
        callback(
            ProgressEvent(
                action_id,
                status,
                _progress_key(status),
                completed=completed,
                total=total,
                unit=unit,
                elapsed_seconds=elapsed_seconds,
                speed=speed,
                eta_seconds=eta_seconds,
            )
        )
    except KeyboardInterrupt:
        raise
    except Exception:  # noqa: BLE001 - progress callback failures are non-fatal
        return False
    return True


def _target_platform_matches(
    plan: InstallationPlan, actual: dict[str, str | bool]
) -> bool:
    target = plan.target_platform.casefold().replace(" ", "")
    operating_system = str(actual.get("operating_system", ""))
    architecture = str(actual.get("architecture", "")).casefold()
    if operating_system == "Darwin":
        return target in {
            f"darwin/{architecture}",
            "darwin/arm64",
            "darwin/aarch64",
        }
    if operating_system == "Linux":
        return target in {
            f"linux/{architecture}",
            "linux/x86_64",
            "linux/amd64",
        }
    if operating_system == "Windows":
        return target in {
            f"windows/{architecture}",
            "windows/amd64",
            "windows/x86_64",
        }
    return False


def _runtime_platform_info() -> dict[str, str | bool]:
    system = platform.system()
    machine = platform.machine().lower()
    if system == "Darwin":
        return {
            "operating_system": system,
            "architecture": machine,
            "supported": machine in {"arm64", "aarch64"},
        }
    if system == "Linux":
        details, _ = LinuxPlatformAdapter().identify()
        actual = dict(details)
        actual["operating_system"] = system
        actual["architecture"] = machine
        actual["supported"] = is_supported_linux_platform(
            {**actual, "supported": True}
        )
        return actual
    if system == "Windows":
        details, _ = WindowsPlatformAdapter().identify()
        actual = dict(details)
        actual["operating_system"] = system
        actual["architecture"] = machine
        actual["supported"] = is_supported_windows_platform(
            {**actual, "supported": True}
        )
        return actual
    return {
        "operating_system": system,
        "architecture": machine,
        "supported": False,
    }


def _preflight_error(
    result: PlanningResult,
    context: ExecutionContext,
    adapter: InstallerAdapter,
    authorization: ExecutionAuthorization,
) -> tuple[str, str] | None:
    plan = result.plan
    if not result.is_executable or result.blocking_issues:
        return "plan.blocked", "executor.plan.blocked"
    if not plan.actions or not any(action.required for action in plan.actions):
        return "plan.empty", "executor.plan.invalid"
    if not result.repo_root or context.repo_root != result.repo_root:
        return "repository_mismatch", "executor.context.mismatch"
    if (
        not plan.platform_supported
        or plan.deployment != "local"
        or plan.provider != "ollama"
    ):
        return "target_unsupported", "executor.target.unsupported"

    actual = _runtime_platform_info()
    if not actual["supported"] or not _target_platform_matches(plan, actual):
        return "target_unsupported", "executor.target.unsupported"
    try:
        adapter_support = adapter.supports(actual)
    except Exception:  # noqa: BLE001 - adapter capability errors fail closed
        return "adapter_check_failed", "executor.adapter.unsupported"
    if not isinstance(adapter_support, bool) or not adapter_support:
        return "adapter_unsupported", "executor.adapter.unsupported"

    try:
        ordered = topological_actions(plan.actions)
    except (TypeError, ValueError):
        return "plan_graph_invalid", "executor.plan.invalid"
    if not ordered:
        return "plan.empty", "executor.plan.invalid"

    actions = {action.action_id: action for action in plan.actions}
    platform_gate = actions.get("platform.verify")
    bootstrap_gate = actions.get("bootstrap.verify")
    final_gate = actions.get("installation.verify")
    if (
        platform_gate is None
        or platform_gate.action_type != ActionType.VERIFY
        or not platform_gate.required
        or platform_gate.check_ids != ("platform.support",)
        or bootstrap_gate is None
        or bootstrap_gate.action_type != ActionType.VERIFY
        or not bootstrap_gate.required
        or bootstrap_gate.check_ids
        or final_gate is None
        or final_gate.action_type != ActionType.VERIFY
        or not final_gate.required
        or final_gate.check_ids
        != tuple(
            check_id
            for check_id in CHECK_IDS
            if check_id not in {"tool.homebrew", "service.api", "service.frontend"}
        )
    ):
        return "plan_gates_missing", "executor.plan.invalid"
    target = final_gate.description_params
    target_endpoint, endpoint_error = validate_loopback_http_url(
        target.get("ollama_base_url", "")
    )
    target_dimension = target.get("embedding_dimension", "")
    if (
        target.get("chat_provider") != "ollama"
        or target.get("embedding_provider") != "ollama"
        or not target.get("chat_model")
        or not target.get("embedding_model")
        or endpoint_error is not None
        or not re.fullmatch(r"[1-9][0-9]{0,5}", target_dimension)
    ):
        return "configuration_target_invalid", "executor.plan.invalid"
    for action in plan.actions:
        if action.action_id in {
            "config.reuse",
            "config.configure",
            "config.models.configure",
        }:
            config_params = action.description_params
            expected_config = {
                "chat_provider": target["chat_provider"],
                "chat_model": target["chat_model"],
                "embedding_provider": target["embedding_provider"],
                "embedding_model": target["embedding_model"],
                "embedding_dimension": target_dimension,
            }
            # Each executable configuration target is complete; target mismatch
            # is rejected before any mutation begins.
            if any(
                config_params.get(key) != value
                for key, value in expected_config.items()
            ):
                return "configuration_target_invalid", "executor.plan.invalid"
            configured_endpoint, configured_error = validate_loopback_http_url(
                config_params.get("ollama_base_url", "")
            )
            if configured_error is not None or configured_endpoint != target_endpoint:
                return "configuration_target_invalid", "executor.plan.invalid"
        if action.action_id in {"model.chat.final_verify", "model.chat.verify"} and (
            action.model_name != target["chat_model"]
            or validate_loopback_http_url(action.service_endpoint or "")[0]
            != target_endpoint
        ):
            return "configuration_target_invalid", "executor.plan.invalid"
        if action.action_id in {
            "model.embedding.final_verify",
            "model.embedding.verify",
        } and (
            action.model_name != target["embedding_model"]
            or validate_loopback_http_url(action.service_endpoint or "")[0]
            != target_endpoint
        ):
            return "configuration_target_invalid", "executor.plan.invalid"
        if action.action_id == "embedding.dimension.verify" and (
            action.model_name != target["embedding_model"]
            or validate_loopback_http_url(action.service_endpoint or "")[0]
            != target_endpoint
            or action.description_params.get("embedding_dimension") != target_dimension
        ):
            return "configuration_target_invalid", "executor.plan.invalid"
        if action.action_id == "ollama.service.verify" and (
            validate_loopback_http_url(action.service_endpoint or "")[0]
            != target_endpoint
        ):
            return "configuration_target_invalid", "executor.plan.invalid"
    capability_errors = validate_installation_capabilities(plan, final_gate.check_ids)
    if capability_errors:
        return capability_errors[0], "executor.plan.invalid"

    required_checks = set(final_gate.check_ids)
    check_actions = {
        check_id: [
            action
            for action in plan.actions
            if action.action_id != final_gate.action_id
            and action.required
            and check_id in action.check_ids
        ]
        for check_id in required_checks
    }
    if any(not matches for matches in check_actions.values()):
        return "installation_capability_missing", "executor.plan.invalid"
    if not {"widget.bundle", "embedding.dimension"} <= set(final_gate.verification_ids):
        return "installation_verification_missing", "executor.plan.invalid"
    typed_sources = {
        verification_id: [
            action
            for action in plan.actions
            if action.action_id != final_gate.action_id
            and verification_id in action.verification_ids
        ]
        for verification_id in final_gate.verification_ids
    }
    if any(
        not typed_sources.get(key) for key in ("widget.bundle", "embedding.dimension")
    ):
        return "installation_verification_missing", "executor.plan.invalid"
    for action in plan.actions:
        if action.action_type == ActionType.DOWNLOAD and (
            action.condition != ActionCondition.IF_CHECKS_FAIL
            or action.confirmation_type != ConfirmationType.INDIVIDUAL
            or not action.model_name
            or not action.service_endpoint
        ):
            return "model_download_guard_invalid", "executor.plan.invalid"
        if action.action_type == ActionType.DOWNLOAD:
            source = actions[action.condition_source_action_ids[0]]
            if (
                source.model_name != action.model_name
                or source.service_endpoint != action.service_endpoint
                or not action.required
            ):
                return "model_download_target_invalid", "executor.plan.invalid"

    def ancestors(action: InstallAction) -> set[str]:
        found: set[str] = set()
        pending = list(action.depends_on)
        while pending:
            current = pending.pop()
            if current in found:
                continue
            found.add(current)
            pending.extend(actions[current].depends_on)
        return found

    if not {
        item.action_id for group in typed_sources.values() for item in group
    } <= ancestors(final_gate):
        return "installation_verification_order_invalid", "executor.plan.invalid"

    for check_id in ("ollama.chat_model", "ollama.embedding_model"):
        verifiers = [
            action
            for action in plan.actions
            if action.required
            and action.action_type == ActionType.VERIFY
            and check_id in action.check_ids
            and action.model_name
            and action.service_endpoint
        ]
        if not verifiers:
            return "model_verification_missing", "executor.plan.invalid"
        expected_final_id = (
            "model.chat.final_verify"
            if check_id == "ollama.chat_model"
            else "model.embedding.final_verify"
        )
        if len(verifiers) != 1 or verifiers[0].action_id != expected_final_id:
            return "model_verification_source_ambiguous", "executor.plan.invalid"
        identities = {
            (action.model_name, action.service_endpoint) for action in verifiers
        }
        identities.update(
            (action.model_name, action.service_endpoint)
            for action in plan.actions
            if action.action_type == ActionType.DOWNLOAD
            and check_id in action.check_ids
        )
        if len(identities) != 1:
            return "model_target_inconsistent", "executor.plan.invalid"
        for verifier in verifiers:
            verifier_ancestors = ancestors(verifier)
            has_endpoint_gate = any(
                candidate.action_type == ActionType.VERIFY
                and "ollama.service" in candidate.check_ids
                and candidate.service_endpoint == verifier.service_endpoint
                and candidate.action_id in verifier_ancestors
                for candidate in plan.actions
            )
            has_configuration_gate = any(
                candidate.action_id in verifier_ancestors
                and {"config.required", "config.provider"} <= set(candidate.check_ids)
                and candidate.action_type
                in {ActionType.REUSE, ActionType.CONFIGURE, ActionType.VERIFY}
                for candidate in plan.actions
            )
            if not has_endpoint_gate or not has_configuration_gate:
                return "model_prerequisite_missing", "executor.plan.invalid"

    for download in (
        action for action in plan.actions if action.action_type == ActionType.DOWNLOAD
    ):
        download_ancestors = ancestors(download)
        has_service = any(
            candidate.action_type == ActionType.VERIFY
            and "ollama.service" in candidate.check_ids
            and candidate.service_endpoint == download.service_endpoint
            and candidate.action_id in download_ancestors
            for candidate in plan.actions
        )
        has_config = any(
            candidate.action_id in download_ancestors
            and {"config.required", "config.provider"} <= set(candidate.check_ids)
            and candidate.action_type
            in {ActionType.REUSE, ActionType.CONFIGURE, ActionType.VERIFY}
            for candidate in plan.actions
        )
        if not has_service or not has_config:
            return "model_download_prerequisite_missing", "executor.plan.invalid"

    service_sources = [
        action
        for action in plan.actions
        if action.required
        and action.action_type == ActionType.VERIFY
        and "ollama.service" in action.check_ids
        and action.action_id in ancestors(final_gate)
    ]
    widget_sources = [
        action
        for action in plan.actions
        if action.required
        and "widget.bundle" in action.verification_ids
        and action.action_id in ancestors(final_gate)
    ]
    dimension_sources = [
        action
        for action in plan.actions
        if action.required
        and "embedding.dimension" in action.verification_ids
        and action.action_id in ancestors(final_gate)
    ]
    if (
        len(service_sources) != 1
        or service_sources[0].action_id != "ollama.service.verify"
        or len(widget_sources) != 1
        or widget_sources[0].action_type not in {ActionType.BUILD, ActionType.VERIFY}
        or widget_sources[0].action_id not in {"widget.build", "widget.verify"}
        or len(dimension_sources) != 1
        or dimension_sources[0].action_id != "embedding.dimension.verify"
    ):
        return "verification_source_ambiguous", "executor.plan.invalid"

    required_closure = {action.action_id for action in plan.actions if action.required}
    for action in plan.actions:
        if action.action_id in required_closure:
            required_closure.update(ancestors(action))

    for action in plan.actions:
        if action.action_type in _MUTATING_TYPES:
            if not {"platform.verify", "bootstrap.verify"} <= ancestors(action):
                return "mutation_gate_missing", "executor.plan.invalid"
            if action.confirmation_type == ConfirmationType.NONE:
                return "mutation_confirmation_missing", "executor.authorization.invalid"
        sensitive = action.action_type != ActionType.STOP_TEMPORARY_SERVICE and (
            action.requires_privilege
            or action.action_id in _HOMEBREW_BACKED_INSTALLS
            or (
                action.action_id.startswith("homebrew.")
                and action.action_type in _MUTATING_TYPES
            )
            or action.action_type in _INDIVIDUAL_TYPES
        )
        if sensitive and action.confirmation_type != ConfirmationType.INDIVIDUAL:
            return "individual_confirmation_missing", "executor.authorization.invalid"
        if (
            action.required
            and action.confirmation_type == ConfirmationType.INDIVIDUAL
            and action.action_type != ActionType.STOP_TEMPORARY_SERVICE
            and action.condition == ActionCondition.ALWAYS
            and action.action_id not in authorization.individually_confirmed_action_ids
        ):
            return "individual_confirmation_missing", "executor.authorization.invalid"
        if action.action_type == ActionType.STOP_TEMPORARY_SERVICE and (
            action.condition != ActionCondition.IF_ACTION_STARTED
            or action.dependency_policy != DependencyPolicy.REQUIRE_COMPLETION
            or action.confirmation_type != ConfirmationType.NONE
        ):
            return "cleanup_contract_invalid", "executor.plan.invalid"
        if action.action_type != ActionType.SKIP:
            try:
                supported = adapter.supports_action(action)
            except Exception:  # noqa: BLE001 - adapter capability errors fail closed
                return "adapter_check_failed", "executor.adapter.unsupported"
            if not isinstance(supported, bool):
                return "adapter_action_unsupported", "executor.adapter.unsupported"
            if not supported and action.action_id in required_closure:
                return "adapter_action_unsupported", "executor.adapter.unsupported"

    required_action_ids = {
        action.action_id for action in plan.actions if action.required
    }
    if not required_action_ids - {final_gate.action_id} <= ancestors(final_gate):
        return "final_gate_incomplete", "executor.plan.invalid"

    action_ids = set(actions)
    if not authorization.plan_confirmed:
        return "plan_not_confirmed", "executor.authorization.required"
    if authorization.plan_fingerprint != planning_fingerprint(result, context):
        return "authorization_mismatch", "executor.authorization.mismatch"
    if authorization.individually_confirmed_action_ids - action_ids:
        return "authorization_action_unknown", "executor.authorization.invalid"
    binding_validator = getattr(adapter, "validate_execution_binding", None)
    if binding_validator is not None:
        try:
            binding_valid = binding_validator(result, context, authorization)
        except Exception:  # noqa: BLE001 - integration binding fails closed
            binding_valid = False
        if binding_valid is not True:
            return "adapter_execution_binding_invalid", "executor.plan.invalid"
    return None


def execute_installation(
    planning_result: PlanningResult,
    context: ExecutionContext,
    adapter: InstallerAdapter,
    authorization: ExecutionAuthorization,
    *,
    on_progress: ProgressCallback | None = None,
    cancellation: CancellationToken | None = None,
    on_effective_context: Callable[[ExecutionContext], None] | None = None,
) -> InstallationResult:
    """Execute one confirmed plan synchronously and preserve acquired cleanup duties.

    Adapter exceptions and display strings are deliberately not copied into the
    result. Resource-producing adapters must synchronously register an opaque
    handle as soon as they acquire the resource, before any later fallible work.
    """
    if not isinstance(planning_result, PlanningResult):
        raise TypeError("planning_result must be a PlanningResult")
    if not isinstance(context, ExecutionContext):
        raise TypeError("context must be an ExecutionContext")
    if not isinstance(authorization, ExecutionAuthorization):
        raise TypeError("authorization must be an ExecutionAuthorization")
    if cancellation is None:
        cancellation = CancellationToken()

    plan = planning_result.plan
    try:
        ordered = topological_actions(plan.actions)
    except (TypeError, ValueError):
        ordered = ()
    preflight = _preflight_error(planning_result, context, adapter, authorization)
    if preflight is not None:
        code, key = preflight
        status = (
            InstallationStatus.INCOMPLETE
            if code
            in {
                "plan.blocked",
                "plan.empty",
                "plan_not_confirmed",
                "authorization_mismatch",
                "individual_confirmation_missing",
                "adapter_unsupported",
                "adapter_action_unsupported",
                "target_unsupported",
            }
            else InstallationStatus.FAILED
        )
        results = tuple(
            _safe_result(
                action,
                ActionStatus.BLOCKED,
                "executor.action.blocked",
                error_code=code,
                owned_service_started=False
                if action.action_type == ActionType.START_TEMPORARY_SERVICE
                else None,
            )
            for action in ordered
        )
        return InstallationResult(status, plan, results, False, (key,))

    if cancellation.is_cancelled:
        cancelled = tuple(
            _safe_result(
                action,
                ActionStatus.CANCELLED,
                "executor.action.cancelled",
                owned_service_started=False
                if action.action_type == ActionType.START_TEMPORARY_SERVICE
                else None,
            )
            for action in ordered
            if action.action_type != ActionType.STOP_TEMPORARY_SERVICE
        )
        results_by_id = {result.action_id: result for result in cancelled}
        for action in ordered:
            if action.action_type == ActionType.STOP_TEMPORARY_SERVICE:
                start = results_by_id.get(action.condition_action_id or "")
                results_by_id[action.action_id] = (
                    _safe_result(
                        action,
                        ActionStatus.SKIPPED,
                        "executor.action.skipped",
                        condition_was_met=False,
                    )
                    if start is not None
                    else _safe_result(
                        action, ActionStatus.BLOCKED, "executor.action.blocked"
                    )
                )
        return InstallationResult(
            InstallationStatus.CANCELLED,
            plan,
            tuple(results_by_id[action.action_id] for action in ordered),
            False,
        )

    results: dict[str, ActionResult] = {}
    effective_context = context
    owned: dict[str, OwnedResource] = {}
    limitations: list[str] = []
    callback_enabled = on_progress is not None
    callback_failed = False
    halted = False
    cancelled_run = False
    required_failure = False
    cleanup_failure = False
    cleanup_attempted: set[str] = set()

    def emit(
        event_action: InstallAction, status: ActionStatus, **values: object
    ) -> None:
        nonlocal callback_enabled, callback_failed, cancelled_run
        if not callback_enabled or on_progress is None:
            return
        try:
            emitted = _emit(on_progress, event_action.action_id, status, **values)
        except KeyboardInterrupt:
            emitted = False
            cancellation.cancel()
            cancelled_run = True
        if not emitted:
            callback_enabled = False
            callback_failed = True

    def register_for(
        action: InstallAction,
    ) -> tuple[ResourceRegistrationCallback, Callable[[], None]]:
        active = True

        def register(handle: object) -> None:
            if not active:
                raise ValueError("resource registration is valid only while starting")
            if action.action_type != ActionType.START_TEMPORARY_SERVICE:
                raise ValueError("only a temporary service start may own a resource")
            if handle is None or action.action_id in owned:
                raise ValueError("invalid or duplicate temporary resource registration")
            marker = getattr(handle, "mark_registered", None)
            try:
                owned[action.action_id] = OwnedResource(action.action_id, handle)
                if callable(marker):
                    marker()
            except BaseException:
                # Keep registration atomic with respect to KeyboardInterrupt:
                # either the adapter retains cleanup responsibility or the
                # Executor has the resource, never both/neither.
                owned.pop(action.action_id, None)
                if callable(marker):
                    marker(False)
                raise

        def revoke() -> None:
            nonlocal active
            active = False

        return register, revoke

    active_progress: dict[str, bool] = {}

    def adapter_progress(action: InstallAction) -> ProgressCallback:
        active_progress[action.action_id] = True

        def receive(event: ProgressEvent) -> None:
            nonlocal callback_enabled, callback_failed, cancelled_run
            if (
                not isinstance(event, ProgressEvent)
                or event.action_id != action.action_id
                or event.status != ActionStatus.RUNNING
                or event.unit not in _SAFE_UNITS | {None}
                or not active_progress.get(action.action_id, False)
            ):
                limitations.append("executor.progress.invalid_adapter_event")
                return
            if callback_enabled and on_progress is not None:
                try:
                    emitted = _emit(
                        on_progress,
                        action.action_id,
                        ActionStatus.RUNNING,
                        completed=event.completed,
                        total=event.total,
                        unit=event.unit,
                        elapsed_seconds=event.elapsed_seconds,
                        speed=event.speed,
                        eta_seconds=event.eta_seconds,
                    )
                except KeyboardInterrupt:
                    emitted = False
                    cancellation.cancel()
                    cancelled_run = True
                if not emitted:
                    callback_enabled = False
                    callback_failed = True

        return receive

    def mark(action: InstallAction, result: ActionResult) -> None:
        results[action.action_id] = result
        emit(action, result.status)

    def perform_cleanup(action: InstallAction) -> ActionResult:
        """Run and validate cleanup once, independently of ordinary cancellation."""
        nonlocal cleanup_failure
        start_id = action.condition_action_id or ""
        if action.action_id in cleanup_attempted:
            return results.get(action.action_id) or _safe_result(
                action,
                ActionStatus.FAILED,
                "executor.action.failed",
                condition_was_met=True,
                error_code="cleanup_already_attempted",
            )
        cleanup_attempted.add(action.action_id)
        resource = owned.get(start_id)
        if resource is None:
            return _safe_result(
                action,
                ActionStatus.SKIPPED,
                "executor.action.skipped",
                condition_was_met=False,
            )

        emit(action, ActionStatus.RUNNING)
        register_resource, revoke_registration = register_for(action)
        try:
            adapter_result = adapter.execute(
                action,
                effective_context,
                cancellation=CancellationToken(),
                prior_results=tuple(
                    results[item.action_id]
                    for item in ordered
                    if item.action_id in results
                ),
                owned_resources=(resource,),
                register_owned_resource=register_resource,
                on_progress=adapter_progress(action),
            )
            if type(adapter_result) is not ActionResult:
                raise ValueError("adapter returned an invalid result type")
            if adapter_result.action_id != action.action_id:
                raise ValueError("adapter returned a result for another action")
            if adapter_result.status not in {
                ActionStatus.SUCCESS,
                ActionStatus.FAILED,
                ActionStatus.CANCELLED,
            }:
                raise ValueError("adapter returned an invalid terminal status")
            if (
                adapter_result.condition_was_met is not None
                or adapter_result.owned_service_started is not None
                or adapter_result.bootstrap_ready is not None
                or adapter_result.satisfied_check_ids
                or adapter_result.satisfied_verification_ids
                or adapter_result.condition_evidence
            ):
                raise ValueError("cleanup returned unrelated evidence")
            status = (
                ActionStatus.SUCCESS
                if adapter_result.status == ActionStatus.SUCCESS
                else ActionStatus.FAILED
            )
            result = _safe_result(
                action,
                status,
                _progress_key(status),
                condition_was_met=True,
                error_code=(
                    None
                    if status == ActionStatus.SUCCESS
                    else "cleanup_interrupted"
                    if adapter_result.status == ActionStatus.CANCELLED
                    else "cleanup_failed"
                ),
                exit_code=adapter_result.exit_code,
            )
        except KeyboardInterrupt:
            cleanup_failure = True
            limitations.append("executor.cleanup.incomplete")
            result = _safe_result(
                action,
                ActionStatus.FAILED,
                "executor.action.failed",
                condition_was_met=True,
                error_code="cleanup_interrupted",
            )
        except Exception:  # noqa: BLE001 - cleanup diagnostics are sanitized
            cleanup_failure = True
            limitations.append("executor.cleanup.incomplete")
            result = _safe_result(
                action,
                ActionStatus.FAILED,
                "executor.action.failed",
                condition_was_met=True,
                error_code="cleanup_failed",
            )
        finally:
            revoke_registration()
            active_progress[action.action_id] = False

        if result.status == ActionStatus.SUCCESS:
            owned.pop(start_id, None)
        else:
            cleanup_failure = True
            limitations.append("executor.cleanup.incomplete")
        return result

    def block_remaining(action: InstallAction, status: ActionStatus) -> None:
        if action.action_id in results:
            return
        mark(
            action,
            _safe_result(
                action,
                status,
                _progress_key(status),
                error_code=(
                    "execution_cancelled"
                    if status == ActionStatus.CANCELLED
                    else "execution_blocked"
                ),
                owned_service_started=False
                if action.action_type == ActionType.START_TEMPORARY_SERVICE
                else None,
            ),
        )

    try:
        for action in ordered:
            if action.action_id in results:
                continue
            cleanup = action.action_type == ActionType.STOP_TEMPORARY_SERVICE
            if cleanup:
                start_result = results.get(action.condition_action_id or "")
                has_resource = action.condition_action_id in owned
                if start_result is None:
                    mark(
                        action,
                        _safe_result(
                            action,
                            ActionStatus.BLOCKED,
                            "executor.action.blocked",
                            error_code="cleanup_owner_unknown",
                        ),
                    )
                    cleanup_failure = True
                    continue
                if not has_resource:
                    mark(
                        action,
                        _safe_result(
                            action,
                            ActionStatus.SKIPPED,
                            "executor.action.skipped",
                            condition_was_met=False,
                        ),
                    )
                    continue
            elif cancellation.is_cancelled or cancelled_run:
                cancelled_run = True
                block_remaining(action, ActionStatus.CANCELLED)
                continue
            elif halted:
                block_remaining(action, ActionStatus.BLOCKED)
                continue

            if action.action_type == ActionType.SKIP:
                status = (
                    ActionStatus.CANCELLED
                    if cancellation.is_cancelled
                    else ActionStatus.SKIPPED
                )
                mark(action, _safe_result(action, status, _progress_key(status)))
                continue

            if not cleanup:
                try:
                    action_supported = adapter.supports_action(action)
                except Exception:  # noqa: BLE001 - capability checks fail closed
                    action_supported = False
                if not action_supported:
                    mark(
                        action,
                        _safe_result(
                            action,
                            ActionStatus.BLOCKED,
                            "executor.action.blocked",
                            error_code="adapter_action_unsupported",
                            owned_service_started=False
                            if action.action_type == ActionType.START_TEMPORARY_SERVICE
                            else None,
                        ),
                    )
                    if action.required:
                        halted = True
                    continue

            deps_ok = True
            for dependency_id in action.depends_on:
                dependency = next(
                    item for item in plan.actions if item.action_id == dependency_id
                )
                dep_result = results.get(dependency_id)
                if action.dependency_policy == DependencyPolicy.REQUIRE_COMPLETION:
                    accepted = dep_result is not None and dep_result.status not in {
                        ActionStatus.PENDING,
                        ActionStatus.RUNNING,
                    }
                else:
                    accepted = InstallationResult._dependency_satisfied(
                        action, dependency, dep_result
                    )
                if not accepted:
                    deps_ok = False
                    break
            if not deps_ok:
                status = ActionStatus.BLOCKED
                mark(
                    action,
                    _safe_result(
                        action,
                        status,
                        "executor.action.blocked",
                        condition_was_met=True if cleanup else None,
                        error_code="dependency_unsatisfied",
                        owned_service_started=False
                        if action.action_type == ActionType.START_TEMPORARY_SERVICE
                        else None,
                    ),
                )
                if action.required and not cleanup:
                    halted = True
                continue

            condition_outcome: bool | None = None
            if action.condition == ActionCondition.IF_ACTION_STARTED:
                condition_outcome = bool(action.condition_action_id in owned)
                if not condition_outcome:
                    mark(
                        action,
                        _safe_result(
                            action,
                            ActionStatus.SKIPPED,
                            "executor.action.skipped",
                            condition_was_met=False,
                        ),
                    )
                    continue
            elif action.condition == ActionCondition.IF_CHECKS_FAIL:
                source_id = action.condition_source_action_ids[0]
                source_result = results.get(source_id)
                evidence_by_id = (
                    {item.check_id: item for item in source_result.condition_evidence}
                    if source_result is not None
                    and source_result.status == ActionStatus.SUCCESS
                    else {}
                )
                evidence = [
                    evidence_by_id.get(check_id)
                    for check_id in action.condition_check_ids
                ]
                if any(
                    item is None
                    or item.model_name != action.model_name
                    or item.service_endpoint != action.service_endpoint
                    or item.outcome
                    in {ConditionOutcome.UNKNOWN, ConditionOutcome.ERROR}
                    for item in evidence
                ):
                    mark(
                        action,
                        _safe_result(
                            action,
                            ActionStatus.BLOCKED,
                            "executor.action.blocked",
                            error_code="condition_unverified",
                        ),
                    )
                    if action.required:
                        halted = True
                    continue
                if all(
                    item.outcome == ConditionOutcome.PRESENT
                    for item in evidence
                    if item
                ):
                    mark(
                        action,
                        _safe_result(
                            action,
                            ActionStatus.SKIPPED,
                            "executor.action.skipped",
                            condition_was_met=False,
                        ),
                    )
                    continue
                if not all(
                    item.outcome == ConditionOutcome.MISSING
                    for item in evidence
                    if item
                ):
                    mark(
                        action,
                        _safe_result(
                            action,
                            ActionStatus.BLOCKED,
                            "executor.action.blocked",
                            error_code="condition_conflict",
                        ),
                    )
                    if action.required:
                        halted = True
                    continue
                condition_outcome = True

            if cleanup:
                mark(action, perform_cleanup(action))
                continue

            if (
                action.confirmation_type == ConfirmationType.INDIVIDUAL
                and action.action_id
                not in authorization.individually_confirmed_action_ids
            ):
                status = ActionStatus.BLOCKED
                mark(
                    action,
                    _safe_result(
                        action,
                        status,
                        _progress_key(status),
                        condition_was_met=condition_outcome,
                        error_code="individual_confirmation_required"
                        if action.required
                        else None,
                        owned_service_started=False
                        if action.action_type == ActionType.START_TEMPORARY_SERVICE
                        else None,
                    ),
                )
                if action.required:
                    halted = True
                continue

            if cancellation.is_cancelled and not cleanup:
                cancelled_run = True
                block_remaining(action, ActionStatus.CANCELLED)
                continue

            emit(action, ActionStatus.RUNNING)
            if cancellation.is_cancelled and not cleanup:
                cancelled_run = True
                block_remaining(action, ActionStatus.CANCELLED)
                continue
            resources_for_action = (
                (owned[action.condition_action_id],)
                if cleanup and action.condition_action_id in owned
                else ()
            )
            prior_results = tuple(
                results[item.action_id] for item in ordered if item.action_id in results
            )
            register_resource, revoke_registration = register_for(action)
            cleanup_token = CancellationToken()
            progress_callback = adapter_progress(action)
            result: ActionResult | None = None
            try:
                adapter_result = adapter.execute(
                    action,
                    effective_context,
                    cancellation=cleanup_token if cleanup else cancellation,
                    prior_results=prior_results,
                    owned_resources=resources_for_action,
                    register_owned_resource=register_resource,
                    on_progress=progress_callback,
                )
            except KeyboardInterrupt:
                cancellation.cancel()
                cancelled_run = True
                result = _safe_result(
                    action,
                    ActionStatus.CANCELLED,
                    "executor.action.cancelled",
                    condition_was_met=condition_outcome,
                    owned_service_started=action.action_id in owned
                    if action.action_type == ActionType.START_TEMPORARY_SERVICE
                    else None,
                    error_code="adapter_cancelled",
                )
            except Exception:  # noqa: BLE001 - adapter failures must be sanitized
                result = _safe_result(
                    action,
                    ActionStatus.FAILED,
                    "executor.action.failed",
                    condition_was_met=condition_outcome,
                    owned_service_started=action.action_id in owned
                    if action.action_type == ActionType.START_TEMPORARY_SERVICE
                    else None,
                    error_code="adapter_failed",
                )
            finally:
                revoke_registration()
                active_progress[action.action_id] = False
            handoff_context: ExecutionContext | None = None
            if result is None:
                try:
                    if type(adapter_result) is not ActionResult:
                        raise ValueError("adapter returned an invalid result type")
                    if adapter_result.action_id != action.action_id:
                        raise ValueError("adapter returned a result for another action")
                    allowed_adapter_statuses = {
                        ActionStatus.SUCCESS,
                        ActionStatus.FAILED,
                        ActionStatus.CANCELLED,
                    }
                    if action.action_id in {
                        "model.chat.download",
                        "model.embedding.download",
                    }:
                        allowed_adapter_statuses.add(ActionStatus.SKIPPED)
                    if adapter_result.status not in allowed_adapter_statuses:
                        raise ValueError("adapter returned an invalid terminal status")
                    if adapter_result.condition_was_met is not None:
                        raise ValueError("adapter cannot decide action conditions")
                    if adapter_result.owned_service_started is not None:
                        raise ValueError("adapter cannot assert resource ownership")
                    if (
                        adapter_result.bootstrap_ready is not None
                        and action.action_id != "bootstrap.verify"
                    ):
                        raise ValueError("only the Bootstrap gate may report readiness")
                    if not set(adapter_result.satisfied_check_ids) <= set(
                        action.check_ids
                    ):
                        raise ValueError("adapter returned unrelated check evidence")
                    if not set(adapter_result.satisfied_verification_ids) <= set(
                        action.verification_ids
                    ):
                        raise ValueError(
                            "adapter returned unrelated verification evidence"
                        )
                    if action.action_id == "installation.verify":
                        available_verifications = {
                            verification_id
                            for prior in prior_results
                            if prior.status == ActionStatus.SUCCESS
                            for verification_id in prior.satisfied_verification_ids
                        }
                        if (
                            not set(adapter_result.satisfied_verification_ids)
                            <= available_verifications
                        ):
                            raise ValueError(
                                "final verification cites unavailable evidence"
                            )
                        prior_by_id = {item.action_id: item for item in prior_results}
                        for check_id, verifier_id in (
                            ("ollama.service", "ollama.service.verify"),
                            ("ollama.chat_model", "model.chat.final_verify"),
                            (
                                "ollama.embedding_model",
                                "model.embedding.final_verify",
                            ),
                        ):
                            if check_id not in adapter_result.satisfied_check_ids:
                                continue
                            probe = prior_by_id.get(verifier_id)
                            if probe is None or probe.status != ActionStatus.SUCCESS:
                                raise ValueError(
                                    "final verification cites a missing probe"
                                )
                            target = next(
                                item
                                for item in plan.actions
                                if item.action_id == verifier_id
                            )
                            evidence = {
                                item.check_id: item for item in probe.condition_evidence
                            }.get(check_id)
                            if (
                                evidence is None
                                or evidence.outcome != ConditionOutcome.PRESENT
                                or evidence.model_name != target.model_name
                                or evidence.service_endpoint != target.service_endpoint
                            ):
                                raise ValueError(
                                    "final verification cites mismatched probe evidence"
                                )
                    if adapter_result.condition_evidence:
                        guarded_download_skip = (
                            action.action_id
                            in {"model.chat.download", "model.embedding.download"}
                            and action.action_type == ActionType.DOWNLOAD
                            and action.condition == ActionCondition.IF_CHECKS_FAIL
                            and adapter_result.status == ActionStatus.SKIPPED
                        )
                        if (
                            action.action_type != ActionType.VERIFY
                            and not guarded_download_skip
                        ):
                            raise ValueError(
                                "only VERIFY or guarded download skip may return condition evidence"
                            )
                        if any(
                            item.check_id not in action.check_ids
                            or item.model_name != action.model_name
                            or item.service_endpoint != action.service_endpoint
                            for item in adapter_result.condition_evidence
                        ):
                            raise ValueError(
                                "adapter returned mismatched condition evidence"
                            )
                    result_condition_outcome = condition_outcome
                    if adapter_result.status == ActionStatus.SKIPPED:
                        if (
                            action.action_id
                            not in {"model.chat.download", "model.embedding.download"}
                            or action.action_type != ActionType.DOWNLOAD
                            or action.condition != ActionCondition.IF_CHECKS_FAIL
                            or condition_outcome is not True
                            or {
                                item.check_id
                                for item in adapter_result.condition_evidence
                            }
                            != set(action.condition_check_ids)
                            or any(
                                item.outcome != ConditionOutcome.PRESENT
                                or item.model_name != action.model_name
                                or item.service_endpoint != action.service_endpoint
                                for item in adapter_result.condition_evidence
                            )
                        ):
                            raise ValueError(
                                "conditional download skip requires fresh matching present evidence"
                            )
                        # The Executor, not the Adapter, owns guard evaluation.
                        result_condition_outcome = False
                    if (
                        action.action_type == ActionType.START_TEMPORARY_SERVICE
                        and adapter_result.status == ActionStatus.SUCCESS
                        and action.action_id not in owned
                    ):
                        # A healthy pre-existing service may be reused; SUCCESS alone
                        # is not ownership, and its linked cleanup will be skipped.
                        pass
                    safe_status = adapter_result.status
                    if safe_status == ActionStatus.CANCELLED:
                        cancellation.cancel()
                        cancelled_run = True
                    result = _safe_result(
                        action,
                        safe_status,
                        _progress_key(safe_status),
                        message_params=_safe_adapter_message_params(adapter_result),
                        post_install_diagnostic=_safe_post_install_diagnostic(
                            action, adapter_result
                        ),
                        command_failure_diagnostic=_safe_command_failure_diagnostic(
                            action, adapter_result
                        ),
                        satisfied_check_ids=adapter_result.satisfied_check_ids,
                        satisfied_verification_ids=adapter_result.satisfied_verification_ids,
                        condition_evidence=adapter_result.condition_evidence,
                        condition_was_met=result_condition_outcome,
                        owned_service_started=action.action_id in owned
                        if action.action_type == ActionType.START_TEMPORARY_SERVICE
                        else None,
                        bootstrap_ready=adapter_result.bootstrap_ready,
                        error_code=(
                            _adapter_failure_code(adapter_result.error_code)
                            if safe_status == ActionStatus.FAILED
                            else "adapter_cancelled"
                            if safe_status == ActionStatus.CANCELLED
                            else None
                        ),
                        exit_code=adapter_result.exit_code,
                    )
                    if adapter_result.context_update is not None:
                        handoff_context = _validate_context_update(
                            action, adapter_result, effective_context
                        )
                        effective_context = handoff_context
                except (TypeError, ValueError):
                    result = _safe_result(
                        action,
                        ActionStatus.FAILED,
                        "executor.action.failed",
                        condition_was_met=condition_outcome,
                        owned_service_started=action.action_id in owned
                        if action.action_type == ActionType.START_TEMPORARY_SERVICE
                        else None,
                        error_code="adapter_result_invalid",
                    )

            mark(action, result)
            if handoff_context is not None and on_effective_context is not None:
                try:
                    # The result is already recorded. Handoff observer failures
                    # cannot rewrite a verified adapter result.
                    on_effective_context(handoff_context)
                except KeyboardInterrupt:
                    raise
                except Exception:  # noqa: BLE001 - observer errors are non-fatal
                    limitation = "executor.context.handoff_callback_failed"
                    if limitation not in limitations:
                        limitations.append(limitation)
            if cleanup:
                if result.status == ActionStatus.SUCCESS:
                    owned.pop(action.condition_action_id or "", None)
                else:
                    cleanup_failure = True
                    limitations.append("executor.cleanup.incomplete")
            if result.status == ActionStatus.FAILED:
                if action.required or cleanup:
                    required_failure = True
                    halted = True
                continue
            if result.status == ActionStatus.CANCELLED:
                cancelled_run = True
                cancellation.cancel()
                continue
            if (
                action.required
                and not cleanup
                and result.status == ActionStatus.SUCCESS
                and not InstallationResult._action_satisfied(action, result)
            ):
                # A completed probe may truthfully find a required condition
                # missing. Keep its evidence, stop ordinary work, and report
                # INCOMPLETE instead of treating the probe itself as an error.
                halted = True
            if action.required and result.status == ActionStatus.BLOCKED:
                halted = True

    except KeyboardInterrupt:
        cancellation.cancel()
        cancelled_run = True
        halted = True
    except Exception:  # noqa: BLE001 - fail closed and preserve cleanup duty
        required_failure = True
        halted = True
        limitations.append("executor.internal.failure")

    if halted or cancelled_run or required_failure:
        terminal_status = (
            ActionStatus.CANCELLED if cancelled_run else ActionStatus.BLOCKED
        )
        for pending_action in ordered:
            if (
                pending_action.action_type != ActionType.STOP_TEMPORARY_SERVICE
                and pending_action.action_id not in results
            ):
                mark(
                    pending_action,
                    _safe_result(
                        pending_action,
                        terminal_status,
                        _progress_key(terminal_status),
                        owned_service_started=pending_action.action_id in owned
                        if pending_action.action_type
                        == ActionType.START_TEMPORARY_SERVICE
                        else None,
                        error_code="execution_cancelled"
                        if cancelled_run
                        else "execution_interrupted",
                    ),
                )
        for cleanup_action in ordered:
            if (
                cleanup_action.action_type != ActionType.STOP_TEMPORARY_SERVICE
                or cleanup_action.action_id in results
            ):
                continue
            start_id = cleanup_action.condition_action_id or ""
            if start_id not in owned:
                mark(
                    cleanup_action,
                    _safe_result(
                        cleanup_action,
                        ActionStatus.SKIPPED,
                        "executor.action.skipped",
                        condition_was_met=False,
                    ),
                )
                continue
            mark(cleanup_action, perform_cleanup(cleanup_action))

    if callback_failed:
        limitations.append("executor.progress.callback_failed")
    if owned:
        limitations.append("executor.cleanup.resource_still_owned")
        cleanup_failure = True

    final_results = tuple(results[action.action_id] for action in ordered)
    satisfied = InstallationResult._satisfied_action_ids(
        {action.action_id: action for action in plan.actions}, final_results
    )
    required_ids = {action.action_id for action in plan.actions if action.required}
    if cleanup_failure or required_failure:
        status = InstallationStatus.FAILED
    elif cancelled_run or cancellation.is_cancelled:
        status = InstallationStatus.CANCELLED
    elif not required_ids <= satisfied:
        status = InstallationStatus.INCOMPLETE
    else:
        status = InstallationStatus.SUCCESS

    if status == InstallationStatus.SUCCESS:
        return InstallationResult(
            status, plan, final_results, True, tuple(dict.fromkeys(limitations))
        )

    return InstallationResult(
        status,
        plan,
        final_results,
        False,
        tuple(dict.fromkeys(limitations)),
    )


__all__ = [
    "ExecutionAuthorization",
    "execute_installation",
    "planning_fingerprint",
]
