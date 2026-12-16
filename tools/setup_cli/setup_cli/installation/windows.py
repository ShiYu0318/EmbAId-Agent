"""Native Windows 10/11 (64-bit x64) installation actions with explicit, testable handlers."""

from __future__ import annotations

import ctypes
import hashlib
import ipaddress
import os
import posixpath
import re
import shutil
import socket
import stat
import struct
import subprocess
import tempfile
import zipfile
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from setup_cli.core.models import CheckResult, ProbeFailureReason, Status
from setup_cli.deployments.local import (
    _api_venv_python,
    _find_python,
    _is_windows_store_alias,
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
    discover_repository_node,
    discover_repository_ollama,
    discover_repository_pnpm,
    discover_repository_uv,
    is_pnpm_javascript_entrypoint,
)
from setup_cli.installation.executor import ExecutionAuthorization
from setup_cli.installation.macos import (
    CommandRunner,
    MacOSInstallerAdapter,
    _command_failure,
    _find_executable,
    _inspect_tool,
    _is_reparse_point,
    _node_preference_matches,
    _node_requirement,
    _path_is_within,
    _pnpm_pin,
    _post_install_diagnostic,
    _python_install_requirement,
    _result,
    _validated_endpoint,
)
from setup_cli.installation.models import (
    ActionResult,
    CancellationToken,
    ExecutablePathClass,
    ExecutionContextUpdate,
    InstallAction,
    PostInstallDiagnostic,
    PostInstallStage,
    ProgressCallback,
)
from setup_cli.installation.ollama import OllamaHTTPClient
from setup_cli.installation.planner import PlanningResult
from setup_cli.platforms.windows import (
    WindowsPlatformAdapter,
    is_supported_windows_platform,
)


@dataclass(frozen=True)
class PinnedWindowsArchive:
    version: str
    url: str
    archive_name: str
    sha256: str
    max_bytes: int
    max_uncompressed_bytes: int
    top_level_dir: str | None = None


WINDOWS_UV_ARCHIVE = PinnedWindowsArchive(
    version="0.13.13",
    url="https://github.com/astral-sh/uv/releases/download/0.13.13/uv-x86_64-pc-windows-msvc.zip",
    archive_name="uv-x86_64-pc-windows-msvc.zip",
    sha256="b656d0fee47bfac6d2656743c74131b248aaadcfa7359fa0b0c05b07d8ed576a",
    max_bytes=104_857_600,
    max_uncompressed_bytes=314_572_800,
    top_level_dir=None,
)

WINDOWS_NODE_ARCHIVES: Mapping[str, PinnedWindowsArchive] = {
    "22": PinnedWindowsArchive(
        version="22.24.0",
        url="https://nodejs.org/dist/v22.24.0/node-v22.24.0-win-x64.zip",
        archive_name="node-v22.24.0-win-x64.zip",
        sha256="4263b6f719b291ceec663d4416100e745429f3981e76eb97d362409e635e3366",
        max_bytes=157_286_400,
        max_uncompressed_bytes=524_288_000,
        top_level_dir="node-v22.24.0-win-x64",
    ),
    "20": PinnedWindowsArchive(
        version="20.20.2",
        url="https://nodejs.org/dist/v20.20.2/node-v20.20.2-win-x64.zip",
        archive_name="node-v20.20.2-win-x64.zip",
        sha256="dc3700fdd57a63eedb8fd7e3c7baaa32e6a740a1b904167ff4204bc68ed8bf77",
        max_bytes=157_286_400,
        max_uncompressed_bytes=524_288_000,
        top_level_dir="node-v20.20.2-win-x64",
    ),
}
DEFAULT_WINDOWS_NODE_MAJOR = "22"

WINDOWS_OLLAMA_ARCHIVE = PinnedWindowsArchive(
    version="0.40.22",
    url="https://github.com/ollama/ollama/releases/download/v0.40.22/ollama-windows-amd64.zip",
    archive_name="ollama-windows-amd64.zip",
    sha256="8c07d3b7cdc20d8d5a5e129b44f2001e1bd55a06623c448ddcfa91673103f0a8",
    max_bytes=4_294_967_296,
    max_uncompressed_bytes=8_589_934_592,
    top_level_dir=None,
)

_WINDOWS_RESERVED_NAMES = frozenset(
    {
        "con",
        "prn",
        "aux",
        "nul",
        *(f"com{i}" for i in range(1, 10)),
        *(f"lpt{i}" for i in range(1, 10)),
    }
)

_AF_INET = 2
_AF_INET6 = 23
_TCP_TABLE_OWNER_PID_LISTENER = 3
_MIB_TCP_STATE_LISTEN = 2
_ERROR_INSUFFICIENT_BUFFER = 122

TcpListenerRow = tuple[ipaddress.IPv4Address | ipaddress.IPv6Address, int, int]
TcpTableReader = Callable[[bool], tuple[TcpListenerRow, ...] | None]


class WindowsInstallerAdapter(MacOSInstallerAdapter):
    """Local installer for native Windows 10/11 (64-bit x64).

    All Windows tool installations stay user-owned and repository-local inside
    ``.setup/``. This adapter never requests administrator elevation (UAC),
    never requires winget, never installs Homebrew, and never modifies system
    PATH, registry entries, PowerShell Execution Policy, or Windows services.
    """

    name = "windows-x64"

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
        platform_adapter: WindowsPlatformAdapter | None = None,
        tcp_table_reader: TcpTableReader | None = None,
    ) -> None:
        super().__init__(
            runner=runner or InstallationCommandRunner(),
            configuration_manager=configuration_manager,
            configuration_preview=configuration_preview,
            planning_result=planning_result,
            authorization=authorization,
            ollama_client=ollama_client or OllamaHTTPClient(),
            process_factory=process_factory,
            diagnostics=diagnostics,
        )
        self._platform_adapter = platform_adapter or WindowsPlatformAdapter()
        self._tcp_table_reader = tcp_table_reader or _read_windows_tcp_listeners

    def supports(self, platform_info: dict[str, str | bool]) -> bool:
        if not is_supported_windows_platform(platform_info):
            return False
        live_info, _ = self._platform_adapter.identify()
        return is_supported_windows_platform(live_info)

    def supports_action(self, action: InstallAction) -> bool:
        if action.action_id.startswith("homebrew."):
            return False
        return super().supports_action(action)

    def _verify_platform_check(self) -> CheckResult:
        _, check = self._platform_adapter.identify()
        return check

    def _final_platform_supported(
        self, observed_platform: dict[str, str | bool] | object
    ) -> bool:
        if not isinstance(observed_platform, dict):
            return False
        if not is_supported_windows_platform(observed_platform):
            return False
        live_info, _ = self._platform_adapter.identify()
        return is_supported_windows_platform(live_info)

    def _resolve_tool(
        self, context: ExecutionContext, tool: str | None
    ) -> Path | None:
        if tool is None:
            return None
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
            discovered = _find_python(
                context.subprocess_environment(), is_windows=True
            )
            if discovered and _is_windows_store_alias(discovered):
                return None
            return Path(discovered) if discovered else None
        if value is not None:
            return value
        if tool == "pnpm":
            local = discover_repository_pnpm(context.repo_root)
            if local is not None:
                return local
            found = _find_executable("pnpm", context)
            if found is not None:
                resolved_js = _resolve_windows_pnpm_cmd_js(found)
                return resolved_js if resolved_js is not None else found
            return None
        if tool == "node":
            local = discover_repository_node(context.repo_root)
            if local is not None:
                return local
        elif tool == "uv":
            local = discover_repository_uv(context.repo_root)
            if local is not None:
                return local
        elif tool == "ollama":
            local = discover_repository_ollama(context.repo_root)
            if local is not None:
                return local
            found = _find_executable("ollama", context)
            if found is not None:
                return found
            return _find_windows_user_ollama(context)
        return _find_executable(tool, context)

    def _check_api_sync_target(self, root: Path, venv: Path) -> bool:
        return _safe_windows_api_sync_target(root, venv)

    def _resolve_npm_cli(self, node_path: Path) -> Path | None:
        try:
            resolved_node = node_path.resolve(strict=True)
            node_dir = resolved_node.parent
        except OSError:
            return None
        candidates = (
            node_path.parent / "node_modules" / "npm" / "bin" / "npm-cli.js",
            node_dir / "node_modules" / "npm" / "bin" / "npm-cli.js",
        )
        for candidate in candidates:
            try:
                if (
                    is_pnpm_javascript_entrypoint(candidate)
                    and os.access(candidate, os.R_OK)
                    and _path_is_within(candidate.resolve(strict=True), node_dir)
                ):
                    return candidate
            except OSError:
                continue
        return None

    def _pnpm_installed_executable(self, runtime: Path) -> Path:
        return runtime / "node_modules" / "pnpm" / "bin" / "pnpm.cjs"

    def _inspect_tool_for_action(
        self,
        check_id: str,
        tool: str | None,
        executable: Path | None,
        context: ExecutionContext,
        *,
        timeout: float | None = None,
    ) -> CheckResult:
        probe_options = {} if timeout is None else {"timeout": timeout}
        if tool == "pnpm" and executable is not None:
            env = context.subprocess_environment()
            pin = _pnpm_pin(context.repo_root)
            if pin is None:
                return _inspect_tool(
                    check_id, tool, executable, context, **probe_options
                )
            if is_pnpm_javascript_entrypoint(executable):
                return _inspect_tool(
                    check_id, tool, executable, context, **probe_options
                )
            resolved_js = _resolve_windows_pnpm_cmd_js(executable)
            if resolved_js is not None and context.node_path is not None:
                return _inspect_tool(
                    check_id, tool, resolved_js, context, **probe_options
                )
            if (
                executable.is_file()
                and executable.suffix.casefold() in {".exe", ".cmd", ".bat"}
                and context.node_path is not None
            ):
                return _tool(
                    check_id,
                    [str(executable), "--version"],
                    True,
                    pin,
                    exact=True,
                    cwd=context.repo_root,
                    environment=env,
                    executable=executable,
                    **probe_options,
                )
        return _inspect_tool(check_id, tool, executable, context, **probe_options)

    def _validated_pnpm_command(
        self, action: InstallAction, context: ExecutionContext
    ) -> tuple[Path, tuple[str, ...]] | None:
        if context.node_path is None or not context.node_path.is_file():
            return None
        try:
            entrypoint = self._resolve_tool(context, "pnpm")
        except (OSError, ValueError):
            return None
        if entrypoint is None:
            return None
        expected = _pnpm_pin(context.repo_root)
        if expected is None or action.description_params.get("pnpm_version") != expected:
            return None
        if is_pnpm_javascript_entrypoint(entrypoint):
            check = self._inspect_tool_for_action(
                "tool.pnpm", "pnpm", entrypoint, context
            )
            if check.status != Status.PASS or check.detected_version != expected:
                return None
            return context.node_path, (str(entrypoint),)
        resolved_js = _resolve_windows_pnpm_cmd_js(entrypoint)
        if resolved_js is not None:
            check = self._inspect_tool_for_action(
                "tool.pnpm", "pnpm", resolved_js, context
            )
            if check.status != Status.PASS or check.detected_version != expected:
                return None
            return context.node_path, (str(resolved_js),)
        if entrypoint.is_file() and entrypoint.suffix.casefold() in {
            ".exe",
            ".cmd",
            ".bat",
        }:
            check = self._inspect_tool_for_action(
                "tool.pnpm", "pnpm", entrypoint, context
            )
            if check.status != Status.PASS or check.detected_version != expected:
                return None
            return entrypoint, ()
        return None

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
        if tool == "uv":
            return self._install_uv(action, context, cancellation, on_progress)
        if tool == "api_python":
            return self._install_api_python(action, context, cancellation, on_progress)
        if tool == "node":
            return self._install_node(action, context, cancellation, on_progress)
        if tool == "ollama":
            return self._install_ollama(action, context, cancellation, on_progress)
        return _result(action, False, "installer.install_route_unsupported")

    def _install_uv(
        self,
        action: InstallAction,
        context: ExecutionContext,
        cancellation: CancellationToken,
        on_progress: ProgressCallback | None,
    ) -> ActionResult:
        curl = _find_windows_curl(context)
        if curl is None:
            return _result(action, False, "installer.executable_unavailable")
        if not _ensure_setup_directories(context.repo_root, ("runtimes",)):
            return _result(action, False, "installer.runtime_path_unsafe")
        runtime = context.repo_root / ".setup" / "runtimes" / "uv"
        if not _safe_missing_or_directory(runtime):
            return _result(action, False, "installer.runtime_path_unsafe")
        staging = _create_private_staging(context.repo_root, "uv")
        if staging is None:
            return _result(action, False, "installer.runtime_path_unsafe")
        try:
            archive_path = staging.path / WINDOWS_UV_ARCHIVE.archive_name
            download_failure = self._download_verified_archive(
                action,
                curl,
                WINDOWS_UV_ARCHIVE,
                archive_path,
                context,
                cancellation,
                on_progress,
                timeout=1800,
            )
            if download_failure is not None:
                return download_failure
            extracted_uv = _extract_verified_uv_zip(
                archive_path, staging.path / "extracted", WINDOWS_UV_ARCHIVE
            )
            if extracted_uv is None:
                return _result(action, False, "installer.archive_invalid")
            candidate = _publish_uv_binary(runtime, extracted_uv)
            if candidate is None:
                return _result(action, False, "installer.install_path_invalid")
        finally:
            staging.cleanup()

        check = _inspect_tool("tool.uv", "uv", candidate, context)
        if check.status != Status.PASS:
            return _result(action, False, "installer.post_install_validation_failed")
        return _result(
            action,
            True,
            context_update=ExecutionContextUpdate(action.action_id, "uv", candidate),
        )

    def _install_api_python(
        self,
        action: InstallAction,
        context: ExecutionContext,
        cancellation: CancellationToken,
        on_progress: ProgressCallback | None,
    ) -> ActionResult:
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
        requested_series = f"{match.group(1)}.{match.group(2)}"

        try:
            uv_path = self._resolve_tool(context, "uv")
        except (OSError, ValueError):
            return _result(action, False, "installer.runtime_path_unsafe")
        if (
            uv_path is None
            or _inspect_tool("tool.uv", "uv", uv_path, context).status != Status.PASS
        ):
            return _result(action, False, "installer.uv_required")

        if not _ensure_setup_directories(context.repo_root, ("python",)):
            return _result(action, False, "installer.runtime_path_unsafe")
        python_install_dir = context.repo_root / ".setup" / "python"
        if not _safe_missing_or_directory(python_install_dir / "bin"):
            return _result(action, False, "installer.runtime_path_unsafe")

        install_env = {
            "UV_PYTHON_INSTALL_DIR": str(python_install_dir),
            "UV_PYTHON_BIN_DIR": str(python_install_dir / "bin"),
            "UV_PYTHON_INSTALL_BIN": "1",
            "UV_PYTHON_DOWNLOADS": "automatic",
            "UV_NO_CACHE": "1",
            "UV_NO_CONFIG": "1",
            "UV_NO_ENV_FILE": "1",
        }
        outcome = self._runner.run(
            uv_path,
            ("python", "install", requested_series, "--no-config"),
            context,
            cwd=context.repo_root,
            cancellation=cancellation,
            action_id=action.action_id,
            on_progress=on_progress,
            extra_environment=install_env,
            timeout=3600,
        )
        failed = _command_failure(action, outcome)
        if failed is not None:
            return failed

        find_env = {
            "UV_PYTHON_INSTALL_DIR": str(python_install_dir),
            "UV_PYTHON_DOWNLOADS": "never",
            "UV_NO_CACHE": "1",
            "UV_NO_CONFIG": "1",
            "UV_NO_ENV_FILE": "1",
        }
        find_outcome = self._runner.run(
            uv_path,
            (
                "python",
                "find",
                "--managed-python",
                "--no-project",
                requested_series,
                "--no-python-downloads",
                "--no-config",
            ),
            context,
            cwd=context.repo_root,
            cancellation=cancellation,
            action_id=action.action_id,
            on_progress=on_progress,
            extra_environment=find_env,
            timeout=30,
        )
        failed = _command_failure(action, find_outcome)
        if (
            failed is not None
            or not find_outcome.stdout_complete
            or find_outcome.stdout_truncated
        ):
            if failed is not None:
                return failed
            return _result(action, False, "installer.output_incomplete")

        lines = [
            line.strip()
            for line in find_outcome.stdout.splitlines()
            if line.strip()
        ]
        if not lines:
            return _result(action, False, "installer.install_path_invalid")
        raw_candidate = lines[-1]
        if any(ord(ch) < 32 or ord(ch) == 127 for ch in raw_candidate):
            return _result(action, False, "installer.install_path_invalid")
        candidate_path = Path(raw_candidate)
        if not candidate_path.is_absolute():
            return _result(action, False, "installer.install_path_invalid")
        try:
            candidate = candidate_path.resolve(strict=True)
            allowed_root = python_install_dir.resolve(strict=True)
            candidate.relative_to(allowed_root)
            info = candidate.lstat()
            if not stat.S_ISREG(info.st_mode) or _is_reparse_point(info):
                return _result(action, False, "installer.install_path_invalid")
        except (OSError, ValueError):
            return _result(action, False, "installer.install_path_invalid")

        check = _inspect_tool("tool.python", "api_python", candidate, context)
        if check.status != Status.PASS:
            return _result(action, False, "installer.post_install_validation_failed")
        return _result(
            action,
            True,
            context_update=ExecutionContextUpdate(
                action.action_id, "api_python", candidate
            ),
        )

    def _install_node(
        self,
        action: InstallAction,
        context: ExecutionContext,
        cancellation: CancellationToken,
        on_progress: ProgressCallback | None,
    ) -> ActionResult:
        if action.description_params.get("required_version") != _node_requirement(
            context.repo_root
        ):
            return _result(
                action, False, "installer.repository_requirement_mismatch"
            )
        preferred = action.description_params.get("preferred_version")
        archive = _select_windows_node_archive(preferred)
        if archive is None:
            return _result(action, False, "installer.node_preference_unsupported")
        curl = _find_windows_curl(context)
        if curl is None:
            return _result(action, False, "installer.executable_unavailable")
        if not _ensure_setup_directories(context.repo_root, ("runtimes",)):
            return _result(action, False, "installer.runtime_path_unsafe")
        runtime = context.repo_root / ".setup" / "runtimes" / "node"
        if not _safe_missing_or_directory(runtime):
            return _result(action, False, "installer.runtime_path_unsafe")
        staging = _create_private_staging(context.repo_root, "node")
        if staging is None:
            return _result(action, False, "installer.runtime_path_unsafe")
        try:
            archive_path = staging.path / archive.archive_name
            download_failure = self._download_verified_archive(
                action,
                curl,
                archive,
                archive_path,
                context,
                cancellation,
                on_progress,
                timeout=3600,
            )
            if download_failure is not None:
                return download_failure
            extracted_root = _extract_verified_node_zip(
                archive_path, staging.path / "extracted", archive
            )
            if extracted_root is None:
                return _result(action, False, "installer.archive_invalid")
            if not _publish_runtime_directory(
                extracted_root, runtime, staging.path / "previous"
            ):
                return _result(action, False, "installer.install_path_invalid")
        finally:
            staging.cleanup()

        candidate = runtime / "node.exe"
        try:
            candidate_target = candidate.resolve(strict=True)
            runtime_target = runtime.resolve(strict=True)
            candidate_target.relative_to(runtime_target)
        except (OSError, ValueError):
            return _result(action, False, "installer.install_path_invalid")
        check = _inspect_tool("tool.node", "node", candidate, context)
        if check.status != Status.PASS:
            diagnostic = _windows_post_install_diagnostic(
                tool="node",
                candidate=candidate,
                check=check,
                required_version=action.description_params.get("required_version"),
                preferred_major=preferred,
            )
            return _result(
                action,
                False,
                "installer.post_install_validation_failed",
                post_install_diagnostic=diagnostic,
            )
        if not _node_preference_matches(check.detected_version, preferred):
            diagnostic = _windows_post_install_diagnostic(
                tool="node",
                candidate=candidate,
                check=check,
                required_version=action.description_params.get("required_version"),
                preferred_major=preferred,
                stage=PostInstallStage.NODE_PREFERENCE,
                failure_reason=ProbeFailureReason.PREFERENCE_MISMATCH,
            )
            return _result(
                action,
                False,
                "installer.post_install_validation_failed",
                post_install_diagnostic=diagnostic,
            )
        return _result(
            action,
            True,
            context_update=ExecutionContextUpdate(action.action_id, "node", candidate),
        )

    def _install_ollama(
        self,
        action: InstallAction,
        context: ExecutionContext,
        cancellation: CancellationToken,
        on_progress: ProgressCallback | None,
    ) -> ActionResult:
        curl = _find_windows_curl(context)
        if curl is None:
            return _result(action, False, "installer.executable_unavailable")
        if not _ensure_setup_directories(context.repo_root, ("runtimes",)):
            return _result(action, False, "installer.runtime_path_unsafe")
        runtime = context.repo_root / ".setup" / "runtimes" / "ollama"
        if not _safe_missing_or_directory(runtime):
            return _result(action, False, "installer.runtime_path_unsafe")
        staging = _create_private_staging(context.repo_root, "ollama")
        if staging is None:
            return _result(action, False, "installer.runtime_path_unsafe")
        try:
            archive_path = staging.path / WINDOWS_OLLAMA_ARCHIVE.archive_name
            download_failure = self._download_verified_archive(
                action,
                curl,
                WINDOWS_OLLAMA_ARCHIVE,
                archive_path,
                context,
                cancellation,
                on_progress,
                timeout=7200,
            )
            if download_failure is not None:
                return download_failure
            extracted_dir = _extract_verified_ollama_zip(
                archive_path, staging.path / "extracted", WINDOWS_OLLAMA_ARCHIVE
            )
            if extracted_dir is None:
                return _result(action, False, "installer.archive_invalid")
            if not _publish_runtime_directory(
                extracted_dir, runtime, staging.path / "previous"
            ):
                return _result(action, False, "installer.install_path_invalid")
        finally:
            staging.cleanup()

        candidate = runtime / "ollama.exe"
        try:
            candidate_target = candidate.resolve(strict=True)
            runtime_target = runtime.resolve(strict=True)
            candidate_target.relative_to(runtime_target)
        except (OSError, ValueError):
            return _result(action, False, "installer.install_path_invalid")
        check = _inspect_tool("ollama.installed", "ollama", candidate, context)
        if check.status != Status.PASS:
            diagnostic = _windows_post_install_diagnostic(
                tool="ollama",
                candidate=candidate,
                check=check,
                required_version=None,
                preferred_major=None,
            )
            return _result(
                action,
                False,
                "installer.post_install_validation_failed",
                post_install_diagnostic=diagnostic,
            )
        return _result(
            action,
            True,
            context_update=ExecutionContextUpdate(
                action.action_id, "ollama", candidate
            ),
        )

    def _download_verified_archive(
        self,
        action: InstallAction,
        curl: Path,
        archive: PinnedWindowsArchive,
        destination: Path,
        context: ExecutionContext,
        cancellation: CancellationToken,
        on_progress: ProgressCallback | None,
        *,
        timeout: float,
    ) -> ActionResult | None:
        # -q must be the first curl option so no user curlrc alters TLS/proxy/redirect.
        outcome = self._runner.run(
            curl,
            (
                "-q",
                "--fail",
                "--location",
                "--proto",
                "=https",
                "--proto-redir",
                "=https",
                "--tlsv1.2",
                "--connect-timeout",
                "15",
                "--max-time",
                str(int(timeout)),
                "--speed-limit",
                "1024",
                "--speed-time",
                "60",
                "--max-filesize",
                str(archive.max_bytes),
                "--output",
                str(destination),
                archive.url,
            ),
            context,
            cwd=context.repo_root,
            cancellation=cancellation,
            action_id=action.action_id,
            on_progress=on_progress,
            timeout=timeout,
        )
        if outcome.error_code is None and outcome.returncode == 28:
            return _result(action, False, "installer.download_timeout")
        failed = _command_failure(action, outcome)
        if failed is not None:
            if failed.error_code == "installer.command_failed":
                return _result(action, False, "installer.download_failed")
            return failed
        actual_sha = _sha256_regular_file(destination, max_bytes=archive.max_bytes)
        if actual_sha is None:
            return _result(action, False, "installer.download_failed")
        if actual_sha != archive.sha256:
            return _result(action, False, "installer.checksum_mismatch")
        return None

    def _spawn_ollama_process(
        self,
        command: list[str],
        *,
        cwd: Path,
        env: dict[str, str],
    ) -> tuple[object, object]:
        creationflags = getattr(
            subprocess, "CREATE_NEW_PROCESS_GROUP", 0
        ) | getattr(subprocess, "CREATE_NO_WINDOW", 0)
        process = self._process_factory(
            command,
            cwd=cwd,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            shell=False,
            creationflags=creationflags,
        )
        job_handle = None
        if os.name == "nt":
            from setup_cli.installation.command import create_windows_job_for_process

            job_handle = create_windows_job_for_process(process)
        return process, job_handle

    def _process_owns_endpoint(
        self, process, endpoint: str, context: ExecutionContext
    ) -> bool:
        """Confirm the owned PID has a TCP LISTEN socket on the exact loopback port.

        Uses Win32 ``GetExtendedTcpTable`` (``TCP_TABLE_OWNER_PID_LISTENER``) for
        IPv4 and IPv6. Wildcard listeners (``0.0.0.0`` or ``::``) are never accepted.
        """
        normalized = _validated_endpoint(endpoint)
        if normalized is None:
            return False
        parsed = urlsplit(normalized)
        if not parsed.hostname or parsed.port is None:
            return False
        try:
            expected_ip = ipaddress.ip_address(parsed.hostname)
        except ValueError:
            return False
        pid = getattr(process, "pid", None)
        if not isinstance(pid, int) or pid <= 0:
            return False
        return _windows_pid_listens_on(
            self._tcp_table_reader, pid, expected_ip, parsed.port
        )


def _windows_pid_listens_on(
    reader: TcpTableReader,
    pid: int,
    expected_ip: ipaddress.IPv4Address | ipaddress.IPv6Address,
    expected_port: int,
) -> bool:
    if isinstance(expected_ip, ipaddress.IPv4Address):
        rows = reader(False)
        if rows is not None:
            for address, port, owner_pid in rows:
                if (
                    owner_pid == pid
                    and not address.is_unspecified
                    and address == expected_ip
                    and port == expected_port
                ):
                    return True
        mapped = ipaddress.IPv6Address(f"::ffff:{expected_ip}")
        rows6 = reader(True)
        if rows6 is not None:
            for address, port, owner_pid in rows6:
                if (
                    owner_pid == pid
                    and not address.is_unspecified
                    and address == mapped
                    and port == expected_port
                ):
                    return True
        return False
    rows6 = reader(True)
    if rows6 is None:
        return False
    for address, port, owner_pid in rows6:
        if (
            owner_pid == pid
            and not address.is_unspecified
            and address == expected_ip
            and port == expected_port
        ):
            return True
    return False


def _parse_windows_tcp_table(
    raw: bytes, *, ipv6: bool
) -> tuple[TcpListenerRow, ...] | None:
    """Parse a raw ``MIB_TCPTABLE_OWNER_PID`` or ``MIB_TCP6TABLE_OWNER_PID`` buffer."""
    if len(raw) < 4:
        return None
    (count,) = struct.unpack_from("<I", raw, 0)
    row_size = 56 if ipv6 else 24
    if len(raw) < 4 + count * row_size:
        return None
    rows: list[TcpListenerRow] = []
    offset = 4
    for _ in range(count):
        if not ipv6:
            state, local_addr, local_port, _raddr, _rport, owning_pid = (
                struct.unpack_from("<IIIIII", raw, offset)
            )
            offset += row_size
            if state != _MIB_TCP_STATE_LISTEN:
                continue
            port = socket.ntohs(local_port & 0xFFFF)
            if not 1 <= port <= 65535:
                continue
            packed = struct.pack("<I", local_addr)
            address = ipaddress.IPv4Address(packed)
            rows.append((address, port, owning_pid))
        else:
            local_bytes = raw[offset : offset + 16]
            _local_scope, local_port = struct.unpack_from("<II", raw, offset + 16)
            state, owning_pid = struct.unpack_from("<II", raw, offset + 48)
            offset += row_size
            if state != _MIB_TCP_STATE_LISTEN:
                continue
            port = socket.ntohs(local_port & 0xFFFF)
            if not 1 <= port <= 65535:
                continue
            address = ipaddress.IPv6Address(local_bytes)
            rows.append((address, port, owning_pid))
    return tuple(rows)


def _read_windows_tcp_listeners(ipv6: bool) -> tuple[TcpListenerRow, ...] | None:
    if os.name != "nt":
        return None
    try:
        iphlpapi = ctypes.WinDLL("iphlpapi", use_last_error=True)
        iphlpapi.GetExtendedTcpTable.argtypes = [
            ctypes.c_void_p,
            ctypes.POINTER(ctypes.c_uint32),
            ctypes.c_int,
            ctypes.c_uint32,
            ctypes.c_int,
            ctypes.c_uint32,
        ]
        iphlpapi.GetExtendedTcpTable.restype = ctypes.c_uint32
        family = _AF_INET6 if ipv6 else _AF_INET
        size = ctypes.c_uint32(0)
        rc = iphlpapi.GetExtendedTcpTable(
            None, ctypes.byref(size), 0, family, _TCP_TABLE_OWNER_PID_LISTENER, 0
        )
        if rc not in (0, _ERROR_INSUFFICIENT_BUFFER) or size.value < 4:
            return None
        for _ in range(3):
            buffer = ctypes.create_string_buffer(size.value)
            rc = iphlpapi.GetExtendedTcpTable(
                buffer,
                ctypes.byref(size),
                0,
                family,
                _TCP_TABLE_OWNER_PID_LISTENER,
                0,
            )
            if rc == 0:
                return _parse_windows_tcp_table(buffer.raw[: size.value], ipv6=ipv6)
            if rc != _ERROR_INSUFFICIENT_BUFFER:
                return None
        return None
    except (AttributeError, OSError, ValueError):
        return None


def _resolve_windows_pnpm_cmd_js(executable: Path) -> Path | None:
    """Resolve a standard npm/corepack ``pnpm.cmd`` wrapper to its sibling JS file."""
    if executable.suffix.casefold() not in {".cmd", ".bat"}:
        return None
    parent = executable.parent
    candidates = (
        parent / "node_modules" / "pnpm" / "bin" / "pnpm.cjs",
        parent / "node_modules" / "corepack" / "dist" / "pnpm.js",
    )
    try:
        resolved_parent = parent.resolve(strict=True)
    except OSError:
        return None
    for candidate in candidates:
        try:
            info = candidate.lstat()
            if not stat.S_ISREG(info.st_mode) or _is_reparse_point(info):
                continue
            target = candidate.resolve(strict=True)
            target.relative_to(resolved_parent)
            if is_pnpm_javascript_entrypoint(candidate):
                return Path(os.path.abspath(os.fspath(candidate)))
        except (OSError, ValueError):
            continue
    return None


def _safe_windows_api_sync_target(root: Path, venv: Path) -> bool:
    """Require the API project and any existing venv to be safe Windows in-repo paths.

    Rejects symlinks, NTFS junctions/reparse points, and mixed POSIX+Windows
    virtual environments (e.g. a leftover ``bin`` directory alongside ``Scripts``).
    """
    expected = root / "apps" / "api" / ".venv"
    if venv != expected:
        return False
    for directory in (root / "apps", root / "apps" / "api"):
        try:
            info = directory.lstat()
            if not stat.S_ISDIR(info.st_mode) or _is_reparse_point(info):
                return False
        except OSError:
            return False
    try:
        info = venv.lstat()
    except FileNotFoundError:
        return True
    except OSError:
        return False
    if not stat.S_ISDIR(info.st_mode) or _is_reparse_point(info):
        return False
    # Reject leftover POSIX venv layout mixed into a Windows venv.
    posix_bin = venv / "bin"
    if posix_bin.exists() or posix_bin.is_symlink():
        return False
    config = venv / "pyvenv.cfg"
    try:
        cfg_info = config.lstat()
        if not stat.S_ISREG(cfg_info.st_mode) or _is_reparse_point(cfg_info):
            return False
    except OSError:
        return False
    for directory in (
        venv / "Scripts",
        venv / "Lib",
        venv / "Lib" / "site-packages",
    ):
        try:
            dir_info = directory.lstat()
            if not stat.S_ISDIR(dir_info.st_mode) or _is_reparse_point(dir_info):
                return False
        except OSError:
            return False
    expected_python = venv / "Scripts" / "python.exe"
    try:
        py_info = expected_python.lstat()
        if not stat.S_ISREG(py_info.st_mode) or _is_reparse_point(py_info):
            return False
    except OSError:
        return False
    python = _api_venv_python(root, None, venv)
    return python == expected_python


def _select_windows_node_archive(
    preferred_version: str | None,
) -> PinnedWindowsArchive | None:
    if preferred_version is None:
        return WINDOWS_NODE_ARCHIVES[DEFAULT_WINDOWS_NODE_MAJOR]
    if not re.fullmatch(r"[1-9]\d*", preferred_version):
        return None
    return WINDOWS_NODE_ARCHIVES.get(preferred_version)


def _find_windows_curl(context: ExecutionContext) -> Path | None:
    env = context.subprocess_environment()
    system_root = next(
        (v for k, v in env.items() if k.lower() == "systemroot"), ""
    )
    if system_root:
        fixed = Path(system_root) / "System32" / "curl.exe"
        if fixed.is_file():
            return Path(os.path.abspath(os.fspath(fixed)))
    return _find_executable("curl.exe", context) or _find_executable("curl", context)


def _find_windows_user_ollama(context: ExecutionContext) -> Path | None:
    """Locate a user-level Ollama Desktop CLI install when PATH has not updated."""
    env = context.subprocess_environment()
    local_app_data = next(
        (v for k, v in env.items() if k.lower() == "localappdata"), ""
    )
    if not local_app_data:
        return None
    candidate = Path(local_app_data) / "Programs" / "Ollama" / "ollama.exe"
    try:
        info = candidate.lstat()
        if stat.S_ISREG(info.st_mode) and not _is_reparse_point(info):
            return Path(os.path.abspath(os.fspath(candidate)))
    except OSError:
        return None
    return None


def _ensure_setup_directories(root: Path, subdirs: tuple[str, ...]) -> bool:
    current = root / ".setup"
    paths = [current]
    for name in subdirs:
        current = current / name
        paths.append(current)
    for path in paths:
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
        if not stat.S_ISDIR(info.st_mode) or _is_reparse_point(info):
            return False
    return True


def _safe_missing_or_directory(path: Path) -> bool:
    try:
        info = path.lstat()
    except FileNotFoundError:
        return True
    except OSError:
        return False
    return stat.S_ISDIR(info.st_mode) and not _is_reparse_point(info)


@dataclass
class _OwnedStagingDir:
    parent: Path
    path: Path
    identity: tuple[int, int]
    cleaned: bool = False

    def cleanup(self) -> bool:
        if self.cleaned:
            return True
        try:
            parent_resolved = self.parent.resolve(strict=True)
            info = self.path.lstat()
            if (
                (info.st_dev, info.st_ino) != self.identity
                or not stat.S_ISDIR(info.st_mode)
                or _is_reparse_point(info)
                or self.path.resolve(strict=True).parent != parent_resolved
            ):
                return False
            shutil.rmtree(self.path)
            self.cleaned = True
            return True
        except OSError:
            return False


def _create_private_staging(root: Path, label: str) -> _OwnedStagingDir | None:
    setup_dir = root / ".setup"
    if not _ensure_setup_directories(root, ()):
        return None
    try:
        staging = Path(
            tempfile.mkdtemp(prefix=f".install-{label}-", dir=setup_dir)
        )
        info = staging.lstat()
        if not stat.S_ISDIR(info.st_mode) or _is_reparse_point(info):
            return None
        return _OwnedStagingDir(setup_dir, staging, (info.st_dev, info.st_ino))
    except OSError:
        return None


def _sha256_regular_file(path: Path, *, max_bytes: int) -> str | None:
    try:
        info = path.lstat()
        if (
            not stat.S_ISREG(info.st_mode)
            or _is_reparse_point(info)
            or info.st_nlink != 1
        ):
            return None
        if info.st_size <= 0 or info.st_size > max_bytes:
            return None
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
        fd = os.open(path, flags)
        try:
            opened = os.fstat(fd)
            if (
                not stat.S_ISREG(opened.st_mode)
                or opened.st_nlink != 1
                or (opened.st_dev, opened.st_ino) != (info.st_dev, info.st_ino)
            ):
                return None
            digest = hashlib.sha256()
            total = 0
            while chunk := os.read(fd, 64 * 1024):
                total += len(chunk)
                if total > max_bytes:
                    return None
                digest.update(chunk)
            return digest.hexdigest()
        finally:
            os.close(fd)
    except OSError:
        return None


def _safe_zip_member_path(name: str) -> str | None:
    if not name or "\x00" in name:
        return None
    unified = name.replace("\\", "/")
    if unified.startswith("/"):
        return None
    normalized = posixpath.normpath(unified)
    if normalized in {"", ".", ".."} or normalized.startswith("../"):
        return None
    parts = normalized.split("/")
    if not parts or ":" in parts[0]:
        return None
    for part in parts:
        if part in {"", ".", ".."} or ":" in part:
            return None
        stem = part.split(".", 1)[0].rstrip(" ").casefold()
        if stem in _WINDOWS_RESERVED_NAMES:
            return None
    return normalized


def _zip_info_is_symlink(info: zipfile.ZipInfo) -> bool:
    mode = info.external_attr >> 16
    return stat.S_ISLNK(mode)


def _extract_verified_uv_zip(
    archive_path: Path, target_dir: Path, archive: PinnedWindowsArchive
) -> Path | None:
    allowed_files = {"uv.exe", "uvx.exe", "uvw.exe"}
    try:
        target_dir.mkdir(mode=0o700)
        with zipfile.ZipFile(archive_path, mode="r") as zf:
            members = zf.infolist()
            uv_member: zipfile.ZipInfo | None = None
            seen: set[str] = set()
            total_uncompressed = 0
            for member in members:
                if member.is_dir():
                    return None
                if _zip_info_is_symlink(member):
                    return None
                normalized = _safe_zip_member_path(member.filename)
                if normalized is None or normalized in seen:
                    return None
                seen.add(normalized)
                if normalized not in allowed_files:
                    return None
                total_uncompressed += max(0, member.file_size)
                if total_uncompressed > archive.max_uncompressed_bytes:
                    return None
                if normalized == "uv.exe":
                    uv_member = member
            if uv_member is None:
                return None
            destination = target_dir / "uv.exe"
            written = _write_zip_member_bounded(
                zf, uv_member, destination, remaining_bytes=archive.max_uncompressed_bytes
            )
            if written is None or written <= 0:
                return None
            return destination
    except (OSError, zipfile.BadZipFile, zipfile.LargeZipFile):
        return None


def _extract_verified_node_zip(
    archive_path: Path, target_dir: Path, archive: PinnedWindowsArchive
) -> Path | None:
    prefix = archive.top_level_dir
    if not prefix:
        return None
    try:
        target_dir.mkdir(mode=0o700)
        resolved_target = target_dir.resolve(strict=True)
        with zipfile.ZipFile(archive_path, mode="r") as zf:
            members = zf.infolist()
            if not members:
                return None
            remaining = archive.max_uncompressed_bytes
            seen: set[str] = set()
            for member in members:
                if _zip_info_is_symlink(member):
                    return None
                normalized = _safe_zip_member_path(member.filename)
                if normalized is None:
                    return None
                if normalized != prefix and not normalized.startswith(prefix + "/"):
                    return None
                if not member.is_dir():
                    if normalized in seen:
                        return None
                    seen.add(normalized)
                dest = resolved_target / Path(*normalized.split("/"))
                dest_resolved = Path(os.path.abspath(os.fspath(dest)))
                try:
                    dest_resolved.relative_to(resolved_target)
                except ValueError:
                    return None
                if member.is_dir():
                    dest.mkdir(parents=True, exist_ok=True)
                else:
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    written = _write_zip_member_bounded(
                        zf, member, dest, remaining_bytes=remaining
                    )
                    if written is None:
                        return None
                    remaining -= written
        extracted_root = resolved_target / prefix
        if not extracted_root.is_dir() or _is_reparse_point(extracted_root.lstat()):
            return None
        node_bin = extracted_root / "node.exe"
        npm_cli = extracted_root / "node_modules" / "npm" / "bin" / "npm-cli.js"
        if not node_bin.is_file() or not npm_cli.is_file():
            return None
        return target_dir / prefix
    except (OSError, zipfile.BadZipFile, zipfile.LargeZipFile):
        return None


def _extract_verified_ollama_zip(
    archive_path: Path, target_dir: Path, archive: PinnedWindowsArchive
) -> Path | None:
    try:
        target_dir.mkdir(mode=0o700)
        resolved_target = target_dir.resolve(strict=True)
        with zipfile.ZipFile(archive_path, mode="r") as zf:
            members = zf.infolist()
            if not members:
                return None
            remaining = archive.max_uncompressed_bytes
            seen: set[str] = set()
            has_ollama_exe = False
            for member in members:
                if _zip_info_is_symlink(member):
                    return None
                normalized = _safe_zip_member_path(member.filename)
                if normalized is None:
                    if member.filename.rstrip("/\\") in {".", ""}:
                        continue
                    return None
                if not member.is_dir():
                    if normalized in seen:
                        return None
                    seen.add(normalized)
                    if normalized.casefold() == "ollama.exe":
                        has_ollama_exe = True
                dest = resolved_target / Path(*normalized.split("/"))
                dest_resolved = Path(os.path.abspath(os.fspath(dest)))
                try:
                    dest_resolved.relative_to(resolved_target)
                except ValueError:
                    return None
                if member.is_dir():
                    dest.mkdir(parents=True, exist_ok=True)
                else:
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    written = _write_zip_member_bounded(
                        zf, member, dest, remaining_bytes=remaining
                    )
                    if written is None:
                        return None
                    remaining -= written
        if not has_ollama_exe:
            return None
        ollama_bin = resolved_target / "ollama.exe"
        if not ollama_bin.is_file() or _is_reparse_point(ollama_bin.lstat()):
            return None
        return target_dir
    except (OSError, zipfile.BadZipFile, zipfile.LargeZipFile):
        return None


def _write_zip_member_bounded(
    zf: zipfile.ZipFile,
    member: zipfile.ZipInfo,
    destination: Path,
    *,
    remaining_bytes: int,
) -> int | None:
    flags = (
        os.O_WRONLY
        | os.O_CREAT
        | os.O_EXCL
        | getattr(os, "O_NOFOLLOW", 0)
        | getattr(os, "O_BINARY", 0)
    )
    fd = os.open(destination, flags, 0o700)
    total = 0
    try:
        with os.fdopen(fd, "wb") as out:
            fd = -1
            with zf.open(member, "r") as src:
                while chunk := src.read(64 * 1024):
                    total += len(chunk)
                    if total > remaining_bytes:
                        return None
                    out.write(chunk)
        return total
    finally:
        if fd >= 0:
            os.close(fd)


def _publish_uv_binary(runtime: Path, staged_uv: Path) -> Path | None:
    try:
        runtime.mkdir(mode=0o700, exist_ok=True)
        info = runtime.lstat()
        if not stat.S_ISDIR(info.st_mode) or _is_reparse_point(info):
            return None
        target = runtime / "uv.exe"
        if target.exists() or target.is_symlink():
            target_info = target.lstat()
            if _is_reparse_point(target_info):
                return None
        os.replace(staged_uv, target)
        return target
    except OSError:
        return None


def _publish_runtime_directory(
    staged_root: Path, runtime: Path, backup_slot: Path
) -> bool:
    try:
        if runtime.exists() or runtime.is_symlink():
            info = runtime.lstat()
            if not stat.S_ISDIR(info.st_mode) or _is_reparse_point(info):
                return False
            os.replace(runtime, backup_slot)
        os.replace(staged_root, runtime)
        return True
    except OSError:
        if backup_slot.exists() and not runtime.exists():
            try:
                os.replace(backup_slot, runtime)
            except OSError:
                pass
        return False


def _windows_post_install_diagnostic(
    *,
    tool: str,
    candidate: Path,
    check: CheckResult,
    required_version: str | None,
    preferred_major: str | None,
    stage: PostInstallStage = PostInstallStage.PROBE,
    failure_reason: ProbeFailureReason | None = None,
) -> PostInstallDiagnostic | None:
    try:
        diagnostic = _post_install_diagnostic(
            tool=tool,
            candidate=candidate,
            check=check,
            required_version=required_version,
            preferred_major=preferred_major,
            stage=stage,
            failure_reason=failure_reason,
        )
        if diagnostic is None:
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
            executable_path_class=ExecutablePathClass.OTHER,
        )
    except Exception:  # noqa: BLE001 - optional diagnostics cannot mask failure
        return None


__all__ = [
    "DEFAULT_WINDOWS_NODE_MAJOR",
    "PinnedWindowsArchive",
    "WINDOWS_NODE_ARCHIVES",
    "WINDOWS_OLLAMA_ARCHIVE",
    "WINDOWS_UV_ARCHIVE",
    "WindowsInstallerAdapter",
]
