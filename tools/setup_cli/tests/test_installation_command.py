from __future__ import annotations

import math
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from setup_cli.installation.command import (
    InstallationCommandRunner,
    InstallCommandResult,
    _terminate_process_group,
)
from setup_cli.installation.context import ExecutionContext
from setup_cli.installation.executor import (
    _adapter_failure_code,
    _safe_adapter_message_params,
)
from setup_cli.installation.macos import _command_failure
from setup_cli.installation.models import (
    ActionResult,
    ActionStatus,
    ActionType,
    CancellationToken,
    InstallAction,
)


@unittest.skipUnless(os.name == "posix", "installer command runner is POSIX-only")
class InstallationCommandRunnerTests(unittest.TestCase):
    def run_python(
        self,
        root: Path,
        code: str,
        *,
        timeout: float | None = 5,
        cancellation: CancellationToken | None = None,
        on_progress=None,
    ) -> InstallCommandResult:
        return InstallationCommandRunner().run(
            Path(sys.executable),
            ("-c", code),
            ExecutionContext(root),
            cwd=root,
            cancellation=cancellation or CancellationToken(),
            action_id="test.command",
            on_progress=on_progress,
            timeout=timeout,
        )

    def assert_pid_exited(self, pid: int) -> None:
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline:
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                return
            time.sleep(0.02)
        self.fail(f"controlled child process {pid} was not reaped")

    def test_fixed_argv_cwd_and_environment_filtering(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            child = root / "work dir"
            child.mkdir()
            context = ExecutionContext(root)
            before_cwd = Path.cwd()
            with patch.dict(os.environ, {"INSTALL_TEST_SECRET": "synthetic-secret"}):
                before_env = dict(os.environ)
                result = InstallationCommandRunner().run(
                    Path(sys.executable),
                    (
                        "-c",
                        "import os; print(os.getcwd()); print(os.getenv('INSTALL_TEST_SECRET', ''))",
                    ),
                    context,
                    cwd=child,
                    cancellation=CancellationToken(),
                )
                self.assertEqual(dict(os.environ), before_env)
            self.assertEqual(result.returncode, 0)
            lines = result.stdout.splitlines()
            self.assertTrue(os.path.samefile(lines[0], child))
            self.assertEqual(lines[1], "")
            self.assertEqual(Path.cwd(), before_cwd)

    def test_corepack_network_is_disabled_for_installation_commands(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            result = self.run_python(
                Path(temporary),
                "import os; print(os.environ['COREPACK_ENABLE_NETWORK'])",
            )
            self.assertEqual(result.stdout.strip(), "0")

    def test_process_is_started_with_fixed_argv_no_shell_and_private_session(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            calls = []
            real_popen = subprocess.Popen

            def capture_popen(*args, **kwargs):
                calls.append((args, kwargs))
                return real_popen(*args, **kwargs)

            with patch(
                "setup_cli.installation.command.subprocess.Popen", capture_popen
            ):
                result = self.run_python(root, "print('ok')")
            self.assertEqual(result.returncode, 0)
            self.assertEqual(calls[0][0][0], [sys.executable, "-c", "print('ok')"])
            self.assertIs(calls[0][1]["shell"], False)
            self.assertIs(calls[0][1]["start_new_session"], True)
            self.assertEqual(calls[0][1]["cwd"], root)

    def test_stdout_and_stderr_are_drained_past_individual_capture_limits(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            result = self.run_python(
                Path(temporary),
                "import os; os.write(1, b'o' * 200000); os.write(2, b'e' * 200000)",
            )
            self.assertEqual(result.returncode, 0)
            self.assertTrue(result.stdout_complete)
            self.assertTrue(result.stderr_complete)
            self.assertTrue(result.stdout_truncated)
            self.assertTrue(result.stderr_truncated)
            self.assertEqual(len(result.stdout.encode()), 64 * 1024)
            self.assertEqual(len(result.stderr.encode()), 64 * 1024)

    def test_pipe_eof_does_not_terminate_a_still_running_process(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            started = time.monotonic()
            result = self.run_python(
                Path(temporary),
                "import os,time; os.close(1); os.close(2); time.sleep(1.2)",
                timeout=4,
            )
            self.assertEqual(result.returncode, 0)
            self.assertIsNone(result.error_code)
            self.assertTrue(result.stdout_complete)
            self.assertTrue(result.stderr_complete)
            self.assertGreaterEqual(time.monotonic() - started, 1.1)

    def test_cancellation_is_checked_after_both_pipes_reach_eof(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            pid_file = root / "process.pid"
            code = (
                "import os,time; "
                f"open({str(pid_file)!r},'w').write(str(os.getpid())); "
                "os.close(1); os.close(2); time.sleep(30)"
            )
            token = CancellationToken()
            timer = threading.Timer(0.2, token.cancel)
            timer.start()
            try:
                result = self.run_python(root, code, timeout=5, cancellation=token)
            finally:
                timer.join(timeout=1)
            self.assertEqual(result.error_code, "cancelled")
            self.assert_pid_exited(int(pid_file.read_text()))

    def test_timeout_is_checked_after_both_pipes_reach_eof(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            pid_file = root / "process.pid"
            code = (
                "import os,time; "
                f"open({str(pid_file)!r},'w').write(str(os.getpid())); "
                "os.close(1); os.close(2); time.sleep(30)"
            )
            result = self.run_python(root, code, timeout=0.2)
            self.assertEqual(result.error_code, "timeout")
            self.assert_pid_exited(int(pid_file.read_text()))

    def test_heartbeat_continues_after_both_pipes_reach_eof(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            events = []
            result = self.run_python(
                Path(temporary),
                "import os,time; os.close(1); os.close(2); time.sleep(1.15)",
                timeout=4,
                on_progress=events.append,
            )
            self.assertEqual(result.returncode, 0)
            self.assertTrue(events)
            self.assertTrue(
                all(event.status == ActionStatus.RUNNING for event in events)
            )
            self.assertTrue(all(event.completed is None for event in events))
            self.assertTrue(all(event.total is None for event in events))
            self.assertTrue(all(event.eta_seconds is None for event in events))

    def test_parent_exit_with_inherited_pipe_is_bounded_and_not_complete(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            pid_file = root / "child.pid"
            code = (
                "import subprocess,sys; "
                "p=subprocess.Popen([sys.executable,'-c','import time; time.sleep(30)']); "
                f"open({str(pid_file)!r},'w').write(str(p.pid))"
            )
            started = time.monotonic()
            result = self.run_python(root, code, timeout=4)
            elapsed = time.monotonic() - started
            self.assertEqual(result.returncode, 0)
            self.assertEqual(result.error_code, "output_incomplete")
            self.assertFalse(result.stdout_complete)
            self.assertLess(elapsed, 4)
            self.assert_pid_exited(int(pid_file.read_text()))

    def test_cancellation_kills_group_member_after_parent_exits_on_sigterm(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            pid_file = root / "child.pid"
            code = (
                "import signal,subprocess,sys,time; "
                "p=subprocess.Popen([sys.executable,'-c',"
                "'import signal,time; signal.signal(signal.SIGTERM, signal.SIG_IGN); time.sleep(30)']); "
                f"open({str(pid_file)!r},'w').write(str(p.pid)); "
                "signal.signal(signal.SIGTERM, lambda *_: sys.exit(0)); "
                "time.sleep(30)"
            )
            token = CancellationToken()
            timer = threading.Timer(0.2, token.cancel)
            timer.start()
            try:
                result = self.run_python(root, code, timeout=5, cancellation=token)
            finally:
                timer.join(timeout=1)
            self.assertEqual(result.error_code, "cancelled")
            cancelled_action = _command_failure(
                InstallAction("sample.cancel", ActionType.INSTALL, description_key="x"),
                result,
            )
            assert cancelled_action is not None
            self.assertEqual(cancelled_action.status, ActionStatus.CANCELLED)
            self.assert_pid_exited(int(pid_file.read_text()))

    def test_timeout_really_stops_child_process(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            pid_file = root / "child.pid"
            code = (
                "import subprocess,sys,time; "
                "p=subprocess.Popen([sys.executable,'-c','import time; time.sleep(30)']); "
                f"open({str(pid_file)!r},'w').write(str(p.pid)); time.sleep(30)"
            )
            result = self.run_python(root, code, timeout=0.3)
            self.assertEqual(result.error_code, "timeout")
            timed_out_action = _command_failure(
                InstallAction(
                    "sample.timeout", ActionType.INSTALL, description_key="x"
                ),
                result,
            )
            assert timed_out_action is not None
            self.assertEqual(timed_out_action.status, ActionStatus.FAILED)
            self.assert_pid_exited(int(pid_file.read_text()))

    def test_cleanup_failure_is_not_reported_as_cancelled_or_timeout(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            pid_file = root / "child.pid"
            code = (
                "import subprocess,sys,time; "
                "p=subprocess.Popen([sys.executable,'-c','import time; time.sleep(30)']); "
                f"open({str(pid_file)!r},'w').write(str(p.pid)); time.sleep(30)"
            )
            real_cleanup = _terminate_process_group

            def cleanup_but_report_failure(process, group_id):
                real_cleanup(process, group_id)
                return False

            with patch(
                "setup_cli.installation.command._terminate_process_group",
                side_effect=cleanup_but_report_failure,
            ):
                result = self.run_python(root, code, timeout=0.2)
            self.assertEqual(result.error_code, "timeout")
            self.assertEqual(result.cleanup_error_code, "process_cleanup_failed")
            failed = _command_failure(
                InstallAction(
                    "sample.timeout", ActionType.INSTALL, description_key="x"
                ),
                result,
            )
            assert failed is not None
            self.assertEqual(failed.error_code, "installer.process_cleanup_failed")
            self.assertEqual(
                failed.message_params.get("cause_code"),
                "installer.command_timeout",
            )
            self.assert_pid_exited(int(pid_file.read_text()))

    def test_initialization_failure_after_popen_cleans_process(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            created: list[subprocess.Popen] = []
            real_popen = subprocess.Popen

            def recording_popen(*args, **kwargs):
                process = real_popen(*args, **kwargs)
                created.append(process)
                return process

            with (
                patch(
                    "setup_cli.installation.command.subprocess.Popen", recording_popen
                ),
                patch(
                    "setup_cli.installation.command._create_selector",
                    side_effect=RuntimeError("synthetic private failure"),
                ),
            ):
                result = self.run_python(root, "import time; time.sleep(30)")
            self.assertEqual(result.error_code, "runner_internal_error")
            self.assertEqual(len(created), 1)
            self.assertIsNotNone(created[0].poll())

    def test_runtime_exception_and_keyboard_interrupt_cleanup_process(self) -> None:
        for raised, expected in (
            (RuntimeError("synthetic secret"), "runner_internal_error"),
            (KeyboardInterrupt(), "cancelled"),
        ):
            with (
                self.subTest(exception=type(raised).__name__),
                tempfile.TemporaryDirectory() as temporary,
            ):
                root = Path(temporary)
                created: list[subprocess.Popen] = []
                real_popen = subprocess.Popen

                def recording_popen(
                    *args, _real_popen=real_popen, _created=created, **kwargs
                ):
                    process = _real_popen(*args, **kwargs)
                    _created.append(process)
                    return process

                with (
                    patch(
                        "setup_cli.installation.command.subprocess.Popen",
                        recording_popen,
                    ),
                    patch(
                        "setup_cli.installation.command._poll_events",
                        side_effect=raised,
                    ),
                ):
                    result = self.run_python(root, "import time; time.sleep(30)")
                self.assertEqual(result.error_code, expected)
                self.assertIsNotNone(created[0].poll())

    def test_cancelled_token_does_not_start_process(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            token = CancellationToken()
            token.cancel()
            with patch("setup_cli.installation.command.subprocess.Popen") as popen:
                result = InstallationCommandRunner().run(
                    Path(sys.executable),
                    ("-c", "pass"),
                    ExecutionContext(Path(temporary)),
                    cwd=Path(temporary),
                    cancellation=token,
                )
            self.assertEqual(result.error_code, "cancelled")
            popen.assert_not_called()

    def test_missing_executable_and_process_start_failure_are_safe(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            context = ExecutionContext(root)
            runner = InstallationCommandRunner()
            missing = runner.run(
                root / "missing",
                (),
                context,
                cwd=root,
                cancellation=CancellationToken(),
            )
            with patch(
                "setup_cli.installation.command.subprocess.Popen",
                side_effect=OSError("synthetic secret path"),
            ):
                failed_start = runner.run(
                    Path(sys.executable),
                    (),
                    context,
                    cwd=root,
                    cancellation=CancellationToken(),
                )
            self.assertEqual(missing.error_code, "executable_unavailable")
            self.assertEqual(failed_start.error_code, "process_start_failed")
            self.assertNotIn("synthetic secret", repr(failed_start))

    def test_invalid_timeout_is_rejected_without_starting_process(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            for timeout in (0, -1, math.nan, math.inf, 10**1000, True):
                with self.subTest(timeout=timeout):
                    with patch(
                        "setup_cli.installation.command.subprocess.Popen"
                    ) as popen:
                        result = InstallationCommandRunner().run(
                            Path(sys.executable),
                            (),
                            ExecutionContext(root),
                            cwd=root,
                            cancellation=CancellationToken(),
                            timeout=timeout,
                        )
                    self.assertEqual(result.error_code, "invalid_timeout")
                    popen.assert_not_called()

    def test_progress_heartbeat_contains_elapsed_time_without_fake_progress(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            events = []
            result = self.run_python(
                Path(temporary),
                "import time; time.sleep(1.15)",
                timeout=3,
                on_progress=events.append,
            )
            self.assertEqual(result.returncode, 0)
            self.assertTrue(events)
            self.assertTrue(
                all(event.status == ActionStatus.RUNNING for event in events)
            )
            self.assertTrue(all(event.completed is None for event in events))
            self.assertTrue(all(event.total is None for event in events))
            self.assertTrue(
                all(
                    event.speed is None and event.eta_seconds is None
                    for event in events
                )
            )
            self.assertTrue(all(event.elapsed_seconds is not None for event in events))

    def test_progress_callback_exception_does_not_leak_process(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            started = time.monotonic()
            result = self.run_python(
                Path(temporary),
                "import time; time.sleep(1.1)",
                timeout=3,
                on_progress=lambda _event: (_ for _ in ()).throw(
                    RuntimeError("secret")
                ),
            )
            self.assertEqual(result.returncode, 0)
            self.assertGreaterEqual(time.monotonic() - started, 1.0)

    def test_progress_keyboard_interrupt_cancels_and_cleans_process_group(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            pid_file = root / "child.pid"
            token = CancellationToken()
            result = self.run_python(
                root,
                f"import os,time; open({str(pid_file)!r},'w').write(str(os.getpid())); time.sleep(30)",
                timeout=5,
                cancellation=token,
                on_progress=lambda _event: (_ for _ in ()).throw(KeyboardInterrupt()),
            )
            self.assertEqual(result.error_code, "cancelled")
            self.assertTrue(token.is_cancelled)
            self.assert_pid_exited(int(pid_file.read_text()))

    def test_runner_and_adapter_errors_do_not_expose_subprocess_secrets(self) -> None:
        secret = "synthetic-secret-value"
        with tempfile.TemporaryDirectory() as temporary:
            result = self.run_python(
                Path(temporary),
                f"import sys; print({secret!r}, file=sys.stderr); raise SystemExit(2)",
            )
            action = InstallAction(
                "sample.action", ActionType.INSTALL, description_key="x"
            )
            failed = _command_failure(action, result)
            assert failed is not None
            self.assertEqual(
                _adapter_failure_code("unreviewed-secret"), "adapter_failed"
            )
            self.assertNotIn(secret, repr(failed))
            self.assertNotIn(secret, repr(result))

    def test_output_error_codes_are_preserved_only_as_reviewed_values(self) -> None:
        self.assertEqual(
            _adapter_failure_code("installer.process_cleanup_failed"),
            "installer.process_cleanup_failed",
        )
        self.assertEqual(
            _adapter_failure_code("raw output secret"),
            "adapter_failed",
        )
        action = InstallAction("sample.action", ActionType.INSTALL, description_key="x")
        untrusted = ActionResult(
            action.action_id,
            ActionStatus.FAILED,
            "executor.action.failed",
            message_params={"cause_code": "synthetic-secret"},
            error_code="installer.process_cleanup_failed",
        )
        self.assertEqual(_safe_adapter_message_params(untrusted), {})
        safe_cause = ActionResult(
            action.action_id,
            ActionStatus.FAILED,
            "executor.action.failed",
            message_params={"cause_code": "installer.command_timeout"},
            error_code="installer.process_cleanup_failed",
        )
        self.assertEqual(
            _safe_adapter_message_params(safe_cause),
            {"cause_code": "installer.command_timeout"},
        )

    def test_incomplete_reader_output_cannot_become_successful_action(self) -> None:
        action = InstallAction("sample.action", ActionType.SYNC, description_key="x")
        failed = _command_failure(
            action,
            InstallCommandResult(
                0,
                stdout="partial",
                stdout_complete=False,
                error_code=None,
            ),
        )
        assert failed is not None
        self.assertEqual(failed.error_code, "installer.output_incomplete")

    def test_reader_oserror_marks_output_incomplete_and_cleans_once(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            created: list[subprocess.Popen] = []
            real_popen = subprocess.Popen
            real_cleanup = _terminate_process_group

            def recording_popen(*args, **kwargs):
                process = real_popen(*args, **kwargs)
                created.append(process)
                return process

            code = "import os,time; os.write(1,b'ready'); time.sleep(30)"
            with (
                patch(
                    "setup_cli.installation.command.subprocess.Popen",
                    recording_popen,
                ),
                patch(
                    "setup_cli.installation.command._read_pipe",
                    side_effect=OSError("synthetic read failure"),
                ),
                patch(
                    "setup_cli.installation.command._terminate_process_group",
                    wraps=real_cleanup,
                ) as cleanup,
            ):
                result = self.run_python(root, code, timeout=5)

            self.assertEqual(result.error_code, "output_incomplete")
            self.assertFalse(result.stdout_complete)
            self.assertFalse(result.stderr_complete)
            self.assertEqual(cleanup.call_count, 1)
            self.assertEqual(len(created), 1)
            self.assertIsNotNone(created[0].poll())
            failed = _command_failure(
                InstallAction(
                    "sample.reader_failure", ActionType.INSTALL, description_key="x"
                ),
                result,
            )
            assert failed is not None
            self.assertEqual(failed.status, ActionStatus.FAILED)


if __name__ == "__main__":
    unittest.main()
