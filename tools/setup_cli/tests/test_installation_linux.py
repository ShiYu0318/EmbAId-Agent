from __future__ import annotations

import hashlib
import io
import json
import os
import socket
import struct
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from setup_cli.core.models import CheckResult, DoctorReport, ProbeFailureReason, Status
from setup_cli.installation.command import InstallCommandResult
from setup_cli.installation.configuration import (
    ConfigurationManager,
    ConfigurationRequest,
)
from setup_cli.installation.context import (
    ExecutionContext,
    discover_repository_node,
    discover_repository_ollama,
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
from setup_cli.installation.linux import (
    LINUX_NODE_ARCHIVES,
    LINUX_OLLAMA_ARCHIVE,
    LINUX_UV_ARCHIVE,
    LinuxInstallerAdapter,
    _parse_proc_net_address,
    _proc_pid_listens_on,
    _safe_linux_api_sync_target,
    _validate_ollama_tar_listing,
)
from setup_cli.installation.models import (
    ActionResult,
    ActionStatus,
    ActionType,
    CancellationToken,
    ConditionEvidence,
    ConditionOutcome,
    ConfirmationType,
    ExecutablePathClass,
    InstallAction,
    InstallationStatus,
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
from setup_cli.platforms.linux import is_supported_linux_platform
from setup_cli.ui.wizard_terminal import RichWizardInteraction
from setup_cli.wizard_orchestrator import WizardOrchestrator

VALID_JWT = "a" * 48
VALID_ENV = (
    f"JWT_SECRET={VALID_JWT}\n"
    "DEFAULT_CHAT_PROVIDER=ollama\n"
    "DEFAULT_CHAT_MODEL=llama3\n"
    "DEFAULT_EMBEDDING_PROVIDER=ollama\n"
    "DEFAULT_EMBEDDING_MODEL=nomic-embed-text\n"
    "EMBEDDING_DIMENSIONS=768\n"
    "OLLAMA_BASE_URL=http://localhost:11434\n"
)
COMPLETE_ENV = VALID_ENV + "QUEUE_ENABLED=false\n"


def _make_repo(root: Path, *, nvmrc: str = "22", env_text: str | None = None) -> None:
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
    (root / "tools/setup_cli/uv.lock").write_text(
        "version = 1\npackage = []\n", encoding="utf-8"
    )
    if env_text is not None:
        (root / "apps/api/.env").write_text(env_text, encoding="utf-8")


def _linux_platform(
    *,
    distro: str = "ubuntu",
    version: str = "24.04",
    arch: str = "x86_64",
    wsl: bool = False,
    py_arch: str = "64bit",
    supported: bool = True,
) -> dict[str, str | bool]:
    return {
        "operating_system": "Linux",
        "os_release": "6.8.0-generic",
        "distribution": distro,
        "distribution_version": version,
        "distribution_name": f"{distro.title()} {version}",
        "architecture": arch,
        "python_architecture": py_arch,
        "python_version": "3.13.2",
        "wsl": wsl,
        "supported": supported,
    }


def _linux_doctor_report(
    platform_info: dict[str, str | bool] | None = None,
    **overrides: Status | CheckResult,
) -> DoctorReport:
    info = platform_info if platform_info is not None else _linux_platform()
    defaults: dict[str, CheckResult] = {
        "platform.support": CheckResult(
            "platform.support",
            "platform",
            Status.PASS if info.get("supported") else Status.WARNING,
            "Linux platform check",
            required=True,
            message_key=(
                "platform.supported.linux"
                if info.get("supported")
                else "platform.unsupported.linux"
            ),
        ),
        "tool.homebrew": CheckResult(
            "tool.homebrew",
            "tool",
            Status.SKIPPED,
            "Homebrew is not applicable on Linux; check skipped.",
            required=False,
            message_key="tool.homebrew.not_applicable",
            message_params={"tool": "Homebrew"},
        ),
        "tool.node": CheckResult(
            "tool.node",
            "tool",
            Status.PASS,
            "ok",
            required=True,
            detected_version="22.24.0",
            required_version=">=20",
            message_key="tool.available",
            message_params={"tool": "Node.js"},
        ),
        "tool.pnpm": CheckResult(
            "tool.pnpm",
            "tool",
            Status.PASS,
            "ok",
            required=True,
            detected_version="10.33.0",
            required_version="==10.33.0",
            message_key="tool.available",
            message_params={"tool": "pnpm"},
        ),
        "tool.uv": CheckResult(
            "tool.uv",
            "tool",
            Status.PASS,
            "ok",
            required=True,
            detected_version="0.13.13",
            message_key="tool.available",
            message_params={"tool": "uv"},
        ),
        "tool.python": CheckResult(
            "tool.python",
            "tool",
            Status.PASS,
            "ok",
            required=True,
            detected_version="3.13.2",
            required_version=">=3.13",
            message_key="tool.available",
            message_params={"tool": "Python"},
        ),
        "dependencies.frontend": CheckResult(
            "dependencies.frontend", "dependency", Status.PASS, "ok", required=True
        ),
        "dependencies.api": CheckResult(
            "dependencies.api", "dependency", Status.PASS, "ok", required=True
        ),
        "config.env": CheckResult(
            "config.env", "configuration", Status.PASS, "ok", required=False
        ),
        "config.required": CheckResult(
            "config.required",
            "configuration",
            Status.PASS,
            "ok",
            required=True,
            configuration_sources=("dotenv",),
        ),
        "config.provider": CheckResult(
            "config.provider",
            "configuration",
            Status.PASS,
            "ok",
            required=True,
            configuration_sources=("dotenv",),
        ),
        "ollama.installed": CheckResult(
            "ollama.installed",
            "provider",
            Status.PASS,
            "ok",
            required=True,
            detected_version="0.40.22",
            message_key="ollama.installation.available",
        ),
        "ollama.service": CheckResult(
            "ollama.service", "service", Status.PASS, "ok", required=False
        ),
        "ollama.chat_model": CheckResult(
            "ollama.chat_model",
            "provider",
            Status.PASS,
            "ok",
            required=True,
            model_name="llama3",
        ),
        "ollama.embedding_model": CheckResult(
            "ollama.embedding_model",
            "provider",
            Status.PASS,
            "ok",
            required=True,
            model_name="nomic-embed-text",
        ),
        "service.api": CheckResult(
            "service.api", "service", Status.WARNING, "stopped", required=False
        ),
        "service.frontend": CheckResult(
            "service.frontend", "service", Status.WARNING, "stopped", required=False
        ),
    }
    for check_id, value in overrides.items():
        if isinstance(value, CheckResult):
            defaults[check_id] = value
        else:
            base = defaults[check_id]
            defaults[check_id] = CheckResult(
                base.check_id,
                base.category,
                value,
                base.message,
                required=base.required,
                detected_version=base.detected_version if value == Status.PASS else None,
                required_version=base.required_version,
                model_name=base.model_name,
                message_key=base.message_key,
                configuration_sources=base.configuration_sources,
            )
    return DoctorReport(info, [defaults[cid] for cid in CHECK_IDS])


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


def _missing_facts() -> ConfigurationFacts:
    return ConfigurationFacts(
        state=ConfigurationState.MISSING,
        jwt_secret_validated=None,
        jwt_secret_present=False,
        jwt_secret_empty=False,
        jwt_secret_from_environment=False,
        config_file_exists=False,
        configuration_sources=("missing",),
    )


class FakeLinuxPlatformAdapter:
    def __init__(self, details: dict[str, str | bool]) -> None:
        self._details = details

    def identify(self) -> tuple[dict[str, str | bool], CheckResult]:
        supported = bool(self._details.get("supported"))
        return dict(self._details), CheckResult(
            "platform.support",
            "platform",
            Status.PASS if supported else Status.WARNING,
            "Linux check",
            required=True,
            message_key=(
                "platform.supported.linux"
                if supported
                else "platform.unsupported.linux"
            ),
        )


def _build_uv_tar_gz(
    dest: Path,
    *,
    prefix: str = "uv-x86_64-unknown-linux-gnu",
    uv_bytes: bytes = b"#!/bin/sh\necho 'uv 0.13.13'\n",
    uv_mode: int = 0o755,
    extra_member: tarfile.TarInfo | None = None,
) -> str:
    with tarfile.open(dest, "w:gz") as tf:
        root_dir = tarfile.TarInfo(prefix)
        root_dir.type = tarfile.DIRTYPE
        root_dir.mode = 0o755
        tf.addfile(root_dir)

        uv_info = tarfile.TarInfo(f"{prefix}/uv")
        uv_info.size = len(uv_bytes)
        uv_info.mode = uv_mode
        tf.addfile(uv_info, io.BytesIO(uv_bytes))

        if extra_member is not None:
            tf.addfile(extra_member)
    return hashlib.sha256(dest.read_bytes()).hexdigest()


def _build_node_tar_gz(
    dest: Path,
    *,
    prefix: str = "node-v22.24.0-linux-x64",
    node_bytes: bytes = b"#!/bin/sh\necho 'v22.24.0'\n",
    npm_bytes: bytes = b"#!/usr/bin/env node\n",
    bad_symlink: tuple[str, str] | None = None,
) -> str:
    with tarfile.open(dest, "w:gz") as tf:
        for d in (prefix, f"{prefix}/bin", f"{prefix}/lib/node_modules/npm/bin"):
            di = tarfile.TarInfo(d)
            di.type = tarfile.DIRTYPE
            di.mode = 0o755
            tf.addfile(di)

        node_info = tarfile.TarInfo(f"{prefix}/bin/node")
        node_info.size = len(node_bytes)
        node_info.mode = 0o755
        tf.addfile(node_info, io.BytesIO(node_bytes))

        npm_cli = tarfile.TarInfo(f"{prefix}/lib/node_modules/npm/bin/npm-cli.js")
        npm_cli.size = len(npm_bytes)
        npm_cli.mode = 0o755
        tf.addfile(npm_cli, io.BytesIO(npm_bytes))

        npm_link = tarfile.TarInfo(f"{prefix}/bin/npm")
        npm_link.type = tarfile.SYMTYPE
        npm_link.linkname = "../lib/node_modules/npm/bin/npm-cli.js"
        tf.addfile(npm_link)

        if bad_symlink is not None:
            bad = tarfile.TarInfo(bad_symlink[0])
            bad.type = tarfile.SYMTYPE
            bad.linkname = bad_symlink[1]
            tf.addfile(bad)
    return hashlib.sha256(dest.read_bytes()).hexdigest()


class LinuxPlatformSupportTests(unittest.TestCase):
    def test_supported_and_unsupported_linux_profiles(self) -> None:
        for distro, version, arch in (
            ("debian", "12", "x86_64"),
            ("debian", "13", "amd64"),
            ("ubuntu", "22.04", "x86_64"),
            ("ubuntu", "24.04", "x86_64"),
        ):
            self.assertTrue(
                is_supported_linux_platform(
                    _linux_platform(distro=distro, version=version, arch=arch)
                )
            )
        for bad in (
            _linux_platform(distro="ubuntu", version="23.10"),
            _linux_platform(distro="debian", version="11"),
            _linux_platform(distro="fedora", version="41"),
            _linux_platform(distro="arch", version="rolling"),
            _linux_platform(arch="aarch64"),
            _linux_platform(wsl=True),
            _linux_platform(py_arch="32bit"),
            _linux_platform(supported=False),
            {"operating_system": "Windows", "architecture": "amd64", "supported": True},
        ):
            self.assertFalse(is_supported_linux_platform(bad))

    def test_planner_distinguishes_doctor_windows_from_wizard_linux_support(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _make_repo(root)
            unsupported_platform = {
                "operating_system": "Windows",
                "os_release": "2022Server",
                "architecture": "amd64",
                "python_architecture": "64bit",
                "supported": True,
            }
            report = _linux_doctor_report(unsupported_platform)
            result = plan_installation(
                report,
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
            self.assertIn(
                "unsupported_platform", {issue.code for issue in result.issues}
            )

    def test_installer_adapter_factory_selects_by_platform(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _make_repo(root)
            linux_plan = plan_installation(
                _linux_doctor_report(),
                root,
                PlannerOptions(
                    mode=SetupMode.QUICK,
                    configuration=_valid_facts(),
                    widget_bundle_present=True,
                    bootstrap_ready=True,
                ),
            )
            self.assertTrue(linux_plan.is_executable)
            self.assertIsInstance(
                default_installer_adapter(planning_result=linux_plan),
                LinuxInstallerAdapter,
            )

            darwin_report = _linux_doctor_report(
                {"operating_system": "Darwin", "architecture": "arm64", "supported": True}
            )
            darwin_plan = plan_installation(
                darwin_report,
                root,
                PlannerOptions(
                    mode=SetupMode.QUICK,
                    configuration=_valid_facts(),
                    widget_bundle_present=True,
                    bootstrap_ready=True,
                ),
            )
            from setup_cli.installation.macos import MacOSInstallerAdapter

            adapter = default_installer_adapter(planning_result=darwin_plan)
            self.assertIs(type(adapter), MacOSInstallerAdapter)

            with patch(
                "setup_cli.installation.factory.platform.system",
                return_value="FreeBSD",
            ):
                unsupported = default_installer_adapter()
                self.assertIsInstance(unsupported, UnsupportedInstallerAdapter)
                self.assertFalse(unsupported.supports({"operating_system": "FreeBSD"}))


class LinuxPlannerTests(unittest.TestCase):
    def test_clean_linux_quick_plan_skips_homebrew_and_orders_uv_before_python(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _make_repo(root)
            report = _linux_doctor_report(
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
                    configuration=_missing_facts(),
                    prepare_temporary_ollama=True,
                    widget_bundle_present=False,
                    bootstrap_ready=True,
                ),
            )
            self.assertTrue(result.is_executable, result.blocking_issues)
            actions = {a.action_id: a for a in result.plan.actions}
            self.assertIn("homebrew.skip", actions)
            self.assertEqual(actions["homebrew.skip"].action_type, ActionType.SKIP)
            self.assertNotIn("homebrew.install", actions)
            self.assertIn("ollama.install", actions)
            self.assertEqual(
                actions["ollama.install"].confirmation_type, ConfirmationType.INDIVIDUAL
            )
            self.assertIn("uv.install", actions["api_python.install"].depends_on)
            self.assertIn("node.install", actions["pnpm.install"].depends_on)

    def test_custom_linux_api_python_without_uv_is_blocked(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _make_repo(root)
            report = _linux_doctor_report(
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
                "api_python_uv_gate_missing", {i.code for i in result.blocking_issues}
            )

    def test_linux_never_plans_homebrew_install_even_if_requested(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _make_repo(root)
            result = plan_installation(
                _linux_doctor_report(),
                root,
                PlannerOptions(
                    mode=SetupMode.CUSTOM,
                    install_homebrew=True,
                    configuration=_valid_facts(),
                    widget_bundle_present=True,
                    bootstrap_ready=True,
                ),
            )
            action_ids = {a.action_id for a in result.plan.actions}
            self.assertNotIn("homebrew.install", action_ids)
            self.assertIn("homebrew.skip", action_ids)


class LinuxInstallerAdapterTests(unittest.TestCase):
    def _adapter(
        self,
        runner=None,
        *,
        platform_info: dict[str, str | bool] | None = None,
        proc_root: Path | None = None,
        ollama_client=None,
    ) -> LinuxInstallerAdapter:
        return LinuxInstallerAdapter(
            runner=runner,
            platform_adapter=FakeLinuxPlatformAdapter(
                platform_info or _linux_platform()
            ),
            proc_root=proc_root,
            ollama_client=ollama_client,
        )

    def test_supports_checks_live_linux_host_and_rejects_homebrew_actions(self) -> None:
        adapter = self._adapter()
        self.assertTrue(adapter.supports(_linux_platform()))
        self.assertFalse(adapter.supports(_linux_platform(wsl=True)))
        self.assertFalse(adapter.supports(_linux_platform(distro="fedora", version="41")))
        self.assertFalse(
            self._adapter(platform_info=_linux_platform(wsl=True, supported=False)).supports(
                _linux_platform()
            )
        )
        brew_install = InstallAction(
            "homebrew.install",
            ActionType.INSTALL,
            ("tool.homebrew",),
            (),
            False,
            ConfirmationType.INDIVIDUAL,
            True,
            "planner.action.install",
        )
        brew_reuse = InstallAction(
            "homebrew.reuse",
            ActionType.REUSE,
            ("tool.homebrew",),
            (),
            False,
            ConfirmationType.PLAN,
            False,
            "planner.action.reuse",
        )
        self.assertFalse(adapter.supports_action(brew_install))
        self.assertFalse(adapter.supports_action(brew_reuse))

    @unittest.skipUnless(os.name == "posix", "Linux uv installation requires POSIX executable modes")
    def test_uv_install_verifies_checksum_extracts_and_cleans_staging(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            root = base / "repo"
            _make_repo(root)
            archive = base / "uv.tar.gz"
            checksum = _build_uv_tar_gz(archive)
            ctx = ExecutionContext(root)

            class Runner:
                def __init__(self) -> None:
                    self.calls = []

                def run(self, executable, args, context, *, cwd, cancellation, **kwargs):
                    self.calls.append((executable, args))
                    out = Path(args[args.index("--output") + 1])
                    out.write_bytes(archive.read_bytes())
                    return InstallCommandResult(0)

            runner = Runner()
            adapter = self._adapter(runner)
            uv_action = InstallAction(
                "uv.install",
                ActionType.INSTALL,
                ("tool.uv",),
                (),
                True,
                ConfirmationType.INDIVIDUAL,
                False,
                "planner.action.install",
            )
            fake_archive = type(LINUX_UV_ARCHIVE)(
                version=LINUX_UV_ARCHIVE.version,
                url=LINUX_UV_ARCHIVE.url,
                archive_name=LINUX_UV_ARCHIVE.archive_name,
                sha256=checksum,
                max_bytes=LINUX_UV_ARCHIVE.max_bytes,
                top_level_dir=LINUX_UV_ARCHIVE.top_level_dir,
            )
            with (
                patch("setup_cli.installation.linux.LINUX_UV_ARCHIVE", fake_archive),
                patch(
                    "setup_cli.installation.linux._find_system_binary",
                    return_value=Path("/usr/bin/curl"),
                ),
                patch(
                    "setup_cli.installation.macos._inspect_tool",
                    return_value=CheckResult("tool.uv", "tool", Status.FAIL, "missing"),
                ),
                patch(
                    "setup_cli.installation.linux._inspect_tool",
                    return_value=CheckResult(
                        "tool.uv",
                        "tool",
                        Status.PASS,
                        "ok",
                        detected_version="0.13.13",
                    ),
                ),
            ):
                result = adapter.execute(
                    uv_action,
                    ctx,
                    cancellation=CancellationToken(),
                    prior_results=(),
                    owned_resources=(),
                    register_owned_resource=lambda _h: None,
                )
            self.assertEqual(result.status, ActionStatus.SUCCESS)
            self.assertIsNotNone(result.context_update)
            expected_bin = root / ".setup/runtimes/uv/uv"
            self.assertEqual(result.context_update.executable, expected_bin)
            self.assertTrue(expected_bin.is_file())
            self.assertEqual(discover_repository_uv(root), expected_bin)
            # First curl flag must be -q for curlrc isolation
            self.assertEqual(runner.calls[0][1][0], "-q")
            # Staging directories must be cleaned up
            self.assertEqual(list((root / ".setup").glob(".install-uv-*")), [])

    def test_uv_install_rejects_checksum_mismatch_and_cleans_staging(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            root = base / "repo"
            _make_repo(root)
            archive = base / "uv.tar.gz"
            _build_uv_tar_gz(archive)
            ctx = ExecutionContext(root)

            class Runner:
                def run(self, executable, args, context, *, cwd, cancellation, **kwargs):
                    out = Path(args[args.index("--output") + 1])
                    out.write_bytes(archive.read_bytes())
                    return InstallCommandResult(0)

            adapter = self._adapter(Runner())
            uv_action = InstallAction(
                "uv.install",
                ActionType.INSTALL,
                ("tool.uv",),
                (),
                True,
                ConfirmationType.INDIVIDUAL,
                False,
                "planner.action.install",
            )
            with (
                patch(
                    "setup_cli.installation.linux._find_system_binary",
                    return_value=Path("/usr/bin/curl"),
                ),
                patch(
                    "setup_cli.installation.macos._inspect_tool",
                    return_value=CheckResult("tool.uv", "tool", Status.FAIL, "missing"),
                ),
            ):
                result = adapter.execute(
                    uv_action,
                    ctx,
                    cancellation=CancellationToken(),
                    prior_results=(),
                    owned_resources=(),
                    register_owned_resource=lambda _h: None,
                )
            self.assertEqual(result.status, ActionStatus.FAILED)
            self.assertEqual(result.error_code, "installer.checksum_mismatch")
            self.assertFalse((root / ".setup/runtimes/uv/uv").exists())
            self.assertEqual(list((root / ".setup").glob(".install-uv-*")), [])

    @unittest.skipUnless(os.name == "posix", "Linux tar symlink extraction requires POSIX")
    def test_node_install_publishes_runtime_and_rejects_escaping_symlink(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            root = base / "repo"
            _make_repo(root, nvmrc="22")
            good_arc = base / "node-good.tar.gz"
            good_sha = _build_node_tar_gz(good_arc)
            bad_arc = base / "node-bad.tar.gz"
            bad_sha = _build_node_tar_gz(
                bad_arc,
                bad_symlink=("node-v22.24.0-linux-x64/bin/evil", "../../../../etc/passwd"),
            )
            ctx = ExecutionContext(root)
            node_action = InstallAction(
                "node.install",
                ActionType.INSTALL,
                ("tool.node",),
                (),
                True,
                ConfirmationType.INDIVIDUAL,
                False,
                "planner.action.install",
                description_params={"required_version": ">=20", "preferred_version": "22"},
            )

            # 1) Escaping symlink archive is rejected
            class BadRunner:
                def run(self, executable, args, context, *, cwd, cancellation, **kwargs):
                    Path(args[args.index("--output") + 1]).write_bytes(bad_arc.read_bytes())
                    return InstallCommandResult(0)

            bad_pinned = {
                "22": type(LINUX_NODE_ARCHIVES["22"])(
                    version="22.24.0",
                    url=LINUX_NODE_ARCHIVES["22"].url,
                    archive_name=LINUX_NODE_ARCHIVES["22"].archive_name,
                    sha256=bad_sha,
                    max_bytes=LINUX_NODE_ARCHIVES["22"].max_bytes,
                    top_level_dir="node-v22.24.0-linux-x64",
                )
            }
            with (
                patch("setup_cli.installation.linux.LINUX_NODE_ARCHIVES", bad_pinned),
                patch(
                    "setup_cli.installation.linux._find_system_binary",
                    return_value=Path("/usr/bin/curl"),
                ),
                patch(
                    "setup_cli.installation.macos._inspect_tool",
                    return_value=CheckResult("tool.node", "tool", Status.FAIL, "missing"),
                ),
            ):
                bad_result = self._adapter(BadRunner()).execute(
                    node_action,
                    ctx,
                    cancellation=CancellationToken(),
                    prior_results=(),
                    owned_resources=(),
                    register_owned_resource=lambda _h: None,
                )
            self.assertEqual(bad_result.status, ActionStatus.FAILED)
            self.assertEqual(bad_result.error_code, "installer.archive_invalid")
            self.assertFalse((root / ".setup/runtimes/node").exists())

            # 2) Valid archive publishes cleanly and is discoverable
            class GoodRunner:
                def run(self, executable, args, context, *, cwd, cancellation, **kwargs):
                    Path(args[args.index("--output") + 1]).write_bytes(good_arc.read_bytes())
                    return InstallCommandResult(0)

            good_pinned = {
                "22": type(LINUX_NODE_ARCHIVES["22"])(
                    version="22.24.0",
                    url=LINUX_NODE_ARCHIVES["22"].url,
                    archive_name=LINUX_NODE_ARCHIVES["22"].archive_name,
                    sha256=good_sha,
                    max_bytes=LINUX_NODE_ARCHIVES["22"].max_bytes,
                    top_level_dir="node-v22.24.0-linux-x64",
                )
            }
            with (
                patch("setup_cli.installation.linux.LINUX_NODE_ARCHIVES", good_pinned),
                patch(
                    "setup_cli.installation.linux._find_system_binary",
                    return_value=Path("/usr/bin/curl"),
                ),
                patch(
                    "setup_cli.installation.macos._inspect_tool",
                    return_value=CheckResult("tool.node", "tool", Status.FAIL, "missing"),
                ),
                patch(
                    "setup_cli.installation.linux._inspect_tool",
                    return_value=CheckResult(
                        "tool.node",
                        "tool",
                        Status.PASS,
                        "ok",
                        detected_version="22.24.0",
                    ),
                ),
            ):
                ok_result = self._adapter(GoodRunner()).execute(
                    node_action,
                    ctx,
                    cancellation=CancellationToken(),
                    prior_results=(),
                    owned_resources=(),
                    register_owned_resource=lambda _h: None,
                )
            self.assertEqual(ok_result.status, ActionStatus.SUCCESS)
            expected_node = root / ".setup/runtimes/node/bin/node"
            self.assertEqual(ok_result.context_update.executable, expected_node)
            self.assertEqual(discover_repository_node(root), expected_node)
            self.assertEqual(list((root / ".setup").glob(".install-node-*")), [])

    @unittest.skipUnless(os.name == "posix", "Linux tar symlink extraction requires POSIX")
    def test_node_install_attaches_post_install_diagnostic_on_preference_mismatch(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            root = base / "repo"
            _make_repo(root, nvmrc="22")
            good_arc = base / "node-good.tar.gz"
            good_sha = _build_node_tar_gz(good_arc)
            ctx = ExecutionContext(root)
            node_action = InstallAction(
                "node.install",
                ActionType.INSTALL,
                ("tool.node",),
                (),
                True,
                ConfirmationType.INDIVIDUAL,
                False,
                "planner.action.install",
                description_params={"required_version": ">=20", "preferred_version": "22"},
            )

            class GoodRunner:
                def run(self, executable, args, context, *, cwd, cancellation, **kwargs):
                    Path(args[args.index("--output") + 1]).write_bytes(good_arc.read_bytes())
                    return InstallCommandResult(0)

            good_pinned = {
                "22": type(LINUX_NODE_ARCHIVES["22"])(
                    version="22.24.0",
                    url=LINUX_NODE_ARCHIVES["22"].url,
                    archive_name=LINUX_NODE_ARCHIVES["22"].archive_name,
                    sha256=good_sha,
                    max_bytes=LINUX_NODE_ARCHIVES["22"].max_bytes,
                    top_level_dir="node-v22.24.0-linux-x64",
                )
            }
            with (
                patch("setup_cli.installation.linux.LINUX_NODE_ARCHIVES", good_pinned),
                patch(
                    "setup_cli.installation.linux._find_system_binary",
                    return_value=Path("/usr/bin/curl"),
                ),
                patch(
                    "setup_cli.installation.macos._inspect_tool",
                    return_value=CheckResult("tool.node", "tool", Status.FAIL, "missing"),
                ),
                patch(
                    "setup_cli.installation.linux._inspect_tool",
                    return_value=CheckResult(
                        "tool.node",
                        "tool",
                        Status.PASS,
                        "ok",
                        detected_version="20.20.2",
                        message_key="tool.available",
                    ),
                ),
            ):
                result = self._adapter(GoodRunner()).execute(
                    node_action,
                    ctx,
                    cancellation=CancellationToken(),
                    prior_results=(),
                    owned_resources=(),
                    register_owned_resource=lambda _h: None,
                )
            self.assertEqual(result.status, ActionStatus.FAILED)
            self.assertEqual(
                result.error_code, "installer.post_install_validation_failed"
            )
            self.assertIsNotNone(result.post_install_diagnostic)
            self.assertEqual(
                result.post_install_diagnostic.failure_reason,
                ProbeFailureReason.PREFERENCE_MISMATCH,
            )
            self.assertEqual(
                result.post_install_diagnostic.executable_path_class,
                ExecutablePathClass.OTHER,
            )

    def test_api_python_install_uses_uv_managed_dir_without_touching_system_python(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            root = base / "repo"
            _make_repo(root)
            fake_uv = base / "uv"
            fake_uv.write_text("#!/bin/sh\necho 'uv 0.13.13'\n", encoding="utf-8")
            fake_uv.chmod(0o755)
            ctx = ExecutionContext(root, uv_path=fake_uv)
            managed_py = root / ".setup/python/cpython-3.13.2/bin/python3.13"

            class Runner:
                def __init__(self) -> None:
                    self.calls = []
                    self.envs = []

                def run(self, executable, args, context, *, cwd, cancellation, **kwargs):
                    self.calls.append((executable, args))
                    self.envs.append(kwargs.get("extra_environment"))
                    if args[:2] == ("python", "install"):
                        managed_py.parent.mkdir(parents=True, exist_ok=True)
                        managed_py.write_text("#!/bin/sh\necho 'Python 3.13.2'\n")
                        managed_py.chmod(0o755)
                        return InstallCommandResult(0)
                    if args[:2] == ("python", "find"):
                        return InstallCommandResult(0, f"{managed_py}\n")
                    return InstallCommandResult(1)

            runner = Runner()
            py_action = InstallAction(
                "api_python.install",
                ActionType.INSTALL,
                ("tool.python",),
                (),
                True,
                ConfirmationType.INDIVIDUAL,
                False,
                "planner.action.install",
                description_params={"required_version": ">=3.13"},
            )
            with (
                patch(
                    "setup_cli.installation.macos._inspect_tool",
                    return_value=CheckResult(
                        "tool.python", "tool", Status.FAIL, "old"
                    ),
                ),
                patch(
                    "setup_cli.installation.linux._inspect_tool",
                    side_effect=[
                        CheckResult(
                            "tool.uv", "tool", Status.PASS, "ok", detected_version="0.13.13"
                        ),
                        CheckResult(
                            "tool.python",
                            "tool",
                            Status.PASS,
                            "ok",
                            detected_version="3.13.2",
                        ),
                    ],
                ),
            ):
                result = self._adapter(runner).execute(
                    py_action,
                    ctx,
                    cancellation=CancellationToken(),
                    prior_results=(),
                    owned_resources=(),
                    register_owned_resource=lambda _h: None,
                )
            self.assertEqual(result.status, ActionStatus.SUCCESS)
            self.assertEqual(result.context_update.executable, managed_py.resolve())
            self.assertEqual(
                runner.envs[0]["UV_PYTHON_INSTALL_DIR"], str(root / ".setup/python")
            )
            self.assertEqual(runner.envs[1]["UV_PYTHON_DOWNLOADS"], "never")

    def test_ollama_install_validates_listing_and_publishes_runtime(self) -> None:
        self.assertTrue(
            _validate_ollama_tar_listing(
                "drwxr-xr-x 0/0 0 2026-12-11 08:00 bin/\n"
                "-rwxr-xr-x 0/0 123 2026-12-11 08:00 bin/ollama\n"
                "lrwxrwxrwx 0/0 0 2026-12-11 08:00 lib/ollama/libggml.so -> libggml.so.1\n"
            )
        )
        self.assertFalse(
            _validate_ollama_tar_listing(
                "-rwxr-xr-x 0/0 123 2026-12-11 08:00 ../escape/ollama\n"
            )
        )
        self.assertFalse(
            _validate_ollama_tar_listing(
                "lrwxrwxrwx 0/0 0 2026-12-11 08:00 lib/ollama/bad.so -> /etc/passwd\n"
                "-rwxr-xr-x 0/0 123 2026-12-11 08:00 bin/ollama\n"
            )
        )
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            root = base / "repo"
            _make_repo(root)
            payload = b"synthetic-zst-ollama"
            sha = hashlib.sha256(payload).hexdigest()
            ctx = ExecutionContext(root)

            class Runner:
                def run(self, executable, args, context, *, cwd, cancellation, **kwargs):
                    if executable.name == "curl":
                        Path(args[args.index("--output") + 1]).write_bytes(payload)
                        return InstallCommandResult(0)
                    if "-tvf" in args:
                        return InstallCommandResult(
                            0, "-rwxr-xr-x 0/0 10 2026-12-11 08:00 bin/ollama\n"
                        )
                    if "-xf" in args:
                        dest = Path(args[args.index("-C") + 1])
                        (dest / "bin").mkdir(parents=True, exist_ok=True)
                        b = dest / "bin/ollama"
                        b.write_text("#!/bin/sh\necho 'ollama version is 0.40.22'\n")
                        b.chmod(0o755)
                        return InstallCommandResult(0)
                    return InstallCommandResult(1)

            fake_ollama = type(LINUX_OLLAMA_ARCHIVE)(
                version=LINUX_OLLAMA_ARCHIVE.version,
                url=LINUX_OLLAMA_ARCHIVE.url,
                archive_name=LINUX_OLLAMA_ARCHIVE.archive_name,
                sha256=sha,
                max_bytes=LINUX_OLLAMA_ARCHIVE.max_bytes,
                top_level_dir=None,
            )
            action = InstallAction(
                "ollama.install",
                ActionType.INSTALL,
                ("ollama.installed",),
                (),
                True,
                ConfirmationType.INDIVIDUAL,
                False,
                "planner.action.install",
            )
            with (
                patch("setup_cli.installation.linux.LINUX_OLLAMA_ARCHIVE", fake_ollama),
                patch(
                    "setup_cli.installation.linux._find_system_binary",
                    side_effect=lambda name, _ctx: Path(f"/usr/bin/{name}"),
                ),
                patch(
                    "setup_cli.installation.macos._inspect_tool",
                    return_value=CheckResult(
                        "ollama.installed", "provider", Status.FAIL, "missing"
                    ),
                ),
                patch(
                    "setup_cli.installation.linux._inspect_tool",
                    return_value=CheckResult(
                        "ollama.installed",
                        "provider",
                        Status.PASS,
                        "ok",
                        detected_version="0.40.22",
                    ),
                ),
            ):
                result = self._adapter(Runner()).execute(
                    action,
                    ctx,
                    cancellation=CancellationToken(),
                    prior_results=(),
                    owned_resources=(),
                    register_owned_resource=lambda _h: None,
                )
            self.assertEqual(result.status, ActionStatus.SUCCESS)
            expected = root / ".setup/runtimes/ollama/bin/ollama"
            self.assertEqual(result.context_update.executable, expected)
            self.assertEqual(discover_repository_ollama(root), expected)

    def test_linux_api_sync_target_accepts_lib64_symlink(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _make_repo(root)
            venv = root / "apps/api/.venv"
            (venv / "bin").mkdir(parents=True)
            (venv / "lib/python3.13/site-packages").mkdir(parents=True)
            (venv / "lib64").symlink_to("lib")
            (venv / "pyvenv.cfg").write_text("home = /usr/bin\n", encoding="utf-8")
            py = venv / "bin/python"
            py.write_text("py", encoding="utf-8")
            py.chmod(0o755)
            self.assertTrue(_safe_linux_api_sync_target(root, venv))

            # Escaping lib64 symlink must be rejected
            (venv / "lib64").unlink()
            (venv / "lib64").symlink_to("/tmp")
            self.assertFalse(_safe_linux_api_sync_target(root, venv))


class LinuxProcSocketOwnershipTests(unittest.TestCase):
    def test_synthetic_proc_ipv4_ipv6_and_wildcard_rejection(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            proc = Path(tmp)
            (proc / "1234/fd").mkdir(parents=True)
            (proc / "net").mkdir(parents=True)
            (proc / "1234/fd/3").symlink_to("socket:[99999]")
            (proc / "1234/fd/4").symlink_to("socket:[88888]")

            loopback_v4_hex = f"{struct.unpack('=I', socket.inet_pton(socket.AF_INET, '127.0.0.1'))[0]:08X}"
            wildcard_v4_hex = "00000000"
            port_hex = f"{11434:04X}"
            (proc / "net/tcp").write_text(
                "  sl  local_address rem_address   st tx_queue rx_queue tr tm->when retrnsmt   uid  timeout inode\n"
                f"   0: {loopback_v4_hex}:{port_hex} 00000000:0000 0A 00000000:00000000 00:00000000 00000000  1000        0 99999 1\n"
                f"   1: {wildcard_v4_hex}:2C5A 00000000:0000 0A 00000000:00000000 00:00000000 00000000  1000        0 88888 1\n",
                encoding="ascii",
            )
            words = struct.unpack("=4I", socket.inet_pton(socket.AF_INET6, "::1"))
            loopback_v6_hex = "".join(f"{w:08X}" for w in words)
            (proc / "net/tcp6").write_text(
                "  sl  local_address rem_address   st tx_queue rx_queue tr tm->when retrnsmt   uid  timeout inode\n"
                f"   0: {loopback_v6_hex}:{port_hex} {'0'*32}:0000 0A 00000000:00000000 00:00000000 00000000  1000        0 99999 1\n",
                encoding="ascii",
            )
            import ipaddress

            self.assertTrue(
                _proc_pid_listens_on(
                    proc, 1234, ipaddress.IPv4Address("127.0.0.1"), 11434
                )
            )
            self.assertTrue(
                _proc_pid_listens_on(
                    proc, 1234, ipaddress.IPv6Address("::1"), 11434
                )
            )
            # Wildcard listener must NOT match 127.0.0.1
            self.assertFalse(
                _proc_pid_listens_on(
                    proc, 1234, ipaddress.IPv4Address("127.0.0.1"), 0x2C5A
                )
            )
            # Wrong PID must NOT match
            self.assertFalse(
                _proc_pid_listens_on(
                    proc, 5678, ipaddress.IPv4Address("127.0.0.1"), 11434
                )
            )

    @unittest.skipUnless(sys.platform == "linux", "Requires real Linux /proc")
    def test_real_linux_proc_socket_ownership(self) -> None:
        import ipaddress

        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            sock.bind(("127.0.0.1", 0))
            sock.listen(1)
            port = sock.getsockname()[1]
            self.assertTrue(
                _proc_pid_listens_on(
                    Path("/proc"),
                    os.getpid(),
                    ipaddress.IPv4Address("127.0.0.1"),
                    port,
                )
            )
            self.assertFalse(
                _proc_pid_listens_on(
                    Path("/proc"),
                    os.getpid(),
                    ipaddress.IPv4Address("127.0.0.1"),
                    port + 1 if port < 65535 else port - 1,
                )
            )
        finally:
            sock.close()


class LinuxConfigurationOwnershipTests(unittest.TestCase):
    @unittest.skipUnless(hasattr(os, "geteuid"), "POSIX UID check")
    def test_foreign_owned_env_file_is_blocked(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _make_repo(root, env_text=VALID_ENV)
            ctx = ExecutionContext(root)
            manager = ConfigurationManager(ctx, environ={})
            foreign_uid = os.geteuid() + 1000
            with patch(
                "setup_cli.installation.configuration.os.geteuid",
                return_value=foreign_uid,
            ):
                inspection = manager.inspect()
                preview = manager.preview(
                    ConfigurationRequest(
                        chat_model="llama3",
                        embedding_model="nomic-embed-text",
                        embedding_dimension=768,
                    )
                )
            self.assertEqual(inspection.facts.state, ConfigurationState.UNKNOWN)
            self.assertTrue(preview.blocked)


class LinuxEndToEndWizardTests(unittest.TestCase):
    def test_linux_plan_display_uses_linux_note_instead_of_homebrew_warning(self) -> None:
        from rich.console import Console

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _make_repo(root)
            report = _linux_doctor_report(**{"tool.node": Status.FAIL, "tool.pnpm": Status.FAIL})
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
            for lang, expected_fragment, forbidden_fragment in (
                ("en", ".setup directory without sudo", "Homebrew installation may change"),
                ("zh-TW", "不使用 sudo", "Homebrew 安裝可能變更"),
            ):
                buf = io.StringIO()
                ui = RichWizardInteraction(Console(file=buf, width=120))
                ui.show_plan(planning, lang, preview=None)
                rendered = buf.getvalue()
                self.assertIn(expected_fragment, rendered)
                self.assertNotIn(forbidden_fragment, rendered)

    def test_executor_accepts_native_linux_plan_and_rejects_wsl_live_host(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _make_repo(root, env_text=VALID_ENV)
            widget = root / "apps/widget/dist/widget.js"
            widget.write_text("console.log('ok');", encoding="utf-8")
            ctx = ExecutionContext(root)
            manager = ConfigurationManager(ctx, environ={})
            facts = manager.inspect().facts
            report = _linux_doctor_report()
            planning = plan_installation(
                report,
                root,
                PlannerOptions(
                    mode=SetupMode.QUICK,
                    configuration=facts,
                    widget_bundle_present=True,
                    bootstrap_ready=True,
                ),
            )
            self.assertTrue(planning.is_executable)
            preview = manager.preview(
                ConfigurationRequest(
                    chat_model="llama3",
                    embedding_model="nomic-embed-text",
                    embedding_dimension=768,
                    ollama_base_url="http://localhost:11434",
                )
            )
            auth = ExecutionAuthorization(
                planning_fingerprint(planning, ctx),
                True,
                frozenset(
                    a.action_id
                    for a in planning.plan.actions
                    if a.confirmation_type == ConfirmationType.INDIVIDUAL
                ),
                frozenset({("config.reuse", preview.snapshot_id)}),
            )

            # Live WSL host must be rejected before any adapter call
            wsl_adapter = FakeLinuxPlatformAdapter(
                _linux_platform(wsl=True, supported=False)
            )
            with (
                patch(
                    "setup_cli.installation.executor.platform.system",
                    return_value="Linux",
                ),
                patch(
                    "setup_cli.installation.executor.platform.machine",
                    return_value="x86_64",
                ),
                patch(
                    "setup_cli.installation.executor.LinuxPlatformAdapter",
                    return_value=wsl_adapter,
                ),
            ):
                blocked = execute_installation(
                    planning,
                    ctx,
                    LinuxInstallerAdapter(platform_adapter=wsl_adapter),
                    auth,
                )
            self.assertEqual(blocked.status, InstallationStatus.INCOMPLETE)
            self.assertFalse(blocked.installation_ready)

    def test_full_linux_wizard_run_reaches_installation_ready_and_preserves_reused_service(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory(prefix="linux-wizard-路徑-") as tmp:
            root = Path(tmp) / "repo"
            _make_repo(root, env_text=COMPLETE_ENV)
            widget = root / "apps/widget/dist/widget.js"
            widget.write_text("console.log('ready');", encoding="utf-8")
            fake_bin = Path(tmp) / "bin"
            fake_bin.mkdir()
            for name in ("node", "uv", "ollama", "python3"):
                exe = fake_bin / name
                exe.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
                exe.chmod(0o755)
            pnpm_exe = fake_bin / "pnpm"
            pnpm_exe.write_text("#!/usr/bin/env node\n", encoding="utf-8")
            pnpm_exe.chmod(0o755)

            class FakeOllama:
                def __init__(self) -> None:
                    self.pulls: list[str] = []

                def tags(self, endpoint: str) -> OllamaResponse:
                    return OllamaResponse("present", ("llama3:latest", "nomic-embed-text:latest"))

                def pull(self, endpoint, model, cancellation, action_id, on_progress) -> str:
                    self.pulls.append(model)
                    return "success"

                def embedding_dimension(self, endpoint, model, cancellation=None) -> int:
                    return 768

            class FakeUI:
                def choose_language(self) -> str:
                    return "zh-TW"

                def choose_mode(self, language: str) -> SetupMode:
                    return SetupMode.QUICK

                def collect_options(
                    self, mode, report, facts, widget_bundle_present, bootstrap_ready, language
                ) -> PlannerOptions:
                    return PlannerOptions(
                        mode=mode,
                        configuration=facts,
                        widget_bundle_present=widget_bundle_present,
                        bootstrap_ready=bootstrap_ready,
                    )

                def show_diagnostics(self, report, language) -> None:
                    pass

                def show_plan(self, planning, language, preview) -> None:
                    pass

                def confirm_plan(self, language) -> bool:
                    return True

                def confirm_action(self, action, language) -> bool:
                    return True

                def begin_progress(self, language) -> None:
                    pass

                def progress(self, event, language) -> None:
                    pass

                def end_progress(self) -> None:
                    pass

                def show_result(self, result, language, verbose=False) -> None:
                    pass

                def show_message(self, key, language) -> None:
                    pass

                def choose_rediagnosis(self, language) -> bool:
                    return False

            fake_ollama = FakeOllama()
            live_linux = FakeLinuxPlatformAdapter(_linux_platform())

            def fake_diagnostics(_root, *, execution_context=None):
                rep = _linux_doctor_report()
                return dict(rep.platform), list(rep.checks)

            def fake_inspect(check_id, tool, executable, context):
                versions = {
                    "node": "22.24.0",
                    "pnpm": "10.33.0",
                    "uv": "0.13.13",
                    "api_python": "3.13.2",
                    "ollama": "0.40.22",
                }
                return CheckResult(
                    check_id,
                    "provider" if tool == "ollama" else "tool",
                    Status.PASS,
                    "ok",
                    required=True,
                    detected_version=versions.get(tool),
                )

            def adapter_factory(**kwargs):
                return LinuxInstallerAdapter(
                    ollama_client=fake_ollama,
                    platform_adapter=live_linux,
                    diagnostics=lambda ctx: fake_diagnostics(ctx.repo_root, execution_context=ctx),
                    **kwargs,
                )

            orchestrator = WizardOrchestrator(
                root=root,
                interaction=FakeUI(),
                context_factory=lambda r: ExecutionContext(
                    r,
                    node_path=fake_bin / "node",
                    pnpm_path=pnpm_exe,
                    uv_path=fake_bin / "uv",
                    api_python_path=fake_bin / "python3",
                    ollama_path=fake_bin / "ollama",
                ),
                diagnostics=fake_diagnostics,
                configuration_factory=lambda ctx: ConfigurationManager(ctx, environ={}),
                adapter_factory=adapter_factory,
                readiness=lambda _ctx: True,
            )
            with (
                patch(
                    "setup_cli.installation.executor.platform.system",
                    return_value="Linux",
                ),
                patch(
                    "setup_cli.installation.executor.platform.machine",
                    return_value="x86_64",
                ),
                patch(
                    "setup_cli.installation.executor.LinuxPlatformAdapter",
                    return_value=live_linux,
                ),
                patch("setup_cli.installation.macos._bootstrap_ready", return_value=True),
                patch("setup_cli.installation.macos._inspect_tool", side_effect=fake_inspect),
                patch(
                    "setup_cli.installation.macos._frontend_dependencies",
                    return_value=CheckResult(
                        "dependencies.frontend", "dependency", Status.PASS, "ok", required=True
                    ),
                ),
                patch(
                    "setup_cli.installation.macos._api_dependencies",
                    return_value=CheckResult(
                        "dependencies.api", "dependency", Status.PASS, "ok", required=True
                    ),
                ),
            ):
                outcome = orchestrator.run(language="zh-TW", mode=SetupMode.QUICK)

            self.assertEqual(outcome.exit_code, WizardExitCode.SUCCESS)
            self.assertIsNotNone(outcome.installation_result)
            self.assertEqual(
                outcome.installation_result.status, InstallationStatus.SUCCESS
            )
            self.assertTrue(outcome.installation_result.installation_ready)
            # Reused healthy models were NOT re-downloaded
            self.assertEqual(fake_ollama.pulls, [])
            # Existing .env was untouched
            self.assertEqual(
                (root / "apps/api/.env").read_text(encoding="utf-8"), COMPLETE_ENV
            )


if __name__ == "__main__":
    unittest.main()
