"""macOS Apple Silicon installation actions with explicit, testable handlers."""

from __future__ import annotations

import hashlib
import importlib.util
import os
import platform
import re
import shutil
import stat
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Protocol

from setup_cli.core.models import CheckResult, Status
from setup_cli.deployments.local import (
    _api_dependencies,
    _api_venv_python,
    _find_python,
    _frontend_dependencies,
    _python_tool_check,
    _tool,
)
from setup_cli.installation.command import (
    InstallationCommandRunner,
    InstallCommandResult,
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
    ActionResult,
    ActionStatus,
    ActionType,
    CancellationToken,
    ExecutionContextUpdate,
    InstallAction,
    OwnedResource,
    ProgressCallback,
    ResourceRegistrationCallback,
)
from setup_cli.installation.planner import PlanningResult
from setup_cli.installation.requirements import read_repository_requirements
from setup_cli.platforms.darwin import DarwinPlatformAdapter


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
    ) -> None:
        self._runner = runner or InstallationCommandRunner()
        self._configuration_manager = configuration_manager
        self._configuration_preview = configuration_preview
        self._planning_result = planning_result
        self._authorization = authorization

    def supports(self, platform_info: dict[str, str | bool]) -> bool:
        return (
            platform_info.get("operating_system") == "Darwin"
            and str(platform_info.get("architecture", "")).lower()
            in {"arm64", "aarch64"}
            and platform.system() == "Darwin"
            and platform.machine().lower() in {"arm64", "aarch64"}
        )

    def supports_action(self, action: InstallAction) -> bool:
        if action.action_id == "installation.verify":
            return False  # Ollama/model and dimensional probes are Phase 2.6.
        if action.action_id == "homebrew.install":
            return False  # No safe CLT/privilege/bootstrap contract yet.
        if action.action_id.startswith(("ollama.", "model.", "embedding.dimension")):
            return False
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
        del prior_results, owned_resources, register_owned_resource
        if not self.supports_action(action):
            return _result(action, False, "installer.unsupported_action")
        if cancellation.is_cancelled:
            return _result(action, False, "installer.cancelled", cancelled=True)
        if not _dependency_requirement_matches(action, context.repo_root):
            return _result(action, False, "installer.repository_requirement_mismatch")
        if action.action_id == "platform.verify":
            _, check = DarwinPlatformAdapter().identify()
            return _check_result(action, check)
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
            executable = _selected_tool(context, tool)
        except (OSError, ValueError):
            return _result(action, False, "installer.runtime_path_unsafe")
        if install:
            current = _inspect_tool(check_id, tool, executable, context)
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
            executable = _selected_tool(context, tool)
        check = _inspect_tool(check_id, tool, executable, context)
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
        if tool not in {"node", "uv", "api_python"}:
            return _result(action, False, "installer.install_route_unsupported")
        brew = _find_brew(context)
        if brew is None:
            return _result(action, False, "installer.homebrew_required")
        if (
            _inspect_tool("tool.homebrew", "homebrew", brew, context).status
            != Status.PASS
        ):
            return _result(action, False, "installer.homebrew_invalid")
        if tool == "node":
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
        check = _inspect_tool(
            {"node": "tool.node", "uv": "tool.uv", "api_python": "tool.python"}[tool],
            tool,
            candidate,
            context,
        )
        if check.status != Status.PASS:
            return _result(action, False, "installer.post_install_validation_failed")
        if tool == "node" and not _node_preference_matches(
            check.detected_version, action.description_params.get("preferred_version")
        ):
            return _result(action, False, "installer.post_install_validation_failed")
        update = ExecutionContextUpdate(action.action_id, tool, candidate)
        return _result(action, True, context_update=update)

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
        npm = context.node_path.parent / "npm"
        node_prefix = context.node_path.resolve(strict=True).parent.parent
        if (
            match is None
            or pin != _pnpm_requirement(context.repo_root)
            or not _is_pnpm_javascript_entrypoint(npm)
            or not os.access(npm, os.R_OK)
            or not _path_is_within(npm.resolve(strict=True), node_prefix)
        ):
            return _result(action, False, "installer.pnpm_requirement_invalid")
        runtime = context.repo_root / ".setup" / "runtimes" / "pnpm"
        if not _secure_runtime_directory(context.repo_root, runtime):
            return _result(action, False, "installer.runtime_path_unsafe")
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
                "/dev/null",
                "--globalconfig",
                "/dev/null",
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
        failed = _command_failure(action, outcome)
        if failed:
            return failed
        executable = runtime / "node_modules" / ".bin" / "pnpm"
        if not _secure_runtime_executable(
            root=context.repo_root, runtime=runtime, executable=executable
        ):
            return _result(action, False, "installer.runtime_path_unsafe")
        check = _inspect_tool("tool.pnpm", "pnpm", executable, context)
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
        pnpm = _validated_pnpm_entrypoint(action, context)
        if pnpm is None:
            return _result(action, False, "installer.frontend_tools_invalid")
        node, entrypoint = pnpm
        outcome = self._runner.run(
            node,
            (str(entrypoint), "install", "--frozen-lockfile"),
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
        if not _safe_api_sync_target(context.repo_root, venv):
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
            selected_check = _tool(
                "tool.python",
                [str(context.api_python_path), "--version"],
                True,
                _python_requirement(context.repo_root),
                environment=context.subprocess_environment(),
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
        if not _safe_api_sync_target(context.repo_root, venv):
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
            pnpm = _validated_pnpm_entrypoint(action, context)
            if pnpm is None:
                return _result(action, False, "installer.frontend_tools_invalid")
            node, entrypoint = pnpm
            outcome = self._runner.run(
                node,
                (str(entrypoint), "--filter", "@embaid/widget", "build"),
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
            if not stat.S_ISDIR(directory.lstat().st_mode):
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
    if not stat.S_ISDIR(dist_info.st_mode):
        return False, None
    try:
        artifact_info = artifact.lstat()
    except FileNotFoundError:
        return True, None
    except OSError:
        return False, None
    if not stat.S_ISREG(artifact_info.st_mode):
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


def _result(
    action: InstallAction,
    success: bool,
    error_code: str | None = None,
    *,
    cancelled: bool = False,
    context_update: ExecutionContextUpdate | None = None,
    message_params: Mapping[str, str] | None = None,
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
    )


def _command_failure(
    action: InstallAction, result: InstallCommandResult
) -> ActionResult | None:
    if (
        result.error_code is None
        and result.cleanup_error_code is None
        and result.returncode == 0
        and result.stdout_complete
        and result.stderr_complete
    ):
        return None
    cancelled = result.error_code == "cancelled"
    if result.cleanup_error_code == "process_cleanup_failed":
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
        "cancelled": "installer.cancelled",
        "timeout": "installer.command_timeout",
        "invalid_timeout": "installer.invalid_timeout",
        "executable_unavailable": "installer.executable_unavailable",
        "working_directory_invalid": "installer.working_directory_invalid",
        "process_start_failed": "installer.process_start_failed",
        "process_cleanup_failed": "installer.process_cleanup_failed",
        "output_incomplete": "installer.output_incomplete",
        "runner_internal_error": "installer.runner_internal_error",
        "runner_setup_failed": "installer.runner_setup_failed",
        "platform_unsupported": "installer.platform_unsupported",
    }.get(
        result.error_code,
        "installer.output_incomplete"
        if not result.stdout_complete or not result.stderr_complete
        else "installer.command_failed",
    )
    return _result(action, False, code, cancelled=cancelled)


def _bootstrap_ready(context: ExecutionContext) -> bool:
    expected = context.repo_root / "tools" / "setup_cli" / ".venv"
    try:
        return (
            Path(sys.prefix) == expected
            and sys.version_info >= (3, 13)
            and importlib.util.find_spec("rich") is not None
        )
    except (ImportError, ValueError):
        return False


def _selected_tool(context: ExecutionContext, tool: str | None) -> Path | None:
    if tool is None:
        return _find_brew(context)
    value = getattr(context, f"{tool}_path")
    if value is not None:
        return value
    if tool == "api_python":
        venv = context.api_venv_path or context.repo_root / "apps" / "api" / ".venv"
        if venv.exists() or venv.is_symlink():
            return _api_venv_python(context.repo_root, None, context.api_venv_path)
        discovered = _find_python(context.subprocess_environment())
        return Path(discovered) if discovered else None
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
    path = context.subprocess_environment().get("PATH", "")
    found = shutil.which(name, path=path)
    return Path(os.path.abspath(found)) if found else None


def tool_alias(tool: str) -> str:
    return "python3" if tool == "api_python" else tool


def _inspect_tool(
    check_id: str,
    tool: str | None,
    executable: Path | None,
    context: ExecutionContext,
) -> CheckResult:
    env = context.subprocess_environment()
    if tool == "homebrew":
        return _tool(
            check_id,
            ["brew", "--version"],
            True,
            cwd=context.repo_root,
            environment=env,
            executable=executable,
        )
    if executable is None:
        return _tool(
            check_id,
            [tool_alias(tool or ""), "--version"],
            True,
            cwd=context.repo_root,
            environment=env,
            executable=Path("/definitely/not/available"),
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
        )
    return _tool(
        check_id,
        [tool or "uv", "--version"],
        True,
        cwd=context.repo_root,
        environment=env,
        executable=executable,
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


def _formula_prefix_valid(prefix: Path, formula: str) -> bool:
    opt_prefixes = (
        Path("/opt/homebrew/opt") / formula,
        Path("/usr/local/opt") / formula,
    )
    cellar_prefixes = (
        Path("/opt/homebrew/Cellar") / formula,
        Path("/usr/local/Cellar") / formula,
    )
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
