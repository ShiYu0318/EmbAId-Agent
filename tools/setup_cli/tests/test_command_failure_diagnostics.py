from __future__ import annotations

import io
import json
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from rich.console import Console
from setup_cli.core.models import CheckResult, Status
from setup_cli.installation.command import InstallCommandResult
from setup_cli.installation.context import ExecutionContext
from setup_cli.installation.executor import (
    ExecutionAuthorization,
    _safe_command_failure_diagnostic,
    _safe_post_install_diagnostic,
    execute_installation,
    planning_fingerprint,
)
from setup_cli.installation.macos import (
    MacOSInstallerAdapter,
    _command_failure,
    _optional_command_failure_diagnostic,
)
from setup_cli.installation.models import (
    ActionStatus,
    ActionType,
    CommandFailureDiagnostic,
    CommandFailureReason,
    CommandFailureStage,
    CommandFailureTool,
    ConfirmationType,
    InstallAction,
    InstallationStatus,
    NpmErrorCode,
)
from setup_cli.installation.planner import plan_installation
from setup_cli.ui.wizard_terminal import RichWizardInteraction


def _pnpm_action() -> InstallAction:
    return InstallAction(
        "pnpm.install",
        ActionType.INSTALL,
        ("tool.pnpm",),
        description_key="test.pnpm.install",
        description_params={"required_version": "==10.33.0"},
    )


def _npm_failure_action(*, depends_on: tuple[str, ...] = ()) -> InstallAction:
    return replace(_pnpm_action(), depends_on=depends_on)


class _FailingNpmRunner:
    def __init__(self, result: InstallCommandResult) -> None:
        self.result = result
        self.calls: list[tuple[Path, tuple[str, ...], Path]] = []

    def run(self, executable, args, context, *, cwd, **_kwargs):
        self.calls.append((executable, args, cwd))
        return self.result


class CommandFailureDiagnosticTests(unittest.TestCase):
    def test_classifies_runner_failures_without_public_raw_output(self) -> None:
        action = _pnpm_action()
        cases = (
            (
                InstallCommandResult(
                    1,
                    stderr="npm error code EACCES\nAPI_KEY=synthetic-secret\n/private/path",
                ),
                CommandFailureReason.NONZERO_EXIT,
                NpmErrorCode.EACCES,
            ),
            (
                InstallCommandResult(1, stderr="npm error code EINVALIDCONFIG\n"),
                CommandFailureReason.NONZERO_EXIT,
                NpmErrorCode.EINVALIDCONFIG,
            ),
            (
                InstallCommandResult(1, stderr="npm error code ECONNRESET\n"),
                CommandFailureReason.NONZERO_EXIT,
                NpmErrorCode.ECONNRESET,
            ),
            (
                InstallCommandResult(1, stderr="npm error code CERT_HAS_EXPIRED\n"),
                CommandFailureReason.NONZERO_EXIT,
                NpmErrorCode.CERT_HAS_EXPIRED,
            ),
            (
                InstallCommandResult(1, stderr="npm error code ENOSPC\n"),
                CommandFailureReason.NONZERO_EXIT,
                NpmErrorCode.ENOSPC,
            ),
            (
                InstallCommandResult(None, error_code="timeout"),
                CommandFailureReason.TIMEOUT,
                None,
            ),
            (
                InstallCommandResult(
                    None,
                    error_code="runner_internal_error",
                    stdout_complete=False,
                    stderr_complete=False,
                ),
                CommandFailureReason.RUNNER_ERROR,
                None,
            ),
            (
                InstallCommandResult(
                    None,
                    error_code="runner_setup_failed",
                    stdout_complete=False,
                    stderr_complete=False,
                ),
                CommandFailureReason.RUNNER_ERROR,
                None,
            ),
            (
                InstallCommandResult(
                    None,
                    error_code="process_cleanup_failed",
                    stdout_complete=False,
                    stderr_complete=False,
                ),
                CommandFailureReason.CLEANUP_FAILURE,
                None,
            ),
            (
                InstallCommandResult(
                    None,
                    error_code="runner_setup_failed",
                    cleanup_error_code="process_cleanup_failed",
                    stdout_complete=False,
                    stderr_complete=False,
                ),
                CommandFailureReason.CLEANUP_FAILURE,
                None,
            ),
            (
                InstallCommandResult(None, error_code="process_start_failed"),
                CommandFailureReason.PROCESS_START_FAILURE,
                None,
            ),
            (
                InstallCommandResult(None, error_code="cancelled"),
                CommandFailureReason.CANCELLED,
                None,
            ),
            (
                InstallCommandResult(1, stdout_complete=False, stdout_truncated=True),
                CommandFailureReason.OUTPUT_INCOMPLETE,
                None,
            ),
            (
                InstallCommandResult(
                    None,
                    error_code="timeout",
                    cleanup_error_code="process_cleanup_failed",
                ),
                CommandFailureReason.CLEANUP_FAILURE,
                None,
            ),
        )
        for result, reason, npm_code in cases:
            with self.subTest(reason=reason):
                diagnostic = _optional_command_failure_diagnostic(action, result)
                self.assertIsNotNone(diagnostic)
                self.assertEqual(diagnostic.reason, reason)
                primary = _command_failure(action, result)
                self.assertIsNotNone(primary)
                self.assertEqual(
                    _optional_command_failure_diagnostic(action, result).reason,
                    diagnostic.reason,
                )
                self.assertEqual(
                    primary.status,
                    ActionStatus.CANCELLED
                    if reason == CommandFailureReason.CANCELLED
                    else ActionStatus.FAILED,
                )
                self.assertEqual(diagnostic.npm_error_code, npm_code)
                self.assertNotIn("synthetic-secret", repr(diagnostic))
                self.assertNotIn("/private/path", repr(diagnostic))

    def test_npm_error_code_requires_one_explicit_known_consistent_field(self) -> None:
        action = _pnpm_action()
        cases = (
            ("npm ERR! code EACCES\n", NpmErrorCode.EACCES),
            ("npm error code API_KEY=secret\n", None),
            ("npm error code EACCES\nnpm error code ENOSPC\n", None),
            ("npm error code EACCES extra\n", None),
            ("text mentions EACCES but is not a code field\n", None),
            (
                "npm error code EACCES\n",
                NpmErrorCode.EACCES,
            ),
        )
        for stdout, expected in cases:
            with self.subTest(stdout=stdout):
                diagnostic = _optional_command_failure_diagnostic(
                    action, InstallCommandResult(1, stdout=stdout)
                )
                self.assertEqual(diagnostic.npm_error_code, expected)

        diag = _optional_command_failure_diagnostic(
            action,
            InstallCommandResult(
                1,
                stderr="npm error code EACCES\n",
                stderr_truncated=True,
            ),
        )
        self.assertIsNone(diag.npm_error_code)

    def test_diagnostic_model_and_executor_fail_closed_on_tampering(self) -> None:
        action = _pnpm_action()
        diagnostic = CommandFailureDiagnostic(
            action_id="pnpm.install",
            tool=CommandFailureTool.PNPM,
            stage=CommandFailureStage.NPM_INSTALL,
            reason=CommandFailureReason.NONZERO_EXIT,
            returncode=1,
            stdout_complete=True,
            stderr_complete=True,
            stdout_truncated=False,
            stderr_truncated=False,
            npm_error_code=NpmErrorCode.EACCES,
        )
        from setup_cli.installation.models import ActionResult

        result = ActionResult(
            action.action_id,
            ActionStatus.FAILED,
            "executor.action.failed",
            error_code="installer.command_failed",
            command_failure_diagnostic=diagnostic,
        )
        self.assertEqual(_safe_command_failure_diagnostic(action, result), diagnostic)
        object.__setattr__(diagnostic, "npm_error_code", "JWT=synthetic-secret")
        self.assertIsNone(_safe_command_failure_diagnostic(action, result))
        valid_diagnostic = CommandFailureDiagnostic(
            action_id="pnpm.install",
            tool=CommandFailureTool.PNPM,
            stage=CommandFailureStage.NPM_INSTALL,
            reason=CommandFailureReason.NONZERO_EXIT,
            returncode=1,
            stdout_complete=True,
            stderr_complete=True,
            stdout_truncated=False,
            stderr_truncated=False,
        )
        inconsistent_result = ActionResult(
            action.action_id,
            ActionStatus.FAILED,
            "executor.action.failed",
            error_code="installer.command_failed",
            command_failure_diagnostic=valid_diagnostic,
        )
        object.__setattr__(valid_diagnostic, "reason", CommandFailureReason.TIMEOUT)
        self.assertIsNone(_safe_command_failure_diagnostic(action, inconsistent_result))

    def test_optional_diagnostic_property_failure_is_discarded(self) -> None:
        from setup_cli.installation.models import ActionResult

        action = _pnpm_action()
        result = ActionResult(
            action.action_id,
            ActionStatus.FAILED,
            "executor.action.failed",
            error_code="installer.command_failed",
        )

        class BrokenDiagnosticResult:
            action_id = action.action_id
            action_type = action.action_type
            check_ids = action.check_ids
            status = ActionStatus.FAILED
            error_code = "installer.command_failed"

            def __getattribute__(self, name):
                if name == "command_failure_diagnostic":
                    raise RuntimeError("synthetic secret /private/path")
                return object.__getattribute__(self, name)

        object.__setattr__(result, "command_failure_diagnostic", object())
        self.assertIsNone(_safe_command_failure_diagnostic(action, result))
        self.assertEqual(result.status, ActionStatus.FAILED)
        self.assertEqual(result.error_code, "installer.command_failed")
        self.assertIsNone(
            _safe_command_failure_diagnostic(action, BrokenDiagnosticResult())
        )

        node_action = InstallAction(
            "node.install",
            ActionType.INSTALL,
            ("tool.node",),
            description_key="test.node.install",
        )
        node_result = ActionResult(
            node_action.action_id,
            ActionStatus.FAILED,
            "executor.action.failed",
            error_code="installer.post_install_validation_failed",
        )

        class BrokenPostDiagnosticResult:
            action_id = node_action.action_id
            action_type = node_action.action_type
            check_ids = node_action.check_ids
            status = ActionStatus.FAILED
            error_code = "installer.post_install_validation_failed"

            @property
            def post_install_diagnostic(self):
                raise RuntimeError("synthetic secret /private/path")

        object.__setattr__(node_result, "post_install_diagnostic", object())
        self.assertIsNone(_safe_post_install_diagnostic(node_action, node_result))
        self.assertEqual(
            node_result.error_code, "installer.post_install_validation_failed"
        )
        self.assertIsNone(
            _safe_post_install_diagnostic(node_action, BrokenPostDiagnosticResult())
        )

        cleanup_diagnostic = CommandFailureDiagnostic(
            action_id="pnpm.install",
            tool=CommandFailureTool.PNPM,
            stage=CommandFailureStage.NPM_INSTALL,
            reason=CommandFailureReason.NONZERO_EXIT,
            returncode=1,
            stdout_complete=True,
            stderr_complete=True,
            stdout_truncated=False,
            stderr_truncated=False,
            npm_config_cleanup_failed=True,
        )
        from setup_cli.installation.models import ActionResult

        cleanup_result = ActionResult(
            action.action_id,
            ActionStatus.FAILED,
            "executor.action.failed",
            error_code="installer.npm_config_cleanup_failed",
            command_failure_diagnostic=cleanup_diagnostic,
        )
        self.assertEqual(
            _safe_command_failure_diagnostic(action, cleanup_result),
            cleanup_diagnostic,
        )
        with self.assertRaises(ValueError):
            ActionResult(
                action.action_id,
                ActionStatus.FAILED,
                "executor.action.failed",
                error_code="installer.command_failed",
                command_failure_diagnostic=cleanup_diagnostic,
            )
        with self.assertRaises((TypeError, ValueError)):
            CommandFailureDiagnostic(
                action_id="node.install",
                tool=CommandFailureTool.PNPM,
                stage=CommandFailureStage.NPM_INSTALL,
                reason=CommandFailureReason.NONZERO_EXIT,
                returncode=1,
                stdout_complete=True,
                stderr_complete=True,
                stdout_truncated=False,
                stderr_truncated=False,
            )

    def test_adapter_executor_result_and_rich_ui_keep_failure_safe(self) -> None:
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
            (root / ".nvmrc").write_text("22\n", encoding="utf-8")
            api = root / "apps" / "api"
            api.mkdir(parents=True)
            (api / "pyproject.toml").write_text(
                '[project]\nname = "fixture-api"\nversion = "0.0.0"\n'
                'requires-python = ">=3.13"\n',
                encoding="utf-8",
            )
            node = root / "node"
            node.write_text("controlled node", encoding="utf-8")
            node.chmod(0o700)
            npm = root / "npm"
            npm.write_text(
                "#!/usr/bin/env node\n// controlled npm entrypoint\n",
                encoding="utf-8",
            )
            npm.chmod(0o700)

            from tools.setup_cli.tests.test_installation_executor import (
                FakeInstaller,
                doctor_report,
                options,
            )

            planning = plan_installation(
                doctor_report(**{"tool.pnpm": Status.FAIL}),
                root,
                options(),
            )
            self.assertIn(
                "pnpm.install", {item.action_id for item in planning.plan.actions}
            )
            self.assertTrue(
                any("frontend" in item.action_id for item in planning.plan.actions)
            )
            context = ExecutionContext(root, node_path=node)
            approvals = frozenset(
                item.action_id
                for item in planning.plan.actions
                if item.confirmation_type == ConfirmationType.INDIVIDUAL
            )
            authorization = ExecutionAuthorization(
                planning_fingerprint(planning, context), True, approvals
            )
            runner = _FailingNpmRunner(
                InstallCommandResult(
                    1,
                    stderr=(
                        "npm error code EACCES\n"
                        "API_KEY=synthetic-secret\n"
                        "/private/user/npm-cache\n"
                    ),
                )
            )
            production = MacOSInstallerAdapter(
                runner=runner,
                planning_result=planning,
                authorization=authorization,
            )

            class CompositeAdapter(FakeInstaller):
                def supports(self, _platform_info):
                    return True

                def supports_action(self, _action):
                    return True

                def execute(self, action, selected_context, **kwargs):
                    if action.action_id == "pnpm.install":
                        return production.execute(action, selected_context, **kwargs)
                    return super().execute(action, selected_context, **kwargs)

            adapter = CompositeAdapter()

            class CleanupFails:
                userconfig = root / "owned" / "user.npmrc"
                globalconfig = root / "owned" / "global.npmrc"

                def cleanup(self):
                    return False

            with (
                patch(
                    "setup_cli.installation.macos._inspect_tool",
                    return_value=CheckResult(
                        "tool.pnpm", "pnpm", Status.FAIL, "missing"
                    ),
                ),
                patch(
                    "setup_cli.installation.executor.platform.system",
                    return_value="Darwin",
                ),
                patch(
                    "setup_cli.installation.executor.platform.machine",
                    return_value="arm64",
                ),
                patch(
                    "setup_cli.installation.macos.platform.system",
                    return_value="Darwin",
                ),
                patch(
                    "setup_cli.installation.macos.platform.machine",
                    return_value="arm64",
                ),
                patch(
                    "setup_cli.installation.macos._create_npm_config_files",
                    return_value=CleanupFails(),
                ),
            ):
                result = execute_installation(
                    planning,
                    context,
                    adapter,
                    authorization,
                )

            failed = next(
                item
                for item in result.action_results
                if item.action_id == "pnpm.install"
            )
            blocked = next(
                item
                for item in result.action_results
                if item.action_id == "frontend.sync"
            )
            self.assertEqual(result.status, InstallationStatus.FAILED, result)
            self.assertEqual(failed.error_code, "installer.npm_config_cleanup_failed")
            self.assertIsNotNone(failed.command_failure_diagnostic)
            self.assertEqual(
                failed.command_failure_diagnostic.reason,
                CommandFailureReason.NONZERO_EXIT,
            )
            self.assertTrue(failed.command_failure_diagnostic.npm_config_cleanup_failed)
            self.assertEqual(failed.satisfied_check_ids, ())
            self.assertIsNone(failed.context_update)
            self.assertEqual(blocked.status, ActionStatus.BLOCKED)
            self.assertEqual(len(runner.calls), 1)
            self.assertEqual(runner.calls[0][0], node)
            self.assertNotIn("synthetic-secret", repr(result))
            self.assertNotIn("/private/user", repr(result))

            for language, verbose, expected in (
                ("en", False, "pnpm installation command failed"),
                ("zh-TW", False, "pnpm 安裝 命令失敗"),
                ("en", True, "npm error code=EACCES"),
                ("zh-TW", True, "npm 錯誤代碼=EACCES"),
            ):
                output = io.StringIO()
                RichWizardInteraction(
                    Console(file=output, force_terminal=False, width=120)
                ).show_result(result, language, verbose=verbose)
                rendered = output.getvalue()
                self.assertIn(expected, rendered)
                self.assertNotIn("synthetic-secret", rendered)
                self.assertNotIn("/private/user", rendered)


if __name__ == "__main__":
    unittest.main()
