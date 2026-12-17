"""Native Debian/Ubuntu LTS x86_64 installation actions with explicit, testable handlers."""

from __future__ import annotations

import hashlib
import ipaddress
import os
import posixpath
import re
import shutil
import socket
import stat
import struct
import tarfile
import tempfile
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from setup_cli.core.models import CheckResult, ProbeFailureReason, Status
from setup_cli.deployments.local import _api_venv_python, _find_python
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
)
from setup_cli.installation.executor import ExecutionAuthorization
from setup_cli.installation.macos import (
    CommandRunner,
    MacOSInstallerAdapter,
    _command_failure,
    _find_executable,
    _inspect_tool,
    _node_preference_matches,
    _node_requirement,
    _path_is_within,
    _post_install_diagnostic,
    _python_install_requirement,
    _result,
    _validated_endpoint,
    tool_alias,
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
from setup_cli.platforms.linux import (
    LinuxPlatformAdapter,
    is_supported_linux_platform,
)


@dataclass(frozen=True)
class PinnedLinuxArchive:
    version: str
    url: str
    archive_name: str
    sha256: str
    max_bytes: int
    top_level_dir: str | None = None


LINUX_UV_ARCHIVE = PinnedLinuxArchive(
    version="0.13.13",
    url="https://github.com/astral-sh/uv/releases/download/0.13.13/uv-x86_64-unknown-linux-gnu.tar.gz",
    archive_name="uv-x86_64-unknown-linux-gnu.tar.gz",
    sha256="f5721ccf97321af0b405ca7d615a830a332848e3dfb293bcd93e95c829ab37a9",
    max_bytes=104_857_600,
    top_level_dir="uv-x86_64-unknown-linux-gnu",
)

LINUX_NODE_ARCHIVES: Mapping[str, PinnedLinuxArchive] = {
    "22": PinnedLinuxArchive(
        version="22.24.0",
        url="https://nodejs.org/dist/v22.24.0/node-v22.24.0-linux-x64.tar.gz",
        archive_name="node-v22.24.0-linux-x64.tar.gz",
        sha256="041b90ba23e6cdf953295aa9eb437e4eba1e161eb492d52b63c1860ae428a463",
        max_bytes=157_286_400,
        top_level_dir="node-v22.24.0-linux-x64",
    ),
    "20": PinnedLinuxArchive(
        version="20.20.2",
        url="https://nodejs.org/dist/v20.20.2/node-v20.20.2-linux-x64.tar.gz",
        archive_name="node-v20.20.2-linux-x64.tar.gz",
        sha256="19e56f0825510207dd904f087fe52faa0a4eb6b2aab5f0ea7a33830d04888b8b",
        max_bytes=157_286_400,
        top_level_dir="node-v20.20.2-linux-x64",
    ),
}
DEFAULT_LINUX_NODE_MAJOR = "22"

LINUX_OLLAMA_ARCHIVE = PinnedLinuxArchive(
    version="0.40.22",
    url="https://github.com/ollama/ollama/releases/download/v0.40.22/ollama-linux-amd64.tar.zst",
    archive_name="ollama-linux-amd64.tar.zst",
    sha256="6145ff43ff5238ad5ff4ddec271f45ab87e6f068dd6be8c288b95417e78c4bc2",
    max_bytes=4_294_967_296,
    top_level_dir=None,
)


class LinuxInstallerAdapter(MacOSInstallerAdapter):
    """Local installer for native Debian 12/13 and Ubuntu 22.04/24.04 LTS (x86_64).

    All Linux tool installations stay user-owned and repository-local inside
    ``.setup/``. This adapter never invokes ``sudo``, never modifies system
    packages or system Python (respecting PEP 668), never installs Homebrew,
    and never modifies shell profiles or system services.
    """

    name = "linux-x86_64"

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
        proc_root: Path | None = None,
        platform_adapter: LinuxPlatformAdapter | None = None,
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
        self._proc_root = proc_root or Path("/proc")
        self._platform_adapter = platform_adapter or LinuxPlatformAdapter()

    def supports(self, platform_info: dict[str, str | bool]) -> bool:
        if not is_supported_linux_platform(platform_info):
            return False
        live_info, _ = self._platform_adapter.identify()
        return is_supported_linux_platform(live_info)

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
        if not is_supported_linux_platform(observed_platform):
            return False
        live_info, _ = self._platform_adapter.identify()
        return is_supported_linux_platform(live_info)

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
            discovered = _find_python(context.subprocess_environment())
            return Path(discovered) if discovered else None
        if value is not None:
            return value
        if tool == "pnpm":
            local = discover_repository_pnpm(context.repo_root)
            if local is not None:
                return local
        elif tool == "node":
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
        return _find_executable(tool_alias(tool), context)

    def _check_api_sync_target(self, root: Path, venv: Path) -> bool:
        return _safe_linux_api_sync_target(root, venv)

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
        curl = _find_system_binary("curl", context)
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
            archive_path = staging.path / LINUX_UV_ARCHIVE.archive_name
            download_failure = self._download_verified_archive(
                action,
                curl,
                LINUX_UV_ARCHIVE,
                archive_path,
                context,
                cancellation,
                on_progress,
                timeout=1800,
            )
            if download_failure is not None:
                return download_failure
            extracted_uv = _extract_verified_uv_archive(
                archive_path, staging.path / "extracted", LINUX_UV_ARCHIVE
            )
            if extracted_uv is None:
                return _result(action, False, "installer.archive_invalid")
            extracted_uv.chmod(0o755)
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
        is_abs = (
            raw_candidate.startswith("/")
            if os.name == "posix"
            else Path(raw_candidate).is_absolute()
        )
        if not is_abs or any(
            ord(ch) < 32 or ord(ch) == 127 for ch in raw_candidate
        ):
            return _result(action, False, "installer.install_path_invalid")
        try:
            candidate = Path(raw_candidate).resolve(strict=True)
            allowed_root = python_install_dir.resolve(strict=True)
            candidate.relative_to(allowed_root)
            info = candidate.stat()
            if not stat.S_ISREG(info.st_mode) or not os.access(candidate, os.X_OK):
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
        archive = _select_linux_node_archive(preferred)
        if archive is None:
            return _result(action, False, "installer.node_preference_unsupported")
        curl = _find_system_binary("curl", context)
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
            extracted_root = _extract_verified_node_archive(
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

        candidate = runtime / "bin" / "node"
        try:
            candidate_target = candidate.resolve(strict=True)
            runtime_target = runtime.resolve(strict=True)
            candidate_target.relative_to(runtime_target)
        except (OSError, ValueError):
            return _result(action, False, "installer.install_path_invalid")
        check = _inspect_tool("tool.node", "node", candidate, context)
        if check.status != Status.PASS:
            diagnostic = _linux_post_install_diagnostic(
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
            diagnostic = _linux_post_install_diagnostic(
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
        curl = _find_system_binary("curl", context)
        if curl is None:
            return _result(action, False, "installer.executable_unavailable")
        tar_bin = _find_system_binary("tar", context)
        zstd_bin = _find_system_binary("zstd", context)
        has_stdlib_zstd = _stdlib_zstd_available()
        if not ((tar_bin is not None and zstd_bin is not None) or has_stdlib_zstd):
            return _result(
                action, False, "installer.archive_extractor_unavailable"
            )
        if not _ensure_setup_directories(context.repo_root, ("runtimes",)):
            return _result(action, False, "installer.runtime_path_unsafe")
        runtime = context.repo_root / ".setup" / "runtimes" / "ollama"
        if not _safe_missing_or_directory(runtime):
            return _result(action, False, "installer.runtime_path_unsafe")
        staging = _create_private_staging(context.repo_root, "ollama")
        if staging is None:
            return _result(action, False, "installer.runtime_path_unsafe")
        try:
            archive_path = staging.path / LINUX_OLLAMA_ARCHIVE.archive_name
            download_failure = self._download_verified_archive(
                action,
                curl,
                LINUX_OLLAMA_ARCHIVE,
                archive_path,
                context,
                cancellation,
                on_progress,
                timeout=7200,
            )
            if download_failure is not None:
                return download_failure

            extracted_dir = staging.path / "extracted"
            extracted_dir.mkdir(mode=0o700)
            if tar_bin is not None and zstd_bin is not None:
                extract_failure = self._extract_verified_ollama_via_tar(
                    action,
                    tar_bin,
                    archive_path,
                    extracted_dir,
                    context,
                    cancellation,
                    on_progress,
                )
                if extract_failure is not None:
                    return extract_failure
            else:
                if not _extract_verified_ollama_via_stdlib(
                    archive_path, extracted_dir
                ):
                    return _result(action, False, "installer.archive_invalid")

            staged_bin = extracted_dir / "bin" / "ollama"
            try:
                bin_info = staged_bin.lstat()
                if not stat.S_ISREG(bin_info.st_mode) or bin_info.st_nlink != 1:
                    return _result(action, False, "installer.archive_invalid")
                staged_bin.chmod(0o755)
            except OSError:
                return _result(action, False, "installer.archive_invalid")
            if not _publish_runtime_directory(
                extracted_dir, runtime, staging.path / "previous"
            ):
                return _result(action, False, "installer.install_path_invalid")
        finally:
            staging.cleanup()

        candidate = runtime / "bin" / "ollama"
        try:
            candidate_target = candidate.resolve(strict=True)
            runtime_target = runtime.resolve(strict=True)
            candidate_target.relative_to(runtime_target)
        except (OSError, ValueError):
            return _result(action, False, "installer.install_path_invalid")
        check = _inspect_tool("ollama.installed", "ollama", candidate, context)
        if check.status != Status.PASS:
            diagnostic = _linux_post_install_diagnostic(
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
        archive: PinnedLinuxArchive,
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

    def _extract_verified_ollama_via_tar(
        self,
        action: InstallAction,
        tar_bin: Path,
        archive_path: Path,
        extracted_dir: Path,
        context: ExecutionContext,
        cancellation: CancellationToken,
        on_progress: ProgressCallback | None,
    ) -> ActionResult | None:
        listing = self._runner.run(
            tar_bin,
            ("--zstd", "-tvf", str(archive_path)),
            context,
            cwd=context.repo_root,
            cancellation=cancellation,
            action_id=action.action_id,
            on_progress=on_progress,
            timeout=300,
        )
        failed = _command_failure(action, listing)
        if failed is not None:
            return failed
        if not listing.stdout_complete or listing.stdout_truncated:
            return _result(action, False, "installer.archive_invalid")
        if not _validate_ollama_tar_listing(listing.stdout):
            return _result(action, False, "installer.archive_invalid")
        extract = self._runner.run(
            tar_bin,
            (
                "--zstd",
                "-xf",
                str(archive_path),
                "-C",
                str(extracted_dir),
                "--no-same-owner",
            ),
            context,
            cwd=context.repo_root,
            cancellation=cancellation,
            action_id=action.action_id,
            on_progress=on_progress,
            timeout=1800,
        )
        failed = _command_failure(action, extract)
        if failed is not None:
            return failed
        if not _verify_extracted_tree_confined(extracted_dir):
            return _result(action, False, "installer.archive_invalid")
        return None

    def _process_owns_endpoint(
        self, process, endpoint: str, context: ExecutionContext
    ) -> bool:
        """Confirm the owned PID has a LISTEN socket on the exact loopback port via /proc.

        Reads ``/proc/<pid>/fd`` socket inodes and matches them against
        ``/proc/net/tcp`` and ``/proc/net/tcp6`` LISTEN entries. Wildcard
        listeners (``0.0.0.0`` or ``::``) are never accepted.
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
        return _proc_pid_listens_on(
            self._proc_root, pid, expected_ip, parsed.port
        )


def _proc_pid_listens_on(
    proc_root: Path,
    pid: int,
    expected_ip: ipaddress.IPv4Address | ipaddress.IPv6Address,
    expected_port: int,
) -> bool:
    """Return True only when ``pid`` owns a TCP LISTEN socket on the exact IP:port."""
    fd_dir = proc_root / str(pid) / "fd"
    socket_inodes: set[str] = set()
    try:
        for entry in os.listdir(fd_dir):
            try:
                target = os.readlink(fd_dir / entry)
            except OSError:
                continue
            if target.startswith("socket:[") and target.endswith("]"):
                inode = target[8:-1]
                if inode.isdigit():
                    socket_inodes.add(inode)
    except OSError:
        return False
    if not socket_inodes:
        return False

    if isinstance(expected_ip, ipaddress.IPv4Address):
        if _proc_net_table_matches(
            proc_root / "net" / "tcp",
            socket_inodes,
            expected_ip,
            expected_port,
            ipv6=False,
        ):
            return True
        mapped = ipaddress.IPv6Address(f"::ffff:{expected_ip}")
        return _proc_net_table_matches(
            proc_root / "net" / "tcp6",
            socket_inodes,
            mapped,
            expected_port,
            ipv6=True,
        )
    return _proc_net_table_matches(
        proc_root / "net" / "tcp6",
        socket_inodes,
        expected_ip,
        expected_port,
        ipv6=True,
    )


def _proc_net_table_matches(
    table_path: Path,
    socket_inodes: set[str],
    expected_ip: ipaddress.IPv4Address | ipaddress.IPv6Address,
    expected_port: int,
    *,
    ipv6: bool,
) -> bool:
    try:
        lines = table_path.read_text(encoding="ascii", errors="ignore").splitlines()
    except OSError:
        return False
    for line in lines[1:]:
        parts = line.split()
        if len(parts) < 10:
            continue
        if parts[3].upper() != "0A":  # TCP_LISTEN
            continue
        inode = parts[9]
        if inode not in socket_inodes:
            continue
        parsed = _parse_proc_net_address(parts[1], ipv6=ipv6)
        if parsed is None:
            continue
        address, port = parsed
        if address.is_unspecified:
            continue
        if address == expected_ip and port == expected_port:
            return True
    return False


def _parse_proc_net_address(
    value: str, *, ipv6: bool
) -> tuple[ipaddress.IPv4Address | ipaddress.IPv6Address, int] | None:
    try:
        hex_ip, hex_port = value.split(":", 1)
        port = int(hex_port, 16)
        if not 1 <= port <= 65535:
            return None
        if not ipv6:
            if len(hex_ip) != 8:
                return None
            packed = struct.pack("=I", int(hex_ip, 16))
            return ipaddress.IPv4Address(socket.inet_ntop(socket.AF_INET, packed)), port
        if len(hex_ip) != 32:
            return None
        words = [int(hex_ip[idx : idx + 8], 16) for idx in range(0, 32, 8)]
        packed = struct.pack("=4I", *words)
        return ipaddress.IPv6Address(socket.inet_ntop(socket.AF_INET6, packed)), port
    except (OSError, ValueError):
        return None


def _safe_linux_api_sync_target(root: Path, venv: Path) -> bool:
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
    if hasattr(os, "geteuid") and info.st_uid != os.geteuid():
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
    lib64 = venv / "lib64"
    if lib64.exists() or lib64.is_symlink():
        try:
            lib64_info = lib64.lstat()
            if stat.S_ISLNK(lib64_info.st_mode):
                if lib64.resolve(strict=True) != (venv / "lib").resolve(strict=True):
                    return False
            elif not stat.S_ISDIR(lib64_info.st_mode):
                return False
        except OSError:
            return False
    site_packages: list[Path] = []
    for lib_name in ("lib", "lib64"):
        lib_dir = venv / lib_name
        if not lib_dir.is_dir():
            continue
        if lib_name == "lib64" and lib_dir.is_symlink():
            continue
        site_packages.extend(lib_dir.glob("python*/site-packages"))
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


def _select_linux_node_archive(
    preferred_version: str | None,
) -> PinnedLinuxArchive | None:
    if preferred_version is None:
        return LINUX_NODE_ARCHIVES[DEFAULT_LINUX_NODE_MAJOR]
    if not re.fullmatch(r"[1-9]\d*", preferred_version):
        return None
    return LINUX_NODE_ARCHIVES.get(preferred_version)


def _find_system_binary(name: str, context: ExecutionContext) -> Path | None:
    for fixed in (Path("/usr/bin") / name, Path("/bin") / name):
        if fixed.is_file() and os.access(fixed, os.X_OK):
            return fixed
    found = shutil.which(name, path=context.subprocess_environment().get("PATH", ""))
    return Path(os.path.abspath(found)) if found else None


def _stdlib_zstd_available() -> bool:
    try:
        import compression.zstd  # type: ignore[import-not-found]  # noqa: F401
    except ImportError:
        return False
    return True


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
        if not stat.S_ISDIR(info.st_mode):
            return False
        if hasattr(os, "geteuid") and info.st_uid != os.geteuid():
            return False
    return True


def _safe_missing_or_directory(path: Path) -> bool:
    try:
        info = path.lstat()
    except FileNotFoundError:
        return True
    except OSError:
        return False
    if not stat.S_ISDIR(info.st_mode):
        return False
    if hasattr(os, "geteuid") and info.st_uid != os.geteuid():
        return False
    return True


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
                or (hasattr(os, "geteuid") and info.st_uid != os.geteuid())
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
        os.chmod(staging, 0o700)
        info = staging.lstat()
        if (
            not stat.S_ISDIR(info.st_mode)
            or (hasattr(os, "geteuid") and info.st_uid != os.geteuid())
            or (os.name == "posix" and stat.S_IMODE(info.st_mode) != 0o700)
        ):
            return None
        return _OwnedStagingDir(setup_dir, staging, (info.st_dev, info.st_ino))
    except OSError:
        return None


def _sha256_regular_file(path: Path, *, max_bytes: int) -> str | None:
    try:
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            return None
        if info.st_size <= 0 or info.st_size > max_bytes:
            return None
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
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


def _safe_archive_member_path(name: str) -> str | None:
    if not name or "\x00" in name or name.startswith("/") or "\\" in name:
        return None
    normalized = posixpath.normpath(name)
    if normalized in {"", ".", ".."} or normalized.startswith("../"):
        return None
    if any(part == ".." for part in normalized.split("/")):
        return None
    return normalized


def _safe_relative_symlink_target(
    member_path: str, linkname: str, *, required_prefix: str | None = None
) -> bool:
    if not linkname or "\x00" in linkname or linkname.startswith("/"):
        return False
    member_dir = posixpath.dirname(member_path)
    joined = posixpath.normpath(posixpath.join(member_dir, linkname))
    if joined in {"", ".", ".."} or joined.startswith("../"):
        return False
    if required_prefix is not None and (
        joined != required_prefix and not joined.startswith(required_prefix + "/")
    ):
        return False
    return True


def _extract_verified_uv_archive(
    archive_path: Path, target_dir: Path, archive: PinnedLinuxArchive
) -> Path | None:
    prefix = archive.top_level_dir or ""
    allowed_files = {f"{prefix}/uv", f"{prefix}/uvx"}
    allowed_dirs = {prefix}
    try:
        target_dir.mkdir(mode=0o700)
        with tarfile.open(archive_path, mode="r:gz") as tf:
            members = tf.getmembers()
            uv_member: tarfile.TarInfo | None = None
            seen: set[str] = set()
            for member in members:
                normalized = _safe_archive_member_path(member.name)
                if normalized is None or normalized in seen:
                    return None
                seen.add(normalized)
                if normalized in allowed_dirs:
                    if not member.isdir():
                        return None
                elif normalized in allowed_files:
                    if not member.isreg():
                        return None
                    if normalized == f"{prefix}/uv":
                        if (member.mode & 0o111) == 0:
                            return None
                        uv_member = member
                else:
                    return None
            if uv_member is None:
                return None
            source = tf.extractfile(uv_member)
            if source is None:
                return None
            destination = target_dir / "uv"
            with source:
                fd = os.open(
                    destination,
                    os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0),
                    0o755,
                )
                try:
                    with os.fdopen(fd, "wb") as stream:
                        fd = -1
                        shutil.copyfileobj(source, stream, length=64 * 1024)
                finally:
                    if fd >= 0:
                        os.close(fd)
            return destination
    except (OSError, tarfile.TarError):
        return None


def _extract_verified_node_archive(
    archive_path: Path, target_dir: Path, archive: PinnedLinuxArchive
) -> Path | None:
    prefix = archive.top_level_dir
    if not prefix:
        return None
    try:
        target_dir.mkdir(mode=0o700)
        with tarfile.open(archive_path, mode="r:gz") as tf:
            members = tf.getmembers()
            if not members:
                return None
            for member in members:
                normalized = _safe_archive_member_path(member.name)
                if normalized is None:
                    return None
                if normalized != prefix and not normalized.startswith(prefix + "/"):
                    return None
                if member.isdir() or member.isreg():
                    if member.mode & (stat.S_ISUID | stat.S_ISGID):
                        return None
                elif member.issym():
                    if not _safe_relative_symlink_target(
                        normalized, member.linkname, required_prefix=prefix
                    ):
                        return None
                else:
                    return None
            _extract_validated_tar_members(tf, members, target_dir)
        extracted_root = target_dir / prefix
        if not extracted_root.is_dir() or extracted_root.is_symlink():
            return None
        if not _verify_extracted_tree_confined(extracted_root):
            return None
        node_bin = extracted_root / "bin" / "node"
        npm_bin = extracted_root / "bin" / "npm"
        if not node_bin.is_file() or not os.access(node_bin, os.X_OK):
            return None
        if not npm_bin.is_file():
            return None
        return extracted_root
    except (OSError, tarfile.TarError):
        return None


def _extract_verified_ollama_via_stdlib(
    archive_path: Path, target_dir: Path
) -> bool:
    try:
        import compression.zstd as zstd  # type: ignore[import-not-found]
    except ImportError:
        return False
    try:
        with zstd.open(archive_path, mode="rb") as raw_stream:
            with tarfile.open(fileobj=raw_stream, mode="r|") as tf:
                for member in tf:
                    normalized = _safe_archive_member_path(member.name)
                    if normalized is None:
                        if member.name.rstrip("/") in {".", ""}:
                            continue
                        return False
                    if not _ollama_member_allowed(normalized):
                        return False
                    if member.isdir():
                        dest = target_dir / normalized
                        dest.mkdir(parents=True, exist_ok=True)
                    elif member.isreg():
                        if member.mode & (stat.S_ISUID | stat.S_ISGID):
                            return False
                        dest = target_dir / normalized
                        dest.parent.mkdir(parents=True, exist_ok=True)
                        src = tf.extractfile(member)
                        if src is None:
                            return False
                        with src:
                            fd = os.open(
                                dest,
                                os.O_WRONLY
                                | os.O_CREAT
                                | os.O_EXCL
                                | getattr(os, "O_NOFOLLOW", 0),
                                member.mode & 0o777 or 0o644,
                            )
                            try:
                                with os.fdopen(fd, "wb") as out:
                                    fd = -1
                                    shutil.copyfileobj(src, out, length=64 * 1024)
                            finally:
                                if fd >= 0:
                                    os.close(fd)
                    elif member.issym():
                        if not _safe_relative_symlink_target(
                            normalized, member.linkname
                        ):
                            return False
                        dest = target_dir / normalized
                        dest.parent.mkdir(parents=True, exist_ok=True)
                        os.symlink(member.linkname, dest)
                    else:
                        return False
        return _verify_extracted_tree_confined(target_dir)
    except (OSError, tarfile.TarError):
        return False


def _extract_validated_tar_members(
    tf: tarfile.TarFile, members: list[tarfile.TarInfo], target_dir: Path
) -> None:
    for member in members:
        normalized = _safe_archive_member_path(member.name)
        assert normalized is not None
        dest = target_dir / normalized
        if member.isdir():
            dest.mkdir(parents=True, exist_ok=True)
        elif member.isreg():
            dest.parent.mkdir(parents=True, exist_ok=True)
            src = tf.extractfile(member)
            if src is None:
                raise tarfile.TarError("missing regular file payload")
            mode = (member.mode & 0o777) or 0o644
            with src:
                fd = os.open(
                    dest,
                    os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0),
                    mode,
                )
                try:
                    with os.fdopen(fd, "wb") as out:
                        fd = -1
                        shutil.copyfileobj(src, out, length=64 * 1024)
                finally:
                    if fd >= 0:
                        os.close(fd)
        elif member.issym():
            dest.parent.mkdir(parents=True, exist_ok=True)
            os.symlink(member.linkname, dest)


def _ollama_member_allowed(normalized: str) -> bool:
    return (
        normalized in {"bin", "lib"}
        or normalized.startswith("bin/")
        or normalized.startswith("lib/")
    )


def _validate_ollama_tar_listing(listing_stdout: str) -> bool:
    has_ollama_bin = False
    lines = [line for line in listing_stdout.splitlines() if line.strip()]
    if not lines:
        return False
    for line in lines:
        entry_type = line[0]
        if entry_type not in {"-", "d", "l"}:
            return False
        parts = line.split(None, 5)
        if len(parts) < 6:
            return False
        raw_path = parts[5]
        if entry_type == "l":
            if " -> " not in raw_path:
                return False
            member_raw, link_target = raw_path.split(" -> ", 1)
            normalized = _safe_archive_member_path(member_raw)
            if normalized is None or not _ollama_member_allowed(normalized):
                return False
            if not _safe_relative_symlink_target(normalized, link_target):
                return False
        else:
            cleaned = raw_path.rstrip("/")
            if cleaned in {".", ""}:
                continue
            normalized = _safe_archive_member_path(cleaned)
            if normalized is None or not _ollama_member_allowed(normalized):
                return False
            if entry_type == "-" and normalized == "bin/ollama":
                has_ollama_bin = True
    return has_ollama_bin


def _verify_extracted_tree_confined(root: Path) -> bool:
    try:
        resolved_root = root.resolve(strict=True)
        for current, dirs, files in os.walk(root, followlinks=False):
            current_path = Path(current)
            for name in (*dirs, *files):
                item = current_path / name
                info = item.lstat()
                if stat.S_ISLNK(info.st_mode):
                    target = item.resolve(strict=True)
                    target.relative_to(resolved_root)
                elif not (stat.S_ISDIR(info.st_mode) or stat.S_ISREG(info.st_mode)):
                    return False
        return True
    except (OSError, ValueError):
        return False


def _publish_uv_binary(runtime: Path, staged_uv: Path) -> Path | None:
    try:
        runtime.mkdir(mode=0o700, exist_ok=True)
        info = runtime.lstat()
        if not stat.S_ISDIR(info.st_mode):
            return None
        if hasattr(os, "geteuid") and info.st_uid != os.geteuid():
            return None
        target = runtime / "uv"
        if target.is_symlink():
            return None
        os.replace(staged_uv, target)
        os.chmod(target, 0o755)
        return target
    except OSError:
        return None


def _publish_runtime_directory(
    staged_root: Path, runtime: Path, backup_slot: Path
) -> bool:
    try:
        if runtime.exists() or runtime.is_symlink():
            info = runtime.lstat()
            if not stat.S_ISDIR(info.st_mode):
                return False
            if hasattr(os, "geteuid") and info.st_uid != os.geteuid():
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


def _linux_post_install_diagnostic(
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
        absolute = Path(os.path.abspath(os.fspath(candidate)))
        path_class = (
            ExecutablePathClass.PATH
            if any(
                _path_is_within(absolute, prefix)
                for prefix in (Path("/usr/local/bin"), Path("/usr/bin"), Path("/bin"))
            )
            else ExecutablePathClass.OTHER
        )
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
            executable_path_class=path_class,
        )
    except Exception:  # noqa: BLE001 - optional diagnostics cannot mask failure
        return None


__all__ = [
    "DEFAULT_LINUX_NODE_MAJOR",
    "LINUX_NODE_ARCHIVES",
    "LINUX_OLLAMA_ARCHIVE",
    "LINUX_UV_ARCHIVE",
    "LinuxInstallerAdapter",
    "PinnedLinuxArchive",
]
