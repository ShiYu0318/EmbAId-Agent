from __future__ import annotations

import io
import json
import os
import re
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from rich.console import Console
from setup_cli.core.commands import CommandResult, run_command
from setup_cli.core.models import CheckResult, ProbeFailureReason, Status
from setup_cli.deployments.local import (
    diagnose_ollama_installation_target,
    run_diagnostics,
)
from setup_cli.installation.command import InstallCommandResult
from setup_cli.installation.configuration import ConfigurationManager
from setup_cli.installation.context import ExecutionContext
from setup_cli.installation.executor import (
    ExecutionAuthorization,
    _safe_post_install_diagnostic,
    _validate_context_update,
    execute_installation,
    planning_fingerprint,
)
from setup_cli.installation.macos import (
    MacOSInstallerAdapter,
    _find_brew,
    _formula_prefix_valid,
    _inspect_tool,
    _post_install_diagnostic,
)
from setup_cli.installation.models import (
    ActionResult,
    ActionStatus,
    ActionType,
    CancellationToken,
    ConditionEvidence,
    ConditionOutcome,
    ConfirmationType,
    ExecutableDiscovery,
    ExecutablePathClass,
    InstallAction,
    InstallationPlan,
    InstallationResult,
    InstallationStatus,
    PostInstallDiagnostic,
    PostInstallStage,
    PostInstallTool,
    SetupMode,
)
from setup_cli.installation.planner import plan_installation
from setup_cli.providers.ollama import (
    check_installation_in_context,
)
from setup_cli.providers.ollama import (
    check_installation_in_context as check_ollama_cli,
)
from setup_cli.ui.wizard_terminal import RichWizardInteraction


def _write_executable(path: Path, body: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8")
    path.chmod(0o700)


def _brew_executable(homebrew: Path) -> Path:
    """Use a Windows-discoverable suffix for the synthetic command fixture."""
    return homebrew / "bin" / ("brew.exe" if os.name == "nt" else "brew")


def _posix_homebrew_formula_test(test):
    return unittest.skipUnless(
        os.name == "posix",
        "Homebrew formula fixture requires POSIX paths, executable scripts and symlinks",
    )(test)


def _node_install_action() -> InstallAction:
    return InstallAction(
        "node.install",
        ActionType.INSTALL,
        ("tool.node",),
        description_key="test.node.install",
        description_params={"required_version": ">=20", "preferred_version": "22"},
    )


def _ollama_install_action() -> InstallAction:
    return InstallAction(
        "ollama.install",
        ActionType.INSTALL,
        ("ollama.installed",),
        description_key="test.ollama.install",
    )


class _FormulaRunner:
    def __init__(
        self,
        root: Path,
        formula: str,
        binary: str,
        body: str,
        file_state: str = "regular",
    ) -> None:
        self.root = root
        self.formula = formula
        self.binary = binary
        self.body = body
        self.file_state = file_state
        self.cellar_version = "22.24.0" if formula == "node@22" else "0.40.21"
        self.prefix = root / "opt" / formula
        self.calls: list[tuple[Path, tuple[str, ...]]] = []
        self.created_symlinks: list[Path] = []

    def run(self, executable, args, context, **_kwargs):
        self.calls.append((executable, args))
        if args == ("install", self.formula):
            cellar = self.root / "Cellar" / self.formula / self.cellar_version
            target = cellar / "bin" / self.binary
            if self.file_state == "unsafe_link":
                outside = self.root.parent / "outside-tool"
                _write_executable(outside, self.body)
                target.parent.mkdir(parents=True, exist_ok=True)
                target.symlink_to(outside)
            elif self.file_state != "missing":
                _write_executable(target, self.body)
                if self.file_state == "not_executable":
                    target.chmod(0o600)
            opt_formula = self.root / "opt" / self.formula
            opt_formula.parent.mkdir(parents=True, exist_ok=True)
            opt_formula.symlink_to(
                Path("..") / "Cellar" / self.formula / self.cellar_version
            )
            self.created_symlinks.append(opt_formula)
            path_link = self.root / "bin" / self.binary
            path_link.parent.mkdir(parents=True, exist_ok=True)
            path_link.symlink_to(
                Path("..") / "opt" / self.formula / "bin" / self.binary
            )
            self.created_symlinks.append(path_link)
            return InstallCommandResult(0)
        if args == ("--prefix", self.formula):
            return InstallCommandResult(0, f"{self.prefix}\n")
        return InstallCommandResult(1)


class PostInstallDiagnosticsTests(unittest.TestCase):
    def setUp(self):
        # This module validates adapter diagnostics with synthetic tools and
        # runners; host support is tested at the executor/platform boundary.
        patcher = patch(
            "setup_cli.installation.macos.platform",
            SimpleNamespace(system=lambda: "Darwin", machine=lambda: "arm64"),
        )
        patcher.start()
        self.addCleanup(patcher.stop)

        probe_patcher = patch(
            "setup_cli.deployments.local.run_command",
            side_effect=self._run_script_probe_fixture,
        )
        probe_patcher.start()
        self.addCleanup(probe_patcher.stop)

    @staticmethod
    def _run_script_probe_fixture(command, **kwargs):
        """Interpret only the tiny echo/printf fixtures without a POSIX shell."""
        executable = Path(command[0])
        if not executable.is_absolute():
            environment = kwargs.get("env") or os.environ
            path_value = next(
                (value for key, value in environment.items() if key.lower() == "path"),
                None,
            )
            selected = shutil.which(command[0], path=path_value)
            if selected is None:
                return CommandResult(str(command[0]), None, error="not_found")
            executable = Path(selected)
        try:
            source = executable.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            return CommandResult(str(command[0]), None, error="not_found")
        exit_match = re.search(r"(?m)^\s*exit\s+(\d+)\s*$", source)
        if exit_match:
            return CommandResult(str(command[0]), int(exit_match.group(1)))
        output_parts = []
        for match in re.finditer(r"(?:printf|echo)\s+(['\"])(.*?)\1", source):
            output_parts.append(match.group(2).replace("\\n", "\n"))
            if match.group(0).lstrip().startswith("echo"):
                output_parts.append("\n")
        if not output_parts:
            return CommandResult(str(command[0]), 1)
        return CommandResult(str(command[0]), 0, "".join(output_parts))

    @staticmethod
    def _repo(root: Path) -> None:
        (root / "package.json").write_text(
            json.dumps(
                {
                    "engines": {"node": ">=20"},
                    "packageManager": "pnpm@10.33.0",
                }
            ),
            encoding="utf-8",
        )
        api = root / "apps" / "api"
        api.mkdir(parents=True)
        (api / "pyproject.toml").write_text(
            '[project]\nname = "fixture-api"\nversion = "0.0.0"\n'
            'requires-python = ">=3.13"\n',
            encoding="utf-8",
        )
        (root / ".nvmrc").write_text("22\n", encoding="utf-8")

    def test_fake_homebrew_discovery_uses_host_executable_suffix(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            homebrew = root / "homebrew"
            brew = _brew_executable(homebrew)
            _write_executable(brew, "printf 'Homebrew 7.0.20\\n'")
            context = ExecutionContext(root, path_entries=(brew.parent,))
            with patch.dict(os.environ, {"PATH": str(brew.parent)}):
                self.assertEqual(_find_brew(context), brew.absolute())

    def _execute_install(
        self, root: Path, homebrew: Path, action: InstallAction, runner: _FormulaRunner
    ):
        context = ExecutionContext(root, path_entries=(homebrew / "bin",))
        return MacOSInstallerAdapter(runner=runner).execute(
            action,
            context,
            cancellation=CancellationToken(),
            prior_results=(),
            owned_resources=(),
            register_owned_resource=lambda _handle: None,
        )

    def _formula_case(
        self, tool: str, body: str, *, prefix_in_cellar=False, file_state="regular"
    ):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "repo"
            root.mkdir()
            self._repo(root)
            homebrew = Path(temporary) / "homebrew"
            formula = "node@22" if tool == "node" else "ollama"
            binary = tool
            _write_executable(_brew_executable(homebrew), "printf 'Homebrew 7.0.20\\n'")
            runner = _FormulaRunner(homebrew, formula, binary, body, file_state)
            if prefix_in_cellar:
                runner.prefix = homebrew / "Cellar" / formula / runner.cellar_version
            action = (
                _node_install_action() if tool == "node" else _ollama_install_action()
            )
            context = ExecutionContext(root, path_entries=(homebrew / "bin",))
            with (
                patch("setup_cli.installation.macos._HOMEBREW_ROOTS", (homebrew,)),
                patch.dict(os.environ, {"PATH": str(homebrew / "bin")}),
            ):
                result = MacOSInstallerAdapter(runner=runner).execute(
                    action,
                    context,
                    cancellation=CancellationToken(),
                    prior_results=(),
                    owned_resources=(),
                    register_owned_resource=lambda _handle: None,
                )
            return result, runner, homebrew

    @_posix_homebrew_formula_test
    def test_node_install_uses_real_opt_cellar_and_bin_links(self):
        result, runner, homebrew = self._formula_case("node", "printf 'v22.24.0\\n'")
        self.assertEqual(
            result.status, ActionStatus.SUCCESS, result.post_install_diagnostic
        )
        self.assertEqual(result.satisfied_check_ids, ("tool.node",))
        self.assertEqual(
            result.context_update.executable,
            homebrew / "opt" / "node@22" / "bin" / "node",
        )
        self.assertEqual(len(runner.created_symlinks), 2)
        self.assertEqual(runner.calls[0][1], ("install", "node@22"))

    @_posix_homebrew_formula_test
    def test_node_handoff_is_executor_valid_and_doctor_rediscovers_path_link(self):
        with tempfile.TemporaryDirectory() as temporary:
            temporary_root = Path(temporary)
            root = temporary_root / "repo"
            root.mkdir()
            self._repo(root)
            homebrew = temporary_root / "homebrew"
            _write_executable(_brew_executable(homebrew), "printf 'Homebrew 7.0.20\\n'")
            runner = _FormulaRunner(homebrew, "node@22", "node", "printf 'v22.24.0\\n'")
            context = ExecutionContext(root, path_entries=(homebrew / "bin",))
            action = _node_install_action()
            with (
                patch("setup_cli.installation.macos._HOMEBREW_ROOTS", (homebrew,)),
                patch.dict(os.environ, {"PATH": str(homebrew / "bin")}),
            ):
                adapter_result = MacOSInstallerAdapter(runner=runner).execute(
                    action,
                    context,
                    cancellation=CancellationToken(),
                    prior_results=(),
                    owned_resources=(),
                    register_owned_resource=lambda _handle: None,
                )
                self.assertEqual(adapter_result.status, ActionStatus.SUCCESS)
                effective = _validate_context_update(action, adapter_result, context)
                self.assertEqual(
                    effective.node_path,
                    homebrew / "opt" / "node@22" / "bin" / "node",
                )
                reused = MacOSInstallerAdapter(runner=runner).execute(
                    InstallAction(
                        "node.reuse",
                        ActionType.REUSE,
                        ("tool.node",),
                        description_key="test.node.reuse",
                        description_params={
                            "required_version": ">=20",
                            "preferred_version": "22",
                        },
                    ),
                    effective,
                    cancellation=CancellationToken(),
                    prior_results=(),
                    owned_resources=(),
                    register_owned_resource=lambda _handle: None,
                )
                self.assertEqual(reused.status, ActionStatus.SUCCESS)

                # A fresh diagnostic context has no explicit selection and must
                # resolve the same Homebrew installation through PATH.
                discovered_context = ExecutionContext(
                    root, path_entries=(homebrew / "bin",)
                )
                _platform, checks = run_diagnostics(
                    root, execution_context=discovered_context
                )
            node = next(item for item in checks if item.check_id == "tool.node")
            self.assertEqual(node.status, Status.PASS, node)
            self.assertEqual(node.detected_version, "22.24.0")

    @_posix_homebrew_formula_test
    def test_executor_preserves_real_install_handoff_and_failure_diagnostics(self):
        from tools.setup_cli.tests.test_installation_executor import (
            doctor_report,
            options,
        )

        for probe_body, corrupt_diagnostic in (
            ("printf 'v22.24.0\\n'", None),
            ("exit 9", None),
            ("exit 9", "version"),
            ("exit 9", "tool"),
        ):
            with (
                self.subTest(corrupt_diagnostic=corrupt_diagnostic),
                tempfile.TemporaryDirectory() as temp,
            ):
                root = Path(temp) / "repo"
                root.mkdir()
                self._repo(root)
                homebrew = Path(temp) / "homebrew"
                _write_executable(
                    _brew_executable(homebrew), "printf 'Homebrew 7.0.20\\n'"
                )
                runner = _FormulaRunner(homebrew, "node@22", "node", probe_body)
                context = ExecutionContext(root, path_entries=(homebrew / "bin",))
                env_file = root / "apps/api/.env"
                env_file.parent.mkdir(parents=True, exist_ok=True)
                env_file.write_text(
                    "DEFAULT_CHAT_PROVIDER=ollama\n"
                    "DEFAULT_CHAT_MODEL=llama3\n"
                    "DEFAULT_EMBEDDING_PROVIDER=ollama\n"
                    "DEFAULT_EMBEDDING_MODEL=nomic-embed-text\n"
                    "EMBEDDING_DIMENSIONS=768\n"
                    "OLLAMA_BASE_URL=http://localhost:11434\n"
                    "JWT_SECRET=synthetic-jwt-secret-value-000000000000000000\n",
                    encoding="utf-8",
                )
                manager = ConfigurationManager(context, environ={})
                planned_options = options(configuration=manager.inspect().facts)
                planning = plan_installation(
                    doctor_report(
                        **{"tool.node": Status.FAIL, "tool.pnpm": Status.FAIL}
                    ),
                    root,
                    planned_options,
                )
                self.assertEqual(planning.blocking_issues, ())
                from setup_cli.wizard_orchestrator import _configuration_request

                preview = manager.preview(_configuration_request(planning))
                self.assertFalse(preview.blocked)
                self.assertTrue(manager.preview_matches_plan(planning, preview))
                approvals = frozenset(
                    action.action_id
                    for action in planning.plan.actions
                    if action.confirmation_type == ConfirmationType.INDIVIDUAL
                )
                authorization = ExecutionAuthorization(
                    planning_fingerprint(planning, context),
                    True,
                    approvals,
                    frozenset(
                        (action.action_id, preview.snapshot_id)
                        for action in planning.plan.actions
                        if action.action_id.startswith("config.")
                    ),
                )

                class Adapter(MacOSInstallerAdapter):
                    def __init__(
                        self,
                        selected_runner=runner,
                        tamper_diagnostic=corrupt_diagnostic,
                        selected_plan=planning,
                        selected_authorization=authorization,
                        selected_manager=manager,
                        selected_preview=preview,
                    ):
                        super().__init__(
                            runner=selected_runner,
                            configuration_manager=selected_manager,
                            configuration_preview=selected_preview,
                            planning_result=selected_plan,
                            authorization=selected_authorization,
                        )
                        self.tamper_diagnostic = tamper_diagnostic
                        self.seen_contexts = []

                    def supports(self, _platform_info):
                        return True

                    def supports_action(self, _action):
                        return True

                    def execute(self, action, selected_context, **kwargs):
                        self.seen_contexts.append(
                            (action.action_id, selected_context.node_path)
                        )
                        if action.action_id.startswith("config."):
                            write_result = self._configuration_manager.execute_action(
                                action,
                                self._configuration_preview,
                                self._planning_result,
                                self._authorization,
                            )
                            return write_result.to_action_result(action)
                        if action.action_id == "node.install":
                            result = super().execute(action, selected_context, **kwargs)
                            if (
                                self.tamper_diagnostic is not None
                                and result.post_install_diagnostic
                            ):
                                if self.tamper_diagnostic == "version":
                                    object.__setattr__(
                                        result.post_install_diagnostic,
                                        "detected_version",
                                        "/Users/private/API_KEY=synthetic-secret",
                                    )
                                else:
                                    object.__setattr__(
                                        result.post_install_diagnostic,
                                        "tool",
                                        "API_KEY=synthetic-secret",
                                    )
                            return result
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
                            bootstrap_ready=(
                                True if action.action_id == "bootstrap.verify" else None
                            ),
                        )

                adapter = Adapter()
                with (
                    patch("setup_cli.installation.macos._HOMEBREW_ROOTS", (homebrew,)),
                    patch.dict(os.environ, {"PATH": str(homebrew / "bin")}),
                    patch(
                        "setup_cli.installation.executor.platform.system",
                        return_value="Darwin",
                    ),
                    patch(
                        "setup_cli.installation.executor.platform.machine",
                        return_value="arm64",
                    ),
                ):
                    result = execute_installation(
                        planning, context, adapter, authorization
                    )

                node_result = next(
                    item
                    for item in result.action_results
                    if item.action_id == "node.install"
                )
                action_summary = [
                    (
                        item.action_id,
                        item.status.value,
                        item.error_code,
                        item.message_key,
                    )
                    for item in result.action_results
                ]
                if probe_body.startswith("exit"):
                    self.assertEqual(
                        node_result.status, ActionStatus.FAILED, action_summary
                    )
                    self.assertEqual(
                        node_result.error_code,
                        "installer.post_install_validation_failed",
                    )
                    self.assertEqual(node_result.satisfied_check_ids, ())
                    self.assertEqual(node_result.satisfied_verification_ids, ())
                    if corrupt_diagnostic is not None:
                        self.assertIsNone(node_result.post_install_diagnostic)
                        self.assertNotIn("API_KEY", repr(result))
                    else:
                        self.assertIsNotNone(node_result.post_install_diagnostic)
                        self.assertEqual(
                            node_result.post_install_diagnostic.failure_reason,
                            ProbeFailureReason.NONZERO_EXIT,
                        )
                        for language, verbose, expected_text in (
                            ("en", False, "Node.js post-install verification failed"),
                            ("zh-TW", False, "Node.js 安裝後驗證失敗"),
                            ("en", True, "Safe diagnostic"),
                            ("zh-TW", True, "安全診斷"),
                        ):
                            output = io.StringIO()
                            ui = RichWizardInteraction(
                                Console(file=output, force_terminal=False, width=100)
                            )
                            ui.show_result(result, language, verbose=verbose)
                            rendered = output.getvalue()
                            self.assertIn(expected_text, rendered)
                            self.assertNotIn(str(homebrew), rendered)
                            self.assertNotIn("synthetic-secret", rendered)
                            self.assertNotIn("API_KEY", rendered)
                    self.assertFalse(
                        any(
                            action_id != "node.install" and selected_node is not None
                            for action_id, selected_node in adapter.seen_contexts
                        )
                    )
                    self.assertNotIn(
                        "pnpm.install",
                        [action_id for action_id, _ in adapter.seen_contexts],
                    )
                else:
                    self.assertEqual(
                        node_result.status, ActionStatus.SUCCESS, action_summary
                    )
                    self.assertIsNone(context.node_path)
                    self.assertTrue(
                        any(
                            action_id != "node.install" and selected_node is not None
                            for action_id, selected_node in adapter.seen_contexts
                        )
                    )

    @_posix_homebrew_formula_test
    def test_ollama_install_uses_real_opt_cellar_and_bin_links(self):
        result, _runner, homebrew = self._formula_case(
            "ollama", "printf 'ollama version is 0.40.21\\n'"
        )
        self.assertEqual(result.status, ActionStatus.SUCCESS, result.error_code)
        self.assertEqual(
            result.context_update.executable,
            homebrew / "opt" / "ollama" / "bin" / "ollama",
        )

    @_posix_homebrew_formula_test
    def test_ollama_install_accepts_brew_cellar_prefix(self):
        result, _runner, homebrew = self._formula_case(
            "ollama", "printf 'ollama version is 0.40.21\\n'", prefix_in_cellar=True
        )
        self.assertEqual(result.status, ActionStatus.SUCCESS, result.error_code)
        self.assertEqual(
            result.context_update.executable,
            homebrew / "Cellar" / "ollama" / "0.40.21" / "bin" / "ollama",
        )

    @_posix_homebrew_formula_test
    def test_ollama_install_accepts_server_warning_split_from_version(self):
        result, _runner, _homebrew = self._formula_case(
            "ollama",
            "printf 'Warning: could not connect to a running Ollama instance\\n'; "
            "printf 'Warning: client version is 0.40.21\\n' >&2",
        )
        self.assertEqual(
            result.status, ActionStatus.SUCCESS, result.post_install_diagnostic
        )

    def test_formula_prefix_accepts_opt_and_cellar_layouts(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "brew"
            cellar = root / "Cellar" / "ollama" / "0.40.21"
            cellar.mkdir(parents=True)
            opt = root / "opt" / "ollama"
            opt.parent.mkdir(parents=True)
            opt.symlink_to(Path("..") / "Cellar" / "ollama" / "0.40.21")
            with patch("setup_cli.installation.macos._HOMEBREW_ROOTS", (root,)):
                self.assertTrue(_formula_prefix_valid(opt, "ollama"))
                self.assertTrue(_formula_prefix_valid(cellar, "ollama"))
                self.assertFalse(_formula_prefix_valid(root / "outside", "ollama"))

    @_posix_homebrew_formula_test
    def test_unsafe_or_missing_formula_executable_fails_before_update(self):
        for body, file_state, expected_reason in (
            (
                "printf 'node version unknown\\n'",
                "regular",
                ProbeFailureReason.VERSION_PARSE_FAILURE,
            ),
            ("exit 9", "regular", ProbeFailureReason.NONZERO_EXIT),
            (
                "printf 'v22.24.0\\n'",
                "not_executable",
                ProbeFailureReason.EXECUTABLE_NOT_FOUND,
            ),
        ):
            with self.subTest(body=body, file_state=file_state):
                result, _runner, _homebrew = self._formula_case(
                    "node", body, file_state=file_state
                )
                self.assertEqual(result.status, ActionStatus.FAILED)
                self.assertEqual(
                    result.error_code, "installer.post_install_validation_failed"
                )
                self.assertIsNone(result.context_update)
                self.assertIsNotNone(result.post_install_diagnostic)
                self.assertEqual(
                    result.post_install_diagnostic.failure_reason, expected_reason
                )

    @_posix_homebrew_formula_test
    def test_external_formula_binary_symlink_is_rejected(self):
        result, _runner, _homebrew = self._formula_case(
            "node", "printf 'v22.24.0\\n'", file_state="unsafe_link"
        )
        self.assertEqual(result.status, ActionStatus.FAILED)
        self.assertEqual(result.error_code, "installer.install_path_invalid")
        self.assertIsNone(result.context_update)

    @_posix_homebrew_formula_test
    def test_uv_and_api_python_validation_failures_keep_primary_error(self):
        cases = (
            (
                "uv",
                "uv.install",
                "tool.uv",
                {},
                "uv",
                "uv",
                "printf 'uv unknown output\\n'",
            ),
            (
                "api_python",
                "api_python.install",
                "tool.python",
                {"required_version": ">=3.13"},
                "python@3.13",
                "python3.13",
                "printf 'Python unknown output\\n'",
            ),
        )
        for tool, action_id, check_id, params, formula, binary, body in cases:
            with self.subTest(tool=tool), tempfile.TemporaryDirectory() as temp:
                root = Path(temp) / "repo"
                root.mkdir()
                self._repo(root)
                homebrew = Path(temp) / "homebrew"
                _write_executable(
                    _brew_executable(homebrew), "printf 'Homebrew 7.0.20\\n'"
                )
                runner = _FormulaRunner(homebrew, formula, binary, body)
                action = InstallAction(
                    action_id,
                    ActionType.INSTALL,
                    (check_id,),
                    confirmation_type=ConfirmationType.INDIVIDUAL,
                    description_key=f"test.{tool}.install",
                    description_params=params,
                )
                context = ExecutionContext(root, path_entries=(homebrew / "bin",))
                with (
                    patch("setup_cli.installation.macos._HOMEBREW_ROOTS", (homebrew,)),
                    patch.dict(os.environ, {"PATH": str(homebrew / "bin")}),
                ):
                    result = MacOSInstallerAdapter(runner=runner).execute(
                        action,
                        context,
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
                self.assertEqual(result.satisfied_check_ids, ())
                self.assertIsNone(result.post_install_diagnostic)

    @_posix_homebrew_formula_test
    def test_diagnostic_builder_exception_does_not_mask_install_failure(self):
        with patch(
            "setup_cli.installation.macos._post_install_diagnostic",
            side_effect=RuntimeError("synthetic-secret-output"),
        ):
            result, _runner, _homebrew = self._formula_case("node", "exit 9")
        self.assertEqual(result.status, ActionStatus.FAILED)
        self.assertEqual(result.error_code, "installer.post_install_validation_failed")
        self.assertIsNone(result.context_update)
        self.assertIsNone(result.post_install_diagnostic)
        self.assertNotIn("synthetic-secret-output", repr(result))

    @_posix_homebrew_formula_test
    def test_node_preferred_major_mismatch_is_diagnosed(self):
        result, _runner, _homebrew = self._formula_case("node", "printf 'v20.18.0\\n'")
        self.assertEqual(result.status, ActionStatus.FAILED)
        self.assertEqual(result.error_code, "installer.post_install_validation_failed")
        self.assertEqual(
            result.post_install_diagnostic.failure_reason,
            ProbeFailureReason.PREFERENCE_MISMATCH,
        )
        self.assertEqual(result.post_install_diagnostic.detected_version, "20.18.0")

    def test_ollama_version_output_is_parsed_across_both_streams(self):
        cases = (
            ("ollama version is 0.40.21", "", Status.PASS),
            ("ollama version 0.40.21", "", Status.PASS),
            ("Warning: no service; client version is 0.40.21", "", Status.PASS),
            ("", "Warning: no service; client version is 0.40.21", Status.PASS),
            ("Warning: no service", "client version is 0.40.21", Status.PASS),
            ("client version is 0.40.21", "Warning: no service", Status.PASS),
            (
                "ollama version is 0.40.21\nclient version is 0.40.21",
                "",
                Status.PASS,
            ),
            ("Warning: no service", "", Status.WARNING),
            ("Warning: no service on port 11434", "", Status.WARNING),
            ("ollama version is 0.40.21", "client version is 0.39.0", Status.WARNING),
            (
                "ollama version is 0.40.21\nclient version is 0.40",
                "",
                Status.WARNING,
            ),
            (
                "ollama version is 0.40.21\nclient version is 0.40.21oops",
                "",
                Status.WARNING,
            ),
            (
                "ollama version is 0.40.21\nclient version is 0.40.21-rc1",
                "",
                Status.WARNING,
            ),
            ("ollama version is 0.40.21-rc1", "", Status.WARNING),
            ("ollama version is 0.40.21+build", "", Status.WARNING),
            ("ollama version is 1234.40.21", "", Status.WARNING),
            ("ollama version is 0.4000.21", "", Status.WARNING),
            ("ollama version is 0.40.21.1.2", "", Status.WARNING),
            ("ollama version is 0.40.21unexpected", "", Status.WARNING),
            ("0.40.21", "", Status.WARNING),
            (
                "Warning: no service on port 11434",
                "client version 0.40.21",
                Status.PASS,
            ),
            ("ollama version is 0.40.21 extra", "", Status.WARNING),
        )
        for stdout, stderr, expected in cases:
            with (
                self.subTest(stdout=stdout, stderr=stderr),
                patch(
                    "setup_cli.providers.ollama.run_command",
                    return_value=CommandResult("ollama --version", 0, stdout, stderr),
                ),
            ):
                check = check_installation_in_context(
                    True, {"PATH": "/bin"}, Path("/bin/ollama")
                )
                self.assertEqual(check.status, expected)
                if expected == Status.PASS:
                    self.assertEqual(check.detected_version, "0.40.21")
                else:
                    self.assertEqual(
                        check.probe_failure_reason,
                        ProbeFailureReason.VERSION_PARSE_FAILURE,
                    )

    def test_truncated_ollama_output_cannot_provide_version_evidence(self):
        result = CommandResult(
            "ollama --version",
            0,
            "Warning: " + ("x" * 1200) + "\nclient version is 0.40.21\n",
            stdout_truncated=True,
        )
        with patch("setup_cli.providers.ollama.run_command", return_value=result):
            check = check_installation_in_context(
                True, {"PATH": "/bin"}, Path("/bin/ollama")
            )
        self.assertEqual(check.status, Status.WARNING)
        self.assertEqual(
            check.probe_failure_reason, ProbeFailureReason.VERSION_PARSE_FAILURE
        )

    def test_bounded_command_runner_reports_truncated_streams(self):
        with tempfile.TemporaryDirectory() as temp:
            source = (
                "import sys; "
                "sys.stdout.write('x' * 1600 + '\\n'); "
                "sys.stderr.write('ollama version is 0.40.21\\n')"
            )
            result = run_command(
                [sys.executable, "-B", "-c", source], env=dict(os.environ)
            )
        self.assertEqual(result.returncode, 0)
        self.assertTrue(result.stdout_truncated)
        self.assertFalse(result.stderr_truncated)

    def test_ollama_nonzero_and_timeout_are_not_passed_by_version_text(self):
        for result, reason in (
            (
                CommandResult("ollama --version", 7, "client version is 0.40.21"),
                ProbeFailureReason.NONZERO_EXIT,
            ),
            (
                CommandResult("ollama --version", None, timed_out=True),
                ProbeFailureReason.TIMEOUT,
            ),
        ):
            with (
                self.subTest(reason=reason),
                patch("setup_cli.providers.ollama.run_command", return_value=result),
            ):
                check = check_installation_in_context(
                    True, {"PATH": "/bin"}, Path("/bin/ollama")
                )
                self.assertEqual(check.status, Status.ERROR)
                self.assertEqual(check.probe_failure_reason, reason)

        incomplete = CommandResult(
            "ollama --version",
            0,
            "ollama version is 0.40.21\n",
            stdout_truncated=True,
        )
        with patch("setup_cli.providers.ollama.run_command", return_value=incomplete):
            check = check_installation_in_context(
                True, {"PATH": "/bin"}, Path("/bin/ollama")
            )
        self.assertEqual(check.status, Status.WARNING)
        self.assertEqual(
            check.probe_failure_reason, ProbeFailureReason.VERSION_PARSE_FAILURE
        )

        execution_error = CommandResult(
            "ollama --version",
            None,
            "ollama version is 0.40.21\n",
            error="reader_error",
        )
        with patch(
            "setup_cli.providers.ollama.run_command", return_value=execution_error
        ):
            check = check_installation_in_context(
                True, {"PATH": "/bin"}, Path("/bin/ollama")
            )
        self.assertEqual(check.status, Status.ERROR)
        self.assertEqual(check.probe_failure_reason, ProbeFailureReason.EXECUTION_ERROR)

    def test_doctor_adapter_and_wizard_target_use_same_real_probe_contract(self):
        result = CommandResult(
            "ollama --version",
            0,
            "Warning: could not connect to a running Ollama instance\n",
            "Warning: client version is 0.40.21\nollama version is 0.40.21-untrusted\n",
        )
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "package.json").write_text(
                json.dumps(
                    {
                        "engines": {"node": ">=20"},
                        "packageManager": "pnpm@10.33.0",
                    }
                ),
                encoding="utf-8",
            )
            api = root / "apps" / "api"
            api.mkdir(parents=True)
            (api / "pyproject.toml").write_text(
                '[project]\nname="fixture"\nrequires-python=">=3.13"\n',
                encoding="utf-8",
            )
            executable = root / "ollama"
            _write_executable(executable, "exit 0")
            context = ExecutionContext(root, ollama_path=executable)

            class Platform:
                def identify(self):
                    return (
                        {
                            "operating_system": "Darwin",
                            "architecture": "arm64",
                            "supported": True,
                        },
                        CheckResult("platform.support", "platform", Status.PASS, "ok"),
                    )

            class Provider:
                @staticmethod
                def check_installation_in_context(required, environment, executable):
                    return check_ollama_cli(required, environment, executable)

                check_service = staticmethod(
                    lambda _url: (
                        CheckResult(
                            "ollama.service", "service", Status.WARNING, "offline"
                        ),
                        None,
                    )
                )
                check_model = staticmethod(
                    lambda _model, _models, check_id, category: CheckResult(
                        check_id, category, Status.WARNING, "not checked"
                    )
                )

            config_checks = (
                CheckResult("config.required", "configuration", Status.PASS, "ok"),
                CheckResult("config.provider", "configuration", Status.PASS, "ok"),
            )
            values = {
                "DEFAULT_CHAT_PROVIDER": "ollama",
                "DEFAULT_CHAT_MODEL": "llama3",
                "DEFAULT_EMBEDDING_PROVIDER": "ollama",
                "DEFAULT_EMBEDDING_MODEL": "nomic-embed-text",
            }
            with (
                patch("setup_cli.providers.ollama.run_command", return_value=result),
                patch(
                    "setup_cli.deployments.local._tool",
                    side_effect=lambda check_id, *_args, **_kwargs: CheckResult(
                        check_id, "tool", Status.PASS, "ok"
                    ),
                ),
                patch(
                    "setup_cli.deployments.local._python_tool_check",
                    return_value=CheckResult("tool.python", "tool", Status.PASS, "ok"),
                ),
                patch(
                    "setup_cli.deployments.local._frontend_dependencies",
                    return_value=CheckResult(
                        "dependencies.frontend", "dependencies", Status.PASS, "ok"
                    ),
                ),
                patch(
                    "setup_cli.deployments.local._api_dependencies",
                    return_value=CheckResult(
                        "dependencies.api", "dependencies", Status.PASS, "ok"
                    ),
                ),
                patch(
                    "setup_cli.deployments.local._config_check",
                    return_value=(
                        CheckResult("config.env", "configuration", Status.PASS, "ok"),
                        config_checks,
                        values,
                    ),
                ),
                patch(
                    "setup_cli.deployments.local._service",
                    return_value=CheckResult(
                        "service.api", "service", Status.WARNING, "offline"
                    ),
                ),
            ):
                _platform, doctor_checks = run_diagnostics(
                    root,
                    provider=Provider(),
                    platform_adapter=Platform(),
                    execution_context=context,
                )
                doctor_check = next(
                    item
                    for item in doctor_checks
                    if item.check_id == "ollama.installed"
                )
                adapter_check = _inspect_tool(
                    "ollama.installed", "ollama", executable, context
                )
                target_check = diagnose_ollama_installation_target(context, Provider())

        for check in (doctor_check, adapter_check, target_check):
            self.assertEqual(check.status, Status.WARNING)
            self.assertIsNone(check.detected_version)
            self.assertEqual(
                check.probe_failure_reason, ProbeFailureReason.VERSION_PARSE_FAILURE
            )

    def test_doctor_json_does_not_expose_internal_probe_reason(self):
        check = CheckResult(
            "tool.node",
            "tool",
            Status.ERROR,
            "safe",
            probe_failure_reason=ProbeFailureReason.TIMEOUT,
        )
        self.assertNotIn("probe_failure_reason", check.as_dict())

    def test_diagnostic_rejects_unknown_keys_paths_and_secret_values(self):
        base = {
            "tool": PostInstallTool.NODE,
            "stage": PostInstallStage.PROBE,
            "check_status": Status.ERROR,
            "message_key": "tool.execution_error",
            "failure_reason": ProbeFailureReason.TIMEOUT,
            "detected_version": None,
            "required_version": ">=20",
            "preferred_major": "22",
            "executable_discovery": ExecutableDiscovery.FOUND,
            "executable_path_class": ExecutablePathClass.HOMEBREW_OPT,
        }
        with self.assertRaises(ValueError):
            PostInstallDiagnostic(**{**base, "message_key": "unknown.secret"})
        with self.assertRaises(ValueError):
            PostInstallDiagnostic(**{**base, "detected_version": "/Users/alice/key"})
        with self.assertRaises(ValueError):
            PostInstallDiagnostic(**{**base, "required_version": "API_KEY=secret"})

    def test_diagnostic_builder_omits_unsafe_versions_and_inconsistent_states(self):
        with tempfile.TemporaryDirectory() as temp:
            candidate = Path(temp) / "node"
            _write_executable(candidate, "exit 1")
            for unsafe in (
                "1.2.3-rc1",
                "1." + ("2" * 40),
                "/Users/private/API_KEY=hidden",
                "version=latest",
            ):
                diagnostic = _post_install_diagnostic(
                    tool="node",
                    candidate=candidate,
                    check=CheckResult(
                        "tool.node",
                        "tool",
                        Status.ERROR,
                        "safe",
                        detected_version=unsafe,
                        message_key="tool.execution_error",
                        probe_failure_reason=ProbeFailureReason.NONZERO_EXIT,
                    ),
                    required_version=">=20",
                    preferred_major="22",
                )
                self.assertIsNotNone(diagnostic)
                self.assertIsNone(diagnostic.detected_version)

            invalid = _post_install_diagnostic(
                tool="node",
                candidate=candidate,
                check=CheckResult(
                    "tool.node",
                    "tool",
                    Status.WARNING,
                    "safe",
                    message_key="tool.version_unparsed",
                    probe_failure_reason=ProbeFailureReason.NONZERO_EXIT,
                ),
                required_version=">=20",
                preferred_major="22",
            )
            self.assertIsNone(invalid)

            vanished = _post_install_diagnostic(
                tool="node",
                candidate=Path(temp) / "vanished-node",
                check=CheckResult(
                    "tool.node",
                    "tool",
                    Status.PASS,
                    "safe",
                    detected_version="22.24.0",
                    message_key="tool.available",
                ),
                required_version=">=20",
                preferred_major="22",
                stage=PostInstallStage.NODE_PREFERENCE,
                failure_reason=ProbeFailureReason.PREFERENCE_MISMATCH,
            )
            self.assertIsNone(vanished)

    def test_rich_result_shows_localized_reason_and_safe_verbose_details(self):
        diagnostic = PostInstallDiagnostic(
            tool=PostInstallTool.NODE,
            stage=PostInstallStage.PROBE,
            check_status=Status.ERROR,
            message_key="tool.execution_error",
            failure_reason=ProbeFailureReason.TIMEOUT,
            detected_version=None,
            required_version=">=20",
            preferred_major="22",
            executable_discovery=ExecutableDiscovery.FOUND,
            executable_path_class=ExecutablePathClass.HOMEBREW_OPT,
        )
        action_result = ActionResult(
            "node.install",
            ActionStatus.FAILED,
            "executor.action.failed",
            error_code="installer.post_install_validation_failed",
            post_install_diagnostic=diagnostic,
        )
        self.assertEqual(
            _safe_post_install_diagnostic(_node_install_action(), action_result),
            diagnostic,
        )
        self.assertIsNone(
            _safe_post_install_diagnostic(_ollama_install_action(), action_result)
        )
        plan_action = _node_install_action()
        plan = InstallationPlan(SetupMode.QUICK, "macOS arm64", True, (plan_action,))
        result = InstallationResult(
            InstallationStatus.FAILED, plan, (action_result,), False
        )
        output = io.StringIO()
        ui = RichWizardInteraction(
            Console(file=output, force_terminal=False, width=100)
        )
        ui.show_result(result, "zh-TW", verbose=True)
        rendered = output.getvalue()
        self.assertIn("Node.js 安裝後驗證失敗", rendered)
        self.assertIn("版本探測逾時", rendered)
        self.assertIn("安全診斷", rendered)
        self.assertNotIn("/opt/homebrew", rendered)
        self.assertNotIn("API_KEY", rendered)

    def test_normal_result_includes_reason_without_verbose_details(self):
        diagnostic = PostInstallDiagnostic(
            tool=PostInstallTool.OLLAMA,
            stage=PostInstallStage.PROBE,
            check_status=Status.WARNING,
            message_key="ollama.installation.version_unknown",
            failure_reason=ProbeFailureReason.VERSION_PARSE_FAILURE,
            detected_version=None,
            required_version=None,
            preferred_major=None,
            executable_discovery=ExecutableDiscovery.FOUND,
            executable_path_class=ExecutablePathClass.HOMEBREW_OPT,
        )
        action_result = ActionResult(
            "ollama.install",
            ActionStatus.FAILED,
            "executor.action.failed",
            error_code="installer.post_install_validation_failed",
            post_install_diagnostic=diagnostic,
        )
        plan_action = _ollama_install_action()
        plan = InstallationPlan(SetupMode.QUICK, "macOS arm64", True, (plan_action,))
        result = InstallationResult(
            InstallationStatus.FAILED, plan, (action_result,), False
        )
        output = io.StringIO()
        ui = RichWizardInteraction(
            Console(file=output, force_terminal=False, width=100)
        )
        ui.show_result(result, "zh-TW", verbose=False)
        rendered = output.getvalue()
        self.assertIn("Ollama 安裝後驗證失敗", rendered)
        self.assertIn("無法驗證回報的版本", rendered)
        self.assertNotIn("安全診斷", rendered)


if __name__ == "__main__":
    unittest.main()
