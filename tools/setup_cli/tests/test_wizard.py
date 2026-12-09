from __future__ import annotations

import contextlib
import io
import json
import os
import stat
import sys
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest import mock

from setup_cli.core.models import CheckResult, DoctorReport, Status
from setup_cli.installation.bootstrap import cli_bootstrap_ready
from setup_cli.installation.configuration import ConfigurationManager
from setup_cli.installation.context import ExecutionContext
from setup_cli.installation.models import (
    ActionStatus,
    ConditionEvidence,
    ConditionOutcome,
    ExecutionContextUpdate,
    InstallationStatus,
    ProgressEvent,
    SetupMode,
    WizardExitCode,
)
from setup_cli.installation.planner import (
    CHECK_IDS,
    ConfigurationFacts,
    ConfigurationState,
    PlannerOptions,
    plan_installation,
)
from setup_cli.locales import WIZARD_MESSAGES
from setup_cli.ui.wizard_terminal import RichWizardInteraction
from setup_cli.wizard import build_parser, main
from setup_cli.wizard_orchestrator import (
    WizardOrchestrator,
    bootstrap_readiness,
    repository_root,
)


def _synthetic_report() -> DoctorReport:
    versions = {
        "tool.node": "20.11.0",
        "tool.pnpm": "10.33.0",
        "tool.python": "3.13.1",
    }
    checks = [
        CheckResult(
            check_id,
            "synthetic",
            Status.PASS,
            "synthetic result",
            required=check_id
            not in {"tool.homebrew", "service.api", "service.frontend"},
            detected_version=versions.get(check_id),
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
    return DoctorReport(
        {"operating_system": "Darwin", "architecture": "arm64", "supported": True},
        checks,
    )


class _UI:
    def __init__(
        self,
        *,
        approve=True,
        approve_actions=True,
        deny_action_ids=(),
        rediagnose=False,
    ):
        self.approve = approve
        self.approve_actions = approve_actions
        self.deny_action_ids = set(deny_action_ids)
        self.rediagnose = rediagnose
        self.events: list[ProgressEvent] = []
        self.diagnostics_count = 0
        self.shown_result = None
        self.messages: list[str] = []
        self.actions_confirmed: list[str] = []

    def choose_language(self):
        return "en"

    def choose_mode(self, language):
        return SetupMode.QUICK

    def collect_options(self, mode, report, facts, widget, bootstrap, language):
        return PlannerOptions(mode=mode)

    def show_diagnostics(self, report, language):
        self.diagnostics_count += 1

    def show_plan(self, planning, language, preview):
        self.preview = preview
        self.planning = planning

    def confirm_plan(self, language):
        return self.approve

    def confirm_action(self, action, language):
        self.actions_confirmed.append(action.action_id)
        if action.action_id in self.deny_action_ids:
            return False
        return self.approve_actions

    def begin_progress(self, language):
        pass

    def progress(self, event, language):
        self.events.append(event)

    def end_progress(self):
        pass

    def show_result(self, result, language, verbose=False):
        self.shown_result = result

    def show_message(self, key, language):
        self.messages.append(key)

    def choose_rediagnosis(self, language):
        answer = self.rediagnose
        self.rediagnose = False
        return answer


class _Adapter:
    name = "wizard-test"

    def __init__(self):
        self.calls: list[str] = []
        self.node = None
        self.failures: set[str] = set()
        self.model_outcomes: dict[str, ConditionOutcome] = {}
        self.binding = None

    def supports(self, platform_info):
        return platform_info.get("supported") is True

    def supports_action(self, action):
        return True

    def execute(
        self,
        action,
        context,
        *,
        cancellation,
        prior_results,
        owned_resources,
        register_owned_resource,
        on_progress=None,
    ):
        self.calls.append(action.action_id)
        if action.action_id in self.failures:
            from setup_cli.installation.models import ActionResult

            return ActionResult(action.action_id, ActionStatus.FAILED, "safe.failure")
        if on_progress:
            on_progress(
                ProgressEvent(action.action_id, ActionStatus.RUNNING, "safe.progress")
            )
        update = None
        check_ids = action.check_ids
        evidence = ()
        verifications = ()
        bootstrap = None
        if action.action_id == "bootstrap.verify":
            bootstrap = True
        if action.action_id == "node.reuse" and self.node is not None:
            update = ExecutionContextUpdate("node.reuse", "node", self.node)
        if action.action_id == "ollama.service.verify":
            evidence = (
                ConditionEvidence(
                    "ollama.service",
                    ConditionOutcome.PRESENT,
                    service_endpoint=action.service_endpoint,
                ),
            )
        elif action.action_id in {
            "model.chat.verify",
            "model.embedding.verify",
            "model.chat.final_verify",
            "model.embedding.final_verify",
        }:
            if action.action_id in self.failures:
                from setup_cli.installation.models import ActionResult

                return ActionResult(action.action_id, ActionStatus.FAILED, "safe.probe")
            check_id = action.check_ids[0]
            outcome = self.model_outcomes.get(
                action.action_id, ConditionOutcome.PRESENT
            )
            evidence = (
                ConditionEvidence(
                    check_id,
                    outcome,
                    model_name=action.model_name,
                    service_endpoint=action.service_endpoint,
                ),
            )
        elif action.action_id == "widget.verify":
            verifications = ("widget.bundle",)
        elif action.action_id == "embedding.dimension.verify":
            verifications = ("embedding.dimension",)
        elif action.action_id == "installation.verify":
            verifications = ("widget.bundle", "embedding.dimension")
        return _action_result(
            action,
            check_ids=check_ids,
            evidence=evidence,
            verifications=verifications,
            bootstrap=bootstrap,
            context_update=update,
        )


def _action_result(
    action,
    *,
    check_ids=(),
    evidence=(),
    verifications=(),
    bootstrap=None,
    context_update=None,
):
    from setup_cli.installation.models import ActionResult

    return ActionResult(
        action.action_id,
        ActionStatus.SUCCESS,
        "executor.action.succeeded",
        satisfied_check_ids=tuple(check_ids),
        condition_evidence=tuple(evidence),
        satisfied_verification_ids=tuple(verifications),
        bootstrap_ready=bootstrap,
        context_update=context_update,
    )


class WizardTests(unittest.TestCase):
    def _report(self, updates: dict[str, dict]) -> DoctorReport:
        report = _synthetic_report()
        return DoctorReport(
            report.platform,
            [
                replace(check, **updates.get(check.check_id, {}))
                for check in report.checks
            ],
        )

    @staticmethod
    def _set_status(
        check, status: Status, *, message_key: str, detected_version: str | None = None
    ) -> dict:
        return {
            "status": status,
            "message_key": message_key,
            "detected_version": detected_version,
        }

    def _repo(self, root: Path) -> None:
        (root / "tools" / "setup_cli").mkdir(parents=True)
        (root / "apps" / "api").mkdir(parents=True)
        (root / "apps" / "widget" / "dist").mkdir(parents=True)
        (root / "package.json").write_text(
            json.dumps(
                {
                    "engines": {"node": ">=20"},
                    "packageManager": "pnpm@10.33.0",
                    "name": "embaid-agent",
                }
            ),
            encoding="utf-8",
        )
        (root / "tools" / "setup_cli" / "pyproject.toml").write_text(
            "[project]\nname = 'embaid-environment-doctor'\n"
            "requires-python = '>=3.13'\n",
            encoding="utf-8",
        )
        (root / "apps" / "api" / "pyproject.toml").write_text(
            "[project]\nname = 'embaid-api'\nrequires-python = '>=3.13'\n",
            encoding="utf-8",
        )
        (root / ".nvmrc").write_text("v20.11.0\n", encoding="utf-8")
        (root / "apps" / "api" / ".env").write_text(
            "DEFAULT_CHAT_PROVIDER=ollama\n"
            "DEFAULT_CHAT_MODEL=llama3\n"
            "DEFAULT_EMBEDDING_PROVIDER=ollama\n"
            "DEFAULT_EMBEDDING_MODEL=nomic-embed-text\n"
            "EMBEDDING_DIMENSIONS=768\n"
            "OLLAMA_BASE_URL=http://localhost:11434\n",
            encoding="utf-8",
        )
        (root / "apps" / "widget" / "dist" / "widget.js").write_text(
            "synthetic bundle", encoding="utf-8"
        )

    def _orchestrator(
        self,
        root,
        ui,
        *,
        executor=None,
        adapter=None,
        diagnostics=None,
        ready=True,
        fail_first_action=None,
        node_path=None,
    ):
        context = ExecutionContext(root.resolve())
        environment = {"JWT_SECRET": "synthetic-jwt-secret-value-000000000000000000"}
        adapters = []

        def adapter_factory(**kwargs):
            instance = adapter or _Adapter()
            instance.binding = kwargs
            if node_path is not None:
                instance.node = node_path
            if adapter is None and not adapters and fail_first_action:
                instance.failures.add(fail_first_action)
            adapters.append(instance)
            return instance

        orchestrator = WizardOrchestrator(
            root=root,
            interaction=ui,
            context_factory=lambda _root: context,
            diagnostics=diagnostics
            or (
                lambda _root, execution_context: (
                    _synthetic_report().platform,
                    _synthetic_report().checks,
                )
            ),
            configuration_factory=lambda ctx: ConfigurationManager(
                ctx, environ=environment
            ),
            adapter_factory=adapter_factory,
            executor=executor
            or __import__(
                "setup_cli.installation.executor", fromlist=["execute_installation"]
            ).execute_installation,
            readiness=lambda _ctx: ready,
        )
        return orchestrator, adapters

    def test_cli_help_and_parser_are_side_effect_free(self):
        parser = build_parser()
        self.assertEqual(
            parser.parse_args(
                ["--lang", "zh-TW", "--mode", "custom", "--dry-run"]
            ).lang,
            "zh-TW",
        )
        with (
            contextlib.redirect_stdout(io.StringIO()) as output,
            self.assertRaises(SystemExit) as raised,
        ):
            main(["--help"])
        self.assertEqual(raised.exception.code, 0)
        self.assertIn("--dry-run", output.getvalue())

    def test_cli_rejects_bad_arguments_and_non_tty_custom_dry_run(self):
        with (
            contextlib.redirect_stderr(io.StringIO()),
            self.assertRaises(SystemExit) as invalid,
        ):
            build_parser().parse_args(["--mode", "automatic"])
        self.assertEqual(invalid.exception.code, 2)
        output = io.StringIO()
        with (
            contextlib.redirect_stdout(output),
            mock.patch("setup_cli.wizard.WizardOrchestrator") as orchestrator,
            mock.patch("sys.stdin", io.StringIO("")),
        ):
            code = main(["--mode", "custom", "--dry-run"])
        self.assertEqual(code, int(WizardExitCode.INCOMPLETE))
        self.assertFalse(orchestrator.called)
        self.assertIn("Custom dry-run", output.getvalue())

    def test_explicit_language_and_mode_are_forwarded_without_prompts(self):
        with (
            mock.patch.object(sys.stdin, "isatty", return_value=True),
            mock.patch.object(sys.stdout, "isatty", return_value=True),
            mock.patch("setup_cli.wizard.WizardOrchestrator") as orchestrator,
        ):
            orchestrator.return_value.run.return_value.exit_code = (
                WizardExitCode.INCOMPLETE
            )
            code = main(["--lang", "zh-TW", "--mode", "custom", "--dry-run"])
        self.assertEqual(code, int(WizardExitCode.INCOMPLETE))
        self.assertEqual(
            orchestrator.return_value.run.call_args.kwargs["language"], "zh-TW"
        )
        self.assertEqual(
            orchestrator.return_value.run.call_args.kwargs["mode"], SetupMode.CUSTOM
        )

    def test_cli_missing_rich_is_reported_without_import_time_crash(self):
        original_import = __import__

        def import_without_rich(name, *args, **kwargs):
            if name == "rich.console":
                raise ImportError
            return original_import(name, *args, **kwargs)

        output = io.StringIO()
        with (
            contextlib.redirect_stdout(output),
            mock.patch("builtins.__import__", side_effect=import_without_rich),
        ):
            code = main(["--lang", "en", "--dry-run"])
        self.assertEqual(code, int(WizardExitCode.INCOMPLETE))
        self.assertIn("runtime is not ready", output.getvalue())

    def test_non_tty_quick_dry_run_uses_quick_without_prompting(self):
        with (
            contextlib.redirect_stdout(io.StringIO()),
            mock.patch("sys.stdin", io.StringIO("")),
            mock.patch("setup_cli.wizard.WizardOrchestrator") as orchestrator,
        ):
            orchestrator.return_value.run.return_value.exit_code = (
                WizardExitCode.INCOMPLETE
            )
            code = main(["--mode", "quick", "--dry-run"])
        self.assertEqual(code, int(WizardExitCode.INCOMPLETE))
        self.assertEqual(
            orchestrator.return_value.run.call_args.kwargs["mode"], SetupMode.QUICK
        )

    def test_root_requires_embaid_identity_and_safe_structure_without_git(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "repo"
            root.mkdir()
            self._repo(root)
            self.assertEqual(repository_root(root), root.resolve())
            self.assertFalse((root / ".git").exists())
            wrong = Path(temporary) / "wrong"
            wrong.mkdir()
            self._repo(wrong)
            package = json.loads((wrong / "package.json").read_text())
            package["name"] = "different-project"
            (wrong / "package.json").write_text(json.dumps(package))
            with self.assertRaises(ValueError):
                repository_root(wrong)
            with self.assertRaises(ValueError):
                repository_root(Path("relative-repository"))

    def test_root_rejects_symlink_root_and_missing_manifests(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "repo"
            root.mkdir()
            self._repo(root)
            link = Path(temporary) / "repo-link"
            link.symlink_to(root, target_is_directory=True)
            with self.assertRaises(ValueError):
                repository_root(link)
            (root / "apps/api/pyproject.toml").unlink()
            with self.assertRaises(ValueError):
                repository_root(root)

    def test_shared_bootstrap_readiness_checks_runtime_identity_and_rich_use(self):
        from setup_cli.installation.macos import _bootstrap_ready

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            self._repo(root)
            prefix = (root / "tools/setup_cli/.venv").resolve()
            prefix.mkdir()
            context = ExecutionContext(root.resolve())
            usable_console = lambda **_kwargs: object()
            with (
                mock.patch("setup_cli.installation.bootstrap.sys.prefix", str(prefix)),
                mock.patch(
                    "setup_cli.installation.bootstrap.sys.version_info", (3, 13, 1)
                ),
            ):
                self.assertTrue(bootstrap_readiness(context))
                self.assertTrue(_bootstrap_ready(context))
                self.assertFalse(
                    cli_bootstrap_ready(
                        context,
                        prefix=root / "apps/api/.venv",
                        python_version=(3, 13, 1),
                        console_factory=usable_console,
                    )
                )
                api_venv = root / "apps/api/.venv"
                api_venv.mkdir()
                prefix.rmdir()
                prefix.symlink_to(api_venv, target_is_directory=True)
                self.assertFalse(
                    cli_bootstrap_ready(
                        context,
                        prefix=prefix,
                        python_version=(3, 13, 1),
                        console_factory=usable_console,
                    ),
                    "the CLI venv path must be an independent directory, not an API-venv symlink",
                )
                self.assertFalse(
                    cli_bootstrap_ready(
                        context,
                        prefix=prefix,
                        python_version=(3, 12, 9),
                        console_factory=usable_console,
                    )
                )
                self.assertFalse(
                    cli_bootstrap_ready(
                        context,
                        prefix=prefix,
                        python_version=(3, 13, 1),
                        console_factory=lambda **_kwargs: (_ for _ in ()).throw(
                            ImportError
                        ),
                    )
                )

    def test_language_mode_eof_and_keyboard_interrupt_are_cancellation(self):
        from setup_cli.wizard_orchestrator import WizardCancelled

        terminal = __import__("rich.console", fromlist=["Console"]).Console(
            file=io.StringIO(), width=72
        )
        ui = RichWizardInteraction(terminal)
        with (
            mock.patch.object(terminal, "input", side_effect=EOFError),
            self.assertRaises(WizardCancelled),
        ):
            ui.choose_language()
        with (
            mock.patch.object(terminal, "input", side_effect=KeyboardInterrupt),
            self.assertRaises(WizardCancelled),
        ):
            ui.choose_mode("en")
        answers = iter(["invalid", "2"])
        with mock.patch.object(
            terminal, "input", side_effect=lambda _prompt: next(answers)
        ):
            self.assertEqual(ui.choose_mode("zh-TW"), SetupMode.CUSTOM)
        self.assertIn("輸入值無效", terminal.file.getvalue())

    def test_wizard_locale_catalogs_have_identical_keys(self):
        self.assertEqual(set(WIZARD_MESSAGES["en"]), set(WIZARD_MESSAGES["zh-TW"]))
        self.assertIn("wizard.execution_result_unavailable", WIZARD_MESSAGES["en"])
        self.assertIn("wizard.execution_result_unavailable", WIZARD_MESSAGES["zh-TW"])

    def test_rich_result_rendering_handles_all_installation_statuses(self):
        from types import SimpleNamespace

        from rich.console import Console

        for status, exit_code in (
            (InstallationStatus.SUCCESS, WizardExitCode.SUCCESS),
            (InstallationStatus.FAILED, WizardExitCode.FAILED),
            (InstallationStatus.INCOMPLETE, WizardExitCode.INCOMPLETE),
            (InstallationStatus.CANCELLED, WizardExitCode.CANCELLED),
        ):
            with self.subTest(status=status):
                output = io.StringIO()
                ui = RichWizardInteraction(Console(file=output, width=72))
                action_result = SimpleNamespace(
                    action_id="fixture.verify",
                    status=(
                        ActionStatus.SUCCESS
                        if status == InstallationStatus.SUCCESS
                        else ActionStatus.FAILED
                    ),
                    error_code=(
                        None
                        if status == InstallationStatus.SUCCESS
                        else "installer.command_failed"
                    ),
                )
                result = SimpleNamespace(
                    status=status,
                    exit_code=exit_code,
                    installation_ready=status == InstallationStatus.SUCCESS,
                    action_results=(action_result,),
                    known_limitations=("executor.context.handoff_callback_failed",),
                )
                ui.show_result(result, "en")
                rendered = output.getvalue()
                self.assertIn(status.value.upper(), rendered)
                self.assertIn(str(int(exit_code)), rendered)
                self.assertIn("fixture.verify", rendered)
                self.assertIn("executor.context.handoff_callback_failed", rendered)

    def test_rich_progress_supports_determinate_and_indeterminate_actions(self):
        from rich.console import Console

        output = io.StringIO()
        ui = RichWizardInteraction(Console(file=output, width=72))
        ui.begin_progress("en")
        ui.progress(
            ProgressEvent(
                "frontend.sync",
                ActionStatus.RUNNING,
                "safe.progress",
                completed=25,
                total=100,
                unit="items",
                elapsed_seconds=2,
            ),
            "en",
        )
        task_id = ui._progress_tasks["frontend.sync"]
        task = next(item for item in ui._progress.tasks if item.id == task_id)
        self.assertEqual(task.total, 100)
        self.assertEqual(task.completed, 25)
        ui.progress(
            ProgressEvent(
                "frontend.sync",
                ActionStatus.RUNNING,
                "safe.progress",
            ),
            "en",
        )
        indeterminate_id = ui._progress_tasks["frontend.sync"]
        indeterminate_task = next(
            item for item in ui._progress.tasks if item.id == indeterminate_id
        )
        self.assertNotEqual(indeterminate_id, task_id)
        self.assertNotIn(task, ui._progress.tasks)
        self.assertIsNone(indeterminate_task.total)
        self.assertEqual(indeterminate_task.completed, 0)
        ui.progress(
            ProgressEvent(
                "frontend.sync",
                ActionStatus.RUNNING,
                "safe.progress",
                completed=50,
                total=200,
                unit="items",
            ),
            "en",
        )
        determinate_id = ui._progress_tasks["frontend.sync"]
        determinate_task = next(
            item for item in ui._progress.tasks if item.id == determinate_id
        )
        self.assertNotEqual(determinate_id, indeterminate_id)
        self.assertEqual(determinate_task.total, 200)
        self.assertEqual(determinate_task.completed, 50)

        for index, terminal_status in enumerate(
            (
                ActionStatus.SUCCESS,
                ActionStatus.FAILED,
                ActionStatus.CANCELLED,
                ActionStatus.SKIPPED,
                ActionStatus.BLOCKED,
            )
        ):
            action_id = f"terminal.{index}"
            ui.progress(
                ProgressEvent(action_id, ActionStatus.RUNNING, "safe.running"), "en"
            )
            terminal_task_id = ui._progress_tasks[action_id]
            terminal_task = next(
                item for item in ui._progress.tasks if item.id == terminal_task_id
            )
            ui.progress(
                ProgressEvent(action_id, terminal_status, "safe.terminal"), "en"
            )
            self.assertNotIn(terminal_task, ui._progress.tasks)
            self.assertNotIn(action_id, ui._progress_tasks)

        ui.progress(
            ProgressEvent("frontend.sync", ActionStatus.SUCCESS, "safe.done"), "en"
        )
        self.assertNotIn("frontend.sync", ui._progress_tasks)
        self.assertNotIn(determinate_task, ui._progress.tasks)
        ui.progress(
            ProgressEvent("frontend.sync", ActionStatus.RUNNING, "late.progress"),
            "en",
        )
        self.assertNotIn("frontend.sync", ui._progress_tasks)
        ui.end_progress()

    def test_result_display_interrupt_preserves_cleanup_failure_and_skips_retry(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            self._repo(root)
            adapter = _Adapter()
            adapter.failures.add("ollama.reuse")

            class InterruptAfterResultUI(_UI):
                def show_result(self, result, language, verbose=False):
                    raise KeyboardInterrupt

                def choose_rediagnosis(self, language):
                    self.failures_menu_called = True
                    return True

            ui = InterruptAfterResultUI()
            ui.failures_menu_called = False
            orchestrator, _adapters = self._orchestrator(root, ui, adapter=adapter)
            outcome = orchestrator.run(language="en", mode=SetupMode.QUICK)
            self.assertEqual(
                outcome.installation_result.status, InstallationStatus.FAILED
            )
            self.assertEqual(outcome.exit_code, WizardExitCode.FAILED)
            self.assertFalse(ui.failures_menu_called)

    def test_post_result_cleanup_warning_exceptions_do_not_change_failure(self):
        from setup_cli.installation.models import ActionResult

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            self._repo(root)

            class OwnedThenFailedCleanup(_Adapter):
                def execute(self, action, context, **kwargs):
                    if action.action_id == "ollama.service.start_temp":
                        kwargs["register_owned_resource"](object())
                        kwargs["cancellation"].cancel()
                        return _action_result(action, check_ids=action.check_ids)
                    if action.action_id == "ollama.service.stop_temp":
                        return ActionResult(
                            action.action_id,
                            ActionStatus.FAILED,
                            "safe.cleanup.failure",
                            error_code="installer.ollama_cleanup_failed",
                        )
                    return super().execute(action, context, **kwargs)

            class InterruptingWarningUI(_UI):
                def collect_options(
                    self, mode, report, facts, widget, bootstrap, language
                ):
                    return PlannerOptions(
                        mode=mode,
                        configuration=facts,
                        widget_bundle_present=widget,
                        bootstrap_ready=bootstrap,
                        prepare_temporary_ollama=True,
                    )

                def show_message(self, key, language):
                    if key == "wizard.cleanup_requires_attention":
                        raise KeyboardInterrupt
                    return super().show_message(key, language)

                def choose_rediagnosis(self, language):
                    self.retry_offered = True
                    return True

            report = self._report(
                {
                    "ollama.service": {
                        "status": Status.WARNING,
                        "message_key": "ollama.service.unreachable",
                    }
                }
            )
            ui = InterruptingWarningUI()
            ui.retry_offered = False
            orchestrator, _adapters = self._orchestrator(
                root,
                ui,
                adapter=OwnedThenFailedCleanup(),
                diagnostics=lambda *_args, _report=report, **_kwargs: (
                    _report.platform,
                    _report.checks,
                ),
            )
            outcome = orchestrator.run(language="en", mode=SetupMode.QUICK)
            self.assertEqual(
                outcome.installation_result.status, InstallationStatus.FAILED
            )
            self.assertEqual(outcome.exit_code, WizardExitCode.FAILED)
            self.assertFalse(ui.retry_offered)

    def test_orchestrator_progress_ui_errors_do_not_rewrite_executor_result(self):
        for failure_point in ("progress", "end", "result"):
            with (
                self.subTest(failure_point=failure_point),
                tempfile.TemporaryDirectory() as temporary,
            ):
                root = Path(temporary)
                self._repo(root)

                class FailingPresentation(_UI):
                    def progress(self, event, language, failure_point=failure_point):
                        if failure_point == "progress":
                            raise RuntimeError("synthetic rendering failure")
                        return super().progress(event, language)

                    def end_progress(self, failure_point=failure_point):
                        if failure_point == "end":
                            raise RuntimeError("synthetic rendering failure")

                    def show_result(
                        self,
                        result,
                        language,
                        verbose=False,
                        failure_point=failure_point,
                    ):
                        if failure_point == "result":
                            raise RuntimeError("synthetic rendering failure")
                        return super().show_result(result, language, verbose)

                ui = FailingPresentation()
                orchestrator, _adapters = self._orchestrator(root, ui)
                outcome = orchestrator.run(language="en", mode=SetupMode.QUICK)
                self.assertEqual(outcome.exit_code, WizardExitCode.SUCCESS)
                self.assertEqual(
                    outcome.installation_result.status, InstallationStatus.SUCCESS
                )

    def test_begin_progress_failure_does_not_start_executor_and_closes_partial_ui(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            self._repo(root)
            events = []

            class FailingBegin(_UI):
                def begin_progress(self, language):
                    events.append("begin")
                    raise RuntimeError("synthetic begin failure")

                def end_progress(self):
                    events.append("end")

            ui = FailingBegin()
            executor_calls = []
            orchestrator, adapters = self._orchestrator(
                root,
                ui,
                executor=lambda *args, **kwargs: executor_calls.append(args),
            )
            outcome = orchestrator.run(language="en", mode=SetupMode.QUICK)
            self.assertEqual(outcome.exit_code, WizardExitCode.FAILED)
            self.assertEqual(events, ["begin", "end"])
            self.assertFalse(executor_calls)
            self.assertEqual(len(adapters), 1)

    def test_cancel_after_owned_service_runs_cleanup_and_failure_has_priority(self):
        from setup_cli.installation.models import ActionResult

        for fail_cleanup in (False, True):
            with (
                self.subTest(fail_cleanup=fail_cleanup),
                tempfile.TemporaryDirectory() as temporary,
            ):
                root = Path(temporary)
                self._repo(root)

                class TemporaryServiceAdapter(_Adapter):
                    fail_cleanup_value = fail_cleanup

                    def __init__(self):
                        super().__init__()
                        self.cleanup_calls = 0

                    def execute(self, action, context, **kwargs):
                        self.calls.append(action.action_id)
                        if action.action_id == "ollama.service.start_temp":
                            kwargs["register_owned_resource"](object())
                            kwargs["cancellation"].cancel()
                            return _action_result(action, check_ids=action.check_ids)
                        if action.action_id == "ollama.service.stop_temp":
                            self.cleanup_calls += 1
                            if self.fail_cleanup_value:
                                return ActionResult(
                                    action.action_id,
                                    ActionStatus.FAILED,
                                    "safe.cleanup.failure",
                                    error_code="installer.ollama_cleanup_failed",
                                )
                            return _action_result(action)
                        return super().execute(action, context, **kwargs)

                class TempServiceUI(_UI):
                    def collect_options(
                        self, mode, report, facts, widget, bootstrap, language
                    ):
                        return PlannerOptions(
                            mode=mode,
                            configuration=facts,
                            widget_bundle_present=widget,
                            bootstrap_ready=bootstrap,
                            prepare_temporary_ollama=True,
                        )

                report = self._report(
                    {
                        "ollama.service": {
                            "status": Status.WARNING,
                            "message_key": "ollama.service.unreachable",
                        }
                    }
                )
                adapter = TemporaryServiceAdapter()
                ui = TempServiceUI()
                orchestrator, _adapters = self._orchestrator(
                    root,
                    ui,
                    adapter=adapter,
                    diagnostics=lambda *_args, _report=report, **_kwargs: (
                        _report.platform,
                        _report.checks,
                    ),
                )
                outcome = orchestrator.run(language="en", mode=SetupMode.QUICK)
                self.assertEqual(adapter.cleanup_calls, 1)
                self.assertIn("ollama.service.stop_temp", adapter.calls)
                self.assertEqual(
                    outcome.installation_result.status,
                    InstallationStatus.FAILED
                    if fail_cleanup
                    else InstallationStatus.CANCELLED,
                )

    def test_rendered_preview_is_readable_and_does_not_show_synthetic_secret(self):
        from rich.console import Console

        for language in ("en", "zh-TW"):
            with (
                self.subTest(language=language),
                tempfile.TemporaryDirectory() as temporary,
            ):
                root = Path(temporary)
                self._repo(root)
                terminal = io.StringIO()
                ui = RichWizardInteraction(
                    Console(file=terminal, width=72, force_terminal=False)
                )
                outcome = WizardOrchestrator(
                    root=root,
                    interaction=ui,
                    context_factory=lambda repo: ExecutionContext(repo.resolve()),
                    diagnostics=lambda *_args, **_kwargs: (
                        _synthetic_report().platform,
                        _synthetic_report().checks,
                    ),
                    configuration_factory=lambda ctx: ConfigurationManager(
                        ctx,
                        environ={
                            "JWT_SECRET": "synthetic-jwt-secret-value-000000000000000000"
                        },
                    ),
                    readiness=lambda _context: True,
                ).run(language=language, mode=SetupMode.QUICK, dry_run=True)
                output = terminal.getvalue()
                normalized_output = " ".join(output.split())
                self.assertEqual(outcome.exit_code, WizardExitCode.INCOMPLETE)
                self.assertIn("node.reuse", output)
                self.assertNotIn("synthetic-jwt-secret", output)
                self.assertIn(
                    WIZARD_MESSAGES[language]["wizard.dry_run"], normalized_output
                )

    def test_quick_setup_plans_fresh_local_install_and_temporary_service(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            self._repo(root)
            (root / "apps/api/.env").unlink()
            facts = (
                ConfigurationManager(ExecutionContext(root.resolve()), environ={})
                .inspect()
                .facts
            )
            report = self._report(
                {
                    "tool.homebrew": {"status": Status.PASS},
                    "tool.node": self._set_status(
                        _synthetic_report().checks[0],
                        Status.FAIL,
                        message_key="tool.missing",
                    ),
                    "tool.pnpm": self._set_status(
                        _synthetic_report().checks[0],
                        Status.FAIL,
                        message_key="tool.missing",
                    ),
                    "tool.uv": self._set_status(
                        _synthetic_report().checks[0],
                        Status.FAIL,
                        message_key="tool.missing",
                    ),
                    "tool.python": self._set_status(
                        _synthetic_report().checks[0],
                        Status.FAIL,
                        message_key="tool.missing",
                    ),
                    "config.env": self._set_status(
                        _synthetic_report().checks[0],
                        Status.FAIL,
                        message_key="config.env.missing",
                    ),
                    "config.required": {"status": Status.FAIL},
                    "config.provider": {"status": Status.SKIPPED},
                    "ollama.installed": self._set_status(
                        _synthetic_report().checks[0],
                        Status.FAIL,
                        message_key="tool.missing",
                    ),
                    "ollama.service": self._set_status(
                        _synthetic_report().checks[0],
                        Status.SKIPPED,
                        message_key="ollama.service.not_selected",
                    ),
                    "ollama.chat_model": {"status": Status.SKIPPED},
                    "ollama.embedding_model": {"status": Status.SKIPPED},
                }
            )
            ui = RichWizardInteraction(
                __import__("rich.console", fromlist=["Console"]).Console(
                    file=io.StringIO(), width=72
                )
            )
            options = ui.collect_options(
                SetupMode.QUICK,
                report,
                facts,
                widget_bundle_present=False,
                bootstrap_ready=True,
                language="en",
            )
            planning = plan_installation(report, root, options)
            actions = {action.action_id: action for action in planning.plan.actions}
            self.assertTrue(planning.is_executable, planning.issues)
            self.assertIn("config.configure", actions)
            self.assertIn("node.install", actions)
            self.assertIn("pnpm.install", actions)
            self.assertIn("uv.install", actions)
            self.assertIn("api_python.install", actions)
            self.assertIn("ollama.install", actions)
            self.assertIn("ollama.service.start_temp", actions)
            self.assertIn("model.chat.download", actions)
            self.assertIn("node.install", actions["pnpm.install"].depends_on)
            self.assertEqual(
                actions["node.install"].confirmation_type.value, "individual"
            )
            self.assertEqual(
                actions["uv.install"].confirmation_type.value, "individual"
            )
            self.assertEqual(
                actions["api_python.install"].confirmation_type.value, "individual"
            )
            self.assertEqual(
                actions["ollama.service.start_temp"].confirmation_type.value,
                "individual",
            )

    def test_quick_setup_preserves_valid_custom_configuration_and_existing_service(
        self,
    ):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            self._repo(root)
            facts = ConfigurationFacts(
                state=ConfigurationState.VALID_OLLAMA,
                chat_provider="ollama",
                chat_model="custom/chat:v2",
                embedding_provider="ollama",
                embedding_model="custom/embed:v3",
                embedding_dimension=1024,
                ollama_base_url="http://127.0.0.1:11435",
                jwt_secret_present=True,
                jwt_secret_validated=True,
                config_file_exists=True,
            )
            report = self._report(
                {
                    "ollama.chat_model": {"model_name": "custom/chat:v2"},
                    "ollama.embedding_model": {"model_name": "custom/embed:v3"},
                    "ollama.service": {
                        "status": Status.PASS,
                        "message_key": "ollama.service.available",
                    },
                }
            )
            ui = RichWizardInteraction(
                __import__("rich.console", fromlist=["Console"]).Console(
                    file=io.StringIO(), width=72
                )
            )
            options = ui.collect_options(
                SetupMode.QUICK,
                report,
                facts,
                widget_bundle_present=True,
                bootstrap_ready=True,
                language="en",
            )
            planning = plan_installation(report, root, options)
            actions = {action.action_id: action for action in planning.plan.actions}
            self.assertFalse(options.prepare_temporary_ollama)
            self.assertIn("config.reuse", actions)
            self.assertNotIn("config.configure", actions)
            self.assertEqual(
                actions["installation.verify"].description_params["chat_model"],
                "custom/chat:v2",
            )
            self.assertEqual(
                actions["installation.verify"].description_params[
                    "embedding_dimension"
                ],
                "1024",
            )

    def test_quick_setup_does_not_treat_node_blocked_pnpm_probe_as_missing(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            self._repo(root)
            facts = (
                ConfigurationManager(ExecutionContext(root.resolve()), environ={})
                .inspect()
                .facts
            )
            report = self._report(
                {
                    "tool.homebrew": {"status": Status.PASS},
                    "tool.node": self._set_status(
                        _synthetic_report().checks[0],
                        Status.FAIL,
                        message_key="tool.missing",
                    ),
                    "tool.pnpm": self._set_status(
                        _synthetic_report().checks[0],
                        Status.ERROR,
                        message_key="tool.execution_error",
                    ),
                }
            )
            ui = RichWizardInteraction(
                __import__("rich.console", fromlist=["Console"]).Console(
                    file=io.StringIO(), width=72
                )
            )
            options = ui.collect_options(
                SetupMode.QUICK,
                report,
                facts,
                widget_bundle_present=True,
                bootstrap_ready=True,
                language="en",
            )
            planning = plan_installation(report, root, options)
            actions = {action.action_id: action for action in planning.plan.actions}
            self.assertNotIn("pnpm.install", actions)
            self.assertFalse(planning.is_executable)

    def test_quick_setup_uses_known_nomic_dimension_consistently(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            self._repo(root)
            (root / "apps/api/.env").write_text(
                "DEFAULT_CHAT_PROVIDER=ollama\n"
                "DEFAULT_CHAT_MODEL=llama3\n"
                "DEFAULT_EMBEDDING_PROVIDER=ollama\n"
                "DEFAULT_EMBEDDING_MODEL=nomic-embed-text\n"
                "OLLAMA_BASE_URL=http://localhost:11434\n"
                "JWT_SECRET=synthetic-jwt-secret-value-000000000000000000\n",
                encoding="utf-8",
            )
            facts = (
                ConfigurationManager(ExecutionContext(root.resolve()), environ={})
                .inspect()
                .facts
            )
            self.assertEqual(facts.state, ConfigurationState.INCOMPLETE)
            report = self._report(
                {
                    "config.required": {"status": Status.FAIL},
                    "config.provider": {"status": Status.PASS},
                    "ollama.service": self._set_status(
                        _synthetic_report().checks[0],
                        Status.WARNING,
                        message_key="ollama.service.unreachable",
                    ),
                }
            )
            ui = RichWizardInteraction(
                __import__("rich.console", fromlist=["Console"]).Console(
                    file=io.StringIO(), width=72
                )
            )
            options = ui.collect_options(
                SetupMode.QUICK,
                report,
                facts,
                widget_bundle_present=True,
                bootstrap_ready=True,
                language="en",
            )
            planning = plan_installation(report, root, options)
            actions = {action.action_id: action for action in planning.plan.actions}
            self.assertFalse(planning.blocking_issues, planning.issues)
            self.assertEqual(
                actions["config.configure"].description_params["embedding_dimension"],
                "768",
            )
            self.assertEqual(
                actions["embedding.dimension.verify"].description_params[
                    "embedding_dimension"
                ],
                "768",
            )
            self.assertEqual(
                actions["installation.verify"].description_params[
                    "embedding_dimension"
                ],
                "768",
            )

    def test_custom_mode_selects_repairable_tools_and_temporary_service(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            self._repo(root)
            (root / "apps/api/.env").unlink()
            report = self._report(
                {
                    "tool.node": self._set_status(
                        _synthetic_report().checks[0],
                        Status.WARNING,
                        message_key="tool.version_mismatch",
                        detected_version="18.0.0",
                    ),
                    "tool.python": self._set_status(
                        _synthetic_report().checks[0],
                        Status.FAIL,
                        message_key="tool.missing",
                    ),
                    "ollama.installed": self._set_status(
                        _synthetic_report().checks[0],
                        Status.FAIL,
                        message_key="tool.missing",
                    ),
                    "config.env": {"status": Status.FAIL},
                    "config.required": {"status": Status.FAIL},
                    "config.provider": {"status": Status.SKIPPED},
                    "ollama.service": self._set_status(
                        _synthetic_report().checks[0],
                        Status.SKIPPED,
                        message_key="ollama.service.not_selected",
                    ),
                    "ollama.chat_model": {"status": Status.SKIPPED},
                    "ollama.embedding_model": {"status": Status.SKIPPED},
                }
            )
            facts = (
                ConfigurationManager(ExecutionContext(root.resolve()), environ={})
                .inspect()
                .facts
            )
            terminal = __import__("rich.console", fromlist=["Console"]).Console(
                file=io.StringIO(), width=72
            )
            ui = RichWizardInteraction(terminal)
            answers = iter(["y", "y", "y", "y", "y", "n", "n"])
            with mock.patch.object(
                terminal, "input", side_effect=lambda _prompt: next(answers)
            ):
                options = ui.collect_options(
                    SetupMode.CUSTOM,
                    report,
                    facts,
                    widget_bundle_present=False,
                    bootstrap_ready=True,
                    language="en",
                )
            planning = plan_installation(report, root, options)
            actions = {action.action_id: action for action in planning.plan.actions}
            self.assertEqual(
                options.selected_installations, {"node", "api_python", "ollama"}
            )
            self.assertTrue(options.configure_missing_settings)
            self.assertTrue(options.prepare_temporary_ollama, facts)
            self.assertIn("node.install", actions)
            self.assertIn("api_python.install", actions)
            self.assertIn("ollama.install", actions)
            self.assertIn("ollama.service.start_temp", actions)

    def test_custom_mode_can_change_chat_embedding_or_dimension_independently(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            self._repo(root)
            facts = ConfigurationFacts(
                state=ConfigurationState.VALID_OLLAMA,
                chat_provider="ollama",
                chat_model="llama3",
                embedding_provider="ollama",
                embedding_model="nomic-embed-text",
                embedding_dimension=768,
                ollama_base_url="http://localhost:11434",
                jwt_secret_present=True,
                jwt_secret_validated=True,
                config_file_exists=True,
            )
            report = _synthetic_report()
            scenarios = (
                (
                    ["y", "qwen2.5", "", "n"],
                    "qwen2.5",
                    "nomic-embed-text",
                    "768",
                ),
                (
                    ["y", "", "custom/embed:v2", "1024", "y"],
                    "llama3",
                    "custom/embed:v2",
                    "1024",
                ),
                (["n", "y", "1536", "y"], "llama3", "nomic-embed-text", "1536"),
            )
            for (
                answers,
                expected_chat,
                expected_embedding,
                expected_dimension,
            ) in scenarios:
                with self.subTest(answers=answers):
                    terminal = __import__("rich.console", fromlist=["Console"]).Console(
                        file=io.StringIO(), width=72
                    )
                    ui = RichWizardInteraction(terminal)
                    iterator = iter(answers)
                    with mock.patch.object(
                        terminal,
                        "input",
                        side_effect=lambda _prompt, _iterator=iterator: next(_iterator),
                    ):
                        options = ui.collect_options(
                            SetupMode.CUSTOM,
                            report,
                            facts,
                            widget_bundle_present=True,
                            bootstrap_ready=True,
                            language="en",
                        )
                    planning = plan_installation(report, root, options)
                    actions = {
                        action.action_id: action for action in planning.plan.actions
                    }
                    target = actions.get("config.models.configure")
                    if target is None:
                        target = actions.get("installation.verify")
                    self.assertIsNotNone(target, planning.issues)
                    self.assertEqual(
                        target.description_params["chat_model"], expected_chat
                    )
                    self.assertEqual(
                        target.description_params["embedding_model"], expected_embedding
                    )
                    self.assertEqual(
                        target.description_params["embedding_dimension"],
                        expected_dimension,
                    )

    def test_custom_mode_does_not_prompt_for_ollama_changes_on_other_provider(self):
        facts = ConfigurationFacts(
            state=ConfigurationState.VALID_OTHER,
            chat_provider="openai",
            chat_model="gpt-4.1",
            embedding_provider="openai",
            embedding_model="text-embedding-3-large",
            embedding_dimension=3072,
            jwt_secret_present=True,
            jwt_secret_validated=True,
        )
        report = self._report(
            {
                "tool.node": self._set_status(
                    _synthetic_report().checks[0],
                    Status.FAIL,
                    message_key="tool.missing",
                )
            }
        )
        terminal = __import__("rich.console", fromlist=["Console"]).Console(
            file=io.StringIO(), width=72
        )
        ui = RichWizardInteraction(terminal)
        with mock.patch.object(
            terminal, "input", side_effect=AssertionError("unexpected prompt")
        ):
            options = ui.collect_options(
                SetupMode.CUSTOM,
                report,
                facts,
                widget_bundle_present=True,
                bootstrap_ready=True,
                language="en",
            )
        self.assertFalse(options.selected_installations)
        self.assertIsNone(options.selected_chat_model)
        self.assertIsNone(options.selected_embedding_model)

    def test_custom_dimension_input_retries_and_never_guesses_custom_model_size(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            self._repo(root)
            facts = ConfigurationFacts(
                state=ConfigurationState.INCOMPLETE,
                chat_provider="ollama",
                chat_model="llama3",
                embedding_provider="ollama",
                embedding_model="custom/embed:v1",
                embedding_dimension=None,
                ollama_base_url="http://localhost:11434",
                jwt_secret_present=True,
                jwt_secret_validated=True,
                config_file_exists=True,
            )
            report = self._report(
                {"ollama.embedding_model": {"model_name": "custom/embed:v1"}}
            )
            terminal = __import__("rich.console", fromlist=["Console"]).Console(
                file=io.StringIO(), width=72
            )
            ui = RichWizardInteraction(terminal)
            answers = iter(["y", "n", "", "99999999999", "0", "1536", "y"])
            with mock.patch.object(
                terminal, "input", side_effect=lambda _prompt: next(answers)
            ):
                options = ui.collect_options(
                    SetupMode.CUSTOM,
                    report,
                    facts,
                    widget_bundle_present=True,
                    bootstrap_ready=True,
                    language="en",
                )
            planning = plan_installation(report, root, options)
            self.assertEqual(options.selected_embedding_dimension, 1536)
            self.assertFalse(planning.blocking_issues, planning.blocking_issues)
            configure = next(
                action
                for action in planning.plan.actions
                if action.action_id == "config.configure"
            )
            self.assertEqual(
                configure.description_params["embedding_dimension"], "1536"
            )
            self.assertTrue(
                any(
                    issue.code == "embedding_index_compatibility_unknown"
                    for issue in planning.issues
                )
            )

    def test_dry_run_uses_real_planner_and_preview_but_never_executor(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            self._repo(root)
            ui = _UI()
            executor_calls = []
            orchestrator, adapters = self._orchestrator(
                root,
                ui,
                executor=lambda *args, **kwargs: executor_calls.append(args),
            )
            outcome = orchestrator.run(
                language="en", mode=SetupMode.QUICK, dry_run=True
            )
            self.assertEqual(outcome.exit_code, WizardExitCode.INCOMPLETE)
            self.assertIsNotNone(outcome.planning_result)
            self.assertIsNotNone(outcome.preview)
            self.assertFalse(executor_calls)
            self.assertFalse(adapters)
            self.assertEqual(list((root / "apps" / "api").glob(".env.backups/*")), [])

    def test_dry_run_reports_configuration_preview_failure(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            self._repo(root)
            ui = _UI()
            context = ExecutionContext(root.resolve())

            class BrokenPreviewManager(ConfigurationManager):
                def preview(self, request):
                    raise OSError("synthetic private failure")

            orchestrator = WizardOrchestrator(
                root=root,
                interaction=ui,
                context_factory=lambda _root: context,
                diagnostics=lambda _root, execution_context: (
                    _synthetic_report().platform,
                    _synthetic_report().checks,
                ),
                configuration_factory=lambda ctx: BrokenPreviewManager(
                    ctx, environ={"JWT_SECRET": "synthetic-secret-value"}
                ),
                readiness=lambda _ctx: True,
                executor=lambda *_args, **_kwargs: self.fail(
                    "dry-run must not execute"
                ),
            )
            outcome = orchestrator.run(
                language="en", mode=SetupMode.QUICK, dry_run=True
            )
            self.assertEqual(outcome.exit_code, WizardExitCode.INCOMPLETE)
            self.assertIn("wizard.preview_failed", ui.messages)

    def test_dry_run_preserves_repository_environment_and_cwd_snapshots(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            self._repo(root)
            before = {
                path.relative_to(root).as_posix(): (
                    path.read_bytes(),
                    stat.S_IMODE(path.stat().st_mode),
                    path.stat().st_mtime_ns,
                )
                for path in root.rglob("*")
                if path.is_file() and not path.is_symlink()
            }
            environment = dict(os.environ)
            cwd = Path.cwd()
            ui = _UI()
            orchestrator, _adapters = self._orchestrator(root, ui)
            outcome = orchestrator.run(
                language="en", mode=SetupMode.QUICK, dry_run=True
            )
            after = {
                path.relative_to(root).as_posix(): (
                    path.read_bytes(),
                    stat.S_IMODE(path.stat().st_mode),
                    path.stat().st_mtime_ns,
                )
                for path in root.rglob("*")
                if path.is_file() and not path.is_symlink()
            }
            self.assertEqual(outcome.exit_code, WizardExitCode.INCOMPLETE)
            self.assertFalse(outcome.installation_result)
            self.assertEqual(after, before)
            self.assertEqual(dict(os.environ), environment)
            self.assertEqual(Path.cwd(), cwd)

    def test_true_planner_executor_and_context_handoff(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            self._repo(root)
            node = root / "node"
            node.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
            node.chmod(0o700)
            adapter = _Adapter()
            adapter.node = node
            ui = _UI()
            orchestrator, adapters = self._orchestrator(root, ui, adapter=adapter)
            outcome = orchestrator.run(language="en", mode=SetupMode.QUICK)
            self.assertEqual(
                outcome.exit_code,
                WizardExitCode.SUCCESS,
                (
                    outcome.message_key,
                    ui.messages,
                    getattr(outcome.planning_result, "issues", None),
                    getattr(outcome.installation_result, "known_limitations", None),
                    getattr(outcome.installation_result, "action_results", None),
                    getattr(outcome.installation_result, "status", None),
                    [
                        (
                            r.action_id,
                            r.status,
                            r.error_code,
                            r.satisfied_check_ids,
                            r.satisfied_verification_ids,
                        )
                        for r in (
                            outcome.installation_result.action_results
                            if outcome.installation_result
                            else ()
                        )
                    ],
                ),
            )
            self.assertTrue(outcome.installation_result.installation_ready)
            self.assertEqual(outcome.effective_context.node_path, node)
            self.assertEqual(adapters, [adapter])
            self.assertIn("node.reuse", adapter.calls)
            self.assertIn("installation.verify", adapter.calls)
            self.assertEqual(ui.shown_result.status, InstallationStatus.SUCCESS)

    def test_blocking_bootstrap_and_rejected_plan_never_call_executor(self):
        for ready, approve in ((False, True), (True, False)):
            with (
                self.subTest(ready=ready, approve=approve),
                tempfile.TemporaryDirectory() as temporary,
            ):
                root = Path(temporary)
                self._repo(root)
                ui = _UI(approve=approve)
                called = []
                orchestrator, adapters = self._orchestrator(
                    root,
                    ui,
                    ready=ready,
                    executor=lambda *args, _called=called, **kwargs: _called.append(
                        args
                    ),
                )
                outcome = orchestrator.run(language="en", mode=SetupMode.QUICK)
                self.assertEqual(
                    outcome.exit_code,
                    WizardExitCode.INCOMPLETE
                    if not ready
                    else WizardExitCode.CANCELLED,
                )
                self.assertFalse(called)
                self.assertFalse(adapters)

    def test_individual_confirmation_denial_is_preflighted_before_adapter_calls(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            self._repo(root)
            # Missing required tool plans an individually-confirmed INSTALL.
            source = _synthetic_report()
            missing_tools = {"tool.node", "tool.pnpm", "tool.uv", "tool.python"}
            source.checks = [
                CheckResult(
                    item.check_id,
                    item.category,
                    Status.FAIL
                    if item.check_id in missing_tools
                    else Status.SKIPPED
                    if item.check_id in {"dependencies.frontend", "dependencies.api"}
                    else item.status,
                    item.message,
                    required=item.required,
                    detected_version=None
                    if item.check_id in missing_tools
                    else item.detected_version,
                    model_name=item.model_name,
                    message_key=item.message_key,
                )
                for item in source.checks
            ]
            # A truthy non-bool result is not an individual authorization.
            ui = _UI(approve_actions=1)
            adapter = _Adapter()
            executor_calls = []
            orchestrator, adapters = self._orchestrator(
                root,
                ui,
                adapter=adapter,
                diagnostics=lambda *_args, **_kwargs: (source.platform, source.checks),
                executor=lambda *args, **kwargs: executor_calls.append(args),
            )
            outcome = orchestrator.run(language="en", mode=SetupMode.QUICK)
            self.assertEqual(outcome.exit_code, WizardExitCode.INCOMPLETE)
            self.assertIsNone(outcome.installation_result)
            self.assertFalse(executor_calls)
            self.assertFalse(adapters)

    def test_conditional_download_denial_is_decided_from_fresh_probe(self):
        cases = (
            (ConditionOutcome.PRESENT, False, InstallationStatus.SUCCESS),
            (ConditionOutcome.MISSING, False, InstallationStatus.INCOMPLETE),
            (None, True, InstallationStatus.INCOMPLETE),
        )
        for outcome, probe_error, expected in cases:
            with (
                self.subTest(outcome=outcome, probe_error=probe_error),
                tempfile.TemporaryDirectory() as temporary,
            ):
                root = Path(temporary)
                self._repo(root)
                ui = _UI(deny_action_ids={"model.chat.download"})
                adapter = _Adapter()
                if probe_error:
                    adapter.failures.add("model.chat.verify")
                else:
                    adapter.model_outcomes["model.chat.verify"] = outcome
                orchestrator, _adapters = self._orchestrator(root, ui, adapter=adapter)
                result = orchestrator.run(language="en", mode=SetupMode.QUICK)
                self.assertEqual(result.installation_result.status, expected)
                self.assertNotIn("model.chat.download", adapter.calls)
                if outcome == ConditionOutcome.PRESENT:
                    self.assertIn("model.chat.final_verify", adapter.calls)
                else:
                    self.assertNotIn("model.chat.final_verify", adapter.calls)

    def test_non_boolean_plan_confirmation_is_not_authorization(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            self._repo(root)
            ui = _UI(approve=1)
            executed = []
            orchestrator, adapters = self._orchestrator(
                root, ui, executor=lambda *args, **kwargs: executed.append(args)
            )
            result = orchestrator.run(language="en", mode=SetupMode.QUICK)
            self.assertEqual(result.exit_code, WizardExitCode.CANCELLED)
            self.assertFalse(executed)
            self.assertFalse(adapters)

    def test_preview_is_discarded_when_plan_ui_raises(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            self._repo(root)
            context = ExecutionContext(root.resolve())
            managers = []

            class TrackingManager(ConfigurationManager):
                def __init__(self, *args, **kwargs):
                    super().__init__(*args, **kwargs)
                    self.discard_count = 0

                def discard_preview(self, preview):
                    self.discard_count += 1
                    return super().discard_preview(preview)

            ui = _UI()
            ui.show_plan = lambda *_args: (_ for _ in ()).throw(RuntimeError())

            def make_manager(ctx):
                manager = TrackingManager(
                    ctx,
                    environ={
                        "JWT_SECRET": "synthetic-jwt-secret-value-000000000000000000"
                    },
                )
                managers.append(manager)
                return manager

            orchestrator = WizardOrchestrator(
                root=root,
                interaction=ui,
                context_factory=lambda _root: context,
                diagnostics=lambda *_args, **_kwargs: (
                    _synthetic_report().platform,
                    _synthetic_report().checks,
                ),
                configuration_factory=make_manager,
                readiness=lambda _ctx: True,
            )
            with self.assertRaises(RuntimeError):
                orchestrator.run(language="en", mode=SetupMode.QUICK)
            self.assertEqual(len(managers), 1)
            self.assertGreaterEqual(managers[0].discard_count, 1)

    def test_tampered_preview_is_rejected_before_executor(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            self._repo(root)
            context = ExecutionContext(root.resolve())
            executor_calls = []

            class ChangedPreviewManager(ConfigurationManager):
                def preview(self, request):
                    preview = super().preview(request)
                    return replace(preview, warning_keys=("config.changed",))

            orchestrator = WizardOrchestrator(
                root=root,
                interaction=_UI(),
                context_factory=lambda _root: context,
                diagnostics=lambda *_args, **_kwargs: (
                    _synthetic_report().platform,
                    _synthetic_report().checks,
                ),
                configuration_factory=lambda ctx: ChangedPreviewManager(
                    ctx,
                    environ={
                        "JWT_SECRET": "synthetic-jwt-secret-value-000000000000000000"
                    },
                ),
                readiness=lambda _ctx: True,
                executor=lambda *args, **kwargs: executor_calls.append(args),
            )
            result = orchestrator.run(language="en", mode=SetupMode.QUICK)
            self.assertEqual(result.exit_code, WizardExitCode.INCOMPLETE)
            self.assertFalse(executor_calls)

    def test_context_handoff_callback_error_does_not_fail_successful_action(self):
        from setup_cli.installation.executor import execute_installation

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            self._repo(root)
            node = root / "node"
            node.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
            node.chmod(0o700)
            adapter = _Adapter()
            adapter.node = node
            ui = _UI()

            def executor(planning, context, installer, authorization, **kwargs):
                def broken_handoff(_context):
                    raise TypeError("synthetic callback failure")

                kwargs["on_effective_context"] = broken_handoff
                return execute_installation(
                    planning, context, installer, authorization, **kwargs
                )

            orchestrator, _adapters = self._orchestrator(
                root, ui, adapter=adapter, executor=executor, node_path=node
            )
            outcome = orchestrator.run(language="en", mode=SetupMode.QUICK)
            self.assertEqual(outcome.exit_code, WizardExitCode.SUCCESS)
            node_result = next(
                result
                for result in outcome.installation_result.action_results
                if result.action_id == "node.reuse"
            )
            self.assertEqual(node_result.status, ActionStatus.SUCCESS)
            self.assertIn(
                "executor.context.handoff_callback_failed",
                outcome.installation_result.known_limitations,
            )
            self.assertNotEqual(outcome.effective_context.node_path, node)

    def test_cleanup_failure_prevents_normal_rediagnosis(self):
        from types import SimpleNamespace

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            self._repo(root)
            ui = _UI(rediagnose=True)
            diagnostics_calls = []

            def diagnostics(_root, execution_context):
                diagnostics_calls.append(execution_context)
                return _synthetic_report().platform, _synthetic_report().checks

            def failed_cleanup_result(planning, *_args, **_kwargs):
                return SimpleNamespace(
                    status=InstallationStatus.FAILED,
                    exit_code=WizardExitCode.FAILED,
                    plan=planning.plan,
                    action_results=(),
                    known_limitations=("executor.cleanup.resource_still_owned",),
                )

            orchestrator, _adapters = self._orchestrator(
                root, ui, diagnostics=diagnostics, executor=failed_cleanup_result
            )
            outcome = orchestrator.run(language="en", mode=SetupMode.QUICK)
            self.assertEqual(outcome.exit_code, WizardExitCode.FAILED)
            self.assertEqual(len(diagnostics_calls), 1)
            self.assertIn("wizard.cleanup_requires_attention", ui.messages)

    def test_cleanup_error_codes_block_normal_rediagnosis(self):
        from types import SimpleNamespace

        from setup_cli.wizard_orchestrator import _cleanup_allows_rediagnosis

        for error_code in (
            "installer.process_cleanup_failed",
            "installer.ollama_stream_cleanup_failed",
            "installer.ollama_cleanup_failed",
        ):
            with self.subTest(error_code=error_code):
                result = SimpleNamespace(
                    known_limitations=(),
                    action_results=(SimpleNamespace(error_code=error_code),),
                    plan=SimpleNamespace(actions=()),
                )
                self.assertFalse(_cleanup_allows_rediagnosis(result))

    def test_production_adapter_runs_through_orchestrator_with_bound_configuration(
        self,
    ):
        from setup_cli.installation.macos import MacOSInstallerAdapter
        from setup_cli.installation.ollama import OllamaResponse

        class FakeOllama:
            def tags(self, _endpoint):
                return OllamaResponse("present", ("llama3", "nomic-embed-text"))

            def embedding_dimension(self, _endpoint, _model, _cancellation):
                return 768

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            self._repo(root)
            env_path = root / "apps/api/.env"
            env_path.write_text(
                env_path.read_text(encoding="utf-8")
                + "JWT_SECRET=synthetic-jwt-secret-value-000000000000000000\n",
                encoding="utf-8",
            )
            executables = {}
            for name in ("node", "pnpm", "uv", "ollama"):
                executable = root / name
                executable.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
                executable.chmod(0o700)
                executables[name] = executable
            pnpm = root / "pnpm.cjs"
            pnpm.write_text("// controlled pnpm entrypoint\n", encoding="utf-8")
            pnpm.chmod(0o700)
            api_venv = root / "apps/api/.venv"
            api_bin = api_venv / "bin"
            api_bin.mkdir(parents=True)
            api_python = api_bin / "python"
            api_python.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
            api_python.chmod(0o700)
            context = ExecutionContext(
                root.resolve(),
                node_path=executables["node"],
                pnpm_path=pnpm,
                uv_path=executables["uv"],
                api_python_path=api_python,
                api_venv_path=api_venv,
                ollama_path=executables["ollama"],
            )
            report = _synthetic_report()
            made_adapters = []
            made_managers = []

            def configuration_factory(ctx):
                manager = ConfigurationManager(ctx, environ={})
                made_managers.append(manager)
                return manager

            def adapter_factory(**kwargs):
                adapter = MacOSInstallerAdapter(
                    **kwargs,
                    runner=mock.Mock(),
                    ollama_client=FakeOllama(),
                    diagnostics=lambda _ctx: (
                        report.platform,
                        report.checks,
                    ),
                )
                made_adapters.append(adapter)
                return adapter

            from rich.console import Console

            class ApprovingRichWizardInteraction(RichWizardInteraction):
                def confirm_plan(self, language):
                    return True

                def confirm_action(self, action, language):
                    return True

            rendered = io.StringIO()
            ui = ApprovingRichWizardInteraction(Console(file=rendered, width=100))

            orchestrator = WizardOrchestrator(
                root=root,
                interaction=ui,
                context_factory=lambda _root: context,
                diagnostics=lambda *_args, **_kwargs: (
                    report.platform,
                    report.checks,
                ),
                configuration_factory=configuration_factory,
                adapter_factory=adapter_factory,
                readiness=lambda _ctx: True,
            )
            check = lambda check_id, tool, executable, _context: CheckResult(
                check_id,
                "synthetic",
                Status.PASS,
                "verified",
                detected_version={
                    "tool.node": "20.11.0",
                    "tool.pnpm": "10.33.0",
                    "tool.uv": "0.8.0",
                    "tool.python": "3.13.1",
                    "tool.ollama": "0.0.0",
                }.get(check_id),
            )
            with (
                mock.patch(
                    "setup_cli.installation.executor.platform.system",
                    return_value="Darwin",
                ),
                mock.patch(
                    "setup_cli.installation.executor.platform.machine",
                    return_value="arm64",
                ),
                mock.patch(
                    "setup_cli.installation.macos.platform.system",
                    return_value="Darwin",
                ),
                mock.patch(
                    "setup_cli.installation.macos.platform.machine",
                    return_value="arm64",
                ),
                mock.patch(
                    "setup_cli.installation.macos._inspect_tool", side_effect=check
                ),
                mock.patch(
                    "setup_cli.installation.macos._frontend_dependencies",
                    return_value=CheckResult(
                        "dependencies.frontend", "synthetic", Status.PASS, "verified"
                    ),
                ),
                mock.patch(
                    "setup_cli.installation.macos._api_dependencies",
                    return_value=CheckResult(
                        "dependencies.api", "synthetic", Status.PASS, "verified"
                    ),
                ),
                mock.patch(
                    "setup_cli.installation.macos._bootstrap_ready", return_value=True
                ),
            ):
                outcome = orchestrator.run(language="en", mode=SetupMode.QUICK)
            self.assertEqual(
                outcome.exit_code,
                WizardExitCode.SUCCESS,
                (
                    outcome.message_key,
                    getattr(outcome.installation_result, "status", None),
                ),
            )
            self.assertEqual(len(made_adapters), 1)
            self.assertTrue(outcome.installation_result.installation_ready)
            self.assertIn("Installation result", rendered.getvalue())
            self.assertIn("Installation Ready: yes", rendered.getvalue())
            self.assertIs(made_adapters[0]._configuration_manager, made_managers[0])
            self.assertIs(made_adapters[0]._configuration_preview, outcome.preview)
            self.assertIs(made_adapters[0]._planning_result, outcome.planning_result)
            from setup_cli.installation.executor import planning_fingerprint

            self.assertEqual(
                made_adapters[0]._authorization.plan_fingerprint,
                planning_fingerprint(outcome.planning_result, context),
            )

    def test_rediagnosis_builds_fresh_report_and_plan(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            self._repo(root)

            class RecheckExecutableUI(_UI):
                def choose_rediagnosis(self, language):
                    node.chmod(0o600)
                    return True

            ui = RecheckExecutableUI(rediagnose=True)
            adapter = _Adapter()
            calls = []

            def diagnostics(_root, execution_context):
                calls.append(execution_context)
                report = _synthetic_report()
                return report.platform, report.checks

            node = root / "node"
            node.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
            node.chmod(0o700)
            adapter.node = node
            orchestrator, adapters = self._orchestrator(
                root,
                ui,
                diagnostics=diagnostics,
                node_path=node,
            )
            orchestrator.context_factory = lambda _root: ExecutionContext(
                root.resolve(), node_path=node
            )
            adapter_round = []

            def fresh_adapter_factory(**_kwargs):
                current = _Adapter()
                current.binding = _kwargs
                if not adapter_round:
                    current.node = node
                    current.failures.add("ollama.reuse")
                adapter_round.append(current)
                adapters.append(current)
                return current

            orchestrator.adapter_factory = fresh_adapter_factory
            outcome = orchestrator.run(language="en", mode=SetupMode.QUICK)
            self.assertEqual(
                len(calls),
                2,
                (
                    outcome.message_key,
                    ui.messages,
                    getattr(outcome.planning_result, "issues", None),
                    getattr(outcome.installation_result, "known_limitations", None),
                    getattr(outcome.installation_result, "action_results", None),
                ),
            )
            self.assertEqual(ui.diagnostics_count, 2)
            self.assertEqual(outcome.exit_code, WizardExitCode.SUCCESS)
            self.assertIsNone(calls[1].node_path)
            self.assertEqual(len(adapters), 2)
            self.assertEqual(adapters[0].binding["configuration_manager"]._prepared, {})
            self.assertEqual(adapters[1].binding["configuration_manager"]._prepared, {})

    def test_retry_menu_cancellation_preserves_existing_failure(self):
        from setup_cli.wizard_orchestrator import WizardCancelled

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            self._repo(root)

            class CancelRetryUI(_UI):
                def choose_rediagnosis(self, language):
                    raise WizardCancelled

            ui = CancelRetryUI()
            orchestrator, adapters = self._orchestrator(
                root, ui, fail_first_action="ollama.reuse"
            )
            outcome = orchestrator.run(language="en", mode=SetupMode.QUICK)
            self.assertEqual(outcome.exit_code, WizardExitCode.FAILED)
            self.assertEqual(
                outcome.installation_result.status, InstallationStatus.FAILED
            )
            self.assertEqual(len(adapters), 1)


if __name__ == "__main__":
    unittest.main()
