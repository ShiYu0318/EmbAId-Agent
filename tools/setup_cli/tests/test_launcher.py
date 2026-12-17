from __future__ import annotations

import io
import os
import signal
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from rich.console import Console
from setup_cli.core.models import Status
from setup_cli.installation.context import ExecutionContext
from setup_cli.installation.models import (
    ActionType,
    CancellationToken,
    SetupMode,
    WizardExitCode,
)
from setup_cli.launcher import (
    _cleanup_on_exit,
    _foreground_menu,
    _foreground_signals,
    _run_interactive,
    build_parser,
    main,
)
from setup_cli.launcher_orchestrator import (
    LauncherOrchestrator,
    LauncherRun,
    _prepare_runtime_context,
)
from setup_cli.locales import launcher_messages
from setup_cli.runtime.macos import MacOSRuntimeAdapter
from setup_cli.runtime.models import (
    InstallationReadiness,
    RuntimeExitCode,
    RuntimeResult,
    RuntimeSessionStatus,
    ServiceId,
)
from setup_cli.runtime.preflight import (
    ExecutableState,
    PortState,
    evaluate_runtime_preflight,
)
from setup_cli.runtime.session import RuntimeSessionController, SessionPhase
from setup_cli.runtime.setup_integration import (
    SetupAuthorization,
    SetupIntegrationResult,
    SetupIntegrationStatus,
)
from setup_cli.ui.launcher_terminal import (
    InputPollResult,
    InputPollStatus,
    LauncherTerminal,
)
from setup_cli.wizard_orchestrator import WizardOutcome
from test_runtime_services import (
    _FakeListener,
    _FakeOllama,
    _FakePopen,
    _Fixture,
)


class LauncherCliTests(unittest.TestCase):
    def test_queue_unsupported_diagnostic_is_bilingual_and_actionable(self):
        for language, expected in (
            ("en", "does not manage a separate Queue Worker"),
            ("zh-TW", "不管理額外的 Queue Worker"),
        ):
            with self.subTest(language=language):
                output = io.StringIO()
                terminal = LauncherTerminal(
                    console=Console(file=output, width=120), language=language
                )
                terminal.show_failure("preflight.queue_unsupported")
                text = output.getvalue()
                self.assertIn(expected, text)
                self.assertIn("QUEUE_ENABLED=false", text)
                self.assertIn("process environment", text.lower())

    def test_help_is_localized_and_parsing_has_only_supported_options(self):
        english = build_parser("en").format_help()
        chinese = build_parser("zh-TW").format_help()
        for option in ("--lang", "--no-browser", "--verbose", "--help"):
            self.assertIn(option, english)
        self.assertIn("介面語言", chinese)
        self.assertNotIn("--mode", english)
        self.assertNotIn("--root", english)
        self.assertEqual(launcher_messages("unknown")["title"], "EmbAId Agent Launcher")

    def test_help_does_not_construct_orchestrator_or_runtime(self):
        output = io.StringIO()
        with (
            patch("sys.stdout", output),
            patch(
                "setup_cli.launcher._run_interactive",
                side_effect=AssertionError("help must not start Runtime"),
            ),
        ):
            code = main(["--lang", "zh-TW", "--help"])
        self.assertEqual(code, 0)
        self.assertIn("--no-browser", output.getvalue())
        self.assertNotIn("--mode", output.getvalue())

    def test_non_tty_exits_incomplete_before_context_or_session_creation(self):
        with (
            patch(
                "setup_cli.launcher.repository_root", return_value=Path("/safe/repo")
            ),
            patch(
                "sys.stdin",
                io.StringIO(""),
            ),
            patch("sys.stdout", io.StringIO()) as output,
        ):
            code = main(["--lang", "en", "--no-browser"])
        self.assertEqual(code, 2)
        self.assertIn("interactive terminal", output.getvalue())

    def test_signal_handlers_are_restored_after_foreground_scope(self):
        token = CancellationToken()
        prior = {
            signum: signal.getsignal(signum)
            for signum in (signal.SIGINT, signal.SIGTERM)
        }
        with _foreground_signals(token):
            self.assertTrue(
                all(signal.getsignal(signum) != prior[signum] for signum in prior)
            )
        self.assertEqual(
            {signum: signal.getsignal(signum) for signum in prior},
            prior,
        )

    def test_received_signal_cancels_token_and_restores_handlers(self):
        token = CancellationToken()
        prior = {sig: signal.getsignal(sig) for sig in (signal.SIGINT, signal.SIGTERM)}
        with _foreground_signals(token):
            handler = signal.getsignal(signal.SIGTERM)
            handler(signal.SIGTERM, None)
            self.assertTrue(token.is_cancelled)
        self.assertEqual(
            {sig: signal.getsignal(sig) for sig in prior},
            prior,
        )

    def test_signal_cancellation_marker_is_repeatable_and_visible(self):
        token = CancellationToken()
        token.cancel_from_signal()
        token.cancel_from_signal()
        self.assertTrue(token.is_cancelled)

    def test_exit_code_zero_is_not_treated_as_missing(self):
        result = SimpleNamespace(exit_code=0)
        from setup_cli.launcher import _exit_code

        self.assertEqual(_exit_code(result), 0)

    def test_startup_failure_exit_code_survives_successful_cleanup(self):
        context = object()
        expected = (
            ServiceId.OLLAMA,
            ServiceId.BACKEND_API,
            ServiceId.DASHBOARD,
        )
        startup_failure = RuntimeResult(
            InstallationReadiness.READY,
            RuntimeSessionStatus.FAILED,
            error_code="runtime.startup_failed",
            expected_required_services=expected,
        )
        controller, _ = _cleanup_controller()
        run = LauncherRun(startup_failure, controller=controller)
        orchestrator = Mock()
        orchestrator.start.return_value = run
        with patch(
            "setup_cli.launcher._default_orchestrator", return_value=orchestrator
        ):
            exit_code = _run_interactive(
                context,
                language="en",
                no_browser=True,
                verbose=False,
                cancellation=CancellationToken(),
            )
        self.assertEqual(exit_code, int(RuntimeExitCode.FAILED))
        controller.stop.assert_called_once_with()

    def test_real_session_controller_preserves_operation_outcome_after_clean_stop(self):
        fixture = _Fixture()
        self.addCleanup(fixture.cleanup)
        context = fixture.context
        cases = (
            (InstallationReadiness.UNVERIFIED, RuntimeExitCode.CANCELLED),
            (InstallationReadiness.NOT_READY, RuntimeExitCode.INCOMPLETE),
            (InstallationReadiness.ERROR, RuntimeExitCode.FAILED),
        )
        for readiness, expected_exit in cases:
            with self.subTest(readiness=readiness):
                evaluator = lambda _context, value=readiness: fixture.report(value)
                adapter = MacOSRuntimeAdapter(
                    process_factory=lambda *_args, **_kwargs: self.fail(
                        "a non-ready Session must not spawn"
                    ),
                    identity_probe=lambda *_args: self.fail("no process to inspect"),
                    platform_probe=lambda: ("Darwin", "arm64"),
                    process_group_probe=lambda _group: False,
                )
                controller = RuntimeSessionController(
                    execution_context=context,
                    adapter=adapter,
                    readiness_evaluator=evaluator,
                )
                initial = controller.start(
                    session_id=f"outcome-{readiness}",
                    cancelled=(
                        (lambda: True)
                        if readiness == InstallationReadiness.UNVERIFIED
                        else (lambda: False)
                    ),
                )
                stopped = controller.stop()
                self.assertEqual(stopped.session_status, initial.session_status)
                self.assertFalse(stopped.cleanup_failed)
                self.assertEqual(controller.snapshot.cleanup_obligations, ())
                terminal = Mock()
                self.assertEqual(
                    _cleanup_on_exit(
                        controller,
                        terminal,
                        int(expected_exit),
                        cancellation=CancellationToken(),
                    ),
                    int(expected_exit),
                )
                self.assertEqual(stopped.exit_code, expected_exit)

    def test_cleanup_retry_requires_explicit_confirmation_and_preserves_failure(self):
        controller, _ = _cleanup_controller(cleanup_failure=True)
        attempts = [0]

        def stop():
            attempts[0] += 1
            if attempts[0] == 1:
                return RuntimeResult(
                    InstallationReadiness.READY,
                    RuntimeSessionStatus.FAILED,
                    cleanup_failed=True,
                    error_code="runtime.startup_failed",
                    expected_required_services=(
                        ServiceId.OLLAMA,
                        ServiceId.BACKEND_API,
                        ServiceId.DASHBOARD,
                    ),
                )
            controller.snapshot.cleanup_obligations = ()
            controller.snapshot.phase = SessionPhase.FAILED
            return RuntimeResult(
                InstallationReadiness.READY,
                RuntimeSessionStatus.FAILED,
                error_code="runtime.startup_failed",
                expected_required_services=(
                    ServiceId.OLLAMA,
                    ServiceId.BACKEND_API,
                    ServiceId.DASHBOARD,
                ),
            )

        controller.stop.side_effect = stop
        terminal = Mock()
        terminal.confirm_cleanup_retry.return_value = True
        self.assertEqual(
            _cleanup_on_exit(controller, terminal, int(RuntimeExitCode.FAILED)),
            int(RuntimeExitCode.FAILED),
        )
        self.assertEqual(controller.stop.call_count, 2)
        terminal.confirm_cleanup_retry.assert_called_once_with()

    def test_ready_render_failure_still_stops_controller(self):
        controller, successful_stop = _cleanup_controller()
        ready = SimpleNamespace(runtime_ready=True, services=(), error_code=None)
        orchestrator = Mock()
        orchestrator.start.return_value = SimpleNamespace(
            result=ready, controller=controller
        )
        with (
            patch(
                "setup_cli.launcher._default_orchestrator", return_value=orchestrator
            ),
            patch.object(
                LauncherTerminal, "render_result", side_effect=OSError("closed")
            ),
        ):
            code = _run_interactive(
                object(),
                language="en",
                no_browser=True,
                verbose=False,
                cancellation=CancellationToken(),
                console=Console(file=io.StringIO()),
            )
        self.assertEqual(code, int(RuntimeExitCode.FAILED))
        controller.stop.assert_called_once_with()
        self.assertEqual(controller.snapshot.cleanup_obligations, ())
        self.assertEqual(successful_stop.session_status, RuntimeSessionStatus.COMPLETED)

    def test_failure_rendering_error_does_not_prevent_cleanup(self):
        controller, _ = _cleanup_controller()
        failed = RuntimeResult(
            InstallationReadiness.READY,
            RuntimeSessionStatus.FAILED,
            error_code="runtime.startup_failed",
            expected_required_services=(
                ServiceId.OLLAMA,
                ServiceId.BACKEND_API,
                ServiceId.DASHBOARD,
            ),
        )
        orchestrator = Mock()
        orchestrator.start.return_value = SimpleNamespace(
            result=failed, controller=controller
        )

        def broken_say(_terminal, key, **_kwargs):
            if key == "error":
                raise BrokenPipeError

        with (
            patch(
                "setup_cli.launcher._default_orchestrator", return_value=orchestrator
            ),
            patch.object(
                LauncherTerminal, "show_failure", side_effect=OSError("closed")
            ),
            patch.object(
                LauncherTerminal, "say", autospec=True, side_effect=broken_say
            ),
        ):
            code = _run_interactive(
                object(),
                language="en",
                no_browser=True,
                verbose=False,
                cancellation=CancellationToken(),
                console=Console(file=io.StringIO()),
            )
        self.assertEqual(code, int(RuntimeExitCode.FAILED))
        controller.stop.assert_called_once_with()

    def test_cleanup_failure_overrides_normal_exit_without_success_message(self):
        controller, _ = _cleanup_controller(cleanup_failure=True)
        ready = SimpleNamespace(runtime_ready=True, services=(), error_code=None)
        orchestrator = Mock()
        orchestrator.start.return_value = SimpleNamespace(
            result=ready, controller=controller
        )
        events = iter((InputPollResult(InputPollStatus.LINE, line="4"),))
        output = io.StringIO()
        with patch(
            "setup_cli.launcher._default_orchestrator", return_value=orchestrator
        ):
            code = _run_interactive(
                object(),
                language="en",
                no_browser=True,
                verbose=False,
                cancellation=CancellationToken(),
                console=Console(file=output),
                input_poller=lambda _timeout: next(events),
            )
        self.assertEqual(code, int(RuntimeExitCode.FAILED))
        self.assertNotIn("Launcher stopped.", output.getvalue())
        controller.stop.assert_called_once_with()

    def test_eof_enters_cleanup_instead_of_returning_with_owned_resources(self):
        controller, _ = _cleanup_controller()
        ready = SimpleNamespace(runtime_ready=True, services=(), error_code=None)
        orchestrator = Mock()
        orchestrator.start.return_value = SimpleNamespace(
            result=ready, controller=controller
        )
        with patch(
            "setup_cli.launcher._default_orchestrator", return_value=orchestrator
        ):
            code = _run_interactive(
                object(),
                language="en",
                no_browser=True,
                verbose=False,
                cancellation=CancellationToken(),
                console=Console(file=io.StringIO()),
                input_poller=lambda _timeout: InputPollResult(InputPollStatus.EOF),
            )
        self.assertEqual(code, int(RuntimeExitCode.COMPLETED))
        controller.stop.assert_called_once_with()

    def test_automatic_browser_is_opened_once_and_no_browser_suppresses_it(self):
        endpoint = "http://127.0.0.1:3000"
        ready = SimpleNamespace(runtime_ready=True, services=(), error_code=None)
        for no_browser, expected_calls in ((False, 1), (True, 0)):
            with self.subTest(no_browser=no_browser):
                controller, _ = _cleanup_controller()
                controller.snapshot.approved_baseline = SimpleNamespace(
                    service_plan=SimpleNamespace(
                        api_endpoint="http://127.0.0.1:8000",
                        dashboard_endpoint=endpoint,
                    )
                )
                controller.adapter.open_browser.return_value = True
                orchestrator = Mock()
                orchestrator.start.return_value = SimpleNamespace(
                    result=ready, controller=controller
                )
                events = iter((InputPollResult(InputPollStatus.LINE, line="4"),))
                with patch(
                    "setup_cli.launcher._default_orchestrator",
                    return_value=orchestrator,
                ):
                    code = _run_interactive(
                        object(),
                        language="en",
                        no_browser=no_browser,
                        verbose=False,
                        cancellation=CancellationToken(),
                        console=Console(file=io.StringIO()),
                        input_poller=lambda _timeout, events=events: next(events),
                    )
                self.assertEqual(code, int(RuntimeExitCode.COMPLETED))
                self.assertEqual(
                    controller.adapter.open_browser.call_count, expected_calls
                )

    def test_cancellation_immediately_after_startup_skips_browser_and_stops(self):
        token = CancellationToken()
        controller, _ = _cleanup_controller()
        controller.snapshot.approved_baseline = SimpleNamespace(
            service_plan=SimpleNamespace(
                api_endpoint="http://127.0.0.1:8000",
                dashboard_endpoint="http://127.0.0.1:3000",
            )
        )
        ready = SimpleNamespace(runtime_ready=True, services=(), error_code=None)
        orchestrator = Mock()
        orchestrator.start.return_value = SimpleNamespace(
            result=ready, controller=controller
        )
        with (
            patch(
                "setup_cli.launcher._default_orchestrator", return_value=orchestrator
            ),
            patch.object(
                LauncherTerminal,
                "render_result",
                side_effect=lambda *_args, **_kwargs: token.cancel(),
            ),
        ):
            code = _run_interactive(
                object(),
                language="en",
                no_browser=False,
                verbose=False,
                cancellation=token,
                console=Console(file=io.StringIO()),
            )
        self.assertEqual(code, int(RuntimeExitCode.CANCELLED))
        controller.adapter.open_browser.assert_not_called()
        controller.stop.assert_called_once_with()

    def test_sigint_and_sigterm_cancel_foreground_and_still_stop_owned_session(self):
        ready = SimpleNamespace(runtime_ready=True, services=(), error_code=None)
        for signum in (signal.SIGINT, signal.SIGTERM):
            with self.subTest(signal=signum):
                token = CancellationToken()
                controller, _ = _cleanup_controller()
                orchestrator = Mock()
                orchestrator.start.return_value = SimpleNamespace(
                    result=ready, controller=controller
                )

                def deliver_signal(_timeout, signum=signum):
                    signal.getsignal(signum)(signum, None)
                    return InputPollResult(InputPollStatus.TIMEOUT)

                with (
                    patch(
                        "setup_cli.launcher._default_orchestrator",
                        return_value=orchestrator,
                    ),
                    _foreground_signals(token),
                ):
                    code = _run_interactive(
                        object(),
                        language="en",
                        no_browser=True,
                        verbose=False,
                        cancellation=token,
                        console=Console(file=io.StringIO()),
                        input_poller=deliver_signal,
                    )
                self.assertEqual(code, int(RuntimeExitCode.CANCELLED))
                self.assertTrue(token.is_cancelled)
                controller.stop.assert_called_once_with()


class LauncherReadinessPolicyTests(unittest.TestCase):
    def setUp(self):
        self.fixture = _Fixture()
        self.addCleanup(self.fixture.cleanup)
        context_paths = {
            name: value.resolve(strict=True)
            for name in (
                "node_path",
                "pnpm_path",
                "uv_path",
                "api_base_python_path",
                "api_python_path",
                "ollama_path",
                "api_venv_path",
            )
            if (value := getattr(self.fixture.context, name)) is not None
        }
        self.context = replace(
            self.fixture.context,
            repo_root=self.fixture.root.resolve(strict=True),
            **context_paths,
        )
        self.fixture.context = self.context
        self.adapter = _AdapterStub()
        self.controller_calls = []

    def controller_factory(self, context, adapter):
        self.controller_calls.append((context, adapter))
        return _ControllerStub(context, adapter)

    def make_orchestrator(self, report):
        return LauncherOrchestrator(
            context=self.context,
            wizard_runner=lambda *_args: self.fail("unexpected Wizard"),
            readiness_evaluator=lambda _context: report,
            adapter_factory=lambda: self.adapter,
            controller_factory=self.controller_factory,
            platform_probe=lambda: ("Darwin", "arm64"),
        )

    def test_context_preparation_selects_api_venv_and_keeps_base_python_separate(self):
        original = replace(
            self.context,
            node_path=None,
            pnpm_path=None,
            api_python_path=None,
            ollama_path=None,
            api_venv_path=None,
        )
        cli_python = self.fixture.root / "tools/setup_cli/.venv/bin/python"
        cli_python.parent.mkdir(parents=True, exist_ok=True)
        cli_python.write_text("CLI venv test marker\n", encoding="utf-8")
        cli_python.chmod(0o700)
        discovered = {
            "node": self.context.node_path,
            "pnpm": self.context.pnpm_path,
            "ollama": self.context.ollama_path,
        }
        api_python_relative = (
            Path("apps/api/.venv/Scripts/python.exe")
            if os.name == "nt"
            else Path("apps/api/.venv/bin/python")
        )

        with (
            patch(
                "setup_cli.launcher_orchestrator.discover_repository_pnpm",
                return_value=None,
            ),
            patch(
                "setup_cli.launcher_orchestrator._python_tool_check",
                return_value=SimpleNamespace(status=Status.PASS),
            ),
            patch(
                "setup_cli.launcher_orchestrator.shutil.which",
                side_effect=lambda name, path=None: str(discovered[name]),
            ),
        ):
            selected = _prepare_runtime_context(original)

        self.assertIsNone(original.api_python_path)
        self.assertEqual(
            selected.api_python_path,
            self.context.repo_root / api_python_relative,
        )
        self.assertEqual(
            selected.api_venv_path, self.context.repo_root / "apps/api/.venv"
        )
        self.assertNotEqual(selected.api_python_path, cli_python)
        self.assertEqual(
            selected.api_base_python_path, self.context.api_base_python_path
        )
        self.assertEqual(selected.node_path, self.context.node_path)
        self.assertEqual(selected.pnpm_path, self.context.pnpm_path)
        self.assertEqual(selected.ollama_path, self.context.ollama_path)

    def test_existing_api_python_outside_repository_venv_is_not_replaced(self):
        wrong_python = self.fixture.root / ".other-repo/api/.venv/bin/python"
        wrong_python.parent.mkdir(parents=True)
        wrong_python.write_text("untrusted interpreter marker\n", encoding="utf-8")
        wrong_python.chmod(0o700)
        context = replace(
            self.context,
            api_python_path=wrong_python,
            api_venv_path=self.context.repo_root / "apps/api/.venv",
        )

        with self.assertRaises(ValueError):
            _prepare_runtime_context(context)
        self.assertEqual(context.api_python_path, wrong_python)

    def test_unverified_new_api_python_is_not_handed_off(self):
        original = replace(
            self.context,
            node_path=None,
            pnpm_path=None,
            api_python_path=None,
            ollama_path=None,
            api_venv_path=None,
        )
        with (
            patch(
                "setup_cli.launcher_orchestrator._python_tool_check",
                return_value=SimpleNamespace(status=Status.ERROR),
            ),
            self.assertRaises(ValueError),
        ):
            _prepare_runtime_context(original)
        self.assertIsNone(original.api_python_path)

    def test_missing_api_venv_never_uses_bootstrap_base_python(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "apps/api").mkdir(parents=True)
            base_python = root / "base-python"
            base_python.write_text("base interpreter marker\n", encoding="utf-8")
            base_python.chmod(0o700)
            original = ExecutionContext(root, api_base_python_path=base_python)
            with (
                patch(
                    "setup_cli.launcher_orchestrator.discover_repository_pnpm",
                    return_value=None,
                ),
                patch(
                    "setup_cli.launcher_orchestrator.shutil.which", return_value=None
                ),
            ):
                selected = _prepare_runtime_context(original)
            self.assertIsNone(selected.api_python_path)
            self.assertEqual(selected.api_base_python_path, base_python)

    def test_real_orchestration_passes_selected_context_to_readiness_and_preflight(
        self,
    ):
        original = replace(
            self.context,
            node_path=None,
            pnpm_path=None,
            api_python_path=None,
            ollama_path=None,
            api_venv_path=None,
        )
        discovered = {
            "node": self.context.node_path,
            "pnpm": self.context.pnpm_path,
            "ollama": self.context.ollama_path,
        }
        api_python_relative = (
            Path("apps/api/.venv/Scripts/python.exe")
            if os.name == "nt"
            else Path("apps/api/.venv/bin/python")
        )
        observed_contexts = []
        preflights = []
        base_report = self.fixture.report(
            InstallationReadiness.UNVERIFIED,
            (
                "ollama.models_available",
                "ollama.chat_model",
                "ollama.embedding_model",
                "ollama.embedding_dimension",
            ),
        )

        def readiness(current):
            observed_contexts.append(current)
            report = replace(base_report, execution_context=current)
            preflights.append(
                evaluate_runtime_preflight(
                    current,
                    report,
                    environ=self.fixture.environment,
                    platform_probe=lambda: ("Darwin", "arm64"),
                    executable_probe=lambda *_args: ExecutableState.VERIFIED,
                    port_probe=lambda _endpoint: PortState.AVAILABLE,
                )
            )
            return report

        with (
            patch(
                "setup_cli.launcher_orchestrator.discover_repository_pnpm",
                return_value=None,
            ),
            patch(
                "setup_cli.launcher_orchestrator._python_tool_check",
                return_value=SimpleNamespace(status=Status.PASS),
            ),
            patch(
                "setup_cli.launcher_orchestrator.shutil.which",
                side_effect=lambda name, path=None: str(discovered[name]),
            ),
        ):
            orchestrator = LauncherOrchestrator(
                context=original,
                wizard_runner=lambda *_args: self.fail("Wizard is not required"),
                readiness_evaluator=readiness,
                adapter_factory=lambda: self.adapter,
                controller_factory=self.controller_factory,
                platform_probe=lambda: ("Darwin", "arm64"),
            )
            run = orchestrator.start(
                language="en",
                approve_setup=lambda _report: self.fail(
                    "deferred readiness is not Setup"
                ),
                cancellation=CancellationToken(),
            )

        self.assertEqual(len(observed_contexts), 1)
        selected = observed_contexts[0]
        self.assertIs(self.controller_calls[0][0], selected)
        self.assertEqual(
            selected.api_python_path,
            self.context.repo_root / api_python_relative,
        )
        self.assertIs(preflights[0].execution_context, selected)
        self.assertNotIn(
            "preflight.api_python_mismatch",
            {item.code for item in preflights[0].blockers},
        )
        if preflights[0].service_plan is not None:
            self.assertIs(preflights[0].service_plan.execution_context, selected)
        self.assertIsNone(original.api_python_path)
        self.assertEqual(run.result.error_code, "runtime.preflight_blocked")

    def test_unverified_is_delegated_to_session_preflight_not_setup(self):
        report = self.fixture.report(
            InstallationReadiness.UNVERIFIED,
            (
                "ollama.models_available",
                "ollama.chat_model",
                "ollama.embedding_model",
                "ollama.embedding_dimension",
            ),
        )
        run = self.make_orchestrator(report).start(
            language="en",
            approve_setup=lambda _report: self.fail("UNVERIFIED must not prompt Setup"),
            cancellation=CancellationToken(),
        )
        self.assertEqual(len(self.controller_calls), 1)
        self.assertEqual(run.readiness.readiness, InstallationReadiness.UNVERIFIED)
        self.assertEqual(run.result.error_code, "runtime.preflight_blocked")

    def test_not_ready_decline_and_diagnostic_error_never_create_controller(self):
        not_ready = self.make_orchestrator(
            self.fixture.report(InstallationReadiness.NOT_READY)
        ).start(
            language="en",
            approve_setup=lambda _report: False,
            cancellation=CancellationToken(),
        )
        self.assertEqual(
            not_ready.result.session_status, RuntimeSessionStatus.INCOMPLETE
        )
        self.assertEqual(not_ready.result.exit_code.value, 2)
        self.assertEqual(self.controller_calls, [])

    def test_unsupported_platform_fails_before_readiness_or_adapter(self):
        orchestrator = LauncherOrchestrator(
            context=self.context,
            wizard_runner=lambda *_args: self.fail(
                "unsupported platform cannot enter Setup"
            ),
            readiness_evaluator=lambda _context: self.fail(
                "unsupported platform stops first"
            ),
            adapter_factory=lambda: self.fail(
                "unsupported platform cannot create adapter"
            ),
            platform_probe=lambda: ("Darwin", "x86_64"),
        )
        run = orchestrator.start(
            language="en",
            approve_setup=lambda _report: self.fail(
                "unsupported platform cannot prompt"
            ),
            cancellation=CancellationToken(),
        )
        self.assertEqual(run.result.error_code, "launcher.platform_unsupported")
        self.assertEqual(run.result.exit_code.value, 2)

        error = self.make_orchestrator(
            self.fixture.report(InstallationReadiness.ERROR)
        ).start(
            language="en",
            approve_setup=lambda _report: self.fail("ERROR cannot auto-repair"),
            cancellation=CancellationToken(),
        )
        self.assertEqual(error.result.session_status, RuntimeSessionStatus.FAILED)
        self.assertEqual(self.controller_calls, [])

    def test_authorized_setup_uses_effective_context_for_new_controller(self):
        initial = self.fixture.report(InstallationReadiness.NOT_READY)
        effective_context = replace(self.context)
        fresh = replace(
            self.fixture.report(InstallationReadiness.READY),
            execution_context=effective_context,
        )
        expected_result = RuntimeResult(
            InstallationReadiness.READY,
            RuntimeSessionStatus.INCOMPLETE,
            error_code="runtime.preflight_blocked",
            expected_required_services=(
                ServiceId.OLLAMA,
                ServiceId.BACKEND_API,
                ServiceId.DASHBOARD,
            ),
        )
        setup_result = SetupIntegrationResult(
            SetupIntegrationStatus.WIZARD_SUCCESS_READY,
            fresh,
            WizardOutcome(
                WizardExitCode.SUCCESS,
                effective_context=effective_context,
            ),
        )

        def controller_factory(context, adapter):
            self.controller_calls.append((context, adapter))
            return _ControllerStub(context, adapter, expected_result)

        orchestrator = LauncherOrchestrator(
            context=self.context,
            wizard_runner=lambda *_args: self.fail(
                "patched setup bridge handles this case"
            ),
            readiness_evaluator=lambda _context: initial,
            adapter_factory=lambda: self.adapter,
            controller_factory=controller_factory,
            platform_probe=lambda: ("Darwin", "arm64"),
        )
        with patch(
            "setup_cli.launcher_orchestrator.enter_setup_wizard",
            return_value=setup_result,
        ) as enter_setup:
            run = orchestrator.start(
                language="zh-TW",
                approve_setup=lambda _report: True,
                cancellation=CancellationToken(),
            )
        self.assertEqual(enter_setup.call_args.args[1], SetupAuthorization.AUTHORIZED)
        self.assertIs(self.controller_calls[0][0], effective_context)
        self.assertEqual(run.result, expected_result)
        self.assertIs(run.setup, setup_result)

    def test_real_setup_bridge_revalidates_and_uses_effective_context(self):
        initial = self.fixture.report(InstallationReadiness.NOT_READY)
        effective_context = replace(self.context)
        fresh = replace(
            self.fixture.report(InstallationReadiness.READY),
            execution_context=effective_context,
        )
        captured = []
        orchestrator = LauncherOrchestrator(
            context=self.context,
            wizard_runner=lambda context, *_args: (
                captured.append(context)
                or WizardOutcome(
                    WizardExitCode.SUCCESS, effective_context=effective_context
                )
            ),
            readiness_evaluator=lambda _context: initial,
            setup_revalidator=lambda context: fresh,
            adapter_factory=lambda: self.adapter,
            controller_factory=self.controller_factory,
            platform_probe=lambda: ("Darwin", "arm64"),
        )
        run = orchestrator.start(
            language="en",
            approve_setup=lambda _report: True,
            cancellation=CancellationToken(),
        )
        self.assertEqual(captured, [self.context], run.setup.status)
        self.assertIs(self.controller_calls[0][0], effective_context)
        self.assertIs(run.readiness, fresh)
        self.assertEqual(run.setup.status, SetupIntegrationStatus.WIZARD_SUCCESS_READY)
        self.assertEqual(run.result.error_code, "runtime.preflight_blocked")

    def test_cancelled_wizard_with_unconfirmed_temporary_service_blocks_runtime(self):
        initial = self.fixture.report(InstallationReadiness.NOT_READY)
        action = SimpleNamespace(
            action_type=ActionType.START_TEMPORARY_SERVICE,
            action_id="temporary-ollama-start",
        )
        incomplete_cleanup = SimpleNamespace(
            known_limitations=("executor.cleanup.resource_still_owned",),
            plan=SimpleNamespace(actions=(action,)),
            action_results=(
                SimpleNamespace(
                    action_id=action.action_id,
                    owned_service_started=True,
                ),
            ),
        )
        orchestrator = LauncherOrchestrator(
            context=self.context,
            wizard_runner=lambda *_args: WizardOutcome(
                WizardExitCode.CANCELLED,
                installation_result=incomplete_cleanup,
            ),
            readiness_evaluator=lambda _context: initial,
            adapter_factory=lambda: self.fail("unfinished Setup cannot start Runtime"),
            platform_probe=lambda: ("Darwin", "arm64"),
        )
        run = orchestrator.start(
            language="en",
            approve_setup=lambda _report: True,
            cancellation=CancellationToken(),
        )
        self.assertEqual(run.result.error_code, "runtime.setup_cleanup_unconfirmed")
        self.assertEqual(run.result.session_status, RuntimeSessionStatus.FAILED)
        self.assertIsNone(run.controller)

    def test_wizard_cleanup_policy_blocks_success_with_any_unconfirmed_evidence(self):
        initial = self.fixture.report(InstallationReadiness.NOT_READY)
        effective_context = replace(self.context)
        fresh = replace(
            self.fixture.report(InstallationReadiness.READY),
            execution_context=effective_context,
        )
        cases = (
            ("executor.cleanup.incomplete", ()),
            ("executor.cleanup.resource_still_owned", ()),
            (
                None,
                (SimpleNamespace(error_code="installer.process_cleanup_failed"),),
            ),
            (
                None,
                (SimpleNamespace(error_code="installer.ollama_stream_cleanup_failed"),),
            ),
            (
                None,
                (SimpleNamespace(error_code="installer.ollama_cleanup_failed"),),
            ),
        )
        for limitation, action_results in cases:
            with self.subTest(limitation=limitation, actions=action_results):
                installation_result = SimpleNamespace(
                    known_limitations=() if limitation is None else (limitation,),
                    action_results=action_results,
                    plan=SimpleNamespace(actions=()),
                )
                orchestrator = LauncherOrchestrator(
                    context=self.context,
                    wizard_runner=lambda *_args, result=installation_result: (
                        WizardOutcome(
                            WizardExitCode.SUCCESS,
                            effective_context=effective_context,
                            installation_result=result,
                        )
                    ),
                    readiness_evaluator=lambda _context, report=initial: report,
                    setup_revalidator=lambda _context, report=fresh: report,
                    adapter_factory=lambda: self.fail(
                        "unconfirmed Wizard cleanup must block Runtime"
                    ),
                    platform_probe=lambda: ("Darwin", "arm64"),
                )
                run = orchestrator.start(
                    language="en",
                    approve_setup=lambda _report: True,
                    cancellation=CancellationToken(),
                )
                self.assertEqual(
                    run.result.error_code, "runtime.setup_cleanup_unconfirmed"
                )
                self.assertIsNone(run.controller)

        start_action = SimpleNamespace(
            action_type=ActionType.START_TEMPORARY_SERVICE,
            action_id="ollama-start",
        )
        stop_action = SimpleNamespace(
            action_type=ActionType.STOP_TEMPORARY_SERVICE,
            action_id="ollama-stop",
            condition_action_id="ollama-start",
        )
        unclosed_temporary_service = SimpleNamespace(
            known_limitations=(),
            action_results=(
                SimpleNamespace(
                    action_id="ollama-start",
                    owned_service_started=True,
                    error_code=None,
                ),
            ),
            plan=SimpleNamespace(actions=(start_action, stop_action)),
        )
        orchestrator = LauncherOrchestrator(
            context=self.context,
            wizard_runner=lambda *_args: WizardOutcome(
                WizardExitCode.SUCCESS,
                effective_context=effective_context,
                installation_result=unclosed_temporary_service,
            ),
            readiness_evaluator=lambda _context: initial,
            setup_revalidator=lambda _context: fresh,
            adapter_factory=lambda: self.fail(
                "unclosed temporary service must block Runtime"
            ),
            platform_probe=lambda: ("Darwin", "arm64"),
        )
        run = orchestrator.start(
            language="en",
            approve_setup=lambda _report: True,
            cancellation=CancellationToken(),
        )
        self.assertEqual(run.result.error_code, "runtime.setup_cleanup_unconfirmed")
        self.assertIsNone(run.controller)

    def test_setup_cleanup_failure_message_is_bilingual_and_safe(self):
        for language, expected in (
            ("en", "cleanup"),
            ("zh-TW", "清理"),
        ):
            with self.subTest(language=language):
                output = io.StringIO()
                terminal = LauncherTerminal(
                    language=language, console=Console(file=output)
                )
                terminal.show_failure("runtime.setup_cleanup_unconfirmed")
                self.assertIn(expected, output.getvalue().casefold())
                self.assertNotIn("runtime.setup_cleanup_unconfirmed", output.getvalue())


class LauncherProductionIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.fixture = _Fixture()
        self.addCleanup(self.fixture.cleanup)

    def test_orchestrator_runs_real_session_coordinator_revalidator_and_adapter(self):
        fixture = self.fixture
        context_paths = {
            name: value.resolve(strict=True)
            for name in (
                "node_path",
                "pnpm_path",
                "uv_path",
                "api_base_python_path",
                "api_python_path",
                "ollama_path",
                "api_venv_path",
            )
            if (value := getattr(fixture.context, name)) is not None
        }
        fixture.context = replace(
            fixture.context,
            repo_root=fixture.root.resolve(strict=True),
            **context_paths,
        )
        processes = []

        def process_factory(command, **kwargs):
            process = _FakePopen(command, kwargs)
            processes.append(process)
            return process

        def signal_sender(group, _signal):
            next(
                process for process in processes if process.pid == group
            ).returncode = 0

        adapter = MacOSRuntimeAdapter(
            process_factory=process_factory,
            identity_probe=lambda process, group: (process.pid, group, group),
            platform_probe=lambda: ("Darwin", "arm64"),
            signal_sender=signal_sender,
            process_group_probe=lambda _group: False,
            termination_signals=(15, 9),
        )
        public_session = "launcher-test-production"
        process_session = f"{public_session}-g1"

        def port_probe(endpoint):
            if endpoint.endswith(":11434"):
                return PortState.OCCUPIED
            service_id = (
                ServiceId.BACKEND_API
                if endpoint.endswith(":8000")
                else ServiceId.DASHBOARD
            )
            return (
                PortState.OCCUPIED
                if any(
                    handle.service_id == service_id
                    for handle in adapter.registry.handles(process_session)
                )
                else PortState.AVAILABLE
            )

        options = {
            "environ": fixture.environment,
            "platform_probe": lambda: ("Darwin", "arm64"),
            "executable_probe": lambda *_args: ExecutableState.VERIFIED,
            "port_probe": port_probe,
        }

        def controller_factory(context, actual_adapter):
            from setup_cli.runtime.services import RuntimeServiceCoordinator
            from setup_cli.runtime.session import RuntimeSessionController

            return RuntimeSessionController(
                execution_context=context,
                adapter=actual_adapter,
                readiness_evaluator=lambda _context: fixture.report(),
                preflight_options=options,
                coordinator_factory=lambda runtime_adapter: RuntimeServiceCoordinator(
                    adapter=runtime_adapter,
                    readiness_evaluator=lambda _context: fixture.report(),
                    ollama_client=_FakeOllama(),
                    listener_inspector=_FakeListener(),
                    health_probe=lambda *_args: True,
                    preflight_options=options,
                    startup_timeout=90,
                    poll_interval=0.01,
                ),
            )

        orchestrator = LauncherOrchestrator(
            context=fixture.context,
            wizard_runner=lambda *_args: self.fail(
                "ready installation must skip Setup"
            ),
            readiness_evaluator=lambda _context: fixture.report(),
            adapter_factory=lambda: adapter,
            controller_factory=controller_factory,
            preflight_options=options,
            platform_probe=lambda: ("Darwin", "arm64"),
        )
        run = orchestrator.start(
            language="en",
            approve_setup=lambda _report: False,
            cancellation=CancellationToken(),
            session_id=public_session,
        )
        self.assertTrue(
            run.result.runtime_ready,
            f"{run.result.error_code}; services={run.result.services}; "
            f"integration={run.controller.snapshot.integration if run.controller else None}",
        )
        self.assertEqual(run.result.session_status, RuntimeSessionStatus.ACTIVE)
        self.assertEqual(len(processes), 2)
        self.assertEqual(processes[0].command[2], "uvicorn")
        self.assertEqual(processes[1].command[6], "dev")
        self.assertEqual(
            tuple(item.service_id for item in run.result.services),
            (ServiceId.OLLAMA, ServiceId.BACKEND_API, ServiceId.DASHBOARD),
        )
        from setup_cli.ui.launcher_terminal import LauncherTerminal

        english_output = io.StringIO()
        LauncherTerminal(
            language="en", console=Console(file=english_output)
        ).render_result(
            run.result,
            context=fixture.context,
            endpoints=("http://127.0.0.1:8000", "http://127.0.0.1:3000"),
        )
        self.assertIn("Runtime Ready", english_output.getvalue())
        self.assertIn("Backend API", english_output.getvalue())
        self.assertIn("http://127.0.0.1:3000", english_output.getvalue())
        self.assertNotIn(
            "runtime-service-test-secret-marker", english_output.getvalue()
        )
        chinese_output = io.StringIO()
        LauncherTerminal(
            language="zh-TW", console=Console(file=chinese_output)
        ).render_result(
            run.result,
            context=fixture.context,
            endpoints=("http://127.0.0.1:8000", "http://127.0.0.1:3000"),
        )
        self.assertIn("Runtime 已就緒", chinese_output.getvalue())
        self.assertIn("後端 API", chinese_output.getvalue())
        foreground_events = iter((InputPollResult(InputPollStatus.LINE, line="4"),))
        foreground_orchestrator = Mock()
        foreground_orchestrator.start.return_value = run
        foreground_code = _run_interactive(
            fixture.context,
            language="en",
            no_browser=True,
            verbose=False,
            cancellation=CancellationToken(),
            orchestrator_factory=lambda **_kwargs: foreground_orchestrator,
            input_poller=lambda _timeout: next(foreground_events),
            console=Console(file=io.StringIO()),
        )
        self.assertEqual(foreground_code, int(RuntimeExitCode.COMPLETED))
        stopped = run.controller.snapshot.result
        self.assertEqual(stopped.session_status, RuntimeSessionStatus.COMPLETED)
        self.assertFalse(stopped.runtime_ready)
        self.assertEqual(adapter.registry.handles(process_session), ())
        self.assertEqual(len(processes), 2)

    def test_wizard_success_with_ollama_only_unverified_continues_real_deferred_session(
        self,
    ):
        fixture = self.fixture
        context_paths = {
            name: value.resolve(strict=True)
            for name in (
                "node_path",
                "pnpm_path",
                "uv_path",
                "api_base_python_path",
                "api_python_path",
                "ollama_path",
                "api_venv_path",
            )
            if (value := getattr(fixture.context, name)) is not None
        }
        fixture.context = replace(
            fixture.context,
            repo_root=fixture.root.resolve(strict=True),
            **context_paths,
        )
        context = fixture.context
        initial = fixture.report(InstallationReadiness.NOT_READY)
        deferred = fixture.report(
            InstallationReadiness.UNVERIFIED,
            (
                "ollama.models_available",
                "ollama.chat_model",
                "ollama.embedding_model",
                "ollama.embedding_dimension",
            ),
        )
        processes = []
        readiness_calls = 0
        public_session = "wizard-deferred-runtime"
        process_session = f"{public_session}-g1"

        def process_factory(command, **kwargs):
            process = _FakePopen(command, kwargs)
            processes.append(process)
            return process

        def signal_sender(group, _signal):
            next(
                process for process in processes if process.pid == group
            ).returncode = 0

        adapter = MacOSRuntimeAdapter(
            process_factory=process_factory,
            identity_probe=lambda process, group: (process.pid, group, group),
            platform_probe=lambda: ("Darwin", "arm64"),
            signal_sender=signal_sender,
            process_group_probe=lambda _group: False,
            termination_signals=(15, 9),
        )

        def port_probe(endpoint):
            if endpoint.endswith(":11434"):
                service_id = ServiceId.OLLAMA
            elif endpoint.endswith(":8000"):
                service_id = ServiceId.BACKEND_API
            else:
                service_id = ServiceId.DASHBOARD
            return (
                PortState.OCCUPIED
                if any(
                    handle.service_id == service_id
                    for handle in adapter.registry.handles(process_session)
                )
                else PortState.AVAILABLE
            )

        options = {
            "environ": fixture.environment,
            "platform_probe": lambda: ("Darwin", "arm64"),
            "executable_probe": lambda *_args: ExecutableState.VERIFIED,
            "port_probe": port_probe,
        }

        def session_readiness(_context):
            nonlocal readiness_calls
            readiness_calls += 1
            return deferred if readiness_calls <= 2 else fixture.report()

        def controller_factory(effective_context, actual_adapter):
            from setup_cli.runtime.services import RuntimeServiceCoordinator

            return RuntimeSessionController(
                execution_context=effective_context,
                adapter=actual_adapter,
                readiness_evaluator=session_readiness,
                preflight_options=options,
                coordinator_factory=lambda runtime_adapter: RuntimeServiceCoordinator(
                    adapter=runtime_adapter,
                    readiness_evaluator=session_readiness,
                    ollama_client=_FakeOllama(),
                    listener_inspector=_FakeListener(),
                    health_probe=lambda *_args: True,
                    preflight_options=options,
                    startup_timeout=90,
                    poll_interval=0.01,
                ),
            )

        orchestrator = LauncherOrchestrator(
            context=context,
            wizard_runner=lambda effective, *_args: WizardOutcome(
                WizardExitCode.SUCCESS, effective_context=effective
            ),
            readiness_evaluator=lambda _context: initial,
            setup_revalidator=lambda _context: deferred,
            adapter_factory=lambda: adapter,
            controller_factory=controller_factory,
            preflight_options=options,
            platform_probe=lambda: ("Darwin", "arm64"),
        )
        run = orchestrator.start(
            language="en",
            approve_setup=lambda _report: True,
            cancellation=CancellationToken(),
            session_id=public_session,
        )

        self.assertEqual(
            run.setup.status, SetupIntegrationStatus.WIZARD_SUCCESS_UNVERIFIED
        )
        self.assertIs(run.readiness.execution_context, context)
        self.assertTrue(run.result.runtime_ready, repr(run.result))
        self.assertEqual(
            tuple(item.service_id for item in run.result.services),
            (ServiceId.OLLAMA, ServiceId.BACKEND_API, ServiceId.DASHBOARD),
        )
        self.assertEqual(len(processes), 3)

    def test_post_wizard_non_ollama_unverified_never_spawns(self):
        fixture = self.fixture
        context_paths = {
            name: value.resolve(strict=True)
            for name in (
                "node_path",
                "pnpm_path",
                "uv_path",
                "api_base_python_path",
                "api_python_path",
                "ollama_path",
                "api_venv_path",
            )
            if (value := getattr(fixture.context, name)) is not None
        }
        fixture.context = replace(
            fixture.context,
            repo_root=fixture.root.resolve(strict=True),
            **context_paths,
        )
        initial = fixture.report(InstallationReadiness.NOT_READY)
        deferred = fixture.report(
            InstallationReadiness.UNVERIFIED,
            ("tool.node", "ollama.models_available"),
        )
        started = []
        adapter = MacOSRuntimeAdapter(
            process_factory=lambda *args, **kwargs: started.append((args, kwargs)),
            platform_probe=lambda: ("Darwin", "arm64"),
        )
        options = {
            "environ": fixture.environment,
            "platform_probe": lambda: ("Darwin", "arm64"),
            "executable_probe": lambda *_args: ExecutableState.VERIFIED,
            "port_probe": lambda _endpoint: PortState.AVAILABLE,
        }
        orchestrator = LauncherOrchestrator(
            context=fixture.context,
            wizard_runner=lambda effective, *_args: WizardOutcome(
                WizardExitCode.SUCCESS, effective_context=effective
            ),
            readiness_evaluator=lambda _context: initial,
            setup_revalidator=lambda _context: deferred,
            adapter_factory=lambda: adapter,
            controller_factory=lambda context, runtime_adapter: (
                RuntimeSessionController(
                    execution_context=context,
                    adapter=runtime_adapter,
                    readiness_evaluator=lambda _context: deferred,
                    preflight_options=options,
                )
            ),
            preflight_options=options,
            platform_probe=lambda: ("Darwin", "arm64"),
        )
        run = orchestrator.start(
            language="en",
            approve_setup=lambda _report: True,
            cancellation=CancellationToken(),
            session_id="wizard-invalid-deferred",
        )
        self.assertEqual(
            run.setup.status, SetupIntegrationStatus.WIZARD_SUCCESS_UNVERIFIED
        )
        self.assertFalse(run.result.runtime_ready)
        self.assertEqual(run.result.session_status, RuntimeSessionStatus.INCOMPLETE)
        self.assertEqual(started, [])

    def test_post_wizard_not_ready_and_error_block_before_controller_creation(self):
        for state in (InstallationReadiness.NOT_READY, InstallationReadiness.ERROR):
            with self.subTest(state=state):
                fixture = self.fixture
                context_paths = {
                    name: value.resolve(strict=True)
                    for name in (
                        "node_path",
                        "pnpm_path",
                        "uv_path",
                        "api_base_python_path",
                        "api_python_path",
                        "ollama_path",
                        "api_venv_path",
                    )
                    if (value := getattr(fixture.context, name)) is not None
                }
                fixture.context = replace(
                    fixture.context,
                    repo_root=fixture.root.resolve(strict=True),
                    **context_paths,
                )
                initial = fixture.report(InstallationReadiness.NOT_READY)
                fresh = fixture.report(state)
                controller_calls = []
                orchestrator = LauncherOrchestrator(
                    context=fixture.context,
                    wizard_runner=lambda context, *_args: WizardOutcome(
                        WizardExitCode.SUCCESS, effective_context=context
                    ),
                    readiness_evaluator=lambda _context, report=initial: report,
                    setup_revalidator=lambda _context, report=fresh: report,
                    adapter_factory=lambda: self.fail(
                        "non-ready post-Wizard evidence must block Runtime"
                    ),
                    controller_factory=lambda *args, calls=controller_calls: (
                        calls.append(args)
                    ),
                    platform_probe=lambda: ("Darwin", "arm64"),
                )
                run = orchestrator.start(
                    language="en",
                    approve_setup=lambda _report: True,
                    cancellation=CancellationToken(),
                )
                expected = (
                    SetupIntegrationStatus.WIZARD_SUCCESS_NOT_READY
                    if state == InstallationReadiness.NOT_READY
                    else SetupIntegrationStatus.WIZARD_SUCCESS_ERROR
                )
                self.assertEqual(run.setup.status, expected)
                self.assertEqual(controller_calls, [])
                self.assertFalse(run.result.runtime_ready)

    def test_post_wizard_foreign_effective_context_blocks_runtime(self):
        fixture = self.fixture
        context_paths = {
            name: value.resolve(strict=True)
            for name in (
                "node_path",
                "pnpm_path",
                "uv_path",
                "api_base_python_path",
                "api_python_path",
                "ollama_path",
                "api_venv_path",
            )
            if (value := getattr(fixture.context, name)) is not None
        }
        fixture.context = replace(
            fixture.context,
            repo_root=fixture.root.resolve(strict=True),
            **context_paths,
        )
        initial = fixture.report(InstallationReadiness.NOT_READY)
        foreign_context = ExecutionContext(fixture.root.parent / "other-repository")
        controller_calls = []
        orchestrator = LauncherOrchestrator(
            context=fixture.context,
            wizard_runner=lambda *_args: WizardOutcome(
                WizardExitCode.SUCCESS, effective_context=foreign_context
            ),
            readiness_evaluator=lambda _context: initial,
            adapter_factory=lambda: self.fail(
                "foreign Wizard context must block Runtime"
            ),
            controller_factory=lambda *_args: controller_calls.append(True),
            context_preparer=lambda context: context,
            platform_probe=lambda: ("Darwin", "arm64"),
        )
        run = orchestrator.start(
            language="en",
            approve_setup=lambda _report: True,
            cancellation=CancellationToken(),
        )
        self.assertIsNotNone(run.setup, repr(run.result))
        self.assertEqual(run.setup.status, SetupIntegrationStatus.CONTEXT_INVALID)
        self.assertEqual(controller_calls, [])
        self.assertFalse(run.result.runtime_ready)

    def test_deferred_signal_at_spawn_boundary_cleans_owned_and_preserves_external(
        self,
    ):
        fixture = self.fixture
        context_paths = {
            name: value.resolve(strict=True)
            for name in (
                "node_path",
                "pnpm_path",
                "uv_path",
                "api_base_python_path",
                "api_python_path",
                "ollama_path",
                "api_venv_path",
            )
            if (value := getattr(fixture.context, name)) is not None
        }
        fixture.context = replace(
            fixture.context,
            repo_root=fixture.root.resolve(strict=True),
            **context_paths,
        )
        token = CancellationToken()
        processes = []
        signals_sent = []
        handler_was_deferred = []
        controllers = []

        def process_factory(command, **kwargs):
            process = _FakePopen(command, kwargs)
            processes.append(process)
            if "uvicorn" in command:
                signal.getsignal(signal.SIGTERM)(signal.SIGTERM, None)
                handler_was_deferred.append(not signals_sent)
            return process

        def signal_sender(group, signum):
            signals_sent.append((group, signum))
            signal.getsignal(signal.SIGTERM)(signal.SIGTERM, None)
            next(
                process for process in processes if process.pid == group
            ).returncode = 0

        adapter = MacOSRuntimeAdapter(
            process_factory=process_factory,
            identity_probe=lambda process, group: (process.pid, group, group),
            platform_probe=lambda: ("Darwin", "arm64"),
            signal_sender=signal_sender,
            process_group_probe=lambda _group: False,
            termination_signals=(15, 9),
        )
        public_session = "launcher-signal-boundary"
        process_session = f"{public_session}-g1"

        def port_probe(endpoint):
            if endpoint.endswith(":11434"):
                return PortState.OCCUPIED  # verified external Ollama candidate
            service_id = (
                ServiceId.BACKEND_API
                if endpoint.endswith(":8000")
                else ServiceId.DASHBOARD
            )
            return (
                PortState.OCCUPIED
                if any(
                    handle.service_id == service_id
                    for handle in adapter.registry.handles(process_session)
                )
                else PortState.AVAILABLE
            )

        options = {
            "environ": fixture.environment,
            "platform_probe": lambda: ("Darwin", "arm64"),
            "executable_probe": lambda *_args: ExecutableState.VERIFIED,
            "port_probe": port_probe,
        }

        def controller_factory(context, actual_adapter):
            from setup_cli.runtime.services import RuntimeServiceCoordinator

            controller = RuntimeSessionController(
                execution_context=context,
                adapter=actual_adapter,
                readiness_evaluator=lambda _context: fixture.report(),
                preflight_options=options,
                coordinator_factory=lambda runtime_adapter: RuntimeServiceCoordinator(
                    adapter=runtime_adapter,
                    readiness_evaluator=lambda _context: fixture.report(),
                    ollama_client=_FakeOllama(),
                    listener_inspector=_FakeListener(),
                    health_probe=lambda *_args: True,
                    preflight_options=options,
                    startup_timeout=90,
                    poll_interval=0.01,
                ),
            )
            controllers.append(controller)
            return controller

        orchestrator = LauncherOrchestrator(
            context=fixture.context,
            wizard_runner=lambda *_args: self.fail("Setup is not required"),
            readiness_evaluator=lambda _context: fixture.report(),
            adapter_factory=lambda: adapter,
            controller_factory=controller_factory,
            preflight_options=options,
            platform_probe=lambda: ("Darwin", "arm64"),
        )
        prior_handlers = {
            signum: signal.getsignal(signum)
            for signum in (signal.SIGINT, signal.SIGTERM)
        }
        with _foreground_signals(token):
            code = _run_interactive(
                fixture.context,
                language="en",
                no_browser=True,
                verbose=False,
                cancellation=token,
                orchestrator_factory=lambda **_kwargs: orchestrator,
                console=Console(file=io.StringIO()),
                input_poller=lambda _timeout: self.fail(
                    "cancelled startup must not enter the menu"
                ),
            )
        self.assertEqual(code, int(RuntimeExitCode.CANCELLED))
        self.assertTrue(handler_was_deferred)
        self.assertTrue(handler_was_deferred[0])
        self.assertTrue(token.is_cancelled)
        self.assertEqual(len(processes), 1)
        self.assertIn("uvicorn", processes[0].command)
        self.assertTrue(signals_sent)
        self.assertEqual(adapter.registry.handles(process_session), ())
        self.assertEqual(len(controllers), 1)
        external_ollama = next(
            item
            for item in controllers[0].snapshot.result.services
            if item.service_id == ServiceId.OLLAMA
        )
        self.assertEqual(external_ollama.ownership.value, "external")
        self.assertNotEqual(external_ollama.state.value, "stopped")
        self.assertEqual(
            {signum: signal.getsignal(signum) for signum in prior_handlers},
            prior_handlers,
        )

    def test_injected_input_poller_handles_buffered_lines_crlf_and_split_utf8(self):
        events = iter(
            (
                InputPollResult(InputPollStatus.DATA, data=b"2\r\n\xe4"),
                InputPollResult(InputPollStatus.DATA, data=b"\xb8\xad\n3\n"),
                InputPollResult(InputPollStatus.EOF),
            )
        )
        terminal = LauncherTerminal(
            language="en",
            console=Console(file=io.StringIO()),
            input_poller=lambda _timeout: next(events),
        )
        self.assertEqual(
            terminal.poll_action(0.1), InputPollResult(InputPollStatus.LINE, line="2")
        )
        self.assertEqual(
            terminal.poll_action(0.1), InputPollResult(InputPollStatus.LINE, line="中")
        )
        self.assertEqual(
            terminal.poll_action(0.1), InputPollResult(InputPollStatus.LINE, line="3")
        )
        self.assertEqual(
            terminal.poll_action(0.1), InputPollResult(InputPollStatus.EOF)
        )

    def test_menu_unavailable_and_structured_failure_are_localized(self):
        for language, expected_unavailable, expected_failure in (
            ("en", "unavailable", "occupied"),
            ("zh-TW", "目前無法使用", "必要的本機 Endpoint"),
        ):
            with self.subTest(language=language):
                output = io.StringIO()
                terminal = LauncherTerminal(
                    language=language, console=Console(file=output)
                )
                terminal.show_menu(ready=False)
                result = RuntimeResult(
                    InstallationReadiness.READY,
                    RuntimeSessionStatus.FAILED,
                    error_code="runtime.endpoint_conflict",
                    expected_required_services=(
                        ServiceId.OLLAMA,
                        ServiceId.BACKEND_API,
                        ServiceId.DASHBOARD,
                    ),
                )
                terminal.render_result(result, context=self.fixture.context)
                self.assertIn(expected_unavailable, output.getvalue())
                self.assertIn(expected_failure, output.getvalue())

    @unittest.skipUnless(
        os.name == "posix", "select() on ordinary file descriptors is POSIX-only"
    )
    def test_real_posix_file_descriptor_input_polling(self):
        with tempfile.TemporaryFile(mode="w+") as input_stream:
            input_stream.write("2\n")
            input_stream.seek(0)
            terminal = LauncherTerminal(
                language="en",
                console=Console(file=io.StringIO()),
                input_stream=input_stream,
            )
            self.assertEqual(
                terminal.poll_action(0.1),
                InputPollResult(InputPollStatus.LINE, line="2"),
            )
            self.assertEqual(
                terminal.poll_action(0.1), InputPollResult(InputPollStatus.EOF)
            )

    def test_blank_menu_line_is_not_eof_and_wizard_defaults_are_preserved(self):
        from setup_cli.ui.launcher_terminal import CancellableWizardInteraction

        values = iter(
            (
                InputPollResult(InputPollStatus.LINE, line=""),
                InputPollResult(InputPollStatus.LINE, line=""),
                InputPollResult(InputPollStatus.LINE, line=""),
            )
        )
        terminal = LauncherTerminal(
            language="en",
            console=Console(file=io.StringIO()),
            input_poller=lambda _timeout: next(values),
        )
        self.assertEqual(
            terminal.poll_action(0.1), InputPollResult(InputPollStatus.LINE, line="")
        )
        self.assertTrue(terminal._yes_no(default=True))
        self.assertFalse(terminal._yes_no(default=False))

        wizard_terminal = LauncherTerminal(
            language="en",
            console=Console(file=io.StringIO()),
            input_poller=lambda _timeout: InputPollResult(
                InputPollStatus.LINE, line=""
            ),
        )
        interaction = CancellableWizardInteraction(wizard_terminal)
        self.assertEqual(interaction._input("choice"), "")

        default_terminal = LauncherTerminal(
            language="en",
            console=Console(file=io.StringIO()),
            input_poller=lambda _timeout: InputPollResult(
                InputPollStatus.LINE, line=""
            ),
        )
        self.assertEqual(
            CancellableWizardInteraction(default_terminal).choose_mode("en"),
            SetupMode.QUICK,
        )

    def test_input_eof_cancellation_and_error_are_distinct(self):
        with self.assertRaises(ValueError):
            InputPollResult(InputPollStatus.DATA, data=b"")
        for event in (
            InputPollResult(InputPollStatus.EOF),
            InputPollResult(InputPollStatus.ERROR),
        ):
            terminal = LauncherTerminal(
                language="en",
                console=Console(file=io.StringIO()),
                input_poller=lambda _timeout, event=event: event,
            )
            result = terminal.poll_action(0.1)
            self.assertEqual(result.status, event.status)

        terminal = LauncherTerminal(
            language="en",
            console=Console(file=io.StringIO()),
            cancelled=lambda: True,
            input_poller=lambda _timeout: self.fail("cancelled input must not poll"),
        )
        self.assertEqual(
            terminal.poll_action(0.1), InputPollResult(InputPollStatus.CANCELLED)
        )

    def test_partial_input_at_eof_cannot_authorize_any_prompt(self):
        from setup_cli.ui.launcher_terminal import CancellableWizardInteraction
        from setup_cli.wizard_orchestrator import WizardCancelled

        def terminal_for(chunks):
            events = iter(chunks)
            return LauncherTerminal(
                language="en",
                console=Console(file=io.StringIO()),
                input_poller=lambda _timeout: next(events),
            )

        partial = (
            InputPollResult(InputPollStatus.DATA, data=b"y"),
            InputPollResult(InputPollStatus.EOF),
        )
        setup_terminal = terminal_for(partial)
        self.assertFalse(setup_terminal.confirm_setup(None))

        restart_terminal = terminal_for(partial)
        self.assertFalse(restart_terminal.confirm_restart())

        wizard_terminal = terminal_for(partial)
        wizard = CancellableWizardInteraction(wizard_terminal)
        with self.assertRaises(WizardCancelled):
            wizard._confirm("Authorize installation action?")

        complete_terminal = terminal_for(
            (
                InputPollResult(InputPollStatus.DATA, data=b"y\n"),
                InputPollResult(InputPollStatus.EOF),
            )
        )
        self.assertTrue(complete_terminal.confirm_setup(None))

        blank_terminal = terminal_for(
            (
                InputPollResult(InputPollStatus.DATA, data=b"\n"),
                InputPollResult(InputPollStatus.EOF),
            )
        )
        self.assertFalse(blank_terminal.confirm_setup(None))

        cleanup_terminal = terminal_for(partial)
        self.assertFalse(cleanup_terminal.confirm_cleanup_retry())

    def test_partial_utf8_bytes_at_eof_are_not_promoted_to_a_line(self):
        events = iter(
            (
                InputPollResult(InputPollStatus.DATA, data=b"\xe4"),
                InputPollResult(InputPollStatus.EOF),
            )
        )
        terminal = LauncherTerminal(
            language="en",
            console=Console(file=io.StringIO()),
            input_poller=lambda _timeout: next(events),
        )
        self.assertEqual(
            terminal.poll_action(0.1),
            InputPollResult(InputPollStatus.PARTIAL_EOF),
        )


class LauncherForegroundScheduleTests(unittest.TestCase):
    @staticmethod
    def _runtime(ready, code=None):
        return SimpleNamespace(
            runtime_ready=ready,
            exit_code=(
                int(RuntimeExitCode.COMPLETED) if ready else int(RuntimeExitCode.FAILED)
            ),
            session_status=(
                RuntimeSessionStatus.ACTIVE if ready else RuntimeSessionStatus.FAILED
            ),
            cleanup_failed=False,
            error_code=code,
            services=(),
        )

    def test_health_ticks_are_not_starved_by_continuous_menu_input(self):
        now = [0.0]
        controller = Mock()
        controller.context = object()
        controller.snapshot = SimpleNamespace(
            result=self._runtime(True), approved_baseline=None
        )
        controller.inspect.return_value = self._runtime(True)
        terminal = Mock()
        terminal.messages = {"menu_title": "menu"}
        terminal.show_menu.return_value = None
        terminal.render_result.return_value = None
        count = [0]

        def poll(_timeout):
            now[0] += 1.1
            count[0] += 1
            line = "4" if count[0] == 7 else "x"
            return InputPollResult(InputPollStatus.LINE, line=line)

        terminal.poll_action.side_effect = poll
        with patch(
            "setup_cli.launcher._result_signature",
            side_effect=lambda result: (result.runtime_ready,),
        ):
            code = _foreground_menu(
                controller,
                terminal,
                cancellation=CancellationToken(),
                verbose=False,
                clock=lambda: now[0],
                health_interval=5.0,
                input_poll_interval=0.5,
            )
        self.assertEqual(code, int(RuntimeExitCode.COMPLETED))
        self.assertGreaterEqual(controller.inspect.call_count, 1)

    def test_health_failure_and_recovery_are_rendered_on_scheduled_ticks(self):
        now = [0.0]
        unhealthy = self._runtime(False, "runtime.health_check_failed")
        healthy = self._runtime(True)
        controller = Mock()
        controller.context = object()
        controller.snapshot = SimpleNamespace(result=healthy, approved_baseline=None)
        controller.inspect.side_effect = (unhealthy, healthy)
        terminal = Mock()
        terminal.messages = {"menu_title": "menu"}
        terminal.show_menu.return_value = None
        terminal.render_result.return_value = None

        recovery_input_seen = [False]

        def poll(timeout):
            now[0] += timeout
            if now[0] >= 10.0 and not recovery_input_seen[0]:
                recovery_input_seen[0] = True
                return InputPollResult(InputPollStatus.LINE, line="x")
            if now[0] >= 10.0:
                return InputPollResult(InputPollStatus.LINE, line="4")
            return InputPollResult(InputPollStatus.TIMEOUT)

        terminal.poll_action.side_effect = poll
        code = _foreground_menu(
            controller,
            terminal,
            cancellation=CancellationToken(),
            verbose=False,
            clock=lambda: now[0],
            health_interval=5.0,
            input_poll_interval=0.5,
        )
        self.assertEqual(code, int(RuntimeExitCode.COMPLETED))
        self.assertEqual(controller.inspect.call_count, 2)
        self.assertGreaterEqual(terminal.render_result.call_count, 2)
        self.assertGreaterEqual(terminal.show_menu.call_count, 3)

    def test_cancellation_during_restart_confirmation_does_not_restart(self):
        token = CancellationToken()
        controller = Mock()
        controller.context = object()
        controller.snapshot = SimpleNamespace(
            result=self._runtime(True), approved_baseline=None
        )
        terminal = Mock()
        terminal.show_menu.return_value = None
        terminal.confirm_restart.side_effect = lambda **_kwargs: token.cancel() or False
        terminal.poll_action.return_value = InputPollResult(
            InputPollStatus.LINE, line="3"
        )
        result = _foreground_menu(
            controller,
            terminal,
            cancellation=token,
            verbose=False,
            clock=lambda: 0.0,
        )
        self.assertEqual(result, int(RuntimeExitCode.CANCELLED))
        controller.restart.assert_not_called()
        controller.inspect.assert_not_called()

    def test_non_finite_or_non_positive_intervals_are_rejected(self):
        controller = Mock()
        controller.snapshot = SimpleNamespace(result=self._runtime(True))
        for interval in (0.0, float("nan"), float("inf")):
            with self.subTest(interval=interval), self.assertRaises(ValueError):
                _foreground_menu(
                    controller,
                    Mock(),
                    cancellation=CancellationToken(),
                    verbose=False,
                    health_interval=interval,
                )

    def test_restart_decline_and_failure_do_not_enter_automatic_retry(self):
        for accepted in (False, True):
            with self.subTest(accepted=accepted):
                controller = Mock()
                controller.context = object()
                controller.snapshot = SimpleNamespace(
                    result=self._runtime(True), approved_baseline=None
                )
                controller.restart.return_value = self._runtime(
                    False, "runtime.startup_failed"
                )
                terminal = Mock()
                terminal.show_menu.return_value = None
                terminal.confirm_restart.return_value = accepted
                terminal.poll_action.side_effect = (
                    InputPollResult(InputPollStatus.LINE, line="3"),
                    InputPollResult(InputPollStatus.LINE, line="4"),
                )
                result = _foreground_menu(
                    controller,
                    terminal,
                    cancellation=CancellationToken(),
                    verbose=False,
                    clock=lambda: 0.0,
                )
                self.assertEqual(
                    result,
                    int(
                        RuntimeExitCode.FAILED
                        if accepted
                        else RuntimeExitCode.COMPLETED
                    ),
                )
                self.assertEqual(controller.restart.call_count, int(accepted))

    def test_manual_browser_uses_fresh_ready_and_approved_endpoint(self):
        from setup_cli.launcher import _open_dashboard

        now = [0.0]
        endpoint = "http://127.0.0.1:3000"
        controller = Mock()
        controller.context = object()
        controller.snapshot = SimpleNamespace(
            result=self._runtime(True),
            approved_baseline=SimpleNamespace(
                service_plan=SimpleNamespace(
                    api_endpoint="http://127.0.0.1:8000",
                    dashboard_endpoint=endpoint,
                )
            ),
        )
        controller.inspect.return_value = self._runtime(True)
        controller.adapter.open_browser.return_value = True
        terminal = Mock()
        terminal.show_menu.return_value = None
        terminal.poll_action.side_effect = (
            InputPollResult(InputPollStatus.LINE, line="1"),
            InputPollResult(InputPollStatus.LINE, line="4"),
        )
        code = _foreground_menu(
            controller,
            terminal,
            cancellation=CancellationToken(),
            verbose=False,
            clock=lambda: now[0],
        )
        self.assertEqual(code, int(RuntimeExitCode.COMPLETED))
        controller.inspect.assert_called_once()
        controller.adapter.open_browser.assert_called_once_with(endpoint)
        self.assertFalse(_open_dashboard(controller, "http://example.invalid/"))

    def test_manual_browser_is_blocked_when_fresh_inspection_is_not_ready(self):
        endpoint = "http://127.0.0.1:3000"
        controller = Mock()
        controller.context = object()
        controller.snapshot = SimpleNamespace(
            result=self._runtime(True),
            approved_baseline=SimpleNamespace(
                service_plan=SimpleNamespace(
                    api_endpoint="http://127.0.0.1:8000",
                    dashboard_endpoint=endpoint,
                )
            ),
        )
        controller.inspect.return_value = self._runtime(False)
        terminal = Mock()
        terminal.show_menu.return_value = None
        terminal.poll_action.side_effect = (
            InputPollResult(InputPollStatus.LINE, line="1"),
            InputPollResult(InputPollStatus.LINE, line="4"),
        )
        code = _foreground_menu(
            controller,
            terminal,
            cancellation=CancellationToken(),
            verbose=False,
            clock=lambda: 0.0,
        )
        self.assertEqual(code, int(RuntimeExitCode.FAILED))
        controller.adapter.open_browser.assert_not_called()

    def test_browser_false_and_exception_are_safe_failures(self):
        from setup_cli.launcher import _open_dashboard

        endpoint = "http://127.0.0.1:3000"
        controller = Mock()
        controller.snapshot = SimpleNamespace(
            approved_baseline=SimpleNamespace(
                service_plan=SimpleNamespace(
                    api_endpoint="http://127.0.0.1:8000",
                    dashboard_endpoint=endpoint,
                )
            )
        )
        controller.adapter.open_browser.return_value = False
        self.assertFalse(_open_dashboard(controller, endpoint))
        controller.adapter.open_browser.side_effect = OSError("browser unavailable")
        self.assertFalse(_open_dashboard(controller, endpoint))


class _AdapterStub:
    def supports(self):
        return True


def _cleanup_controller(*, cleanup_failure=False):
    required = (ServiceId.OLLAMA, ServiceId.BACKEND_API, ServiceId.DASHBOARD)
    completed = RuntimeResult(
        InstallationReadiness.READY,
        RuntimeSessionStatus.COMPLETED,
        expected_required_services=required,
    )
    failed = RuntimeResult(
        InstallationReadiness.READY,
        RuntimeSessionStatus.FAILED,
        cleanup_failed=True,
        expected_required_services=required,
    )
    controller = Mock()
    controller.context = object()
    controller.adapter = Mock()
    controller.snapshot = SimpleNamespace(
        cleanup_obligations=(ServiceId.BACKEND_API,),
        phase=SessionPhase.ACTIVE,
        approved_baseline=None,
        result=None,
    )

    def stop():
        if cleanup_failure:
            return failed
        controller.snapshot.cleanup_obligations = ()
        controller.snapshot.phase = SessionPhase.STOPPED
        return completed

    controller.stop.side_effect = stop
    return controller, completed


class _ControllerStub:
    def __init__(self, context, adapter, result=None):
        self.context = context
        self.adapter = adapter
        self.snapshot = type("Snapshot", (), {"cleanup_obligations": ()})()
        self._result = result or RuntimeResult(
            InstallationReadiness.UNVERIFIED,
            RuntimeSessionStatus.INCOMPLETE,
            error_code="runtime.preflight_blocked",
            expected_required_services=(
                ServiceId.OLLAMA,
                ServiceId.BACKEND_API,
                ServiceId.DASHBOARD,
            ),
        )

    def start(self, **_kwargs):
        return self._result


if __name__ == "__main__":
    unittest.main()
