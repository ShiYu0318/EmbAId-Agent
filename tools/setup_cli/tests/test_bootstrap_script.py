from __future__ import annotations

import errno
import hashlib
import json
import os
import secrets
import select
import shlex
import shutil
import signal
import stat
import subprocess
import sys
import tarfile
import tempfile
import time
import unittest
import weakref
from pathlib import Path
from unittest.mock import patch

from setup_cli.installation.context import ExecutionContext

try:
    import fcntl
    import pty
    import termios
except ImportError:
    fcntl = None
    pty = None
    termios = None

POSIX_BOOTSTRAP_HARNESS_AVAILABLE = (
    os.name == "posix"
    and fcntl is not None
    and termios is not None
    and Path("/bin/bash").is_file()
)
MACOS_BOOTSTRAP_CONTRACT_AVAILABLE = sys.platform == "darwin"


def macos_bootstrap_contract(test):
    return unittest.skipUnless(
        MACOS_BOOTSTRAP_CONTRACT_AVAILABLE,
        "Bootstrap install integration relies on macOS ARM64 preflight and BSD stat identity semantics",
    )(test)


REPOSITORY_ROOT = Path(__file__).resolve().parents[3]
SCRIPT = REPOSITORY_ROOT / "tools" / "setup_cli" / "setup.sh"
LAUNCH_SCRIPT = REPOSITORY_ROOT / "tools" / "setup_cli" / "launch.sh"
BOOTSTRAP_SCRIPT = REPOSITORY_ROOT / "tools" / "setup_cli" / "bootstrap.sh"
BASE_PYTHON = Path(getattr(sys, "_base_executable", sys.executable))


def _attach_test_tty(fd: int) -> None:
    fcntl.ioctl(fd, termios.TIOCSCTTY, 0)
    os.tcsetpgrp(fd, os.getpgrp())


def _process_group_exists(process_group_id: int) -> bool:
    try:
        os.killpg(process_group_id, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        # macOS answers EPERM while the group holds only exiting (zombie) members. The test
        # owns every process in the group, so no live member is left to signal.
        return False
    return True


def _make_fake_curl_with_sentinel(base: Path) -> tuple[Path, Path]:
    fake_dir = base / "fake curl; tools"
    fake_dir.mkdir(parents=True, exist_ok=True)
    fake_curl = fake_dir / "curl"
    sentinel = base / "curl invocation sentinel"
    fake_curl.write_text(
        f"#!/bin/sh\n: > {shlex.quote(str(sentinel))}\nexit 97\n",
        encoding="utf-8",
    )
    fake_curl.chmod(0o755)
    return fake_curl, sentinel


def _install_fixture_curl_sentinel(root: Path, base: Path) -> Path:
    fake_curl, sentinel = _make_fake_curl_with_sentinel(base)
    bootstrap = root / "tools/setup_cli/bootstrap.sh"
    source = bootstrap.read_text(encoding="utf-8")
    original_curl = "/usr/bin/curl"
    if source.count(original_curl) == 0:
        raise AssertionError("Bootstrap curl substitution did not match")
    quoted_fake_curl = shlex.quote(str(fake_curl))
    patched_source = source.replace(original_curl, quoted_fake_curl)
    if original_curl in patched_source or quoted_fake_curl not in patched_source:
        raise AssertionError("Bootstrap curl substitution was not isolated")
    bootstrap.write_text(patched_source, encoding="utf-8")
    return sentinel


def _owned_child_group(
    marker: Path,
    executable: Path,
    bootstrap: subprocess.Popen,
    expected_token: str,
):
    """Validate a controlled fixture child before allowing group cleanup."""
    try:
        marker_stat = marker.lstat()
        if not stat.S_ISREG(marker_stat.st_mode) or marker_stat.st_uid != os.getuid():
            raise ValueError("marker is not a private regular test file")
        child_text = marker.read_text(encoding="ascii").strip().split(":")
        if len(child_text) != 3 or child_text[2] != expected_token:
            raise ValueError("marker does not contain this test's ownership token")
        child_pid, declared_group = map(int, child_text[:2])
        process_group_id = os.getpgid(child_pid)
        if (
            child_pid <= 1
            or process_group_id != child_pid
            or declared_group != child_pid
        ):
            raise ValueError("marker does not identify a session group leader")
        if process_group_id == os.getpgid(bootstrap.pid):
            raise ValueError("marker identifies the Bootstrap process group")
        executable_stat = executable.stat()
        if not stat.S_ISREG(executable_stat.st_mode) or not os.access(
            executable, os.X_OK
        ):
            raise ValueError(
                "controlled fixture executable is not a regular executable"
            )
        return child_pid, process_group_id
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        raise AssertionError(
            "controlled child ownership could not be verified"
        ) from error


def _terminate_owned_child_group(owner) -> None:
    """Bounded fallback cleanup, called only after fixture ownership proof."""
    if owner is None:
        return
    _, process_group_id = owner
    if not _process_group_exists(process_group_id):
        return
    os.killpg(process_group_id, signal.SIGTERM)
    deadline = time.monotonic() + 1
    while time.monotonic() < deadline and _process_group_exists(process_group_id):
        time.sleep(0.01)
    if _process_group_exists(process_group_id):
        os.killpg(process_group_id, signal.SIGKILL)
        deadline = time.monotonic() + 1
        while time.monotonic() < deadline and _process_group_exists(process_group_id):
            time.sleep(0.01)
    if _process_group_exists(process_group_id):
        raise RuntimeError("owned fixture process group cleanup was not confirmed")


_TEST_GROUP_CLEANUP_RESULTS: weakref.WeakKeyDictionary = weakref.WeakKeyDictionary()


def _terminate_test_group(process: subprocess.Popen) -> None:
    """Terminate this PTY-owned group and require the direct child to be reaped."""
    previous = _TEST_GROUP_CLEANUP_RESULTS.get(process, ...)
    if previous is None:
        return
    if previous is not ...:
        raise RuntimeError(f"PTY group cleanup previously failed ({previous})")
    _TEST_GROUP_CLEANUP_RESULTS[process] = "in_progress"
    try:
        _terminate_test_group_once(process)
    except BaseException as error:
        _TEST_GROUP_CLEANUP_RESULTS[process] = type(error).__name__
        raise
    else:
        _TEST_GROUP_CLEANUP_RESULTS[process] = None


def _terminate_test_group_once(process: subprocess.Popen) -> None:
    """Perform the one permitted signal pass for this Popen-owned group."""
    process_group_id = process.pid
    cleanup_errors = []
    try:
        group_exists = _process_group_exists(process_group_id)
    except OSError as error:
        cleanup_errors.append(type(error).__name__)
        group_exists = False
    if group_exists:
        try:
            os.killpg(process_group_id, signal.SIGTERM)
        except (ProcessLookupError, PermissionError):
            pass
        except OSError as error:
            cleanup_errors.append(type(error).__name__)
            if process.poll() is None:
                try:
                    process.terminate()
                except OSError as terminate_error:
                    cleanup_errors.append(type(terminate_error).__name__)
    try:
        process.wait(timeout=1)
    except subprocess.TimeoutExpired:
        try:
            group_exists = _process_group_exists(process_group_id)
        except OSError as error:
            cleanup_errors.append(type(error).__name__)
            group_exists = False
        if group_exists:
            try:
                os.killpg(process_group_id, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass
            except OSError as error:
                cleanup_errors.append(type(error).__name__)
        if process.poll() is None:
            try:
                process.kill()
            except OSError as error:
                cleanup_errors.append(type(error).__name__)
        try:
            process.wait(timeout=1)
        except subprocess.TimeoutExpired as error:
            raise RuntimeError(
                "PTY test child could not be reaped after SIGKILL"
            ) from error

    deadline = time.monotonic() + 1
    while time.monotonic() < deadline:
        try:
            group_exists = _process_group_exists(process_group_id)
        except OSError as error:
            cleanup_errors.append(type(error).__name__)
            group_exists = False
            break
        if not group_exists:
            break
        time.sleep(0.01)
    try:
        group_exists = _process_group_exists(process_group_id)
    except OSError as error:
        cleanup_errors.append(type(error).__name__)
        group_exists = False
    if group_exists:
        try:
            os.killpg(process_group_id, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
        except OSError as error:
            cleanup_errors.append(type(error).__name__)
        deadline = time.monotonic() + 1
        while time.monotonic() < deadline:
            try:
                group_exists = _process_group_exists(process_group_id)
            except OSError as error:
                cleanup_errors.append(type(error).__name__)
                group_exists = False
                break
            if not group_exists:
                break
            time.sleep(0.01)
    try:
        group_exists = _process_group_exists(process_group_id)
    except OSError as error:
        cleanup_errors.append(type(error).__name__)
        group_exists = False
    if process.returncode is None:
        cleanup_errors.append("direct_child_not_reaped")
    if group_exists:
        cleanup_errors.append("owned_group_remains")
    if cleanup_errors:
        details = ",".join(dict.fromkeys(cleanup_errors))
        raise RuntimeError(f"PTY test cleanup could not be confirmed ({details})")


def _cleanup_test_group_preserving_error(process: subprocess.Popen) -> None:
    active_error = sys.exc_info()[1]
    previous = _TEST_GROUP_CLEANUP_RESULTS.get(process, ...)
    if previous is not ... and previous is not None:
        message = f"PTY cleanup previously failed ({previous})"
        if active_error is None:
            raise RuntimeError(message)
        active_error.add_note(message)
        return
    try:
        _terminate_test_group(process)
    except BaseException as cleanup_error:
        if active_error is None:
            raise
        active_error.add_note(f"PTY cleanup also failed: {cleanup_error}")


def _write_replies(master: int, replies: str) -> None:
    if not replies:
        return
    try:
        os.write(master, replies.encode())
    except OSError as error:
        # macOS reports EIO once the child has exited and closed the slave side.
        if error.errno != errno.EIO:
            raise


def _start_tty_process(
    script: Path, arguments: list[str], env: dict[str, str]
) -> tuple[subprocess.Popen, int]:
    master, slave = pty.openpty()
    try:
        process = subprocess.Popen(
            ["/bin/bash", str(script), *arguments],
            cwd=script.parent,
            env=env,
            stdin=slave,
            stdout=slave,
            stderr=slave,
            start_new_session=True,
            preexec_fn=lambda: _attach_test_tty(slave),  # noqa: PLW1509
            close_fds=True,
        )
    except BaseException:
        for descriptor in (slave, master):
            try:
                os.close(descriptor)
            except OSError:
                pass
        raise
    try:
        os.close(slave)
        os.set_blocking(master, False)
    except BaseException as start_error:
        try:
            _terminate_test_group(process)
        except BaseException as cleanup_error:  # noqa: BLE001 - preserve startup failure
            start_error.add_note(f"PTY startup cleanup also failed: {cleanup_error}")
        _close_tty_master(master)
        raise
    return process, master


def _close_tty_master(master: int) -> None:
    try:
        os.close(master)
    except OSError:
        pass


def _bootstrap_authorization_interactions(
    language: str = "en",
) -> list[tuple[str, str]]:
    if language == "zh-TW":
        prompts = (
            "是否授權這份 Bootstrap 計畫？",
            "是否從 Astral 下載已驗證的 uv 0.13.13",
            "是否使用已驗證的 uv 將 CPython 3.13",
            "是否將鎖定依賴同步至 tools/setup_cli/.venv？",
        )
    else:
        prompts = (
            "Approve this Bootstrap plan?",
            "Download the verified uv 0.13.13 binary",
            "Download CPython 3.13 with the verified uv executable",
            "Synchronize the locked CLI dependencies into tools/setup_cli/.venv?",
        )
    return [(prompt, "y\n") for prompt in prompts[:2] + prompts[3:]]


def _python_fixture_diagnostic() -> str:
    info = BASE_PYTHON.stat()
    return (
        f"Python candidate fixture={BASE_PYTHON.name}; "
        f"version={sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}; "
        f"identity={info.st_dev}:{info.st_ino}:{info.st_size}:{int(info.st_mtime)}"
    )


def _safe_bootstrap_prompt_summary(output: bytes) -> str:
    allowed = (
        "Bootstrap preflight",
        "CLI Python",
        "uv:",
        "Repository:",
        "Approve this Bootstrap plan?",
        "是否授權這份 Bootstrap 計畫？",
        "Download the verified uv",
        "Synchronize the locked CLI dependencies",
        "是否從 Astral 下載已驗證的 uv",
        "是否將鎖定依賴同步至",
    )
    lines = output.decode(errors="replace").splitlines()
    return " | ".join(
        line[:200] for line in lines if any(token in line for token in allowed)
    )[-1000:]


def _authorization_event(output: bytes, cursor: int, expected: bytes):
    """Return (status, marker end) for the next complete prompt line."""
    marker = b"[y/N]"
    marker_at = output.find(marker, cursor)
    if marker_at < 0:
        return "incomplete", None
    line_start = (
        max(
            output.rfind(b"\n", cursor, marker_at),
            output.rfind(b"\r", cursor, marker_at),
        )
        + 1
    )
    line = output[line_start:marker_at]
    prompt_at = line.find(expected)
    if prompt_at < 0 or line[:prompt_at].strip():
        return "unexpected", marker_at + len(marker)
    return "matched", marker_at + len(marker)


@unittest.skipUnless(
    POSIX_BOOTSTRAP_HARNESS_AVAILABLE,
    "Bootstrap integration tests require POSIX fcntl/termios, PTY, and /bin/bash",
)
class BootstrapScriptTests(unittest.TestCase):
    def test_tty_process_start_closes_descriptors_when_popen_fails(self):
        with tempfile.TemporaryDirectory() as temporary:
            script = Path(temporary) / "bootstrap.sh"
            script.write_text("exit 0\n", encoding="utf-8")
            descriptors = []
            openpty = pty.openpty

            def recording_openpty():
                result = openpty()
                descriptors.extend(result)
                return result

            with (
                patch(f"{__name__}.pty.openpty", recording_openpty),
                patch(
                    f"{__name__}.subprocess.Popen",
                    side_effect=OSError("controlled spawn failure"),
                ),
                self.assertRaisesRegex(OSError, "controlled spawn failure"),
            ):
                _start_tty_process(script, [], dict(os.environ))

            self.assertEqual(len(descriptors), 2)
            for descriptor in descriptors:
                with self.assertRaises(OSError):
                    os.fstat(descriptor)

    def test_tty_cleanup_stops_descendants_after_direct_child_exits(self):
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            script = base / "bootstrap.sh"
            started = base / "descendant-started"
            terminated = base / "descendant-terminated"
            child_code = (
                "import os,signal,time; "
                "signal.signal(signal.SIGHUP, signal.SIG_IGN); "
                "signal.signal(signal.SIGTERM, lambda *_: ("
                f"open({str(terminated)!r}, 'w').write('terminated'),"
                "os._exit(0))); "
                f"open({str(started)!r}, 'w').write(str(os.getpid())+':'+str(os.getpgrp())); "
                "time.sleep(30)"
            )
            script.write_text(
                "#!/bin/bash\n"
                f"{shlex.quote(sys.executable)} -c {shlex.quote(child_code)} &\n"
                "child=$!\n"
                "for attempt in 1 2 3 4 5 6 7 8 9 10; do\n"
                f"  [ -f {shlex.quote(str(started))} ] && break\n"
                "  /bin/sleep 0.02\n"
                "done\n"
                "exit 0\n",
                encoding="utf-8",
            )
            process, master = _start_tty_process(script, [], dict(os.environ))
            try:
                process.wait(timeout=5)
                self.assertTrue(started.exists())
                child_pid_text = started.read_text(encoding="utf-8")
                child_pid, child_group = map(int, child_pid_text.split(":"))
                self.assertEqual(child_group, process.pid)
                os.kill(child_pid, 0)
                _terminate_test_group(process)
                self.assertIsNotNone(process.returncode)
                self.assertTrue(terminated.exists())
                with self.assertRaises(ProcessLookupError):
                    os.kill(child_pid, 0)
            finally:
                _cleanup_test_group_preserving_error(process)
                _close_tty_master(master)

    def test_tty_cleanup_does_not_signal_group_twice(self):
        with tempfile.TemporaryDirectory() as temporary:
            script = Path(temporary) / "wait.sh"
            script.write_text("exec /bin/sleep 30\n", encoding="utf-8")
            process, master = _start_tty_process(script, [], dict(os.environ))
            killpg = os.killpg
            calls = []

            def recording_killpg(group, sig):
                calls.append((group, sig))
                return killpg(group, sig)

            try:
                with patch(f"{__name__}.os.killpg", side_effect=recording_killpg):
                    _terminate_test_group(process)
                    first_count = len(calls)
                    _terminate_test_group(process)
                self.assertGreater(first_count, 0)
                self.assertEqual(len(calls), first_count)
            finally:
                if _TEST_GROUP_CLEANUP_RESULTS.get(process, ...) is ...:
                    _cleanup_test_group_preserving_error(process)
                _close_tty_master(master)

    def test_unverified_independent_group_marker_is_never_signalled(self):
        with tempfile.TemporaryDirectory() as temporary:
            marker = Path(temporary) / "marker"
            marker.write_text("99999999", encoding="ascii")
            # Keep the Popen-owned process group alive through the mocked
            # ownership probe.  An already-exited leader can make a later
            # killpg(..., 0) race with OS cleanup and report PermissionError.
            script = Path(temporary) / "wait.sh"
            script.write_text("exec /bin/sleep 30\n", encoding="utf-8")
            process, master = _start_tty_process(script, [], dict(os.environ))
            try:
                with (
                    patch(f"{__name__}.os.getpgid", side_effect=ProcessLookupError),
                    patch(f"{__name__}.os.killpg") as killpg,
                    self.assertRaisesRegex(
                        AssertionError, "ownership could not be verified"
                    ),
                ):
                    _owned_child_group(marker, script, process, "expected-token")
                killpg.assert_not_called()
            finally:
                try:
                    _cleanup_test_group_preserving_error(process)
                finally:
                    _close_tty_master(master)

    def test_owned_independent_group_is_cleaned_after_group_leader_exits(self):
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            token = secrets.token_hex(16)
            marker = base / "owned-marker"
            release = base / "release-parent"
            ready = base / "descendant-ready"
            stopped = base / "descendant-stopped"
            executable = base / "controlled-child.py"
            descendant_code = (
                "import os,signal,time; "
                f"signal.signal(signal.SIGTERM, lambda *_: (open({str(stopped)!r},'w').write('ok'), os._exit(0))); "
                f"open({str(ready)!r},'w').write('ready'); "
                "time.sleep(60)"
            )
            executable.write_text(
                f"#!{sys.executable}\n"
                "import os,signal,subprocess,sys,time\n"
                f"token={token!r}\n"
                f"subprocess.Popen([sys.executable,'-c',{descendant_code!r}])\n"
                f"deadline=time.monotonic()+3\nwhile not os.path.exists({str(ready)!r}) and time.monotonic()<deadline: time.sleep(.01)\n"
                f"if not os.path.exists({str(ready)!r}): raise SystemExit(70)\n"
                f"open({str(marker)!r},'w').write(str(os.getpid())+':'+str(os.getpgrp())+':'+token)\n"
                f"while not os.path.exists({str(release)!r}): time.sleep(.01)\n",
                encoding="utf-8",
            )
            executable.chmod(0o700)
            bootstrap_script = base / "bootstrap.sh"
            bootstrap_script.write_text("/bin/sleep 5\n", encoding="utf-8")
            bootstrap, master = _start_tty_process(
                bootstrap_script, [], dict(os.environ)
            )
            group_parent = subprocess.Popen(
                [sys.executable, str(executable)],
                start_new_session=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            try:
                deadline = time.monotonic() + 3
                while not marker.exists() and time.monotonic() < deadline:
                    time.sleep(0.01)
                self.assertTrue(marker.exists())
                owner = _owned_child_group(marker, executable, bootstrap, token)
                release.touch()
                group_parent.wait(timeout=3)
                self.assertTrue(_process_group_exists(owner[1]))
                _terminate_owned_child_group(owner)
                self.assertTrue(stopped.exists())
                self.assertFalse(_process_group_exists(owner[1]))
            finally:
                release.touch()
                try:
                    group_parent.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    group_parent.kill()
                    group_parent.wait(timeout=2)
                try:
                    _cleanup_test_group_preserving_error(bootstrap)
                finally:
                    _close_tty_master(master)

    def test_tty_helper_closes_master_even_when_group_cleanup_raises(self):
        with tempfile.TemporaryDirectory(prefix="bootstrap cleanup error ") as temp:
            script = Path(temp) / "exit.sh"
            script.write_text("exit 0\n", encoding="utf-8")
            closed = []
            close_master = _close_tty_master

            def recording_close(master):
                closed.append(master)
                close_master(master)

            with (
                patch(
                    f"{__name__}._terminate_test_group",
                    side_effect=RuntimeError("controlled cleanup failure"),
                ),
                patch(
                    f"{__name__}._close_tty_master",
                    side_effect=recording_close,
                ),
                self.assertRaisesRegex(RuntimeError, "controlled cleanup failure"),
            ):
                self._run_tty(
                    script,
                    [],
                    env=dict(os.environ),
                    replies="",
                    timeout=3,
                )
            self.assertEqual(len(closed), 1)
            with self.assertRaises(OSError):
                os.fstat(closed[0])

    def test_tty_group_probe_error_reaps_direct_child_and_fails_explicitly(self):
        with tempfile.TemporaryDirectory(prefix="bootstrap group probe error ") as temp:
            script = Path(temp) / "wait.sh"
            script.write_text("exec /bin/sleep 30\n", encoding="utf-8")
            process, master = _start_tty_process(script, [], dict(os.environ))
            try:
                with (
                    patch(
                        f"{__name__}._process_group_exists",
                        side_effect=PermissionError("synthetic group query denial"),
                    ),
                    self.assertRaisesRegex(
                        RuntimeError, "cleanup could not be confirmed"
                    ),
                ):
                    _terminate_test_group(process)
                self.assertIsNotNone(process.returncode)
            finally:
                if _TEST_GROUP_CLEANUP_RESULTS.get(process, ...) is ...:
                    _cleanup_test_group_preserving_error(process)
                _close_tty_master(master)

    def test_tty_text_probe_failure_still_cleans_owned_group_and_master(self):
        with tempfile.TemporaryDirectory(prefix="bootstrap foreground error ") as temp:
            script = Path(temp) / "wait.sh"
            script.write_text("/bin/sleep 30\n", encoding="utf-8")
            closed = []
            close_master = _close_tty_master

            def recording_close(master):
                closed.append(master)
                close_master(master)

            with (
                patch(f"{__name__}.os.tcgetpgrp", side_effect=OSError("no pgrp")),
                patch(f"{__name__}._close_tty_master", side_effect=recording_close),
                self.assertRaisesRegex(OSError, "no pgrp"),
            ):
                self._run_tty_until_text(
                    script,
                    [],
                    env=dict(os.environ),
                    text="never emitted",
                    timeout=2,
                )
            self.assertEqual(len(closed), 1)
            with self.assertRaises(OSError):
                os.fstat(closed[0])

    def test_bash_syntax_is_valid(self):
        for script in (SCRIPT, BOOTSTRAP_SCRIPT):
            with self.subTest(script=script.name):
                result = subprocess.run(
                    ["/bin/bash", "-n", str(script)],
                    capture_output=True,
                    text=True,
                    timeout=5,
                    check=False,
                )
                self.assertEqual(result.returncode, 0, result.stderr)

    def test_help_is_safe_from_unrelated_working_directory(self):
        with tempfile.TemporaryDirectory(prefix="bootstrap caller ") as temporary:
            caller = Path(temporary)
            before = sorted(path.name for path in caller.iterdir())
            result = subprocess.run(
                ["/bin/bash", str(SCRIPT), "--help"],
                cwd=caller,
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("--dry-run", result.stdout)
            self.assertEqual(sorted(path.name for path in caller.iterdir()), before)

    def test_tty_prompt_parser_waits_for_split_utf8_text_and_authorization_marker(self):
        with tempfile.TemporaryDirectory(prefix="bootstrap split prompt ") as temp:
            script = Path(temp) / "split-prompt.sh"
            child = (
                "import os,sys,time; "
                "chunks=(b'Approve ', '計畫'.encode()[:2], '計畫'.encode()[2:] + b'? ', b'[y', b'/N]'); "
                "[(os.write(1, chunk), time.sleep(.03)) for chunk in chunks]; "
                "sys.stdin.readline(); "
                "os.write(1, b'Continue? [y/N]'); sys.stdin.readline()"
            )
            script.write_text(
                f"{shlex.quote(sys.executable)} -c {shlex.quote(child)}\n",
                encoding="utf-8",
            )
            result = self._run_tty(
                script,
                [],
                env={**os.environ, "TERM": "dumb"},
                replies="",
                expected_prompts=[("Approve 計畫?", "y\n"), ("Continue?", "n\n")],
                timeout=5,
            )
            self.assertEqual(result.returncode, 0, result.stdout)

    def test_tty_prompt_parser_rejects_duplicate_or_unexpected_prompt(self):
        with tempfile.TemporaryDirectory(prefix="bootstrap duplicate prompt ") as temp:
            script = Path(temp) / "duplicate-prompt.sh"
            child = (
                "import os,sys; os.write(1, b'Approve? [y/N]'); "
                "sys.stdin.readline(); os.write(1, b'Unexpected? [y/N]')"
            )
            script.write_text(
                f"{shlex.quote(sys.executable)} -c {shlex.quote(child)}\n",
                encoding="utf-8",
            )
            with self.assertRaisesRegex(AssertionError, "unexpected extra"):
                self._run_tty(
                    script,
                    [],
                    env={**os.environ, "TERM": "dumb"},
                    replies="",
                    expected_prompts=[("Approve?", "y\n")],
                    timeout=5,
                )

    def test_tty_prompt_parser_rejects_diagnostic_fragment_before_unknown_prompt(self):
        with tempfile.TemporaryDirectory(prefix="bootstrap prompt fragment ") as temp:
            script = Path(temp) / "fragment.sh"
            answered = Path(temp) / "answered"
            child = (
                "import os,sys; "
                "os.write(1, b'Diagnostic: Approve this plan?\\r\\n'); "
                "os.write(1, b'Unknown operation? [y/N]'); "
                f"answer=sys.stdin.readline(); open({str(answered)!r},'w').write(answer)"
            )
            script.write_text(
                f"{shlex.quote(sys.executable)} -c {shlex.quote(child)}\n",
                encoding="utf-8",
            )
            with self.assertRaisesRegex(AssertionError, "Unexpected Bootstrap"):
                self._run_tty(
                    script,
                    [],
                    env={**os.environ, "TERM": "dumb"},
                    replies="",
                    expected_prompts=[("Approve this plan?", "y\n")],
                    timeout=5,
                )
            self.assertFalse(answered.exists())

    def test_tty_prompt_parser_rejects_diagnostic_prefix_on_prompt_line(self):
        with tempfile.TemporaryDirectory(prefix="bootstrap prompt prefix ") as temp:
            script = Path(temp) / "prefix.sh"
            answered = Path(temp) / "answered"
            child = (
                "import os,sys; "
                "os.write(1, b'Diagnostic: Approve this plan? [y/N]'); "
                f"answer=sys.stdin.readline(); open({str(answered)!r},'w').write(answer)"
            )
            script.write_text(
                f"{shlex.quote(sys.executable)} -c {shlex.quote(child)}\n",
                encoding="utf-8",
            )
            with self.assertRaisesRegex(AssertionError, "Unexpected Bootstrap"):
                self._run_tty(
                    script,
                    [],
                    env={**os.environ, "TERM": "dumb"},
                    replies="",
                    expected_prompts=[("Approve this plan?", "y\n")],
                    timeout=5,
                )
            self.assertFalse(answered.exists())

    def test_tty_prompt_parser_rejects_out_of_order_prompt(self):
        with tempfile.TemporaryDirectory(prefix="bootstrap reordered prompt ") as temp:
            script = Path(temp) / "reordered-prompt.sh"
            child = "import os; os.write(1, b'Second? [y/N]')"
            script.write_text(
                f"{shlex.quote(sys.executable)} -c {shlex.quote(child)}\n",
                encoding="utf-8",
            )
            with self.assertRaisesRegex(AssertionError, "Unexpected Bootstrap"):
                self._run_tty(
                    script,
                    [],
                    env={**os.environ, "TERM": "dumb"},
                    replies="",
                    expected_prompts=[("First?", "y\n"), ("Second?", "y\n")],
                    timeout=5,
                )

    def test_help_does_not_require_system_tools_in_path(self):
        with tempfile.TemporaryDirectory(prefix="bootstrap help path ") as temporary:
            empty_path = Path(temporary) / "empty path"
            empty_path.mkdir()
            result = subprocess.run(
                ["/bin/bash", str(SCRIPT), "--help"],
                cwd=temporary,
                env={"PATH": str(empty_path)},
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertIn("--dry-run", result.stdout)

    def test_public_setup_help_retains_existing_option_contract(self):
        result = subprocess.run(
            ["/bin/bash", str(SCRIPT), "--help"],
            cwd=REPOSITORY_ROOT.parent,
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        for option in ("--lang", "--mode", "--dry-run", "--verbose", "--help"):
            with self.subTest(option=option):
                self.assertIn(option, result.stdout)

    def test_public_launcher_wrapper_selects_fixed_target_without_side_effects(self):
        with tempfile.TemporaryDirectory(prefix="launcher wrapper ") as temp:
            root = Path(temp) / "repo"
            self._make_repository(root)
            wrapper = root / "tools/setup_cli/launch.sh"
            result = subprocess.run(
                ["/bin/bash", str(wrapper), "--no-browser", "--help"],
                cwd=temp,
                env={**os.environ, "EMBAID_BOOTSTRAP_TARGET": "wizard"},
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertIn("--no-browser", result.stdout)
            self.assertNotIn("--mode", result.stdout)
            self.assertIn("Usage: bash tools/setup_cli/launch.sh", result.stdout)
            self.assertNotIn(
                "does not provide a public Launcher command", result.stdout
            )
            self.assertFalse((root / ".setup").exists())
            self.assertFalse((root / "tools/setup_cli/.venv").exists())

    def test_launcher_help_and_invalid_arguments_do_not_probe_platform(self):
        with tempfile.TemporaryDirectory(prefix="launcher no platform probe ") as temp:
            base = Path(temp)
            root = base / "repo"
            self._make_repository(root)
            call_log = base / "uname calls"
            self._platform_script(root, "Linux", "x86_64", call_log=call_log)
            wrapper = root / "tools/setup_cli/launch.sh"
            help_result = subprocess.run(
                ["/bin/bash", str(wrapper), "--help"],
                cwd=base,
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )
            self.assertEqual(
                help_result.returncode, 0, help_result.stdout + help_result.stderr
            )
            self.assertIn("--no-browser", help_result.stdout)
            self.assertFalse(call_log.exists())

            invalid_result = subprocess.run(
                ["/bin/bash", str(wrapper), "--invalid-option"],
                cwd=base,
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )
            self.assertEqual(
                invalid_result.returncode,
                2,
                invalid_result.stdout + invalid_result.stderr,
            )
            self.assertIn("Invalid option", invalid_result.stderr)
            self.assertFalse(call_log.exists())
            self.assertFalse((root / ".setup").exists())
            self.assertFalse((root / "tools/setup_cli/.venv").exists())

    def test_launcher_platform_probe_failure_uses_verification_exit_code(self):
        for failed_option in ("-s", "-m"):
            with (
                self.subTest(option=failed_option),
                tempfile.TemporaryDirectory(
                    prefix=f"launcher uname {failed_option[1:]} failure "
                ) as temp,
            ):
                base = Path(temp)
                root = base / "repo"
                self._make_repository(root)
                call_log = base / "uname calls"
                self._platform_script(
                    root,
                    "Darwin",
                    "arm64",
                    call_log=call_log,
                    fail_option=failed_option,
                )
                result = subprocess.run(
                    [
                        "/bin/bash",
                        str(root / "tools/setup_cli/launch.sh"),
                        "--lang",
                        "en",
                    ],
                    cwd=base,
                    capture_output=True,
                    text=True,
                    timeout=5,
                    check=False,
                )
                output = result.stdout + result.stderr
                self.assertEqual(result.returncode, 1, output)
                self.assertIn("Platform cannot be verified", output)
                self.assertEqual(call_log.read_text().splitlines(), ["-s", "-m"])
                self.assertFalse((root / ".setup").exists())
                self.assertFalse((root / "tools/setup_cli/.venv").exists())

    def test_launcher_uses_one_trusted_macos_platform_probe(self):
        with tempfile.TemporaryDirectory(
            prefix="launcher single platform probe "
        ) as temp:
            base = Path(temp)
            root = base / "repo"
            self._make_repository(root)
            call_log = base / "uname calls"
            isolated_path = base / "empty executable path"
            isolated_path.mkdir()
            self._platform_script(
                root,
                "Darwin",
                "arm64",
                call_log=call_log,
                isolate_path_dir=isolated_path,
            )
            result = subprocess.run(
                [
                    "/bin/bash",
                    str(root / "tools/setup_cli/launch.sh"),
                    "--lang",
                    "en",
                ],
                cwd=base,
                capture_output=True,
                text=True,
                timeout=10,
                check=False,
                env={
                    **os.environ,
                    "PATH": str(isolated_path),
                    "OS_NAME": "Linux",
                    "ARCH_NAME": "x86_64",
                    "PLATFORM_OS": "Linux",
                    "PLATFORM_ARCH": "x86_64",
                },
            )
            output = result.stdout + result.stderr
            self.assertEqual(result.returncode, 2, output)
            self.assertIn("Bootstrap preflight (macOS Apple Silicon)", output)
            self.assertNotIn(
                "Interactive Launcher supports macOS Apple Silicon only", output
            )
            self.assertEqual(call_log.read_text().splitlines(), ["-s", "-m"])
            self.assertFalse((root / ".setup").exists())
            self.assertFalse((root / "tools/setup_cli/.venv").exists())

    def test_launcher_dry_run_is_rejected_before_bootstrap_preparation(self):
        with tempfile.TemporaryDirectory(prefix="launcher dry run ") as temp:
            root = Path(temp) / "repo"
            self._make_repository(root)
            wrapper = root / "tools/setup_cli/launch.sh"
            rejected = subprocess.run(
                ["/bin/bash", str(wrapper), "--dry-run"],
                cwd=temp,
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )
            help_precedence = subprocess.run(
                ["/bin/bash", str(wrapper), "--dry-run", "--help"],
                cwd=temp,
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )
            self.assertEqual(rejected.returncode, 2)
            self.assertIn("--dry-run is only supported", rejected.stderr)
            self.assertEqual(help_precedence.returncode, 0)
            self.assertIn("--help", help_precedence.stdout)
            self.assertFalse((root / ".setup").exists())
            self.assertFalse((root / "tools/setup_cli/.venv").exists())

    def test_public_setup_wrapper_anchors_repository_from_its_own_location(self):
        with tempfile.TemporaryDirectory(prefix="bootstrap wrapper repo ") as temp:
            base = Path(temp)
            root = base / "repo space;$(touch PWNED) 非ASCII"
            self._make_repository(root)
            wrapper = root / "tools/setup_cli/setup.sh"
            self._platform_script(root, "Darwin", "arm64")
            wrapper.write_text(SCRIPT.read_text(encoding="utf-8"), encoding="utf-8")
            caller = base / "unrelated caller cwd"
            caller.mkdir()
            isolated_path = base / "empty executable path"
            isolated_path.mkdir()
            bootstrap = wrapper.with_name("bootstrap.sh")
            source = bootstrap.read_text(encoding="utf-8")
            fixed_paths = (
                "for path_entry in /opt/homebrew/bin /usr/local/bin /usr/bin /bin "
                "/usr/sbin /sbin; do"
            )
            self.assertEqual(
                source.count(fixed_paths), 1, "Bootstrap fixed search block changed"
            )
            isolated_search = f"for path_entry in {shlex.quote(str(isolated_path))}; do"
            source = source.replace(fixed_paths, isolated_search)
            self.assertEqual(
                source.count(isolated_search), 1, "Bootstrap fallback isolation failed"
            )
            bootstrap.write_text(source, encoding="utf-8")
            self.assertEqual(list(isolated_path.iterdir()), [])
            for executable in ("uv", "python", "python3", "python3.13"):
                self.assertIsNone(shutil.which(executable, path=str(isolated_path)))
            result = subprocess.run(
                ["/bin/bash", str(wrapper), "--dry-run"],
                cwd=caller,
                env={**os.environ, "PATH": str(isolated_path)},
                capture_output=True,
                text=True,
                timeout=20,
                check=False,
            )
            output = result.stdout + result.stderr
            self.assertEqual(result.returncode, 2, output)
            self.assertRegex(
                output,
                r"Repository: (?:Validated|Structure checked; full manifest validation pending Python availability)",
            )
            self.assertFalse((root / ".setup").exists())
            self.assertFalse((root / "tools/setup_cli/.venv").exists())
            self.assertFalse(base.joinpath("PWNED").exists())

    def test_internal_dispatch_rejects_unknown_targets_and_injection(self):
        with tempfile.TemporaryDirectory(prefix="bootstrap target reject ") as temp:
            cwd = Path(temp)
            root = cwd / "repo"
            self._make_repository(root)
            bootstrap = root / "tools/setup_cli/bootstrap.sh"
            marker = cwd / "injected-command-ran"
            for args in (
                [f"launcher; touch {shlex.quote(str(marker))}"],
                ["--target", "setup_cli.launcher"],
                ["python:os.system('touch marker')"],
            ):
                with self.subTest(args=args):
                    result = subprocess.run(
                        ["/bin/bash", str(bootstrap), *args],
                        cwd=cwd,
                        env={**os.environ, "EMBAID_BOOTSTRAP_TARGET": "launcher"},
                        capture_output=True,
                        text=True,
                        timeout=5,
                        check=False,
                    )
                    self.assertEqual(
                        result.returncode, 2, result.stdout + result.stderr
                    )
                    self.assertFalse(marker.exists())
                    self.assertFalse((root / ".setup").exists())
                    self.assertFalse((root / "tools/setup_cli/.venv").exists())

            public_result = subprocess.run(
                [
                    "/bin/bash",
                    str(root / "tools/setup_cli/setup.sh"),
                    "--target",
                    "setup_cli.launcher",
                ],
                cwd=cwd,
                env={**os.environ, "EMBAID_BOOTSTRAP_TARGET": "launcher"},
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )
            self.assertEqual(
                public_result.returncode, 2, public_result.stdout + public_result.stderr
            )
            self.assertFalse((root / ".setup").exists())
            self.assertFalse((root / "tools/setup_cli/.venv").exists())
            self.assertFalse(marker.exists())

    def test_public_wrapper_fails_closed_for_missing_or_symlink_bootstrap(self):
        with tempfile.TemporaryDirectory(prefix="bootstrap wrapper trust ") as temp:
            root = Path(temp) / "repo"
            self._make_repository(root)
            wrapper = root / "tools/setup_cli/setup.sh"
            bootstrap = root / "tools/setup_cli/bootstrap.sh"
            bootstrap.unlink()
            for case in ("missing", "symlink"):
                with self.subTest(case=case):
                    if case == "symlink":
                        bootstrap.symlink_to(root / "package.json")
                    result = subprocess.run(
                        ["/bin/bash", str(wrapper), "--help"],
                        cwd=temp,
                        capture_output=True,
                        text=True,
                        timeout=5,
                        check=False,
                    )
                    self.assertEqual(
                        result.returncode, 1, result.stdout + result.stderr
                    )
                    self.assertIn(
                        "Shared Bootstrap is missing or unsafe", result.stderr
                    )
                    self.assertFalse((root / ".setup").exists())
                    self.assertFalse((root / "tools/setup_cli/.venv").exists())
                    if case == "symlink":
                        bootstrap.unlink()

    def test_internal_target_help_is_target_specific_and_side_effect_free(self):
        with tempfile.TemporaryDirectory(prefix="bootstrap target help ") as temp:
            root = Path(temp) / "repo"
            self._make_repository(root)
            bootstrap = root / "tools/setup_cli/bootstrap.sh"
            wizard = subprocess.run(
                ["/bin/bash", str(bootstrap), "wizard", "--help"],
                cwd=temp,
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )
            launcher = subprocess.run(
                ["/bin/bash", str(bootstrap), "launcher", "--help"],
                cwd=temp,
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )
            unknown = subprocess.run(
                ["/bin/bash", str(bootstrap), "unknown", "--help"],
                cwd=temp,
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )
            self.assertEqual(wizard.returncode, 0, wizard.stdout + wizard.stderr)
            self.assertIn("--mode quick|custom", wizard.stdout)
            self.assertNotIn("--no-browser", wizard.stdout)
            self.assertEqual(launcher.returncode, 0, launcher.stdout + launcher.stderr)
            self.assertIn("--no-browser", launcher.stdout)
            self.assertNotIn("--mode", launcher.stdout)
            self.assertIn("Usage: bash tools/setup_cli/launch.sh", launcher.stdout)
            self.assertIn("不自動開啟 Dashboard", launcher.stdout)
            self.assertEqual(unknown.returncode, 2, unknown.stdout + unknown.stderr)
            self.assertFalse((root / ".setup").exists())
            self.assertFalse((root / "tools/setup_cli/.venv").exists())

    def test_missing_launcher_entry_fails_after_supported_platform_probe(self):
        with tempfile.TemporaryDirectory(prefix="bootstrap launcher missing ") as temp:
            base = Path(temp)
            root = base / "repo"
            self._make_repository(root)
            (root / "tools/setup_cli/setup_cli/launcher.py").unlink()
            call_log = base / "uname calls"
            isolated_path = base / "empty executable path"
            isolated_path.mkdir()
            self._platform_script(
                root,
                "Darwin",
                "arm64",
                call_log=call_log,
                isolate_path_dir=isolated_path,
            )
            result = subprocess.run(
                ["/bin/bash", str(root / "tools/setup_cli/bootstrap.sh"), "launcher"],
                cwd=base,
                env={**os.environ, "PATH": str(isolated_path)},
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )
            output = result.stdout + result.stderr
            self.assertEqual(result.returncode, 2, output)
            self.assertIn("CLI entry is unavailable", output)
            self.assertEqual(call_log.read_text().splitlines(), ["-s", "-m"])
            self.assertFalse((root / ".setup").exists())
            self.assertFalse((root / "tools/setup_cli/.venv").exists())

    def test_linux_launcher_is_rejected_before_bootstrap_mutation(self):
        with tempfile.TemporaryDirectory(prefix="bootstrap linux launcher ") as temp:
            root = Path(temp) / "repo"
            self._make_repository(root)
            call_log = Path(temp) / "uname calls"
            self._platform_script(root, "Linux", "x86_64", call_log=call_log)
            sentinel = _install_fixture_curl_sentinel(root, Path(temp))
            result = subprocess.run(
                [
                    "/bin/bash",
                    str(root / "tools/setup_cli/bootstrap.sh"),
                    "launcher",
                    "--lang",
                    "en",
                ],
                cwd=temp,
                env={
                    **os.environ,
                    "OS_NAME": "Darwin",
                    "ARCH_NAME": "arm64",
                    "PLATFORM_OS": "Darwin",
                    "PLATFORM_ARCH": "arm64",
                },
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )
            output = result.stdout + result.stderr
            self.assertEqual(result.returncode, 2, output)
            self.assertIn(
                "Interactive Launcher supports macOS Apple Silicon only", output
            )
            self.assertFalse((root / ".setup").exists())
            self.assertFalse((root / "tools/setup_cli/.venv").exists())
            self.assertFalse(sentinel.exists())
            self.assertEqual(call_log.read_text().splitlines(), ["-s", "-m"])

    def test_public_launcher_rejects_linux_before_bootstrap_or_runtime(self):
        with tempfile.TemporaryDirectory(prefix="public linux launcher ") as temp:
            root = Path(temp) / "repo"
            self._make_repository(root)
            call_log = Path(temp) / "uname calls"
            self._platform_script(root, "Linux", "x86_64", call_log=call_log)
            sentinel = _install_fixture_curl_sentinel(root, Path(temp))
            wrapper = root / "tools/setup_cli/launch.sh"
            result = subprocess.run(
                ["/bin/bash", str(wrapper), "--lang", "en"],
                cwd=temp,
                env={
                    **os.environ,
                    "OS_NAME": "Darwin",
                    "ARCH_NAME": "arm64",
                    "PLATFORM_OS": "Darwin",
                    "PLATFORM_ARCH": "arm64",
                },
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )
            output = result.stdout + result.stderr
            self.assertEqual(result.returncode, 2, output)
            self.assertIn(
                "Interactive Launcher supports macOS Apple Silicon only", output
            )
            self.assertNotIn("Starting the Launcher", output)
            self.assertFalse((root / ".setup").exists())
            self.assertFalse((root / "tools/setup_cli/.venv").exists())
            self.assertFalse(sentinel.exists())
            self.assertEqual(call_log.read_text().splitlines(), ["-s", "-m"])

    def test_wizard_keeps_repository_validation_before_platform_probe(self):
        with tempfile.TemporaryDirectory(prefix="wizard validation order ") as temp:
            base = Path(temp)
            root = base / "repo"
            self._make_repository(root)
            call_log = base / "uname calls"
            self._platform_script(root, "Darwin", "arm64", call_log=call_log)
            (root / "tools/setup_cli/uv.lock").unlink()
            result = subprocess.run(
                [
                    "/bin/bash",
                    str(root / "tools/setup_cli/setup.sh"),
                    "--dry-run",
                ],
                cwd=base,
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )
            output = result.stdout + result.stderr
            self.assertEqual(result.returncode, 1, output)
            self.assertIn("manifest or CLI lockfile is missing or unsafe", output)
            self.assertFalse(call_log.exists())
            self.assertFalse((root / ".setup").exists())

    def test_wizard_uses_one_platform_probe_on_macos(self):
        with tempfile.TemporaryDirectory(prefix="wizard platform probe ") as temp:
            base = Path(temp)
            root = base / "repo"
            self._make_repository(root)
            call_log = base / "uname calls"
            isolated_path = base / "empty executable path"
            isolated_path.mkdir()
            self._platform_script(
                root,
                "Darwin",
                "arm64",
                call_log=call_log,
                isolate_path_dir=isolated_path,
            )
            result = subprocess.run(
                [
                    "/bin/bash",
                    str(root / "tools/setup_cli/setup.sh"),
                    "--dry-run",
                ],
                cwd=base,
                env={**os.environ, "PATH": str(isolated_path)},
                capture_output=True,
                text=True,
                timeout=10,
                check=False,
            )
            output = result.stdout + result.stderr
            self.assertEqual(result.returncode, 2, output)
            self.assertIn("Bootstrap preflight (macOS Apple Silicon)", output)
            self.assertEqual(call_log.read_text().splitlines(), ["-s", "-m"])
            self.assertFalse((root / ".setup").exists())
            self.assertFalse((root / "tools/setup_cli/.venv").exists())

    def test_wizard_keeps_supported_linux_dry_run_profile(self):
        with tempfile.TemporaryDirectory(prefix="wizard linux platform probe ") as temp:
            base = Path(temp)
            root = base / "repo"
            self._make_repository(root)
            call_log = base / "uname calls"
            isolated_path = base / "empty executable path"
            isolated_path.mkdir()
            self._linux_platform_script(
                root, call_log=call_log, isolate_path_dir=isolated_path
            )
            result = subprocess.run(
                [
                    "/bin/bash",
                    str(root / "tools/setup_cli/setup.sh"),
                    "--dry-run",
                ],
                cwd=base,
                env={
                    **os.environ,
                    "PATH": str(isolated_path),
                    "WSL_DISTRO_NAME": "",
                    "WSL_INTEROP": "",
                },
                capture_output=True,
                text=True,
                timeout=10,
                check=False,
            )
            output = result.stdout + result.stderr
            self.assertEqual(result.returncode, 2, output)
            self.assertIn("Bootstrap preflight (Linux (ubuntu 24.04, x86_64))", output)
            self.assertEqual(call_log.read_text().splitlines(), ["-s", "-m", "-r"])
            self.assertFalse((root / ".setup").exists())
            self.assertFalse((root / "tools/setup_cli/.venv").exists())

    def test_fake_curl_positive_control_creates_sentinel(self):
        with tempfile.TemporaryDirectory(prefix="fake curl positive control ") as temp:
            fake_curl, sentinel = _make_fake_curl_with_sentinel(Path(temp))
            result = subprocess.run(
                [str(fake_curl)],
                cwd=temp,
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )
            self.assertEqual(result.returncode, 97, result.stdout + result.stderr)
            self.assertTrue(sentinel.is_file())

    def test_help_output_failure_does_not_return_success(self):
        with tempfile.TemporaryDirectory(prefix="bootstrap help output ") as temporary:
            root = Path(temporary) / "repo"
            self._make_repository(root)
            source = (root / "tools/setup_cli/bootstrap.sh").read_text(encoding="utf-8")
            failing_cat = root / "failing-cat"
            failing_cat.write_text("#!/bin/sh\nexit 23\n", encoding="utf-8")
            failing_cat.chmod(0o755)
            script = root / "tools/setup_cli/bootstrap.sh"
            script.write_text(
                source.replace("/bin/cat", str(failing_cat)), encoding="utf-8"
            )
            result = subprocess.run(
                ["/bin/bash", str(script), "wizard", "--help"],
                cwd=temporary,
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )
            self.assertEqual(result.returncode, 1)

    def test_invalid_arguments_are_rejected_without_shell_evaluation(self):
        with tempfile.TemporaryDirectory(prefix="bootstrap invalid ") as temporary:
            marker = Path(temporary) / "should-not-exist"
            payload = f"quick;touch {marker}"
            result = subprocess.run(
                ["/bin/bash", str(SCRIPT), "--mode", payload],
                cwd=temporary,
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )
            self.assertEqual(result.returncode, 2)
            self.assertFalse(marker.exists())

    @macos_bootstrap_contract
    def test_dry_run_from_path_with_spaces_is_read_only(self):
        with tempfile.TemporaryDirectory(prefix="bootstrap source ") as temporary:
            root = Path(temporary) / "EmbAId Agent copy"
            self._make_repository(root)
            unrelated_cwd = Path(temporary) / "caller cwd"
            unrelated_cwd.mkdir()
            self._platform_script(root, "Darwin", "arm64")
            self._fake_uv(root)
            home = Path(temporary) / "synthetic home"
            home.mkdir()
            external = Path(temporary) / "external state"
            external.mkdir()
            external_before = self._tree_snapshot(external)
            before = self._tree_snapshot(root)

            result = subprocess.run(
                [
                    "/bin/bash",
                    str(root / "tools/setup_cli/setup.sh"),
                    "--dry-run",
                    "--lang",
                    "en",
                    "--mode",
                    "quick",
                ],
                cwd=unrelated_cwd,
                env={
                    **os.environ,
                    "HOME": str(home),
                    "PATH": f"{root / '.setup/bootstrap-uv'}:{BASE_PYTHON.parent}:/usr/bin:/bin",
                    "UV_PROJECT_ENVIRONMENT": str(external / "wrong-venv"),
                    "VIRTUAL_ENV": str(external / "wrong-active-venv"),
                },
                capture_output=True,
                text=True,
                timeout=20,
                check=False,
            )
            self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
            self.assertEqual(self._tree_snapshot(root), before)
            self.assertEqual(self._tree_snapshot(external), external_before)
            self.assertFalse((home / ".cache").exists())

    @macos_bootstrap_contract
    def test_non_tty_installation_is_incomplete_without_mutation(self):
        with tempfile.TemporaryDirectory(prefix="bootstrap non tty ") as temporary:
            base = Path(temporary)
            root = base / "repo"
            self._make_repository(root)
            self._platform_script(root, "Darwin", "arm64")
            python_bin = base / "bin"
            python_bin.mkdir()
            fake_python = base / "python3.13"
            self._write_fake_managed_python(fake_python, fake_python)
            (python_bin / "python3.13").symlink_to(fake_python)
            (python_bin / "python3").symlink_to(fake_python)
            before = self._tree_snapshot(root)
            result = subprocess.run(
                [
                    "/bin/bash",
                    str(root / "tools/setup_cli/setup.sh"),
                    "--mode",
                    "quick",
                ],
                cwd=base,
                env={**os.environ, "PATH": f"{python_bin}:/usr/bin:/bin"},
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )
            self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
            self.assertIn("interactive terminal", result.stdout + result.stderr)
            self.assertEqual(self._tree_snapshot(root), before)

    @macos_bootstrap_contract
    def test_sigint_at_bootstrap_authorization_prompt_is_not_approval(self):
        with tempfile.TemporaryDirectory(
            prefix="bootstrap prompt interrupt "
        ) as temporary:
            base = Path(temporary)
            root = base / "repo"
            self._make_repository(root)
            self._platform_script(root, "Darwin", "arm64")
            self._fake_uv(root)
            fake_bin = base / "fake-bin"
            fake_bin.mkdir()
            fake_python = base / "python3.13"
            self._write_fake_managed_python(fake_python, fake_python)
            (fake_bin / "python3.13").symlink_to(fake_python)
            (fake_bin / "python3").symlink_to(fake_python)
            home = base / "home"
            home.mkdir()
            before = self._tree_snapshot(root)
            result = self._run_tty_until_text(
                root / "tools/setup_cli/setup.sh",
                ["--mode", "quick"],
                env={
                    **os.environ,
                    "PATH": f"{fake_bin}:{root / '.setup/bootstrap-uv'}:/usr/bin:/bin",
                    "HOME": str(home),
                },
                text="Approve this Bootstrap plan?",
                timeout=15,
            )
            self.assertEqual(result.returncode, 130, result.stdout + result.stderr)
            self.assertEqual(self._tree_snapshot(root), before)

    @macos_bootstrap_contract
    def test_sigterm_at_bootstrap_authorization_prompt_preserves_status(self):
        with tempfile.TemporaryDirectory(
            prefix="bootstrap prompt terminate "
        ) as temporary:
            base = Path(temporary)
            root = base / "repo"
            self._make_repository(root)
            self._platform_script(root, "Darwin", "arm64")
            fake_bin = base / "fake-bin"
            fake_bin.mkdir()
            fake_python = base / "python3.13"
            self._write_fake_managed_python(fake_python, fake_python)
            for name in ("python3", "python3.13"):
                (fake_bin / name).symlink_to(fake_python)
            home = base / "home"
            home.mkdir()
            result = self._run_tty_until_text(
                root / "tools/setup_cli/setup.sh",
                ["--mode", "quick"],
                env={
                    **os.environ,
                    "PATH": f"{fake_bin}:/usr/bin:/bin",
                    "HOME": str(home),
                },
                text="Approve this Bootstrap plan?",
                timeout=15,
                signal_number=signal.SIGTERM,
            )
            self.assertEqual(result.returncode, 143, result.stdout + result.stderr)

    @macos_bootstrap_contract
    def test_authorization_prompt_waits_over_five_seconds_then_accepts(self):
        with tempfile.TemporaryDirectory(prefix="bootstrap prompt wait ") as temporary:
            _, root, env, before = self._authorization_prompt_fixture(Path(temporary))
            result = self._run_tty_interaction(
                root / "tools/setup_cli/setup.sh",
                ["--mode", "quick"],
                env=env,
                interactions=[
                    ("Approve this Bootstrap plan?", [(5.2, "y\n")]),
                    (
                        "Synchronize the locked CLI dependencies",
                        [(0, "n\n")],
                    ),
                ],
                timeout=15,
            )
            self.assertEqual(result.returncode, 130, result.stdout + result.stderr)
            self.assertIn("Synchronize the locked CLI dependencies", result.stdout)
            self.assertEqual(self._tree_snapshot(root), before)

    @macos_bootstrap_contract
    def test_authorization_prompt_preserves_slow_input_across_timeout_boundary(self):
        with tempfile.TemporaryDirectory(prefix="bootstrap prompt slow ") as temporary:
            _, root, env, before = self._authorization_prompt_fixture(Path(temporary))
            result = self._run_tty_interaction(
                root / "tools/setup_cli/setup.sh",
                ["--mode", "quick"],
                env=env,
                interactions=[
                    ("Approve this Bootstrap plan?", [(0, "y"), (1.4, "es\n")]),
                    (
                        "Synchronize the locked CLI dependencies",
                        [(0, "n\n")],
                    ),
                ],
                timeout=12,
            )
            self.assertEqual(result.returncode, 130, result.stdout + result.stderr)
            self.assertIn("Synchronize the locked CLI dependencies", result.stdout)
            self.assertEqual(self._tree_snapshot(root), before)

    @macos_bootstrap_contract
    def test_delayed_decline_and_blank_answer_are_not_authorization(self):
        # One read timeout is enough to exercise delayed refusal. The approval
        # scenario above separately waits more than five seconds in the real TTY.
        for answer, delay in (("n\n", 1.4), ("\n", 0)):
            with (
                self.subTest(answer=repr(answer)),
                tempfile.TemporaryDirectory(
                    prefix="bootstrap prompt decline "
                ) as temporary,
            ):
                _, root, env, before = self._authorization_prompt_fixture(
                    Path(temporary)
                )
                result = self._run_tty_interaction(
                    root / "tools/setup_cli/setup.sh",
                    ["--mode", "quick"],
                    env=env,
                    interactions=[("Approve this Bootstrap plan?", [(delay, answer)])],
                    timeout=12,
                )
                self.assertEqual(result.returncode, 130, result.stdout + result.stderr)
                self.assertNotIn(
                    "Synchronize the locked CLI dependencies", result.stdout
                )
                self.assertEqual(self._tree_snapshot(root), before)

    @macos_bootstrap_contract
    def test_authorization_prompt_eof_cancels_without_waiting_or_mutation(self):
        with tempfile.TemporaryDirectory(prefix="bootstrap prompt eof ") as temporary:
            _, root, env, before = self._authorization_prompt_fixture(Path(temporary))
            result = self._run_tty_interaction(
                root / "tools/setup_cli/setup.sh",
                ["--mode", "quick"],
                env=env,
                interactions=[("Approve this Bootstrap plan?", [(0, "\x04")])],
                timeout=5,
            )
            self.assertEqual(result.returncode, 130, result.stdout + result.stderr)
            self.assertEqual(self._tree_snapshot(root), before)

    @macos_bootstrap_contract
    def test_target_source_change_during_authorization_blocks_preparation(self):
        for change in ("remove", "symlink"):
            with (
                self.subTest(change=change),
                tempfile.TemporaryDirectory(
                    prefix="bootstrap target authorization "
                ) as temporary,
            ):
                base, root, env, _ = self._authorization_prompt_fixture(Path(temporary))
                target = root / "tools/setup_cli/setup_cli/wizard.py"
                process, master = _start_tty_process(
                    root / "tools/setup_cli/setup.sh", ["--mode", "quick"], env
                )
                output = bytearray()
                deadline = time.monotonic() + 20

                def wait_for(
                    prompt: str,
                    *,
                    output=output,
                    deadline=deadline,
                    master=master,
                    process=process,
                ) -> None:
                    needle = prompt.encode()
                    while needle not in output:
                        remaining = deadline - time.monotonic()
                        if remaining <= 0:
                            raise TimeoutError(
                                f"Bootstrap prompt did not appear: {prompt}"
                            )
                        readable, _, _ = select.select(
                            [master], [], [], min(0.1, remaining)
                        )
                        if readable:
                            try:
                                chunk = os.read(master, 4096)
                            except (BlockingIOError, OSError):
                                break
                            if not chunk:
                                break
                            output.extend(chunk)
                        if process.poll() is not None:
                            break
                    if needle not in output:
                        raise AssertionError(
                            f"Bootstrap exited before prompt {prompt}: "
                            + output.decode(errors="replace")
                        )

                try:
                    wait_for("Approve this Bootstrap plan?")
                    os.write(master, b"y\n")
                    wait_for("Synchronize the locked CLI dependencies")
                    if change == "remove":
                        target.unlink()
                    else:
                        target.unlink()
                        target.symlink_to(target.with_name("doctor.py"))
                    os.write(master, b"y\n")
                    while process.poll() is None:
                        remaining = deadline - time.monotonic()
                        if remaining <= 0:
                            raise TimeoutError(
                                "Bootstrap did not stop after target source changed"
                            )
                        readable, _, _ = select.select(
                            [master], [], [], min(0.1, remaining)
                        )
                        if readable:
                            try:
                                chunk = os.read(master, 4096)
                            except (BlockingIOError, OSError):
                                break
                            if not chunk:
                                break
                            output.extend(chunk)
                    returncode = process.wait(timeout=2)
                finally:
                    try:
                        _cleanup_test_group_preserving_error(process)
                    finally:
                        _close_tty_master(master)

                self.assertEqual(returncode, 2, output.decode(errors="replace"))
                self.assertIn("changed during authorization", output.decode())
                uv_calls = base / "repo-uv-calls.txt"
                calls = uv_calls.read_text(encoding="utf-8")
                self.assertNotIn("python install 3.13", calls)
                self.assertNotIn("sync --project", calls)
                self.assertFalse((root / "tools/setup_cli/.venv").exists())

    @macos_bootstrap_contract
    def test_cli_venv_symlink_to_api_venv_is_rejected(self):
        with tempfile.TemporaryDirectory(prefix="bootstrap venv ") as temporary:
            root = Path(temporary) / "repo"
            self._make_repository(root)
            api_venv = root / "apps/api/.venv"
            api_venv.mkdir(parents=True)
            cli_venv = root / "tools/setup_cli/.venv"
            cli_venv.symlink_to(api_venv, target_is_directory=True)

            result = subprocess.run(
                ["/bin/bash", str(root / "tools/setup_cli/setup.sh"), "--dry-run"],
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )
            self.assertEqual(result.returncode, 1)
            self.assertIn(
                "virtual environment path is unsafe", result.stdout + result.stderr
            )
            self.assertTrue(api_venv.is_dir())
            self.assertEqual(list(api_venv.iterdir()), [])

    @macos_bootstrap_contract
    def test_malformed_repository_manifests_are_rejected_before_sync(self):
        for filename, content in (
            ("package.json", '{"name": "embaid-agent",'),
            ("apps/api/pyproject.toml", '[project\nname = "embaid-api"\n'),
            ("tools/setup_cli/pyproject.toml", "not valid = [toml\n"),
        ):
            with (
                self.subTest(filename=filename),
                tempfile.TemporaryDirectory(prefix="bootstrap malformed ") as temporary,
            ):
                base = Path(temporary)
                root = base / "repo"
                self._make_repository(root)
                self._platform_script(root, "Darwin", "arm64")
                (root / filename).write_text(content, encoding="utf-8")
                fake_bin = base / "bin"
                fake_bin.mkdir()
                (fake_bin / "python3.13").symlink_to(BASE_PYTHON)
                self._fake_uv(root)
                result = subprocess.run(
                    ["/bin/bash", str(root / "tools/setup_cli/setup.sh"), "--dry-run"],
                    cwd=base,
                    env={
                        **os.environ,
                        "PATH": f"{BASE_PYTHON.parent}:{fake_bin}",
                    },
                    capture_output=True,
                    text=True,
                    timeout=20,
                    check=False,
                )
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertIn("manifests are invalid", result.stdout + result.stderr)
                self.assertFalse((root / "tools/setup_cli/.venv").exists())

    def test_unsupported_platform_and_probe_failure_do_not_mutate(self):
        for system, machine, exit_status in (
            ("Linux", "aarch64", 2),
            ("Darwin", "x86_64", 2),
            ("", "", 1),
        ):
            with (
                self.subTest(system=system, machine=machine),
                tempfile.TemporaryDirectory(prefix="bootstrap platform ") as temporary,
            ):
                base = Path(temporary)
                root = base / "repo"
                self._make_repository(root)
                self._platform_script(root, system, machine)
                before = self._tree_snapshot(root)
                result = subprocess.run(
                    ["/bin/bash", str(root / "tools/setup_cli/setup.sh"), "--dry-run"],
                    cwd=base,
                    capture_output=True,
                    text=True,
                    timeout=5,
                    check=False,
                )
                self.assertEqual(
                    result.returncode, exit_status, result.stdout + result.stderr
                )
                self.assertEqual(self._tree_snapshot(root), before)

    @macos_bootstrap_contract
    def test_cli_venv_internal_write_symlinks_are_rejected(self):
        with tempfile.TemporaryDirectory(
            prefix="bootstrap venv internal path "
        ) as probe_directory:
            probe_root = Path(probe_directory) / "repo"
            self._make_repository(probe_root)
            self._platform_script(probe_root, "Darwin", "arm64")
            self._fake_uv(probe_root)
            probe_venv = probe_root / "tools/setup_cli/.venv"
            subprocess.run(
                [sys.executable, "-m", "venv", "--without-pip", str(probe_venv)],
                check=True,
                timeout=20,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            purelib = subprocess.check_output(
                [
                    str(probe_venv / "bin/python"),
                    "-I",
                    "-c",
                    "import sysconfig; print(sysconfig.get_path('purelib'))",
                ],
                text=True,
                timeout=5,
            ).strip()
            site_packages_relative = (
                Path(purelib).resolve().relative_to(probe_venv.resolve())
            )
            valid_layout = subprocess.run(
                [
                    "/bin/bash",
                    str(probe_root / "tools/setup_cli/setup.sh"),
                    "--lang",
                    "en",
                    "--dry-run",
                ],
                cwd=probe_root,
                capture_output=True,
                text=True,
                timeout=10,
                check=False,
            )
            self.assertEqual(
                valid_layout.returncode, 2, valid_layout.stdout + valid_layout.stderr
            )
            self.assertIn(
                "CLI environment and locked dependencies: Require preparation",
                valid_layout.stdout,
            )

        for relative in (Path("bin"), Path("lib"), site_packages_relative):
            with (
                self.subTest(relative=str(relative)),
                tempfile.TemporaryDirectory(
                    prefix="bootstrap venv internal "
                ) as temporary,
            ):
                base = Path(temporary)
                root = base / "repo"
                self._make_repository(root)
                self._platform_script(root, "Darwin", "arm64")
                venv_path = root / "tools/setup_cli/.venv"
                subprocess.run(
                    [sys.executable, "-m", "venv", "--without-pip", str(venv_path)],
                    check=True,
                    timeout=20,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
                target = venv_path / relative
                outside = base / "outside"
                outside.mkdir()
                target.parent.mkdir(parents=True, exist_ok=True)
                if target.exists():
                    if target.is_dir() and not target.is_symlink():
                        shutil.rmtree(target)
                    else:
                        target.unlink()
                target.symlink_to(outside, target_is_directory=True)
                before_outside = self._tree_snapshot(outside)
                result = subprocess.run(
                    [
                        "/bin/bash",
                        str(root / "tools/setup_cli/setup.sh"),
                        "--lang",
                        "en",
                        "--dry-run",
                    ],
                    cwd=base,
                    capture_output=True,
                    text=True,
                    timeout=10,
                    check=False,
                )
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                expected = (
                    "CLI virtual environment bin directory is unsafe"
                    if relative == Path("bin")
                    else "CLI virtual environment identity is unsafe"
                )
                self.assertIn(expected, result.stdout + result.stderr)
                self.assertEqual(self._tree_snapshot(outside), before_outside)

    def _isolate_python_fallback_fixture(
        self, script: Path, fake_bin: Path, runner_bin: Path
    ) -> Path:
        """Control the production fixed-path fallback without changing production."""
        bootstrap = script.with_name("bootstrap.sh")
        source = bootstrap.read_text(encoding="utf-8")
        fixed_paths = (
            "for path_entry in /opt/homebrew/bin /usr/local/bin /usr/bin /bin "
            "/usr/sbin /sbin; do"
        )
        self.assertEqual(source.count(fixed_paths), 1, "fixed search block changed")
        decoy_marker = runner_bin.parent / "fixed-python-candidate-selected"
        runner_bin.mkdir()
        decoy = runner_bin / "python3.13"
        decoy.write_text(
            f"#!/bin/sh\nprintf selected > {shlex.quote(str(decoy_marker))}\nexit 91\n",
            encoding="utf-8",
        )
        decoy.chmod(0o755)
        shim = fake_bin / "python3"
        self.assertTrue(shim.is_file(), "expected controlled shim fixture")
        preferred = fake_bin / "python3.13"
        if preferred.exists() or preferred.is_symlink():
            preferred.unlink()
        preferred.symlink_to(shim)
        isolated_paths = f"for path_entry in {shlex.quote(str(runner_bin))}; do"
        source = source.replace(fixed_paths, isolated_paths)
        self.assertEqual(source.count(isolated_paths), 1, "fixture isolation failed")
        bootstrap.write_text(source, encoding="utf-8")
        return decoy_marker

    @macos_bootstrap_contract
    def test_safe_tool_search_preserves_caller_order_and_excludes_cwd_entries(self):
        with tempfile.TemporaryDirectory(prefix="bootstrap path order ") as temporary:
            base = Path(temporary)
            root = base / "repo"
            self._make_repository(root)
            self._platform_script(root, "Darwin", "arm64")
            first = base / "first"
            second = base / "second"
            first.mkdir()
            second.mkdir()
            log = base / "selected-uv"
            self._write_uv(first / "uv", base / "cwd-uv")
            self._write_uv(second / "uv", log)
            result = subprocess.run(
                ["/bin/bash", str(root / "tools/setup_cli/setup.sh"), "--dry-run"],
                cwd=first,
                env={**os.environ, "PATH": f":{first}:{second}:relative"},
                capture_output=True,
                text=True,
                timeout=20,
                check=False,
            )
            # The cwd entry is discarded, so `uv` comes from the next safe entry.
            self.assertNotEqual(result.returncode, 1, result.stdout + result.stderr)
            self.assertTrue(log.exists(), result.stdout + result.stderr)
            self.assertFalse((base / "cwd-uv").exists())

    @macos_bootstrap_contract
    def test_existing_cli_handoff_does_not_require_uv_or_import_from_cwd(self):
        with tempfile.TemporaryDirectory(prefix="bootstrap ready cli ") as temporary:
            base = Path(temporary)
            root = base / "repo space;$(touch PWNED) 非ASCII"
            self._make_repository(root)
            self._platform_script(root, "Darwin", "arm64")
            self._fake_uv(root)
            venv_path = root / "tools/setup_cli/.venv"
            subprocess.run(
                [sys.executable, "-m", "venv", "--without-pip", str(venv_path)],
                check=True,
                timeout=20,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            site = (
                venv_path
                / "lib"
                / f"python{sys.version_info.major}.{sys.version_info.minor}"
                / "site-packages"
            )
            shutil.copytree(
                REPOSITORY_ROOT / "tools/setup_cli/setup_cli", site / "setup_cli"
            )
            rich = site / "rich"
            rich.mkdir()
            (rich / "__init__.py").write_text("", encoding="utf-8")
            (rich / "console.py").write_text(
                "class Console:\n    def __init__(self, **kwargs): pass\n",
                encoding="utf-8",
            )
            (site / "setup_cli/doctor.py").write_text(
                '"""Test Doctor stub."""\n', encoding="utf-8"
            )
            (site / "setup_cli/wizard.py").write_text(
                "if __name__ == '__main__':\n    raise SystemExit(23)\n",
                encoding="utf-8",
            )
            (root / "tools/setup_cli/setup_cli/launcher.py").write_text(
                '"""Test Launcher stub."""\n', encoding="utf-8"
            )
            (site / "setup_cli/launcher.py").write_text(
                '"""Test Launcher stub."""\n', encoding="utf-8"
            )
            fake_bin = base / "fake-bin"
            fake_bin.mkdir()
            uv_log = base / "uv-should-not-run.txt"
            fake_uv = fake_bin / "uv"
            fake_uv.write_text(
                "#!/bin/sh\n"
                f"printf '%s\\n' called > '{uv_log}'\n"
                "echo 'uv incompatible'\nexit 90\n",
                encoding="utf-8",
            )
            fake_uv.chmod(0o755)
            log = base / "handoff.txt"
            launcher_log = base / "launcher-argv.txt"
            fake_python = venv_path / "bin/python"
            fake_python.unlink()
            fake_python.write_text(
                "#!/bin/sh\n"
                'case "$*" in\n'
                f"  *'getattr(sys, \"_base_executable\", \"\")'*) echo '{BASE_PYTHON.resolve()}' ;;\n"
                "  *'import os,platform,sys; p=os.path.abspath'*) echo valid ;;\n"
                f"  *'import sysconfig;'*) echo '{site}' ;;\n"
                "  *'from setup_cli.installation.bootstrap'*) echo ready ;;\n"
                "  *'from setup_cli.wizard_orchestrator'*) echo valid:synthetic ;;\n"
                f'  *\'-m setup_cli.wizard\'*) printf \'%s\\nPATH=%s\\nBASE=%s\\nIDENTITY=%s\\n\' "$*" "$PATH" "$EMBAID_SETUP_API_BASE_PYTHON" "$EMBAID_SETUP_API_BASE_PYTHON_IDENTITY" > \'{log}\'; exit 23 ;;\n'
                f"  *'-m setup_cli.launcher'*) printf '%s\\n' \"$@\" > '{launcher_log}'; exit 24 ;;\n"
                "  *) exit 91 ;;\n"
                "esac\n",
                encoding="utf-8",
            )
            fake_python.chmod(0o755)
            malicious_cwd = base / "attacker"
            (malicious_cwd / "setup_cli").mkdir(parents=True)
            (malicious_cwd / "setup_cli/__init__.py").write_text(
                "raise RuntimeError('must not import')\n", encoding="utf-8"
            )
            result = subprocess.run(
                [
                    "/bin/bash",
                    str(root / "tools/setup_cli/setup.sh"),
                    "--mode",
                    "quick",
                ],
                cwd=malicious_cwd,
                env={
                    **os.environ,
                    "PATH": f"{fake_bin}:/usr/bin:/bin",
                    "PYTHONPATH": str(malicious_cwd),
                    "EMBAID_BOOTSTRAP_TARGET": "launcher",
                },
                capture_output=True,
                text=True,
                timeout=10,
                check=False,
            )
            self.assertEqual(result.returncode, 23, result.stdout + result.stderr)
            handoff = log.read_text(encoding="utf-8")
            self.assertIn("-I -B -m setup_cli.wizard", handoff)
            self.assertIn("--mode quick", handoff)
            self.assertIn("--root", handoff)
            self.assertIn(str(root / ".setup/bootstrap-uv"), handoff)
            self.assertIn(f"BASE={BASE_PYTHON.resolve()}", handoff)
            identity_lines = [
                line for line in handoff.split("IDENTITY=", 1)[1].splitlines() if line
            ]
            self.assertEqual(len(identity_lines), 2)
            self.assertFalse(uv_log.exists())

            launcher_result = subprocess.run(
                [
                    "/bin/bash",
                    str(root / "tools/setup_cli/bootstrap.sh"),
                    "launcher",
                    "--no-browser",
                    "--lang",
                    "zh-TW",
                ],
                cwd=malicious_cwd,
                env={
                    **os.environ,
                    "PATH": f"{fake_bin}:/usr/bin:/bin",
                    "PYTHONPATH": str(malicious_cwd),
                },
                capture_output=True,
                text=True,
                timeout=10,
                check=False,
            )
            self.assertEqual(
                launcher_result.returncode,
                24,
                launcher_result.stdout + launcher_result.stderr,
            )
            self.assertEqual(
                launcher_log.read_text(encoding="utf-8").splitlines(),
                [
                    "-I",
                    "-B",
                    "-m",
                    "setup_cli.launcher",
                    "--root",
                    str(root.resolve()),
                    "--no-browser",
                    "--lang",
                    "zh-TW",
                ],
            )
            self.assertFalse(base.joinpath("PWNED").exists())

    @macos_bootstrap_contract
    def test_existing_cli_handoff_uses_verified_apple_runtime_and_identity(self):
        with tempfile.TemporaryDirectory(
            prefix="bootstrap cli shim handoff "
        ) as temporary:
            base = Path(temporary)
            root = base / "repo"
            self._make_repository(root)
            self._platform_script(root, "Darwin", "arm64")
            self._fake_uv(root)
            venv_path = root / "tools/setup_cli/.venv"
            subprocess.run(
                [sys.executable, "-m", "venv", "--without-pip", str(venv_path)],
                check=True,
                timeout=20,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            site = (
                venv_path
                / "lib"
                / f"python{sys.version_info.major}.{sys.version_info.minor}"
                / "site-packages"
            )
            shutil.copytree(
                REPOSITORY_ROOT / "tools/setup_cli/setup_cli", site / "setup_cli"
            )
            rich = site / "rich"
            rich.mkdir()
            (rich / "__init__.py").write_text("", encoding="utf-8")
            (rich / "console.py").write_text(
                "class Console:\n    def __init__(self, **kwargs): pass\n",
                encoding="utf-8",
            )
            (site / "setup_cli/doctor.py").write_text(
                '"""Test Doctor stub."""\n', encoding="utf-8"
            )
            (site / "setup_cli/wizard.py").write_text(
                "if __name__ == '__main__':\n    raise SystemExit(23)\n",
                encoding="utf-8",
            )

            fake_bin = base / "fake bin"
            fake_bin.mkdir()
            developer_dir = base / "Developer Tools"
            clt_python_link = developer_dir / "usr" / "bin" / "python3"
            clt_python = (
                developer_dir
                / "Library"
                / "Frameworks"
                / "Python3.framework"
                / "Versions"
                / "3.13"
                / "bin"
                / "python3"
            )
            clt_python.parent.mkdir(parents=True)
            self._write_fake_managed_python(clt_python, clt_python)
            clt_python_link.parent.mkdir(parents=True)
            clt_python_link.symlink_to(
                Path(
                    "../../Library/Frameworks/Python3.framework/Versions/3.13/"
                    "bin/python3"
                )
            )
            expected_runtime = clt_python.resolve()
            shim = fake_bin / "python3"
            shim.write_text(
                "#!/bin/sh\n"
                'case "$*" in\n'
                "  *'print(\"%d.%d.%d\"'*) printf '3.13.9\\n%s\\n%s\\n%s\\narm64\\n__EMBAID_PYTHON_PROBE_END__\\n' "
                f"{shlex.quote(str(expected_runtime))} "
                f"{shlex.quote(str(clt_python.parent.parent))} "
                f"{shlex.quote(str(clt_python.parent.parent))} ;;\n"
                "  *) exit 92 ;;\n"
                "esac\n",
                encoding="utf-8",
            )
            shim.chmod(0o755)
            xcode_select = fake_bin / "xcode-select"
            xcode_calls = base / "xcode-select-calls"
            xcode_select.write_text(
                "#!/bin/sh\nprintf '%s\\n' \"$*\" >> "
                f"{shlex.quote(str(xcode_calls))}\nprintf '%s\\n' "
                + shlex.quote(str(developer_dir))
                + "\n",
                encoding="utf-8",
            )
            xcode_select.chmod(0o755)

            handoff_log = base / "handoff.txt"
            cli_python = venv_path / "bin/python"
            cli_python.unlink()
            cli_python.write_text(
                "#!/bin/sh\n"
                'case "$*" in\n'
                f"  *'getattr(sys, \"_base_executable\", \"\")'*) echo '{shim}' ;;\n"
                "  *'import os,platform,sys; p=os.path.abspath'*) echo valid ;;\n"
                f"  *'import sysconfig;'*) echo '{site}' ;;\n"
                "  *'from setup_cli.installation.bootstrap'*) echo ready ;;\n"
                "  *'from setup_cli.wizard_orchestrator'*) echo valid:synthetic ;;\n"
                f'  *\'-m setup_cli.wizard\'*) printf \'%s\\nBASE=%s\\nIDENTITY=%s\\n\' "$*" "$EMBAID_SETUP_API_BASE_PYTHON" "$EMBAID_SETUP_API_BASE_PYTHON_IDENTITY" > {shlex.quote(str(handoff_log))}; exit 23 ;;\n'
                "  *) exit 91 ;;\n"
                "esac\n",
                encoding="utf-8",
            )
            cli_python.chmod(0o755)
            script = root / "tools/setup_cli/setup.sh"
            script.with_name("bootstrap.sh").write_text(
                script.with_name("bootstrap.sh")
                .read_text(encoding="utf-8")
                .replace(
                    'APPLE_PYTHON_SHIM_PATH="/usr/bin/python3"',
                    f"APPLE_PYTHON_SHIM_PATH={shlex.quote(str(shim))}",
                )
                .replace(
                    'XCODE_SELECT_PATH="/usr/bin/xcode-select"',
                    f"XCODE_SELECT_PATH={shlex.quote(str(xcode_select))}",
                ),
                encoding="utf-8",
            )

            result = subprocess.run(
                ["/bin/bash", str(script), "--mode", "quick"],
                cwd=base,
                env={**os.environ, "PATH": f"{fake_bin}:/usr/bin:/bin"},
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=20,
                check=False,
            )

            self.assertEqual(result.returncode, 23, result.stdout + result.stderr)
            handoff = handoff_log.read_text(encoding="utf-8")
            self.assertIn(f"BASE={expected_runtime}", handoff)
            identity_lines = [
                line for line in handoff.split("IDENTITY=", 1)[1].splitlines() if line
            ]
            target_stat = expected_runtime.stat()
            expected_identity = (
                f"{target_stat.st_dev}:{target_stat.st_ino}:"
                f"{stat.S_IMODE(target_stat.st_mode):o}:"
                f"{target_stat.st_size}:{int(target_stat.st_mtime)}"
            )
            self.assertEqual(identity_lines, [str(expected_runtime), expected_identity])
            self.assertNotIn(f"BASE={shim}", handoff)

    @macos_bootstrap_contract
    def test_real_wizard_doctor_and_planner_rediscover_bootstrap_uv(self):
        with tempfile.TemporaryDirectory(prefix="bootstrap real wizard ") as temporary:
            base = Path(temporary)
            root = base / "repo with spaces"
            self._make_repository(root)
            self._platform_script(root, "Darwin", "arm64")
            (root / "apps/api/src").mkdir(parents=True, exist_ok=True)
            shutil.copy2(
                REPOSITORY_ROOT / "apps/api/src/config.py",
                root / "apps/api/src/config.py",
            )
            (root / "apps/api/.env").write_text(
                "JWT_SECRET=" + ("a" * 64) + "\n"
                "DEFAULT_CHAT_PROVIDER=ollama\nDEFAULT_CHAT_MODEL=llama3\n"
                "DEFAULT_EMBEDDING_PROVIDER=ollama\n"
                "DEFAULT_EMBEDDING_MODEL=nomic-embed-text\n"
                "EMBEDDING_DIMENSIONS=768\n"
                "OLLAMA_BASE_URL=http://localhost:11434\n",
                encoding="utf-8",
            )

            cli_venv = root / "tools/setup_cli/.venv"
            subprocess.run(
                [
                    str(BASE_PYTHON),
                    "-I",
                    "-B",
                    "-m",
                    "venv",
                    "--without-pip",
                    str(cli_venv),
                ],
                check=True,
                timeout=20,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            site = (
                cli_venv
                / "lib"
                / f"python{sys.version_info.major}.{sys.version_info.minor}"
                / "site-packages"
            )
            import rich

            rich_site = Path(rich.__file__).resolve().parent.parent
            for package in ("rich", "markdown_it", "mdurl", "pygments"):
                shutil.copytree(rich_site / package, site / package)
            (site / "setup_cli").symlink_to(
                root / "tools/setup_cli/setup_cli", target_is_directory=True
            )
            cli_probe = subprocess.run(
                [
                    str(cli_venv / "bin/python"),
                    "-I",
                    "-B",
                    "-c",
                    "import io; from pathlib import Path; from rich.console import Console; from setup_cli.installation.bootstrap import cli_bootstrap_ready; from setup_cli.installation.context import ExecutionContext; import setup_cli.doctor, setup_cli.wizard; c=ExecutionContext(Path(__import__('sys').argv[1])); print(cli_bootstrap_ready(c)); Console(file=io.StringIO(), width=40)",
                    str(root),
                ],
                capture_output=True,
                text=True,
                timeout=15,
                check=False,
            )
            self.assertEqual(cli_probe.returncode, 0, cli_probe.stderr)
            self.assertIn("True", cli_probe.stdout)
            uv_log = base / "real-doctor-uv.log"
            uv = root / ".setup/bootstrap-uv/uv"
            uv.parent.mkdir(parents=True)
            self._write_uv(uv, uv_log)

            fake_bin = base / "fake external tools"
            fake_bin.mkdir()
            for name, output in (
                ("node", "v22.11.0"),
                ("pnpm", "10.33.0"),
                ("python3", "Python 3.13.3"),
                ("brew", "Homebrew 4.5.0"),
            ):
                executable = fake_bin / name
                executable.write_text(f"#!/bin/sh\necho '{output}'\n", encoding="utf-8")
                executable.chmod(0o755)

            context = ExecutionContext(root)
            self.assertEqual(context.uv_path, uv)
            self.assertIsNone(context.api_python_path)
            self.assertIsNone(context.api_venv_path)

            attacker = base / "attacker cwd"
            (attacker / "setup_cli").mkdir(parents=True)
            (attacker / "setup_cli/__init__.py").write_text(
                "raise RuntimeError('caller module must not load')\n", encoding="utf-8"
            )
            home = base / "isolated home"
            home.mkdir()
            environment = {
                **os.environ,
                "PATH": f"{fake_bin}:{BASE_PYTHON.parent}:/usr/bin:/bin",
                "HOME": str(home),
                "PYTHONPATH": str(attacker),
            }
            before = self._tree_snapshot(root)
            dry_run = subprocess.run(
                [
                    "/bin/bash",
                    str(root / "tools/setup_cli/setup.sh"),
                    "--lang",
                    "zh-TW",
                    "--mode",
                    "quick",
                    "--dry-run",
                    "--verbose",
                ],
                cwd=attacker,
                env=environment,
                capture_output=True,
                text=True,
                timeout=35,
                check=False,
            )
            output = dry_run.stdout + dry_run.stderr
            self.assertEqual(dry_run.returncode, 2, output)
            self.assertIn("uv.reuse", output)
            self.assertNotIn("uv.install", output)
            self.assertIn("唯讀預演", output)
            calls = uv_log.read_text(encoding="utf-8").splitlines()
            self.assertIn("--version", calls)
            self.assertFalse(any(call.startswith("sync --project") for call in calls))
            self.assertNotIn("python install 3.13", calls)
            self.assertEqual(self._tree_snapshot(root), before)

            declined = self._run_tty(
                root / "tools/setup_cli/setup.sh",
                ["--lang", "en", "--mode", "quick"],
                env=environment,
                replies="n\n",
                timeout=35,
            )
            declined_output = declined.stdout + declined.stderr
            self.assertEqual(declined.returncode, 130, declined_output)
            self.assertIn("Approve this exact plan?", declined_output)
            self.assertEqual(self._tree_snapshot(root), before)

            # The same real Bootstrap -> Wizard -> Doctor path must reconcile
            # API defaults with an absent user .env in a clean environment.
            (root / "apps/api/.env").unlink()
            script_path = root / "tools/setup_cli/setup.sh"
            script = script_path.with_name("bootstrap.sh").read_text(encoding="utf-8")
            script = script.replace(
                "for path_entry in /opt/homebrew/bin /usr/local/bin /usr/bin /bin /usr/sbin /sbin; do",
                "for path_entry in /usr/bin /bin /usr/sbin /sbin; do",
            )
            script_path.with_name("bootstrap.sh").write_text(script, encoding="utf-8")
            clean_before = self._tree_snapshot(root)
            clean_environment = {
                key: value
                for key, value in environment.items()
                if key.upper()
                not in {
                    "DEFAULT_CHAT_PROVIDER",
                    "DEFAULT_CHAT_MODEL",
                    "DEFAULT_EMBEDDING_PROVIDER",
                    "DEFAULT_EMBEDDING_MODEL",
                    "EMBEDDING_DIMENSIONS",
                    "OLLAMA_BASE_URL",
                    "JWT_SECRET",
                }
            }
            shim_called = base / "apple-shim-called"
            shim = fake_bin / "python3"
            shim.write_text(
                f"#!/bin/sh\necho called > {shlex.quote(str(shim_called))}\nexit 91\n",
                encoding="utf-8",
            )
            shim.chmod(0o700)
            clean_environment["PATH"] = f"{fake_bin}:/usr/bin:/bin:/usr/sbin:/sbin"
            clean_dry_run = subprocess.run(
                [
                    "/bin/bash",
                    str(root / "tools/setup_cli/setup.sh"),
                    "--lang",
                    "zh-TW",
                    "--mode",
                    "quick",
                    "--dry-run",
                    "--verbose",
                ],
                cwd=attacker,
                env=clean_environment,
                capture_output=True,
                text=True,
                timeout=35,
                check=False,
            )
            clean_output = clean_dry_run.stdout + clean_dry_run.stderr
            self.assertEqual(clean_dry_run.returncode, 2, clean_output)
            self.assertIn("安裝計畫", clean_output)
            self.assertIn("設定變更預覽", clean_output)
            self.assertNotIn("設定資訊與診斷結果矛盾", clean_output)
            self.assertNotIn("診斷檢查發生錯誤", clean_output)
            self.assertNotIn("無法檢查 Python", clean_output)
            self.assertNotIn("尚未安裝 Python", clean_output)
            self.assertNotIn("uv.install", clean_output)
            self.assertIn("Python", clean_output)
            self.assertFalse(
                shim_called.exists(),
                "the Wizard must use the verified base-Python handoff, not PATH's shim",
            )
            self.assertFalse((root / "apps/api/.venv").exists())
            self.assertFalse(any(call.startswith("sync --project") for call in calls))
            self.assertEqual(self._tree_snapshot(root), clean_before)

    @macos_bootstrap_contract
    def test_sigint_during_locked_sync_cancels_owned_child(self):
        with tempfile.TemporaryDirectory(
            prefix="bootstrap sync interrupt "
        ) as temporary:
            base = Path(temporary)
            root = base / "repo"
            self._make_repository(root)
            self._platform_script(root, "Darwin", "arm64")
            fake_bin = base / "fake-bin"
            fake_bin.mkdir()
            for name in ("python3", "python3.13"):
                (fake_bin / name).symlink_to(BASE_PYTHON)
            uv = root / ".setup/bootstrap-uv/uv"
            uv.parent.mkdir(parents=True)
            started = base / "sync-started"
            stopped = base / "sync-stopped"
            grandchild_started = base / "sync-grandchild-started"
            grandchild_stopped = base / "sync-grandchild-stopped"
            calls = base / "uv-calls"
            ownership_token = secrets.token_hex(16)
            grandchild_code = (
                "import signal,sys,time; "
                f"signal.signal(signal.SIGTERM, lambda *_: (open({str(grandchild_stopped)!r}, 'w').write('stopped'), sys.exit(143))); "
                f"open({str(grandchild_started)!r}, 'w').write(str(__import__('os').getpid())); "
                "time.sleep(60)"
            )
            uv.write_text(
                f"#!{BASE_PYTHON}\n"
                "import os, signal, subprocess, sys, time\n"
                "args = sys.argv[1:]\n"
                f"open({str(calls)!r}, 'a').write(repr(args) + '\\n')\n"
                "if args == ['--version']:\n print('uv 0.13.13 (Homebrew 2026-12-04)')\n"
                "elif args == ['sync', '--help']:\n print('--locked --no-python-downloads --no-config --python')\n"
                "elif args == ['python', 'find', '--help']:\n print('--managed-python --no-python-downloads --no-config')\n"
                "elif args == ['python', 'install', '--help']:\n print('--no-config')\n"
                "elif args[:2] == ['python', 'find']:\n print('No interpreter found for Python 3.13', file=sys.stderr); sys.exit(1)\n"
                "elif args and args[0] == 'sync':\n"
                f" signal.signal(signal.SIGTERM, lambda *_: (open({str(stopped)!r}, 'w').write('stopped'), sys.exit(143)))\n"
                f" grandchild = subprocess.Popen([sys.executable, '-c', {grandchild_code!r}])\n"
                f" deadline = time.monotonic() + 5\n while not os.path.exists({str(grandchild_started)!r}) and time.monotonic() < deadline: time.sleep(0.01)\n"
                f" open({str(started)!r}, 'w').write(str(os.getpid())+':'+str(os.getpgrp())+':'+{ownership_token!r})\n"
                " while True: time.sleep(0.05)\n"
                "else: sys.exit(90)\n",
                encoding="utf-8",
            )
            uv.chmod(0o755)
            environment = {
                **os.environ,
                "PATH": f"{fake_bin}:{BASE_PYTHON.parent}:/usr/bin:/bin",
                "HOME": str(base / "home"),
            }
            (base / "home").mkdir()
            result = self._run_tty_until_file(
                root / "tools/setup_cli/setup.sh",
                ["--lang", "en", "--mode", "quick"],
                env=environment,
                replies="y\ny\ny\n",
                marker=started,
                owned_executable=uv,
                ownership_token=ownership_token,
                timeout=15,
            )
            self.assertEqual(
                result.returncode,
                130,
                result.stdout
                + result.stderr
                + (calls.read_text() if calls.exists() else ""),
            )
            self.assertTrue(stopped.exists(), result.stdout + result.stderr)
            self.assertTrue(grandchild_started.exists(), result.stdout + result.stderr)
            self.assertTrue(grandchild_stopped.exists(), result.stdout + result.stderr)
            self.assertFalse((root / "tools/setup_cli/.venv").exists())

    @macos_bootstrap_contract
    def test_sigint_during_managed_python_preparation_cancels_owned_child(self):
        with tempfile.TemporaryDirectory(
            prefix="bootstrap python interrupt "
        ) as temporary:
            base = Path(temporary)
            root = base / "repo"
            self._make_repository(root)
            self._platform_script(root, "Darwin", "arm64")
            script = root / "tools/setup_cli/setup.sh"
            source = script.with_name("bootstrap.sh").read_text(encoding="utf-8")
            source = source.replace(
                "for path_entry in /opt/homebrew/bin /usr/local/bin /usr/bin /bin /usr/sbin /sbin; do",
                "for path_entry in /usr/bin /bin /usr/sbin /sbin; do",
            ).replace(
                "for name in python3.13 python3; do",
                "for name in unavailable-python; do",
            )
            script.with_name("bootstrap.sh").write_text(source, encoding="utf-8")
            uv = root / ".setup/bootstrap-uv/uv"
            uv.parent.mkdir(parents=True)
            started = base / "python-install-started"
            stopped = base / "python-install-stopped"
            grandchild_started = base / "python-grandchild-started"
            grandchild_stopped = base / "python-grandchild-stopped"
            calls = base / "uv-calls"
            ownership_token = secrets.token_hex(16)
            grandchild_code = (
                "import signal,sys,time; "
                f"signal.signal(signal.SIGTERM, lambda *_: (open({str(grandchild_stopped)!r}, 'w').write('stopped'), sys.exit(143))); "
                f"open({str(grandchild_started)!r}, 'w').write(str(__import__('os').getpid())); "
                "time.sleep(60)"
            )
            uv.write_text(
                f"#!{BASE_PYTHON}\n"
                "import os, signal, subprocess, sys, time\n"
                "args = sys.argv[1:]\n"
                f"open({str(calls)!r}, 'a').write(repr(args) + '\\n')\n"
                "if args == ['--version']:\n print('uv 0.13.13 (Homebrew 2026-12-04)')\n"
                "elif args == ['sync', '--help']:\n print('--locked --no-python-downloads --no-config --python')\n"
                "elif args == ['python', 'find', '--help']:\n print('--managed-python --no-python-downloads --no-config')\n"
                "elif args == ['python', 'install', '--help']:\n print('--no-config')\n"
                "elif args[:2] == ['python', 'find']:\n print('No interpreter found for Python 3.13', file=sys.stderr); sys.exit(1)\n"
                "elif args[:2] == ['python', 'install']:\n"
                f" signal.signal(signal.SIGTERM, lambda *_: (open({str(stopped)!r}, 'w').write('stopped'), sys.exit(143)))\n"
                f" grandchild = subprocess.Popen([sys.executable, '-c', {grandchild_code!r}])\n"
                f" deadline = time.monotonic() + 5\n while not os.path.exists({str(grandchild_started)!r}) and time.monotonic() < deadline: time.sleep(0.01)\n"
                f" open({str(started)!r}, 'w').write(str(os.getpid())+':'+str(os.getpgrp())+':'+{ownership_token!r})\n"
                " while True: time.sleep(0.05)\n"
                "else: sys.exit(90)\n",
                encoding="utf-8",
            )
            uv.chmod(0o755)
            (base / "home").mkdir()
            result = self._run_tty_until_file(
                script,
                ["--lang", "en", "--mode", "quick"],
                env={
                    **os.environ,
                    "PATH": f"{uv.parent}:/usr/bin:/bin",
                    "HOME": str(base / "home"),
                },
                replies="y\ny\ny\n",
                marker=started,
                owned_executable=uv,
                ownership_token=ownership_token,
                timeout=15,
            )
            self.assertEqual(result.returncode, 130, result.stdout + result.stderr)
            self.assertTrue(stopped.exists(), result.stdout + result.stderr)
            self.assertTrue(grandchild_started.exists(), result.stdout + result.stderr)
            self.assertTrue(grandchild_stopped.exists(), result.stdout + result.stderr)
            self.assertFalse(
                any(call.startswith("sync ") for call in calls.read_text().splitlines())
            )

    @macos_bootstrap_contract
    def test_sigint_during_uv_download_cancels_owned_process_group(self):
        with tempfile.TemporaryDirectory(
            prefix="bootstrap download interrupt "
        ) as temporary:
            base = Path(temporary)
            root = base / "repo"
            self._make_repository(root)
            self._platform_script(root, "Darwin", "arm64")
            script = root / "tools/setup_cli/setup.sh"
            source = (
                script.with_name("bootstrap.sh")
                .read_text(encoding="utf-8")
                .replace("/usr/bin/curl", shlex.quote(str(base / "controlled-curl")))
            )
            started = base / "curl-started"
            stopped = base / "curl-stopped"
            grandchild_started = base / "curl-grandchild-started"
            grandchild_stopped = base / "curl-grandchild-stopped"
            ownership_token = secrets.token_hex(16)
            grandchild_code = (
                "import signal,sys,time,os; "
                f"signal.signal(signal.SIGTERM, lambda *_: (open({str(grandchild_stopped)!r}, 'w').write('stopped'), sys.exit(143))); "
                f"open({str(grandchild_started)!r}, 'w').write(str(os.getpid())); "
                "time.sleep(60)"
            )
            curl = base / "controlled-curl"
            curl.write_text(
                f"#!{BASE_PYTHON}\n"
                "import os, signal, subprocess, sys, time\n"
                f"signal.signal(signal.SIGTERM, lambda *_: (open({str(stopped)!r}, 'w').write('stopped'), sys.exit(143)))\n"
                "output = sys.argv[sys.argv.index('--output') + 1]\n"
                "stage = os.path.dirname(output)\n"
                "os.rename(stage, stage + '-replaced')\n"
                "os.mkdir(stage)\n"
                "open(os.path.join(stage, 'unowned-marker'), 'w').write('keep')\n"
                f"grandchild = subprocess.Popen([sys.executable, '-c', {grandchild_code!r}])\n"
                f"deadline = time.monotonic() + 5\nwhile not os.path.exists({str(grandchild_started)!r}) and time.monotonic() < deadline: time.sleep(0.01)\n"
                f"open({str(started)!r}, 'w').write(str(os.getpid())+':'+str(os.getpgrp())+':'+{ownership_token!r})\n"
                "while True: time.sleep(0.05)\n",
                encoding="utf-8",
            )
            curl.chmod(0o755)
            fake_bin = base / "fake-bin"
            fake_bin.mkdir()
            fake_python = base / "fake-python3.13"
            self._write_fake_managed_python(fake_python, fake_python)
            (fake_bin / "python3").symlink_to(fake_python)
            (fake_bin / "python3.13").symlink_to(fake_python)
            source = source.replace(
                "for path_entry in /opt/homebrew/bin /usr/local/bin /usr/bin /bin /usr/sbin /sbin; do",
                "for path_entry in /usr/bin /bin /usr/sbin /sbin; do",
            )
            script.with_name("bootstrap.sh").write_text(source, encoding="utf-8")
            home = base / "home"
            home.mkdir()
            result = self._run_tty_until_file(
                script,
                ["--lang", "en", "--mode", "quick"],
                env={
                    **os.environ,
                    "PATH": f"{fake_bin}:/usr/bin:/bin",
                    "HOME": str(home),
                },
                replies="y\ny\ny\n",
                marker=started,
                owned_executable=curl,
                ownership_token=ownership_token,
                timeout=15,
            )
            output = result.stdout + result.stderr
            self.assertEqual(result.returncode, 130, output)
            self.assertTrue(stopped.exists(), output)
            self.assertTrue(grandchild_stopped.exists(), output)
            replacement_markers = list(
                root.glob(".setup/.bootstrap-uv-download.*/unowned-marker")
            )
            self.assertEqual(len(replacement_markers), 1, output)
            self.assertEqual(replacement_markers[0].read_text(), "keep")
            self.assertIn(
                "could not verify or remove every temporary resource",
                output + repr([str(path) for path in replacement_markers]),
            )
            self.assertFalse((root / ".setup/bootstrap-uv/uv").exists())
            self.assertFalse((root / "tools/setup_cli/.venv").exists())

    def test_successful_child_exit_stops_owned_descendant_group(self):
        with tempfile.TemporaryDirectory(prefix="bootstrap child exit ") as temporary:
            base = Path(temporary)
            root = base / "repo"
            self._make_repository(root)
            self._platform_script(root, "Darwin", "arm64")
            script = root / "tools/setup_cli/setup.sh"
            source = script.with_name("bootstrap.sh").read_text(encoding="utf-8")
            source = source.replace(
                "/usr/bin/curl", shlex.quote(str(base / "controlled-curl"))
            ).replace(
                "for path_entry in /opt/homebrew/bin /usr/local/bin /usr/bin /bin /usr/sbin /sbin; do",
                "for path_entry in /usr/bin /bin /usr/sbin /sbin; do",
            )
            fake_stat = base / "bsd-stat-fixture"
            fake_stat.write_text(
                f"#!{BASE_PYTHON}\n"
                "import os,stat,sys\n"
                "fmt=sys.argv[2]; info=os.stat(sys.argv[3], follow_symlinks=False)\n"
                "values={'%d':str(info.st_dev),'%i':str(info.st_ino),"
                "'%Lp':format(stat.S_IMODE(info.st_mode),'o'),"
                "'%z':str(info.st_size),'%m':str(int(info.st_mtime)),"
                "'%l':str(info.st_nlink)}\n"
                "for key,value in values.items(): fmt=fmt.replace(key,value)\n"
                "print(fmt)\n",
                encoding="utf-8",
            )
            fake_stat.chmod(0o700)
            self.assertIn("/usr/bin/stat", source)
            source = source.replace("/usr/bin/stat", shlex.quote(str(fake_stat)))
            script.with_name("bootstrap.sh").write_text(source, encoding="utf-8")
            fake_bin = base / "fake-bin"
            fake_bin.mkdir()
            fake_python = base / "python3.13"
            self._write_fake_managed_python(fake_python, fake_python)
            for name in ("python3", "python3.13"):
                (fake_bin / name).symlink_to(fake_python)
            home = base / "home"
            home.mkdir()
            grandchild_started = base / "curl-grandchild-started"
            grandchild_stopped = base / "curl-grandchild-stopped"
            grandchild_code = (
                "import signal,sys,time,os; "
                f"signal.signal(signal.SIGTERM, lambda *_: (open({str(grandchild_stopped)!r}, 'w').write('stopped'), sys.exit(143))); "
                f"open({str(grandchild_started)!r}, 'w').write(str(os.getpid())); "
                "time.sleep(60)"
            )
            curl = base / "controlled-curl"
            curl.write_text(
                f"#!{BASE_PYTHON}\n"
                "import os, subprocess, sys, time\n"
                f"subprocess.Popen([sys.executable, '-c', {grandchild_code!r}])\n"
                f"deadline = time.monotonic() + 5\nwhile not os.path.exists({str(grandchild_started)!r}) and time.monotonic() < deadline: time.sleep(0.01)\n"
                "raise SystemExit(0)\n",
                encoding="utf-8",
            )
            curl.chmod(0o755)
            result = self._run_tty(
                script,
                ["--lang", "en", "--mode", "quick"],
                env={
                    **os.environ,
                    "PATH": f"{fake_bin}:/usr/bin:/bin",
                    "HOME": str(home),
                },
                replies="y\ny\ny\n",
                timeout=15,
            )
            output = result.stdout + result.stderr
            self.assertNotEqual(result.returncode, 0, output)
            self.assertTrue(grandchild_started.exists(), output)
            self.assertTrue(grandchild_stopped.exists(), output)
            self.assertFalse((root / "tools/setup_cli/.venv").exists())

    @macos_bootstrap_contract
    def test_replaced_download_staging_directory_is_not_removed(self):
        with tempfile.TemporaryDirectory(
            prefix="bootstrap temp identity "
        ) as temporary:
            base = Path(temporary)
            root = base / "repo"
            self._make_repository(root)
            self._platform_script(root, "Darwin", "arm64")
            script = root / "tools/setup_cli/setup.sh"
            source = script.with_name("bootstrap.sh").read_text(encoding="utf-8")
            fake_curl = base / "controlled-curl"
            marker_name = "replacement-preserved"
            fake_curl.write_text(
                "#!/bin/bash\n"
                'while [ "$#" -gt 0 ]; do if [ "$1" = "--output" ]; then shift; output=$1; fi; shift; done\n'
                "stage=${output%/*}\n"
                'mv "$stage" "$stage-original"\n'
                'mkdir "$stage"\n'
                f'printf preserved > "$stage/{marker_name}"\n'
                "exit 22\n",
                encoding="utf-8",
            )
            fake_curl.chmod(0o755)
            source = source.replace("/usr/bin/curl", shlex.quote(str(fake_curl)))
            source = source.replace(
                "for path_entry in /opt/homebrew/bin /usr/local/bin /usr/bin /bin /usr/sbin /sbin; do",
                "for path_entry in /usr/bin /bin /usr/sbin /sbin; do",
            )
            script.with_name("bootstrap.sh").write_text(source, encoding="utf-8")
            fake_bin = base / "fake-bin"
            fake_bin.mkdir()
            fake_python = base / "python3.13"
            self._write_fake_managed_python(fake_python, fake_python)
            (fake_bin / "python3").symlink_to(fake_python)
            (fake_bin / "python3.13").symlink_to(fake_python)
            home = base / "home"
            home.mkdir()
            result = self._run_tty(
                script,
                ["--lang", "en", "--mode", "quick"],
                env={
                    **os.environ,
                    "PATH": f"{fake_bin}:/usr/bin:/bin",
                    "HOME": str(home),
                },
                replies="y\ny\ny\n",
                timeout=15,
            )
            self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
            replaced_stages = list((root / ".setup").glob(".bootstrap-uv-download.*"))
            self.assertEqual(len(replaced_stages), 2, result.stdout + result.stderr)
            markers = [
                stage / marker_name
                for stage in replaced_stages
                if (stage / marker_name).exists()
            ]
            self.assertEqual(len(markers), 1, result.stdout + result.stderr)
            self.assertEqual(markers[0].read_text(), "preserved")
            self.assertIn("could not verify or remove", result.stdout + result.stderr)

    @macos_bootstrap_contract
    def test_python_probe_isolates_python_environment_variables(self):
        with tempfile.TemporaryDirectory(prefix="bootstrap python probe ") as temporary:
            base = Path(temporary)
            root = base / "repo"
            self._make_repository(root)
            self._platform_script(root, "Darwin", "arm64")
            fake_bin = base / "bin"
            fake_bin.mkdir()
            probe_log = base / "probe-env.txt"
            fake_python = fake_bin / "python3.13"
            fake_python.write_text(
                "#!/bin/sh\n"
                f"printf 'PYTHONPATH=%s\\nPYTHONHOME=%s\\n' \"${{PYTHONPATH-unset}}\" \"${{PYTHONHOME-unset}}\" > '{probe_log}'\n"
                'case "$*" in\n'
                f"  *'print(\"%d.%d.%d\"'*) echo 3.13.1; echo '{fake_python.resolve()}'; echo /synthetic/base; echo /synthetic/base; echo arm64; echo __EMBAID_PYTHON_PROBE_END__ ;;\n"
                "  *) echo valid:synthetic ;;\n"
                "esac\n",
                encoding="utf-8",
            )
            fake_python.chmod(0o755)
            self._fake_uv(root)
            before = self._tree_snapshot(root)
            result = subprocess.run(
                ["/bin/bash", str(root / "tools/setup_cli/setup.sh"), "--dry-run"],
                cwd=base,
                env={
                    **os.environ,
                    "PATH": str(fake_bin),
                    "PYTHONPATH": str(base / "malicious"),
                    "PYTHONHOME": str(base / "other-python"),
                },
                capture_output=True,
                text=True,
                timeout=20,
                check=False,
            )
            self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
            probe_environment = probe_log.read_text(encoding="utf-8")
            self.assertIn("PYTHONPATH=unset", probe_environment)
            self.assertIn("PYTHONHOME=unset", probe_environment)
            self.assertEqual(self._tree_snapshot(root), before)

    @macos_bootstrap_contract
    def test_python_probe_error_does_not_trigger_download_or_sync(self):
        with tempfile.TemporaryDirectory(prefix="bootstrap probe error ") as temporary:
            base = Path(temporary)
            root = base / "repo"
            self._make_repository(root)
            self._platform_script(root, "Darwin", "arm64")
            fake_bin = base / "bin"
            fake_bin.mkdir()
            fake_python = fake_bin / "python3.13"
            fake_python.write_text("#!/bin/sh\nexit 17\n", encoding="utf-8")
            fake_python.chmod(0o755)
            self._fake_uv(root)
            call_log = root.parent / f"{root.name}-uv-calls.txt"
            result = subprocess.run(
                ["/bin/bash", str(root / "tools/setup_cli/setup.sh"), "--dry-run"],
                cwd=base,
                env={**os.environ, "PATH": f"{fake_bin}:/usr/bin:/bin"},
                capture_output=True,
                text=True,
                timeout=20,
                check=False,
            )
            self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
            self.assertIn(
                "will not be treated as missing", result.stdout + result.stderr
            )
            calls = call_log.read_text(encoding="utf-8").splitlines()
            self.assertNotIn("python install 3.13", calls)
            self.assertFalse(any(line.startswith("sync --project ") for line in calls))

    @macos_bootstrap_contract
    def test_non_apple_python_identity_mismatch_remains_probe_error(self):
        with tempfile.TemporaryDirectory(
            prefix="bootstrap python identity mismatch "
        ) as temporary:
            base = Path(temporary)
            root = base / "repo"
            self._make_repository(root)
            self._platform_script(root, "Darwin", "arm64")
            fake_bin = base / "fake bin"
            fake_bin.mkdir()
            fake_python = fake_bin / "python3.13"
            fake_python.write_text(
                "#!/bin/sh\n"
                'case "$*" in\n'
                "  *'print(\"%d.%d.%d\"'*) printf '3.13.9\\n%s\\n%s\\n%s\\narm64\\n__EMBAID_PYTHON_PROBE_END__\\n' "
                f"{shlex.quote(str(base / 'different-python'))} "
                f"{shlex.quote(str(base))} {shlex.quote(str(base))} ;;\n"
                "  *) exit 91 ;;\n"
                "esac\n",
                encoding="utf-8",
            )
            fake_python.chmod(0o755)
            (fake_bin / "python3").symlink_to(fake_python)
            self._fake_uv(root)
            before = self._tree_snapshot(root)
            uv_calls = root.parent / f"{root.name}-uv-calls.txt"

            result = subprocess.run(
                ["/bin/bash", str(root / "tools/setup_cli/setup.sh"), "--dry-run"],
                cwd=base,
                env={**os.environ, "PATH": f"{fake_bin}:/usr/bin:/bin"},
                capture_output=True,
                text=True,
                timeout=20,
                check=False,
            )

            output = result.stdout + result.stderr
            self.assertEqual(result.returncode, 1, output)
            self.assertIn("will not be treated as missing", output)
            self.assertNotIn("CLI Python (>=3.13): Incompatible", output)
            self.assertEqual(self._tree_snapshot(root), before)
            calls = uv_calls.read_text(encoding="utf-8").splitlines()
            self.assertFalse(
                any(
                    line.startswith("python find --managed-python --no-project")
                    for line in calls
                )
            )
            self.assertFalse(any(line.startswith("sync --project ") for line in calls))

    @macos_bootstrap_contract
    def test_apple_python_shim_without_developer_directory_is_not_executed(self):
        with tempfile.TemporaryDirectory(
            prefix="bootstrap apple shim missing "
        ) as temporary:
            base = Path(temporary)
            root = base / "repo"
            self._make_repository(root)
            self._platform_script(root, "Darwin", "arm64")
            fake_bin = base / "fake bin"
            fake_bin.mkdir()
            shim = fake_bin / "python3"
            shim_marker = base / "python-shim-was-invoked"
            shim.write_text(
                f"#!/bin/sh\nprintf invoked > {shlex.quote(str(shim_marker))}\nexit 1\n",
                encoding="utf-8",
            )
            shim.chmod(0o755)
            xcode_select = fake_bin / "xcode-select"
            xcode_select.write_text(
                "#!/bin/sh\nprintf '%s\\n' \"$*\" >> "
                f"{shlex.quote(str(base / 'xcode-select-calls'))}\n"
                "echo 'xcode-select: error: Unable to get active developer directory.' >&2\n"
                "exit 2\n",
                encoding="utf-8",
            )
            xcode_select.chmod(0o755)
            self._fake_uv(root)
            script = root / "tools/setup_cli/setup.sh"
            source = script.with_name("bootstrap.sh").read_text(encoding="utf-8")
            xcode_calls = base / "xcode-select-calls"
            source = source.replace(
                'APPLE_PYTHON_SHIM_PATH="/usr/bin/python3"',
                f"APPLE_PYTHON_SHIM_PATH={shlex.quote(str(shim))}",
            ).replace(
                'XCODE_SELECT_PATH="/usr/bin/xcode-select"',
                f"XCODE_SELECT_PATH={shlex.quote(str(xcode_select))}",
            )
            script.with_name("bootstrap.sh").write_text(source, encoding="utf-8")
            decoy_marker = self._isolate_python_fallback_fixture(
                script, fake_bin, base / "runner-fixed-python-bin"
            )
            before = self._tree_snapshot(root)
            uv_calls = root.parent / f"{root.name}-uv-calls.txt"

            result = subprocess.run(
                [
                    "/bin/bash",
                    str(script),
                    "--dry-run",
                    "--lang",
                    "zh-TW",
                    "--mode",
                    "quick",
                ],
                cwd=base,
                env={**os.environ, "PATH": str(fake_bin)},
                capture_output=True,
                text=True,
                timeout=20,
                check=False,
            )

            self.assertTrue(xcode_calls.exists(), result.stdout + result.stderr)
            self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
            self.assertIn("CLI Python（>=3.13）：Missing", result.stdout)
            self.assertIn("使用 uv 下載 CPython 3.13 至 .setup/python/", result.stdout)
            self.assertFalse(shim_marker.exists())
            self.assertFalse(decoy_marker.exists())
            self.assertEqual(xcode_calls.read_text().splitlines(), ["-p", "-p"])
            calls = uv_calls.read_text(encoding="utf-8").splitlines()
            self.assertTrue(
                any(line.startswith("python find --managed-python") for line in calls)
            )
            self.assertFalse(
                any(line.startswith("python install 3.13") for line in calls)
            )
            self.assertFalse(any(line.startswith("sync --project ") for line in calls))
            self.assertFalse((root / ".setup/python").exists())
            self.assertEqual(self._tree_snapshot(root), before)

    @macos_bootstrap_contract
    def test_apple_python_shim_runs_only_after_developer_directory_is_confirmed(self):
        with tempfile.TemporaryDirectory(
            prefix="bootstrap apple shim ready "
        ) as temporary:
            base = Path(temporary)
            root = base / "repo"
            self._make_repository(root)
            self._platform_script(root, "Darwin", "arm64")
            fake_bin = base / "fake bin"
            fake_bin.mkdir()
            developer_dir = base / "Developer Tools"
            developer_dir.mkdir()
            clt_python = (
                developer_dir
                / "Library"
                / "Frameworks"
                / "Python3.framework"
                / "Versions"
                / "3.13"
                / "bin"
                / "python3"
            )
            clt_python.parent.mkdir(parents=True)
            self._write_fake_managed_python(clt_python, clt_python)
            clt_python_link = developer_dir / "usr" / "bin" / "python3"
            clt_python_link.parent.mkdir(parents=True)
            clt_python_link.symlink_to(
                Path(
                    "../../Library/Frameworks/Python3.framework/Versions/3.13/"
                    "bin/python3"
                )
            )
            shim = fake_bin / "python3"
            expected_runtime = clt_python.resolve()
            shim_marker = base / "python-shim-was-invoked"
            shim.write_text(
                "#!/bin/sh\n"
                f"printf invoked > {shlex.quote(str(shim_marker))}\n"
                'case "$*" in\n'
                "  *'print(\"%d.%d.%d\"'*) printf '3.13.9\\n%s\\n%s\\n%s\\narm64\\n__EMBAID_PYTHON_PROBE_END__\\n' "
                f"{shlex.quote(str(expected_runtime))} "
                f"{shlex.quote(str(clt_python.parent.parent))} "
                f"{shlex.quote(str(clt_python.parent.parent))} ;;\n"
                "  *) exit 92 ;;\n"
                "esac\n",
                encoding="utf-8",
            )
            shim.chmod(0o755)
            xcode_select = fake_bin / "xcode-select"
            xcode_calls = base / "xcode-select-calls"
            xcode_select.write_text(
                "#!/bin/sh\nprintf '%s\\n' \"$*\" >> "
                f"{shlex.quote(str(xcode_calls))}\nprintf '%s\\n' "
                + shlex.quote(str(developer_dir))
                + "\n",
                encoding="utf-8",
            )
            xcode_select.chmod(0o755)
            self._fake_uv(root)
            script = root / "tools/setup_cli/setup.sh"
            source = script.with_name("bootstrap.sh").read_text(encoding="utf-8")
            source = source.replace(
                'APPLE_PYTHON_SHIM_PATH="/usr/bin/python3"',
                f"APPLE_PYTHON_SHIM_PATH={shlex.quote(str(shim))}",
            ).replace(
                'XCODE_SELECT_PATH="/usr/bin/xcode-select"',
                f"XCODE_SELECT_PATH={shlex.quote(str(xcode_select))}",
            )
            script.with_name("bootstrap.sh").write_text(source, encoding="utf-8")
            decoy_marker = self._isolate_python_fallback_fixture(
                script, fake_bin, base / "runner-fixed-python-bin"
            )

            result = subprocess.run(
                ["/bin/bash", str(script), "--dry-run"],
                cwd=base,
                env={**os.environ, "PATH": str(fake_bin)},
                capture_output=True,
                text=True,
                timeout=20,
                check=False,
            )

            self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
            self.assertTrue(shim_marker.exists())
            self.assertFalse(decoy_marker.exists())
            self.assertIn("CLI Python (>=3.13): Available", result.stdout)
            self.assertIn("Repository: Validated", result.stdout)
            self.assertEqual(xcode_calls.read_text().splitlines(), ["-p", "-p"])

    @macos_bootstrap_contract
    def test_apple_python_shim_forward_to_old_clt_python_is_incompatible(self):
        with tempfile.TemporaryDirectory(
            prefix="bootstrap apple shim old clt python "
        ) as temporary:
            base = Path(temporary)
            root = base / "repo"
            self._make_repository(root)
            self._platform_script(root, "Darwin", "arm64")
            self._fake_uv(root)

            fake_bin = base / "fake bin"
            fake_bin.mkdir()
            developer_dir = base / "Library" / "Developer" / "CommandLineTools"
            clt_python_link = developer_dir / "usr" / "bin" / "python3"
            clt_python = (
                developer_dir
                / "Library"
                / "Frameworks"
                / "Python3.framework"
                / "Versions"
                / "3.9"
                / "bin"
                / "python3"
            )
            clt_python.parent.mkdir(parents=True)
            clt_python.write_text("#!/bin/sh\nexit 91\n", encoding="utf-8")
            clt_python.chmod(0o755)
            clt_python_link.parent.mkdir(parents=True)
            clt_python_link.symlink_to(
                Path(
                    "../../Library/Frameworks/Python3.framework/Versions/3.9/"
                    "bin/python3"
                )
            )
            expected_runtime = clt_python.resolve()

            shim = fake_bin / "python3"
            shim.write_text(
                "#!/bin/sh\n"
                'case "$*" in\n'
                "  *'print(\"%d.%d.%d\"'*) printf '3.9.6\\n%s\\n%s\\n%s\\narm64\\n__EMBAID_PYTHON_PROBE_END__\\n' "
                f"{shlex.quote(str(expected_runtime))} "
                f"{shlex.quote(str(clt_python.parent.parent))} "
                f"{shlex.quote(str(clt_python.parent.parent))} ;;\n"
                "  *) exit 91 ;;\n"
                "esac\n",
                encoding="utf-8",
            )
            shim.chmod(0o755)
            xcode_select = fake_bin / "xcode-select"
            xcode_calls = base / "xcode-select-calls"
            xcode_select.write_text(
                "#!/bin/sh\nprintf '%s\\n' \"$*\" >> "
                f"{shlex.quote(str(xcode_calls))}\nprintf '%s\\n' "
                + shlex.quote(str(developer_dir))
                + "\n",
                encoding="utf-8",
            )
            xcode_select.chmod(0o755)

            script = root / "tools/setup_cli/setup.sh"
            script.with_name("bootstrap.sh").write_text(
                script.with_name("bootstrap.sh")
                .read_text(encoding="utf-8")
                .replace(
                    'APPLE_PYTHON_SHIM_PATH="/usr/bin/python3"',
                    f"APPLE_PYTHON_SHIM_PATH={shlex.quote(str(shim))}",
                )
                .replace(
                    'XCODE_SELECT_PATH="/usr/bin/xcode-select"',
                    f"XCODE_SELECT_PATH={shlex.quote(str(xcode_select))}",
                ),
                encoding="utf-8",
            )
            decoy_marker = self._isolate_python_fallback_fixture(
                script, fake_bin, base / "runner-fixed-python-bin"
            )
            before = self._tree_snapshot(root)
            uv_calls = root.parent / f"{root.name}-uv-calls.txt"

            result = subprocess.run(
                [
                    "/bin/bash",
                    str(script),
                    "--dry-run",
                    "--lang",
                    "en",
                    "--mode",
                    "quick",
                ],
                cwd=base,
                env={**os.environ, "PATH": str(fake_bin)},
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=20,
                check=False,
            )

            output = result.stdout + result.stderr
            self.assertEqual(result.returncode, 2, output)
            self.assertIn("CLI Python (>=3.13): Incompatible", output)
            self.assertIn("Download CPython 3.13 with uv into .setup/python/", output)
            self.assertIn("uv: Available", output)
            self.assertIn(
                "CLI environment and locked dependencies: Require preparation",
                output,
            )
            self.assertIn(
                "Run uv sync --project tools/setup_cli --locked into "
                "tools/setup_cli/.venv.",
                output,
            )
            self.assertNotIn("could not be verified", output)
            self.assertFalse((root / ".setup/python").exists())
            self.assertFalse((root / "tools/setup_cli/.venv").exists())
            self.assertEqual(self._tree_snapshot(root), before)
            self.assertFalse(decoy_marker.exists())
            xcode_calls_made = xcode_calls.read_text().splitlines()
            self.assertGreaterEqual(len(xcode_calls_made), 2)
            self.assertTrue(all(call == "-p" for call in xcode_calls_made))
            calls = uv_calls.read_text(encoding="utf-8").splitlines()
            self.assertNotIn("python install 3.13 --no-config", calls)
            self.assertFalse(any(line.startswith("sync --project ") for line in calls))

    @macos_bootstrap_contract
    def test_apple_python_shim_forward_to_untrusted_runtime_target_is_error(self):
        with tempfile.TemporaryDirectory(
            prefix="bootstrap apple shim wrong target "
        ) as temporary:
            base = Path(temporary)
            root = base / "repo"
            self._make_repository(root)
            self._platform_script(root, "Darwin", "arm64")
            self._fake_uv(root)
            fake_bin = base / "fake bin"
            fake_bin.mkdir()
            developer_dir = base / "Developer Tools"
            (developer_dir / "usr" / "bin").mkdir(parents=True)
            trusted_target = developer_dir / "usr" / "bin" / "python3"
            trusted_target.write_text("#!/bin/sh\nexit 91\n", encoding="utf-8")
            trusted_target.chmod(0o755)
            untrusted_target = base / "untrusted-python3"
            untrusted_target.write_text("#!/bin/sh\nexit 91\n", encoding="utf-8")
            untrusted_target.chmod(0o755)
            shim = fake_bin / "python3"
            shim.write_text(
                "#!/bin/sh\n"
                'case "$*" in\n'
                "  *'print(\"%d.%d.%d\"'*) printf '3.13.9\\n%s\\n%s\\n%s\\narm64\\n__EMBAID_PYTHON_PROBE_END__\\n' "
                f"{shlex.quote(str(untrusted_target))} "
                f"{shlex.quote(str(developer_dir))} "
                f"{shlex.quote(str(developer_dir))} ;;\n"
                "  *) exit 92 ;;\n"
                "esac\n",
                encoding="utf-8",
            )
            shim.chmod(0o755)
            xcode_select = fake_bin / "xcode-select"
            xcode_select.write_text(
                "#!/bin/sh\nprintf '%s\\n' " + shlex.quote(str(developer_dir)) + "\n",
                encoding="utf-8",
            )
            xcode_select.chmod(0o755)
            script = root / "tools/setup_cli/setup.sh"
            script.with_name("bootstrap.sh").write_text(
                script.with_name("bootstrap.sh")
                .read_text(encoding="utf-8")
                .replace(
                    'APPLE_PYTHON_SHIM_PATH="/usr/bin/python3"',
                    f"APPLE_PYTHON_SHIM_PATH={shlex.quote(str(shim))}",
                )
                .replace(
                    'XCODE_SELECT_PATH="/usr/bin/xcode-select"',
                    f"XCODE_SELECT_PATH={shlex.quote(str(xcode_select))}",
                )
                .replace(
                    "for path_entry in /opt/homebrew/bin /usr/local/bin "
                    "/usr/bin /bin /usr/sbin /sbin; do",
                    "for path_entry in /usr/bin /bin /usr/sbin /sbin; do",
                ),
                encoding="utf-8",
            )
            before = self._tree_snapshot(root)
            uv_calls = root.parent / f"{root.name}-uv-calls.txt"

            result = subprocess.run(
                [
                    "/bin/bash",
                    str(script),
                    "--dry-run",
                    "--lang",
                    "en",
                    "--mode",
                    "quick",
                ],
                cwd=base,
                env={**os.environ, "PATH": f"{fake_bin}:/usr/bin:/bin"},
                capture_output=True,
                text=True,
                timeout=20,
                check=False,
            )

            output = result.stdout + result.stderr
            self.assertEqual(result.returncode, 1, output)
            self.assertIn("will not be treated as missing", output)
            self.assertNotIn("CLI Python (>=3.13): Incompatible", output)
            self.assertFalse((root / ".setup/python").exists())
            self.assertFalse((root / "tools/setup_cli/.venv").exists())
            self.assertEqual(self._tree_snapshot(root), before)
            calls = uv_calls.read_text(encoding="utf-8").splitlines()
            self.assertFalse(
                any(
                    line.startswith("python find --managed-python --no-project")
                    for line in calls
                )
            )
            self.assertFalse(any(line.startswith("sync --project ") for line in calls))

    @macos_bootstrap_contract
    def test_python_probe_requires_exactly_five_nonempty_fields(self):
        malformed = {
            "missing": ["3.13.9", "{executable}", "{prefix}", "{prefix}"],
            "extra": [
                "3.13.9",
                "{executable}",
                "{prefix}",
                "{prefix}",
                "arm64",
                "extra-field",
            ],
            "empty": [
                "3.13.9",
                "{executable}",
                "{prefix}",
                "",
                "arm64",
            ],
        }
        for name, template in malformed.items():
            with (
                self.subTest(shape=name),
                tempfile.TemporaryDirectory(
                    prefix=f"bootstrap python fields {name} "
                ) as temporary,
            ):
                base = Path(temporary)
                root = base / "repo"
                self._make_repository(root)
                self._platform_script(root, "Darwin", "arm64")
                fake_bin = base / "fake bin"
                fake_bin.mkdir()
                fake_python = fake_bin / "python3.13"
                values = [
                    value.format(
                        executable=fake_python.resolve(),
                        prefix=base / "python-prefix",
                    )
                    for value in template
                ]
                values.append("__EMBAID_PYTHON_PROBE_END__")
                printed = " ".join(shlex.quote(value) for value in values)
                fake_python.write_text(
                    "#!/bin/sh\n"
                    'case "$*" in\n'
                    "  *'print(\"%d.%d.%d\"'*) printf '%s\\n' "
                    f"{printed} ;;\n"
                    "  *) exit 91 ;;\n"
                    "esac\n",
                    encoding="utf-8",
                )
                fake_python.chmod(0o755)
                (fake_bin / "python3").symlink_to(fake_python)
                self._fake_uv(root)
                before = self._tree_snapshot(root)
                uv_calls = root.parent / f"{root.name}-uv-calls.txt"

                result = subprocess.run(
                    ["/bin/bash", str(root / "tools/setup_cli/setup.sh"), "--dry-run"],
                    cwd=base,
                    env={**os.environ, "PATH": f"{fake_bin}:/usr/bin:/bin"},
                    capture_output=True,
                    text=True,
                    timeout=20,
                    check=False,
                )

                output = result.stdout + result.stderr
                self.assertEqual(result.returncode, 1, output)
                self.assertIn("will not be treated as missing", output)
                self.assertEqual(self._tree_snapshot(root), before)
                calls = uv_calls.read_text(encoding="utf-8").splitlines()
                self.assertNotIn(
                    "python find --managed-python --no-project 3.13 --no-python-downloads --no-config",
                    calls,
                )
                self.assertNotIn("python install 3.13 --no-config", calls)
                self.assertFalse(
                    any(line.startswith("sync --project ") for line in calls)
                )

    @macos_bootstrap_contract
    def test_apple_python_target_identity_change_during_probe_is_error(self):
        with tempfile.TemporaryDirectory(
            prefix="bootstrap apple target replacement "
        ) as temporary:
            base = Path(temporary)
            root = base / "repo"
            self._make_repository(root)
            self._platform_script(root, "Darwin", "arm64")
            self._fake_uv(root)
            fake_bin = base / "fake bin"
            fake_bin.mkdir()
            developer_dir = base / "Developer Tools"
            clt_python_link = developer_dir / "usr" / "bin" / "python3"
            clt_python = (
                developer_dir
                / "Library"
                / "Frameworks"
                / "Python3.framework"
                / "Versions"
                / "3.13"
                / "bin"
                / "python3"
            )
            clt_python.parent.mkdir(parents=True)
            clt_python.write_text("#!/bin/sh\nexit 91\n", encoding="utf-8")
            clt_python.chmod(0o755)
            clt_python_link.parent.mkdir(parents=True)
            clt_python_link.symlink_to(
                Path(
                    "../../Library/Frameworks/Python3.framework/Versions/3.13/bin/python3"
                )
            )
            expected_runtime = clt_python.resolve()
            shim = fake_bin / "python3"
            shim.write_text(
                "#!/bin/sh\n"
                'case "$*" in\n'
                "  *'print(\"%d.%d.%d\"'*) "
                f"printf '#!/bin/sh\\nexit 91\\n# replaced\\n' > {shlex.quote(str(expected_runtime))}; "
                "printf '3.13.9\\n%s\\n%s\\n%s\\narm64\\n__EMBAID_PYTHON_PROBE_END__\\n' "
                f"{shlex.quote(str(expected_runtime))} "
                f"{shlex.quote(str(clt_python.parent.parent))} "
                f"{shlex.quote(str(clt_python.parent.parent))} ;;\n"
                "  *) exit 92 ;;\n"
                "esac\n",
                encoding="utf-8",
            )
            shim.chmod(0o755)
            xcode_select = fake_bin / "xcode-select"
            xcode_select.write_text(
                "#!/bin/sh\nprintf '%s\\n' " + shlex.quote(str(developer_dir)) + "\n",
                encoding="utf-8",
            )
            xcode_select.chmod(0o755)
            script = root / "tools/setup_cli/setup.sh"
            script.with_name("bootstrap.sh").write_text(
                script.with_name("bootstrap.sh")
                .read_text(encoding="utf-8")
                .replace(
                    'APPLE_PYTHON_SHIM_PATH="/usr/bin/python3"',
                    f"APPLE_PYTHON_SHIM_PATH={shlex.quote(str(shim))}",
                )
                .replace(
                    'XCODE_SELECT_PATH="/usr/bin/xcode-select"',
                    f"XCODE_SELECT_PATH={shlex.quote(str(xcode_select))}",
                )
                .replace(
                    "for path_entry in /opt/homebrew/bin /usr/local/bin "
                    "/usr/bin /bin /usr/sbin /sbin; do",
                    "for path_entry in /usr/bin /bin /usr/sbin /sbin; do",
                ),
                encoding="utf-8",
            )
            uv_calls = root.parent / f"{root.name}-uv-calls.txt"

            result = subprocess.run(
                ["/bin/bash", str(script), "--dry-run"],
                cwd=base,
                env={**os.environ, "PATH": f"{fake_bin}:/usr/bin:/bin"},
                capture_output=True,
                text=True,
                timeout=20,
                check=False,
            )

            output = result.stdout + result.stderr
            self.assertEqual(result.returncode, 1, output)
            self.assertIn("will not be treated as missing", output)
            calls = uv_calls.read_text(encoding="utf-8").splitlines()
            self.assertNotIn(
                "python find --managed-python --no-project 3.13 --no-python-downloads --no-config",
                calls,
            )
            self.assertNotIn("python install 3.13 --no-config", calls)

    @macos_bootstrap_contract
    def test_clt_python_symlink_resolving_outside_developer_directory_is_error(self):
        with tempfile.TemporaryDirectory(
            prefix="bootstrap apple symlink escape "
        ) as temporary:
            base = Path(temporary)
            root = base / "repo"
            self._make_repository(root)
            self._platform_script(root, "Darwin", "arm64")
            self._fake_uv(root)
            fake_bin = base / "fake bin"
            fake_bin.mkdir()
            developer_dir = base / "Developer Tools"
            clt_python_link = developer_dir / "usr" / "bin" / "python3"
            clt_python_link.parent.mkdir(parents=True)
            outside_python = base / "outside" / "python3"
            outside_python.parent.mkdir()
            outside_python.write_text("#!/bin/sh\nexit 91\n", encoding="utf-8")
            outside_python.chmod(0o755)
            clt_python_link.symlink_to(outside_python)
            shim_marker = base / "shim-invoked"
            shim = fake_bin / "python3"
            shim.write_text(
                f"#!/bin/sh\nprintf invoked > {shlex.quote(str(shim_marker))}\nexit 91\n",
                encoding="utf-8",
            )
            shim.chmod(0o755)
            xcode_select = fake_bin / "xcode-select"
            xcode_select.write_text(
                "#!/bin/sh\nprintf '%s\\n' " + shlex.quote(str(developer_dir)) + "\n",
                encoding="utf-8",
            )
            xcode_select.chmod(0o755)
            script = root / "tools/setup_cli/setup.sh"
            script.with_name("bootstrap.sh").write_text(
                script.with_name("bootstrap.sh")
                .read_text(encoding="utf-8")
                .replace(
                    'APPLE_PYTHON_SHIM_PATH="/usr/bin/python3"',
                    f"APPLE_PYTHON_SHIM_PATH={shlex.quote(str(shim))}",
                )
                .replace(
                    'XCODE_SELECT_PATH="/usr/bin/xcode-select"',
                    f"XCODE_SELECT_PATH={shlex.quote(str(xcode_select))}",
                )
                .replace(
                    "for path_entry in /opt/homebrew/bin /usr/local/bin "
                    "/usr/bin /bin /usr/sbin /sbin; do",
                    "for path_entry in /usr/bin /bin /usr/sbin /sbin; do",
                ),
                encoding="utf-8",
            )
            uv_calls = root.parent / f"{root.name}-uv-calls.txt"

            result = subprocess.run(
                ["/bin/bash", str(script), "--dry-run"],
                cwd=base,
                env={**os.environ, "PATH": f"{fake_bin}:/usr/bin:/bin"},
                capture_output=True,
                text=True,
                timeout=20,
                check=False,
            )

            output = result.stdout + result.stderr
            self.assertEqual(result.returncode, 1, output)
            self.assertIn("will not be treated as missing", output)
            self.assertFalse(shim_marker.exists())
            calls = uv_calls.read_text(encoding="utf-8").splitlines()
            self.assertNotIn(
                "python find --managed-python --no-project 3.13 --no-python-downloads --no-config",
                calls,
            )

    @macos_bootstrap_contract
    def test_littlemac_clean_environment_dry_run_shows_all_bootstrap_steps(self):
        with tempfile.TemporaryDirectory(
            prefix="bootstrap littlemac clean dry run "
        ) as temporary:
            base = Path(temporary)
            root = base / "repo"
            self._make_repository(root)
            self._platform_script(root, "Darwin", "arm64")
            fake_bin = base / "fake bin"
            fake_bin.mkdir()
            developer_dir = base / "Library" / "Developer" / "CommandLineTools"
            clt_python_link = developer_dir / "usr" / "bin" / "python3"
            clt_python = (
                developer_dir
                / "Library"
                / "Frameworks"
                / "Python3.framework"
                / "Versions"
                / "3.9"
                / "bin"
                / "python3"
            )
            clt_python.parent.mkdir(parents=True)
            clt_python.write_text("#!/bin/sh\nexit 91\n", encoding="utf-8")
            clt_python.chmod(0o755)
            clt_python_link.parent.mkdir(parents=True)
            clt_python_link.symlink_to(
                Path(
                    "../../Library/Frameworks/Python3.framework/Versions/3.9/bin/python3"
                )
            )
            expected_runtime = clt_python.resolve()
            shim_marker = base / "apple-python-shim-invoked"
            shim = fake_bin / "python3"
            shim.write_text(
                "#!/bin/sh\n"
                f"printf invoked > {shlex.quote(str(shim_marker))}\n"
                'case "$*" in\n'
                "  *'print(\"%d.%d.%d\"'*) printf '3.9.6\\n%s\\n%s\\n%s\\narm64\\n__EMBAID_PYTHON_PROBE_END__\\n' "
                f"{shlex.quote(str(expected_runtime))} "
                f"{shlex.quote(str(clt_python.parent.parent))} "
                f"{shlex.quote(str(clt_python.parent.parent))} ;;\n"
                "  *) exit 91 ;;\n"
                "esac\n",
                encoding="utf-8",
            )
            shim.chmod(0o755)
            xcode_select = fake_bin / "xcode-select"
            xcode_select.write_text(
                "#!/bin/sh\nprintf '%s\\n' " + shlex.quote(str(developer_dir)) + "\n",
                encoding="utf-8",
            )
            xcode_select.chmod(0o755)
            script = root / "tools/setup_cli/setup.sh"
            script.with_name("bootstrap.sh").write_text(
                script.with_name("bootstrap.sh")
                .read_text(encoding="utf-8")
                .replace(
                    'APPLE_PYTHON_SHIM_PATH="/usr/bin/python3"',
                    f"APPLE_PYTHON_SHIM_PATH={shlex.quote(str(shim))}",
                )
                .replace(
                    'XCODE_SELECT_PATH="/usr/bin/xcode-select"',
                    f"XCODE_SELECT_PATH={shlex.quote(str(xcode_select))}",
                )
                .replace(
                    "for path_entry in /opt/homebrew/bin /usr/local/bin "
                    "/usr/bin /bin /usr/sbin /sbin; do",
                    "for path_entry in /usr/bin /bin /usr/sbin /sbin; do",
                ),
                encoding="utf-8",
            )
            before = self._tree_snapshot(root)

            result = subprocess.run(
                [
                    "/bin/bash",
                    str(script),
                    "--dry-run",
                    "--lang",
                    "zh-TW",
                    "--mode",
                    "quick",
                ],
                cwd=base,
                env={**os.environ, "PATH": f"{fake_bin}:/usr/bin:/bin"},
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=20,
                check=False,
            )

            output = result.stdout + result.stderr
            self.assertEqual(result.returncode, 2, output)
            self.assertIn("uv：Missing", output)
            self.assertIn("CLI Python（>=3.13）：Incompatible", output)
            self.assertIn(
                "固定的 Astral Apple Silicon 發行版準備 uv 0.13.13、驗證 SHA-256",
                output,
            )
            self.assertIn("使用 uv 下載 CPython 3.13 至 .setup/python/", output)
            self.assertIn("執行 uv sync --project tools/setup_cli --locked", output)
            self.assertTrue(shim_marker.exists())
            self.assertEqual(self._tree_snapshot(root), before)
            self.assertFalse((root / ".setup").exists())
            self.assertFalse((root / "tools/setup_cli/.venv").exists())

    @macos_bootstrap_contract
    def test_developer_directory_probe_error_keeps_python_state_unknown(self):
        with tempfile.TemporaryDirectory(
            prefix="bootstrap xcode probe error "
        ) as temporary:
            base = Path(temporary)
            root = base / "repo"
            self._make_repository(root)
            self._platform_script(root, "Darwin", "arm64")
            fake_bin = base / "fake bin"
            fake_bin.mkdir()
            shim = fake_bin / "python3"
            shim_marker = base / "python-shim-was-invoked"
            shim.write_text(
                f"#!/bin/sh\nprintf invoked > {shlex.quote(str(shim_marker))}\nexit 1\n",
                encoding="utf-8",
            )
            shim.chmod(0o755)
            xcode_select = fake_bin / "xcode-select"
            xcode_select.write_text(
                "#!/bin/sh\nprintf '%s\\n' \"$*\" >> "
                f"{shlex.quote(str(base / 'xcode-select-calls'))}\n"
                "echo probe-error >&2\nexit 7\n",
                encoding="utf-8",
            )
            xcode_select.chmod(0o755)
            self._fake_uv(root)
            script = root / "tools/setup_cli/setup.sh"
            source = script.with_name("bootstrap.sh").read_text(encoding="utf-8")
            source = source.replace(
                'APPLE_PYTHON_SHIM_PATH="/usr/bin/python3"',
                f"APPLE_PYTHON_SHIM_PATH={shlex.quote(str(shim))}",
            ).replace(
                'XCODE_SELECT_PATH="/usr/bin/xcode-select"',
                f"XCODE_SELECT_PATH={shlex.quote(str(xcode_select))}",
            )
            script.with_name("bootstrap.sh").write_text(source, encoding="utf-8")
            decoy_marker = self._isolate_python_fallback_fixture(
                script, fake_bin, base / "runner-fixed-python-bin"
            )
            uv_calls = root.parent / f"{root.name}-uv-calls.txt"

            result = subprocess.run(
                ["/bin/bash", str(script), "--dry-run"],
                cwd=base,
                env={**os.environ, "PATH": str(fake_bin)},
                capture_output=True,
                text=True,
                timeout=20,
                check=False,
            )

            self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
            self.assertIn(
                "will not be treated as missing", result.stdout + result.stderr
            )
            self.assertFalse(shim_marker.exists())
            self.assertFalse(decoy_marker.exists())
            self.assertEqual(
                (base / "xcode-select-calls").read_text().splitlines(), ["-p", "-p"]
            )
            calls = uv_calls.read_text(encoding="utf-8").splitlines()
            self.assertNotIn(
                "python find --managed-python --no-project 3.13 --no-python-downloads --no-config",
                calls,
            )
            self.assertFalse(
                any(line.startswith("python install 3.13") for line in calls)
            )

    @macos_bootstrap_contract
    def test_developer_directory_probe_unexpected_failure_is_not_missing(self):
        with tempfile.TemporaryDirectory(
            prefix="bootstrap xcode unknown "
        ) as temporary:
            base = Path(temporary)
            root = base / "repo"
            self._make_repository(root)
            self._platform_script(root, "Darwin", "arm64")
            fake_bin = base / "fake bin"
            fake_bin.mkdir()
            shim = fake_bin / "python3"
            shim.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
            shim.chmod(0o755)
            xcode_select = fake_bin / "xcode-select"
            xcode_select.write_text(
                "#!/bin/sh\nprintf '%s\\n' \"$*\" >> "
                f"{shlex.quote(str(base / 'xcode-select-calls'))}\n"
                "echo unexpected >&2\nexit 2\n",
                encoding="utf-8",
            )
            xcode_select.chmod(0o755)
            self._fake_uv(root)
            script = root / "tools/setup_cli/setup.sh"
            source = script.with_name("bootstrap.sh").read_text(encoding="utf-8")
            source = source.replace(
                'APPLE_PYTHON_SHIM_PATH="/usr/bin/python3"',
                f"APPLE_PYTHON_SHIM_PATH={shlex.quote(str(shim))}",
            ).replace(
                'XCODE_SELECT_PATH="/usr/bin/xcode-select"',
                f"XCODE_SELECT_PATH={shlex.quote(str(xcode_select))}",
            )
            script.with_name("bootstrap.sh").write_text(source, encoding="utf-8")
            decoy_marker = self._isolate_python_fallback_fixture(
                script, fake_bin, base / "runner-fixed-python-bin"
            )

            result = subprocess.run(
                ["/bin/bash", str(script), "--dry-run"],
                cwd=base,
                env={**os.environ, "PATH": str(fake_bin)},
                capture_output=True,
                text=True,
                timeout=20,
                check=False,
            )

            self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
            self.assertIn(
                "will not be treated as missing", result.stdout + result.stderr
            )
            self.assertFalse(decoy_marker.exists())
            self.assertEqual(
                (base / "xcode-select-calls").read_text().splitlines(), ["-p", "-p"]
            )

    @macos_bootstrap_contract
    def test_unprepared_dry_run_only_probes_uv_without_install_or_sync(self):
        with tempfile.TemporaryDirectory(prefix="bootstrap fake uv ") as temporary:
            base = Path(temporary)
            root = base / "repo with spaces"
            self._make_repository(root)
            self._platform_script(root, "Darwin", "arm64")
            uv_dir = root / ".setup/bootstrap-uv"
            uv_dir.mkdir(parents=True)
            call_log = base / "uv-calls.txt"
            fake_uv = uv_dir / "uv"
            fake_uv.write_text(
                "#!/bin/sh\n"
                f"printf '%s\\n' \"$*\" >> {str(call_log)!r}\n"
                'case "$*" in\n'
                "  --version) echo 'uv 0.13.13' ;;\n"
                "  'sync --help') echo '--locked --no-python-downloads --no-config --python' ;;\n"
                "  'python find --help') echo '--managed-python --no-python-downloads --no-config' ;;\n"
                "  'python install --help') echo '--no-config' ;;\n"
                "  'python find --managed-python --no-project 3.13 --no-python-downloads --no-config')\n"
                "    echo 'No interpreter found for Python 3.13' >&2; exit 1 ;;\n"
                "  *) echo 'unexpected invocation' >&2; exit 90 ;;\n"
                "esac\n",
                encoding="utf-8",
            )
            fake_uv.chmod(0o755)
            script = root / "tools/setup_cli/setup.sh"
            script.with_name("bootstrap.sh").write_text(
                script.with_name("bootstrap.sh")
                .read_text(encoding="utf-8")
                .replace(
                    "for path_entry in /opt/homebrew/bin /usr/local/bin /usr/bin /bin /usr/sbin /sbin; do",
                    "for path_entry in /usr/bin /bin /usr/sbin /sbin; do",
                ),
                encoding="utf-8",
            )
            before = self._tree_snapshot(root)

            result = subprocess.run(
                ["/bin/bash", str(root / "tools/setup_cli/setup.sh"), "--dry-run"],
                cwd=base,
                capture_output=True,
                text=True,
                timeout=20,
                check=False,
                env={
                    **os.environ,
                    "PATH": f"{uv_dir}:/usr/bin:/bin",
                },
            )
            self.assertIn(result.returncode, (1, 2), result.stdout + result.stderr)
            if result.returncode == 2:
                self.assertIn(
                    "full manifest validation pending Python availability",
                    result.stdout,
                )
            self.assertNotIn("Repository: Validated", result.stdout)
            calls = call_log.read_text(encoding="utf-8").splitlines()
            self.assertFalse(any(line.startswith("sync --project ") for line in calls))
            self.assertNotIn("python install 3.13", calls)
            self.assertEqual(self._tree_snapshot(root), before)

    @macos_bootstrap_contract
    def test_first_uv_install_publishes_only_after_verification_and_cleans_staging(
        self,
    ):
        with tempfile.TemporaryDirectory(prefix="bootstrap uv install ") as temporary:
            base = Path(temporary)
            root = base / "repo with spaces"
            self._make_repository(root)
            archive = base / "synthetic-uv.tar.gz"
            uv_log = base / "uv-actions.txt"
            self._make_uv_archive(archive, uv_log)
            digest = hashlib.sha256(archive.read_bytes()).hexdigest()
            curl_log = base / "curl-args.txt"
            self._prepare_install_script(root, archive, digest, curl_log)
            home = base / "isolated-home"
            home.mkdir()
            result = self._run_tty(
                root / "tools/setup_cli/setup.sh",
                ["--mode", "quick"],
                env={
                    **os.environ,
                    "PATH": f"{BASE_PYTHON.parent}:/usr/bin:/bin",
                    "HOME": str(home),
                    "BOOTSTRAP_TEST_ARCHIVE": str(archive),
                    "BOOTSTRAP_CURL_LOG": str(curl_log),
                    "UV_PROJECT_ENVIRONMENT": str(base / "wrong-venv"),
                    "VIRTUAL_ENV": str(base / "wrong-active-venv"),
                },
                replies="",
                expected_prompts=_bootstrap_authorization_interactions("en"),
            )
            output = result.stdout + result.stderr
            self.assertEqual(result.returncode, 1, output)
            self.assertIn("Locked CLI dependency synchronization failed", output)
            installed_uv = root / ".setup/bootstrap-uv/uv"
            self.assertTrue(installed_uv.is_file())
            self.assertEqual(curl_log.read_text(encoding="utf-8").splitlines()[0], "-q")
            self.assertFalse(list((root / ".setup").glob(".bootstrap-uv-download.*")))
            calls = uv_log.read_text(encoding="utf-8")
            self.assertIn("sync --project", calls)
            self.assertIn("--locked", calls)
            self.assertIn("--no-python-downloads", calls)
            self.assertIn("--no-config", calls)
            self.assertIn(
                f"UV_PROJECT_ENVIRONMENT={root.resolve()}/tools/setup_cli/.venv", calls
            )
            selected_python = Path(
                next(
                    line.partition("=")[2]
                    for line in calls.splitlines()
                    if line.startswith("UV_PYTHON=")
                )
            )
            self.assertEqual(selected_python.resolve(), BASE_PYTHON.resolve())
            self.assertIn("VIRTUAL_ENV=unset", calls)
            self.assertFalse((root / "tools/setup_cli/.venv").exists())

    def test_pinned_uv_checksum_matches_official_release_record(self):
        source = BOOTSTRAP_SCRIPT.read_text(encoding="utf-8")
        self.assertIn('UV_BOOTSTRAP_VERSION="0.13.13"', source)
        self.assertIn('UV_ARCHIVE_NAME="uv-aarch64-apple-darwin.tar.gz"', source)
        self.assertIn(
            'UV_BOOTSTRAP_SHA256="9e859ab62a9ad9a37ad8f33bb6982fd1529f1d6cd166355b77eb30fec703a5e5"',
            source,
        )

    @macos_bootstrap_contract
    def test_successful_bootstrap_handoff_removes_staging_and_exposes_managed_uv(self):
        with tempfile.TemporaryDirectory(prefix="bootstrap uv handoff ") as temporary:
            base = Path(temporary)
            root = base / "repo"
            self._make_repository(root)
            archive = base / "synthetic-uv.tar.gz"
            uv_log = base / "uv-actions.txt"
            helper = root / "test-tools/create-ready-cli.py"
            helper.parent.mkdir(parents=True)
            helper.write_text(
                "from pathlib import Path\n"
                "import shutil, subprocess, sys\n"
                "target, root = map(Path, sys.argv[1:])\n"
                "subprocess.run([sys.executable, '-I', '-B', '-m', 'venv', '--without-pip', str(target)], check=True, timeout=20)\n"
                "python = target / 'bin/python'\n"
                "site = Path(subprocess.check_output([str(python), '-I', '-B', '-c', 'import sysconfig; print(sysconfig.get_path(\"purelib\"))'], text=True).strip())\n"
                "shutil.copytree(root / 'tools/setup_cli/setup_cli', site / 'setup_cli')\n"
                "rich = site / 'rich'; rich.mkdir()\n"
                "(rich / '__init__.py').write_text('')\n"
                "(rich / 'console.py').write_text('class Console:\\n    def __init__(self, **kwargs): pass\\n')\n"
                "(site / 'setup_cli/doctor.py').write_text('')\n"
                "wizard_lines = [\n"
                "    \"if __name__ == '__main__':\",\n"
                "    '    import json, os, shutil, sys',\n"
                "    '    from pathlib import Path',\n"
                "    \"    root = Path(sys.argv[sys.argv.index('--root') + 1])\",\n"
                "    \"    clean = not list((root / '.setup').glob('.bootstrap-uv-download.*'))\",\n"
                "    \"    uv = shutil.which('uv') or ''\",\n"
                "    \"    handoff = {'clean': clean, 'uv': uv, 'api_base': os.environ.get('EMBAID_SETUP_API_BASE_PYTHON', ''), 'identity': os.environ.get('EMBAID_SETUP_API_BASE_PYTHON_IDENTITY', '')}\",\n"
                "    \"    (root / 'wizard-handoff.txt').write_text(json.dumps(handoff))\",\n"
                "    '    raise SystemExit(29)',\n"
                "]\n"
                "(site / 'setup_cli/wizard.py').write_text(chr(10).join(wizard_lines))\n",
                encoding="utf-8",
            )
            self._make_uv_archive(archive, uv_log, sync_helper=helper, repo_root=root)
            curl_log = base / "curl-args.txt"
            self._prepare_install_script(
                root,
                archive,
                hashlib.sha256(archive.read_bytes()).hexdigest(),
                curl_log,
            )
            home = base / "home"
            home.mkdir()
            result = self._run_tty(
                root / "tools/setup_cli/setup.sh",
                ["--mode", "quick"],
                env={
                    **os.environ,
                    "PATH": f"{BASE_PYTHON.parent}:/usr/bin:/bin",
                    "HOME": str(home),
                    "BOOTSTRAP_TEST_ARCHIVE": str(archive),
                    "BOOTSTRAP_CURL_LOG": str(curl_log),
                },
                replies="",
                expected_prompts=_bootstrap_authorization_interactions("en"),
            )
            self.assertEqual(result.returncode, 29, result.stdout + result.stderr)
            handoff = json.loads(
                (root / "wizard-handoff.txt").read_text(encoding="utf-8")
            )
            self.assertTrue(handoff["clean"])
            self.assertEqual(
                handoff["uv"], str(root.resolve() / ".setup/bootstrap-uv/uv")
            )
            self.assertTrue(handoff["api_base"])
            self.assertEqual(len(handoff["identity"].splitlines()), 2)
            self.assertTrue((root / "tools/setup_cli/.venv/pyvenv.cfg").is_file())

    @macos_bootstrap_contract
    def test_uv_download_authorization_rejection_has_no_filesystem_mutation(self):
        with tempfile.TemporaryDirectory(prefix="bootstrap uv decline ") as temporary:
            base = Path(temporary)
            root = base / "repo"
            self._make_repository(root)
            archive = base / "synthetic-uv.tar.gz"
            self._make_uv_archive(archive, base / "uv-actions.txt")
            curl_log = base / "curl-args.txt"
            self._prepare_install_script(
                root,
                archive,
                hashlib.sha256(archive.read_bytes()).hexdigest(),
                curl_log,
            )
            before = self._tree_snapshot(root)
            home = base / "home"
            home.mkdir()
            result = self._run_tty(
                root / "tools/setup_cli/setup.sh",
                ["--lang", "zh-TW"],
                env={
                    **os.environ,
                    "PATH": f"{BASE_PYTHON.parent}:/usr/bin:/bin",
                    "HOME": str(home),
                    "BOOTSTRAP_TEST_ARCHIVE": str(archive),
                    "BOOTSTRAP_CURL_LOG": str(curl_log),
                },
                replies="y\nn\n",
            )
            self.assertEqual(result.returncode, 130, result.stdout + result.stderr)
            self.assertIn("uv 0.13.13，並放入 Repository", result.stdout)
            self.assertNotIn("\ufffd", result.stdout)
            self.assertEqual(self._tree_snapshot(root), before)
            self.assertFalse(curl_log.exists())

    @macos_bootstrap_contract
    def test_api_venv_interpreter_symlink_is_not_selected_as_cli_base_python(self):
        with tempfile.TemporaryDirectory(prefix="bootstrap api python ") as temporary:
            base = Path(temporary)
            root = base / "repo"
            self._make_repository(root)
            self._platform_script(root, "Darwin", "arm64")
            api_venv = root / "apps/api/.venv"
            subprocess.run(
                [sys.executable, "-m", "venv", "--without-pip", str(api_venv)],
                check=True,
                timeout=20,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            self._fake_uv(root)
            script = root / "tools/setup_cli/setup.sh"
            source = (
                script.with_name("bootstrap.sh")
                .read_text(encoding="utf-8")
                .replace(
                    "for path_entry in /opt/homebrew/bin /usr/local/bin /usr/bin /bin /usr/sbin /sbin; do",
                    f'for path_entry in "$ROOT/.setup/bootstrap-uv" {shlex.quote(str(api_venv / "bin"))} /usr/bin /bin; do',
                )
            )
            script.with_name("bootstrap.sh").write_text(source, encoding="utf-8")
            result = subprocess.run(
                ["/bin/bash", str(script), "--dry-run"],
                cwd=base,
                env={**os.environ, "PATH": f"{api_venv / 'bin'}:/usr/bin:/bin"},
                capture_output=True,
                text=True,
                timeout=20,
                check=False,
            )
            self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
            self.assertIn("CLI Python (>=3.13): Incompatible", result.stdout)
            calls = (base / f"{root.name}-uv-calls.txt").read_text(encoding="utf-8")
            self.assertIn("python find --managed-python --no-project 3.13", calls)
            self.assertFalse((root / "tools/setup_cli/.venv").exists())

    @macos_bootstrap_contract
    def test_cli_venv_internal_path_changed_after_approval_blocks_sync(self):
        with tempfile.TemporaryDirectory(prefix="bootstrap venv race ") as temporary:
            base = Path(temporary)
            root = base / "repo"
            self._make_repository(root)
            self._platform_script(root, "Darwin", "arm64")
            cli_venv = root / "tools/setup_cli/.venv"
            subprocess.run(
                [sys.executable, "-m", "venv", "--without-pip", str(cli_venv)],
                check=True,
                timeout=20,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            python = cli_venv / "bin/python"
            purelib = Path(
                subprocess.check_output(
                    [
                        str(python),
                        "-I",
                        "-B",
                        "-c",
                        "import sysconfig;print(sysconfig.get_path('purelib'))",
                    ],
                    text=True,
                    timeout=10,
                ).strip()
            )
            outside = base / "outside-site-packages"
            outside.mkdir()
            archive = base / "synthetic-uv.tar.gz"
            uv_log = base / "uv-actions.txt"
            self._make_uv_archive(archive, uv_log)
            curl_log = base / "curl-args.txt"
            self._prepare_install_script(
                root,
                archive,
                hashlib.sha256(archive.read_bytes()).hexdigest(),
                curl_log,
            )
            home = base / "home"
            home.mkdir()
            result = self._run_tty(
                root / "tools/setup_cli/setup.sh",
                [],
                env={
                    **os.environ,
                    "PATH": f"{BASE_PYTHON.parent}:/usr/bin:/bin",
                    "HOME": str(home),
                    "BOOTSTRAP_TEST_ARCHIVE": str(archive),
                    "BOOTSTRAP_CURL_LOG": str(curl_log),
                    "BOOTSTRAP_TEST_SITE": str(purelib),
                    "BOOTSTRAP_TEST_OUTSIDE": str(outside),
                },
                replies="y\ny\ny\n",
            )
            output = result.stdout + result.stderr
            self.assertEqual(result.returncode, 2, output)
            self.assertIn("changed during download", output)
            self.assertTrue(purelib.is_symlink())
            self.assertEqual(list(outside.iterdir()), [])
            if uv_log.exists():
                self.assertNotIn("sync --project", uv_log.read_text(encoding="utf-8"))

    @macos_bootstrap_contract
    def test_failed_uv_archive_attempt_cleans_owned_staging_and_can_retry(self):
        with tempfile.TemporaryDirectory(prefix="bootstrap uv retry ") as temporary:
            base = Path(temporary)
            root = base / "repo"
            self._make_repository(root)
            archive = base / "synthetic-uv.tar.gz"
            uv_log = base / "uv-actions.txt"
            self._make_uv_archive(archive, uv_log)
            curl_log = base / "curl-args.txt"
            official_digest = (
                "9e859ab62a9ad9a37ad8f33bb6982fd1529f1d6cd166355b77eb30fec703a5e5"
            )
            self._prepare_install_script(root, archive, official_digest, curl_log)
            home = base / "home"
            home.mkdir()
            common_env = {
                **os.environ,
                "PATH": f"{BASE_PYTHON.parent}:/usr/bin:/bin",
                "HOME": str(home),
                "BOOTSTRAP_TEST_ARCHIVE": str(archive),
                "BOOTSTRAP_CURL_LOG": str(curl_log),
            }
            mismatch = self._run_tty(
                root / "tools/setup_cli/setup.sh",
                [],
                env=common_env,
                replies="",
                expected_prompts=_bootstrap_authorization_interactions("en"),
            )
            self.assertEqual(mismatch.returncode, 1, mismatch.stdout + mismatch.stderr)
            self.assertIn("checksum did not match", mismatch.stdout + mismatch.stderr)
            self.assertFalse((root / ".setup/bootstrap-uv").exists())
            self.assertFalse((root / ".setup").exists())

            digest = hashlib.sha256(archive.read_bytes()).hexdigest()
            self._prepare_install_script(root, archive, digest, curl_log)
            retry = self._run_tty(
                root / "tools/setup_cli/setup.sh",
                [],
                env=common_env,
                replies="",
                expected_prompts=_bootstrap_authorization_interactions("en"),
            )
            self.assertEqual(retry.returncode, 1, retry.stdout + retry.stderr)
            self.assertTrue((root / ".setup/bootstrap-uv/uv").is_file())
            self.assertFalse(list((root / ".setup").glob(".bootstrap-uv-download.*")))

    @macos_bootstrap_contract
    def test_failed_uv_download_leaves_no_destination_and_no_python_or_sync_action(
        self,
    ):
        with tempfile.TemporaryDirectory(
            prefix="bootstrap uv download failure "
        ) as temporary:
            base = Path(temporary)
            root = base / "repo"
            self._make_repository(root)
            archive = base / "unused.tar.gz"
            self._make_uv_archive(archive, base / "uv-actions.txt")
            curl_log = base / "curl-args.txt"
            self._prepare_install_script(
                root,
                archive,
                hashlib.sha256(archive.read_bytes()).hexdigest(),
                curl_log,
            )
            home = base / "home"
            home.mkdir()
            result = self._run_tty(
                root / "tools/setup_cli/setup.sh",
                [],
                env={
                    **os.environ,
                    "PATH": f"{BASE_PYTHON.parent}:/usr/bin:/bin",
                    "HOME": str(home),
                    "BOOTSTRAP_TEST_ARCHIVE": str(archive),
                    "BOOTSTRAP_CURL_LOG": str(curl_log),
                    "BOOTSTRAP_CURL_FAIL": "1",
                },
                replies="",
                expected_prompts=_bootstrap_authorization_interactions("en"),
            )
            self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
            self.assertFalse((root / ".setup/bootstrap-uv").exists())
            self.assertFalse((root / ".setup").exists())
            self.assertFalse((root / "tools/setup_cli/.venv").exists())

    @macos_bootstrap_contract
    def test_uv_download_timeout_uses_bounded_low_speed_policy_and_cleans_up(
        self,
    ):
        for language in ("en", "zh-TW"):
            with (
                self.subTest(language=language),
                tempfile.TemporaryDirectory(
                    prefix="bootstrap uv timeout "
                ) as temporary,
            ):
                base = Path(temporary)
                root = base / "repo"
                self._make_repository(root)
                archive = base / "unused.tar.gz"
                self._make_uv_archive(archive, base / "uv-actions.txt")
                curl_log = base / "curl-args.txt"
                self._prepare_install_script(
                    root,
                    archive,
                    hashlib.sha256(archive.read_bytes()).hexdigest(),
                    curl_log,
                )
                home = base / "home"
                home.mkdir()
                result = self._run_tty(
                    root / "tools/setup_cli/setup.sh",
                    ["--lang", language],
                    env={
                        **os.environ,
                        "PATH": f"{BASE_PYTHON.parent}:/usr/bin:/bin",
                        "HOME": str(home),
                        "BOOTSTRAP_TEST_ARCHIVE": str(archive),
                        "BOOTSTRAP_CURL_LOG": str(curl_log),
                        "BOOTSTRAP_CURL_EXIT_CODE": "28",
                    },
                    replies="",
                    expected_prompts=_bootstrap_authorization_interactions(language),
                )
                output = result.stdout + result.stderr
                self.assertEqual(result.returncode, 1, output)
                if language == "en":
                    self.assertIn("download timed out", output)
                    self.assertIn("rerun Bootstrap", output)
                else:
                    self.assertIn("下載逾時", output)
                    self.assertIn("重新執行 Bootstrap", output)
                curl_args = curl_log.read_text(encoding="utf-8").splitlines()
                self.assertEqual(curl_args[0], "-q")
                for option, value in (
                    ("--connect-timeout", "15"),
                    ("--max-time", "1800"),
                    ("--speed-limit", "1024"),
                    ("--speed-time", "60"),
                    ("--max-filesize", "104857600"),
                ):
                    option_index = curl_args.index(option)
                    self.assertEqual(curl_args[option_index + 1], value)
                self.assertIn("--proto", curl_args)
                self.assertIn("=https", curl_args)
                self.assertIn("--proto-redir", curl_args)
                self.assertIn("--tlsv1.2", curl_args)
                self.assertFalse((root / ".setup").exists())
                self.assertFalse((root / "tools/setup_cli/.venv").exists())
                self.assertFalse((root / "apps/api/.venv").exists())
                self.assertFalse((root / ".setup/python").exists())
                self.assertFalse((base / "uv-actions.txt").exists())
                self.assertNotIn("setup_cli.wizard", output)

    @macos_bootstrap_contract
    def test_uv_extraction_failure_removes_only_owned_staging(self):
        with tempfile.TemporaryDirectory(
            prefix="bootstrap uv extract failure "
        ) as temporary:
            base = Path(temporary)
            root = base / "repo"
            self._make_repository(root)
            archive = base / "synthetic-uv.tar.gz"
            self._make_uv_archive(archive, base / "uv-actions.txt")
            curl_log = base / "curl-args.txt"
            self._prepare_install_script(
                root,
                archive,
                hashlib.sha256(archive.read_bytes()).hexdigest(),
                curl_log,
                fail_tar_extract=True,
            )
            home = base / "home"
            home.mkdir()
            result = self._run_tty(
                root / "tools/setup_cli/setup.sh",
                [],
                env={
                    **os.environ,
                    "PATH": f"{BASE_PYTHON.parent}:/usr/bin:/bin",
                    "HOME": str(home),
                    "BOOTSTRAP_TEST_ARCHIVE": str(archive),
                    "BOOTSTRAP_CURL_LOG": str(curl_log),
                },
                replies="",
                expected_prompts=_bootstrap_authorization_interactions("en"),
            )
            self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
            self.assertIn(
                "could not be extracted safely", result.stdout + result.stderr
            )
            self.assertFalse((root / ".setup/bootstrap-uv").exists())
            self.assertFalse((root / ".setup").exists())
            self.assertFalse((root / "tools/setup_cli/.venv").exists())

    @macos_bootstrap_contract
    def test_managed_python_failure_stops_before_sync(self):
        with tempfile.TemporaryDirectory(
            prefix="bootstrap python failure "
        ) as temporary:
            base = Path(temporary)
            root = base / "repo"
            self._make_repository(root)
            tool_bin = root / "test-tools"
            tool_bin.mkdir()
            calls = base / "uv-actions.txt"
            uv = root / ".setup/bootstrap-uv/uv"
            uv.parent.mkdir(parents=True)
            self._write_managed_python_uv(uv, calls, install_fails=True)
            self._platform_script(root, "Darwin", "arm64")
            source = (root / "tools/setup_cli/bootstrap.sh").read_text(encoding="utf-8")
            source = source.replace(
                "for path_entry in /opt/homebrew/bin /usr/local/bin /usr/bin /bin /usr/sbin /sbin; do",
                'for path_entry in "$ROOT/test-tools"; do',
            )
            (root / "tools/setup_cli/bootstrap.sh").write_text(source, encoding="utf-8")
            result = self._run_tty(
                root / "tools/setup_cli/setup.sh",
                [],
                env={**os.environ, "PATH": str(tool_bin), "HOME": str(base)},
                replies="y\ny\ny\n",
            )
            self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
            self.assertIn("could not prepare CPython", result.stdout + result.stderr)
            self.assertIn("python install 3.13 --no-config", calls.read_text())
            self.assertNotIn("sync --project", calls.read_text())

    @macos_bootstrap_contract
    def test_managed_python_is_scoped_and_locked_sync_uses_its_verified_identity(self):
        with tempfile.TemporaryDirectory(
            prefix="bootstrap python managed "
        ) as temporary:
            base = Path(temporary)
            root = base / "repo"
            self._make_repository(root)
            tool_bin = root / "test-tools"
            tool_bin.mkdir()
            calls = base / "uv-actions.txt"
            fake_python = base / "managed-python-wrapper"
            uv = root / ".setup/bootstrap-uv/uv"
            uv.parent.mkdir(parents=True)
            managed_path = root / ".setup/python/cpython-test/bin/python3.13"
            self._write_fake_managed_python(fake_python, managed_path)
            self._write_managed_python_uv(uv, calls, fake_python=fake_python)
            self._platform_script(root, "Darwin", "arm64")
            source = (root / "tools/setup_cli/bootstrap.sh").read_text(encoding="utf-8")
            source = source.replace(
                "for path_entry in /opt/homebrew/bin /usr/local/bin /usr/bin /bin /usr/sbin /sbin; do",
                'for path_entry in "$ROOT/test-tools"; do',
            )
            (root / "tools/setup_cli/bootstrap.sh").write_text(source, encoding="utf-8")
            result = self._run_tty(
                root / "tools/setup_cli/setup.sh",
                [],
                env={**os.environ, "PATH": str(tool_bin), "HOME": str(base)},
                replies="y\ny\ny\n",
            )
            output = result.stdout + result.stderr
            self.assertEqual(result.returncode, 1, output)
            self.assertIn("Locked CLI dependency synchronization failed", output)
            self.assertTrue(managed_path.is_file())
            self.assertIn(str(managed_path), calls.read_text())
            self.assertIn(
                f"UV_PROJECT_ENVIRONMENT={root.resolve()}/tools/setup_cli/.venv",
                calls.read_text(),
            )
            self.assertIn("UV_PYTHON_DOWNLOADS=never", calls.read_text())
            self.assertFalse((root / "apps/api/.venv").exists())

    @staticmethod
    def _make_uv_archive(
        archive: Path,
        uv_log: Path,
        *,
        sync_helper: Path | None = None,
        repo_root: Path | None = None,
    ) -> None:
        archive.parent.mkdir(parents=True, exist_ok=True)
        sync_branch = (
            f'    "$UV_PYTHON" -I -B {shlex.quote(str(sync_helper))} "$UV_PROJECT_ENVIRONMENT" {shlex.quote(str(repo_root))} ;;\n'
            if sync_helper is not None and repo_root is not None
            else "    exit 73 ;;\n"
        )
        executable = (
            "#!/bin/sh\n"
            'case "$*" in\n'
            "  --version) echo 'uv 0.13.13' ;;\n"
            "  'sync --help') echo '--locked --no-python-downloads --no-config --python' ;;\n"
            "  'python find --help') echo '--managed-python --no-python-downloads --no-config' ;;\n"
            "  'python install --help') echo '--no-config' ;;\n"
            "  'python find --managed-python --no-project 3.13 --no-python-downloads --no-config') echo 'No interpreter found for Python 3.13' >&2; exit 1 ;;\n"
            "  sync\\ --project*)\n"
            f"    printf '%s\\n' \"$*\" >> '{uv_log}'\n"
            f'    printf \'UV_PROJECT_ENVIRONMENT=%s\\nUV_PYTHON=%s\\nUV_PYTHON_DOWNLOADS=%s\\nVIRTUAL_ENV=%s\\n\' "${{UV_PROJECT_ENVIRONMENT-unset}}" "${{UV_PYTHON-unset}}" "${{UV_PYTHON_DOWNLOADS-unset}}" "${{VIRTUAL_ENV-unset}}" >> \'{uv_log}\'\n'
            f"{sync_branch}"
            "  *) exit 90 ;;\n"
            "esac\n"
        )
        with tarfile.open(archive, "w:gz") as bundle:
            directory = tarfile.TarInfo("uv-aarch64-apple-darwin/")
            directory.type = tarfile.DIRTYPE
            directory.mode = 0o755
            bundle.addfile(directory)
            info = tarfile.TarInfo("uv-aarch64-apple-darwin/uv")
            info.type = tarfile.REGTYPE
            info.mode = 0o755
            info.size = len(executable.encode())
            import io

            bundle.addfile(info, io.BytesIO(executable.encode()))

    @staticmethod
    def _prepare_install_script(
        root: Path,
        archive: Path,
        checksum: str,
        curl_log: Path,
        *,
        fail_tar_extract: bool = False,
    ) -> None:
        fake_curl = root / "test-tools/curl"
        fake_curl.parent.mkdir(parents=True, exist_ok=True)
        python_candidate = fake_curl.parent / "python3.13"
        if not python_candidate.exists() and not python_candidate.is_symlink():
            python_candidate.symlink_to(BASE_PYTHON)
        fake_curl.write_text(
            "#!/bin/sh\n"
            f'for argument in "$@"; do '
            f"printf '%s\\n' \"$argument\"; done >> {shlex.quote(str(curl_log))}\n"
            'if [ -n "${BOOTSTRAP_CURL_EXIT_CODE:-}" ]; then '
            'exit "$BOOTSTRAP_CURL_EXIT_CODE"; fi\n'
            'if [ "${BOOTSTRAP_CURL_FAIL:-}" = "1" ]; then exit 22; fi\n'
            'output=""\n'
            'while [ "$#" -gt 0 ]; do\n'
            '  if [ "$1" = "--output" ]; then output=$2; shift 2; else shift; fi\n'
            "done\n"
            f'/bin/cp {shlex.quote(str(archive))} "$output"\n'
            'if [ -n "${BOOTSTRAP_TEST_SITE:-}" ]; then /bin/rm -rf "$BOOTSTRAP_TEST_SITE"; /bin/ln -s "$BOOTSTRAP_TEST_OUTSIDE" "$BOOTSTRAP_TEST_SITE"; fi\n',
            encoding="utf-8",
        )
        fake_curl.chmod(0o755)
        script = root / "tools/setup_cli/setup.sh"
        source = script.with_name("bootstrap.sh").read_text(encoding="utf-8")
        source = source.replace(
            'UV_BOOTSTRAP_SHA256="9e859ab62a9ad9a37ad8f33bb6982fd1529f1d6cd166355b77eb30fec703a5e5"',
            f'UV_BOOTSTRAP_SHA256="{checksum}"',
        )
        source = source.replace("/usr/bin/curl", shlex.quote(str(fake_curl)))
        if fail_tar_extract:
            fake_tar = root / "test-tools/tar"
            fake_tar.write_text(
                "#!/bin/sh\n"
                'if [ "$1" = "-xzf" ]; then exit 42; fi\n'
                'exec /usr/bin/tar "$@"\n',
                encoding="utf-8",
            )
            fake_tar.chmod(0o755)
            source = source.replace("/usr/bin/tar", shlex.quote(str(fake_tar)))
        original_search = (
            "for path_entry in /opt/homebrew/bin /usr/local/bin "
            "/usr/bin /bin /usr/sbin /sbin; do"
        )
        isolated_search = (
            f"for path_entry in {shlex.quote(str(root / 'test-tools'))}; do"
        )
        if original_search in source:
            source = source.replace(original_search, isolated_search, 1)
        elif isolated_search not in source:
            raise AssertionError("Bootstrap executable search fixture was not isolated")
        script.with_name("bootstrap.sh").write_text(source, encoding="utf-8")

    def _write_managed_python_uv(
        self,
        uv: Path,
        log: Path,
        *,
        install_fails: bool = False,
        fake_python: Path | None = None,
    ) -> None:
        install_body = (
            "exit 66"
            if install_fails
            else (
                f'/bin/mkdir -p "$UV_PYTHON_INSTALL_DIR/cpython-test/bin"\n'
                f'/bin/cp {shlex.quote(str(fake_python))} "$UV_PYTHON_INSTALL_DIR/cpython-test/bin/python3.13"\n'
                '/bin/chmod 755 "$UV_PYTHON_INSTALL_DIR/cpython-test/bin/python3.13"\n'
                "exit 0"
            )
        )
        managed_file = '"$UV_PYTHON_INSTALL_DIR/cpython-test/bin/python3.13"'
        uv.write_text(
            "#!/bin/sh\n"
            f"printf '%s\\n' \"$*\" >> {shlex.quote(str(log))}\n"
            'case "$*" in\n'
            "  --version) echo 'uv 0.13.13' ;;\n"
            "  'sync --help') echo '--locked --no-python-downloads --no-config --python' ;;\n"
            "  'python find --help') echo '--managed-python --no-python-downloads --no-config' ;;\n"
            "  'python install --help') echo '--no-config' ;;\n"
            "  'python find --managed-python --no-project 3.13 --no-python-downloads --no-config')\n"
            f"    if [ -x {managed_file} ]; then echo {managed_file}; else echo 'No interpreter found for Python 3.13' >&2; exit 1; fi ;;\n"
            "  'python install 3.13 --no-config')\n"
            f"    {install_body} ;;\n"
            "  sync\\ --project*)\n"
            '    printf \'UV_PROJECT_ENVIRONMENT=%s\\nUV_PYTHON=%s\\nUV_PYTHON_DOWNLOADS=%s\\nVIRTUAL_ENV=%s\\n\' "${UV_PROJECT_ENVIRONMENT-unset}" "${UV_PYTHON-unset}" "${UV_PYTHON_DOWNLOADS-unset}" "${VIRTUAL_ENV-unset}" >> '
            f"{shlex.quote(str(log))}\n"
            "    printf '%s\\n' \"$*\" >> "
            f"{shlex.quote(str(log))}; exit 73 ;;\n"
            "  *) exit 90 ;;\n"
            "esac\n",
            encoding="utf-8",
        )
        uv.chmod(0o755)

    @staticmethod
    def _write_fake_managed_python(path: Path, executable: Path) -> None:
        executable = executable.resolve()
        prefix = executable.parent.parent.resolve()
        path.write_text(
            "#!/bin/sh\n"
            'case "$*" in\n'
            f"  *'print(\"%d.%d.%d\"'*) printf '3.13.9\\n%s\\n%s\\n%s\\narm64\\n__EMBAID_PYTHON_PROBE_END__\\n' {shlex.quote(str(executable))} {shlex.quote(str(prefix))} {shlex.quote(str(prefix))} ;;\n"
            "  *'import hashlib, json'*) echo valid:synthetic ;;\n"
            "  *) exit 91 ;;\n"
            "esac\n",
            encoding="utf-8",
        )
        path.chmod(0o755)

    @staticmethod
    def _authorization_prompt_fixture(base: Path):
        root = base / "repo"
        BootstrapScriptTests._make_repository(root)
        BootstrapScriptTests._platform_script(root, "Darwin", "arm64")
        BootstrapScriptTests()._fake_uv(root)
        fake_bin = base / "fake-bin"
        fake_bin.mkdir()
        fake_python = base / "python3.13"
        BootstrapScriptTests._write_fake_managed_python(fake_python, fake_python)
        for name in ("python3", "python3.13"):
            (fake_bin / name).symlink_to(fake_python)
        home = base / "home"
        home.mkdir()
        before = BootstrapScriptTests._tree_snapshot(root)
        env = {
            **os.environ,
            "PATH": f"{fake_bin}:{root / '.setup/bootstrap-uv'}:/usr/bin:/bin",
            "HOME": str(home),
        }
        return base, root, env, before

    @staticmethod
    def _run_tty_interaction(
        script: Path,
        arguments: list[str],
        *,
        env: dict[str, str],
        interactions: list[tuple[str, list[tuple[float, str]]]],
        timeout: float,
    ) -> subprocess.CompletedProcess[str]:
        process, master = _start_tty_process(script, arguments, env)
        output = bytearray()
        deadline = time.monotonic() + timeout

        def collect_until(needle: str) -> None:
            encoded = needle.encode()
            while encoded not in output:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError(
                        f"Bootstrap prompt did not appear: {needle!r}; "
                        + output.decode(errors="replace")
                    )
                readable, _, _ = select.select([master], [], [], min(0.1, remaining))
                if readable:
                    try:
                        chunk = os.read(master, 4096)
                    except (BlockingIOError, OSError):
                        break
                    if not chunk:
                        break
                    output.extend(chunk)
                if process.poll() is not None:
                    break
            if encoded not in output:
                raise AssertionError(
                    f"Bootstrap exited before prompt {needle!r}: "
                    + output.decode(errors="replace")
                )

        try:
            for prompt, chunks in interactions:
                collect_until(prompt)
                for delay, content in chunks:
                    if delay:
                        time.sleep(delay)
                    os.write(master, content.encode())
            while process.poll() is None:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError(
                        "Bootstrap PTY did not exit: " + output.decode(errors="replace")
                    )
                readable, _, _ = select.select([master], [], [], min(0.1, remaining))
                if readable:
                    try:
                        chunk = os.read(master, 4096)
                    except (BlockingIOError, OSError):
                        break
                    if not chunk:
                        break
                    output.extend(chunk)
            returncode = process.wait(timeout=2)
            while select.select([master], [], [], 0)[0]:
                try:
                    chunk = os.read(master, 4096)
                except (BlockingIOError, OSError):
                    break
                if not chunk:
                    break
                output.extend(chunk)
            return subprocess.CompletedProcess(
                ["/bin/bash", str(script), *arguments],
                returncode,
                output.decode(errors="replace"),
                "",
            )
        finally:
            try:
                _cleanup_test_group_preserving_error(process)
            finally:
                _close_tty_master(master)

    @staticmethod
    def _run_tty(
        script: Path,
        arguments: list[str],
        *,
        env: dict[str, str],
        replies: str,
        expected_prompts: list[tuple[str, str]] | None = None,
        timeout: float = 40,
    ) -> subprocess.CompletedProcess[str]:
        process, master = _start_tty_process(script, arguments, env)
        output = bytearray()
        deadline = time.monotonic() + timeout
        try:
            if expected_prompts is None:
                _write_replies(master, replies)
            else:
                cursor = 0
                for expected_prompt, answer in expected_prompts:
                    expected = expected_prompt.encode()
                    consumed = False
                    while True:
                        status, marker_end = _authorization_event(
                            bytes(output), cursor, expected
                        )
                        if status == "unexpected":
                            raise AssertionError(
                                "Unexpected Bootstrap authorization prompt; "
                                f"expected={expected_prompt!r}; "
                                f"observed={output.count(b'[y/N]')}; "
                                f"prompts={_safe_bootstrap_prompt_summary(bytes(output))}; "
                                f"{_python_fixture_diagnostic()}"
                            )
                        if status == "matched":
                            cursor = marker_end
                            os.write(master, answer.encode())
                            consumed = True
                            break
                        remaining = deadline - time.monotonic()
                        if remaining <= 0:
                            raise TimeoutError(
                                "Expected Bootstrap prompt was not observed; "
                                f"expected={expected_prompt!r}; "
                                f"prompts={_safe_bootstrap_prompt_summary(bytes(output))}; "
                                f"{_python_fixture_diagnostic()}"
                            )
                        readable, _, _ = select.select(
                            [master], [], [], min(0.1, remaining)
                        )
                        if readable:
                            try:
                                chunk = os.read(master, 4096)
                            except (BlockingIOError, OSError):
                                break
                            if not chunk:
                                break
                            output.extend(chunk)
                        if process.poll() is not None:
                            break
                    if not consumed:
                        raise AssertionError(
                            "Bootstrap exited before the complete expected prompt; "
                            f"expected={expected_prompt!r}; "
                            f"prompts={_safe_bootstrap_prompt_summary(bytes(output))}; "
                            f"{_python_fixture_diagnostic()}"
                        )
            while process.poll() is None:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError(
                        "controlled Bootstrap PTY timed out: "
                        + output.decode(errors="replace")
                    )
                readable, _, _ = select.select([master], [], [], min(0.2, remaining))
                if readable:
                    try:
                        chunk = os.read(master, 4096)
                    except OSError:
                        break
                    if not chunk:
                        break
                    output.extend(chunk)
                    if expected_prompts is not None and output.count(b"[y/N]") > len(
                        expected_prompts
                    ):
                        raise AssertionError(
                            "Bootstrap requested an unexpected extra authorization; "
                            f"observed={output.count(b'[y/N]')}; "
                            f"prompts={_safe_bootstrap_prompt_summary(bytes(output))}; "
                            f"{_python_fixture_diagnostic()}"
                        )
            while True:
                readable, _, _ = select.select([master], [], [], 0)
                if not readable:
                    break
                try:
                    chunk = os.read(master, 4096)
                except OSError:
                    break
                if not chunk:
                    break
                output.extend(chunk)
            if expected_prompts is not None and output.count(b"[y/N]") != len(
                expected_prompts
            ):
                raise AssertionError(
                    "Bootstrap authorization prompt count differed after exit; "
                    f"expected={len(expected_prompts)}; "
                    f"observed={output.count(b'[y/N]')}; "
                    f"prompts={_safe_bootstrap_prompt_summary(bytes(output))}; "
                    f"{_python_fixture_diagnostic()}"
                )
            returncode = process.wait(timeout=2)
            return subprocess.CompletedProcess(
                ["/bin/bash", str(script), *arguments],
                returncode,
                output.decode(errors="replace"),
                "",
            )
        finally:
            try:
                _cleanup_test_group_preserving_error(process)
            finally:
                _close_tty_master(master)

    @staticmethod
    def _run_tty_until_file(
        script: Path,
        arguments: list[str],
        *,
        env: dict[str, str],
        replies: str,
        marker: Path,
        owned_executable: Path,
        ownership_token: str,
        timeout: float,
    ) -> subprocess.CompletedProcess[str]:
        process, master = _start_tty_process(script, arguments, env)
        output = bytearray()
        deadline = time.monotonic() + timeout
        owned_group = None
        try:
            _write_replies(master, replies)
            while not marker.exists():
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError(
                        "controlled mutation did not start: "
                        + output.decode(errors="replace")
                    )
                readable, _, _ = select.select([master], [], [], min(0.1, remaining))
                if readable:
                    try:
                        chunk = os.read(master, 4096)
                    except (BlockingIOError, OSError):
                        break
                    if not chunk:
                        break
                    output.extend(chunk)
                if process.poll() is not None:
                    break
            if marker.exists():
                owned_group = _owned_child_group(
                    marker, owned_executable, process, ownership_token
                )
                # Interrupt Bootstrap's foreground group. Its controller must
                # forward termination to the independently-owned child group.
                os.killpg(process.pid, signal.SIGINT)
            finish_by = time.monotonic() + 7
            while process.poll() is None:
                remaining = finish_by - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError(
                        "Bootstrap did not finish after process-group SIGINT: "
                        + output.decode(errors="replace")
                    )
                readable, _, _ = select.select([master], [], [], min(0.05, remaining))
                if readable:
                    try:
                        chunk = os.read(master, 4096)
                    except (BlockingIOError, OSError):
                        break
                    if not chunk:
                        break
                    output.extend(chunk)
            returncode = process.wait(timeout=1)
            if owned_group is not None:
                group_deadline = time.monotonic() + 1
                while time.monotonic() < group_deadline and _process_group_exists(
                    owned_group[1]
                ):
                    time.sleep(0.01)
                if _process_group_exists(owned_group[1]):
                    raise AssertionError(
                        "Bootstrap exited while its owned child group remained; "
                        "production cleanup failed"
                    )
            while select.select([master], [], [], 0)[0]:
                try:
                    chunk = os.read(master, 4096)
                except (BlockingIOError, OSError):
                    break
                if not chunk:
                    break
                output.extend(chunk)
            return subprocess.CompletedProcess(
                ["/bin/bash", str(script), *arguments],
                returncode,
                output.decode(errors="replace"),
                "",
            )
        finally:
            try:
                try:
                    _cleanup_test_group_preserving_error(process)
                finally:
                    _terminate_owned_child_group(owned_group)
            finally:
                _close_tty_master(master)

    @staticmethod
    def _run_tty_until_text(
        script: Path,
        arguments: list[str],
        *,
        env: dict[str, str],
        text: str,
        timeout: float,
        signal_number: int = signal.SIGINT,
    ) -> subprocess.CompletedProcess[str]:
        process, master = _start_tty_process(script, arguments, env)
        output = bytearray()
        deadline = time.monotonic() + timeout
        try:
            foreground_pgid = os.tcgetpgrp(master)
            bootstrap_pgid = os.getpgid(process.pid)
            if foreground_pgid != bootstrap_pgid:
                raise AssertionError(
                    "Bootstrap is not the PTY foreground group: "
                    f"foreground={foreground_pgid}, bootstrap={bootstrap_pgid}"
                )
            while text.encode() not in output:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError("Bootstrap prompt did not appear")
                readable, _, _ = select.select([master], [], [], min(0.1, remaining))
                if readable:
                    try:
                        chunk = os.read(master, 4096)
                    except (BlockingIOError, OSError):
                        break
                    if not chunk:
                        break
                    output.extend(chunk)
                if process.poll() is not None:
                    break
            if signal_number == signal.SIGINT:
                # VINTR on the controlling PTY delivers SIGINT to its current
                # foreground process group, as a terminal Ctrl+C does.
                os.write(master, b"\x03")
            else:
                os.killpg(foreground_pgid, signal_number)
            finish_by = time.monotonic() + 5
            while process.poll() is None:
                remaining = finish_by - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError(
                        "Bootstrap did not handle authorization-prompt signal: "
                        + output.decode(errors="replace")
                    )
                readable, _, _ = select.select([master], [], [], min(0.05, remaining))
                if readable:
                    try:
                        chunk = os.read(master, 4096)
                    except (BlockingIOError, OSError):
                        break
                    if not chunk:
                        break
                    output.extend(chunk)
            returncode = process.wait(timeout=1)
            return subprocess.CompletedProcess(
                ["/bin/bash", str(script), *arguments],
                returncode,
                output.decode(errors="replace"),
                "",
            )
        finally:
            try:
                _cleanup_test_group_preserving_error(process)
            finally:
                _close_tty_master(master)

    @staticmethod
    def _make_repository(root: Path) -> None:
        (root / "apps/api").mkdir(parents=True)
        (root / "apps/widget").mkdir(parents=True)
        (root / "tools/setup_cli").mkdir(parents=True)
        shutil.copytree(
            REPOSITORY_ROOT / "tools/setup_cli/setup_cli",
            root / "tools/setup_cli/setup_cli",
        )
        fixture_setup = root / "tools/setup_cli/setup.sh"
        shutil.copy2(SCRIPT, fixture_setup)
        shutil.copy2(LAUNCH_SCRIPT, root / "tools/setup_cli/launch.sh")
        shutil.copy2(BOOTSTRAP_SCRIPT, root / "tools/setup_cli/bootstrap.sh")
        (root / "package.json").write_text(
            '{\n  "name": "embaid-agent",\n  "private": true,\n'
            '  "packageManager": "pnpm@10.33.0",\n'
            '  "engines": {"node": ">=20"}\n}\n',
            encoding="utf-8",
        )
        (root / "apps/api/pyproject.toml").write_text(
            '[project]\nname = "embaid-api"\nrequires-python = ">=3.13"\n',
            encoding="utf-8",
        )
        (root / "tools/setup_cli/pyproject.toml").write_text(
            '[project]\nname = "embaid-environment-doctor"\nrequires-python = ">=3.13"\n',
            encoding="utf-8",
        )
        (root / "tools/setup_cli/uv.lock").write_text(
            'version = 1\nrevision = 3\nrequires-python = ">=3.13"\n\n'
            '[[package]]\nname = "embaid-environment-doctor"\nversion = "0.1.0"\n',
            encoding="utf-8",
        )

    @staticmethod
    def _platform_script(
        root: Path,
        system: str,
        machine: str,
        *,
        call_log: Path | None = None,
        fail_option: str | None = None,
        kernel_release: str = "6.8.0-generic",
        isolate_path_dir: Path | None = None,
    ) -> None:
        source = BOOTSTRAP_SCRIPT.read_text(encoding="utf-8")
        fake_uname = root / "fake-uname"
        if system:
            lines = ["#!/bin/sh"]
            if call_log is not None:
                lines.append(f"printf '%s\\n' \"$1\" >> {shlex.quote(str(call_log))}")
            lines.append('case "$1" in')
            for option, value in (
                ("-s", system),
                ("-m", machine),
                ("-r", kernel_release),
            ):
                lines.append(f"  {option})")
                if fail_option == option:
                    lines.append("    exit 31")
                else:
                    lines.append(f"    printf '%s\\n' {shlex.quote(value)}")
                lines.append("    ;;")
            lines.extend(("  *) exit 2 ;;", "esac", ""))
            fake_uname.write_text("\n".join(lines), encoding="utf-8")
        else:
            fake_uname.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
        fake_uname.chmod(0o755)
        script = root / "tools/setup_cli/bootstrap.sh"
        original_uname = "/usr/bin/uname"
        if original_uname not in source:
            raise AssertionError("Bootstrap uname fixture substitution missed")
        quoted_fake_uname = shlex.quote(str(fake_uname))
        patched_source = source.replace(original_uname, quoted_fake_uname)
        if original_uname in patched_source or quoted_fake_uname not in patched_source:
            raise AssertionError(
                "Bootstrap uname fixture substitution was not isolated"
            )
        if isolate_path_dir is not None:
            path_searches = (
                "for path_entry in /opt/homebrew/bin /usr/local/bin /usr/bin /bin /usr/sbin /sbin; do",
                "for path_entry in /usr/local/bin /usr/bin /bin /usr/sbin /sbin; do",
            )
            replacement = f"for path_entry in {shlex.quote(str(isolate_path_dir))}; do"
            for original_path_search in path_searches:
                if original_path_search not in patched_source:
                    raise AssertionError(
                        "Bootstrap executable search fixture was not isolated"
                    )
                patched_source = patched_source.replace(
                    original_path_search, replacement
                )
        script.write_text(patched_source, encoding="utf-8")

    @staticmethod
    def _linux_platform_script(
        root: Path, *, call_log: Path, isolate_path_dir: Path | None = None
    ) -> None:
        BootstrapScriptTests._platform_script(
            root,
            "Linux",
            "x86_64",
            call_log=call_log,
            kernel_release="6.8.0-generic",
            isolate_path_dir=isolate_path_dir,
        )
        metadata = root.parent / "linux-host-metadata"
        metadata.mkdir(parents=True, exist_ok=True)
        os_release = metadata / "os-release"
        os_release.write_text('ID=ubuntu\nVERSION_ID="24.04"\n', encoding="utf-8")
        proc_version = metadata / "proc-version"
        proc_version.write_text("Linux version 6.8.0-generic\n", encoding="utf-8")
        bootstrap = root / "tools/setup_cli/bootstrap.sh"
        source = bootstrap.read_text(encoding="utf-8")
        substitutions = (
            (
                'LINUX_OS_RELEASE_PATH="/etc/os-release"',
                f"LINUX_OS_RELEASE_PATH={shlex.quote(str(os_release))}",
            ),
            (
                'LINUX_PROC_VERSION_PATH="/proc/version"',
                f"LINUX_PROC_VERSION_PATH={shlex.quote(str(proc_version))}",
            ),
        )
        for original, replacement in substitutions:
            if original not in source:
                raise AssertionError(
                    f"Linux host fixture substitution missed: {original}"
                )
            source = source.replace(original, replacement)
        bootstrap.write_text(source, encoding="utf-8")

    @staticmethod
    def _write_uv(path: Path, log: Path) -> None:
        path.write_text(
            "#!/bin/sh\n"
            f"printf '%s\\n' \"$*\" >> '{log}'\n"
            'case "$*" in\n'
            "  --version) echo 'uv 0.13.13' ;;\n"
            "  'sync --help') echo '--locked --no-python-downloads --no-config --python' ;;\n"
            "  'python find --help') echo '--managed-python --no-python-downloads --no-config' ;;\n"
            "  'python install --help') echo '--no-config' ;;\n"
            "  'python find --managed-python --no-project 3.13 --no-python-downloads --no-config') echo 'No interpreter found for Python 3.13' >&2; exit 1 ;;\n"
            "  *) exit 90 ;;\n"
            "esac\n",
            encoding="utf-8",
        )
        path.chmod(0o755)

    def _fake_uv(self, root: Path) -> None:
        uv_dir = root / ".setup/bootstrap-uv"
        uv_dir.mkdir(parents=True, exist_ok=True)
        self._write_uv(uv_dir / "uv", root.parent / f"{root.name}-uv-calls.txt")

    @staticmethod
    def _tree_snapshot(root: Path) -> dict[str, tuple[str, bytes | None]]:
        snapshot: dict[str, tuple[str, bytes | None]] = {}
        for path in sorted(root.rglob("*")):
            relative = str(path.relative_to(root))
            if path.is_symlink():
                snapshot[relative] = ("symlink", path.readlink().as_posix().encode())
            elif path.is_dir():
                snapshot[relative] = ("directory", None)
            elif path.is_file():
                snapshot[relative] = ("file", path.read_bytes())
            else:
                snapshot[relative] = ("other", None)
        return snapshot


if __name__ == "__main__":
    unittest.main()
