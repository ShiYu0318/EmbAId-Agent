from __future__ import annotations

import contextlib
import io
import json
import os
import shutil
import stat
import sys
import tempfile
import time
import unittest
from dataclasses import replace
from pathlib import Path
from unittest import mock

from setup_cli.core.models import CheckResult, DoctorReport, Status
from setup_cli.deployments.local import _frontend_dependencies, run_diagnostics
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
from setup_cli.ui.wizard_terminal import RichWizardInteraction, _ActionElapsedColumn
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
    def test_custom_mode_requires_explicit_choice_to_repair_missing_queue_setting(self):
        from rich.console import Console

        report = _synthetic_report()
        facts = ConfigurationFacts(
            state=ConfigurationState.VALID_OLLAMA,
            chat_provider="ollama",
            chat_model="llama3",
            embedding_provider="ollama",
            embedding_model="nomic-embed-text",
            embedding_dimension=768,
            jwt_secret_validated=True,
            queue_enabled_present=False,
        )
        for consent, expected in ((False, False), (True, True)):
            with self.subTest(consent=consent):
                ui = RichWizardInteraction(Console(file=io.StringIO(), width=100))
                with mock.patch.object(
                    ui, "_confirm", side_effect=[consent, False, False, False]
                ):
                    options = ui.collect_options(
                        SetupMode.CUSTOM,
                        report,
                        facts,
                        widget_bundle_present=True,
                        bootstrap_ready=True,
                        language="en",
                    )
                self.assertIs(options.configure_missing_settings, expected)

    def setUp(self):
        # Wizard tests use an explicit macOS ARM64 target with controlled
        # adapters. The executor still has a separate real unsupported-host
        # regression below.
        self._platform_patches = [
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
        ]
        for patcher in self._platform_patches:
            patcher.start()
            self.addCleanup(patcher.stop)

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
            "OLLAMA_BASE_URL=http://localhost:11434\n"
            "QUEUE_ENABLED=false\n",
            encoding="utf-8",
        )
        (root / "apps" / "widget" / "dist" / "widget.js").write_text(
            "synthetic bundle", encoding="utf-8"
        )

    @staticmethod
    def _add_frontend_module(root: Path, workspace: str, module: str) -> None:
        package = root / workspace / "node_modules" / module
        package.mkdir(parents=True, exist_ok=True)
        (package / "package.json").write_text(
            json.dumps({"name": module, "main": "index.js"}), encoding="utf-8"
        )
        (package / "index.js").write_text("module.exports = {};\n", encoding="utf-8")

    @unittest.skipUnless(
        shutil.which("node"), "Node.js is required for real resolution"
    )
    def test_real_frontend_resolution_drives_planner_and_read_only_dry_run(self):
        node_path = Path(shutil.which("node")).resolve()
        required = {
            "apps/dashboard": ("next", "react", "react-dom"),
            "apps/widget": ("esbuild",),
            "packages/sdk-js": ("tsup",),
        }
        node_environment = dict(os.environ)
        node_environment["PATH"] = str(node_path.parent)

        with tempfile.TemporaryDirectory(prefix="wizard frontend fixture ") as temp:
            root = Path(temp)
            self._repo(root)

            def probe():
                return _frontend_dependencies(
                    root,
                    environment=node_environment,
                    node_path=node_path,
                )

            # A wholly absent fixture and a partially populated fixture both use
            # Node's real require.resolve implementation and must not pass.
            missing = probe()
            self.assertEqual(missing.status, Status.FAIL)
            self.assertEqual(missing.check_id, "dependencies.frontend")
            for workspace, modules in required.items():
                for module in modules:
                    if (workspace, module) != ("apps/dashboard", "react-dom"):
                        self._add_frontend_module(root, workspace, module)
            partial = probe()
            self.assertEqual(partial.status, Status.FAIL)

            self._add_frontend_module(root, "apps/dashboard", "react-dom")
            available = probe()
            self.assertEqual(available.status, Status.PASS)

            before = {
                path.relative_to(root).as_posix(): path.read_bytes()
                for path in root.rglob("*")
                if path.is_file() and not path.is_symlink()
            }
            for check, expected_action in (
                (missing, "frontend.sync"),
                (partial, "frontend.sync"),
                (available, "frontend.reuse"),
            ):
                with self.subTest(frontend_status=check.status):
                    base = _synthetic_report()
                    checks = [
                        check if item.check_id == check.check_id else item
                        for item in base.checks
                    ]
                    ui = _UI()
                    executor_calls = []
                    orchestrator, adapters = self._orchestrator(
                        root,
                        ui,
                        diagnostics=lambda _root, execution_context, base=base, checks=checks: (
                            base.platform,
                            checks,
                        ),
                        executor=lambda *args, executor_calls=executor_calls, **kwargs: (
                            executor_calls.append(args)
                        ),
                        node_path=node_path,
                    )
                    outcome = orchestrator.run(
                        language="en", mode=SetupMode.QUICK, dry_run=True
                    )
                    self.assertEqual(outcome.exit_code, WizardExitCode.INCOMPLETE)
                    self.assertIsNotNone(outcome.planning_result)
                    action_ids = {
                        action.action_id
                        for action in outcome.planning_result.plan.actions
                    }
                    self.assertIn(expected_action, action_ids)
                    self.assertFalse(executor_calls)
                    self.assertFalse(adapters)

            after = {
                path.relative_to(root).as_posix(): path.read_bytes()
                for path in root.rglob("*")
                if path.is_file() and not path.is_symlink()
            }
            self.assertEqual(after, before)
            self.assertFalse((root / "apps/api/.venv").exists())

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

    def test_action_name_catalog_covers_all_canonical_planner_actions(self):
        from setup_cli.ui.wizard_terminal import _ACTION_NAME_KEYS

        expected = {
            "platform.verify",
            "bootstrap.verify",
            "homebrew.reuse",
            "homebrew.install",
            "homebrew.skip",
            *(
                f"{tool}.{suffix}"
                for tool in ("node", "pnpm", "uv", "api_python")
                for suffix in ("reuse", "install", "verify")
            ),
            "frontend.reuse",
            "frontend.sync",
            "frontend.verify",
            "api.reuse",
            "api.sync",
            "api.verify",
            "widget.build",
            "widget.verify",
            *(
                f"service.{service}.{suffix}"
                for service in ("api", "frontend")
                for suffix in ("reuse", "skip", "verify")
            ),
            "config.reuse",
            "config.verify",
            "config.configure.backup",
            "config.configure",
            "config.configure.verify",
            "config.models.backup",
            "config.models.configure",
            "config.models.verify",
            "ollama.verify",
            "ollama.reuse",
            "ollama.install",
            "ollama.service.verify",
            "ollama.service.start_temp",
            "ollama.service.stop_temp",
            "model.chat.verify",
            "model.chat.download",
            "model.chat.final_verify",
            "model.embedding.verify",
            "model.embedding.download",
            "model.embedding.final_verify",
            "embedding.dimension.verify",
            "installation.verify",
        }
        self.assertEqual(set(_ACTION_NAME_KEYS), expected)
        for language in ("en", "zh-TW"):
            for key in _ACTION_NAME_KEYS.values():
                self.assertTrue(WIZARD_MESSAGES[language].get(key), (language, key))

    def test_real_planner_action_names_cover_clean_dirty_ready_quick_and_custom(self):
        from setup_cli.installation.planner import (
            ConfigurationFacts,
            ConfigurationState,
        )
        from setup_cli.ui.wizard_terminal import _ACTION_NAME_KEYS, _action_label

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            self._repo(root)
            base = _synthetic_report()

            def clean_check(check):
                if check.check_id not in {
                    "tool.homebrew",
                    "tool.node",
                    "tool.pnpm",
                    "tool.uv",
                    "tool.python",
                    "ollama.installed",
                    "ollama.service",
                    "ollama.chat_model",
                    "ollama.embedding_model",
                    "dependencies.frontend",
                    "dependencies.api",
                    "config.required",
                }:
                    return check
                return replace(
                    check,
                    status=(
                        Status.PASS
                        if check.check_id in {"tool.homebrew", "config.required"}
                        else Status.FAIL
                    ),
                    message_key=(
                        "tool.optional_missing"
                        if check.check_id == "tool.homebrew"
                        else "synthetic"
                        if check.check_id == "config.required"
                        else "tool.missing"
                    ),
                    detected_version=None,
                    configuration_sources=(
                        ("api_defaults",)
                        if check.check_id == "config.required"
                        else check.configuration_sources
                    ),
                )

            clean = DoctorReport(
                base.platform,
                [clean_check(check) for check in base.checks],
            )
            dirty = DoctorReport(
                base.platform,
                [
                    replace(
                        check,
                        status=Status.WARNING,
                        message_key="tool.version_mismatch",
                    )
                    if check.check_id in {"tool.node", "tool.uv"}
                    else check
                    for check in base.checks
                ],
            )
            ready_facts = ConfigurationFacts(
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
            missing_facts = ConfigurationFacts(
                state=ConfigurationState.MISSING,
                configuration_sources=("missing",),
                config_file_exists=False,
            )
            scenarios = (
                (
                    "clean quick",
                    clean,
                    missing_facts,
                    PlannerOptions(mode=SetupMode.QUICK),
                ),
                (
                    "dirty quick",
                    dirty,
                    ready_facts,
                    PlannerOptions(mode=SetupMode.QUICK),
                ),
                (
                    "ready quick",
                    base,
                    ready_facts,
                    PlannerOptions(mode=SetupMode.QUICK),
                ),
                (
                    "clean custom",
                    clean,
                    missing_facts,
                    PlannerOptions(
                        mode=SetupMode.CUSTOM,
                        configuration=missing_facts,
                        selected_installations=frozenset(
                            {"node", "pnpm", "uv", "api_python", "ollama"}
                        ),
                        configure_missing_settings=True,
                        prepare_temporary_ollama=True,
                    ),
                ),
                (
                    "dirty custom",
                    dirty,
                    ready_facts,
                    PlannerOptions(
                        mode=SetupMode.CUSTOM,
                        configuration=ready_facts,
                        selected_installations=frozenset({"node", "uv"}),
                    ),
                ),
                (
                    "ready custom",
                    base,
                    ready_facts,
                    PlannerOptions(mode=SetupMode.CUSTOM, configuration=ready_facts),
                ),
            )
            found = set()
            for label, report, facts, options in scenarios:
                with self.subTest(scenario=label):
                    options = replace(
                        options,
                        configuration=facts,
                        widget_bundle_present=True,
                        bootstrap_ready=True,
                    )
                    planning = plan_installation(report, root, options)
                    action_ids = {item.action_id for item in planning.plan.actions}
                    self.assertTrue(action_ids, (label, planning.issues))
                    found.update(action_ids)
                    for language in ("en", "zh-TW"):
                        for action_id in action_ids:
                            self.assertIn(
                                action_id, _ACTION_NAME_KEYS, (label, action_id)
                            )
                            rendered = _action_label(action_id, language)
                            self.assertNotEqual(
                                rendered,
                                WIZARD_MESSAGES[language]["wizard.action_name.other"],
                                (label, action_id, language),
                            )
            self.assertTrue(found)

    def test_blocked_plan_shows_action_targets_and_verbose_condition_ids(self):
        from rich.console import Console
        from setup_cli.installation.models import (
            ActionCondition,
            ActionType,
            ConfirmationType,
            DependencyPolicy,
            InstallAction,
            InstallationPlan,
        )
        from setup_cli.installation.planner import PlanningResult

        probe = InstallAction(
            "model.chat.verify",
            ActionType.VERIFY,
            ("ollama.chat_model",),
            description_key="planner.action.verify",
            model_name="qwen2.5",
            service_endpoint="http://127.0.0.1:11434",
        )
        download = InstallAction(
            "model.chat.download",
            ActionType.DOWNLOAD,
            ("ollama.chat_model",),
            depends_on=("model.chat.verify",),
            confirmation_type=ConfirmationType.INDIVIDUAL,
            description_key="planner.action.download",
            condition=ActionCondition.IF_CHECKS_FAIL,
            condition_check_ids=("ollama.chat_model",),
            condition_source_action_ids=("model.chat.verify",),
            model_name="qwen2.5",
            service_endpoint="http://127.0.0.1:11434",
        )
        dimension = InstallAction(
            "embedding.dimension.verify",
            ActionType.VERIFY,
            description_key="planner.action.verify",
            model_name="nomic-embed-text:v2",
            service_endpoint="http://127.0.0.1:11434",
            description_params={"embedding_dimension": "1024"},
        )
        planning = PlanningResult(
            InstallationPlan(
                SetupMode.QUICK, "Darwin/arm64", True, (probe, download, dimension)
            )
        )
        output = io.StringIO()
        RichWizardInteraction(Console(file=output, width=100), verbose=True).show_plan(
            planning, "en", None
        )
        rendered = output.getvalue()
        self.assertIn("qwen2.5", rendered)
        self.assertIn("nomic-embed-text:v2", rendered)
        self.assertIn("1024", rendered)
        self.assertIn("http://127.0.0.1:11434", rendered)
        self.assertIn("ollama.chat_model", rendered)
        self.assertIn("model.chat.verify", rendered)

        start = InstallAction(
            "ollama.service.start_temp",
            ActionType.START_TEMPORARY_SERVICE,
            ("ollama.service",),
            description_key="planner.action.start_temporary_service",
            service_endpoint="http://127.0.0.1:11434",
        )
        stop = InstallAction(
            "ollama.service.stop_temp",
            ActionType.STOP_TEMPORARY_SERVICE,
            depends_on=(start.action_id,),
            required=True,
            confirmation_type=ConfirmationType.NONE,
            description_key="planner.action.stop_temporary_service",
            condition=ActionCondition.IF_ACTION_STARTED,
            condition_action_id=start.action_id,
            dependency_policy=DependencyPolicy.REQUIRE_COMPLETION,
            service_endpoint="http://127.0.0.1:11434",
        )
        cleanup_plan = PlanningResult(
            InstallationPlan(SetupMode.QUICK, "Darwin/arm64", True, (start, stop))
        )
        cleanup_output = io.StringIO()
        RichWizardInteraction(
            Console(file=cleanup_output, width=100), verbose=True
        ).show_plan(cleanup_plan, "en", None)
        self.assertIn("Condition", cleanup_output.getvalue())
        self.assertIn("ollama.service.start_temp", cleanup_output.getvalue())

    def test_unknown_action_name_remains_distinguishable_and_evidence_prompt_localizes(
        self,
    ):
        from rich.console import Console
        from setup_cli.ui.wizard_terminal import _action_label

        self.assertIn("future.handler", _action_label("future.handler", "en"))
        self.assertIn("future.handler", _action_label("future.handler", "zh-TW"))
        self.assertIn(
            "wizard.environment_evidence_changed_reinspect", WIZARD_MESSAGES["en"]
        )
        self.assertIn(
            "wizard.environment_evidence_changed_reinspect", WIZARD_MESSAGES["zh-TW"]
        )
        for language, expected in (
            ("en", "Tool or service evidence changed"),
            ("zh-TW", "核准後工具或服務證據已變更"),
        ):
            output = io.StringIO()
            ui = RichWizardInteraction(Console(file=output, width=100))
            ui.show_message("wizard.environment_evidence_changed_reinspect", language)
            self.assertIn(expected, output.getvalue())

    def test_rich_plan_has_compact_dependencies_and_target_once_at_narrow_widths(self):
        from rich.console import Console
        from setup_cli.wizard_orchestrator import _configuration_request

        for width in (80, 100, 120):
            with self.subTest(width=width), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                self._repo(root)
                manager = ConfigurationManager(
                    ExecutionContext(root.resolve()),
                    environ={
                        "JWT_SECRET": "synthetic-jwt-secret-value-000000000000000000"
                    },
                )
                facts = manager.inspect().facts
                planning = plan_installation(
                    _synthetic_report(),
                    root,
                    PlannerOptions(
                        mode=SetupMode.QUICK,
                        configuration=facts,
                        widget_bundle_present=True,
                        bootstrap_ready=True,
                    ),
                )
                self.assertFalse(planning.blocking_issues, planning.issues)
                request = _configuration_request(planning)
                self.assertIs(request.queue_enabled, False)
                preview = manager.preview(request)
                self.assertIn(
                    "QUEUE_ENABLED=false",
                    {f"{change.key}={change.value}" for change in preview.changes},
                )
                output = io.StringIO()
                ui = RichWizardInteraction(
                    Console(file=output, width=width, record=True)
                )
                ui.show_plan(planning, "en", preview)
                rendered = output.getvalue()
                normalized = " ".join(rendered.split())
                self.assertIn("Reuse Node.js", normalized)
                self.assertNotIn("node.reuse", normalized)
                self.assertIn("Prerequisites: 17", normalized)
                self.assertIn("Planned target", normalized)
                self.assertEqual(normalized.count("nomic-embed-text"), 1)
                self.assertEqual(normalized.count("http://localhost:11434"), 1)

                verbose_output = io.StringIO()
                verbose_ui = RichWizardInteraction(
                    Console(file=verbose_output, width=width, record=True), verbose=True
                )
                verbose_ui.show_plan(planning, "en", preview)
                self.assertIn("node.reuse", verbose_output.getvalue())
                self.assertIn("platform.verify", verbose_output.getvalue())

    def test_configuration_preview_distinguishes_reuse_and_configure(self):
        from rich.console import Console
        from setup_cli.installation.configuration import (
            ChangeKind,
            ConfigurationPreview,
            FieldChange,
            SecretAction,
        )
        from setup_cli.installation.models import (
            ActionType,
            InstallAction,
            InstallationPlan,
        )
        from setup_cli.installation.planner import PlanningResult

        target = {
            "chat_provider": "ollama",
            "chat_model": "llama3",
            "embedding_provider": "ollama",
            "embedding_model": "nomic-embed-text",
            "embedding_dimension": "768",
            "ollama_base_url": "http://localhost:11434",
        }
        cases = (
            (
                "config.reuse",
                (FieldChange("DEFAULT_CHAT_MODEL", ChangeKind.PRESERVE, "llama3"),),
                SecretAction.PRESERVE,
                "no configuration file will be written",
                "",
            ),
            (
                "config.configure",
                (
                    FieldChange("DEFAULT_CHAT_MODEL", ChangeKind.ADD, "llama3"),
                    FieldChange(
                        "DEFAULT_EMBEDDING_MODEL", ChangeKind.MODIFY, "nomic-embed-text"
                    ),
                    FieldChange(
                        "OLLAMA_BASE_URL", ChangeKind.PRESERVE, "http://localhost:11434"
                    ),
                    FieldChange("DEFAULT_CHAT_PROVIDER", ChangeKind.NOOP, "ollama"),
                ),
                SecretAction.GENERATE,
                "Add: DEFAULT_CHAT_MODEL",
                "Change: DEFAULT_EMBEDDING_MODEL",
            ),
        )
        for action_id, changes, secret, expected_one, expected_two in cases:
            for language, expected_keep in (
                ("en", "Keep: OLLAMA_BASE_URL"),
                ("zh-TW", "保留: OLLAMA_BASE_URL"),
            ):
                with self.subTest(action_id=action_id, language=language):
                    action = InstallAction(
                        action_id,
                        ActionType.REUSE
                        if action_id.endswith("reuse")
                        else ActionType.CONFIGURE,
                        description_key="planner.action.configure",
                        description_params=target,
                    )
                    final = InstallAction(
                        "installation.verify",
                        ActionType.VERIFY,
                        description_key="planner.action.verify",
                        description_params=target,
                    )
                    planning = PlanningResult(
                        InstallationPlan(
                            SetupMode.QUICK, "Darwin/arm64", True, (action, final)
                        )
                    )
                    preview = ConfigurationPreview(
                        changes, secret, False, snapshot_id="a" * 32
                    )
                    output = io.StringIO()
                    ui = RichWizardInteraction(Console(file=output, width=100))
                    ui.show_plan(planning, language, preview)
                    rendered = output.getvalue()
                    expected_one_for_language = (
                        expected_one
                        if language == "en"
                        else {
                            "Add: DEFAULT_CHAT_MODEL": "新增: DEFAULT_CHAT_MODEL",
                            "no configuration file will be written": "不會寫入設定檔",
                        }.get(expected_one, expected_one)
                    )
                    self.assertIn(expected_one_for_language, rendered)
                    if expected_two:
                        expected_two_for_language = (
                            expected_two
                            if language == "en"
                            else "修改: DEFAULT_EMBEDDING_MODEL"
                        )
                        self.assertIn(expected_two_for_language, rendered)
                    self.assertNotIn("JWT_SECRET", rendered)
                    self.assertNotIn("synthetic-jwt-secret", rendered)
                    if action_id == "config.reuse":
                        self.assertNotIn("DEFAULT_CHAT_MODEL", rendered)
                        self.assertNotIn("preserve →", rendered)
                    else:
                        self.assertIn(expected_keep, rendered)
                        self.assertNotIn("OLLAMA_BASE_URL →", rendered)
                        self.assertNotIn("DEFAULT_CHAT_PROVIDER →", rendered)

    def test_real_rich_authorization_refusals_explain_pre_execution_boundary(self):
        from rich.console import Console

        for deny_plan in (True, False):
            with (
                self.subTest(deny_plan=deny_plan),
                tempfile.TemporaryDirectory() as temporary,
            ):
                root = Path(temporary)
                self._repo(root)
                report = _synthetic_report()
                if not deny_plan:
                    report = DoctorReport(
                        report.platform,
                        [
                            replace(
                                check,
                                status=Status.FAIL,
                                message_key="synthetic",
                                detected_version=None,
                            )
                            if check.check_id in {"tool.node", "tool.pnpm"}
                            else check
                            for check in report.checks
                        ],
                    )
                answers = iter(["n"] if deny_plan else ["y", *("n" for _ in range(20))])
                output = io.StringIO()
                console = Console(file=output, width=100, record=True)
                ui = RichWizardInteraction(console)
                with mock.patch.object(
                    console,
                    "input",
                    side_effect=lambda _prompt, answers=answers: next(answers),
                ):
                    orchestrator, adapters = self._orchestrator(
                        root,
                        ui,
                        diagnostics=lambda *_args, report=report, **_kwargs: (
                            report.platform,
                            report.checks,
                        ),
                    )
                    outcome = orchestrator.run(language="en", mode=SetupMode.QUICK)
                self.assertIsNone(outcome.installation_result)
                self.assertFalse(adapters)
                if deny_plan:
                    self.assertEqual(outcome.exit_code, WizardExitCode.CANCELLED)
                    self.assertIn(
                        "this plan has not started execution", output.getvalue()
                    )
                else:
                    self.assertEqual(
                        outcome.exit_code,
                        WizardExitCode.INCOMPLETE,
                        (outcome.message_key, output.getvalue()),
                    )
                    self.assertIn("Required operations declined", output.getvalue())
                    self.assertIn("Install Node.js", output.getvalue())

    def test_custom_declining_temporary_ollama_is_not_reported_as_config_change(self):
        from rich.console import Console

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            self._repo(root)
            base = _synthetic_report()
            report = DoctorReport(
                base.platform,
                [
                    replace(
                        check,
                        status=Status.WARNING,
                        message_key="ollama.service.unreachable",
                    )
                    if check.check_id == "ollama.service"
                    else check
                    for check in base.checks
                ],
            )
            answers = iter(["n", "n", "n"])
            output = io.StringIO()
            console = Console(file=output, width=100, record=True)
            ui = RichWizardInteraction(console)
            with mock.patch.object(
                console, "input", side_effect=lambda _prompt: next(answers)
            ):
                orchestrator, adapters = self._orchestrator(
                    root,
                    ui,
                    diagnostics=lambda *_args, **_kwargs: (
                        report.platform,
                        report.checks,
                    ),
                )
                outcome = orchestrator.run(language="en", mode=SetupMode.CUSTOM)
            self.assertEqual(outcome.exit_code, WizardExitCode.INCOMPLETE)
            self.assertIsNone(outcome.installation_result)
            self.assertFalse(adapters)
            self.assertNotIn(
                WIZARD_MESSAGES["en"]["wizard.configuration_changed_reinspect"],
                output.getvalue(),
            )
            self.assertIn(
                "Ollama service availability needs verification", output.getvalue()
            )

    def test_real_rich_conditional_download_refusal_allows_present_model_verification(
        self,
    ):
        from rich.console import Console

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            self._repo(root)
            base = _synthetic_report()
            report = DoctorReport(
                base.platform,
                [
                    replace(
                        check,
                        status=Status.FAIL,
                        message_key="synthetic",
                    )
                    if check.check_id == "ollama.chat_model"
                    else check
                    for check in base.checks
                ],
            )
            output = io.StringIO()
            console = Console(file=output, width=100, record=True)
            ui = RichWizardInteraction(console)
            answers = iter(["y", "n", "n"])
            prompts = []
            adapter = _Adapter()
            adapter.model_outcomes["model.chat.verify"] = ConditionOutcome.PRESENT

            def answer(prompt):
                prompts.append(
                    prompt.plain if hasattr(prompt, "plain") else str(prompt)
                )
                return next(answers)

            with mock.patch.object(console, "input", side_effect=answer):
                orchestrator, _adapters = self._orchestrator(
                    root,
                    ui,
                    adapter=adapter,
                    diagnostics=lambda *_args, **_kwargs: (
                        report.platform,
                        report.checks,
                    ),
                )
                outcome = orchestrator.run(language="en", mode=SetupMode.QUICK)
            self.assertEqual(
                outcome.exit_code, WizardExitCode.SUCCESS, outcome.message_key
            )
            self.assertNotIn("model.chat.download", adapter.calls)
            self.assertIn("model.chat.final_verify", adapter.calls)
            self.assertIn("Download chat model", output.getvalue())
            self.assertTrue(
                any(
                    "If the fresh probe finds the model present" in prompt
                    for prompt in prompts
                )
            )

    def test_rich_progress_uses_localized_action_names_and_verbose_ids(self):
        from rich.console import Console

        for language, expected in (
            ("en", "Sync API dependencies"),
            ("zh-TW", "同步 API 依賴"),
        ):
            with self.subTest(language=language):
                output = io.StringIO()
                ui = RichWizardInteraction(Console(file=output, width=100))
                ui.begin_progress(language)
                try:
                    ui.progress(
                        ProgressEvent("api.sync", ActionStatus.RUNNING, "safe.running"),
                        language,
                    )
                    ui.progress(
                        ProgressEvent("api.sync", ActionStatus.SUCCESS, "safe.success"),
                        language,
                    )
                finally:
                    ui.end_progress()
                self.assertIn(expected, output.getvalue())
                self.assertNotIn("api.sync", output.getvalue())

                verbose_output = io.StringIO()
                verbose = RichWizardInteraction(
                    Console(file=verbose_output, width=100), verbose=True
                )
                verbose.begin_progress(language)
                try:
                    verbose.progress(
                        ProgressEvent("api.sync", ActionStatus.RUNNING, "safe.running"),
                        language,
                    )
                    verbose.progress(
                        ProgressEvent("api.sync", ActionStatus.SUCCESS, "safe.success"),
                        language,
                    )
                finally:
                    verbose.end_progress()
                self.assertIn("api.sync", verbose_output.getvalue())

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
                ui.show_result(result, "en", verbose=True)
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

    def test_rich_progress_elapsed_auto_refreshes_without_events_and_freezes(self):
        from rich.console import Console

        output = io.StringIO()
        console = Console(file=output, width=100, force_terminal=True, record=True)
        ui = RichWizardInteraction(console)
        clock = {"now": 100.0}
        ui._monotonic = lambda: clock["now"]

        def wait_for_rendered(value: str) -> None:
            deadline = time.monotonic() + 1.0
            while value not in output.getvalue() and time.monotonic() < deadline:
                time.sleep(0.01)
            self.assertIn(value, output.getvalue())

        ui.begin_progress("en")
        progress = ui._progress
        try:
            ui.progress(
                ProgressEvent("frontend.sync", ActionStatus.RUNNING, "safe.progress"),
                "en",
            )
            column = next(
                item
                for item in ui._progress.columns
                if isinstance(item, _ActionElapsedColumn)
            )
            self.assertIs(column._started_at, ui._progress_started_at)
            self.assertEqual(ui._progress_started_at["frontend.sync"], 100.0)
            wait_for_rendered("00:00")

            clock["now"] = 105.0
            wait_for_rendered("00:05")
            # No ProgressEvent was emitted between the clock changes.
            clock["now"] = 165.0
            wait_for_rendered("01:05")

            ui.progress(
                ProgressEvent("frontend.sync", ActionStatus.SUCCESS, "safe.finished"),
                "en",
            )
            self.assertIn("Elapsed: 01:05", output.getvalue())
            self.assertNotIn("frontend.sync", ui._progress_tasks)
            terminal_elapsed_count = output.getvalue().count("Elapsed: 01:05")
            clock["now"] = 999.0
            time.sleep(0.12)
            self.assertEqual(
                output.getvalue().count("Elapsed: 01:05"), terminal_elapsed_count
            )
        finally:
            ui.end_progress()
        self.assertFalse(progress.live.is_started)
        self.assertIsNone(progress.live._refresh_thread)

    def test_rich_progress_elapsed_is_per_action_and_reset_for_retry(self):
        from rich.console import Console

        output = io.StringIO()
        ui = RichWizardInteraction(Console(file=output, width=100, record=True))
        clock = {"now": 20.0}
        ui._monotonic = lambda: clock["now"]
        ui.begin_progress("zh-TW")
        try:
            ui.progress(
                ProgressEvent(
                    "api.sync",
                    ActionStatus.RUNNING,
                    "safe.progress",
                    completed=1,
                    total=2,
                    unit="items",
                ),
                "zh-TW",
            )
            started = ui._progress_started_at["api.sync"]
            clock["now"] = 25.0
            ui.progress(
                ProgressEvent("api.sync", ActionStatus.RUNNING, "safe.progress"),
                "zh-TW",
            )
            self.assertEqual(ui._progress_started_at["api.sync"], started)
            clock["now"] = 85.0
            ui.progress(
                ProgressEvent(
                    "api.sync",
                    ActionStatus.RUNNING,
                    "safe.progress",
                    completed=1,
                    total=3,
                    unit="items",
                ),
                "zh-TW",
            )
            self.assertEqual(ui._progress_started_at["api.sync"], started)
            ui.progress(
                ProgressEvent("api.sync", ActionStatus.FAILED, "safe.failed"),
                "zh-TW",
            )
            self.assertIn("經過時間: 01:05", output.getvalue())

            clock["now"] = 200.0
            ui.progress(
                ProgressEvent("frontend.sync", ActionStatus.RUNNING, "safe.running"),
                "zh-TW",
            )
            self.assertEqual(ui._progress_started_at["frontend.sync"], 200.0)
            frontend_task_id = ui._progress_tasks["frontend.sync"]
            frontend_task = next(
                task for task in ui._progress.tasks if task.id == frontend_task_id
            )
            elapsed_column = next(
                column
                for column in ui._progress.columns
                if isinstance(column, _ActionElapsedColumn)
            )
            self.assertEqual(elapsed_column.render(frontend_task).plain, "00:00")
            for action_id, status in (
                ("skipped.action", ActionStatus.SKIPPED),
                ("blocked.action", ActionStatus.BLOCKED),
            ):
                ui.progress(ProgressEvent(action_id, status, "safe.terminal"), "zh-TW")
                self.assertNotIn(action_id, ui._progress_tasks)
                self.assertNotIn(action_id, ui._progress_started_at)
            self.assertNotIn("frontend.sync", ui._progress_terminal)
        finally:
            ui.end_progress()

        clock["now"] = 300.0
        ui.begin_progress("zh-TW")
        try:
            ui.progress(
                ProgressEvent("api.sync", ActionStatus.RUNNING, "safe.running"),
                "zh-TW",
            )
            self.assertEqual(ui._progress_started_at["api.sync"], 300.0)
            clock["now"] = 305.0
            ui.progress(
                ProgressEvent("api.sync", ActionStatus.CANCELLED, "safe.cancelled"),
                "zh-TW",
            )
            self.assertIn("經過時間: 00:05", output.getvalue())
            frozen_cancel_count = output.getvalue().count("經過時間: 00:05")
            clock["now"] = 999.0
            self.assertEqual(
                output.getvalue().count("經過時間: 00:05"), frozen_cancel_count
            )
        finally:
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
                    raise AssertionError("result rendering must not offer retry")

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
                start_calls = 0
                cleanup_calls = 0

                def execute(self, action, context, **kwargs):
                    if action.action_id == "ollama.service.start_temp":
                        self.start_calls += 1
                        kwargs["register_owned_resource"](object())
                        kwargs["cancellation"].cancel()
                        return _action_result(action, check_ids=action.check_ids)
                    if action.action_id == "ollama.service.stop_temp":
                        self.cleanup_calls += 1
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
                    raise AssertionError("cleanup failure must not offer retry")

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
            adapter = OwnedThenFailedCleanup()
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
            self.assertEqual(
                outcome.installation_result.status, InstallationStatus.FAILED
            )
            self.assertEqual(outcome.exit_code, WizardExitCode.FAILED)
            self.assertFalse(ui.retry_offered)
            self.assertEqual(adapter.start_calls, 1)
            self.assertEqual(adapter.cleanup_calls, 1)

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
                orchestrator, adapters = self._orchestrator(root, ui)
                outcome = orchestrator.run(language="en", mode=SetupMode.QUICK)
                self.assertEqual(outcome.exit_code, WizardExitCode.SUCCESS)
                self.assertEqual(
                    outcome.installation_result.status, InstallationStatus.SUCCESS
                )
                self.assertTrue(any(adapter.calls for adapter in adapters))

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
                self.assertIn(
                    "Reuse Node.js" if language == "en" else "重用 Node.js",
                    output,
                )
                self.assertNotIn("node.reuse", output)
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

    def test_rich_custom_configuration_targets_preview_and_authorization_stay_bound(
        self,
    ):
        from rich.console import Console
        from setup_cli.installation.executor import planning_fingerprint

        scenarios = (
            (
                "chat only",
                ["y", "qwen2.5", "", "n"],
                "qwen2.5",
                "nomic-embed-text",
                "768",
                {"DEFAULT_CHAT_MODEL"},
            ),
            (
                "embedding and dimension",
                ["y", "", "nomic-embed-text:v2", "1024", "y"],
                "llama3",
                "nomic-embed-text:v2",
                "1024",
                {"DEFAULT_EMBEDDING_MODEL", "EMBEDDING_DIMENSIONS"},
            ),
        )
        for (
            label,
            initial_answers,
            chat,
            embedding,
            dimension,
            changed_fields,
        ) in scenarios:
            with (
                self.subTest(scenario=label),
                tempfile.TemporaryDirectory() as temporary,
            ):
                root = Path(temporary)
                self._repo(root)
                env_path = root / "apps/api/.env"
                before_env = env_path.read_bytes()
                output = io.StringIO()
                console = Console(file=output, width=100, record=True)

                class ScriptedRichInteraction(RichWizardInteraction):
                    def __init__(self, terminal, answers):
                        super().__init__(terminal)
                        self.answers = iter(answers)

                    def _input(self, prompt):
                        try:
                            answer = next(self.answers)
                        except StopIteration:
                            answer = "y"
                        self.console.print(prompt, end="")
                        return answer

                ui = ScriptedRichInteraction(console, initial_answers)
                base = _synthetic_report()
                orchestrator, adapters = self._orchestrator(
                    root,
                    ui,
                    diagnostics=lambda *_args, _report=base, **_kwargs: (
                        _report.platform,
                        _report.checks,
                    ),
                )
                outcome = orchestrator.run(language="en", mode=SetupMode.CUSTOM)

                self.assertEqual(
                    outcome.exit_code,
                    WizardExitCode.SUCCESS,
                    (
                        outcome.message_key,
                        getattr(outcome.installation_result, "status", None),
                    ),
                )
                self.assertEqual(len(adapters), 1)
                self.assertEqual(env_path.read_bytes(), before_env)
                planning = outcome.planning_result
                actions = {item.action_id: item for item in planning.plan.actions}
                config_action = actions["config.models.configure"]
                final_action = actions["installation.verify"]
                dimension_action = actions["embedding.dimension.verify"]
                self.assertEqual(config_action.description_params["chat_model"], chat)
                self.assertEqual(
                    config_action.description_params["embedding_model"], embedding
                )
                self.assertEqual(
                    config_action.description_params["embedding_dimension"], dimension
                )
                self.assertEqual(final_action.description_params["chat_model"], chat)
                self.assertEqual(
                    final_action.description_params["embedding_model"], embedding
                )
                self.assertEqual(
                    final_action.description_params["embedding_dimension"], dimension
                )
                self.assertEqual(
                    dimension_action.description_params["embedding_dimension"],
                    dimension,
                )
                self.assertEqual(dimension_action.model_name, embedding)
                for action_id in ("model.chat.verify", "model.chat.final_verify"):
                    self.assertEqual(actions[action_id].model_name, chat)
                for action_id in (
                    "model.embedding.verify",
                    "model.embedding.final_verify",
                ):
                    self.assertEqual(actions[action_id].model_name, embedding)

                binding = adapters[0].binding
                preview = binding["configuration_preview"]
                preview_fields = {change.key for change in preview.changes}
                self.assertTrue(changed_fields <= preview_fields, preview_fields)
                authorization = binding["authorization"]
                context = outcome.effective_context
                self.assertEqual(
                    authorization.plan_fingerprint,
                    planning_fingerprint(planning, context),
                )
                self.assertEqual(
                    authorization.configuration_preview_bindings,
                    frozenset(
                        (action_id, preview.snapshot_id)
                        for action_id in (
                            "config.models.backup",
                            "config.models.configure",
                            "config.models.verify",
                        )
                    ),
                )
                self.assertIn("Update model settings", output.getvalue())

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

    def test_clean_missing_env_real_doctor_defaults_do_not_conflict_with_quick_plan(
        self,
    ):
        with tempfile.TemporaryDirectory(
            prefix="wizard clean provenance "
        ) as temporary:
            root = Path(temporary)
            self._repo(root)
            (root / "apps/api/.env").unlink()
            (root / "apps/api/src").mkdir()
            from shutil import copy2

            copy2(
                Path(__file__).resolve().parents[3] / "apps/api/src/config.py",
                root / "apps/api/src/config.py",
            )
            context = ExecutionContext(
                root,
                api_base_python_path=Path(
                    getattr(sys, "_base_executable", sys.executable)
                ).resolve(),
            )

            class CapturingUI(_UI):
                def show_diagnostics(self, report, language):
                    super().show_diagnostics(report, language)
                    self.report = report

                def collect_options(
                    self, mode, report, facts, widget, bootstrap, language
                ):
                    self.facts = facts
                    return super().collect_options(
                        mode, report, facts, widget, bootstrap, language
                    )

            ui = CapturingUI()

            class SyntheticDarwinPlatform:
                def identify(self):
                    return _synthetic_report().platform, CheckResult(
                        "platform.support",
                        "platform",
                        Status.PASS,
                        "Synthetic supported target for host-independent Wizard integration.",
                        required=True,
                        message_key="platform.supported",
                    )

            def diagnostics_for_supported_target(selected_root, *, execution_context):
                return run_diagnostics(
                    selected_root,
                    platform_adapter=SyntheticDarwinPlatform(),
                    execution_context=execution_context,
                )

            orchestrator = WizardOrchestrator(
                root=root,
                interaction=ui,
                context_factory=lambda _root: context,
                diagnostics=diagnostics_for_supported_target,
                configuration_factory=lambda ctx: ConfigurationManager(ctx, environ={}),
                readiness=lambda _context: True,
                ollama_target_diagnostics=lambda _context: CheckResult(
                    "ollama.installed",
                    "provider",
                    Status.PASS,
                    "Ollama executable verified by the target probe.",
                    detected_version="0.7.0",
                    required=True,
                    message_key="ollama.installation.available",
                ),
            )
            with (
                mock.patch.dict(
                    os.environ,
                    {"PATH": os.defpath},
                ),
            ):
                outcome = orchestrator.run(
                    language="en", mode=SetupMode.QUICK, dry_run=True
                )

            self.assertEqual(
                outcome.exit_code,
                WizardExitCode.INCOMPLETE,
                (outcome.message_key, outcome.planning_result, ui.messages),
            )
            self.assertIsNotNone(outcome.planning_result)
            check = next(
                item for item in ui.report.checks if item.check_id == "config.required"
            )
            self.assertEqual(check.status, Status.PASS)
            self.assertEqual(check.configuration_sources, ("api_defaults",))
            self.assertEqual(ui.facts.configuration_sources, ("missing",))
            self.assertNotIn(
                "configuration_inconsistent",
                {issue.code for issue in outcome.planning_result.issues},
            )
            self.assertIn(
                "config.configure",
                {action.action_id for action in outcome.planning_result.plan.actions},
                (
                    outcome.planning_result.blocking_issues,
                    outcome.planning_result.issues,
                    [
                        (item.check_id, item.status, item.message_key)
                        for item in ui.report.checks
                    ],
                ),
            )
            self.assertTrue(
                any(
                    issue.code
                    in {"model_requires_recheck", "ollama_service_unverified"}
                    for issue in outcome.planning_result.issues
                )
            )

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
                rechecks = 0

                def choose_rediagnosis(self, language):
                    self.rechecks += 1
                    if self.rechecks > 1:
                        raise AssertionError("unexpected extra re-diagnosis")
                    node.unlink()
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

    def test_unsupported_preflight_uses_finite_rediagnosis_and_never_mutates(self):
        for operating_system, architecture in (
            ("Linux", "x86_64"),
            ("Windows", "AMD64"),
        ):
            with (
                self.subTest(operating_system=operating_system),
                tempfile.TemporaryDirectory() as temporary,
            ):
                root = Path(temporary)
                self._repo(root)
                ui = _UI(rediagnose=True)
                orchestrator, adapters = self._orchestrator(root, ui)
                with (
                    mock.patch(
                        "setup_cli.installation.executor.platform.system",
                        return_value=operating_system,
                    ),
                    mock.patch(
                        "setup_cli.installation.executor.platform.machine",
                        return_value=architecture,
                    ),
                ):
                    outcome = orchestrator.run(language="en", mode=SetupMode.QUICK)

                self.assertEqual(outcome.exit_code, WizardExitCode.INCOMPLETE)
                self.assertEqual(ui.diagnostics_count, 2)
                self.assertEqual(len(adapters), 2)
                self.assertTrue(all(not adapter.calls for adapter in adapters))


if __name__ == "__main__":
    unittest.main()
