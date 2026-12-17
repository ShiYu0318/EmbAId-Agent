from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from setup_cli.core.commands import CommandResult
from setup_cli.core.models import CheckResult, DoctorReport, ProbeFailureReason, Status
from setup_cli.installation.command import InstallCommandResult
from setup_cli.installation.context import (
    ExecutionContext,
    discover_repository_pnpm,
)
from setup_cli.installation.executor import (
    ExecutionAuthorization,
    execute_installation,
    planning_fingerprint,
)
from setup_cli.installation.macos import (
    MacOSInstallerAdapter,
    _action_requirement_matches,
    _check_result,
    _inspect_tool,
    _selected_tool,
)
from setup_cli.installation.models import (
    ActionResult,
    ActionStatus,
    ActionType,
    CancellationToken,
    ConditionEvidence,
    ConditionOutcome,
    ConfirmationType,
    InstallAction,
)
from setup_cli.installation.planner import (
    CHECK_IDS,
    ConfigurationFacts,
    ConfigurationState,
    PlannerOptions,
    plan_installation,
)


class FakeCommandRunner:
    def __init__(self, prefix: Path | None = None) -> None:
        self.calls: list[tuple[Path, tuple[str, ...], Path]] = []
        self.extra_environments: list[dict[str, str] | None] = []
        self.prefix = prefix
        self.prefix_output: str | None = None

    def run(self, executable, args, context, *, cwd, cancellation, **kwargs):
        self.calls.append((executable, args, cwd))
        self.extra_environments.append(kwargs.get("extra_environment"))
        if args[:2] == ("sync", "--frozen"):
            venv = Path(kwargs["extra_environment"]["UV_PROJECT_ENVIRONMENT"])
            (venv / "bin").mkdir(parents=True, exist_ok=True)
            (venv / "lib" / "python3.13" / "site-packages").mkdir(
                parents=True, exist_ok=True
            )
            (venv / "pyvenv.cfg").write_text("home = /usr/bin\n", encoding="utf-8")
            python = venv / "bin" / "python"
            python.write_text("synthetic", encoding="utf-8")
            python.chmod(0o700)
        if args[:1] == ("--prefix",) and self.prefix is not None:
            output = self.prefix_output or str(self.prefix)
            return InstallCommandResult(0, f"{output}\n")
        if (
            args
            and args[0] == "install"
            and args[1].startswith("node")
            and self.prefix is not None
        ):
            candidate = self.prefix / "bin" / "node"
            candidate.parent.mkdir(parents=True, exist_ok=True)
            candidate.write_text("synthetic executable", encoding="utf-8")
            candidate.chmod(0o700)
        if "install" in args and "--prefix" in args:
            runtime = Path(args[args.index("--prefix") + 1])
            pnpm = runtime / "node_modules" / ".bin" / "pnpm"
            pnpm.parent.mkdir(parents=True, exist_ok=True)
            pnpm.write_text("#!/usr/bin/env node\n", encoding="utf-8")
            pnpm.chmod(0o700)
        if len(args) >= 4 and args[1:] == ("--filter", "@embaid/widget", "build"):
            artifact = context.repo_root / "apps" / "widget" / "dist" / "widget.js"
            artifact.parent.mkdir(parents=True, exist_ok=True)
            artifact.write_text("synthetic bundle", encoding="utf-8")
        return InstallCommandResult(0)


def action(action_id: str, kind: ActionType, **params: str) -> InstallAction:
    check_id = {
        "node.reuse": "tool.node",
        "node.verify": "tool.node",
        "node.install": "tool.node",
        "pnpm.reuse": "tool.pnpm",
        "pnpm.verify": "tool.pnpm",
        "pnpm.install": "tool.pnpm",
        "uv.reuse": "tool.uv",
        "uv.verify": "tool.uv",
        "api_python.reuse": "tool.python",
        "api_python.verify": "tool.python",
        "api_python.install": "tool.python",
        "frontend.reuse": "dependencies.frontend",
        "frontend.sync": "dependencies.frontend",
        "frontend.verify": "dependencies.frontend",
        "api.reuse": "dependencies.api",
        "api.sync": "dependencies.api",
        "api.verify": "dependencies.api",
        "platform.verify": "platform.support",
    }.get(action_id)
    return InstallAction(
        action_id,
        kind,
        (check_id,) if check_id else (),
        description_key="test.action",
        description_params=params,
    )


class MacOSInstallerTests(unittest.TestCase):
    def setUp(self):
        # These adapter unit tests exercise controlled macOS actions on any
        # host; the executor's real unsupported-host gate is tested separately.
        self._host_patches = (
            patch(
                "setup_cli.installation.macos.platform",
                SimpleNamespace(system=lambda: "Darwin", machine=lambda: "arm64"),
            ),
        )
        for patcher in self._host_patches:
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_bootstrap_not_ready_returns_failed_without_false_readiness_evidence(
        self,
    ):
        with tempfile.TemporaryDirectory() as temporary:
            context = ExecutionContext(Path(temporary))
            adapter = MacOSInstallerAdapter(runner=FakeCommandRunner())
            bootstrap = InstallAction(
                "bootstrap.verify", ActionType.VERIFY, description_key="test"
            )
            with patch(
                "setup_cli.installation.macos._bootstrap_ready", return_value=False
            ):
                result = adapter.execute(
                    bootstrap,
                    context,
                    cancellation=CancellationToken(),
                    prior_results=(),
                    owned_resources=(),
                    register_owned_resource=lambda _handle: None,
                )
            self.assertEqual(result.status, ActionStatus.FAILED)
            self.assertIsNone(result.bootstrap_ready)
            self.assertEqual(result.error_code, "installer.bootstrap_not_ready")

    def test_check_result_rejects_noncanonical_check_and_unrelated_typed_evidence(
        self,
    ):
        mismatched = InstallAction(
            "node.reuse",
            ActionType.REUSE,
            ("config.required",),
            description_key="test",
        )
        check = CheckResult("config.required", "config", Status.PASS, "ok")
        result = _check_result(mismatched, check)
        self.assertEqual(result.status, ActionStatus.FAILED)
        self.assertEqual(result.error_code, "installer.action_contract_invalid")

        forged_widget = InstallAction(
            "node.reuse",
            ActionType.BUILD,
            ("tool.node",),
            description_key="test",
            verification_ids=("widget.bundle",),
        )
        self.assertFalse(MacOSInstallerAdapter().supports_action(forged_widget))
        result = _check_result(
            forged_widget, CheckResult("tool.node", "tool", Status.PASS, "ok")
        )
        self.assertEqual(result.status, ActionStatus.FAILED)
        self.assertEqual(result.satisfied_verification_ids, ())

    def test_production_adapter_preflight_rejects_phase_26_actions_before_runner(self):
        from tools.setup_cli.tests.test_installation_executor import (
            doctor_report,
            options,
        )

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.write_requirements(root)
            planning = plan_installation(doctor_report(), root, options())
            context = ExecutionContext(root)
            adapter = MacOSInstallerAdapter(runner=FakeCommandRunner())
            authorization = ExecutionAuthorization(
                planning_fingerprint(planning, context),
                True,
                frozenset(
                    item.action_id
                    for item in planning.plan.actions
                    if item.confirmation_type == ConfirmationType.INDIVIDUAL
                ),
            )
            with (
                patch(
                    "setup_cli.installation.executor.platform",
                    SimpleNamespace(system=lambda: "Darwin", machine=lambda: "arm64"),
                ),
                patch(
                    "setup_cli.installation.macos.platform.system",
                    return_value="Darwin",
                ),
                patch(
                    "setup_cli.installation.macos.platform.machine",
                    return_value="arm64",
                ),
            ):
                result = execute_installation(planning, context, adapter, authorization)
            self.assertNotEqual(result.status.value, "success")
            self.assertEqual(adapter._runner.calls, [])

    @staticmethod
    def write_requirements(root: Path) -> None:
        root.mkdir(parents=True, exist_ok=True)
        (root / "package.json").write_text(
            json.dumps({"engines": {"node": ">=20"}, "packageManager": "pnpm@10.33.0"}),
            encoding="utf-8",
        )
        api = root / "apps" / "api"
        api.mkdir(parents=True, exist_ok=True)
        (root / "apps" / "widget").mkdir(parents=True, exist_ok=True)
        (api / "pyproject.toml").write_text(
            '[project]\nrequires-python = ">=3.13"\n', encoding="utf-8"
        )

    def test_post_install_node_probe_uses_isolated_timeout(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.write_requirements(root)
            node = root / "node"
            node.write_text("synthetic", encoding="utf-8")
            node.chmod(0o700)
            context = ExecutionContext(root)

            for timeout in (3.0, 15.0):
                with self.subTest(timeout=timeout):
                    with (
                        patch("setup_cli.deployments.local.os.name", "posix"),
                        patch(
                            "setup_cli.deployments.local.run_command",
                            return_value=CommandResult(
                                "node --version", 0, "v22.24.0\n"
                            ),
                        ) as run,
                    ):
                        check = _inspect_tool(
                            "tool.node",
                            "node",
                            node,
                            context,
                            **({} if timeout == 3.0 else {"timeout": timeout}),
                        )
                    self.assertEqual(check.status, Status.PASS)
                    self.assertEqual(run.call_args.args[0], [str(node), "--version"])
                    self.assertEqual(run.call_args.kwargs["timeout"], timeout)

    def test_post_install_node_timeout_fails_without_retry_or_context_update(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory(
            dir=Path.cwd() if os.name == "nt" else None
        ) as temporary:
            root = Path(temporary)
            self.write_requirements(root)
            (root / ".nvmrc").write_text("22\n", encoding="utf-8")
            prefix = root / "brew-formula"
            runner = FakeCommandRunner(prefix)
            if os.name == "nt":
                drive_root = Path.cwd().anchor
                self.assertEqual(prefix.anchor.casefold(), drive_root.casefold())
                runner.prefix_output = "/" + os.path.relpath(
                    prefix, drive_root
                ).replace(os.sep, "/")
                self.assertEqual(Path(os.path.abspath(runner.prefix_output)), prefix)
            adapter = MacOSInstallerAdapter(runner=runner)
            planned = action(
                "node.install",
                ActionType.INSTALL,
                required_version=">=20",
                preferred_version="22",
            )
            timeout_check = CheckResult(
                "tool.node",
                "tool",
                Status.ERROR,
                "Could not inspect this tool.",
                message_key="tool.execution_error",
                probe_failure_reason=ProbeFailureReason.TIMEOUT,
            )
            with (
                patch(
                    "setup_cli.installation.macos._find_brew",
                    return_value=Path("/fake/brew"),
                ),
                patch(
                    "setup_cli.installation.macos._formula_prefix_valid",
                    return_value=True,
                ),
                patch(
                    "setup_cli.installation.macos._inspect_tool",
                    side_effect=(
                        CheckResult("tool.node", "tool", Status.FAIL, "missing"),
                        CheckResult("tool.homebrew", "tool", Status.PASS, "ok"),
                        timeout_check,
                    ),
                ) as inspect,
            ):
                result = adapter.execute(
                    planned,
                    ExecutionContext(root),
                    cancellation=CancellationToken(),
                    prior_results=(),
                    owned_resources=(),
                    register_owned_resource=lambda _handle: None,
                )
            self.assertEqual(result.status, ActionStatus.FAILED)
            self.assertEqual(
                result.error_code, "installer.post_install_validation_failed"
            )
            self.assertIsNone(result.context_update)
            self.assertIsNotNone(result.post_install_diagnostic)
            self.assertEqual(
                result.post_install_diagnostic.failure_reason,
                ProbeFailureReason.TIMEOUT,
            )
            self.assertEqual(runner.calls[0][1], ("install", "node@22"))
            self.assertEqual(len(runner.calls), 2)
            self.assertEqual(runner.calls[1][1], ("--prefix", "node@22"))
            self.assertEqual(inspect.call_count, 3)
            self.assertEqual(inspect.call_args.kwargs["timeout"], 15.0)

    @staticmethod
    def write_fake_node(root: Path, version: str = "10.33.0") -> Path:
        node = root / "bin" / "node"
        node.parent.mkdir(parents=True, exist_ok=True)
        node.write_text(
            f"#!/usr/bin/env python3\nimport sys\nprint({version!r})\n",
            encoding="utf-8",
        )
        node.chmod(0o700)
        npm = node.parent / "npm"
        npm.write_text("#!/usr/bin/env node\n", encoding="utf-8")
        npm.chmod(0o700)
        return node

    @staticmethod
    def write_versioned_fake_node(root: Path, version: str) -> tuple[Path, Path]:
        node = root / "bin" / "node"
        node.parent.mkdir(parents=True, exist_ok=True)
        version_file = node.parent / "node-version.txt"
        version_file.write_text(version, encoding="utf-8")
        node.write_text(
            "#!/usr/bin/env python3\n"
            "from pathlib import Path\n"
            "print(Path(__file__).with_name('node-version.txt').read_text())\n",
            encoding="utf-8",
        )
        node.chmod(0o700)
        npm = node.parent / "npm"
        npm.write_text("#!/usr/bin/env node\n", encoding="utf-8")
        npm.chmod(0o700)
        return node, version_file

    @staticmethod
    def write_local_pnpm(root: Path) -> Path:
        pnpm = root / ".setup" / "runtimes" / "pnpm" / "node_modules" / ".bin" / "pnpm"
        pnpm.parent.mkdir(parents=True)
        pnpm.write_text("#!/usr/bin/env node\n", encoding="utf-8")
        pnpm.chmod(0o700)
        return pnpm

    def test_supported_scope_and_phase_26_actions_fail_closed(self) -> None:
        adapter = MacOSInstallerAdapter(runner=FakeCommandRunner())
        with (
            patch(
                "setup_cli.installation.macos.platform.system", return_value="Darwin"
            ),
            patch(
                "setup_cli.installation.macos.platform.machine", return_value="arm64"
            ),
        ):
            self.assertTrue(
                adapter.supports(
                    {"operating_system": "Darwin", "architecture": "arm64"}
                )
            )
        self.assertFalse(
            adapter.supports_action(
                InstallAction(
                    "homebrew.install", ActionType.INSTALL, description_key="x"
                )
            )
        )
        self.assertFalse(
            adapter.supports_action(
                InstallAction(
                    "model.chat.download", ActionType.DOWNLOAD, description_key="x"
                )
            )
        )

    @unittest.skipUnless(
        os.name == "posix",
        "Homebrew formula fixture requires POSIX absolute paths and symlinks",
    )
    def test_node_install_uses_brew_then_verifies_and_hands_off_path(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.write_requirements(root)
            (root / ".nvmrc").write_text("22\n", encoding="utf-8")
            prefix = root / "brew-formula"
            runner = FakeCommandRunner(prefix)
            adapter = MacOSInstallerAdapter(runner=runner)
            context = ExecutionContext(root)
            planned = action(
                "node.install",
                ActionType.INSTALL,
                required_version=">=20",
                preferred_version="22",
            )
            with (
                patch(
                    "setup_cli.installation.macos._find_brew",
                    return_value=Path("/fake/brew"),
                ),
                patch(
                    "setup_cli.installation.macos._formula_prefix_valid",
                    return_value=True,
                ),
                patch(
                    "setup_cli.installation.macos._inspect_tool",
                    side_effect=(
                        CheckResult("tool.node", "tool", Status.FAIL, "missing"),
                        CheckResult("tool.homebrew", "tool", Status.PASS, "ok"),
                        CheckResult(
                            "tool.node",
                            "tool",
                            Status.PASS,
                            "ok",
                            detected_version="22.1.0",
                        ),
                    ),
                ),
            ):
                result = adapter.execute(
                    planned,
                    context,
                    cancellation=CancellationToken(),
                    prior_results=(),
                    owned_resources=(),
                    register_owned_resource=lambda _handle: None,
                )
            self.assertEqual(result.status, ActionStatus.SUCCESS)
            self.assertEqual(result.satisfied_check_ids, ("tool.node",))
            self.assertEqual(result.context_update.executable, prefix / "bin" / "node")
            self.assertEqual(runner.calls[0][1], ("install", "node@22"))

    def test_newly_compatible_node_is_reused_without_homebrew_mutation(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.write_requirements(root)
            node = root / "selected-node"
            node.write_text("synthetic", encoding="utf-8")
            node.chmod(0o700)
            runner = FakeCommandRunner()
            adapter = MacOSInstallerAdapter(runner=runner)
            planned = action(
                "node.install", ActionType.INSTALL, required_version=">=20"
            )
            with (
                patch(
                    "setup_cli.installation.executor.platform.system",
                    return_value="Darwin",
                ),
                patch(
                    "setup_cli.installation.executor.platform.machine",
                    return_value="arm64",
                ),
                patch(
                    "setup_cli.installation.macos._find_executable",
                    return_value=node,
                ),
                patch(
                    "setup_cli.installation.macos._inspect_tool",
                    return_value=CheckResult(
                        "tool.node",
                        "tool",
                        Status.PASS,
                        "ok",
                        detected_version="22.1.0",
                    ),
                ),
            ):
                result = adapter.execute(
                    planned,
                    ExecutionContext(root),
                    cancellation=CancellationToken(),
                    prior_results=(),
                    owned_resources=(),
                    register_owned_resource=lambda _handle: None,
                )
            self.assertEqual(result.status, ActionStatus.SUCCESS)
            self.assertEqual(runner.calls, [])
            self.assertEqual(result.context_update.executable, node)

    @unittest.skipUnless(
        os.name == "posix"
        and hasattr(os, "O_NOFOLLOW")
        and hasattr(os, "geteuid")
        and hasattr(os, "fchmod"),
        "pnpm install requires POSIX O_NOFOLLOW, geteuid and private-mode file leases",
    )
    def test_pnpm_install_is_isolated_and_uses_exact_repository_pin(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.write_requirements(root)
            node = root / "selected-node"
            node.write_text("synthetic node", encoding="utf-8")
            node.chmod(0o700)
            npm = node.parent / "npm"
            npm.parent.mkdir(parents=True, exist_ok=True)
            npm.write_text("#!/usr/bin/env node\n", encoding="utf-8")
            npm.chmod(0o700)
            context = ExecutionContext(root, node_path=node)
            runner = FakeCommandRunner()
            adapter = MacOSInstallerAdapter(runner=runner)
            planned = action(
                "pnpm.install", ActionType.INSTALL, required_version="==10.33.0"
            )
            with (
                patch(
                    "setup_cli.installation.macos._inspect_tool",
                    side_effect=(
                        CheckResult("tool.pnpm", "tool", Status.FAIL, "missing"),
                        CheckResult("tool.pnpm", "tool", Status.PASS, "ok"),
                    ),
                ),
            ):
                result = adapter.execute(
                    planned,
                    context,
                    cancellation=CancellationToken(),
                    prior_results=(),
                    owned_resources=(),
                    register_owned_resource=lambda _handle: None,
                )
            executable, args, cwd = runner.calls[0]
            self.assertEqual(executable, node)
            self.assertEqual(args[0], str(npm))
            self.assertEqual(cwd, root)
            self.assertIn("--ignore-scripts", args)
            self.assertIn("pnpm@10.33.0", args)
            self.assertEqual(result.status, ActionStatus.SUCCESS)
            self.assertEqual(result.context_update.tool, "pnpm")
            self.assertTrue(
                str(result.context_update.executable).startswith(str(root / ".setup"))
            )

    def test_pnpm_post_install_probe_honors_cancellation_and_extended_timeout(self):
        for cancel_at in ("before_probe", "after_probe"):
            with (
                self.subTest(cancel_at=cancel_at),
                tempfile.TemporaryDirectory() as temporary,
            ):
                root = Path(temporary)
                self.write_requirements(root)
                node = root / "bin" / "node"
                node.parent.mkdir(parents=True)
                node.write_text("synthetic node", encoding="utf-8")
                node.chmod(0o700)
                npm = node.parent / "npm"
                npm.write_text("#!/usr/bin/env node\n", encoding="utf-8")
                npm.chmod(0o700)
                cancellation = CancellationToken()

                class CancellingRunner(FakeCommandRunner):
                    def run(
                        self, executable, args, context, *, cwd, cancellation, **kwargs
                    ):
                        result = super().run(
                            executable,
                            args,
                            context,
                            cwd=cwd,
                            cancellation=cancellation,
                            **kwargs,
                        )
                        cancellation.cancel()
                        return result

                adapter = MacOSInstallerAdapter(
                    runner=(
                        CancellingRunner()
                        if cancel_at == "before_probe"
                        else FakeCommandRunner()
                    )
                )
                inspected = CheckResult(
                    "tool.pnpm", "tool", Status.PASS, "ok", detected_version="10.33.0"
                )

                def inspect_after_probe(
                    *_args, _cancellation=cancellation, _inspected=inspected, **_kwargs
                ):
                    _cancellation.cancel()
                    return _inspected

                inspect_patch = patch.object(
                    adapter,
                    "_inspect_tool_for_action",
                    side_effect=(
                        inspect_after_probe
                        if cancel_at == "after_probe"
                        else AssertionError("post-install probe should not run")
                    ),
                )
                with (
                    patch.object(adapter, "_resolve_npm_cli", return_value=npm),
                    patch(
                        "setup_cli.installation.macos._create_npm_config_files",
                        return_value=SimpleNamespace(
                            userconfig=root / "user.npmrc",
                            globalconfig=root / "global.npmrc",
                            cleanup=lambda: True,
                        ),
                    ),
                    patch(
                        "setup_cli.installation.macos._secure_runtime_directory",
                        return_value=True,
                    ),
                    patch(
                        "setup_cli.installation.macos._npm_project_config_absent",
                        return_value=True,
                    ),
                    patch(
                        "setup_cli.installation.macos._secure_runtime_executable",
                        return_value=True,
                    ),
                    inspect_patch as inspect,
                ):
                    result = adapter._install_pnpm(
                        action(
                            "pnpm.install",
                            ActionType.INSTALL,
                            required_version="==10.33.0",
                        ),
                        ExecutionContext(root, node_path=node),
                        cancellation,
                        None,
                    )

                self.assertEqual(result.error_code, "installer.cancelled")
                self.assertEqual(result.status, ActionStatus.CANCELLED)
                if cancel_at == "before_probe":
                    inspect.assert_not_called()
                else:
                    self.assertEqual(inspect.call_args.kwargs["timeout"], 15.0)

    @unittest.skipUnless(
        os.name == "posix"
        and hasattr(os, "O_NOFOLLOW")
        and hasattr(os, "geteuid")
        and hasattr(os, "fchmod"),
        "pnpm install requires POSIX O_NOFOLLOW, geteuid and private-mode file leases",
    )
    def test_actual_missing_pnpm_probe_enters_authorized_local_install(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.write_requirements(root)
            node = self.write_fake_node(root)
            runner = FakeCommandRunner()
            adapter = MacOSInstallerAdapter(runner=runner)
            probes = []

            def record_probe(*args, **kwargs):
                checked = _inspect_tool(*args, **kwargs)
                probes.append((args[:3], kwargs, checked))
                return checked

            planned = action(
                "pnpm.install", ActionType.INSTALL, required_version="==10.33.0"
            )
            with (
                patch(
                    "setup_cli.installation.macos._find_executable",
                    return_value=None,
                ),
                patch(
                    "setup_cli.installation.macos._inspect_tool",
                    side_effect=record_probe,
                ),
            ):
                missing_probe = _inspect_tool(
                    "tool.pnpm", "pnpm", None, ExecutionContext(root, node_path=node)
                )
                self.assertEqual(missing_probe.status, Status.FAIL)
                result = adapter.execute(
                    planned,
                    ExecutionContext(root, node_path=node),
                    cancellation=CancellationToken(),
                    prior_results=(),
                    owned_resources=(),
                    register_owned_resource=lambda _handle: None,
                )

            self.assertEqual(
                result.status, ActionStatus.SUCCESS, (probes, runner.calls)
            )
            self.assertEqual(probes[-1][1]["timeout"], 15.0)
            self.assertEqual(
                [probe.status for _, _, probe in probes], [Status.FAIL, Status.PASS]
            )
            self.assertEqual(
                result.context_update.executable, discover_repository_pnpm(root)
            )
            self.assertEqual(len(runner.calls), 1)
            self.assertIn("install", runner.calls[0][1])
            self.assertEqual(runner.calls[0][0], node)

    @unittest.skipUnless(
        os.name == "posix"
        and hasattr(os, "O_NOFOLLOW")
        and hasattr(os, "geteuid")
        and hasattr(os, "fchmod"),
        "pnpm install requires POSIX O_NOFOLLOW, geteuid and private-mode file leases",
    )
    def test_incompatible_local_pnpm_enters_pinned_install_and_revalidates(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.write_requirements(root)
            node, version_file = self.write_versioned_fake_node(root, "9.0.0")
            self.write_local_pnpm(root)

            class UpgradeRunner(FakeCommandRunner):
                def run(self, executable, args, context, **kwargs):
                    if "install" in args and "--prefix" in args:
                        version_file.write_text("10.33.0", encoding="utf-8")
                    return super().run(executable, args, context, **kwargs)

            runner = UpgradeRunner()
            result = MacOSInstallerAdapter(runner=runner).execute(
                action(
                    "pnpm.install",
                    ActionType.INSTALL,
                    required_version="==10.33.0",
                ),
                ExecutionContext(root, node_path=node),
                cancellation=CancellationToken(),
                prior_results=(),
                owned_resources=(),
                register_owned_resource=lambda _handle: None,
            )
            self.assertEqual(result.status, ActionStatus.SUCCESS)
            self.assertEqual(len(runner.calls), 1)
            self.assertIn("pnpm@10.33.0", runner.calls[0][1])

    def test_new_context_rediscovers_compatible_local_pnpm_without_installing(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.write_requirements(root)
            node = self.write_fake_node(root)
            pnpm = self.write_local_pnpm(root)
            before = (pnpm.read_bytes(), pnpm.stat().st_mode, pnpm.stat().st_mtime_ns)
            runner = FakeCommandRunner()
            real_access = os.access

            def fixture_access(path, mode):
                if Path(path) == pnpm and mode == os.X_OK:
                    return True
                return real_access(path, mode)

            with (
                patch(
                    "setup_cli.installation.macos.os.access",
                    side_effect=fixture_access,
                ),
                patch(
                    "setup_cli.deployments.local.run_command",
                    return_value=CommandResult("node pnpm --version", 0, "10.33.0\n"),
                ),
            ):
                result = MacOSInstallerAdapter(runner=runner).execute(
                    action(
                        "pnpm.install",
                        ActionType.INSTALL,
                        required_version="==10.33.0",
                    ),
                    ExecutionContext(root, node_path=node),
                    cancellation=CancellationToken(),
                    prior_results=(),
                    owned_resources=(),
                    register_owned_resource=lambda _handle: None,
                )
            self.assertEqual(result.status, ActionStatus.SUCCESS)
            self.assertEqual(result.context_update.executable, pnpm)
            self.assertEqual(runner.calls, [])
            self.assertEqual(
                (pnpm.read_bytes(), pnpm.stat().st_mode, pnpm.stat().st_mtime_ns),
                before,
            )
            with (
                patch(
                    "setup_cli.installation.macos.os.access",
                    side_effect=fixture_access,
                ),
                patch(
                    "setup_cli.deployments.local.run_command",
                    return_value=CommandResult("node pnpm --version", 0, "10.33.0\n"),
                ),
            ):
                reused = MacOSInstallerAdapter(runner=runner).execute(
                    action(
                        "pnpm.reuse", ActionType.REUSE, required_version="==10.33.0"
                    ),
                    ExecutionContext(root, node_path=node),
                    cancellation=CancellationToken(),
                    prior_results=(),
                    owned_resources=(),
                    register_owned_resource=lambda _handle: None,
                )
            self.assertEqual(reused.status, ActionStatus.SUCCESS)
            self.assertEqual(reused.context_update.executable, pnpm)
            self.assertEqual(runner.calls, [])

    def test_local_pnpm_discovery_is_read_only_and_rejects_unsafe_runtime(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            root = base / "repository"
            root.mkdir()
            self.assertIsNone(discover_repository_pnpm(root))
            with patch("setup_cli.installation.macos.shutil.which", return_value=None):
                self.assertIsNone(_selected_tool(ExecutionContext(root), "pnpm"))
            self.assertFalse((root / ".setup").exists())

            self.write_requirements(root)
            node = self.write_fake_node(root)
            outside = base / "external-pnpm"
            outside.write_text("#!/usr/bin/env node\n", encoding="utf-8")
            outside.chmod(0o700)
            executable = self.write_local_pnpm(root)
            executable.unlink()
            executable.symlink_to(outside)
            runner = FakeCommandRunner()
            result = MacOSInstallerAdapter(runner=runner).execute(
                action(
                    "pnpm.install",
                    ActionType.INSTALL,
                    required_version="==10.33.0",
                ),
                ExecutionContext(root, node_path=node),
                cancellation=CancellationToken(),
                prior_results=(),
                owned_resources=(),
                register_owned_resource=lambda _handle: None,
            )
            self.assertEqual(result.error_code, "installer.runtime_path_unsafe")
            self.assertEqual(runner.calls, [])

    def test_unknown_or_explicitly_invalid_pnpm_entrypoint_fails_closed(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.write_requirements(root)
            node = self.write_fake_node(root)
            pnpm = self.write_local_pnpm(root)
            pnpm.write_text("not a JavaScript entry point\n", encoding="utf-8")
            runner = FakeCommandRunner()
            adapter = MacOSInstallerAdapter(runner=runner)
            planned = action(
                "pnpm.install", ActionType.INSTALL, required_version="==10.33.0"
            )
            unknown = adapter.execute(
                planned,
                ExecutionContext(root, node_path=node),
                cancellation=CancellationToken(),
                prior_results=(),
                owned_resources=(),
                register_owned_resource=lambda _handle: None,
            )
            self.assertEqual(unknown.status, ActionStatus.FAILED)
            self.assertEqual(runner.calls, [])

            missing = root / "selected-pnpm"
            explicit = adapter.execute(
                action(
                    "pnpm.verify",
                    ActionType.VERIFY,
                    required_version="==10.33.0",
                ),
                ExecutionContext(root, node_path=node, pnpm_path=missing),
                cancellation=CancellationToken(),
                prior_results=(),
                owned_resources=(),
                register_owned_resource=lambda _handle: None,
            )
            self.assertEqual(explicit.status, ActionStatus.FAILED)
            self.assertEqual(explicit.error_code, "installer.validation_failed")
            self.assertEqual(runner.calls, [])

    def test_wrong_action_type_is_not_dispatched_as_install(self) -> None:
        adapter = MacOSInstallerAdapter(runner=FakeCommandRunner())
        with tempfile.TemporaryDirectory() as temporary:
            context = ExecutionContext(Path(temporary))
            result = adapter.execute(
                action("node.install", ActionType.VERIFY, required_version=">=20"),
                context,
                cancellation=CancellationToken(),
                prior_results=(),
                owned_resources=(),
                register_owned_resource=lambda _handle: None,
            )
        self.assertEqual(result.status, ActionStatus.FAILED)
        self.assertEqual(result.error_code, "installer.unsupported_action")

    def test_frontend_sync_uses_frozen_lockfile_at_repository_root(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.write_requirements(root)
            node = root / "node"
            pnpm = root / "pnpm"
            node.write_text("synthetic", encoding="utf-8")
            node.chmod(0o700)
            pnpm.write_text("#!/usr/bin/env node\n", encoding="utf-8")
            pnpm.chmod(0o700)
            context = ExecutionContext(root, node_path=node, pnpm_path=pnpm)
            runner = FakeCommandRunner()
            adapter = MacOSInstallerAdapter(runner=runner)
            planned = InstallAction(
                "frontend.sync",
                ActionType.SYNC,
                ("dependencies.frontend",),
                description_key="test.action",
                description_params={
                    "node_requirement": ">=20",
                    "pnpm_version": "10.33.0",
                    "preferred_node": "",
                },
            )
            with (
                patch(
                    "setup_cli.installation.macos._frontend_dependencies",
                    return_value=CheckResult(
                        "dependencies.frontend", "dependency", Status.PASS, "ok"
                    ),
                ),
                patch(
                    "setup_cli.installation.macos._inspect_tool",
                    return_value=CheckResult(
                        "tool.pnpm",
                        "tool",
                        Status.PASS,
                        "ok",
                        detected_version="10.33.0",
                    ),
                ),
            ):
                result = adapter.execute(
                    planned,
                    context,
                    cancellation=CancellationToken(),
                    prior_results=(),
                    owned_resources=(),
                    register_owned_resource=lambda _handle: None,
                )
            self.assertEqual(result.status, ActionStatus.SUCCESS)
            self.assertEqual(
                runner.calls,
                [(node, (str(pnpm), "install", "--frozen-lockfile"), root)],
            )

    def test_frontend_sync_probe_failure_does_not_report_success(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.write_requirements(root)
            node = root / "node"
            node.touch(mode=0o700)
            pnpm = root / "pnpm.cjs"
            pnpm.write_text("console.log('10.33.0')\n", encoding="utf-8")
            context = ExecutionContext(root, node_path=node, pnpm_path=pnpm)
            runner = FakeCommandRunner()
            planned = InstallAction(
                "frontend.sync",
                ActionType.SYNC,
                ("dependencies.frontend",),
                description_key="test.action",
                description_params={
                    "node_requirement": ">=20",
                    "pnpm_version": "10.33.0",
                    "preferred_node": "",
                },
            )
            with (
                patch(
                    "setup_cli.installation.macos._inspect_tool",
                    return_value=CheckResult(
                        "tool.pnpm",
                        "tool",
                        Status.PASS,
                        "ok",
                        detected_version="10.33.0",
                    ),
                ),
                patch(
                    "setup_cli.installation.macos._frontend_dependencies",
                    return_value=CheckResult(
                        "dependencies.frontend", "dependency", Status.FAIL, "missing"
                    ),
                ),
            ):
                result = MacOSInstallerAdapter(runner=runner).execute(
                    planned,
                    context,
                    cancellation=CancellationToken(),
                    prior_results=(),
                    owned_resources=(),
                    register_owned_resource=lambda _handle: None,
                )
            self.assertEqual(result.status, ActionStatus.FAILED)
            self.assertEqual(len(runner.calls), 1)
            self.assertEqual(runner.calls[0][0], node)

    def test_frontend_sync_rejects_unverified_pnpm_before_command(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.write_requirements(root)
            node = root / "node"
            node.touch(mode=0o700)
            pnpm = root / "pnpm"
            pnpm.write_text("not a node script\n", encoding="utf-8")
            pnpm.chmod(0o700)
            runner = FakeCommandRunner()
            result = MacOSInstallerAdapter(runner=runner).execute(
                InstallAction(
                    "frontend.sync",
                    ActionType.SYNC,
                    ("dependencies.frontend",),
                    description_key="test.action",
                    description_params={
                        "node_requirement": ">=20",
                        "pnpm_version": "10.33.0",
                        "preferred_node": "",
                    },
                ),
                ExecutionContext(root, node_path=node, pnpm_path=pnpm),
                cancellation=CancellationToken(),
                prior_results=(),
                owned_resources=(),
                register_owned_resource=lambda _handle: None,
            )
            self.assertEqual(result.status, ActionStatus.FAILED)
            self.assertEqual(runner.calls, [])

    def test_api_sync_uses_frozen_dev_sync_and_returns_api_venv_context(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.write_requirements(root)
            api_root = root / "apps" / "api"
            api_root.mkdir(parents=True, exist_ok=True)
            python = api_root / ".venv" / "bin" / "python"
            uv = root / "uv"
            uv.write_text("synthetic", encoding="utf-8")
            uv.chmod(0o700)
            context = ExecutionContext(
                root, uv_path=uv, api_python_path=Path(sys.executable)
            )
            runner = FakeCommandRunner()
            adapter = MacOSInstallerAdapter(runner=runner)
            planned = InstallAction(
                "api.sync",
                ActionType.SYNC,
                ("dependencies.api",),
                description_key="test.action",
                description_params={"python_requirement": ">=3.13"},
            )
            with (
                patch(
                    "setup_cli.installation.macos._api_venv_python",
                    side_effect=lambda _root, _selected, target: (
                        python if target.exists() else None
                    ),
                ),
                patch(
                    "setup_cli.installation.macos._api_dependencies",
                    return_value=CheckResult(
                        "dependencies.api", "dependency", Status.PASS, "ok"
                    ),
                ),
                patch(
                    "setup_cli.installation.macos._tool",
                    return_value=CheckResult(
                        "tool.python",
                        "tool",
                        Status.PASS,
                        "ok",
                        detected_version="3.13.0",
                    ),
                ),
                patch(
                    "setup_cli.installation.macos._python_tool_check",
                    return_value=CheckResult(
                        "tool.python",
                        "tool",
                        Status.PASS,
                        "ok",
                        detected_version="3.13.0",
                    ),
                ),
            ):
                result = adapter.execute(
                    planned,
                    context,
                    cancellation=CancellationToken(),
                    prior_results=(),
                    owned_resources=(),
                    register_owned_resource=lambda _handle: None,
                )
            self.assertEqual(result.status, ActionStatus.SUCCESS, result.error_code)
            executable, args, cwd = runner.calls[0]
            self.assertEqual(executable, uv)
            self.assertEqual(args[:4], ("sync", "--frozen", "--extra", "dev"))
            self.assertIn("--no-python-downloads", args)
            self.assertEqual(args[args.index("--python") + 1], str(sys.executable))
            self.assertEqual(cwd, api_root)
            self.assertEqual(
                runner.extra_environments[0]["UV_PROJECT_ENVIRONMENT"],
                str(api_root / ".venv"),
            )
            self.assertEqual(result.context_update.api_venv_path, api_root / ".venv")
            self.assertEqual(result.context_update.executable, python)

    def test_api_sync_preflight_checks_exact_python_passed_to_uv(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.write_requirements(root)
            api_root = root / "apps" / "api"
            api_root.mkdir(parents=True, exist_ok=True)
            path_bin = root / "path-bin"
            path_bin.mkdir()
            path_python = path_bin / "python3"
            path_python.write_text(
                "#!/bin/sh\necho 'Python 3.13.9'\n", encoding="utf-8"
            )
            path_python.chmod(0o700)
            selected_bin = root / "selected-bin"
            selected_bin.mkdir()
            selected_python = selected_bin / "python-selected"
            selected_python.symlink_to(Path(sys.executable).resolve())
            uv = root / "uv"
            uv.touch(mode=0o700)
            runner = FakeCommandRunner()
            checked: list[Path | None] = []

            def python_check(*args, **kwargs):
                candidate = kwargs.get("selected_python")
                if candidate is None and len(args) >= 4:
                    candidate = args[3]
                checked.append(candidate)
                return CheckResult(
                    "tool.python", "tool", Status.PASS, "ok", detected_version="3.15.2"
                )

            with (
                patch(
                    "setup_cli.installation.macos._python_tool_check",
                    side_effect=python_check,
                ),
                patch(
                    "setup_cli.installation.macos._api_dependencies",
                    return_value=CheckResult(
                        "dependencies.api", "dependency", Status.PASS, "ok"
                    ),
                ),
                patch(
                    "setup_cli.installation.macos._api_interpreter_identity",
                    return_value="synthetic-api-venv-identity",
                ),
            ):
                result = MacOSInstallerAdapter(runner=runner).execute(
                    InstallAction(
                        "api.sync",
                        ActionType.SYNC,
                        ("dependencies.api",),
                        description_key="test.action",
                        description_params={"python_requirement": ">=3.13"},
                    ),
                    ExecutionContext(
                        root,
                        uv_path=uv,
                        api_python_path=selected_python,
                        path_entries=(path_bin,),
                    ),
                    cancellation=CancellationToken(),
                    prior_results=(),
                    owned_resources=(),
                    register_owned_resource=lambda _handle: None,
                )

            self.assertEqual(result.status, ActionStatus.SUCCESS, result.error_code)
            self.assertEqual(checked[0], selected_python)
            self.assertEqual(
                runner.calls[0][1][runner.calls[0][1].index("--python") + 1],
                str(selected_python),
            )

    def test_api_sync_rejects_venv_python_apple_shim_before_runner(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.write_requirements(root)
            api_root = root / "apps/api"
            venv_path = api_root / ".venv"
            (venv_path / "bin").mkdir(parents=True)
            (venv_path / "lib/python3.13/site-packages").mkdir(parents=True)
            (venv_path / "pyvenv.cfg").write_text(
                "home = /synthetic/python\n", encoding="utf-8"
            )
            target = root / "managed-python/bin/python3"
            target.parent.mkdir(parents=True)
            target.write_text("synthetic interpreter target\n", encoding="utf-8")
            target.chmod(0o700)
            python = venv_path / "bin/python"
            python.symlink_to(target)
            uv = root / "uv"
            uv.write_text("synthetic uv\n", encoding="utf-8")
            uv.chmod(0o700)
            runner = FakeCommandRunner()
            action = InstallAction(
                "api.sync",
                ActionType.SYNC,
                ("dependencies.api",),
                description_key="test.action",
                description_params={"python_requirement": ">=3.13"},
            )

            with (
                patch(
                    "setup_cli.deployments.local._apple_python_shim_state",
                    return_value="missing",
                ) as shim_state,
                patch("setup_cli.deployments.local._tool") as python_probe,
                patch(
                    "setup_cli.installation.macos._api_dependencies",
                    return_value=CheckResult(
                        "dependencies.api", "dependency", Status.PASS, "ok"
                    ),
                ),
            ):
                result = MacOSInstallerAdapter(runner=runner).execute(
                    action,
                    ExecutionContext(
                        root,
                        uv_path=uv,
                        api_python_path=python,
                        api_venv_path=venv_path,
                    ),
                    cancellation=CancellationToken(),
                    prior_results=(),
                    owned_resources=(),
                    register_owned_resource=lambda _handle: None,
                )

            self.assertEqual(result.status, ActionStatus.FAILED)
            self.assertEqual(result.error_code, "installer.api_venv_invalid")
            self.assertEqual(runner.calls, [])
            self.assertIsNone(result.context_update)
            self.assertEqual(result.satisfied_check_ids, ())
            shim_state.assert_called_once()
            self.assertEqual(shim_state.call_args.args[0], str(python))
            python_probe.assert_not_called()

    def test_api_sync_validates_the_selected_python_not_a_different_path_python(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.write_requirements(root)
            api_root = root / "apps" / "api"
            api_root.mkdir(parents=True, exist_ok=True)
            selected_python = Path(sys.executable).resolve()
            path_python = root / "path-python"
            path_python.write_text(
                "#!/bin/sh\\necho 'Python 3.13.9'\\n", encoding="utf-8"
            )
            path_python.chmod(0o700)
            uv = root / "uv"
            uv.touch(mode=0o700)
            runner = FakeCommandRunner()
            observed: list[Path | None] = []

            def verify_selected(*args, **kwargs):
                candidate = kwargs.get("selected_python")
                if candidate is None and len(args) >= 4:
                    candidate = args[3]
                observed.append(candidate)
                selected_for_sync = candidate == selected_python or (
                    candidate is not None and api_root / ".venv" in candidate.parents
                )
                return CheckResult(
                    "tool.python",
                    "tool",
                    Status.PASS if selected_for_sync else Status.ERROR,
                    "selected interpreter checked",
                    detected_version="3.15.2" if selected_for_sync else None,
                )

            planned = InstallAction(
                "api.sync",
                ActionType.SYNC,
                ("dependencies.api",),
                description_key="test.action",
                description_params={"python_requirement": ">=3.13"},
            )
            with (
                patch(
                    "setup_cli.installation.macos._python_tool_check",
                    side_effect=verify_selected,
                ),
                patch(
                    "setup_cli.installation.macos._api_interpreter_identity",
                    return_value="synthetic-api-venv-identity",
                ),
                patch(
                    "setup_cli.installation.macos._api_dependencies",
                    return_value=CheckResult(
                        "dependencies.api", "dependency", Status.PASS, "ok"
                    ),
                ),
            ):
                result = MacOSInstallerAdapter(runner=runner).execute(
                    planned,
                    ExecutionContext(
                        root,
                        uv_path=uv,
                        api_python_path=selected_python,
                        path_entries=(root,),
                    ),
                    cancellation=CancellationToken(),
                    prior_results=(),
                    owned_resources=(),
                    register_owned_resource=lambda _handle: None,
                )

            self.assertGreaterEqual(len(observed), 1)
            self.assertEqual(observed[0], selected_python)
            self.assertEqual(result.status, ActionStatus.SUCCESS, result.error_code)
            self.assertEqual(
                runner.calls[0][1][runner.calls[0][1].index("--python") + 1],
                str(selected_python),
            )

    def test_api_sync_blocks_existing_invalid_venv_before_mutation(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.write_requirements(root)
            api_root = root / "apps" / "api"
            venv = api_root / ".venv"
            venv.mkdir()
            (venv / "unexpected.txt").write_text("do not replace", encoding="utf-8")
            uv = root / "uv"
            uv.touch(mode=0o700)
            python = root / "python"
            python.touch(mode=0o700)
            runner = FakeCommandRunner()
            result = MacOSInstallerAdapter(runner=runner).execute(
                InstallAction(
                    "api.sync",
                    ActionType.SYNC,
                    ("dependencies.api",),
                    description_key="test.action",
                    description_params={"python_requirement": ">=3.13"},
                ),
                ExecutionContext(root, uv_path=uv, api_python_path=python),
                cancellation=CancellationToken(),
                prior_results=(),
                owned_resources=(),
                register_owned_resource=lambda _handle: None,
            )
            self.assertEqual(result.status, ActionStatus.FAILED)
            self.assertEqual(result.error_code, "installer.api_venv_invalid")
            self.assertEqual(runner.calls, [])
            self.assertEqual((venv / "unexpected.txt").read_text(), "do not replace")

    def test_api_sync_blocks_unsafe_venv_write_directory_before_runner(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            root = base / "repository"
            self.write_requirements(root)
            api_root = root / "apps" / "api"
            venv = api_root / ".venv"
            (venv / "bin").mkdir(parents=True)
            (venv / "pyvenv.cfg").write_text("home = /usr/bin\n", encoding="utf-8")
            external = base / "outside-site-packages"
            external.mkdir()
            (venv / "lib").mkdir()
            (venv / "lib" / "python3.13").mkdir()
            (venv / "lib" / "python3.13" / "site-packages").symlink_to(external)
            python = venv / "bin" / "python"
            python.write_text("synthetic", encoding="utf-8")
            python.chmod(0o700)
            uv = root / "uv"
            uv.touch(mode=0o700)
            runner = FakeCommandRunner()
            result = MacOSInstallerAdapter(runner=runner).execute(
                InstallAction(
                    "api.sync",
                    ActionType.SYNC,
                    ("dependencies.api",),
                    description_key="test.action",
                    description_params={"python_requirement": ">=3.13"},
                ),
                ExecutionContext(root, uv_path=uv, api_python_path=python),
                cancellation=CancellationToken(),
                prior_results=(),
                owned_resources=(),
                register_owned_resource=lambda _handle: None,
            )
            self.assertEqual(result.error_code, "installer.api_venv_invalid")
            self.assertEqual(runner.calls, [])
            self.assertEqual(list(external.iterdir()), [])

    def test_api_sync_rejects_explicit_different_venv_target_before_runner(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.write_requirements(root)
            uv = root / "uv"
            uv.touch(mode=0o700)
            python = root / "python"
            python.touch(mode=0o700)
            runner = FakeCommandRunner()
            result = MacOSInstallerAdapter(runner=runner).execute(
                InstallAction(
                    "api.sync",
                    ActionType.SYNC,
                    ("dependencies.api",),
                    description_key="test.action",
                    description_params={"python_requirement": ">=3.13"},
                ),
                ExecutionContext(
                    root,
                    uv_path=uv,
                    api_python_path=python,
                    api_venv_path=root / "alternate-api-venv",
                ),
                cancellation=CancellationToken(),
                prior_results=(),
                owned_resources=(),
                register_owned_resource=lambda _handle: None,
            )
            self.assertEqual(result.error_code, "installer.api_venv_invalid")
            self.assertEqual(runner.calls, [])

    def test_api_sync_does_not_handoff_when_post_sync_python_validation_fails(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.write_requirements(root)
            api_root = root / "apps" / "api"
            api_root.mkdir(parents=True, exist_ok=True)
            python = api_root / ".venv" / "bin" / "python"
            uv = root / "uv"
            uv.touch(mode=0o700)
            selected_python = root / "base-python"
            selected_python.touch(mode=0o700)
            runner = FakeCommandRunner()
            planned = InstallAction(
                "api.sync",
                ActionType.SYNC,
                ("dependencies.api",),
                description_key="test.action",
                description_params={"python_requirement": ">=3.13"},
            )
            with (
                patch(
                    "setup_cli.installation.macos._tool",
                    return_value=CheckResult(
                        "tool.python",
                        "tool",
                        Status.PASS,
                        "ok",
                        detected_version="3.13.0",
                    ),
                ),
                patch(
                    "setup_cli.installation.macos._api_venv_python",
                    side_effect=lambda _root, _selected, target: (
                        python if target.exists() else None
                    ),
                ),
                patch(
                    "setup_cli.installation.macos._python_tool_check",
                    side_effect=(
                        CheckResult("tool.python", "tool", Status.PASS, "ok"),
                        CheckResult("tool.python", "tool", Status.ERROR, "invalid"),
                    ),
                ),
            ):
                result = MacOSInstallerAdapter(runner=runner).execute(
                    planned,
                    ExecutionContext(
                        root,
                        uv_path=uv,
                        api_python_path=selected_python,
                        api_base_python_path=selected_python,
                        api_base_python_identity="synthetic identity",
                    ),
                    cancellation=CancellationToken(),
                    prior_results=(),
                    owned_resources=(),
                    register_owned_resource=lambda _handle: None,
                )
            self.assertEqual(result.status, ActionStatus.FAILED)
            self.assertEqual(result.error_code, "installer.api_venv_invalid")
            self.assertIsNone(result.context_update)
            self.assertEqual(len(runner.calls), 1)

    def test_api_sync_does_not_handoff_when_post_sync_site_packages_becomes_unsafe(
        self,
    ):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.write_requirements(root)
            uv = root / "uv"
            uv.touch(mode=0o700)
            selected_python = root / "base-python"
            selected_python.touch(mode=0o700)
            outside = root / "outside-site-packages"
            outside.mkdir()

            class UnsafePostSyncRunner(FakeCommandRunner):
                def run(
                    self, executable, args, context, *, cwd, cancellation, **kwargs
                ):
                    result = super().run(
                        executable,
                        args,
                        context,
                        cwd=cwd,
                        cancellation=cancellation,
                        **kwargs,
                    )
                    site = (
                        root
                        / "apps"
                        / "api"
                        / ".venv"
                        / "lib"
                        / "python3.13"
                        / "site-packages"
                    )
                    site.rmdir()
                    site.symlink_to(outside, target_is_directory=True)
                    return result

            runner = UnsafePostSyncRunner()
            planned = InstallAction(
                "api.sync",
                ActionType.SYNC,
                ("dependencies.api",),
                description_key="test.action",
                description_params={"python_requirement": ">=3.13"},
            )
            with (
                patch(
                    "setup_cli.installation.macos._tool",
                    return_value=CheckResult(
                        "tool.python",
                        "tool",
                        Status.PASS,
                        "ok",
                        detected_version="3.13.0",
                    ),
                ),
                patch(
                    "setup_cli.installation.macos._python_tool_check",
                    return_value=CheckResult(
                        "tool.python",
                        "tool",
                        Status.PASS,
                        "ok",
                        detected_version="3.13.0",
                    ),
                ),
            ):
                result = MacOSInstallerAdapter(runner=runner).execute(
                    planned,
                    ExecutionContext(root, uv_path=uv, api_python_path=selected_python),
                    cancellation=CancellationToken(),
                    prior_results=(),
                    owned_resources=(),
                    register_owned_resource=lambda _handle: None,
                )
            self.assertEqual(result.error_code, "installer.api_venv_invalid")
            self.assertIsNone(result.context_update)
            self.assertEqual(len(runner.calls), 1)
            self.assertEqual(list(outside.iterdir()), [])

    def test_api_sync_rejects_replaced_existing_interpreter(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.write_requirements(root)
            api_root = root / "apps" / "api"
            venv = api_root / ".venv"
            python = venv / "bin" / "python"
            (venv / "bin").mkdir(parents=True)
            (venv / "lib" / "python3.13" / "site-packages").mkdir(parents=True)
            (venv / "pyvenv.cfg").write_text("home = /usr/bin\n", encoding="utf-8")
            python.write_text("original interpreter", encoding="utf-8")
            python.chmod(0o700)
            uv = root / "uv"
            uv.touch(mode=0o700)
            replacement = root / "replacement-python"
            replacement.write_text("replacement interpreter", encoding="utf-8")
            replacement.chmod(0o700)

            class ReplacingInterpreterRunner(FakeCommandRunner):
                def run(
                    self, executable, args, context, *, cwd, cancellation, **kwargs
                ):
                    result = super().run(
                        executable,
                        args,
                        context,
                        cwd=cwd,
                        cancellation=cancellation,
                        **kwargs,
                    )
                    python.unlink()
                    python.symlink_to(replacement)
                    return result

            runner = ReplacingInterpreterRunner()
            planned = InstallAction(
                "api.sync",
                ActionType.SYNC,
                ("dependencies.api",),
                description_key="test.action",
                description_params={"python_requirement": ">=3.13"},
            )
            with patch(
                "setup_cli.installation.macos._python_tool_check",
                return_value=CheckResult(
                    "tool.python", "tool", Status.PASS, "ok", detected_version="3.13.0"
                ),
            ):
                result = MacOSInstallerAdapter(runner=runner).execute(
                    planned,
                    ExecutionContext(
                        root, uv_path=uv, api_python_path=python, api_venv_path=venv
                    ),
                    cancellation=CancellationToken(),
                    prior_results=(),
                    owned_resources=(),
                    register_owned_resource=lambda _handle: None,
                )
            self.assertEqual(result.error_code, "installer.api_venv_invalid")
            self.assertIsNone(result.context_update)
            self.assertEqual(len(runner.calls), 1)

    def test_node_reuse_probes_and_hands_off_same_path(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.write_requirements(root)
            executable = root / "path-node"
            executable.write_text("synthetic", encoding="utf-8")
            executable.chmod(0o700)
            adapter = MacOSInstallerAdapter(runner=FakeCommandRunner())
            planned = action("node.reuse", ActionType.REUSE, required_version=">=20")
            with (
                patch(
                    "setup_cli.installation.macos._find_executable",
                    return_value=executable,
                ),
                patch(
                    "setup_cli.installation.macos._inspect_tool",
                    return_value=CheckResult(
                        "tool.node",
                        "tool",
                        Status.PASS,
                        "ok",
                        detected_version="22.1.0",
                    ),
                ) as inspect,
            ):
                result = adapter.execute(
                    planned,
                    ExecutionContext(root),
                    cancellation=CancellationToken(),
                    prior_results=(),
                    owned_resources=(),
                    register_owned_resource=lambda _handle: None,
                )
            self.assertEqual(result.status, ActionStatus.SUCCESS)
            self.assertEqual(result.context_update.executable, executable)
            self.assertEqual(inspect.call_args.args[2], executable)

    def test_real_planner_executor_and_macos_adapter_handoff_node_to_frontend(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.write_requirements(root)
            node = root / "prepared-node"
            pnpm = root / "pnpm.cjs"
            node.write_text("synthetic node", encoding="utf-8")
            node.chmod(0o700)
            pnpm.write_text("console.log('10.33.0')\n", encoding="utf-8")
            pnpm.chmod(0o700)
            checks = [
                CheckResult(
                    check_id,
                    "synthetic",
                    Status.FAIL if check_id == "dependencies.frontend" else Status.PASS,
                    "synthetic result",
                    required=check_id
                    not in {"tool.homebrew", "service.api", "service.frontend"},
                    detected_version={
                        "tool.node": "22.0.0",
                        "tool.pnpm": "10.33.0",
                        "tool.uv": "0.8.0",
                        "tool.python": "3.13.0",
                    }.get(check_id),
                    model_name=(
                        "llama3"
                        if check_id == "ollama.chat_model"
                        else "nomic-embed-text"
                        if check_id == "ollama.embedding_model"
                        else None
                    ),
                )
                for check_id in CHECK_IDS
            ]
            report = DoctorReport(
                {
                    "operating_system": "Darwin",
                    "architecture": "arm64",
                    "supported": True,
                },
                checks,
            )
            options = PlannerOptions(
                configuration=ConfigurationFacts(
                    state=ConfigurationState.VALID_OLLAMA,
                    chat_model="llama3",
                    embedding_model="nomic-embed-text",
                    jwt_secret_validated=True,
                    embedding_dimension=768,
                    ollama_base_url="http://localhost:11434",
                ),
                widget_bundle_present=True,
                bootstrap_ready=True,
            )
            planned = plan_installation(report, root, options)
            self.assertTrue(planned.is_executable, planned.blocking_issues)
            context = ExecutionContext(root, pnpm_path=pnpm)
            macos = MacOSInstallerAdapter(runner=FakeCommandRunner())

            class Composite:
                name = "test-composite"

                def __init__(self):
                    self.seen = []

                def supports(self, _platform_info):
                    return True

                def supports_action(self, _action):
                    # Test-only stand-in for Phase 2.6; production support remains
                    # limited to actions accepted by MacOSInstallerAdapter.
                    return True

                def execute(self, action, current_context, **kwargs):
                    self.seen.append((action.action_id, current_context))
                    if action.action_id in {
                        "node.reuse",
                        "pnpm.reuse",
                        "frontend.sync",
                    }:
                        return macos.execute(action, current_context, **kwargs)
                    if action.action_id == "bootstrap.verify":
                        return ActionResult(
                            action.action_id,
                            ActionStatus.SUCCESS,
                            "test.bootstrap.ready",
                            bootstrap_ready=True,
                        )
                    if action.action_id == "installation.verify":
                        return ActionResult(
                            action.action_id,
                            ActionStatus.FAILED,
                            "test.final.not_reached",
                        )
                    evidence = tuple(
                        ConditionEvidence(
                            check_id,
                            ConditionOutcome.PRESENT,
                            model_name=action.model_name,
                            service_endpoint=action.service_endpoint,
                        )
                        for check_id in action.check_ids
                        if check_id
                        in {
                            "ollama.service",
                            "ollama.chat_model",
                            "ollama.embedding_model",
                        }
                    )
                    return ActionResult(
                        action.action_id,
                        ActionStatus.SUCCESS,
                        "test.synthetic.success",
                        satisfied_check_ids=action.check_ids,
                        satisfied_verification_ids=action.verification_ids,
                        condition_evidence=evidence,
                    )

            composite = Composite()
            approvals = frozenset(
                action.action_id
                for action in planned.plan.actions
                if action.confirmation_type == ConfirmationType.INDIVIDUAL
            )
            authorization = ExecutionAuthorization(
                planning_fingerprint(planned, context), True, approvals
            )
            with (
                patch(
                    "setup_cli.installation.executor.platform",
                    SimpleNamespace(system=lambda: "Darwin", machine=lambda: "arm64"),
                ),
                patch(
                    "setup_cli.installation.macos._find_executable",
                    side_effect=lambda name, _ctx: node if name == "node" else pnpm,
                ),
                patch(
                    "setup_cli.installation.macos._inspect_tool",
                    side_effect=lambda check_id, *_args: CheckResult(
                        check_id,
                        "tool",
                        Status.PASS,
                        "ok",
                        detected_version="10.33.0"
                        if check_id == "tool.pnpm"
                        else "22.0.0",
                    ),
                ),
                patch(
                    "setup_cli.installation.macos._frontend_dependencies",
                    return_value=CheckResult(
                        "dependencies.frontend", "dependency", Status.PASS, "ok"
                    ),
                ),
            ):
                result = execute_installation(
                    planned, context, composite, authorization
                )

            frontend_calls = [
                selected
                for action_id, selected in composite.seen
                if action_id == "frontend.sync"
            ]
            frontend_call = frontend_calls[0] if frontend_calls else None
            self.assertIsNotNone(
                frontend_call,
                (
                    composite.seen,
                    [
                        (item.action_id, item.status.value, item.error_code)
                        for item in result.action_results
                    ],
                ),
            )
            self.assertEqual(frontend_call.node_path, node)
            self.assertEqual(frontend_call.pnpm_path, pnpm)
            self.assertIsNone(context.node_path)

    def test_api_python_discovery_prefers_venv_and_does_not_fallback_if_invalid(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            venv = root / "apps" / "api" / ".venv"
            python = venv / "bin" / "python"
            python.parent.mkdir(parents=True)
            python.write_text("synthetic", encoding="utf-8")
            (venv / "pyvenv.cfg").write_text("home = /usr/bin\n", encoding="utf-8")
            context = ExecutionContext(root)
            with patch(
                "setup_cli.installation.macos._find_python",
                side_effect=AssertionError("PATH fallback must not run"),
            ):
                self.assertEqual(_selected_tool(context, "api_python"), python)

            python.unlink()
            with patch(
                "setup_cli.installation.macos._find_python",
                side_effect=AssertionError("invalid venv must not fall back"),
            ):
                self.assertIsNone(_selected_tool(context, "api_python"))

    def test_explicit_missing_tool_path_does_not_fall_back(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            context = ExecutionContext(root, node_path=root / "missing-node")
            with patch(
                "setup_cli.installation.macos._find_executable",
                side_effect=AssertionError("explicit selection must not fall back"),
            ):
                self.assertEqual(_selected_tool(context, "node"), root / "missing-node")

    def test_pnpm_requirement_probe_uses_selected_node_runtime(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.write_requirements(root)
            node = root / "node"
            node.write_text("synthetic", encoding="utf-8")
            node.chmod(0o700)
            pnpm = root / "pnpm.cjs"
            pnpm.write_text("console.log('10.33.0')\n", encoding="utf-8")
            pnpm.chmod(0o700)
            context = ExecutionContext(root, node_path=node)
            with patch(
                "setup_cli.installation.macos._tool",
                return_value=CheckResult(
                    "tool.pnpm", "tool", Status.PASS, "ok", detected_version="10.33.0"
                ),
            ) as tool_probe:
                check = _inspect_tool("tool.pnpm", "pnpm", pnpm, context)
            self.assertEqual(check.status, Status.PASS)
            self.assertEqual(tool_probe.call_args.args[1][:2], [str(node), str(pnpm)])

    def test_repository_requirement_change_blocks_old_dependency_action(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.write_requirements(root)
            node = root / "node"
            pnpm = root / "pnpm.cjs"
            node.write_text("synthetic", encoding="utf-8")
            pnpm.write_text("console.log('10.33.0')\n", encoding="utf-8")
            (root / "package.json").write_text(
                json.dumps(
                    {
                        "engines": {"node": ">=22"},
                        "packageManager": "pnpm@10.33.0",
                    }
                ),
                encoding="utf-8",
            )
            runner = FakeCommandRunner()
            adapter = MacOSInstallerAdapter(runner=runner)
            planned = InstallAction(
                "frontend.sync",
                ActionType.SYNC,
                ("dependencies.frontend",),
                description_key="test.action",
                description_params={
                    "node_requirement": ">=20",
                    "pnpm_version": "10.33.0",
                    "preferred_node": "",
                },
            )
            result = adapter.execute(
                planned,
                ExecutionContext(root, node_path=node, pnpm_path=pnpm),
                cancellation=CancellationToken(),
                prior_results=(),
                owned_resources=(),
                register_owned_resource=lambda _handle: None,
            )
            self.assertEqual(
                result.error_code, "installer.repository_requirement_mismatch"
            )
            self.assertEqual(runner.calls, [])

    def test_adapter_and_planner_share_repository_requirement_parser(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.write_requirements(root)
            (root / ".nvmrc").write_text("v22\n", encoding="utf-8")
            cases = (
                ("node.reuse", ActionType.REUSE, "node", ">=20", "22"),
                ("pnpm.reuse", ActionType.REUSE, "pnpm", "==10.33.0", None),
                ("api_python.reuse", ActionType.REUSE, "api_python", ">=3.13", None),
                ("uv.reuse", ActionType.REUSE, "uv", None, None),
            )
            for action_id, kind, tool, requirement, preferred in cases:
                with self.subTest(action_id=action_id):
                    params = {}
                    if requirement is not None:
                        params["required_version"] = requirement
                    if preferred is not None:
                        params["preferred_version"] = preferred
                    self.assertTrue(
                        _action_requirement_matches(
                            action(action_id, kind, **params), tool, root
                        )
                    )

            stale_node_action = action(
                "node.reuse",
                ActionType.REUSE,
                required_version=">=20",
                preferred_version="22",
            )
            (root / "package.json").write_text(
                json.dumps(
                    {
                        "engines": {"node": ">=22"},
                        "packageManager": "pnpm@10.33.0",
                    }
                ),
                encoding="utf-8",
            )
            self.assertFalse(
                _action_requirement_matches(stale_node_action, "node", root)
            )

    def test_missing_or_invalid_homebrew_fails_before_mutation(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.write_requirements(root)
            runner = FakeCommandRunner()
            adapter = MacOSInstallerAdapter(runner=runner)
            planned = action(
                "node.install", ActionType.INSTALL, required_version=">=20"
            )
            with (
                patch(
                    "setup_cli.installation.macos._inspect_tool",
                    return_value=CheckResult(
                        "tool.node", "tool", Status.FAIL, "missing"
                    ),
                ),
                patch("setup_cli.installation.macos._find_brew", return_value=None),
            ):
                result = adapter.execute(
                    planned,
                    ExecutionContext(root),
                    cancellation=CancellationToken(),
                    prior_results=(),
                    owned_resources=(),
                    register_owned_resource=lambda _handle: None,
                )
            self.assertEqual(result.error_code, "installer.homebrew_required")
            self.assertEqual(runner.calls, [])

            with (
                patch(
                    "setup_cli.installation.macos._inspect_tool",
                    side_effect=(
                        CheckResult("tool.node", "tool", Status.FAIL, "missing"),
                        CheckResult("tool.homebrew", "tool", Status.ERROR, "invalid"),
                    ),
                ),
                patch(
                    "setup_cli.installation.macos._find_brew",
                    return_value=Path("/fake/brew"),
                ),
            ):
                invalid_brew = adapter.execute(
                    planned,
                    ExecutionContext(root),
                    cancellation=CancellationToken(),
                    prior_results=(),
                    owned_resources=(),
                    register_owned_resource=lambda _handle: None,
                )
            self.assertEqual(invalid_brew.error_code, "installer.homebrew_invalid")
            self.assertEqual(runner.calls, [])

    def test_widget_build_verifies_consumed_artifact(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.write_requirements(root)
            node = root / "node"
            pnpm = root / "pnpm"
            node.write_text("synthetic", encoding="utf-8")
            node.chmod(0o700)
            pnpm.write_text("#!/usr/bin/env node\n", encoding="utf-8")
            pnpm.chmod(0o700)
            context = ExecutionContext(root, node_path=node, pnpm_path=pnpm)
            runner = FakeCommandRunner()
            adapter = MacOSInstallerAdapter(runner=runner)
            planned = InstallAction(
                "widget.build",
                ActionType.BUILD,
                description_key="test.action",
                verification_ids=("widget.bundle",),
                description_params={
                    "node_requirement": ">=20",
                    "pnpm_version": "10.33.0",
                    "preferred_node": "",
                },
            )
            with patch(
                "setup_cli.installation.macos._inspect_tool",
                return_value=CheckResult(
                    "tool.pnpm", "tool", Status.PASS, "ok", detected_version="10.33.0"
                ),
            ):
                result = adapter.execute(
                    planned,
                    context,
                    cancellation=CancellationToken(),
                    prior_results=(),
                    owned_resources=(),
                    register_owned_resource=lambda _handle: None,
                )
            self.assertEqual(result.status, ActionStatus.SUCCESS)
            self.assertEqual(result.satisfied_verification_ids, ("widget.bundle",))
            self.assertEqual(runner.calls[0][0], node)
            self.assertEqual(
                runner.calls[0][1], (str(pnpm), "--filter", "@embaid/widget", "build")
            )

    def test_widget_build_accepts_same_content_rebuilt_to_new_artifact(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.write_requirements(root)
            node = root / "node"
            node.touch(mode=0o700)
            pnpm = root / "pnpm.cjs"
            pnpm.write_text("console.log('10.33.0')\n", encoding="utf-8")
            artifact = root / "apps" / "widget" / "dist" / "widget.js"
            artifact.parent.mkdir(parents=True)
            artifact.write_text("same bundle", encoding="utf-8")

            class ReplacingRunner(FakeCommandRunner):
                def run(self, executable, args, context, **kwargs):
                    self.calls.append((executable, args, kwargs["cwd"]))
                    replacement = artifact.with_suffix(".candidate")
                    replacement.write_text("same bundle", encoding="utf-8")
                    replacement.replace(artifact)
                    return InstallCommandResult(0)

            runner = ReplacingRunner()
            planned = InstallAction(
                "widget.build",
                ActionType.BUILD,
                description_key="test.action",
                verification_ids=("widget.bundle",),
                description_params={
                    "node_requirement": ">=20",
                    "pnpm_version": "10.33.0",
                    "preferred_node": "",
                },
            )
            with patch(
                "setup_cli.installation.macos._inspect_tool",
                return_value=CheckResult(
                    "tool.pnpm", "tool", Status.PASS, "ok", detected_version="10.33.0"
                ),
            ):
                result = MacOSInstallerAdapter(runner=runner).execute(
                    planned,
                    ExecutionContext(root, node_path=node, pnpm_path=pnpm),
                    cancellation=CancellationToken(),
                    prior_results=(),
                    owned_resources=(),
                    register_owned_resource=lambda _handle: None,
                )
            self.assertEqual(result.status, ActionStatus.SUCCESS)
            self.assertEqual(result.satisfied_verification_ids, ("widget.bundle",))

    def test_widget_build_rejects_unsafe_prebuild_paths_before_runner(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            root = base / "repository"
            self.write_requirements(root)
            outside = base / "outside"
            outside.mkdir()
            external_file = outside / "widget.js"
            external_file.write_text("untouched", encoding="utf-8")
            widget = root / "apps" / "widget"
            dist = widget / "dist"
            dist.symlink_to(outside, target_is_directory=True)
            node = root / "node"
            node.touch(mode=0o700)
            pnpm = root / "pnpm.cjs"
            pnpm.write_text("console.log('10.33.0')\n", encoding="utf-8")
            runner = FakeCommandRunner()
            result = MacOSInstallerAdapter(runner=runner).execute(
                InstallAction(
                    "widget.build",
                    ActionType.BUILD,
                    description_key="test.action",
                    verification_ids=("widget.bundle",),
                    description_params={
                        "node_requirement": ">=20",
                        "pnpm_version": "10.33.0",
                        "preferred_node": "",
                    },
                ),
                ExecutionContext(root, node_path=node, pnpm_path=pnpm),
                cancellation=CancellationToken(),
                prior_results=(),
                owned_resources=(),
                register_owned_resource=lambda _handle: None,
            )
            self.assertEqual(result.error_code, "installer.widget_bundle_invalid")
            self.assertEqual(runner.calls, [])
            self.assertEqual(external_file.read_text(encoding="utf-8"), "untouched")

            dist.unlink()
            dist.mkdir()
            artifact = dist / "widget.js"
            artifact.symlink_to(external_file)
            result = MacOSInstallerAdapter(runner=runner).execute(
                InstallAction(
                    "widget.build",
                    ActionType.BUILD,
                    description_key="test.action",
                    verification_ids=("widget.bundle",),
                    description_params={
                        "node_requirement": ">=20",
                        "pnpm_version": "10.33.0",
                        "preferred_node": "",
                    },
                ),
                ExecutionContext(root, node_path=node, pnpm_path=pnpm),
                cancellation=CancellationToken(),
                prior_results=(),
                owned_resources=(),
                register_owned_resource=lambda _handle: None,
            )
            self.assertEqual(result.error_code, "installer.widget_bundle_invalid")
            self.assertEqual(runner.calls, [])
            self.assertEqual(external_file.read_text(encoding="utf-8"), "untouched")

    @unittest.skipUnless(hasattr(os, "mkfifo"), "FIFO creation is POSIX-only")
    def test_widget_fifo_is_rejected_before_any_blocking_open_or_runner(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.write_requirements(root)
            artifact = root / "apps" / "widget" / "dist" / "widget.js"
            artifact.parent.mkdir(parents=True)
            os.mkfifo(artifact)
            runner = FakeCommandRunner()
            result = MacOSInstallerAdapter(runner=runner).execute(
                InstallAction(
                    "widget.build",
                    ActionType.BUILD,
                    description_key="test.action",
                    verification_ids=("widget.bundle",),
                    description_params={
                        "node_requirement": ">=20",
                        "pnpm_version": "10.33.0",
                        "preferred_node": "",
                    },
                ),
                ExecutionContext(root),
                cancellation=CancellationToken(),
                prior_results=(),
                owned_resources=(),
                register_owned_resource=lambda _handle: None,
            )
            self.assertEqual(result.error_code, "installer.widget_bundle_invalid")
            self.assertEqual(runner.calls, [])

    def test_widget_build_does_not_accept_unchanged_stale_artifact(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.write_requirements(root)
            node = root / "node"
            node.touch(mode=0o700)
            pnpm = root / "pnpm.cjs"
            pnpm.write_text("console.log('10.33.0')\n", encoding="utf-8")
            artifact = root / "apps" / "widget" / "dist" / "widget.js"
            artifact.parent.mkdir(parents=True)
            artifact.write_text("stale bundle", encoding="utf-8")
            runner = FakeCommandRunner()
            runner.run = lambda *args, **kwargs: InstallCommandResult(0)
            planned = InstallAction(
                "widget.build",
                ActionType.BUILD,
                description_key="test.action",
                verification_ids=("widget.bundle",),
                description_params={
                    "node_requirement": ">=20",
                    "pnpm_version": "10.33.0",
                    "preferred_node": "",
                },
            )
            with patch(
                "setup_cli.installation.macos._inspect_tool",
                return_value=CheckResult(
                    "tool.pnpm", "tool", Status.PASS, "ok", detected_version="10.33.0"
                ),
            ):
                result = MacOSInstallerAdapter(runner=runner).execute(
                    planned,
                    ExecutionContext(root, node_path=node, pnpm_path=pnpm),
                    cancellation=CancellationToken(),
                    prior_results=(),
                    owned_resources=(),
                    register_owned_resource=lambda _handle: None,
                )
            self.assertEqual(result.status, ActionStatus.FAILED)
            self.assertEqual(result.error_code, "installer.widget_bundle_invalid")
            self.assertEqual(result.satisfied_verification_ids, ())
            artifact.unlink()
            with patch(
                "setup_cli.installation.macos._inspect_tool",
                return_value=CheckResult(
                    "tool.pnpm", "tool", Status.PASS, "ok", detected_version="10.33.0"
                ),
            ):
                missing_result = MacOSInstallerAdapter(runner=runner).execute(
                    planned,
                    ExecutionContext(root, node_path=node, pnpm_path=pnpm),
                    cancellation=CancellationToken(),
                    prior_results=(),
                    owned_resources=(),
                    register_owned_resource=lambda _handle: None,
                )
            self.assertEqual(missing_result.status, ActionStatus.FAILED)
            self.assertEqual(
                missing_result.error_code, "installer.widget_bundle_invalid"
            )
            self.assertEqual(missing_result.satisfied_verification_ids, ())

    def test_widget_verify_is_read_only_and_rejects_unsafe_artifact(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.write_requirements(root)
            artifact = root / "apps" / "widget" / "dist" / "widget.js"
            artifact.parent.mkdir(parents=True)
            outside = root.parent / f"{root.name}-external-widget.js"
            outside.write_text("synthetic", encoding="utf-8")
            try:
                artifact.symlink_to(outside)
                runner = FakeCommandRunner()
                result = MacOSInstallerAdapter(runner=runner).execute(
                    InstallAction(
                        "widget.verify",
                        ActionType.VERIFY,
                        description_key="test.action",
                        verification_ids=("widget.bundle",),
                        description_params={
                            "node_requirement": ">=20",
                            "pnpm_version": "10.33.0",
                            "preferred_node": "",
                        },
                    ),
                    ExecutionContext(root),
                    cancellation=CancellationToken(),
                    prior_results=(),
                    owned_resources=(),
                    register_owned_resource=lambda _handle: None,
                )
                self.assertEqual(result.status, ActionStatus.FAILED)
                self.assertEqual(runner.calls, [])
                self.assertTrue(outside.exists())
            finally:
                outside.unlink(missing_ok=True)
