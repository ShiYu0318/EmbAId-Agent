from __future__ import annotations

import io
import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from rich.console import Console
from setup_cli.core.commands import CommandResult
from setup_cli.core.models import CheckResult, Status
from setup_cli.deployments.local import (
    diagnose_ollama_installation_target,
    run_diagnostics,
)
from setup_cli.installation.configuration import ConfigurationManager
from setup_cli.installation.context import ExecutionContext
from setup_cli.installation.executor import planning_fingerprint
from setup_cli.installation.models import SetupMode, WizardExitCode
from setup_cli.installation.planner import PlannerOptions
from setup_cli.providers.ollama import OllamaProvider
from setup_cli.ui.wizard_terminal import RichWizardInteraction
from setup_cli.wizard_orchestrator import WizardOrchestrator


class _Platform:
    def identify(self):
        return (
            {"operating_system": "Darwin", "architecture": "arm64", "supported": True},
            CheckResult("platform.support", "platform", Status.PASS, "supported"),
        )


class _ProbeProvider(OllamaProvider):
    def __init__(self, status: Status):
        self.status = status
        self.version = "0.7.0"

    def check_installation_in_context(self, required, environment, executable):
        if self.status == Status.PASS:
            return CheckResult(
                "ollama.installed",
                "provider",
                Status.PASS,
                "Ollama CLI is installed.",
                detected_version=self.version,
                required=required,
                message_key="ollama.installation.available",
            )
        if self.status == Status.FAIL:
            return CheckResult(
                "ollama.installed",
                "provider",
                Status.FAIL,
                "Ollama CLI was not found.",
                required=required,
                message_key="ollama.installation.missing",
            )
        return CheckResult(
            "ollama.installed",
            "provider",
            self.status,
            "Ollama CLI could not be verified.",
            required=required,
            message_key=(
                "ollama.installation.error"
                if self.status == Status.ERROR
                else "ollama.installation.version_unknown"
            ),
        )


class _Interaction:
    def __init__(self, *, approve=True, approve_actions=True, on_confirm=None):
        self.displayed_report = None
        self.planning_report = None
        self.planning = None
        self.approve = approve
        self.approve_actions = approve_actions
        self.on_confirm = on_confirm
        self.confirmed_actions = []

    def show_diagnostics(self, report, language):
        self.displayed_report = report

    def collect_options(
        self, mode, report, facts, widget_bundle_present, bootstrap_ready, language
    ):
        self.planning_report = report
        selected = frozenset(
            {"ollama"}
            if mode == SetupMode.CUSTOM
            and next(
                check for check in report.checks if check.check_id == "ollama.installed"
            ).status
            == Status.FAIL
            else set()
        )
        return PlannerOptions(
            mode=mode,
            selected_installations=selected,
            configure_missing_settings=True,
            prepare_temporary_ollama=True,
            configuration=facts,
            widget_bundle_present=widget_bundle_present,
            bootstrap_ready=bootstrap_ready,
        )

    def show_plan(self, planning, language, preview):
        self.planning = planning

    def show_message(self, key, language):
        self.message = key

    def confirm_plan(self, language):
        self.plan_confirmation_called = True
        if self.on_confirm is not None:
            self.on_confirm(
                self.provider if hasattr(self, "provider") else None,
                self.brew_state if hasattr(self, "brew_state") else None,
            )
        return self.approve

    def confirm_action(self, action, language):
        self.confirmed_actions.append(action.action_id)
        return self.approve_actions


class _CapturingRichInteraction(RichWizardInteraction):
    def collect_options(self, *args, **kwargs):
        self.collected_options = super().collect_options(*args, **kwargs)
        return self.collected_options


class WizardTargetOllamaTests(unittest.TestCase):
    def _repository(self, root: Path) -> None:
        (root / "tools/setup_cli").mkdir(parents=True, exist_ok=True)
        (root / "apps/api/src").mkdir(parents=True, exist_ok=True)
        (root / "apps/widget").mkdir(parents=True, exist_ok=True)
        (root / "package.json").write_text(
            json.dumps(
                {
                    "name": "embaid-agent",
                    "engines": {"node": ">=20"},
                    "packageManager": "pnpm@10.33.0",
                }
            ),
            encoding="utf-8",
        )
        (root / "tools/setup_cli/pyproject.toml").write_text(
            "[project]\nname='embaid-environment-doctor'\nrequires-python='>=3.13'\n",
            encoding="utf-8",
        )
        (root / "apps/api/pyproject.toml").write_text(
            "[project]\nname='embaid-api'\nrequires-python='>=3.13'\n",
            encoding="utf-8",
        )
        shutil.copy2(
            Path(__file__).parents[3] / "apps/api/src/config.py",
            root / "apps/api/src/config.py",
        )
        (root / ".nvmrc").write_text("v20.11.0\n", encoding="utf-8")

    def _run(
        self,
        root: Path,
        *,
        brew: bool | None,
        ollama: Status,
        mode=SetupMode.QUICK,
        dotenv: str | None = None,
        dry_run: bool = True,
        approve: bool = True,
        approve_actions: bool = True,
        on_confirm=None,
        interaction=None,
        input_answers=(),
        provider=None,
        ollama_command_result=None,
    ):
        self._repository(root)
        if dotenv is not None:
            (root / "apps/api/.env").write_text(dotenv, encoding="utf-8")
        provider = provider or _ProbeProvider(ollama)
        interaction = interaction or _Interaction(
            approve=approve, approve_actions=approve_actions, on_confirm=on_confirm
        )
        interaction.provider = provider
        interaction.brew_state = [brew]
        if isinstance(interaction, _Interaction):
            interaction.plan_confirmation_called = False
        else:
            interaction.console.input = mock.Mock(side_effect=list(input_answers))
        selected_ollama = None
        if ollama == Status.PASS:
            selected_ollama = root / ".fixture/ollama"
            selected_ollama.parent.mkdir(parents=True)
            selected_ollama.write_text(
                "#!/bin/sh\nprintf 'ollama version 0.7.0\\n'\n",
                encoding="utf-8",
            )
            selected_ollama.chmod(0o700)
        context = ExecutionContext(root.resolve(), ollama_path=selected_ollama)

        def command(command, **kwargs):
            executable = Path(command[0]).name
            if executable == "brew" and interaction.brew_state[0] is True:
                return CommandResult(str(command[0]), 0, "Homebrew 4.5.0\n")
            if executable == "brew" and interaction.brew_state[0] is None:
                return CommandResult(str(command[0]), 126, error="permission_denied")
            if executable == "ollama" and ollama == Status.PASS:
                return CommandResult(str(command[0]), 0, "ollama version 0.7.0\n")
            if executable == "ollama" and ollama_command_result is not None:
                return ollama_command_result
            if executable == "uv" and context.uv_path is not None:
                return CommandResult(str(command[0]), 0, "uv 0.13.13\n")
            return CommandResult(str(command[0]), None, error="not_found")

        def diagnostics(repo_root, execution_context):
            return run_diagnostics(
                repo_root,
                provider=provider,
                platform_adapter=_Platform(),
                execution_context=execution_context,
            )

        def target_diagnostics(execution_context):
            return diagnose_ollama_installation_target(
                execution_context, provider=provider
            )

        executor_calls = []
        adapter_calls = []
        orchestrator = WizardOrchestrator(
            root=root,
            interaction=interaction,
            context_factory=lambda _root: context,
            diagnostics=diagnostics,
            configuration_factory=lambda ctx: ConfigurationManager(ctx, environ={}),
            readiness=lambda _context: True,
            executor=lambda *args, **kwargs: executor_calls.append(args),
            adapter_factory=lambda **kwargs: adapter_calls.append(kwargs),
            ollama_target_diagnostics=target_diagnostics,
        )
        with (
            mock.patch.dict(os.environ, {"PATH": ""}, clear=True),
            mock.patch("setup_cli.deployments.local.run_command", side_effect=command),
            mock.patch("setup_cli.providers.ollama.run_command", side_effect=command),
        ):
            outcome = orchestrator.run(language="zh-TW", mode=mode, dry_run=dry_run)
        return outcome, interaction, executor_calls, adapter_calls

    def test_real_doctor_missing_config_ollama_missing_brew_missing_blocks_early(self):
        with tempfile.TemporaryDirectory() as temporary:
            outcome, ui, executor_calls, adapter_calls = self._run(
                Path(temporary) / "repo", brew=False, ollama=Status.FAIL
            )
            self.assertFalse((Path(temporary) / "repo/apps/api/.env").exists())
            self.assertFalse((Path(temporary) / "repo/apps/api/.venv").exists())
            self.assertFalse((Path(temporary) / "repo/node_modules").exists())
            self.assertFalse(
                (Path(temporary) / "repo/apps/widget/dist/widget.js").exists()
            )
        self.assertEqual(outcome.exit_code, WizardExitCode.INCOMPLETE)
        original = next(
            check
            for check in ui.displayed_report.checks
            if check.check_id == "ollama.installed"
        )
        targeted = next(
            check
            for check in ui.planning_report.checks
            if check.check_id == "ollama.installed"
        )
        self.assertEqual(original.status, Status.SKIPPED)
        self.assertEqual(targeted.status, Status.FAIL)
        self.assertTrue(
            any(
                issue.code == "ollama_homebrew_missing" and issue.blocking
                for issue in outcome.planning_result.issues
            )
        )
        self.assertEqual(executor_calls, [])
        self.assertEqual(adapter_calls, [])

    def test_real_doctor_target_probe_with_homebrew_plans_ollama_install(self):
        with tempfile.TemporaryDirectory() as temporary:
            outcome, ui, executor_calls, _adapter_calls = self._run(
                Path(temporary) / "repo", brew=True, ollama=Status.FAIL
            )
        actions = {
            item.action_id: item for item in outcome.planning_result.plan.actions
        }
        self.assertEqual(outcome.exit_code, WizardExitCode.INCOMPLETE)
        self.assertIn("ollama.install", actions)
        self.assertEqual(
            actions["ollama.install"].confirmation_type.value, "individual"
        )
        self.assertFalse(
            any(
                issue.code == "ollama_unverified"
                for issue in outcome.planning_result.issues
            )
        )
        self.assertEqual(executor_calls, [])
        self.assertEqual(
            next(
                check
                for check in ui.displayed_report.checks
                if check.check_id == "ollama.installed"
            ).status,
            Status.SKIPPED,
        )

    def test_installed_ollama_does_not_require_homebrew(self):
        with tempfile.TemporaryDirectory() as temporary:
            outcome, _ui, _executor_calls, _adapter_calls = self._run(
                Path(temporary) / "repo", brew=False, ollama=Status.PASS
            )
        self.assertFalse(
            any(
                issue.code.startswith("ollama_homebrew_")
                for issue in outcome.planning_result.issues
            )
        )
        self.assertIn(
            "ollama.reuse",
            {item.action_id for item in outcome.planning_result.plan.actions},
        )

    def test_target_probe_error_or_unparsed_version_never_plans_install(self):
        for status in (Status.ERROR, Status.WARNING):
            with (
                self.subTest(status=status),
                tempfile.TemporaryDirectory() as temporary,
            ):
                outcome, _ui, executor_calls, _adapter_calls = self._run(
                    Path(temporary) / "repo", brew=True, ollama=status
                )
                self.assertNotIn(
                    "ollama.install",
                    {item.action_id for item in outcome.planning_result.plan.actions},
                )
                self.assertFalse(outcome.planning_result.is_executable)
                self.assertEqual(executor_calls, [])

    def test_real_target_probe_mixed_version_labels_never_plans_ollama_install(self):
        result = CommandResult(
            "ollama --version",
            0,
            "ollama version is 0.40.21\nclient version is 0.40.21oops\n",
        )
        with tempfile.TemporaryDirectory() as temporary:
            outcome, ui, executor_calls, _adapter_calls = self._run(
                Path(temporary) / "repo",
                brew=True,
                ollama=Status.WARNING,
                provider=OllamaProvider(),
                ollama_command_result=result,
                dry_run=True,
            )
        target = next(
            check
            for check in ui.planning_report.checks
            if check.check_id == "ollama.installed"
        )
        self.assertEqual(target.status, Status.WARNING)
        self.assertEqual(target.message_key, "ollama.installation.version_unknown")
        self.assertNotIn(
            "ollama.install",
            {item.action_id for item in outcome.planning_result.plan.actions},
        )
        self.assertEqual(executor_calls, [])

    def test_explicit_non_ollama_provider_is_not_reprobed_or_overwritten(self):
        explicit = (
            "JWT_SECRET=" + "s" * 64 + "\n"
            "DEFAULT_CHAT_PROVIDER=anthropic\nDEFAULT_CHAT_MODEL=claude-test\n"
            "DEFAULT_EMBEDDING_PROVIDER=openai\n"
            "DEFAULT_EMBEDDING_MODEL=text-embedding-test\n"
            "EMBEDDING_DIMENSIONS=1536\n"
        )
        with tempfile.TemporaryDirectory() as temporary:
            outcome, ui, executor_calls, _adapter_calls = self._run(
                Path(temporary) / "repo",
                brew=False,
                ollama=Status.FAIL,
                dotenv=explicit,
            )
        self.assertEqual(
            next(
                check
                for check in ui.displayed_report.checks
                if check.check_id == "ollama.installed"
            ).status,
            Status.SKIPPED,
        )
        self.assertEqual(
            next(
                check
                for check in ui.planning_report.checks
                if check.check_id == "ollama.installed"
            ).status,
            Status.SKIPPED,
        )
        self.assertTrue(
            any(
                issue.code == "provider_unsupported"
                for issue in outcome.planning_result.issues
            )
        )
        self.assertEqual(executor_calls, [])

    def test_homebrew_probe_error_is_a_distinct_blocker(self):
        with tempfile.TemporaryDirectory() as temporary:
            outcome, _ui, executor_calls, _adapter_calls = self._run(
                Path(temporary) / "repo", brew=None, ollama=Status.FAIL
            )
        self.assertTrue(
            any(
                issue.code == "ollama_homebrew_unverified" and issue.blocking
                for issue in outcome.planning_result.issues
            )
        )
        self.assertEqual(executor_calls, [])

    def test_normal_execution_missing_homebrew_blocks_before_authorization(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "repo"
            outcome, ui, executor_calls, adapter_calls = self._run(
                root, brew=False, ollama=Status.FAIL, dry_run=False
            )
            self.assertFalse((root / "apps/api/.env").exists())
            self.assertFalse((root / "apps/api/.venv").exists())
            self.assertFalse((root / "node_modules").exists())
            self.assertFalse((root / "apps/widget/dist/widget.js").exists())
        self.assertEqual(outcome.exit_code, WizardExitCode.INCOMPLETE)
        self.assertFalse(ui.plan_confirmation_called)
        self.assertEqual(adapter_calls, [])
        self.assertEqual(executor_calls, [])

    def test_normal_execution_homebrew_error_blocks_before_authorization(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "repo"
            outcome, ui, executor_calls, adapter_calls = self._run(
                root, brew=None, ollama=Status.FAIL, dry_run=False
            )
            self.assertFalse((root / "apps/api/.env").exists())
            self.assertFalse((root / "apps/api/.venv").exists())
            self.assertFalse((root / "node_modules").exists())
        self.assertEqual(outcome.exit_code, WizardExitCode.INCOMPLETE)
        self.assertFalse(ui.plan_confirmation_called)
        self.assertEqual(adapter_calls, [])
        self.assertEqual(executor_calls, [])

    def test_authorization_rejection_does_not_mutate_environment(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "repo"
            outcome, _ui, executor_calls, adapter_calls = self._run(
                root,
                brew=True,
                ollama=Status.FAIL,
                dry_run=False,
                approve=False,
            )
            self.assertFalse((root / "apps/api/.env").exists())
            self.assertFalse((root / "apps/api/.venv").exists())
            self.assertFalse((root / "node_modules").exists())
            self.assertFalse((root / ".setup").exists())
        self.assertEqual(outcome.exit_code, WizardExitCode.CANCELLED)
        self.assertEqual(adapter_calls, [])
        self.assertEqual(executor_calls, [])

    def test_changed_target_probe_after_authorization_rejects_old_plan(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "repo"

            def install_appears(provider, _brew_state):
                provider.status = Status.PASS

            outcome, _ui, executor_calls, adapter_calls = self._run(
                root,
                brew=True,
                ollama=Status.FAIL,
                dry_run=False,
                on_confirm=install_appears,
            )
            self.assertFalse((root / "apps/api/.env").exists())
            self.assertFalse((root / "apps/api/.venv").exists())
            self.assertFalse((root / "node_modules").exists())
        self.assertEqual(outcome.exit_code, WizardExitCode.INCOMPLETE)
        self.assertEqual(
            outcome.message_key, "wizard.environment_evidence_changed_reinspect"
        )
        self.assertEqual(adapter_calls, [])
        self.assertEqual(executor_calls, [])

    def test_changed_target_probe_produces_a_different_authorization_fingerprint(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "repo"
            missing, _ui1, _calls1, _adapters1 = self._run(
                root, brew=True, ollama=Status.FAIL
            )
            present, _ui2, _calls2, _adapters2 = self._run(
                root, brew=True, ollama=Status.PASS
            )
        same_context = ExecutionContext(root)
        self.assertNotEqual(
            planning_fingerprint(missing.planning_result, same_context),
            planning_fingerprint(present.planning_result, same_context),
        )

    def test_invalid_explicit_ollama_path_is_error_without_path_fallback(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            missing = root / "selected-ollama"
            context = ExecutionContext(root, ollama_path=missing)
            provider = mock.Mock()
            result = diagnose_ollama_installation_target(context, provider=provider)
        self.assertEqual(result.status, Status.ERROR)
        provider.check_installation_in_context.assert_not_called()

    def test_custom_mode_receives_target_probe_before_tool_choices(self):
        with tempfile.TemporaryDirectory() as temporary:
            outcome, ui, executor_calls, _adapter_calls = self._run(
                Path(temporary) / "repo",
                brew=True,
                ollama=Status.FAIL,
                mode=SetupMode.CUSTOM,
            )
        self.assertIn(
            "ollama.install",
            {item.action_id for item in outcome.planning_result.plan.actions},
        )
        self.assertEqual(executor_calls, [])
        self.assertEqual(
            next(
                check
                for check in ui.planning_report.checks
                if check.check_id == "ollama.installed"
            ).status,
            Status.FAIL,
        )

    def test_real_custom_terminal_selection_is_not_execution_authorization(self):
        console = Console(file=io.StringIO(), force_terminal=False)
        interaction = _CapturingRichInteraction(console)
        answers = ["n", "n", "n", "n", "y", "y", "n", "n", "n"]
        with tempfile.TemporaryDirectory() as temporary:
            outcome, _ui, executor_calls, adapter_calls = self._run(
                Path(temporary) / "repo",
                brew=True,
                ollama=Status.FAIL,
                mode=SetupMode.CUSTOM,
                dry_run=True,
                interaction=interaction,
                input_answers=answers,
            )
        self.assertEqual(outcome.exit_code, WizardExitCode.INCOMPLETE)
        self.assertIn("ollama", interaction.collected_options.selected_installations)
        install = next(
            action
            for action in outcome.planning_result.plan.actions
            if action.action_id == "ollama.install"
        )
        self.assertEqual(install.confirmation_type.value, "individual")
        self.assertEqual(adapter_calls, [])
        self.assertEqual(executor_calls, [])

    def test_real_custom_terminal_can_reject_ollama_and_configuration(self):
        scenarios = (
            (
                ["n", "n", "n", "n", "n", "y", "n", "n", "n"],
                "ollama_choice_required",
                "ollama.install",
            ),
            (
                ["n", "n", "n", "n", "y", "n", "n", "n", "n"],
                "configuration_choice_required",
                "config.configure",
            ),
        )
        for answers, issue_code, absent_action in scenarios:
            with (
                self.subTest(issue=issue_code),
                tempfile.TemporaryDirectory() as temporary,
            ):
                interaction = _CapturingRichInteraction(
                    Console(file=io.StringIO(), force_terminal=False)
                )
                outcome, _ui, executor_calls, adapter_calls = self._run(
                    Path(temporary) / "repo",
                    brew=True,
                    ollama=Status.FAIL,
                    mode=SetupMode.CUSTOM,
                    dry_run=True,
                    interaction=interaction,
                    input_answers=answers,
                )
                self.assertTrue(
                    any(
                        issue.code == issue_code
                        for issue in outcome.planning_result.issues
                    )
                )
                self.assertNotIn(
                    absent_action,
                    {
                        action.action_id
                        for action in outcome.planning_result.plan.actions
                    },
                )
                self.assertEqual(adapter_calls, [])
                self.assertEqual(executor_calls, [])

    def test_real_custom_terminal_preserves_explicit_non_ollama_provider(self):
        explicit = (
            "JWT_SECRET=" + "s" * 64 + "\n"
            "DEFAULT_CHAT_PROVIDER=anthropic\nDEFAULT_CHAT_MODEL=claude-test\n"
            "DEFAULT_EMBEDDING_PROVIDER=openai\n"
            "DEFAULT_EMBEDDING_MODEL=text-embedding-test\nEMBEDDING_DIMENSIONS=1536\n"
        )
        interaction = _CapturingRichInteraction(
            Console(file=io.StringIO(), force_terminal=False)
        )
        with tempfile.TemporaryDirectory() as temporary:
            outcome, _ui, executor_calls, adapter_calls = self._run(
                Path(temporary) / "repo",
                brew=False,
                ollama=Status.FAIL,
                mode=SetupMode.CUSTOM,
                dotenv=explicit,
                dry_run=True,
                interaction=interaction,
                input_answers=[],
            )
        self.assertFalse(interaction.collected_options.configure_missing_settings)
        self.assertFalse(interaction.collected_options.selected_installations)
        self.assertTrue(
            any(
                issue.code == "provider_unsupported"
                for issue in outcome.planning_result.issues
            )
        )
        self.assertEqual(adapter_calls, [])
        self.assertEqual(executor_calls, [])

    def test_homebrew_change_after_authorization_rejects_old_plan(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "repo"

            def homebrew_disappears(_provider, brew_state):
                brew_state[0] = False

            outcome, _ui, executor_calls, adapter_calls = self._run(
                root,
                brew=True,
                ollama=Status.FAIL,
                dry_run=False,
                on_confirm=homebrew_disappears,
            )
            self.assertFalse((root / "apps/api/.env").exists())
            self.assertFalse((root / "apps/api/.venv").exists())
            self.assertFalse((root / "node_modules").exists())
        self.assertEqual(outcome.exit_code, WizardExitCode.INCOMPLETE)
        self.assertEqual(
            outcome.message_key, "wizard.environment_evidence_changed_reinspect"
        )
        self.assertEqual(adapter_calls, [])
        self.assertEqual(executor_calls, [])

    def test_same_version_ollama_executable_replacement_rejects_old_plan(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "repo"

            def replace_executable(_provider, _brew_state):
                selected = root / ".fixture/ollama"
                replacement = selected.with_name("ollama-replacement")
                replacement.write_text(
                    "#!/bin/sh\nprintf 'ollama version 0.7.0\\n'\n",
                    encoding="utf-8",
                )
                replacement.chmod(0o700)
                replacement.replace(selected)

            outcome, _ui, executor_calls, adapter_calls = self._run(
                root,
                brew=False,
                ollama=Status.PASS,
                dry_run=False,
                on_confirm=replace_executable,
            )
            self.assertTrue((root / ".fixture/ollama").exists())
            self.assertFalse((root / "apps/api/.env").exists())
        self.assertEqual(outcome.exit_code, WizardExitCode.INCOMPLETE)
        self.assertEqual(
            outcome.message_key, "wizard.environment_evidence_changed_reinspect"
        )
        self.assertEqual(adapter_calls, [])
        self.assertEqual(executor_calls, [])

    def test_ollama_version_change_after_authorization_rejects_old_plan(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "repo"

            def version_changes(provider, _brew_state):
                provider.version = "0.8.0"

            outcome, _ui, executor_calls, adapter_calls = self._run(
                root,
                brew=False,
                ollama=Status.PASS,
                dry_run=False,
                on_confirm=version_changes,
            )
            self.assertTrue((root / ".fixture/ollama").exists())
            self.assertFalse((root / "apps/api/.env").exists())
        self.assertEqual(outcome.exit_code, WizardExitCode.INCOMPLETE)
        self.assertEqual(
            outcome.message_key, "wizard.environment_evidence_changed_reinspect"
        )
        self.assertEqual(adapter_calls, [])
        self.assertEqual(executor_calls, [])

    def test_installed_ollama_disappearing_after_authorization_rejects_old_plan(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "repo"

            def ollama_disappears(provider, _brew_state):
                provider.status = Status.FAIL

            outcome, _ui, executor_calls, adapter_calls = self._run(
                root,
                brew=False,
                ollama=Status.PASS,
                dry_run=False,
                on_confirm=ollama_disappears,
            )
            self.assertTrue((root / ".fixture/ollama").exists())
            self.assertFalse((root / "apps/api/.env").exists())
        self.assertEqual(outcome.exit_code, WizardExitCode.INCOMPLETE)
        self.assertEqual(
            outcome.message_key, "wizard.environment_evidence_changed_reinspect"
        )
        self.assertEqual(adapter_calls, [])
        self.assertEqual(executor_calls, [])


if __name__ == "__main__":
    unittest.main()
