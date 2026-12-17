"""macOS Apple Silicon installation actions with explicit, testable handlers."""

from __future__ import annotations

import hashlib
import ipaddress
import os
import platform
import re
import shutil
import stat
import subprocess
import tempfile
import time
from collections.abc import Mapping
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Protocol
from urllib.parse import urlsplit

from setup_cli.core.http import validate_loopback_http_url
from setup_cli.core.models import CheckResult, ProbeFailureReason, Status
from setup_cli.deployments.local import (
    _api_dependencies,
    _api_venv_python,
    _default_tool_version_probe_timeout_seconds,
    _find_python,
    _frontend_dependencies,
    _python_tool_check,
    _tool,
)
from setup_cli.installation.bootstrap import cli_bootstrap_ready
from setup_cli.installation.command import (
    InstallationCommandRunner,
    InstallCommandResult,
    safe_installation_environment,
)
from setup_cli.installation.configuration import (
    ConfigurationManager,
    ConfigurationPreview,
)
from setup_cli.installation.context import (
    ExecutionContext,
    discover_repository_pnpm,
)
from setup_cli.installation.context import (
    is_pnpm_javascript_entrypoint as _is_pnpm_javascript_entrypoint,
)
from setup_cli.installation.executor import ExecutionAuthorization
from setup_cli.installation.interfaces import InstallerAdapter
from setup_cli.installation.models import (
    ActionCondition,
    ActionResult,
    ActionStatus,
    ActionType,
    CancellationToken,
    CommandFailureDiagnostic,
    CommandFailureReason,
    CommandFailureStage,
    CommandFailureTool,
    ConditionEvidence,
    ConditionOutcome,
    ConfirmationType,
    ExecutableDiscovery,
    ExecutablePathClass,
    ExecutionContextUpdate,
    InstallAction,
    NpmErrorCode,
    OwnedResource,
    PostInstallDiagnostic,
    PostInstallStage,
    PostInstallTool,
    ProgressCallback,
    ProgressEvent,
    ResourceRegistrationCallback,
)
from setup_cli.installation.ollama import (
    OllamaHTTPClient,
    OwnedOllamaProcess,
    model_identity_valid,
    model_is_present,
    model_list_valid,
)
from setup_cli.installation.planner import ConfigurationState, PlanningResult
from setup_cli.installation.requirements import read_repository_requirements
from setup_cli.platforms.darwin import DarwinPlatformAdapter
from setup_cli.providers.ollama import check_installation_in_context

POST_INSTALL_VERSION_PROBE_TIMEOUT_SECONDS = 15.0


class CommandRunner(Protocol):
    def run(
        self,
        executable: Path,
        args: tuple[str, ...],
        context: ExecutionContext,
        *,
        cwd: Path,
        cancellation: CancellationToken,
        action_id: str,
        on_progress: ProgressCallback | None,
        extra_environment: Mapping[str, str] | None = None,
        timeout: float | None = None,
    ) -> InstallCommandResult: ...


_HOMEBREW_ROOTS = (Path("/opt/homebrew"), Path("/usr/local"))


_TOOL_ACTIONS = {
    "homebrew.reuse": ("tool.homebrew", None, ActionType.REUSE, False),
    "node.reuse": ("tool.node", "node", ActionType.REUSE, False),
    "node.verify": ("tool.node", "node", ActionType.VERIFY, False),
    "node.install": ("tool.node", "node", ActionType.INSTALL, True),
    "pnpm.reuse": ("tool.pnpm", "pnpm", ActionType.REUSE, False),
    "pnpm.verify": ("tool.pnpm", "pnpm", ActionType.VERIFY, False),
    "pnpm.install": ("tool.pnpm", "pnpm", ActionType.INSTALL, True),
    "uv.reuse": ("tool.uv", "uv", ActionType.REUSE, False),
    "uv.verify": ("tool.uv", "uv", ActionType.VERIFY, False),
    "uv.install": ("tool.uv", "uv", ActionType.INSTALL, True),
    "api_python.reuse": ("tool.python", "api_python", ActionType.REUSE, False),
    "api_python.verify": ("tool.python", "api_python", ActionType.VERIFY, False),
    "api_python.install": ("tool.python", "api_python", ActionType.INSTALL, True),
    "ollama.reuse": ("ollama.installed", "ollama", ActionType.REUSE, False),
    "ollama.verify": ("ollama.installed", "ollama", ActionType.VERIFY, False),
    "ollama.install": ("ollama.installed", "ollama", ActionType.INSTALL, True),
}
_OLLAMA_ACTION_TYPES = {
    "ollama.service.verify": ActionType.VERIFY,
    "ollama.service.start_temp": ActionType.START_TEMPORARY_SERVICE,
    "ollama.service.stop_temp": ActionType.STOP_TEMPORARY_SERVICE,
    "model.chat.verify": ActionType.VERIFY,
    "model.embedding.verify": ActionType.VERIFY,
    "model.chat.download": ActionType.DOWNLOAD,
    "model.embedding.download": ActionType.DOWNLOAD,
    "model.chat.final_verify": ActionType.VERIFY,
    "model.embedding.final_verify": ActionType.VERIFY,
    "embedding.dimension.verify": ActionType.VERIFY,
    "installation.verify": ActionType.VERIFY,
}
_CHECK_ACTION_CONTRACTS = {
    action_id: (action_type, check_id)
    for action_id, (check_id, _tool, action_type, _install) in _TOOL_ACTIONS.items()
}
_CHECK_ACTION_CONTRACTS.update(
    {
        "platform.verify": (ActionType.VERIFY, "platform.support"),
        "frontend.reuse": (ActionType.REUSE, "dependencies.frontend"),
        "frontend.sync": (ActionType.SYNC, "dependencies.frontend"),
        "frontend.verify": (ActionType.VERIFY, "dependencies.frontend"),
        "api.reuse": (ActionType.REUSE, "dependencies.api"),
        "api.sync": (ActionType.SYNC, "dependencies.api"),
        "api.verify": (ActionType.VERIFY, "dependencies.api"),
        "ollama.service.verify": (ActionType.VERIFY, "ollama.service"),
        "model.chat.verify": (ActionType.VERIFY, "ollama.chat_model"),
        "model.embedding.verify": (ActionType.VERIFY, "ollama.embedding_model"),
        "model.chat.final_verify": (ActionType.VERIFY, "ollama.chat_model"),
        "model.embedding.final_verify": (ActionType.VERIFY, "ollama.embedding_model"),
    }
)
_ACTION_TYPES = {
    "platform.verify": ActionType.VERIFY,
    "bootstrap.verify": ActionType.VERIFY,
    "frontend.reuse": ActionType.REUSE,
    "frontend.sync": ActionType.SYNC,
    "frontend.verify": ActionType.VERIFY,
    "api.reuse": ActionType.REUSE,
    "api.sync": ActionType.SYNC,
    "api.verify": ActionType.VERIFY,
    "widget.build": ActionType.BUILD,
    "widget.verify": ActionType.VERIFY,
}
_CONFIG_TYPES = {
    "config.reuse": ActionType.REUSE,
    "config.configure.backup": ActionType.BACKUP,
    "config.configure": ActionType.CONFIGURE,
    "config.configure.verify": ActionType.VERIFY,
    "config.models.backup": ActionType.BACKUP,
    "config.models.configure": ActionType.CONFIGURE,
    "config.models.verify": ActionType.VERIFY,
    "config.verify": ActionType.VERIFY,
}
_CONFIG_ACTION_IDS = frozenset(
    {
        "config.reuse",
        "config.configure.backup",
        "config.configure",
        "config.configure.verify",
        "config.models.backup",
        "config.models.configure",
        "config.models.verify",
        "config.verify",
    }
)


def _validated_endpoint(value: str) -> str | None:
    safe, error = validate_loopback_http_url(value)
    return safe if error is None else None


def _positive_int(value: str | None) -> int | None:
    if value is None or not re.fullmatch(r"[1-9]\d{0,5}", value):
        return None
    return int(value)


def _supports_ollama_action(action: InstallAction) -> bool:
    expected_type = _OLLAMA_ACTION_TYPES.get(action.action_id)
    if expected_type is None or action.action_type != expected_type:
        return False
    if action.action_id == "installation.verify":
        return (
            action.verification_ids == ("widget.bundle", "embedding.dimension")
            and action.description_params.get("chat_provider") == "ollama"
            and action.description_params.get("embedding_provider") == "ollama"
            and bool(action.description_params.get("chat_model"))
            and bool(action.description_params.get("embedding_model"))
            and _positive_int(action.description_params.get("embedding_dimension"))
            is not None
            and _validated_endpoint(
                action.description_params.get("ollama_base_url", "")
            )
            is not None
        )
    if action.action_id == "embedding.dimension.verify":
        return (
            not action.check_ids
            and action.verification_ids == ("embedding.dimension",)
            and bool(action.model_name)
            and _validated_endpoint(action.service_endpoint or "") is not None
            and _positive_int(action.description_params.get("embedding_dimension"))
            is not None
        )
    if action.action_id == "ollama.service.stop_temp":
        return (
            not action.check_ids
            and action.condition == ActionCondition.IF_ACTION_STARTED
            and action.condition_action_id == "ollama.service.start_temp"
            and action.service_endpoint is not None
            and _validated_endpoint(action.service_endpoint) is not None
        )
    if action.action_id == "ollama.service.start_temp":
        return (
            action.check_ids == ("ollama.service",)
            and action.confirmation_type == ConfirmationType.INDIVIDUAL
            and action.service_endpoint is not None
            and _validated_endpoint(action.service_endpoint) is not None
        )
    if action.action_id == "ollama.service.verify":
        return (
            action.check_ids == ("ollama.service",)
            and action.service_endpoint is not None
            and _validated_endpoint(action.service_endpoint) is not None
        )
    if action.action_id in {
        "model.chat.verify",
        "model.embedding.verify",
        "model.chat.final_verify",
        "model.embedding.final_verify",
    }:
        expected_check = (
            "ollama.chat_model"
            if action.action_id.startswith("model.chat")
            else "ollama.embedding_model"
        )
        expected_required = action.action_id.endswith("final_verify")
        return (
            action.check_ids == (expected_check,)
            and action.required is expected_required
            and bool(action.model_name)
            and action.service_endpoint is not None
            and _validated_endpoint(action.service_endpoint) is not None
        )
    if action.action_id in {"model.chat.download", "model.embedding.download"}:
        expected_check = (
            "ollama.chat_model"
            if action.action_id == "model.chat.download"
            else "ollama.embedding_model"
        )
        expected_source = action.action_id.removesuffix("download") + "verify"
        return (
            action.check_ids == (expected_check,)
            and action.condition == ActionCondition.IF_CHECKS_FAIL
            and action.condition_check_ids == (expected_check,)
            and action.condition_source_action_ids == (expected_source,)
            and action.confirmation_type == ConfirmationType.INDIVIDUAL
            and action.required
            and bool(action.model_name)
            and action.service_endpoint is not None
            and _validated_endpoint(action.service_endpoint) is not None
        )
    return False


class MacOSInstallerAdapter(InstallerAdapter):
    """Local installer for supported macOS ARM64 tool and dependency actions.

    Brew-backed tool installation mutates the user's Homebrew prefix and is only
    reached through an individually authorized INSTALL plan action. Homebrew's
    own bootstrap action remains unsupported because CLT and privilege prompts
    are outside this non-interactive adapter's safe contract.
    """

    name = "macos-arm64"

    def __init__(
        self,
        *,
        runner: CommandRunner | None = None,
        configuration_manager: ConfigurationManager | None = None,
        configuration_preview: ConfigurationPreview | None = None,
        planning_result: PlanningResult | None = None,
        authorization: ExecutionAuthorization | None = None,
        ollama_client: OllamaHTTPClient | None = None,
        process_factory=None,
        diagnostics=None,
    ) -> None:
        self._runner = runner or InstallationCommandRunner()
        self._configuration_manager = configuration_manager
        self._configuration_preview = configuration_preview
        self._planning_result = planning_result
        self._authorization = authorization
        self._ollama = ollama_client or OllamaHTTPClient()
        self._process_factory = process_factory or subprocess.Popen
        self._diagnostics = diagnostics

    def supports(self, platform_info: dict[str, str | bool]) -> bool:
        return (
            platform_info.get("operating_system") == "Darwin"
            and str(platform_info.get("architecture", "")).lower()
            in {"arm64", "aarch64"}
            and platform.system() == "Darwin"
            and platform.machine().lower() in {"arm64", "aarch64"}
        )

    def supports_action(self, action: InstallAction) -> bool:
        if action.action_id == "homebrew.install":
            return False  # No safe CLT/privilege/bootstrap contract yet.
        if action.action_id in _OLLAMA_ACTION_TYPES:
            return _supports_ollama_action(action)
        if action.action_id == "installation.verify":
            return (
                action.action_type == ActionType.VERIFY
                and action.verification_ids == ("widget.bundle", "embedding.dimension")
            )
        check_contract = _CHECK_ACTION_CONTRACTS.get(action.action_id)
        if check_contract is not None:
            return (
                action.action_type == check_contract[0]
                and action.check_ids == (check_contract[1],)
                and not action.verification_ids
            )
        if action.action_id in {"widget.build", "widget.verify"}:
            return (
                action.action_type == _ACTION_TYPES[action.action_id]
                and not action.check_ids
                and action.verification_ids == ("widget.bundle",)
            )
        if action.action_id == "bootstrap.verify":
            return (
                action.action_type == ActionType.VERIFY
                and not action.check_ids
                and not action.verification_ids
            )
        if action.action_id in _CONFIG_ACTION_IDS:
            return (
                action.action_type == _CONFIG_TYPES[action.action_id]
                and self._configuration_manager is not None
                and self._configuration_preview is not None
                and self._planning_result is not None
                and self._authorization is not None
            )
        if action.action_id in _TOOL_ACTIONS:
            return action.action_type == _TOOL_ACTIONS[action.action_id][2]
        return (
            action.action_id in _ACTION_TYPES
            and action.action_type == _ACTION_TYPES[action.action_id]
        )

    def validate_execution_binding(
        self,
        planning_result: PlanningResult,
        context: ExecutionContext,
        authorization: ExecutionAuthorization,
    ) -> bool:
        """Fail closed if saved configuration inputs differ from this run."""
        config_actions = tuple(
            action.action_id
            for action in planning_result.plan.actions
            if action.action_id in _CONFIG_ACTION_IDS
        )
        if not config_actions:
            return True
        if (
            self._configuration_manager is None
            or self._configuration_preview is None
            or self._planning_result != planning_result
            or self._authorization != authorization
            or self._configuration_manager.context != context
            or planning_result.repo_root != context.repo_root
            or self._configuration_preview.blocked
            or self._configuration_preview.snapshot_id is None
            or not self._configuration_manager.preview_matches_plan(
                planning_result, self._configuration_preview
            )
        ):
            return False
        snapshot_id = self._configuration_preview.snapshot_id
        return all(
            (action_id, snapshot_id) in authorization.configuration_preview_bindings
            for action_id in config_actions
        )

    def execute(
        self,
        action: InstallAction,
        context: ExecutionContext,
        *,
        cancellation: CancellationToken,
        prior_results: tuple[ActionResult, ...],
        owned_resources: tuple[OwnedResource, ...],
        register_owned_resource: ResourceRegistrationCallback,
        on_progress: ProgressCallback | None = None,
    ) -> ActionResult:
        if not self.supports_action(action):
            return _result(action, False, "installer.unsupported_action")
        if cancellation.is_cancelled:
            return _result(action, False, "installer.cancelled", cancelled=True)
        if not _dependency_requirement_matches(action, context.repo_root):
            return _result(action, False, "installer.repository_requirement_mismatch")
        if action.action_id == "platform.verify":
            return _check_result(action, self._verify_platform_check())
        if action.action_id == "bootstrap.verify":
            ready = _bootstrap_ready(context)
            return ActionResult(
                action.action_id,
                ActionStatus.SUCCESS if ready else ActionStatus.FAILED,
                "executor.action.succeeded" if ready else "executor.action.failed",
                bootstrap_ready=True if ready else None,
                error_code=None if ready else "installer.bootstrap_not_ready",
            )
        if action.action_id in _TOOL_ACTIONS:
            return self._tool_action(action, context, cancellation, on_progress)
        if action.action_id.startswith(("ollama.", "model.")) or action.action_id in {
            "embedding.dimension.verify",
            "installation.verify",
        }:
            return self._ollama_action(
                action,
                context,
                cancellation,
                prior_results,
                owned_resources,
                register_owned_resource,
                on_progress,
            )
        if action.action_id.startswith("config."):
            return self._configuration_action(action)
        if action.action_id in {"frontend.reuse", "frontend.verify"}:
            check = _frontend_dependencies(
                context.repo_root,
                context.subprocess_environment(),
                context.node_path,
            )
            return _check_result(action, check)
        if action.action_id == "frontend.sync":
            return self._frontend_sync(action, context, cancellation, on_progress)
        if action.action_id in {"api.reuse", "api.verify"}:
            check = _api_dependencies(
                context.repo_root,
                context.subprocess_environment(),
                context.api_python_path,
                context.api_venv_path,
            )
            return _check_result(action, check)
        if action.action_id == "api.sync":
            return self._api_sync(action, context, cancellation, on_progress)
        if action.action_id in {"widget.build", "widget.verify"}:
            return self._widget_action(action, context, cancellation, on_progress)
        return _result(action, False, "installer.unsupported_action")

    def _configuration_action(self, action: InstallAction) -> ActionResult:
        assert self._configuration_manager is not None
        assert self._configuration_preview is not None
        assert self._planning_result is not None
        assert self._authorization is not None
        result = self._configuration_manager.execute_action(
            action,
            self._configuration_preview,
            self._planning_result,
            self._authorization,
        )
        return result.to_action_result(action)

    def _ollama_action(
        self,
        action: InstallAction,
        context: ExecutionContext,
        cancellation: CancellationToken,
        prior_results: tuple[ActionResult, ...],
        owned_resources: tuple[OwnedResource, ...],
        register_owned_resource: ResourceRegistrationCallback,
        on_progress: ProgressCallback | None,
    ) -> ActionResult:
        action_id = action.action_id
        if action_id == "installation.verify":
            return self._final_installation_verification(
                action, context, cancellation, prior_results
            )
        if action_id == "embedding.dimension.verify":
            expected = _positive_int(
                action.description_params.get("embedding_dimension")
            )
            if expected is None or not action.model_name or not action.service_endpoint:
                return _result(action, False, "installer.embedding_target_invalid")
            if cancellation.is_cancelled:
                return _result(action, False, "installer.cancelled", cancelled=True)
            actual = self._ollama.embedding_dimension(
                action.service_endpoint, action.model_name, cancellation
            )
            if cancellation.is_cancelled:
                return _result(action, False, "installer.cancelled", cancelled=True)
            if actual is None:
                return _result(action, False, "installer.embedding_probe_failed")
            if actual != expected:
                return _result(action, False, "installer.embedding_dimension_mismatch")
            return ActionResult(
                action.action_id,
                ActionStatus.SUCCESS,
                "executor.action.succeeded",
                satisfied_verification_ids=("embedding.dimension",),
            )
        if action_id in _TOOL_ACTIONS:
            return self._tool_action(action, context, cancellation, on_progress)
        if action_id in {"ollama.service.start_temp", "ollama.service.stop_temp"}:
            return self._service_lifecycle_action(
                action,
                context,
                cancellation,
                owned_resources,
                register_owned_resource,
                on_progress,
            )
        if action_id == "ollama.service.verify":
            response = self._ollama.tags(action.service_endpoint or "")
            if response.state != "present":
                return _result(
                    action,
                    False,
                    {
                        "unavailable": "installer.ollama_service_unavailable",
                        "occupied": "installer.ollama_endpoint_occupied",
                    }.get(response.state, "installer.ollama_probe_invalid"),
                )
            evidence = ConditionEvidence(
                "ollama.service",
                ConditionOutcome.PRESENT,
                service_endpoint=action.service_endpoint,
            )
            return ActionResult(
                action.action_id,
                ActionStatus.SUCCESS,
                "executor.action.succeeded",
                satisfied_check_ids=("ollama.service",),
                condition_evidence=(evidence,),
            )
        if action_id in {"model.chat.verify", "model.embedding.verify"}:
            return self._verify_model_action(action, final=False)
        if action_id in {"model.chat.final_verify", "model.embedding.final_verify"}:
            return self._verify_model_action(action, final=True)
        if action_id in {"model.chat.download", "model.embedding.download"}:
            return self._download_model_action(action, cancellation, on_progress)
        return _result(action, False, "installer.unsupported_action")

    def _verify_model_action(
        self, action: InstallAction, *, final: bool
    ) -> ActionResult:
        if (
            not action.model_name
            or not model_identity_valid(action.model_name)
            or not action.service_endpoint
        ):
            return _result(action, False, "installer.ollama_target_invalid")
        response = self._ollama.tags(action.service_endpoint)
        if response.state != "present":
            return _result(
                action,
                False,
                "installer.ollama_service_unavailable"
                if response.state == "unavailable"
                else "installer.ollama_probe_invalid",
            )
        if not model_list_valid(response.models):
            return _result(action, False, "installer.ollama_probe_invalid")
        present = model_is_present(response.models, action.model_name)
        outcome = ConditionOutcome.PRESENT if present else ConditionOutcome.MISSING
        evidence = ConditionEvidence(
            action.check_ids[0],
            outcome,
            model_name=action.model_name,
            service_endpoint=action.service_endpoint,
        )
        if not present and final:
            return _result(action, False, "installer.ollama_model_missing")
        return ActionResult(
            action.action_id,
            ActionStatus.SUCCESS,
            "executor.action.succeeded",
            satisfied_check_ids=(action.check_ids if present else ()),
            condition_evidence=(evidence,),
        )

    def _download_model_action(
        self,
        action: InstallAction,
        cancellation: CancellationToken,
        on_progress: ProgressCallback | None,
    ) -> ActionResult:
        if (
            not action.model_name
            or not model_identity_valid(action.model_name)
            or not action.service_endpoint
            or action.condition != ActionCondition.IF_CHECKS_FAIL
            or action.confirmation_type != ConfirmationType.INDIVIDUAL
        ):
            return _result(action, False, "installer.ollama_target_invalid")
        if cancellation.is_cancelled:
            return _result(action, False, "installer.cancelled", cancelled=True)
        state = self._ollama.tags(action.service_endpoint)
        if state.state != "present":
            return _result(
                action,
                False,
                "installer.ollama_service_unavailable"
                if state.state == "unavailable"
                else "installer.ollama_probe_invalid",
            )
        if not model_list_valid(state.models):
            return _result(action, False, "installer.ollama_probe_invalid")
        if model_is_present(state.models, action.model_name):
            # A fresh PRESENT result means no pull occurred; preserve that fact.
            evidence = ConditionEvidence(
                action.condition_check_ids[0],
                ConditionOutcome.PRESENT,
                model_name=action.model_name,
                service_endpoint=action.service_endpoint,
            )
            return ActionResult(
                action.action_id,
                ActionStatus.SKIPPED,
                "executor.action.skipped",
                condition_evidence=(evidence,),
            )
        if cancellation.is_cancelled:
            return _result(action, False, "installer.cancelled", cancelled=True)
        outcome = self._ollama.pull(
            action.service_endpoint,
            action.model_name,
            cancellation,
            action.action_id,
            on_progress,
        )
        if outcome == "reader_cleanup_failed":
            return _result(action, False, "installer.ollama_stream_cleanup_failed")
        if outcome == "cancelled":
            return _result(action, False, "installer.cancelled", cancelled=True)
        if cancellation.is_cancelled:
            return _result(action, False, "installer.cancelled", cancelled=True)
        if outcome != "success":
            return _result(
                action,
                False,
                "installer.ollama_connect_timeout"
                if outcome == "connect_timeout"
                else "installer.ollama_download_idle_timeout"
                if outcome == "idle_timeout"
                else "installer.ollama_download_timeout"
                if outcome == "overall_timeout"
                else "installer.ollama_stream_cleanup_failed"
                if outcome == "reader_cleanup_failed"
                else "installer.ollama_download_failed"
                if outcome == "failed"
                else "installer.ollama_download_unverified",
            )
        if cancellation.is_cancelled:
            return _result(action, False, "installer.cancelled", cancelled=True)
        final = self._ollama.tags(action.service_endpoint)
        if cancellation.is_cancelled:
            return _result(action, False, "installer.cancelled", cancelled=True)
        if final.state != "present":
            return _result(
                action,
                False,
                "installer.ollama_service_unavailable"
                if final.state == "unavailable"
                else "installer.ollama_probe_invalid",
            )
        if not model_list_valid(final.models):
            return _result(action, False, "installer.ollama_probe_invalid")
        if not model_is_present(final.models, action.model_name):
            return _result(action, False, "installer.ollama_model_missing")
        return ActionResult(
            action.action_id,
            ActionStatus.SUCCESS,
            "executor.action.succeeded",
        )

    def _spawn_ollama_process(
        self,
        command: list[str],
        *,
        cwd: Path,
        env: dict[str, str],
    ) -> tuple[object, object]:
        process = self._process_factory(
            command,
            cwd=cwd,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            shell=False,
            start_new_session=True,
        )
        return process, None

    def _service_lifecycle_action(
        self,
        action: InstallAction,
        context: ExecutionContext,
        cancellation: CancellationToken,
        owned_resources: tuple[OwnedResource, ...],
        register_owned_resource: ResourceRegistrationCallback,
        on_progress: ProgressCallback | None,
    ) -> ActionResult:
        endpoint = action.service_endpoint
        normalized_endpoint = _validated_endpoint(endpoint or "")
        if not endpoint or normalized_endpoint is None:
            return _result(action, False, "installer.ollama_target_invalid")
        if action.action_id == "ollama.service.stop_temp":
            handle = next(
                (
                    item.handle
                    for item in owned_resources
                    if item.action_id == action.condition_action_id
                    and isinstance(item.handle, OwnedOllamaProcess)
                    and item.handle.registered
                ),
                None,
            )
            if (
                handle is None
                or not handle.registered
                or _validated_endpoint(handle.endpoint) != normalized_endpoint
            ):
                return _result(action, False, "installer.ollama_ownership_invalid")
            try:
                from setup_cli.installation.command import _terminate_process_group

                if handle.job_handle is not None:
                    stopped = _terminate_process_group(
                        handle.process, handle.pgid, job_handle=handle.job_handle
                    )
                else:
                    stopped = _terminate_process_group(handle.process, handle.pgid)
            except Exception:  # noqa: BLE001 - keep cleanup errors safe
                stopped = False
            return _result(
                action,
                stopped,
                None if stopped else "installer.ollama_cleanup_failed",
            )

        state = self._ollama.tags(normalized_endpoint)
        if state.state == "present":
            # Healthy service already exists; it remains user-owned.
            return _result(action, True)
        if state.state != "unavailable":
            return _result(
                action,
                False,
                "installer.ollama_endpoint_occupied"
                if state.state == "occupied"
                else "installer.ollama_probe_invalid",
            )
        parsed = urlsplit(normalized_endpoint)
        # Check this before executable discovery: an unsupported target must
        # not be obscured by an unrelated missing-tool error.
        if (
            parsed.scheme != "http"
            or parsed.path not in {"", "/"}
            or parsed.port is None
            or parsed.port < 1
        ):
            return _result(action, False, "installer.ollama_start_unsupported")
        executable = self._resolve_tool(context, "ollama")
        if (
            executable is None
            or self._inspect_tool_for_action(
                "ollama.installed", "ollama", executable, context
            ).status
            != Status.PASS
        ):
            return _result(action, False, "installer.executable_unavailable")
        if cancellation.is_cancelled:
            return _result(action, False, "installer.cancelled", cancelled=True)
        # An omitted HTTP port means port 80. Ollama's default serve port is
        # 11434, so never silently change the endpoint selected by the user.
        host = parsed.hostname or ""
        if not host:
            return _result(action, False, "installer.ollama_target_invalid")
        if ":" in host:
            host = f"[{host}]"
        port = parsed.port
        process = None
        handle = None
        job_handle = None
        try:
            environment = safe_installation_environment(
                context, {"OLLAMA_HOST": f"{host}:{port}"}
            )
            process, job_handle = self._spawn_ollama_process(
                [str(executable), "serve"],
                cwd=context.repo_root,
                env=environment,
            )
            handle = OwnedOllamaProcess(
                process, normalized_endpoint, process.pid, job_handle=job_handle
            )
            # Transfer ownership before readiness polling can fail or be cancelled.
            register_owned_resource(handle)
            handle.mark_registered()
        except KeyboardInterrupt:
            if process is not None and (handle is None or not handle.registered):
                try:
                    from setup_cli.installation.command import _terminate_process_group

                    if job_handle is not None:
                        cleanup_ok = _terminate_process_group(
                            process, process.pid, job_handle=job_handle
                        )
                    else:
                        cleanup_ok = _terminate_process_group(process, process.pid)
                except Exception:  # noqa: BLE001 - preserve safe start failure
                    cleanup_ok = False
                if not cleanup_ok:
                    return _result(action, False, "installer.ollama_cleanup_failed")
                return _result(action, False, "installer.cancelled", cancelled=True)
            # Once registration returns, the Executor owns cleanup, including
            # KeyboardInterrupt in the readiness phase.
            raise
        except Exception:  # noqa: BLE001 - no raw process details in results
            cleanup_ok = process is None
            if process is not None and (handle is None or not handle.registered):
                try:
                    from setup_cli.installation.command import _terminate_process_group

                    if job_handle is not None:
                        cleanup_ok = _terminate_process_group(
                            process, process.pid, job_handle=job_handle
                        )
                    else:
                        cleanup_ok = _terminate_process_group(process, process.pid)
                except Exception:  # noqa: BLE001 - preserve safe start failure
                    cleanup_ok = False
            return _result(
                action,
                False,
                "installer.process_start_failed"
                if cleanup_ok
                else "installer.ollama_cleanup_failed",
            )

        started_at = time.monotonic()
        deadline = started_at + 45.0
        next_heartbeat = time.monotonic() + 1.0
        while time.monotonic() < deadline:
            if cancellation.is_cancelled:
                return _result(action, False, "installer.cancelled", cancelled=True)
            if process.poll() is not None:
                return _result(action, False, "installer.ollama_start_failed")
            response = self._ollama.tags(normalized_endpoint)
            now = time.monotonic()
            # A blocking probe may cross the cancellation/deadline boundary.
            # Check both the owned process and the deadline again before success.
            if cancellation.is_cancelled:
                return _result(action, False, "installer.cancelled", cancelled=True)
            if process.poll() is not None:
                return _result(action, False, "installer.ollama_start_failed")
            if now >= deadline:
                return _result(action, False, "installer.ollama_start_timeout")
            if response.state == "present":
                if not self._process_owns_endpoint(
                    process, normalized_endpoint, context
                ):
                    return _result(action, False, "installer.ollama_ownership_invalid")
                # The listener check itself may take time; do not accept stale
                # readiness after cancellation, timeout, or process exit.
                if cancellation.is_cancelled:
                    return _result(action, False, "installer.cancelled", cancelled=True)
                if process.poll() is not None:
                    return _result(action, False, "installer.ollama_start_failed")
                if time.monotonic() >= deadline:
                    return _result(action, False, "installer.ollama_start_timeout")
                return _result(action, True)
            if response.state == "occupied":
                return _result(action, False, "installer.ollama_endpoint_occupied")
            if response.state == "invalid":
                return _result(action, False, "installer.ollama_probe_invalid")
            now = time.monotonic()
            if on_progress is not None and now >= next_heartbeat:
                on_progress(
                    ProgressEvent(
                        action.action_id,
                        ActionStatus.RUNNING,
                        "ollama.service.starting",
                        elapsed_seconds=max(0.0, now - started_at),
                    )
                )
                next_heartbeat = now + 1.0
            time.sleep(0.2)
        return _result(action, False, "installer.ollama_start_timeout")

    def _process_owns_endpoint(
        self, process, endpoint: str, context: ExecutionContext
    ) -> bool:
        """Confirm the owned PID has a LISTEN socket on the exact loopback port.

        macOS ships lsof. Failure to obtain an unambiguous PID/address/port
        match is a fail-closed readiness result, not evidence of ownership.
        """
        normalized = _validated_endpoint(endpoint)
        if normalized is None:
            return False
        parsed = urlsplit(normalized)
        if not parsed.hostname or parsed.port is None:
            return False
        lsof = Path("/usr/sbin/lsof")
        if not lsof.is_file():
            return False
        outcome = self._runner.run(
            lsof,
            (
                "-nP",
                "-Fpn",
                "-a",
                "-p",
                str(process.pid),
                "-iTCP:" + str(parsed.port),
                "-sTCP:LISTEN",
            ),
            context,
            cwd=context.repo_root,
            cancellation=CancellationToken(),
            action_id="ollama.service.start_temp",
            on_progress=None,
            timeout=3.0,
        )
        if (
            outcome.returncode != 0
            or outcome.error_code is not None
            or not outcome.stdout_complete
            or outcome.stdout_truncated
        ):
            return False
        current_pid: int | None = None
        try:
            expected_host = ipaddress.ip_address(parsed.hostname).compressed.casefold()
        except ValueError:
            return False
        for line in outcome.stdout.splitlines():
            if line.startswith("p") and line[1:].isdigit():
                current_pid = int(line[1:])
            elif line.startswith("n") and current_pid == process.pid:
                name = line[1:].split(" ", 1)[0]
                host_port = _parse_lsof_listener(name)
                if host_port == (expected_host, parsed.port):
                    return True
        return False

    def _final_installation_verification(
        self,
        action: InstallAction,
        context: ExecutionContext,
        cancellation: CancellationToken,
        prior_results: tuple[ActionResult, ...],
    ) -> ActionResult:
        from setup_cli.installation.configuration import ConfigState
        from setup_cli.installation.planner import CHECK_IDS

        try:
            if self._diagnostics is None:
                from setup_cli.deployments.local import run_diagnostics

                observed_platform, checks = run_diagnostics(
                    context.repo_root, execution_context=context
                )
            else:
                observed_platform, checks = self._diagnostics(context)
        except Exception:  # noqa: BLE001 - never publish diagnostics exception text
            return _result(action, False, "installer.final_verification_failed")
        if cancellation.is_cancelled:
            return _result(action, False, "installer.cancelled", cancelled=True)
        if not self._final_platform_supported(observed_platform):
            return _result(action, False, "installer.final_verification_failed")
        required_doctor_ids = set(CHECK_IDS)
        observed: dict[str, CheckResult] = {}
        for item in checks:
            if not isinstance(item, CheckResult) or item.check_id in observed:
                return _result(action, False, "installer.final_verification_failed")
            observed[item.check_id] = item
        if set(observed) != required_doctor_ids:
            return _result(action, False, "installer.final_verification_failed")
        params = action.description_params
        expected_endpoint = _validated_endpoint(params.get("ollama_base_url", ""))
        expected_dimension = _positive_int(params.get("embedding_dimension"))
        expected_chat = params.get("chat_model")
        expected_embedding = params.get("embedding_model")
        if (
            params.get("chat_provider") != "ollama"
            or params.get("embedding_provider") != "ollama"
            or expected_endpoint is None
            or expected_dimension is None
            or not expected_chat
            or not expected_embedding
            or self._configuration_manager is None
        ):
            return _result(action, False, "installer.final_verification_failed")
        inspection = self._configuration_manager.inspect_effective_environment()
        facts = inspection.facts
        if (
            inspection.state != ConfigState.VALID
            or facts.state != ConfigurationState.VALID_OLLAMA
            or facts.chat_provider != "ollama"
            or facts.embedding_provider != "ollama"
            or facts.chat_model != expected_chat
            or facts.embedding_model != expected_embedding
            or facts.embedding_dimension != expected_dimension
            or facts.jwt_secret_validated is not True
            or _validated_endpoint(facts.ollama_base_url or "") != expected_endpoint
        ):
            return _result(action, False, "installer.final_verification_failed")

        results_by_id: dict[str, ActionResult] = {}
        for item in prior_results:
            if item.action_id in results_by_id:
                return _result(action, False, "installer.final_verification_failed")
            results_by_id[item.action_id] = item
        # Only canonical, successful, same-run probes may supply model/service evidence.
        check_ids = set(action.check_ids)
        for action_id, check_id in (
            ("ollama.service.verify", "ollama.service"),
            ("model.chat.final_verify", "ollama.chat_model"),
            ("model.embedding.final_verify", "ollama.embedding_model"),
        ):
            result = results_by_id.get(action_id)
            planned_source = (
                next(
                    (
                        item
                        for item in self._planning_result.plan.actions
                        if item.action_id == action_id
                    ),
                    None,
                )
                if self._planning_result is not None
                else None
            )
            expected_model = (
                expected_chat
                if check_id == "ollama.chat_model"
                else expected_embedding
                if check_id == "ollama.embedding_model"
                else None
            )
            if (
                planned_source is None
                or planned_source.action_type != ActionType.VERIFY
                or planned_source.check_ids != (check_id,)
                or planned_source.model_name != expected_model
                or (
                    check_id != "ollama.service"
                    and _validated_endpoint(planned_source.service_endpoint or "")
                    != expected_endpoint
                )
                or (
                    check_id == "ollama.service"
                    and _validated_endpoint(planned_source.service_endpoint or "")
                    != expected_endpoint
                )
            ):
                return _result(action, False, "installer.final_verification_failed")
            evidence = (
                [
                    item
                    for item in result.condition_evidence
                    if item.check_id == check_id
                ]
                if result is not None and result.status == ActionStatus.SUCCESS
                else []
            )
            if (
                len(evidence) != 1
                or check_id not in result.satisfied_check_ids
                or evidence[0].outcome != ConditionOutcome.PRESENT
            ):
                return _result(action, False, "installer.final_verification_failed")
            target = (
                expected_chat
                if check_id == "ollama.chat_model"
                else expected_embedding
                if check_id == "ollama.embedding_model"
                else None
            )
            if _validated_endpoint(
                evidence[0].service_endpoint or ""
            ) != expected_endpoint or (
                target is not None and evidence[0].model_name != target
            ):
                return _result(action, False, "installer.final_verification_failed")

        start = results_by_id.get("ollama.service.start_temp")
        stop = results_by_id.get("ollama.service.stop_temp")
        owned_and_stopped = (
            start is not None
            and start.status == ActionStatus.SUCCESS
            and start.owned_service_started is True
            and stop is not None
            and stop.status == ActionStatus.SUCCESS
        )
        service_checks = {
            "ollama.service",
            "ollama.chat_model",
            "ollama.embedding_model",
        }
        if owned_and_stopped:
            # The service was intentionally stopped by this run. Permit only the
            # exact offline signature; malformed/API failures remain blocking.
            offline = (
                observed["ollama.service"].status == Status.WARNING
                and observed["ollama.service"].message_key
                == "ollama.service.unreachable"
                and all(
                    observed[check_id].status == Status.SKIPPED
                    and observed[check_id].message_key
                    == "ollama.model.service_unavailable"
                    for check_id in ("ollama.chat_model", "ollama.embedding_model")
                )
            )
            if not offline and any(
                observed[key].status != Status.PASS for key in service_checks
            ):
                return _result(action, False, "installer.final_verification_failed")
        elif any(observed[key].status != Status.PASS for key in service_checks):
            return _result(action, False, "installer.final_verification_failed")
        missing = {
            check_id
            for check_id in check_ids
            if check_id
            not in {"ollama.service", "ollama.chat_model", "ollama.embedding_model"}
            and check_id not in {"tool.homebrew", "service.api", "service.frontend"}
            and (check_id not in observed or observed[check_id].status != Status.PASS)
        }
        if missing:
            return _result(action, False, "installer.final_verification_failed")
        widget_sources = [
            ("widget.build", ActionType.BUILD),
            ("widget.verify", ActionType.VERIFY),
        ]
        widget_results = [
            (results_by_id.get(action_id), action_id, action_type)
            for action_id, action_type in widget_sources
            if results_by_id.get(action_id) is not None
        ]
        if len(widget_results) != 1:
            return _result(action, False, "installer.final_verification_failed")
        widget_result, widget_id, widget_type = widget_results[0]
        widget_action = (
            next(
                (
                    item
                    for item in self._planning_result.plan.actions
                    if item.action_id == widget_id
                ),
                None,
            )
            if self._planning_result is not None
            else None
        )
        if (
            widget_result is None
            or widget_result.status != ActionStatus.SUCCESS
            or "widget.bundle" not in widget_result.satisfied_verification_ids
            or widget_action is None
            or widget_action.action_type != widget_type
        ):
            return _result(action, False, "installer.final_verification_failed")
        safe_widget, widget_identity = _widget_artifact_state(
            context.repo_root,
            context.repo_root / "apps" / "widget" / "dist" / "widget.js",
        )
        if not safe_widget or widget_identity is None:
            return _result(action, False, "installer.final_verification_failed")
        dimension_result = results_by_id.get("embedding.dimension.verify")
        dimension_action = (
            next(
                (
                    item
                    for item in self._planning_result.plan.actions
                    if item.action_id == "embedding.dimension.verify"
                ),
                None,
            )
            if self._planning_result is not None
            else None
        )
        if (
            dimension_result is None
            or dimension_result.status != ActionStatus.SUCCESS
            or "embedding.dimension" not in dimension_result.satisfied_verification_ids
            or dimension_action is None
            or dimension_action.model_name != expected_embedding
            or _validated_endpoint(dimension_action.service_endpoint or "")
            != expected_endpoint
            or dimension_action.description_params.get("embedding_dimension")
            != str(expected_dimension)
        ):
            return _result(action, False, "installer.final_verification_failed")
        if cancellation.is_cancelled:
            return _result(action, False, "installer.cancelled", cancelled=True)
        return ActionResult(
            action.action_id,
            ActionStatus.SUCCESS,
            "executor.action.succeeded",
            satisfied_check_ids=action.check_ids,
            satisfied_verification_ids=action.verification_ids,
        )

    def _tool_action(
        self,
        action: InstallAction,
        context: ExecutionContext,
        cancellation: CancellationToken,
        on_progress: ProgressCallback | None,
    ) -> ActionResult:
        check_id, tool, _, install = _TOOL_ACTIONS[action.action_id]
        if not _action_requirement_matches(action, tool, context.repo_root):
            return _result(action, False, "installer.repository_requirement_mismatch")
        try:
            executable = self._resolve_tool(context, tool)
        except (OSError, ValueError):
            return _result(action, False, "installer.runtime_path_unsafe")
        if install:
            current = self._inspect_tool_for_action(check_id, tool, executable, context)
            if tool == "ollama" and current.status != Status.FAIL:
                # Ollama installation is allowed only after a positive
                # not-found result. WARNING (unparseable version), ERROR
                # (execution failure), or a vanished explicitly selected path
                # is not evidence that installation is the right repair.
                update = (
                    _tool_context_update(action, tool, executable, context)
                    if current.status == Status.PASS
                    else None
                )
                return _check_result(action, current, context_update=update)
            if current.status in {Status.PASS, Status.ERROR}:
                # Re-plan may be needed after an ERROR; do not mutate a possibly
                # damaged or ambiguously configured tool environment.
                update = (
                    _tool_context_update(action, tool, executable, context)
                    if current.status == Status.PASS
                    else None
                )
                return _check_result(action, current, context_update=update)
            installed = self._install_tool(
                action, tool, context, cancellation, on_progress
            )
            if installed is not None:
                return installed
            executable = self._resolve_tool(context, tool)
        check = self._inspect_tool_for_action(check_id, tool, executable, context)
        update = (
            _tool_context_update(action, tool, executable, context)
            if check.status == Status.PASS
            else None
        )
        return _check_result(action, check, context_update=update)

    def _install_tool(
        self,
        action: InstallAction,
        tool: str | None,
        context: ExecutionContext,
        cancellation: CancellationToken,
        on_progress: ProgressCallback | None,
    ) -> ActionResult | None:
        if tool == "pnpm":
            return self._install_pnpm(action, context, cancellation, on_progress)
        if tool not in {"node", "uv", "api_python", "ollama"}:
            return _result(action, False, "installer.install_route_unsupported")
        brew = _find_brew(context)
        if brew is None:
            return _result(action, False, "installer.homebrew_required")
        if (
            _inspect_tool("tool.homebrew", "homebrew", brew, context).status
            != Status.PASS
        ):
            return _result(action, False, "installer.homebrew_invalid")
        if tool == "ollama":
            formula, binary = "ollama", "ollama"
        elif tool == "node":
            if action.description_params.get("required_version") != _node_requirement(
                context.repo_root
            ):
                return _result(
                    action, False, "installer.repository_requirement_mismatch"
                )
            preferred = action.description_params.get("preferred_version")
            formula, binary = _node_formula(preferred)
            if formula is None:
                return _result(action, False, "installer.node_preference_unsupported")
        elif tool == "uv":
            formula, binary = "uv", "uv"
        else:
            if action.description_params.get(
                "required_version"
            ) != _python_install_requirement(context.repo_root):
                return _result(
                    action, False, "installer.repository_requirement_mismatch"
                )
            minimum = action.description_params.get("required_version", "")
            match = re.fullmatch(r">=(\d+)\.(\d+)(?:\.\d+)?", minimum)
            if not match:
                return _result(action, False, "installer.python_requirement_invalid")
            formula, binary = (
                f"python@{match.group(1)}.{match.group(2)}",
                f"python{match.group(1)}.{match.group(2)}",
            )
        outcome = self._runner.run(
            brew,
            ("install", formula),
            context,
            cwd=context.repo_root,
            cancellation=cancellation,
            action_id=action.action_id,
            on_progress=on_progress,
            timeout=7200,
        )
        failed = _command_failure(action, outcome)
        if failed:
            return failed
        prefix_result = self._runner.run(
            brew,
            ("--prefix", formula),
            context,
            cwd=context.repo_root,
            cancellation=cancellation,
            action_id=action.action_id,
            on_progress=on_progress,
            timeout=15,
        )
        failed = _command_failure(action, prefix_result)
        if (
            failed
            or not prefix_result.stdout_complete
            or prefix_result.stdout_truncated
        ):
            if failed:
                return failed
            return _result(action, False, "installer.output_incomplete")
        prefix_text = prefix_result.stdout.strip()
        prefix = Path(os.path.abspath(prefix_text))
        if (
            not prefix_text.startswith("/")
            or "\n" in prefix_text
            or any(ord(char) < 32 or ord(char) == 127 for char in prefix_text)
            or not _formula_prefix_valid(prefix, formula)
        ):
            return _result(action, False, "installer.install_path_invalid")
        candidate = prefix / "bin" / binary
        try:
            candidate_target = candidate.resolve(strict=True)
            prefix_target = prefix.resolve(strict=True)
            candidate_target.relative_to(prefix_target)
        except (OSError, ValueError):
            return _result(action, False, "installer.install_path_invalid")
        if cancellation.is_cancelled:
            return _result(action, False, "installer.cancelled", cancelled=True)
        check = _inspect_tool(
            {
                "node": "tool.node",
                "uv": "tool.uv",
                "api_python": "tool.python",
                "ollama": "ollama.installed",
            }[tool],
            tool,
            candidate,
            context,
            timeout=POST_INSTALL_VERSION_PROBE_TIMEOUT_SECONDS,
        )
        if cancellation.is_cancelled:
            return _result(action, False, "installer.cancelled", cancelled=True)
        if check.status != Status.PASS:
            diagnostic = (
                _optional_post_install_diagnostic(
                    tool=tool,
                    candidate=candidate,
                    check=check,
                    required_version=action.description_params.get("required_version"),
                    preferred_major=action.description_params.get("preferred_version"),
                )
                if tool in {"node", "ollama"}
                else None
            )
            return _result(
                action,
                False,
                "installer.post_install_validation_failed",
                post_install_diagnostic=diagnostic,
            )
        if tool == "node" and not _node_preference_matches(
            check.detected_version, action.description_params.get("preferred_version")
        ):
            diagnostic = _optional_post_install_diagnostic(
                tool=tool,
                candidate=candidate,
                check=check,
                required_version=action.description_params.get("required_version"),
                preferred_major=action.description_params.get("preferred_version"),
                stage=PostInstallStage.NODE_PREFERENCE,
                failure_reason=ProbeFailureReason.PREFERENCE_MISMATCH,
            )
            return _result(
                action,
                False,
                "installer.post_install_validation_failed",
                post_install_diagnostic=diagnostic,
            )
        update = ExecutionContextUpdate(action.action_id, tool, candidate)
        return _result(action, True, context_update=update)

    def _resolve_npm_cli(self, node_path: Path) -> Path | None:
        npm = node_path.parent / "npm"
        try:
            node_prefix = node_path.resolve(strict=True).parent.parent
            if (
                not _is_pnpm_javascript_entrypoint(npm)
                or not os.access(npm, os.R_OK)
                or not _path_is_within(npm.resolve(strict=True), node_prefix)
            ):
                return None
            return npm
        except OSError:
            return None

    def _pnpm_installed_executable(self, runtime: Path) -> Path:
        return runtime / "node_modules" / ".bin" / "pnpm"

    def _validated_pnpm_command(
        self, action: InstallAction, context: ExecutionContext
    ) -> tuple[Path, tuple[str, ...]] | None:
        pnpm = _validated_pnpm_entrypoint(action, context)
        if pnpm is None:
            return None
        node, entrypoint = pnpm
        return node, (str(entrypoint),)

    def _inspect_tool_for_action(
        self,
        check_id: str,
        tool: str | None,
        executable: Path | None,
        context: ExecutionContext,
        *,
        timeout: float | None = None,
    ) -> CheckResult:
        if timeout is not None:
            return _inspect_tool(check_id, tool, executable, context, timeout=timeout)
        return _inspect_tool(check_id, tool, executable, context)

    def _install_pnpm(
        self,
        action: InstallAction,
        context: ExecutionContext,
        cancellation: CancellationToken,
        on_progress: ProgressCallback | None,
    ) -> ActionResult:
        if context.node_path is None or not context.node_path.is_file():
            return _result(action, False, "installer.node_required")
        pin = action.description_params.get("required_version", "")
        match = re.fullmatch(r"==(\d+\.\d+\.\d+)", pin)
        npm = self._resolve_npm_cli(context.node_path)
        if match is None or pin != _pnpm_requirement(context.repo_root) or npm is None:
            return _result(action, False, "installer.pnpm_requirement_invalid")
        runtime = context.repo_root / ".setup" / "runtimes" / "pnpm"
        if not _secure_runtime_directory(context.repo_root, runtime):
            return _result(action, False, "installer.runtime_path_unsafe")
        if not _npm_project_config_absent(runtime):
            return _result(action, False, "installer.npm_config_unsafe")
        try:
            npm_configs = _create_npm_config_files()
        except _NpmConfigCreationCancelled as exc:
            cancellation.cancel()
            return _result(
                action,
                False,
                "installer.npm_config_cleanup_failed"
                if exc.cleanup_failed
                else "installer.cancelled",
                cancelled=not exc.cleanup_failed,
            )
        except _NpmConfigCleanupFailed:
            return _result(action, False, "installer.npm_config_cleanup_failed")
        if npm_configs is None:
            return _result(action, False, "installer.npm_config_unsafe")
        try:
            try:
                outcome = self._runner.run(
                    context.node_path,
                    (
                        str(npm),
                        "install",
                        "--prefix",
                        str(runtime),
                        "--no-save",
                        "--package-lock=false",
                        "--ignore-scripts",
                        "--no-audit",
                        "--no-fund",
                        "--userconfig",
                        str(npm_configs.userconfig),
                        "--globalconfig",
                        str(npm_configs.globalconfig),
                        "--registry=https://registry.npmjs.org",
                        f"pnpm@{match.group(1)}",
                    ),
                    context,
                    cwd=context.repo_root,
                    cancellation=cancellation,
                    action_id=action.action_id,
                    on_progress=on_progress,
                    timeout=7200,
                )
            except KeyboardInterrupt:
                cancellation.cancel()
                outcome = InstallCommandResult(None, error_code="cancelled")
            except Exception:  # noqa: BLE001 - do not expose runner exceptions
                outcome = InstallCommandResult(None, error_code="runner_internal_error")
        finally:
            try:
                npm_configs_cleaned = npm_configs.cleanup()
            except KeyboardInterrupt:
                cancellation.cancel()
                npm_configs_cleaned = False
            except Exception:  # noqa: BLE001 - cleanup failure must stay explicit
                npm_configs_cleaned = False
        failed = _command_failure(action, outcome)
        if not npm_configs_cleaned:
            diagnostic = (
                _optional_command_failure_diagnostic(
                    action, outcome, cleanup_failed=True
                )
                if failed is not None
                else None
            )
            return _result(
                action,
                False,
                "installer.npm_config_cleanup_failed",
                command_failure_diagnostic=diagnostic,
            )
        if failed:
            diagnostic = _optional_command_failure_diagnostic(action, outcome)
            if diagnostic is not None:
                try:
                    return replace(failed, command_failure_diagnostic=diagnostic)
                except (TypeError, ValueError):
                    pass
            return failed
        if cancellation.is_cancelled:
            return _result(action, False, "installer.cancelled", cancelled=True)
        executable = self._pnpm_installed_executable(runtime)
        if not _secure_runtime_executable(
            root=context.repo_root, runtime=runtime, executable=executable
        ):
            return _result(action, False, "installer.runtime_path_unsafe")
        check = self._inspect_tool_for_action(
            "tool.pnpm",
            "pnpm",
            executable,
            context,
            timeout=POST_INSTALL_VERSION_PROBE_TIMEOUT_SECONDS,
        )
        if cancellation.is_cancelled:
            return _result(action, False, "installer.cancelled", cancelled=True)
        if check.status != Status.PASS:
            return _result(action, False, "installer.post_install_validation_failed")
        return _result(
            action,
            True,
            context_update=ExecutionContextUpdate(action.action_id, "pnpm", executable),
        )

    def _frontend_sync(
        self,
        action: InstallAction,
        context: ExecutionContext,
        cancellation: CancellationToken,
        on_progress: ProgressCallback | None,
    ) -> ActionResult:
        pnpm = self._validated_pnpm_command(action, context)
        if pnpm is None:
            return _result(action, False, "installer.frontend_tools_invalid")
        command_executable, prefix_args = pnpm
        outcome = self._runner.run(
            command_executable,
            (*prefix_args, "install", "--frozen-lockfile"),
            context,
            cwd=context.repo_root,
            cancellation=cancellation,
            action_id=action.action_id,
            on_progress=on_progress,
            timeout=7200,
        )
        failed = _command_failure(action, outcome)
        if failed:
            return failed
        check = _frontend_dependencies(
            context.repo_root,
            context.subprocess_environment(),
            context.node_path,
        )
        return _check_result(action, check)

    def _api_sync(
        self,
        action: InstallAction,
        context: ExecutionContext,
        cancellation: CancellationToken,
        on_progress: ProgressCallback | None,
    ) -> ActionResult:
        if context.uv_path is None or context.api_python_path is None:
            return _result(action, False, "installer.api_tools_missing")
        api_root = context.repo_root / "apps" / "api"
        venv = api_root / ".venv"
        if context.api_venv_path is not None and context.api_venv_path != venv:
            return _result(action, False, "installer.api_venv_invalid")
        if not self._check_api_sync_target(context.repo_root, venv):
            return _result(action, False, "installer.api_venv_invalid")
        existing_python = _api_venv_python(context.repo_root, None, venv)
        venv_exists = venv.exists() or venv.is_symlink()
        existing_python_identity = None
        if venv_exists:
            if existing_python is None or context.api_python_path != existing_python:
                return _result(action, False, "installer.api_venv_invalid")
            existing_python_identity = _api_interpreter_identity(existing_python)
            if existing_python_identity is None:
                return _result(action, False, "installer.api_venv_invalid")
            existing_check = _python_tool_check(
                context.repo_root,
                _python_requirement(context.repo_root),
                context.subprocess_environment(),
                existing_python,
                venv,
            )
            if existing_check.status != Status.PASS:
                return _result(action, False, "installer.api_venv_invalid")
        else:
            selected_check = _python_tool_check(
                context.repo_root,
                _python_requirement(context.repo_root),
                context.subprocess_environment(),
                selected_python=context.api_python_path,
                selected_base_python=context.api_base_python_path,
                selected_base_python_identity=context.api_base_python_identity,
            )
            if selected_check.status != Status.PASS:
                return _result(action, False, "installer.api_python_invalid")
        outcome = self._runner.run(
            context.uv_path,
            (
                "sync",
                "--frozen",
                "--extra",
                "dev",
                "--no-python-downloads",
                "--python",
                str(context.api_python_path),
            ),
            context,
            cwd=api_root,
            cancellation=cancellation,
            action_id=action.action_id,
            on_progress=on_progress,
            extra_environment={"UV_PROJECT_ENVIRONMENT": str(venv)},
            timeout=7200,
        )
        failed = _command_failure(action, outcome)
        if failed:
            return failed
        if not self._check_api_sync_target(context.repo_root, venv):
            return _result(action, False, "installer.api_venv_invalid")
        python = _api_venv_python(context.repo_root, None, venv)
        if python is None:
            return _result(action, False, "installer.api_venv_invalid")
        if existing_python is not None and (
            python != existing_python
            or _api_interpreter_identity(python) != existing_python_identity
        ):
            return _result(action, False, "installer.api_venv_invalid")
        python_check = _python_tool_check(
            context.repo_root,
            _python_requirement(context.repo_root),
            context.subprocess_environment(),
            python,
            venv,
        )
        if python_check.status != Status.PASS:
            return _result(action, False, "installer.api_venv_invalid")
        check = _api_dependencies(
            context.repo_root, context.subprocess_environment(), python, venv
        )
        if check.status != Status.PASS:
            return _check_result(action, check)
        update = ExecutionContextUpdate(action.action_id, "api_python", python, venv)
        return _check_result(action, check, context_update=update)

    def _widget_action(
        self,
        action: InstallAction,
        context: ExecutionContext,
        cancellation: CancellationToken,
        on_progress: ProgressCallback | None,
    ) -> ActionResult:
        artifact = context.repo_root / "apps" / "widget" / "dist" / "widget.js"
        safe_path, previous_artifact = _widget_artifact_state(
            context.repo_root, artifact
        )
        if not safe_path:
            return _result(action, False, "installer.widget_bundle_invalid")
        if action.action_type == ActionType.BUILD:
            pnpm = self._validated_pnpm_command(action, context)
            if pnpm is None:
                return _result(action, False, "installer.frontend_tools_invalid")
            command_executable, prefix_args = pnpm
            outcome = self._runner.run(
                command_executable,
                (*prefix_args, "--filter", "@embaid/widget", "build"),
                context,
                cwd=context.repo_root,
                cancellation=cancellation,
                action_id=action.action_id,
                on_progress=on_progress,
                timeout=1800,
            )
            failed = _command_failure(action, outcome)
            if failed:
                return failed
        safe_path, current_artifact = _widget_artifact_state(
            context.repo_root, artifact
        )
        if not safe_path:
            return _result(action, False, "installer.widget_bundle_invalid")
        if current_artifact is None or (
            action.action_type == ActionType.BUILD
            and previous_artifact is not None
            and current_artifact == previous_artifact
        ):
            return _result(action, False, "installer.widget_bundle_invalid")
        return ActionResult(
            action.action_id,
            ActionStatus.SUCCESS,
            "executor.action.succeeded",
            satisfied_verification_ids=("widget.bundle",),
        )

    def _verify_platform_check(self) -> CheckResult:
        _, check = DarwinPlatformAdapter().identify()
        return check

    def _final_platform_supported(
        self, observed_platform: dict[str, str | bool] | object
    ) -> bool:
        return (
            isinstance(observed_platform, dict)
            and observed_platform.get("operating_system") == "Darwin"
            and observed_platform.get("architecture") in {"arm64", "aarch64"}
            and observed_platform.get("supported") is True
            and platform.system() == "Darwin"
            and platform.machine() in {"arm64", "aarch64"}
        )

    def _resolve_tool(
        self, context: ExecutionContext, tool: str | None
    ) -> Path | None:
        return _selected_tool(context, tool)

    def _check_api_sync_target(self, root: Path, venv: Path) -> bool:
        return _safe_api_sync_target(root, venv)


def _validated_pnpm_entrypoint(
    action: InstallAction, context: ExecutionContext
) -> tuple[Path, Path] | None:
    """Return the selected Node runtime and pnpm script only after exact-pin probing."""
    if context.node_path is None or not context.node_path.is_file():
        return None
    try:
        entrypoint = _selected_tool(context, "pnpm")
    except (OSError, ValueError):
        return None
    if entrypoint is None or not _is_pnpm_javascript_entrypoint(entrypoint):
        return None
    expected = _pnpm_pin(context.repo_root)
    if action.description_params.get("pnpm_version") != expected:
        return None
    check = _inspect_tool("tool.pnpm", "pnpm", entrypoint, context)
    if check.status != Status.PASS or check.detected_version != expected:
        return None
    return context.node_path, entrypoint


def _safe_api_sync_target(root: Path, venv: Path) -> bool:
    """Require the API project and any existing venv to be real in-repository paths."""
    expected = root / "apps" / "api" / ".venv"
    if venv != expected:
        return False
    for directory in (root / "apps", root / "apps" / "api"):
        try:
            if not stat.S_ISDIR(directory.lstat().st_mode):
                return False
        except OSError:
            return False
    try:
        info = venv.lstat()
    except FileNotFoundError:
        return True
    except OSError:
        return False
    if not stat.S_ISDIR(info.st_mode):
        return False
    config = venv / "pyvenv.cfg"
    try:
        if not stat.S_ISREG(config.lstat().st_mode):
            return False
    except OSError:
        return False
    for directory in (venv / "bin", venv / "lib"):
        try:
            if not stat.S_ISDIR(directory.lstat().st_mode):
                return False
        except OSError:
            return False
    site_packages = tuple((venv / "lib").glob("python*/site-packages"))
    if not site_packages:
        return False
    for site_directory in site_packages:
        try:
            python_directory = site_directory.parent
            if not stat.S_ISDIR(python_directory.lstat().st_mode) or not stat.S_ISDIR(
                site_directory.lstat().st_mode
            ):
                return False
        except OSError:
            return False
    python = _api_venv_python(root, None, venv)
    return python is not None


def _api_interpreter_identity(
    executable: Path,
) -> tuple[int, int, int, int, int, int, str | None] | None:
    """Capture the selected interpreter target without rejecting normal venv symlinks."""
    try:
        link_info = executable.lstat()
        target_info = executable.stat()
        if not stat.S_ISREG(target_info.st_mode):
            return None
        link_target = (
            os.readlink(executable) if stat.S_ISLNK(link_info.st_mode) else None
        )
        return (
            target_info.st_dev,
            target_info.st_ino,
            target_info.st_mode,
            target_info.st_size,
            target_info.st_mtime_ns,
            target_info.st_ctime_ns,
            link_target,
        )
    except OSError:
        return None


def _widget_artifact_state(
    root: Path, artifact: Path
) -> tuple[bool, tuple[int, int, int, int, bytes] | None]:
    """Distinguish a safely absent output from an unsafe path or artifact."""
    expected = root / "apps" / "widget" / "dist" / "widget.js"
    if artifact != expected:
        return False, None
    for directory in (root / "apps", root / "apps" / "widget"):
        try:
            dir_info = directory.lstat()
            if not stat.S_ISDIR(dir_info.st_mode) or _is_reparse_point(dir_info):
                return False, None
        except OSError:
            return False, None
    dist = root / "apps" / "widget" / "dist"
    try:
        dist_info = dist.lstat()
    except FileNotFoundError:
        return True, None
    except OSError:
        return False, None
    if not stat.S_ISDIR(dist_info.st_mode) or _is_reparse_point(dist_info):
        return False, None
    try:
        artifact_info = artifact.lstat()
    except FileNotFoundError:
        return True, None
    except OSError:
        return False, None
    if not stat.S_ISREG(artifact_info.st_mode) or _is_reparse_point(artifact_info):
        return False, None
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        descriptor = os.open(artifact, flags)
        try:
            info = os.fstat(descriptor)
            if not stat.S_ISREG(info.st_mode) or info.st_size <= 0:
                return False, None
            digest = hashlib.blake2b(digest_size=16)
            while chunk := os.read(descriptor, 64 * 1024):
                digest.update(chunk)
            return True, (
                info.st_dev,
                info.st_ino,
                info.st_size,
                info.st_mtime_ns,
                digest.digest(),
            )
        finally:
            os.close(descriptor)
    except OSError:
        return False, None


def inspect_widget_artifact(root: Path) -> tuple[bool, bool]:
    """Return ``(safe_to_inspect, present_and_valid)`` for the built widget bundle."""
    safe, identity = _widget_artifact_state(
        root, root / "apps" / "widget" / "dist" / "widget.js"
    )
    return safe, identity is not None


def _result(
    action: InstallAction,
    success: bool,
    error_code: str | None = None,
    *,
    cancelled: bool = False,
    context_update: ExecutionContextUpdate | None = None,
    message_params: Mapping[str, str] | None = None,
    post_install_diagnostic: PostInstallDiagnostic | None = None,
    command_failure_diagnostic: CommandFailureDiagnostic | None = None,
) -> ActionResult:
    status = (
        ActionStatus.CANCELLED
        if cancelled
        else ActionStatus.SUCCESS
        if success
        else ActionStatus.FAILED
    )
    return ActionResult(
        action.action_id,
        status,
        "executor.action.succeeded" if success else "executor.action.failed",
        message_params=message_params or {},
        satisfied_check_ids=(
            action.check_ids
            if success and action.action_type == ActionType.INSTALL
            else ()
        ),
        error_code=None if success else error_code,
        context_update=context_update,
        post_install_diagnostic=post_install_diagnostic,
        command_failure_diagnostic=command_failure_diagnostic,
    )


def _command_failure(
    action: InstallAction, result: InstallCommandResult
) -> ActionResult | None:
    reason = _command_failure_reason(result)
    if reason is None:
        return None
    cancelled = reason == CommandFailureReason.CANCELLED
    if reason == CommandFailureReason.CLEANUP_FAILURE:
        cause_code = {
            "cancelled": "installer.cancelled",
            "timeout": "installer.command_timeout",
            "output_incomplete": "installer.output_incomplete",
            "runner_internal_error": "installer.runner_internal_error",
            "runner_setup_failed": "installer.runner_setup_failed",
        }.get(result.error_code)
        return _result(
            action,
            False,
            "installer.process_cleanup_failed",
            message_params={"cause_code": cause_code} if cause_code else {},
        )
    code = {
        CommandFailureReason.NONZERO_EXIT: "installer.command_failed",
        CommandFailureReason.TIMEOUT: "installer.command_timeout",
        CommandFailureReason.PROCESS_START_FAILURE: "installer.process_start_failed",
        CommandFailureReason.CANCELLED: "installer.cancelled",
        CommandFailureReason.OUTPUT_INCOMPLETE: "installer.output_incomplete",
        CommandFailureReason.RUNNER_ERROR: {
            "invalid_timeout": "installer.invalid_timeout",
            "executable_unavailable": "installer.executable_unavailable",
            "working_directory_invalid": "installer.working_directory_invalid",
            "runner_internal_error": "installer.runner_internal_error",
            "runner_setup_failed": "installer.runner_setup_failed",
            "platform_unsupported": "installer.platform_unsupported",
        }.get(result.error_code, "installer.runner_internal_error"),
    }[reason]
    return _result(action, False, code, cancelled=cancelled)


def _command_failure_reason(
    result: InstallCommandResult,
) -> CommandFailureReason | None:
    """Classify a runner result once for both the primary result and its diagnostic."""
    if result.cleanup_error_code == "process_cleanup_failed":
        return CommandFailureReason.CLEANUP_FAILURE
    explicit = {
        "timeout": CommandFailureReason.TIMEOUT,
        "process_start_failed": CommandFailureReason.PROCESS_START_FAILURE,
        "cancelled": CommandFailureReason.CANCELLED,
        "output_incomplete": CommandFailureReason.OUTPUT_INCOMPLETE,
        "process_cleanup_failed": CommandFailureReason.CLEANUP_FAILURE,
        "invalid_timeout": CommandFailureReason.RUNNER_ERROR,
        "executable_unavailable": CommandFailureReason.RUNNER_ERROR,
        "working_directory_invalid": CommandFailureReason.RUNNER_ERROR,
        "runner_internal_error": CommandFailureReason.RUNNER_ERROR,
        "runner_setup_failed": CommandFailureReason.RUNNER_ERROR,
        "platform_unsupported": CommandFailureReason.RUNNER_ERROR,
    }.get(result.error_code)
    if explicit is not None:
        return explicit
    if result.error_code is not None:
        return CommandFailureReason.RUNNER_ERROR
    if not result.stdout_complete or not result.stderr_complete:
        return CommandFailureReason.OUTPUT_INCOMPLETE
    if type(result.returncode) is int and result.returncode != 0:
        return CommandFailureReason.NONZERO_EXIT
    if result.returncode == 0:
        return None
    return CommandFailureReason.RUNNER_ERROR


_NPM_ERROR_FIELD = re.compile(r"^\s*npm (?:error|ERR!) code(?:\s|$)(.*)$")
_NPM_ERROR_VALUE = re.compile(r"^([A-Z][A-Z0-9_]{1,63})$")


def _optional_command_failure_diagnostic(
    action: InstallAction,
    result: InstallCommandResult,
    *,
    cleanup_failed: bool = False,
) -> CommandFailureDiagnostic | None:
    """Build bounded pnpm command metadata; never copy process text to results."""
    try:
        if (
            action.action_id != "pnpm.install"
            or action.action_type != ActionType.INSTALL
        ):
            return None
        if action.check_ids != ("tool.pnpm",):
            return None
        reason = _command_failure_reason(result)
        if reason is None:
            return None
        for value in (
            result.stdout_complete,
            result.stderr_complete,
            result.stdout_truncated,
            result.stderr_truncated,
        ):
            if type(value) is not bool:
                return None

        npm_error_code = None
        if (
            reason == CommandFailureReason.NONZERO_EXIT
            and result.stdout_complete
            and result.stderr_complete
            and not result.stdout_truncated
            and not result.stderr_truncated
            and type(result.stdout) is str
            and type(result.stderr) is str
        ):
            values: list[str] = []
            malformed_field = False
            for stream in (result.stdout, result.stderr):
                for line in stream.splitlines():
                    field_match = _NPM_ERROR_FIELD.fullmatch(line)
                    if field_match is None:
                        if re.match(r"^\s*npm (?:error|ERR!) code\b", line):
                            malformed_field = True
                        continue
                    value_match = _NPM_ERROR_VALUE.fullmatch(field_match.group(1))
                    if value_match is None:
                        malformed_field = True
                    else:
                        values.append(value_match.group(1))
            if not malformed_field and values and len(set(values)) == 1:
                try:
                    npm_error_code = NpmErrorCode(values[0])
                except ValueError:
                    npm_error_code = None
        return CommandFailureDiagnostic(
            action_id=action.action_id,
            tool=CommandFailureTool.PNPM,
            stage=CommandFailureStage.NPM_INSTALL,
            reason=reason,
            returncode=result.returncode,
            stdout_complete=result.stdout_complete,
            stderr_complete=result.stderr_complete,
            stdout_truncated=result.stdout_truncated,
            stderr_truncated=result.stderr_truncated,
            npm_error_code=npm_error_code,
            npm_config_cleanup_failed=cleanup_failed,
        )
    except (AttributeError, TypeError, ValueError):
        return None


def _bootstrap_ready(context: ExecutionContext) -> bool:
    return cli_bootstrap_ready(context)


def _selected_tool(context: ExecutionContext, tool: str | None) -> Path | None:
    if tool is None:
        return _find_brew(context)
    value = getattr(context, f"{tool}_path")
    if tool == "api_python":
        venv = context.api_venv_path or context.repo_root / "apps" / "api" / ".venv"
        if venv.exists() or venv.is_symlink():
            selected_venv_python = (
                None if value == context.api_base_python_path else value
            )
            return _api_venv_python(
                context.repo_root, selected_venv_python, context.api_venv_path
            )
        if value is not None:
            return value
        if context.api_base_python_path is not None:
            return context.api_base_python_path
        discovered = _find_python(context.subprocess_environment())
        return Path(discovered) if discovered else None
    if value is not None:
        return value
    if tool == "pnpm":
        local = discover_repository_pnpm(context.repo_root)
        if local is not None:
            return local
    return _find_executable(tool_alias(tool), context)


def _find_brew(context: ExecutionContext) -> Path | None:
    selected_path = shutil.which(
        "brew", path=context.subprocess_environment().get("PATH", "")
    )
    for candidate in (
        Path(selected_path) if selected_path else None,
        Path("/opt/homebrew/bin/brew"),
        Path("/usr/local/bin/brew"),
    ):
        if (
            candidate is not None
            and candidate.is_file()
            and os.access(candidate, os.X_OK)
        ):
            return Path(os.path.abspath(candidate))
    return None


def _find_executable(name: str, context: ExecutionContext) -> Path | None:
    env = context.subprocess_environment()
    path = next((v for k, v in env.items() if k.lower() == "path"), "")
    found = shutil.which(name, path=path)
    return Path(os.path.abspath(found)) if found else None


def tool_alias(tool: str) -> str:
    return "python3" if tool == "api_python" else tool


def _inspect_tool(
    check_id: str,
    tool: str | None,
    executable: Path | None,
    context: ExecutionContext,
    *,
    timeout: float | None = None,
) -> CheckResult:
    env = context.subprocess_environment()
    probe_options = {} if timeout is None else {"timeout": timeout}
    if tool == "homebrew":
        return _tool(
            check_id,
            ["brew", "--version"],
            True,
            cwd=context.repo_root,
            environment=env,
            executable=executable,
            **probe_options,
        )
    if executable is None:
        return _tool(
            check_id,
            [tool_alias(tool or ""), "--version"],
            True,
            cwd=context.repo_root,
            environment=env,
            executable=Path("/definitely/not/available"),
            **probe_options,
        )
    if not executable.is_file() or not os.access(executable, os.X_OK):
        return CheckResult(
            check_id,
            "tool",
            Status.ERROR,
            "The selected executable is unavailable or not executable.",
            required=True,
            message_key="tool.execution_error",
            message_params={"tool": tool or "unknown"},
        )
    if tool == "api_python":
        requirement = _python_requirement(context.repo_root)
        if requirement is None:
            return _invalid_requirement(check_id, "Python")
        return _python_tool_check(
            context.repo_root,
            requirement,
            env,
            executable,
            context.api_venv_path,
            selected_base_python=(
                executable if executable == context.api_base_python_path else None
            ),
            selected_base_python_identity=(
                context.api_base_python_identity
                if executable == context.api_base_python_path
                else None
            ),
            timeout=timeout,
        )
    if tool == "pnpm":
        if context.node_path is None or not _is_pnpm_javascript_entrypoint(executable):
            return _invalid_requirement(check_id, "pnpm")
        pin = _pnpm_pin(context.repo_root)
        if pin is None:
            return _invalid_requirement(check_id, "pnpm")
        return _tool(
            check_id,
            [str(context.node_path), str(executable), "--version"],
            True,
            pin,
            exact=True,
            cwd=context.repo_root,
            environment=env,
            executable=context.node_path,
            **probe_options,
        )
    if tool == "node":
        minimum = _node_minimum(context.repo_root)
        if minimum is None:
            return _invalid_requirement(check_id, "Node.js")
        return _tool(
            check_id,
            ["node", "--version"],
            True,
            minimum,
            cwd=context.repo_root,
            environment=env,
            executable=executable,
            **probe_options,
        )
    if tool == "ollama":
        if timeout is not None:
            return check_installation_in_context(True, env, executable, timeout=timeout)
        if os.name == "nt":
            return check_installation_in_context(
                True,
                env,
                executable,
                timeout=_default_tool_version_probe_timeout_seconds(),
            )
        return check_installation_in_context(True, env, executable)
    return _tool(
        check_id,
        [tool or "uv", "--version"],
        True,
        cwd=context.repo_root,
        environment=env,
        executable=executable,
        **probe_options,
    )


def _check_result(
    action: InstallAction,
    check: CheckResult,
    *,
    context_update: ExecutionContextUpdate | None = None,
) -> ActionResult:
    expected = _CHECK_ACTION_CONTRACTS.get(action.action_id)
    if (
        expected is None
        or action.action_type != expected[0]
        or action.check_ids != (expected[1],)
        or action.verification_ids
        or check.check_id != expected[1]
    ):
        return _result(action, False, "installer.action_contract_invalid")
    success = check.status == Status.PASS
    return ActionResult(
        action.action_id,
        ActionStatus.SUCCESS if success else ActionStatus.FAILED,
        "executor.action.succeeded" if success else "executor.action.failed",
        satisfied_check_ids=action.check_ids if success else (),
        error_code=None if success else "installer.validation_failed",
        context_update=context_update,
    )


def _invalid_requirement(check_id: str, tool: str) -> CheckResult:
    return CheckResult(
        check_id,
        "tool",
        Status.ERROR,
        "The repository version requirement could not be validated.",
        required=True,
        message_key="tool.execution_error",
        message_params={"tool": tool},
    )


def _node_minimum(root: Path) -> str | None:
    requirement = _node_requirement(root)
    return requirement.removeprefix(">=") if requirement else None


def _node_requirement(root: Path) -> str | None:
    try:
        return read_repository_requirements(root).node
    except (OSError, UnicodeError, ValueError, TypeError, KeyError):
        return None


def _pnpm_pin(root: Path) -> str | None:
    requirement = _pnpm_requirement(root)
    return requirement.removeprefix("==") if requirement else None


def _pnpm_requirement(root: Path) -> str | None:
    try:
        return f"=={read_repository_requirements(root).pnpm}"
    except (OSError, UnicodeError, ValueError, TypeError, KeyError):
        return None


def _python_install_requirement(root: Path) -> str | None:
    minimum = _python_requirement(root)
    return f">={minimum}" if minimum else None


def _python_requirement(root: Path) -> str | None:
    try:
        return read_repository_requirements(root).python
    except (OSError, UnicodeError, ValueError, TypeError, KeyError):
        return None


def _action_requirement_matches(
    action: InstallAction, tool: str | None, root: Path
) -> bool:
    if tool is None:
        return True
    if tool == "ollama":
        # Ollama has no repository-pinned minimum; its executable is verified
        # by the command probe and API capability checks.
        return True
    try:
        requirements = read_repository_requirements(root)
    except (OSError, UnicodeError, ValueError, TypeError, KeyError):
        return False
    expected = {
        "node": f">={requirements.node.removeprefix('>=')}",
        "pnpm": f"=={requirements.pnpm}",
        "uv": None,
        "api_python": f">={requirements.python}",
    }[tool]
    if action.description_params.get("required_version") != expected:
        return False
    preferred = action.description_params.get("preferred_version")
    return preferred == (requirements.preferred_node if tool == "node" else None)


def _dependency_requirement_matches(action: InstallAction, root: Path) -> bool:
    params = action.description_params
    if action.action_id.startswith(("frontend.", "widget.")):
        try:
            requirements = read_repository_requirements(root)
        except (OSError, UnicodeError, ValueError, TypeError, KeyError):
            return False
        return (
            params.get("node_requirement") == requirements.node
            and params.get("pnpm_version") == requirements.pnpm
            and params.get("preferred_node", "") == (requirements.preferred_node or "")
        )
    if action.action_id.startswith("api."):
        try:
            requirements = read_repository_requirements(root)
        except (OSError, UnicodeError, ValueError, TypeError, KeyError):
            return False
        return params.get("python_requirement") == f">={requirements.python}"
    return True


def _tool_context_update(
    action: InstallAction,
    tool: str | None,
    executable: Path | None,
    context: ExecutionContext,
) -> ExecutionContextUpdate | None:
    if tool is None or executable is None:
        return None
    expected_action = {
        "node": f"node.{action.action_id.split('.', 1)[1]}",
        "pnpm": f"pnpm.{action.action_id.split('.', 1)[1]}",
        "uv": f"uv.{action.action_id.split('.', 1)[1]}",
        "api_python": f"api_python.{action.action_id.split('.', 1)[1]}",
        "ollama": f"ollama.{action.action_id.split('.', 1)[1]}",
    }.get(tool)
    if action.action_id != expected_action:
        return None
    venv_path = None
    if tool == "api_python":
        candidate_venv = context.api_venv_path or (
            context.repo_root / "apps" / "api" / ".venv"
        )
        if (
            _api_venv_python(context.repo_root, executable, candidate_venv)
            == executable
        ):
            venv_path = candidate_venv
    return ExecutionContextUpdate(action.action_id, tool, executable, venv_path)


def _post_install_diagnostic(
    *,
    tool: str,
    candidate: Path,
    check: CheckResult,
    required_version: str | None,
    preferred_major: str | None,
    stage: PostInstallStage = PostInstallStage.PROBE,
    failure_reason: ProbeFailureReason | None = None,
) -> PostInstallDiagnostic | None:
    """Create optional safe diagnostics without changing the primary failure."""
    if tool not in {"node", "ollama"}:
        return None
    try:
        diagnostic_tool = PostInstallTool(tool)
        path_class = _executable_path_class(candidate)
        if not candidate.exists():
            discovery = ExecutableDiscovery.MISSING
        elif candidate.is_file() and os.access(candidate, os.X_OK):
            discovery = ExecutableDiscovery.FOUND
        else:
            discovery = ExecutableDiscovery.INVALID

        # A successful-looking probe paired with a vanished or replaced file is
        # ambiguous. Keep the primary install failure and omit this attachment.
        if discovery != ExecutableDiscovery.FOUND and check.status in {
            Status.PASS,
            Status.WARNING,
        }:
            return None

        key = check.message_key
        approved_keys = (
            {
                "tool.execution_error",
                "tool.missing",
                "tool.version_unparsed",
                "tool.version_mismatch",
                "tool.available",
            }
            if diagnostic_tool == PostInstallTool.NODE
            else {
                "ollama.installation.error",
                "ollama.installation.missing",
                "ollama.installation.version_unknown",
                "ollama.installation.available",
            }
        )
        if key not in approved_keys:
            key = (
                "tool.execution_error"
                if diagnostic_tool == PostInstallTool.NODE
                else "ollama.installation.error"
            )
        reason = failure_reason or check.probe_failure_reason
        if reason is None:
            reason = (
                ProbeFailureReason.VERSION_PARSE_FAILURE
                if check.status == Status.WARNING
                else ProbeFailureReason.EXECUTION_ERROR
            )
        if discovery != ExecutableDiscovery.FOUND and check.status in {
            Status.FAIL,
            Status.ERROR,
        }:
            reason = ProbeFailureReason.EXECUTABLE_NOT_FOUND

        detected_version = _safe_diagnostic_version(check.detected_version)
        raw_required = required_version or check.required_version
        safe_required = (
            raw_required
            if type(raw_required) is str
            and len(raw_required) <= 32
            and re.fullmatch(r"(?:>=|==)\d{1,3}(?:\.\d{1,3}){0,2}", raw_required)
            else None
        )
        safe_preferred = (
            preferred_major
            if type(preferred_major) is str
            and re.fullmatch(r"[1-9]\d{0,2}", preferred_major)
            else None
        )
        if stage == PostInstallStage.NODE_PREFERENCE and safe_preferred is None:
            return None
        return PostInstallDiagnostic(
            tool=diagnostic_tool,
            stage=stage,
            check_status=check.status,
            message_key=key,
            failure_reason=reason,
            detected_version=detected_version,
            required_version=safe_required,
            preferred_major=safe_preferred if tool == "node" else None,
            executable_discovery=discovery,
            executable_path_class=path_class,
        )
    except (OSError, TypeError, ValueError):
        # Diagnostics are best-effort metadata; never mask the authoritative
        # installer.post_install_validation_failed result.
        return None


def _optional_post_install_diagnostic(**kwargs) -> PostInstallDiagnostic | None:
    """Keep diagnostic generation strictly subordinate to the install failure."""
    try:
        return _post_install_diagnostic(**kwargs)
    except Exception:  # noqa: BLE001 - optional diagnostics cannot mask failure
        return None


def _safe_diagnostic_version(value: str | None) -> str | None:
    if (
        type(value) is str
        and len(value) <= 32
        and re.fullmatch(r"\d{1,3}(?:\.\d{1,3}){0,3}", value)
    ):
        return value
    return None


def _executable_path_class(candidate: Path) -> ExecutablePathClass:
    absolute = Path(os.path.abspath(os.fspath(candidate)))
    for root in _HOMEBREW_ROOTS:
        if _path_is_within(absolute, root / "opt"):
            return ExecutablePathClass.HOMEBREW_OPT
        if _path_is_within(absolute, root / "Cellar"):
            return ExecutablePathClass.HOMEBREW_CELLAR
        if _path_is_within(absolute, root / "bin"):
            return ExecutablePathClass.PATH
    return ExecutablePathClass.OTHER


def _node_formula(preferred_version: str | None) -> tuple[str | None, str]:
    if preferred_version is None:
        return "node", "node"
    if not re.fullmatch(r"[1-9]\d*", preferred_version):
        return None, "node"
    return f"node@{preferred_version}", "node"


def _node_preference_matches(version: str | None, preferred: str | None) -> bool:
    if preferred is None:
        return True
    match = re.match(r"(\d+)(?:\.|$)", version or "")
    return match is not None and match.group(1) == preferred


def _secure_runtime_executable(*, root: Path, runtime: Path, executable: Path) -> bool:
    if not _secure_runtime_directory(root, runtime):
        return False
    try:
        info = executable.lstat()
        target = executable.resolve(strict=True)
        target.relative_to(runtime.resolve(strict=True))
        return (
            stat.S_ISREG(info.st_mode) or stat.S_ISLNK(info.st_mode)
        ) and target.is_file()
    except (OSError, ValueError):
        return False


def _path_is_within(path: Path, parent: Path) -> bool:
    try:
        path.relative_to(parent)
        return True
    except ValueError:
        return False


@dataclass
class _OwnedNpmConfigFiles:
    parent: Path
    directory: Path
    directory_identity: tuple[int, int]
    userconfig: Path
    globalconfig: Path
    file_identities: tuple[tuple[Path, tuple[int, int]], ...]
    cleaned: bool = False

    def cleanup(self) -> bool:
        if self.cleaned:
            return True
        success = _cleanup_owned_npm_config_files(
            self.parent,
            self.directory,
            self.directory_identity,
            self.file_identities,
        )
        self.cleaned = success
        return success


class _NpmConfigCleanupFailed(RuntimeError):
    """Creation failed and at least one invocation-owned path remains."""


class _NpmConfigCreationCancelled(KeyboardInterrupt):
    """Configuration creation was interrupted; cleanup status is explicit."""

    def __init__(self, *, cleanup_failed: bool) -> None:
        self.cleanup_failed = cleanup_failed


def _is_reparse_point(info: os.stat_result) -> bool:
    if stat.S_ISLNK(info.st_mode):
        return True
    if os.name == "nt":
        attrs = getattr(info, "st_file_attributes", 0)
        if attrs & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400):
            return True
    return False


def _create_npm_config_files() -> _OwnedNpmConfigFiles | None:
    """Create two empty, private npm configs in a uniquely owned temp folder."""
    os_name = getattr(os, "name", None)
    is_posix = os_name != "nt"
    if is_posix and (
        not hasattr(os, "O_NOFOLLOW")
        or not hasattr(os, "geteuid")
        or not hasattr(os, "fchmod")
    ):
        return None
    parent: Path | None = None
    directory: Path | None = None
    directory_identity: tuple[int, int] | None = None
    directory_creation_started = False
    created_files: list[tuple[Path, tuple[int, int]]] = []
    try:
        parent = Path(tempfile.gettempdir()).resolve(strict=True)
        if not stat.S_ISDIR(parent.stat().st_mode):
            return None
        directory_creation_started = True
        directory = Path(tempfile.mkdtemp(prefix="embaid-npm-config-", dir=parent))
        dir_stat = directory.lstat()
        directory_identity = (dir_stat.st_dev, dir_stat.st_ino)
        if (
            not stat.S_ISDIR(dir_stat.st_mode)
            or _is_reparse_point(dir_stat)
            or (is_posix and dir_stat.st_uid != os.geteuid())
            or (is_posix and stat.S_IMODE(dir_stat.st_mode) != 0o700)
            or directory.resolve(strict=True).parent != parent
        ):
            if not _cleanup_owned_npm_config_files(
                parent, directory, directory_identity, ()
            ):
                raise _NpmConfigCleanupFailed
            return None

        paths = (directory / "user.npmrc", directory / "global.npmrc")
        open_flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
        if is_posix:
            open_flags |= os.O_NOFOLLOW
        for path in paths:
            descriptor = os.open(path, open_flags, 0o600)
            try:
                initial = os.fstat(descriptor)
                identity = (initial.st_dev, initial.st_ino)
                created_files.append((path, identity))
                if is_posix:
                    os.fchmod(descriptor, 0o600)
                checked = os.fstat(descriptor)
                path_stat = path.lstat()
                if (
                    not stat.S_ISREG(checked.st_mode)
                    or _is_reparse_point(path_stat)
                    or (is_posix and checked.st_uid != os.geteuid())
                    or checked.st_nlink != 1
                    or checked.st_size != 0
                    or (is_posix and stat.S_IMODE(checked.st_mode) != 0o600)
                    or (path_stat.st_dev, path_stat.st_ino) != identity
                    or not stat.S_ISREG(path_stat.st_mode)
                    or path.resolve(strict=True).parent
                    != directory.resolve(strict=True)
                ):
                    raise OSError("temporary npm config failed validation")
            finally:
                os.close(descriptor)

        if len({path for path, _identity in created_files}) != 2:
            raise OSError("temporary npm configs are not distinct")
        return _OwnedNpmConfigFiles(
            parent=parent,
            directory=directory,
            directory_identity=directory_identity,
            userconfig=paths[0],
            globalconfig=paths[1],
            file_identities=tuple(created_files),
        )
    except _NpmConfigCleanupFailed:
        raise
    except KeyboardInterrupt as exc:
        cleanup_failed = False
        if directory_creation_started:
            if directory is None or directory_identity is None:
                # Creation may have crossed the syscall boundary without a
                # verifiable returned path/identity. Never guess what to unlink.
                cleanup_failed = True
            else:
                try:
                    cleanup_failed = not _cleanup_owned_npm_config_files(
                        parent,
                        directory,
                        directory_identity,
                        tuple(created_files),
                    )
                except BaseException:  # noqa: BLE001 - cancellation cleanup is bounded
                    cleanup_failed = True
        raise _NpmConfigCreationCancelled(cleanup_failed=cleanup_failed) from exc
    except (OSError, RuntimeError, TypeError, ValueError):
        if directory_creation_started and directory is not None:
            # mkdtemp returned a resource, but without its identity we cannot
            # safely unlink it or claim cleanup succeeded.
            if parent is None or directory_identity is None:
                raise _NpmConfigCleanupFailed
            try:
                cleanup_succeeded = _cleanup_owned_npm_config_files(
                    parent, directory, directory_identity, tuple(created_files)
                )
            except KeyboardInterrupt as exc:
                raise _NpmConfigCreationCancelled(cleanup_failed=True) from exc
            except BaseException as exc:
                raise _NpmConfigCleanupFailed from exc
            if not cleanup_succeeded:
                raise _NpmConfigCleanupFailed
        return None


def _cleanup_owned_npm_config_files(
    parent: Path,
    directory: Path,
    directory_identity: tuple[int, int],
    file_identities: tuple[tuple[Path, tuple[int, int]], ...],
) -> bool:
    """Unlink only verified files and directory created by this invocation."""
    is_posix = os.name == "posix"
    try:
        parent = parent.resolve(strict=True)
        directory_stat = directory.lstat()
        if (
            (directory_stat.st_dev, directory_stat.st_ino) != directory_identity
            or not stat.S_ISDIR(directory_stat.st_mode)
            or _is_reparse_point(directory_stat)
            or (is_posix and directory_stat.st_uid != os.geteuid())
            or (is_posix and stat.S_IMODE(directory_stat.st_mode) != 0o700)
            or directory.resolve(strict=True).parent != parent
        ):
            return False
        for path, identity in file_identities:
            if path.parent != directory or path.name not in {
                "user.npmrc",
                "global.npmrc",
            }:
                return False
            info = path.lstat()
            if (
                (info.st_dev, info.st_ino) != identity
                or not stat.S_ISREG(info.st_mode)
                or _is_reparse_point(info)
                or (is_posix and info.st_uid != os.geteuid())
                or info.st_nlink != 1
                or path.resolve(strict=True).parent != directory.resolve(strict=True)
            ):
                return False
        for path, _identity in file_identities:
            path.unlink()
        directory.rmdir()
        return True
    except (OSError, RuntimeError, TypeError, ValueError):
        return False


def _secure_runtime_directory(root: Path, target: Path) -> bool:
    setup = root / ".setup"
    runtimes = setup / "runtimes"
    for path in (setup, runtimes, target):
        try:
            path.mkdir(mode=0o700)
        except FileExistsError:
            pass
        except OSError:
            return False
        try:
            info = path.lstat()
        except OSError:
            return False
        if not stat.S_ISDIR(info.st_mode):
            return False
    node_modules = target / "node_modules"
    for managed in (node_modules, node_modules / ".bin", node_modules / "pnpm"):
        if managed.exists() or managed.is_symlink():
            try:
                info = managed.lstat()
            except OSError:
                return False
            if not stat.S_ISDIR(info.st_mode):
                return False
    pnpm_link = node_modules / ".bin" / "pnpm"
    if pnpm_link.exists() or pnpm_link.is_symlink():
        try:
            info = pnpm_link.lstat()
            target_root = target.resolve(strict=True)
            if stat.S_ISLNK(info.st_mode):
                pnpm_link.resolve(strict=True).relative_to(target_root)
            elif not stat.S_ISREG(info.st_mode):
                return False
        except (OSError, ValueError):
            return False
    return True


def _npm_project_config_absent(runtime: Path) -> bool:
    """Reject an npm project config at the install prefix selected by --prefix."""
    try:
        (runtime / ".npmrc").lstat()
    except FileNotFoundError:
        return True
    except OSError:
        return False
    return False


def _formula_prefix_valid(prefix: Path, formula: str) -> bool:
    opt_prefixes = tuple(root / "opt" / formula for root in _HOMEBREW_ROOTS)
    cellar_prefixes = tuple(root / "Cellar" / formula for root in _HOMEBREW_ROOTS)
    if not any(
        _path_is_within(prefix, allowed)
        for allowed in (*opt_prefixes, *cellar_prefixes)
    ):
        return False
    try:
        resolved = prefix.resolve(strict=True)
        return any(
            _path_is_within(resolved, cellar.resolve(strict=False))
            for cellar in cellar_prefixes
        )
    except OSError:
        return False


def _parse_lsof_listener(value: str) -> tuple[str, int] | None:
    """Parse one `lsof -F n` TCP listener name without accepting wildcards."""
    name = value.removesuffix(" (LISTEN)")
    try:
        if name.startswith("["):
            close = name.index("]")
            host = name[1:close]
            if name[close + 1 : close + 2] != ":":
                return None
            port_text = name[close + 2 :]
        else:
            host, port_text = name.rsplit(":", 1)
        address = ipaddress.ip_address(host).compressed.casefold()
        port = int(port_text)
    except (ValueError, IndexError):
        return None
    if not 1 <= port <= 65535:
        return None
    return address, port
