from __future__ import annotations

import hashlib
import io
import ipaddress
import json
import os
import socket
import struct
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from setup_cli.core.models import CheckResult, DoctorReport, ProbeFailureReason, Status
from setup_cli.installation.command import (
    InstallationCommandRunner,
    InstallCommandResult,
)
from setup_cli.installation.configuration import (
    ConfigurationManager,
    ConfigurationRequest,
)
from setup_cli.installation.context import (
    ExecutionContext,
    discover_repository_node,
    discover_repository_ollama,
    discover_repository_pnpm,
    discover_repository_uv,
)
from setup_cli.installation.executor import (
    ExecutionAuthorization,
    execute_installation,
    planning_fingerprint,
)
from setup_cli.installation.factory import (
    UnsupportedInstallerAdapter,
    default_installer_adapter,
)
from setup_cli.installation.models import (
    ActionCondition,
    ActionResult,
    ActionStatus,
    ActionType,
    CancellationToken,
    ConditionEvidence,
    ConditionOutcome,
    ConfirmationType,
    DependencyPolicy,
    ExecutablePathClass,
    InstallAction,
    InstallationStatus,
    OwnedResource,
    SetupMode,
    WizardExitCode,
)
from setup_cli.installation.ollama import OllamaResponse
from setup_cli.installation.planner import (
    CHECK_IDS,
    ConfigurationFacts,
    ConfigurationState,
    PlannerOptions,
    plan_installation,
)
from setup_cli.installation.windows import (
    WINDOWS_NODE_ARCHIVES,
    WINDOWS_OLLAMA_ARCHIVE,
    WINDOWS_UV_ARCHIVE,
    PinnedWindowsArchive,
    WindowsInstallerAdapter,
    _extract_verified_node_zip,
    _extract_verified_ollama_zip,
    _extract_verified_uv_zip,
    _parse_windows_tcp_table,
    _resolve_windows_pnpm_cmd_js,
    _safe_windows_api_sync_target,
    _safe_zip_member_path,
    _windows_pid_listens_on,
)
from setup_cli.platforms.windows import (
    WindowsPlatformAdapter,
    is_supported_windows_platform,
)
from setup_cli.ui.wizard_terminal import RichWizardInteraction
from setup_cli.wizard_orchestrator import WizardOrchestrator

VALID_JWT = "a" * 48
VALID_ENV = (
    f"JWT_SECRET={VALID_JWT}\r\n"
    "DEFAULT_CHAT_PROVIDER=ollama\r\n"
    "DEFAULT_CHAT_MODEL=llama3\r\n"
    "DEFAULT_EMBEDDING_PROVIDER=ollama\r\n"
    "DEFAULT_EMBEDDING_MODEL=nomic-embed-text\r\n"
    "EMBEDDING_DIMENSIONS=768\r\n"
    "OLLAMA_BASE_URL=http://localhost:11434\r\n"
)
COMPLETE_ENV = VALID_ENV + "QUEUE_ENABLED=false\r\n"

def _make_repo(root: Path, *, nvmrc: str = "22", env_bytes: bytes | None = None) -> None:
    for rel in (
        "apps/api/src",
        "apps/widget/dist",
        "apps/dashboard",
        "packages/sdk-js",
        "tools/setup_cli",
    ):
        (root / rel).mkdir(parents=True, exist_ok=True)
    (root / "package.json").write_text(
        json.dumps(
            {
                "name": "embaid-agent",
                "packageManager": "pnpm@10.33.0",
                "engines": {"node": ">=20"},
            }
        ),
        encoding="utf-8",
    )
    (root / ".nvmrc").write_text(f"{nvmrc}\n", encoding="utf-8")
    (root / "apps/api/pyproject.toml").write_text(
        '[project]\nname = "embaid-api"\nrequires-python = ">=3.13"\n',
        encoding="utf-8",
    )
    (root / "apps/api/src/config.py").write_text(
        'jwt_secret: str = "change-me-in-production"\n'
        'default_chat_provider: str = "anthropic"\n'
        'default_chat_model: str = "claude-sonnet-4-6"\n'
        'default_embedding_provider: str = "openai"\n'
        'default_embedding_model: str = "text-embedding-3-small"\n'
        'ollama_base_url: str = "http://localhost:11434"\n',
        encoding="utf-8",
    )
    (root / "tools/setup_cli/pyproject.toml").write_text(
        '[project]\nname = "embaid-environment-doctor"\nrequires-python = ">=3.13"\n',
        encoding="utf-8",
    )
    (root / "apps/widget/dist/widget.js").write_text("console.log('ok');", encoding="utf-8")
    if env_bytes is not None:
        (root / "apps/api/.env").write_bytes(env_bytes)


def _windows_platform(
    *,
    release: str = "11",
    arch: str = "amd64",
    python_arch: str = "64bit",
    supported: bool = True,
    wsl: bool = False,
) -> dict[str, str | bool]:
    info: dict[str, str | bool] = {
        "operating_system": "Windows",
        "os_release": release,
        "os_version": "10.0.26200" if release == "11" else "10.0.19045",
        "architecture": arch,
        "python_architecture": python_arch,
        "python_version": "3.14.0",
        "supported": supported,
    }
    if wsl:
        info["wsl"] = True
    return info


def _windows_doctor_report(
    platform_info: dict[str, str | bool] | None = None,
    **overrides: Status,
) -> DoctorReport:
    info = platform_info if platform_info is not None else _windows_platform()
    defaults: dict[str, Status] = {
        "platform.support": Status.PASS if info.get("supported") else Status.WARNING,
        "tool.homebrew": Status.SKIPPED,
        "tool.node": Status.PASS,
        "tool.pnpm": Status.PASS,
        "tool.uv": Status.PASS,
        "tool.python": Status.PASS,
        "dependencies.frontend": Status.PASS,
        "dependencies.api": Status.PASS,
        "config.env": Status.PASS,
        "config.required": Status.PASS,
        "config.provider": Status.PASS,
        "ollama.installed": Status.PASS,
        "ollama.service": Status.PASS,
        "ollama.chat_model": Status.PASS,
        "ollama.embedding_model": Status.PASS,
        "service.api": Status.WARNING,
        "service.frontend": Status.WARNING,
    }
    defaults.update(overrides)
    versions = {
        "tool.node": "22.24.0",
        "tool.pnpm": "10.33.0",
        "tool.uv": "0.13.13",
        "tool.python": "3.13.5",
        "ollama.installed": "0.40.22",
    }
    models = {
        "ollama.chat_model": "llama3",
        "ollama.embedding_model": "nomic-embed-text",
    }
    checks = []
    for check_id in CHECK_IDS:
        status = defaults[check_id]
        checks.append(
            CheckResult(
                check_id,
                "platform" if check_id == "platform.support" else "tool",
                status,
                f"{check_id} {status.value}",
                required=check_id not in {"tool.homebrew", "service.api", "service.frontend"},
                detected_version=versions.get(check_id) if status == Status.PASS else None,
                model_name=models.get(check_id),
                message_key=(
                    "tool.homebrew.not_applicable"
                    if check_id == "tool.homebrew"
                    else f"{check_id}.synthetic"
                ),
            )
        )
    return DoctorReport(info, checks)


def _valid_facts() -> ConfigurationFacts:
    return ConfigurationFacts(
        state=ConfigurationState.VALID_OLLAMA,
        chat_provider="ollama",
        chat_model="llama3",
        embedding_provider="ollama",
        embedding_model="nomic-embed-text",
        embedding_dimension=768,
        ollama_base_url="http://localhost:11434",
        jwt_secret_validated=True,
        jwt_secret_present=True,
        jwt_secret_empty=False,
        jwt_secret_from_environment=False,
        config_file_exists=True,
        configuration_sources=("dotenv",),
    )


class _StubWindowsPlatformAdapter(WindowsPlatformAdapter):
    def __init__(self, info: dict[str, str | bool]) -> None:
        self._info = dict(info)

    def identify(self) -> tuple[dict[str, str | bool], CheckResult]:
        ok = is_supported_windows_platform(self._info)
        return dict(self._info), CheckResult(
            "platform.support",
            "platform",
            Status.PASS if ok else Status.WARNING,
            "Supported" if ok else "Unsupported",
            required=True,
            message_key="platform.supported.windows" if ok else "platform.unsupported.windows",
        )


class _FakeRunner:
    def __init__(self, handler) -> None:
        self.calls: list[tuple[Path, tuple[str, ...], Path, dict | None]] = []
        self._handler = handler

    def run(
        self,
        executable: Path,
        args: tuple[str, ...],
        context: ExecutionContext,
        *,
        cwd: Path,
        cancellation: CancellationToken,
        action_id: str = "test",
        on_progress=None,
        extra_environment=None,
        timeout=None,
    ) -> InstallCommandResult:
        self.calls.append((executable, args, cwd, dict(extra_environment or {})))
        return self._handler(executable, args, context, cwd, extra_environment)


def _build_zip(destination: Path, entries: dict[str, bytes]) -> str:
    with zipfile.ZipFile(destination, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, data in entries.items():
            zf.writestr(name, data)
    return hashlib.sha256(destination.read_bytes()).hexdigest()


def _pack_ipv4_tcp_table(rows: list[tuple[int, str, int, int]]) -> bytes:
    """Pack synthetic MIB_TCPTABLE_OWNER_PID: list of (state, ip_str, port, pid)."""
    buf = bytearray(struct.pack("<I", len(rows)))
    for state, ip_str, port, pid in rows:
        local_addr = struct.unpack("<I", ipaddress.IPv4Address(ip_str).packed)[0]
        local_port = socket.htons(port)
        buf.extend(struct.pack("<IIIIII", state, local_addr, local_port, 0, 0, pid))
    return bytes(buf)


def _pack_ipv6_tcp_table(rows: list[tuple[int, str, int, int]]) -> bytes:
    """Pack synthetic MIB_TCP6TABLE_OWNER_PID: list of (state, ip_str, port, pid)."""
    buf = bytearray(struct.pack("<I", len(rows)))
    for state, ip_str, port, pid in rows:
        local_bytes = ipaddress.IPv6Address(ip_str).packed
        local_port = socket.htons(port)
        buf.extend(local_bytes)
        buf.extend(struct.pack("<II", 0, local_port))
        buf.extend(b"\x00" * 16)
        buf.extend(struct.pack("<IIII", 0, 0, state, pid))
    return bytes(buf)


class WindowsPlatformAndFactoryTests(unittest.TestCase):
    def test_supported_and_unsupported_windows_profiles(self) -> None:
        self.assertTrue(is_supported_windows_platform(_windows_platform(release="10")))
        self.assertTrue(is_supported_windows_platform(_windows_platform(release="11")))
        self.assertTrue(
            is_supported_windows_platform(_windows_platform(release="11", arch="x86_64"))
        )
        # Unsupported releases, architectures, Python bitness, and WSL
        for case in (
            _windows_platform(release="8.1"),
            _windows_platform(release="2022Server"),
            _windows_platform(arch="arm64"),
            _windows_platform(arch="x86"),
            _windows_platform(python_arch="32bit"),
            _windows_platform(supported=False),
            _windows_platform(wsl=True),
            {"operating_system": "Linux", "os_release": "11", "architecture": "amd64", "supported": True},
        ):
            self.assertFalse(is_supported_windows_platform(case), case)

    def test_factory_selects_windows_adapter_and_keeps_others_intact(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _make_repo(root)
            plan = plan_installation(
                _windows_doctor_report(),
                root,
                PlannerOptions(
                    mode=SetupMode.QUICK,
                    configuration=_valid_facts(),
                    widget_bundle_present=True,
                    bootstrap_ready=True,
                ),
            )
            adapter = default_installer_adapter(planning_result=plan)
            self.assertIs(type(adapter), WindowsInstallerAdapter)

        with patch("setup_cli.installation.factory.platform.system", return_value="Windows"):
            self.assertIs(type(default_installer_adapter()), WindowsInstallerAdapter)

        with patch("setup_cli.installation.factory.platform.system", return_value="FreeBSD"):
            unsupported = default_installer_adapter()
            self.assertIsInstance(unsupported, UnsupportedInstallerAdapter)
            self.assertFalse(unsupported.supports(_windows_platform()))


class WindowsPlannerTests(unittest.TestCase):
    def test_clean_windows_quick_plan_skips_homebrew_and_orders_uv_before_python(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _make_repo(root)
            report = _windows_doctor_report(
                **{
                    "tool.node": Status.FAIL,
                    "tool.pnpm": Status.FAIL,
                    "tool.uv": Status.FAIL,
                    "tool.python": Status.FAIL,
                    "dependencies.frontend": Status.SKIPPED,
                    "dependencies.api": Status.FAIL,
                    "config.env": Status.WARNING,
                    "config.required": Status.FAIL,
                    "config.provider": Status.WARNING,
                    "ollama.installed": Status.FAIL,
                    "ollama.service": Status.WARNING,
                    "ollama.chat_model": Status.SKIPPED,
                    "ollama.embedding_model": Status.SKIPPED,
                }
            )
            result = plan_installation(
                report,
                root,
                PlannerOptions(
                    mode=SetupMode.QUICK,
                    configuration=ConfigurationFacts(
                        state=ConfigurationState.MISSING,
                        jwt_secret_validated=False,
                        jwt_secret_present=False,
                        config_file_exists=False,
                        configuration_sources=("missing",),
                    ),
                    configure_missing_settings=True,
                    prepare_temporary_ollama=True,
                    widget_bundle_present=False,
                    bootstrap_ready=True,
                ),
            )
            self.assertTrue(result.is_executable, result.issues)
            actions = {a.action_id: a for a in result.plan.actions}
            self.assertIn("homebrew.skip", actions)
            self.assertNotIn("homebrew.install", actions)
            self.assertIn("uv.install", actions)
            self.assertIn("api_python.install", actions)
            self.assertIn("uv.install", actions["api_python.install"].depends_on)
            self.assertIn("node.install", actions)
            self.assertIn("pnpm.install", actions)
            self.assertIn("node.install", actions["pnpm.install"].depends_on)
            self.assertIn("ollama.install", actions)
            self.assertIn("widget.build", actions)

    def test_windows_custom_mode_blocks_api_python_install_without_uv(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _make_repo(root)
            report = _windows_doctor_report(
                **{
                    "tool.uv": Status.FAIL,
                    "tool.python": Status.FAIL,
                    "dependencies.api": Status.FAIL,
                }
            )
            result = plan_installation(
                report,
                root,
                PlannerOptions(
                    mode=SetupMode.CUSTOM,
                    selected_installations=frozenset({"api_python"}),
                    configuration=_valid_facts(),
                    widget_bundle_present=True,
                    bootstrap_ready=True,
                ),
            )
            self.assertFalse(result.is_executable)
            self.assertIn(
                "api_python_uv_gate_missing",
                {issue.code for issue in result.blocking_issues},
            )

    def test_unsupported_windows_variants_are_blocked_by_planner(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _make_repo(root)
            for info in (
                _windows_platform(release="2022Server", supported=False),
                _windows_platform(arch="arm64", supported=False),
                _windows_platform(python_arch="32bit", supported=False),
            ):
                result = plan_installation(
                    _windows_doctor_report(info),
                    root,
                    PlannerOptions(
                        mode=SetupMode.QUICK,
                        configuration=_valid_facts(),
                        widget_bundle_present=True,
                        bootstrap_ready=True,
                    ),
                )
                self.assertFalse(result.is_executable)
                self.assertFalse(result.plan.platform_supported)
                self.assertEqual(result.plan.actions, ())


class WindowsArchiveAndSafetyTests(unittest.TestCase):
    def test_safe_zip_member_path_rejects_traversal_drives_and_reserved_names(self) -> None:
        self.assertEqual(_safe_zip_member_path("uv.exe"), "uv.exe")
        self.assertEqual(_safe_zip_member_path("lib/ollama/ggml.dll"), "lib/ollama/ggml.dll")
        for bad in (
            "",
            "../evil.exe",
            "a/../../evil.exe",
            "/absolute/path",
            "\\absolute\\path",
            "C:/Windows/evil.exe",
            "C:evil.exe",
            "dir/CON.txt",
            "NUL",
            "com1.exe",
            "bad\x00name",
        ):
            self.assertIsNone(_safe_zip_member_path(bad), bad)

    def test_uv_zip_extraction_accepts_official_layout_and_rejects_extras(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            good_zip = root / "uv-good.zip"
            _build_zip(good_zip, {"uv.exe": b"MZ-uv", "uvx.exe": b"MZ-uvx", "uvw.exe": b"MZ-uvw"})
            out = _extract_verified_uv_zip(good_zip, root / "out1", WINDOWS_UV_ARCHIVE)
            self.assertIsNotNone(out)
            self.assertEqual(out.read_bytes(), b"MZ-uv")

            bad_zip = root / "uv-extra.zip"
            _build_zip(bad_zip, {"uv.exe": b"MZ-uv", "unexpected.dll": b"nope"})
            self.assertIsNone(
                _extract_verified_uv_zip(bad_zip, root / "out2", WINDOWS_UV_ARCHIVE)
            )

            traversal_zip = root / "uv-traversal.zip"
            _build_zip(traversal_zip, {"../uv.exe": b"MZ-uv"})
            self.assertIsNone(
                _extract_verified_uv_zip(traversal_zip, root / "out3", WINDOWS_UV_ARCHIVE)
            )

    def test_node_and_ollama_zip_extraction_validate_structure_and_size(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            node_archive = WINDOWS_NODE_ARCHIVES["22"]
            prefix = node_archive.top_level_dir
            assert prefix is not None
            node_zip = root / "node.zip"
            _build_zip(
                node_zip,
                {
                    f"{prefix}/node.exe": b"MZ-node",
                    f"{prefix}/node_modules/npm/bin/npm-cli.js": b"#!/usr/bin/env node\n",
                },
            )
            extracted_node = _extract_verified_node_zip(
                node_zip, root / "node-out", node_archive
            )
            self.assertIsNotNone(extracted_node)
            self.assertTrue((extracted_node / "node.exe").is_file())

            # Zip bomb budget rejection
            tiny_budget = PinnedWindowsArchive(
                version="0.40.22",
                url=WINDOWS_OLLAMA_ARCHIVE.url,
                archive_name=WINDOWS_OLLAMA_ARCHIVE.archive_name,
                sha256="0" * 64,
                max_bytes=100,
                max_uncompressed_bytes=4,
            )
            ollama_zip = root / "ollama.zip"
            _build_zip(ollama_zip, {"ollama.exe": b"0123456789"})
            self.assertIsNone(
                _extract_verified_ollama_zip(ollama_zip, root / "ol-out", tiny_budget)
            )

            good_ollama = _extract_verified_ollama_zip(
                ollama_zip, root / "ol-out-ok", WINDOWS_OLLAMA_ARCHIVE
            )
            self.assertIsNotNone(good_ollama)
            self.assertTrue((good_ollama / "ollama.exe").is_file())

    def test_windows_api_venv_target_rejects_mixed_posix_layout(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _make_repo(root)
            venv = root / "apps/api/.venv"
            # Absent venv is safe for creation
            self.assertTrue(_safe_windows_api_sync_target(root, venv))

            # Valid Windows venv
            (venv / "Scripts").mkdir(parents=True)
            (venv / "Lib/site-packages").mkdir(parents=True)
            (venv / "pyvenv.cfg").write_text("home = C:\\Python313\n", encoding="utf-8")
            (venv / "Scripts/python.exe").write_bytes(b"MZ")
            self.assertTrue(_safe_windows_api_sync_target(root, venv))

            # Mixed POSIX bin/ directory is rejected
            (venv / "bin").mkdir()
            (venv / "bin/python").write_bytes(b"#!/bin/sh\n")
            self.assertFalse(_safe_windows_api_sync_target(root, venv))


class WindowsTcpOwnershipTests(unittest.TestCase):
    def test_parse_and_match_ipv4_ipv6_and_reject_wildcards(self) -> None:
        ipv4_raw = _pack_ipv4_tcp_table(
            [
                (2, "127.0.0.1", 11434, 4242),
                (2, "0.0.0.0", 11435, 4242),
                (5, "127.0.0.1", 11436, 4242),  # ESTABLISHED, not LISTEN
            ]
        )
        ipv6_raw = _pack_ipv6_tcp_table(
            [
                (2, "::1", 11434, 5151),
                (2, "::ffff:127.0.0.1", 11437, 6161),
                (2, "::", 11438, 5151),
            ]
        )
        ipv4_rows = _parse_windows_tcp_table(ipv4_raw, ipv6=False)
        ipv6_rows = _parse_windows_tcp_table(ipv6_raw, ipv6=True)
        self.assertIsNotNone(ipv4_rows)
        self.assertIsNotNone(ipv6_rows)

        def reader(is_v6: bool):
            return ipv6_rows if is_v6 else ipv4_rows

        self.assertTrue(
            _windows_pid_listens_on(reader, 4242, ipaddress.IPv4Address("127.0.0.1"), 11434)
        )
        # Wrong PID
        self.assertFalse(
            _windows_pid_listens_on(reader, 9999, ipaddress.IPv4Address("127.0.0.1"), 11434)
        )
        # Wildcard 0.0.0.0 rejected
        self.assertFalse(
            _windows_pid_listens_on(reader, 4242, ipaddress.IPv4Address("127.0.0.1"), 11435)
        )
        # Non-LISTEN state rejected
        self.assertFalse(
            _windows_pid_listens_on(reader, 4242, ipaddress.IPv4Address("127.0.0.1"), 11436)
        )
        # Exact IPv6 loopback accepted
        self.assertTrue(
            _windows_pid_listens_on(reader, 5151, ipaddress.IPv6Address("::1"), 11434)
        )
        # IPv4-mapped IPv6 accepted for IPv4 target
        self.assertTrue(
            _windows_pid_listens_on(reader, 6161, ipaddress.IPv4Address("127.0.0.1"), 11437)
        )
        # IPv6 wildcard :: rejected
        self.assertFalse(
            _windows_pid_listens_on(reader, 5151, ipaddress.IPv6Address("::1"), 11438)
        )


class WindowsInstallerAdapterTests(unittest.TestCase):
    def test_adapter_rejects_homebrew_actions(self) -> None:
        adapter = WindowsInstallerAdapter(
            platform_adapter=_StubWindowsPlatformAdapter(_windows_platform())
        )
        self.assertTrue(adapter.supports(_windows_platform()))
        for action_id, kind in (
            ("homebrew.reuse", ActionType.REUSE),
            ("homebrew.install", ActionType.INSTALL),
            ("homebrew.skip", ActionType.SKIP),
        ):
            action = InstallAction(
                action_id=action_id,
                action_type=kind,
                check_ids=("tool.homebrew",),
                required=False,
                description_key="planner.action.skip",
            )
            self.assertFalse(adapter.supports_action(action))

    def test_uv_install_downloads_verifies_sha_and_cleans_on_mismatch(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _make_repo(root)
            context = ExecutionContext(root)
            fake_curl = root / "curl.exe"
            fake_curl.write_bytes(b"MZ")

            # Checksum mismatch must fail closed and clean staging
            def bad_download(_exe, args, _ctx, _cwd, _env):
                out_path = Path(args[args.index("--output") + 1])
                _build_zip(out_path, {"uv.exe": b"tampered"})
                return InstallCommandResult(0)

            adapter = WindowsInstallerAdapter(
                runner=_FakeRunner(bad_download),
                platform_adapter=_StubWindowsPlatformAdapter(_windows_platform()),
            )
            uv_action = InstallAction(
                "uv.install",
                ActionType.INSTALL,
                ("tool.uv",),
                confirmation_type=ConfirmationType.INDIVIDUAL,
                description_key="planner.action.install",
            )
            with (
                patch(
                    "setup_cli.installation.windows._find_windows_curl",
                    return_value=fake_curl,
                ),
                patch(
                    "setup_cli.installation.windows._inspect_tool",
                    return_value=CheckResult("tool.uv", "tool", Status.FAIL, "missing", required=True),
                ),
                patch.object(adapter, "_resolve_tool", return_value=None),
            ):
                res = adapter.execute(
                    uv_action,
                    context,
                    cancellation=CancellationToken(),
                    prior_results=(),
                    owned_resources=(),
                    register_owned_resource=lambda _h: None,
                )
            self.assertEqual(res.status, ActionStatus.FAILED)
            self.assertEqual(res.error_code, "installer.checksum_mismatch")
            self.assertFalse((root / ".setup/runtimes/uv/uv.exe").exists())
            self.assertEqual(list((root / ".setup").glob(".install-uv-*")), [])

            # Good download publishes uv.exe and returns ExecutionContextUpdate
            payload = {"uv.exe": b"MZ-real-uv", "uvx.exe": b"MZ-uvx", "uvw.exe": b"MZ-uvw"}
            expected_sha = _build_zip(root / "ref.zip", payload)
            patched_archive = PinnedWindowsArchive(
                version=WINDOWS_UV_ARCHIVE.version,
                url=WINDOWS_UV_ARCHIVE.url,
                archive_name=WINDOWS_UV_ARCHIVE.archive_name,
                sha256=expected_sha,
                max_bytes=WINDOWS_UV_ARCHIVE.max_bytes,
                max_uncompressed_bytes=WINDOWS_UV_ARCHIVE.max_uncompressed_bytes,
            )

            def good_download(_exe, args, _ctx, _cwd, _env):
                out_path = Path(args[args.index("--output") + 1])
                out_path.write_bytes((root / "ref.zip").read_bytes())
                return InstallCommandResult(0)

            good_adapter = WindowsInstallerAdapter(
                runner=_FakeRunner(good_download),
                platform_adapter=_StubWindowsPlatformAdapter(_windows_platform()),
            )
            inspect_calls = iter(
                [
                    CheckResult("tool.uv", "tool", Status.FAIL, "missing", required=True),
                    CheckResult(
                        "tool.uv",
                        "tool",
                        Status.PASS,
                        "ok",
                        required=True,
                        detected_version="0.13.13",
                    ),
                ]
            )
            with (
                patch("setup_cli.installation.windows.WINDOWS_UV_ARCHIVE", patched_archive),
                patch(
                    "setup_cli.installation.windows._find_windows_curl",
                    return_value=fake_curl,
                ),
                patch(
                    "setup_cli.installation.windows._inspect_tool",
                    side_effect=lambda *_a, **_kw: next(inspect_calls),
                ),
                patch.object(good_adapter, "_resolve_tool", return_value=None),
            ):
                res = good_adapter.execute(
                    uv_action,
                    context,
                    cancellation=CancellationToken(),
                    prior_results=(),
                    owned_resources=(),
                    register_owned_resource=lambda _h: None,
                )
            self.assertEqual(res.status, ActionStatus.SUCCESS, res.error_code)
            self.assertIsNotNone(res.context_update)
            self.assertEqual(res.context_update.tool, "uv")
            self.assertEqual(res.context_update.executable, root / ".setup/runtimes/uv/uv.exe")

    def test_node_install_publishes_and_reports_preference_diagnostic(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _make_repo(root, nvmrc="22")
            context = ExecutionContext(root)
            fake_curl = root / "curl.exe"
            fake_curl.write_bytes(b"MZ")
            prefix = WINDOWS_NODE_ARCHIVES["22"].top_level_dir
            assert prefix is not None
            expected_sha = _build_zip(
                root / "node-ref.zip",
                {
                    f"{prefix}/node.exe": b"MZ-node",
                    f"{prefix}/node_modules/npm/bin/npm-cli.js": b"#!/usr/bin/env node\n",
                },
            )
            patched_archives = {
                "22": PinnedWindowsArchive(
                    version="22.24.0",
                    url=WINDOWS_NODE_ARCHIVES["22"].url,
                    archive_name=WINDOWS_NODE_ARCHIVES["22"].archive_name,
                    sha256=expected_sha,
                    max_bytes=WINDOWS_NODE_ARCHIVES["22"].max_bytes,
                    max_uncompressed_bytes=WINDOWS_NODE_ARCHIVES["22"].max_uncompressed_bytes,
                    top_level_dir=prefix,
                )
            }

            def dl(_exe, args, _ctx, _cwd, _env):
                out_path = Path(args[args.index("--output") + 1])
                out_path.write_bytes((root / "node-ref.zip").read_bytes())
                return InstallCommandResult(0)

            adapter = WindowsInstallerAdapter(
                runner=_FakeRunner(dl),
                platform_adapter=_StubWindowsPlatformAdapter(_windows_platform()),
            )
            node_action = InstallAction(
                "node.install",
                ActionType.INSTALL,
                ("tool.node",),
                confirmation_type=ConfirmationType.INDIVIDUAL,
                description_key="planner.action.install",
                description_params={"required_version": ">=20", "preferred_version": "22"},
            )
            inspect_results = iter(
                [
                    CheckResult("tool.node", "tool", Status.FAIL, "missing", required=True),
                    CheckResult(
                        "tool.node",
                        "tool",
                        Status.PASS,
                        "ok",
                        required=True,
                        detected_version="20.20.2",
                        message_key="tool.available",
                    ),
                ]
            )
            with (
                patch("setup_cli.installation.windows.WINDOWS_NODE_ARCHIVES", patched_archives),
                patch("setup_cli.installation.windows._find_windows_curl", return_value=fake_curl),
                patch(
                    "setup_cli.installation.windows._inspect_tool",
                    side_effect=lambda *_a, **_kw: next(inspect_results),
                ),
                patch.object(adapter, "_resolve_tool", return_value=None),
            ):
                res = adapter.execute(
                    node_action,
                    context,
                    cancellation=CancellationToken(),
                    prior_results=(),
                    owned_resources=(),
                    register_owned_resource=lambda _h: None,
                )
            self.assertEqual(res.status, ActionStatus.FAILED)
            self.assertEqual(res.error_code, "installer.post_install_validation_failed")
            self.assertIsNotNone(res.post_install_diagnostic)
            self.assertEqual(
                res.post_install_diagnostic.failure_reason,
                ProbeFailureReason.PREFERENCE_MISMATCH,
            )
            self.assertEqual(
                res.post_install_diagnostic.executable_path_class,
                ExecutablePathClass.OTHER,
            )

    def test_api_python_install_uses_uv_managed_python_confined_to_setup_dir(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _make_repo(root)
            uv_exe = root / ".setup/runtimes/uv/uv.exe"
            uv_exe.parent.mkdir(parents=True)
            uv_exe.write_bytes(b"MZ-uv")
            managed_py = root / ".setup/python/cpython-3.13/python.exe"
            context = ExecutionContext(root, uv_path=uv_exe)

            def handle_uv(_exe, args, _ctx, _cwd, _env):
                if args[:2] == ("python", "install"):
                    managed_py.parent.mkdir(parents=True, exist_ok=True)
                    managed_py.write_bytes(b"MZ-py")
                    return InstallCommandResult(0)
                if args[:2] == ("python", "find"):
                    return InstallCommandResult(0, stdout=f"{managed_py}\r\n")
                return InstallCommandResult(1)

            adapter = WindowsInstallerAdapter(
                runner=_FakeRunner(handle_uv),
                platform_adapter=_StubWindowsPlatformAdapter(_windows_platform()),
            )
            action = InstallAction(
                "api_python.install",
                ActionType.INSTALL,
                ("tool.python",),
                confirmation_type=ConfirmationType.INDIVIDUAL,
                description_key="planner.action.install",
                description_params={"required_version": ">=3.13"},
            )
            inspect_map = {
                ("tool.python", None): CheckResult("tool.python", "tool", Status.FAIL, "missing", required=True),
                ("tool.uv", uv_exe): CheckResult("tool.uv", "tool", Status.PASS, "ok", required=True, detected_version="0.13.13"),
                ("tool.python", managed_py.resolve()): CheckResult("tool.python", "tool", Status.PASS, "ok", required=True, detected_version="3.13.5"),
            }
            with (
                patch(
                    "setup_cli.installation.windows._inspect_tool",
                    side_effect=lambda cid, _tool, exe, _ctx: inspect_map[(cid, exe)],
                ),
                patch.object(
                    adapter,
                    "_resolve_tool",
                    side_effect=lambda _ctx, tool: uv_exe if tool == "uv" else None,
                ),
            ):
                res = adapter.execute(
                    action,
                    context,
                    cancellation=CancellationToken(),
                    prior_results=(),
                    owned_resources=(),
                    register_owned_resource=lambda _h: None,
                )
            self.assertEqual(res.status, ActionStatus.SUCCESS, res.error_code)
            self.assertIsNotNone(res.context_update)
            self.assertEqual(res.context_update.tool, "api_python")
            self.assertEqual(res.context_update.executable, managed_py.resolve())

    def test_pnpm_cmd_wrapper_resolves_sibling_js_and_local_pnpm_install(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _make_repo(root)
            npm_dir = root / "global-npm"
            (npm_dir / "node_modules/corepack/dist").mkdir(parents=True)
            cmd_path = npm_dir / "pnpm.CMD"
            cmd_path.write_text("@echo off\r\n", encoding="utf-8")
            js_path = npm_dir / "node_modules/corepack/dist/pnpm.js"
            js_path.write_text("// corepack pnpm\n", encoding="utf-8")
            resolved = _resolve_windows_pnpm_cmd_js(cmd_path)
            self.assertEqual(resolved, js_path)

            # Repository-local pnpm.install uses node_modules/npm/bin/npm-cli.js and emits pnpm.cjs
            node_dir = root / ".setup/runtimes/node"
            (node_dir / "node_modules/npm/bin").mkdir(parents=True)
            node_exe = node_dir / "node.exe"
            node_exe.write_bytes(b"MZ-node")
            (node_dir / "node_modules/npm/bin/npm-cli.js").write_text(
                "#!/usr/bin/env node\n", encoding="utf-8"
            )
            context = ExecutionContext(root, node_path=node_exe)
            installed_cjs = root / ".setup/runtimes/pnpm/node_modules/pnpm/bin/pnpm.cjs"

            def handle_npm(_exe, args, _ctx, _cwd, _env):
                self.assertIn("--userconfig", args)
                self.assertIn("--globalconfig", args)
                self.assertIn("pnpm@10.33.0", args)
                installed_cjs.parent.mkdir(parents=True, exist_ok=True)
                installed_cjs.write_text("#!/usr/bin/env node\n", encoding="utf-8")
                return InstallCommandResult(0)

            adapter = WindowsInstallerAdapter(
                runner=_FakeRunner(handle_npm),
                platform_adapter=_StubWindowsPlatformAdapter(_windows_platform()),
            )
            pnpm_action = InstallAction(
                "pnpm.install",
                ActionType.INSTALL,
                ("tool.pnpm",),
                description_key="planner.action.install",
                description_params={"required_version": "==10.33.0"},
            )
            inspect_calls = iter(
                [
                    CheckResult("tool.pnpm", "tool", Status.FAIL, "missing", required=True),
                    CheckResult(
                        "tool.pnpm",
                        "tool",
                        Status.PASS,
                        "ok",
                        required=True,
                        detected_version="10.33.0",
                    ),
                ]
            )
            with (
                patch.object(
                    adapter,
                    "_inspect_tool_for_action",
                    side_effect=lambda *_a, **_kw: next(inspect_calls),
                ) as inspect,
                patch.object(adapter, "_resolve_tool", return_value=None),
            ):
                res = adapter.execute(
                    pnpm_action,
                    context,
                    cancellation=CancellationToken(),
                    prior_results=(),
                    owned_resources=(),
                    register_owned_resource=lambda _h: None,
                )
            self.assertEqual(res.status, ActionStatus.SUCCESS, res.error_code)
            self.assertIsNotNone(res.context_update)
            self.assertEqual(res.context_update.executable, installed_cjs)
            self.assertEqual(inspect.call_args.args[2], installed_cjs)
            self.assertEqual(inspect.call_args.kwargs["timeout"], 15.0)

    def test_windows_repository_runtime_discovery(self) -> None:
        if os.name != "nt":
            self.skipTest("Windows repository discovery uses .exe/.cjs layouts on nt")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".setup/bootstrap-uv").mkdir(parents=True)
            uv_exe = root / ".setup/bootstrap-uv/uv.exe"
            uv_exe.write_bytes(b"MZ")
            self.assertEqual(discover_repository_uv(root), uv_exe)

            (root / ".setup/runtimes/node").mkdir(parents=True)
            node_exe = root / ".setup/runtimes/node/node.exe"
            node_exe.write_bytes(b"MZ")
            self.assertEqual(discover_repository_node(root), node_exe)

            (root / ".setup/runtimes/ollama").mkdir(parents=True)
            ollama_exe = root / ".setup/runtimes/ollama/ollama.exe"
            ollama_exe.write_bytes(b"MZ")
            self.assertEqual(discover_repository_ollama(root), ollama_exe)

            pnpm_cjs = root / ".setup/runtimes/pnpm/node_modules/pnpm/bin/pnpm.cjs"
            pnpm_cjs.parent.mkdir(parents=True)
            pnpm_cjs.write_text("#!/usr/bin/env node\n", encoding="utf-8")
            self.assertEqual(discover_repository_pnpm(root), pnpm_cjs)


@unittest.skipUnless(os.name == "nt", "Requires native Windows")
class WindowsCommandRunnerAndConfigTests(unittest.TestCase):
    def test_windows_command_runner_unicode_spaces_env_filter_and_timeout(self) -> None:
        with tempfile.TemporaryDirectory(prefix="embaid 測試 ") as tmp:
            root = Path(tmp)
            child = root / "子目錄 work"
            child.mkdir()
            context = ExecutionContext(root)
            runner = InstallationCommandRunner()
            with patch.dict(os.environ, {"INSTALL_TEST_SECRET": "top-secret-value"}):
                result = runner.run(
                    Path(sys.executable),
                    (
                        "-c",
                        "import os; print(os.getcwd()); print(os.getenv('INSTALL_TEST_SECRET', '')); print(os.environ['COREPACK_ENABLE_NETWORK'])",
                    ),
                    context,
                    cwd=child,
                    cancellation=CancellationToken(),
                    timeout=10,
                )
            self.assertEqual(result.returncode, 0, result.error_code)
            self.assertIsNone(result.error_code)
            lines = result.stdout.splitlines()
            self.assertTrue(os.path.samefile(lines[0], child))
            self.assertEqual(lines[1], "")
            self.assertEqual(lines[2], "0")

            # Timeout stops the child cleanly
            timed_out = runner.run(
                Path(sys.executable),
                ("-c", "import time; time.sleep(10)"),
                context,
                cwd=root,
                cancellation=CancellationToken(),
                timeout=0.3,
            )
            self.assertEqual(timed_out.error_code, "timeout")
            self.assertIsNone(timed_out.cleanup_error_code)

            # Bounded 64 KiB output capture marks truncation without failing
            capped = runner.run(
                Path(sys.executable),
                ("-c", "import sys; sys.stdout.write('A' * 100000)"),
                context,
                cwd=root,
                cancellation=CancellationToken(),
                timeout=10,
            )
            self.assertEqual(capped.returncode, 0)
            self.assertTrue(capped.stdout_truncated)
            self.assertTrue(capped.stdout_complete)
            self.assertEqual(len(capped.stdout), 64 * 1024)

    def test_windows_configuration_preserves_utf8_bom_crlf_jwt_and_comments(self) -> None:
        with tempfile.TemporaryDirectory(prefix="embaid 設定 測試 ") as tmp:
            root = Path(tmp)
            existing = (
                b"\xef\xbb\xbf"
                b"# Keep my Windows comment\r\n"
                + f"JWT_SECRET={VALID_JWT}\r\n".encode("utf-8")
                + b"CUSTOM_FLAG=keep-me\r\n"
                + b"DEFAULT_CHAT_PROVIDER=ollama\r\n"
                + b"DEFAULT_CHAT_MODEL=llama3\r\n"
                + b"DEFAULT_EMBEDDING_PROVIDER=ollama\r\n"
                + b"DEFAULT_EMBEDDING_MODEL=nomic-embed-text\r\n"
                + b"EMBEDDING_DIMENSIONS=768\r\n"
                + b"OLLAMA_BASE_URL=http://localhost:11434\r\n"
            )
            _make_repo(root, env_bytes=existing)
            context = ExecutionContext(root)
            manager = ConfigurationManager(context, environ={})
            inspection = manager.inspect()
            self.assertEqual(inspection.facts.state, ConfigurationState.VALID_OLLAMA)
            self.assertTrue(inspection.facts.jwt_secret_validated)

            report = _windows_doctor_report()
            planning = plan_installation(
                report,
                root,
                PlannerOptions(
                    mode=SetupMode.CUSTOM,
                    configuration=inspection.facts,
                    selected_chat_model="qwen2.5",
                    configure_model_selection=True,
                    widget_bundle_present=True,
                    bootstrap_ready=True,
                ),
            )
            self.assertTrue(planning.is_executable, planning.issues)
            preview = manager.preview(
                ConfigurationRequest(
                    chat_model="qwen2.5",
                    embedding_model="nomic-embed-text",
                    embedding_dimension=768,
                    ollama_base_url="http://localhost:11434",
                )
            )
            self.assertFalse(preview.blocked, preview.error_code)
            assert preview.snapshot_id is not None

            config_ids = tuple(
                a.action_id for a in planning.plan.actions if a.action_id.startswith("config.")
            )
            authorization = ExecutionAuthorization(
                planning_fingerprint(planning, context),
                True,
                frozenset(
                    a.action_id
                    for a in planning.plan.actions
                    if a.confirmation_type == ConfirmationType.INDIVIDUAL
                ),
                frozenset((aid, preview.snapshot_id) for aid in config_ids),
            )
            backup_action = next(
                a for a in planning.plan.actions if a.action_id == "config.models.backup"
            )
            config_action = next(
                a for a in planning.plan.actions if a.action_id == "config.models.configure"
            )
            verify_action = next(
                a for a in planning.plan.actions if a.action_id == "config.models.verify"
            )
            b_res = manager.execute_action(backup_action, preview, planning, authorization)
            self.assertTrue(b_res.success, b_res.error_code)
            c_res = manager.execute_action(config_action, preview, planning, authorization)
            self.assertTrue(c_res.success, c_res.error_code)
            v_res = manager.execute_action(verify_action, preview, planning, authorization)
            self.assertTrue(v_res.success, v_res.error_code)

            written = (root / "apps/api/.env").read_bytes()
            self.assertTrue(written.startswith(b"\xef\xbb\xbf"))
            self.assertIn(b"\r\n", written)
            self.assertIn(b"# Keep my Windows comment\r\n", written)
            self.assertIn(f"JWT_SECRET={VALID_JWT}\r\n".encode("utf-8"), written)
            self.assertIn(b"CUSTOM_FLAG=keep-me\r\n", written)
            self.assertIn(b"DEFAULT_CHAT_MODEL=qwen2.5\r\n", written)
            backups = list((root / ".setup/backups").glob("api-env-*.bak"))
            self.assertEqual(len(backups), 1)
            self.assertEqual(backups[0].read_bytes(), existing)

    def test_windows_configuration_new_file_handles_concurrent_creation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _make_repo(root, env_bytes=None)
            context = ExecutionContext(root)
            manager = ConfigurationManager(context, environ={})
            inspection = manager.inspect()
            self.assertEqual(inspection.facts.state, ConfigurationState.MISSING)

            report = _windows_doctor_report(
                **{
                    "config.env": Status.WARNING,
                    "config.required": Status.FAIL,
                    "config.provider": Status.WARNING,
                }
            )
            planning = plan_installation(
                report,
                root,
                PlannerOptions(
                    mode=SetupMode.QUICK,
                    configuration=inspection.facts,
                    configure_missing_settings=True,
                    widget_bundle_present=True,
                    bootstrap_ready=True,
                ),
            )
            self.assertTrue(planning.is_executable, planning.issues)
            configure_action = next(
                action for action in planning.plan.actions if action.action_id == "config.configure"
            )
            preview = manager.preview(
                ConfigurationRequest(
                    chat_model=configure_action.description_params["chat_model"],
                    embedding_model="nomic-embed-text",
                    embedding_dimension=768,
                    ollama_base_url="http://localhost:11434",
                )
            )
            self.assertFalse(preview.blocked, preview.error_code)
            assert preview.snapshot_id is not None
            config_ids = tuple(
                a.action_id for a in planning.plan.actions if a.action_id.startswith("config.")
            )
            authorization = ExecutionAuthorization(
                planning_fingerprint(planning, context),
                True,
                frozenset(
                    a.action_id
                    for a in planning.plan.actions
                    if a.confirmation_type == ConfirmationType.INDIVIDUAL
                ),
                frozenset((aid, preview.snapshot_id) for aid in config_ids),
            )
            result = manager.execute_action(
                configure_action, preview, planning, authorization
            )
            self.assertTrue(result.success, result.error_code)
            self.assertTrue((root / "apps/api/.env").is_file())
            self.assertEqual(list((root / "apps/api").glob(".env.setup-*")), [])


class WindowsUiAndEndToEndTests(unittest.TestCase):
    def test_wizard_plan_displays_windows_runtime_note_in_en_and_zh_tw(self) -> None:
        from rich.console import Console

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _make_repo(root)
            report = _windows_doctor_report(**{"tool.node": Status.FAIL})
            planning = plan_installation(
                report,
                root,
                PlannerOptions(
                    mode=SetupMode.QUICK,
                    configuration=_valid_facts(),
                    widget_bundle_present=True,
                    bootstrap_ready=True,
                ),
            )
            for lang, expected in (
                ("en", "without administrator elevation or system PATH changes"),
                ("zh-TW", "不提升系統管理員權限"),
            ):
                buf = io.StringIO()
                ui = RichWizardInteraction(Console(file=buf, width=200))
                ui.show_plan(planning, lang, preview=None)
                self.assertIn(expected, buf.getvalue())

    def test_windows_temp_ollama_lifecycle_and_reused_service_safety(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _make_repo(root, env_bytes=VALID_ENV.encode("utf-8"))
            ollama_exe = root / ".setup/runtimes/ollama/ollama.exe"
            ollama_exe.parent.mkdir(parents=True)
            ollama_exe.write_bytes(b"MZ-ollama")
            context = ExecutionContext(root, ollama_path=ollama_exe)

            # Case 1: Service already running -> reused, NOT started, NOT registered
            class _RunningOllama:
                def tags(self, _endpoint: str) -> OllamaResponse:
                    return OllamaResponse("present", ("llama3:latest", "nomic-embed-text:latest"))

            registered = []
            spawned = []
            adapter = WindowsInstallerAdapter(
                ollama_client=_RunningOllama(),
                process_factory=lambda *a, **kw: spawned.append((a, kw)),
                platform_adapter=_StubWindowsPlatformAdapter(_windows_platform()),
            )
            start_action = InstallAction(
                "ollama.service.start_temp",
                ActionType.START_TEMPORARY_SERVICE,
                ("ollama.service",),
                confirmation_type=ConfirmationType.INDIVIDUAL,
                description_key="planner.action.start_temporary_service",
                service_endpoint="http://localhost:11434",
            )
            res = adapter.execute(
                start_action,
                context,
                cancellation=CancellationToken(),
                prior_results=(),
                owned_resources=(),
                register_owned_resource=registered.append,
            )
            self.assertEqual(res.status, ActionStatus.SUCCESS)
            self.assertEqual(spawned, [])
            self.assertEqual(registered, [])

            # Case 2: Service unavailable -> starts with CREATE_NEW_PROCESS_GROUP (no start_new_session),
            # confirms ownership via Win32 TCP table, and stops cleanly
            tags_calls = iter(
                [
                    OllamaResponse("unavailable"),
                    OllamaResponse("present", ("llama3:latest",)),
                ]
            )

            class _StartingOllama:
                def tags(self, _endpoint: str) -> OllamaResponse:
                    return next(tags_calls)

            class _FakeProcess:
                def __init__(self) -> None:
                    self.pid = 7777
                    self.terminated = False
                    self.returncode = None

                def poll(self):
                    return self.returncode

                def terminate(self):
                    self.terminated = True
                    self.returncode = 0

                def kill(self):
                    self.terminated = True
                    self.returncode = 1

                def wait(self, timeout=None):
                    return self.returncode

            fake_proc = _FakeProcess()
            captured_kwargs = {}

            def fake_factory(_argv, **kwargs):
                captured_kwargs.update(kwargs)
                return fake_proc

            def tcp_reader(is_v6: bool):
                if is_v6:
                    return ()
                return ((ipaddress.IPv4Address("127.0.0.1"), 11434, 7777),)

            owned_handles = []
            adapter2 = WindowsInstallerAdapter(
                ollama_client=_StartingOllama(),
                process_factory=fake_factory,
                platform_adapter=_StubWindowsPlatformAdapter(_windows_platform()),
                tcp_table_reader=tcp_reader,
            )
            with patch(
                "setup_cli.installation.windows._inspect_tool",
                return_value=CheckResult(
                    "ollama.installed",
                    "provider",
                    Status.PASS,
                    "ok",
                    required=True,
                    detected_version="0.40.22",
                ),
            ):
                start_res = adapter2.execute(
                    start_action,
                    context,
                    cancellation=CancellationToken(),
                    prior_results=(),
                    owned_resources=(),
                    register_owned_resource=owned_handles.append,
                )
            self.assertEqual(start_res.status, ActionStatus.SUCCESS, start_res.error_code)
            self.assertEqual(len(owned_handles), 1)
            self.assertNotIn("start_new_session", captured_kwargs)
            self.assertIn("creationflags", captured_kwargs)

            stop_action = InstallAction(
                "ollama.service.stop_temp",
                ActionType.STOP_TEMPORARY_SERVICE,
                (),
                depends_on=("ollama.service.start_temp",),
                required=True,
                confirmation_type=ConfirmationType.NONE,
                condition=ActionCondition.IF_ACTION_STARTED,
                condition_action_id="ollama.service.start_temp",
                dependency_policy=DependencyPolicy.REQUIRE_COMPLETION,
                description_key="planner.action.stop_temporary_service",
                service_endpoint="http://localhost:11434",
            )
            from setup_cli.installation.models import OwnedResource

            if os.name == "nt":
                stop_res = adapter2.execute(
                    stop_action,
                    context,
                    cancellation=CancellationToken(),
                    prior_results=(),
                    owned_resources=(
                        OwnedResource("ollama.service.start_temp", owned_handles[0]),
                    ),
                    register_owned_resource=lambda _h: None,
                )
            else:
                # On POSIX CI, real os.killpg cannot target synthetic PID 7777;
                # verify the stop route passes the owned fake process and PID.
                def fake_terminate(proc, pgid, **_kwargs):
                    self.assertIs(proc, fake_proc)
                    self.assertEqual(pgid, fake_proc.pid)
                    proc.terminate()
                    return True

                with patch(
                    "setup_cli.installation.command._terminate_process_group",
                    side_effect=fake_terminate,
                ):
                    stop_res = adapter2.execute(
                        stop_action,
                        context,
                        cancellation=CancellationToken(),
                        prior_results=(),
                        owned_resources=(
                            OwnedResource("ollama.service.start_temp", owned_handles[0]),
                        ),
                        register_owned_resource=lambda _h: None,
                    )
            self.assertEqual(stop_res.status, ActionStatus.SUCCESS, stop_res.error_code)
            self.assertTrue(fake_proc.terminated)

    def test_ollama_install_downloads_verifies_sha_and_publishes_windows_zip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _make_repo(root)
            context = ExecutionContext(root)
            fake_curl = root / "curl.exe"
            fake_curl.write_bytes(b"MZ")
            expected_sha = _build_zip(
                root / "ollama-ref.zip",
                {"ollama.exe": b"MZ-ollama", "lib/ollama/ggml.dll": b"MZ-dll"},
            )
            patched = PinnedWindowsArchive(
                version=WINDOWS_OLLAMA_ARCHIVE.version,
                url=WINDOWS_OLLAMA_ARCHIVE.url,
                archive_name=WINDOWS_OLLAMA_ARCHIVE.archive_name,
                sha256=expected_sha,
                max_bytes=WINDOWS_OLLAMA_ARCHIVE.max_bytes,
                max_uncompressed_bytes=WINDOWS_OLLAMA_ARCHIVE.max_uncompressed_bytes,
            )

            def dl(_exe, args, _ctx, _cwd, _env):
                out_path = Path(args[args.index("--output") + 1])
                out_path.write_bytes((root / "ollama-ref.zip").read_bytes())
                return InstallCommandResult(0)

            adapter = WindowsInstallerAdapter(
                runner=_FakeRunner(dl),
                platform_adapter=_StubWindowsPlatformAdapter(_windows_platform()),
            )
            action = InstallAction(
                "ollama.install",
                ActionType.INSTALL,
                ("ollama.installed",),
                confirmation_type=ConfirmationType.INDIVIDUAL,
                description_key="planner.action.install",
            )
            inspect_calls = iter(
                [
                    CheckResult(
                        "ollama.installed",
                        "provider",
                        Status.FAIL,
                        "missing",
                        required=True,
                        message_key="ollama.installation.missing",
                    ),
                    CheckResult(
                        "ollama.installed",
                        "provider",
                        Status.PASS,
                        "ok",
                        required=True,
                        detected_version="0.40.22",
                        message_key="ollama.installation.available",
                    ),
                ]
            )
            with (
                patch("setup_cli.installation.windows.WINDOWS_OLLAMA_ARCHIVE", patched),
                patch("setup_cli.installation.windows._find_windows_curl", return_value=fake_curl),
                patch(
                    "setup_cli.installation.windows._inspect_tool",
                    side_effect=lambda *_a, **_kw: next(inspect_calls),
                ),
                patch.object(adapter, "_resolve_tool", return_value=None),
            ):
                res = adapter.execute(
                    action,
                    context,
                    cancellation=CancellationToken(),
                    prior_results=(),
                    owned_resources=(),
                    register_owned_resource=lambda _h: None,
                )
            self.assertEqual(res.status, ActionStatus.SUCCESS, res.error_code)
            self.assertIsNotNone(res.context_update)
            self.assertEqual(
                res.context_update.executable,
                root / ".setup/runtimes/ollama/ollama.exe",
            )
            self.assertTrue((root / ".setup/runtimes/ollama/lib/ollama/ggml.dll").is_file())

    def test_configuration_replace_permission_error_preserves_existing_env_and_cleans_temp(
        self,
    ) -> None:
        if os.name != "nt":
            self.skipTest("Windows configuration replace lock test")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            original = VALID_ENV.encode("utf-8")
            _make_repo(root, env_bytes=original)
            context = ExecutionContext(root)
            manager = ConfigurationManager(context, environ={})
            inspection = manager.inspect()
            planning = plan_installation(
                _windows_doctor_report(),
                root,
                PlannerOptions(
                    mode=SetupMode.CUSTOM,
                    configuration=inspection.facts,
                    selected_chat_model="qwen2.5",
                    configure_model_selection=True,
                    widget_bundle_present=True,
                    bootstrap_ready=True,
                ),
            )
            preview = manager.preview(
                ConfigurationRequest(
                    chat_model="qwen2.5",
                    embedding_model="nomic-embed-text",
                    embedding_dimension=768,
                    ollama_base_url="http://localhost:11434",
                )
            )
            assert preview.snapshot_id is not None
            config_ids = tuple(
                a.action_id for a in planning.plan.actions if a.action_id.startswith("config.")
            )
            auth = ExecutionAuthorization(
                planning_fingerprint(planning, context),
                True,
                frozenset(
                    a.action_id
                    for a in planning.plan.actions
                    if a.confirmation_type == ConfirmationType.INDIVIDUAL
                ),
                frozenset((aid, preview.snapshot_id) for aid in config_ids),
            )
            backup_action = next(
                a for a in planning.plan.actions if a.action_id == "config.models.backup"
            )
            config_action = next(
                a for a in planning.plan.actions if a.action_id == "config.models.configure"
            )
            self.assertTrue(manager.execute_action(backup_action, preview, planning, auth).success)
            with patch(
                "setup_cli.installation.configuration.os.replace",
                side_effect=PermissionError("locked by another process"),
            ):
                res = manager.execute_action(config_action, preview, planning, auth)
            self.assertFalse(res.success)
            self.assertEqual(res.error_code, "config.replace_failed")
            self.assertEqual((root / "apps/api/.env").read_bytes(), original)
            self.assertEqual(list((root / "apps/api").glob(".env.setup-*")), [])

    def test_executor_end_to_end_windows_ready_and_failure_never_reports_ready(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _make_repo(root, env_bytes=COMPLETE_ENV.encode("utf-8"))
            context = ExecutionContext(root)
            manager = ConfigurationManager(context, environ={})
            inspection = manager.inspect()
            report = _windows_doctor_report()
            planning = plan_installation(
                report,
                root,
                PlannerOptions(
                    mode=SetupMode.QUICK,
                    configuration=inspection.facts,
                    widget_bundle_present=True,
                    bootstrap_ready=True,
                ),
            )
            self.assertTrue(planning.is_executable, planning.issues)
            preview = manager.preview(
                ConfigurationRequest(
                    chat_model="llama3",
                    embedding_model="nomic-embed-text",
                    embedding_dimension=768,
                    ollama_base_url="http://localhost:11434",
                    queue_enabled=False,
                )
            )
            assert preview.snapshot_id is not None
            config_ids = tuple(
                a.action_id for a in planning.plan.actions if a.action_id.startswith("config.")
            )
            expected_individual_action_ids = frozenset(
                {"model.chat.download", "model.embedding.download"}
            )
            actual_individual_action_ids = frozenset(
                action.action_id
                for action in planning.plan.actions
                if action.confirmation_type == ConfirmationType.INDIVIDUAL
            )
            self.assertEqual(
                actual_individual_action_ids, expected_individual_action_ids
            )
            auth = ExecutionAuthorization(
                planning_fingerprint(planning, context),
                True,
                expected_individual_action_ids,
                frozenset((aid, preview.snapshot_id) for aid in config_ids),
            )

            class _PassOllama:
                def tags(self, _ep: str) -> OllamaResponse:
                    return OllamaResponse("present", ("llama3:latest", "nomic-embed-text:latest"))

                def embedding_dimension(self, _ep: str, _model: str, _cancel=None) -> int:
                    return 768

            adapter = WindowsInstallerAdapter(
                configuration_manager=manager,
                configuration_preview=preview,
                planning_result=planning,
                authorization=auth,
                ollama_client=_PassOllama(),
                platform_adapter=_StubWindowsPlatformAdapter(_windows_platform()),
                diagnostics=lambda _ctx: (_windows_platform(), report.checks),
            )
            fake_exe = root / "tool.exe"
            fake_exe.write_bytes(b"MZ")
            fake_exe.chmod(0o700)
            with (
                patch(
                    "setup_cli.installation.executor._runtime_platform_info",
                    return_value=_windows_platform(),
                ),
                patch(
                    "setup_cli.installation.macos._bootstrap_ready",
                    return_value=True,
                ),
                patch(
                    "setup_cli.installation.macos._frontend_dependencies",
                    return_value=CheckResult("dependencies.frontend", "dependency", Status.PASS, "ok", required=True),
                ),
                patch(
                    "setup_cli.installation.macos._api_dependencies",
                    return_value=CheckResult("dependencies.api", "dependency", Status.PASS, "ok", required=True),
                ),
                patch.object(adapter, "_resolve_tool", return_value=fake_exe),
                patch.object(
                    adapter,
                    "_inspect_tool_for_action",
                    side_effect=lambda cid, _tool, _exe, _ctx, **_kwargs: CheckResult(
                        cid, "tool", Status.PASS, "ok", required=True, detected_version="10.33.0"
                    ),
                ),
            ):
                result = execute_installation(planning, context, adapter, auth)
            self.assertEqual(result.status, InstallationStatus.SUCCESS, result.action_results)
            self.assertTrue(result.installation_ready)
            self.assertEqual(result.exit_code, WizardExitCode.SUCCESS)

            # Embedding dimension mismatch fails and NEVER reports installation_ready=True
            class _WrongDimOllama(_PassOllama):
                def embedding_dimension(self, _ep: str, _model: str, _cancel=None) -> int:
                    return 1536

            bad_adapter = WindowsInstallerAdapter(
                configuration_manager=manager,
                configuration_preview=preview,
                planning_result=planning,
                authorization=auth,
                ollama_client=_WrongDimOllama(),
                platform_adapter=_StubWindowsPlatformAdapter(_windows_platform()),
                diagnostics=lambda _ctx: (_windows_platform(), report.checks),
            )
            with (
                patch(
                    "setup_cli.installation.executor._runtime_platform_info",
                    return_value=_windows_platform(),
                ),
                patch(
                    "setup_cli.installation.macos._bootstrap_ready",
                    return_value=True,
                ),
                patch(
                    "setup_cli.installation.macos._frontend_dependencies",
                    return_value=CheckResult("dependencies.frontend", "dependency", Status.PASS, "ok", required=True),
                ),
                patch(
                    "setup_cli.installation.macos._api_dependencies",
                    return_value=CheckResult("dependencies.api", "dependency", Status.PASS, "ok", required=True),
                ),
                patch.object(bad_adapter, "_resolve_tool", return_value=fake_exe),
                patch.object(
                    bad_adapter,
                    "_inspect_tool_for_action",
                    side_effect=lambda cid, _tool, _exe, _ctx, **_kwargs: CheckResult(
                        cid, "tool", Status.PASS, "ok", required=True, detected_version="10.33.0"
                    ),
                ),
            ):
                bad_result = execute_installation(planning, context, bad_adapter, auth)
            self.assertEqual(bad_result.status, InstallationStatus.FAILED)
            self.assertFalse(bad_result.installation_ready)
            self.assertEqual(bad_result.exit_code, WizardExitCode.FAILED)

    def test_doctor_runs_external_pnpm_js_handoff_via_node(self) -> None:
        from setup_cli.core.commands import CommandResult
        from setup_cli.deployments.local import run_diagnostics

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "repo"
            _make_repo(root, env_bytes=VALID_ENV.encode("utf-8"))
            external_dir = Path(tmp) / "roaming-npm"
            node_exe = external_dir / "node.exe"
            pnpm_js = external_dir / "node_modules" / "corepack" / "dist" / "pnpm.js"
            pnpm_js.parent.mkdir(parents=True)
            node_exe.write_bytes(b"MZ")
            node_exe.chmod(0o700)
            pnpm_js.write_text("#!/usr/bin/env node\nconsole.log('10.33.0');\n", encoding="utf-8")
            pnpm_js.chmod(0o700)

            context = ExecutionContext(root, node_path=node_exe, pnpm_path=pnpm_js)
            captured_cmds: list[list[str]] = []

            def fake_run(cmd, **_kwargs):
                captured_cmds.append(list(cmd))
                if len(cmd) >= 2 and str(pnpm_js) in cmd:
                    return CommandResult(
                        command=list(cmd), returncode=0, stdout="10.33.0\n", stderr=""
                    )
                return CommandResult(
                    command=list(cmd),
                    returncode=1,
                    stdout="",
                    stderr="",
                    error="not_found",
                )

            with patch("setup_cli.deployments.local.run_command", side_effect=fake_run):
                _plat, checks = run_diagnostics(
                    root,
                    platform_adapter=_StubWindowsPlatformAdapter(_windows_platform()),
                    execution_context=context,
                )
            pnpm_check = next(c for c in checks if c.check_id == "tool.pnpm")
            self.assertEqual(pnpm_check.status, Status.PASS, pnpm_check)
            self.assertEqual(pnpm_check.detected_version, "10.33.0")
            self.assertIn([str(node_exe), str(pnpm_js), "--version"], captured_cmds)


if __name__ == "__main__":
    unittest.main()
