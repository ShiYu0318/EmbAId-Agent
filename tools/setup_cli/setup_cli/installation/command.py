"""Bounded subprocess runner for explicitly authorized installation actions."""

from __future__ import annotations

import errno
import math
import os
import selectors
import signal
import subprocess
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

from setup_cli.installation.context import ExecutionContext
from setup_cli.installation.models import (
    ActionStatus,
    CancellationToken,
    ProgressCallback,
    ProgressEvent,
)

_OUTPUT_LIMIT = 64 * 1024
_PARENT_EXIT_DRAIN_GRACE = 0.5
_TERMINATE_GRACE = 1.0
_KILL_WAIT = 1.0
_HEARTBEAT_INTERVAL = 1.0


@dataclass(frozen=True)
class InstallCommandResult:
    returncode: int | None
    stdout: str = field(default="", repr=False)
    stderr: str = field(default="", repr=False)
    error_code: str | None = None
    cleanup_error_code: str | None = None
    stdout_complete: bool = True
    stderr_complete: bool = True
    stdout_truncated: bool = False
    stderr_truncated: bool = False


class InstallationCommandRunner:
    """Run fixed argv commands and manage only the new POSIX process group.

    This runner is intended for trusted installer adapters on macOS. It is not
    a sandbox; commands and their descendants still have the user's authority.
    """

    def run(
        self,
        executable: Path,
        args: tuple[str, ...],
        context: ExecutionContext,
        *,
        cwd: Path,
        cancellation: CancellationToken,
        action_id: str = "installation.command",
        on_progress: ProgressCallback | None = None,
        extra_environment: Mapping[str, str] | None = None,
        timeout: float | None = None,
    ) -> InstallCommandResult:
        if timeout is not None:
            try:
                valid_timeout = (
                    not isinstance(timeout, bool)
                    and isinstance(timeout, (int, float))
                    and math.isfinite(timeout)
                    and timeout > 0
                )
            except OverflowError:
                valid_timeout = False
            if not valid_timeout:
                return InstallCommandResult(None, error_code="invalid_timeout")
        if os.name != "posix":
            return InstallCommandResult(None, error_code="platform_unsupported")
        try:
            executable_available = executable.is_absolute() and executable.is_file()
        except OSError:
            executable_available = False
        if not executable_available:
            return InstallCommandResult(None, error_code="executable_unavailable")
        try:
            cwd = Path(os.path.abspath(os.fspath(cwd)))
            cwd.relative_to(context.repo_root)
            resolved_root = context.repo_root.resolve(strict=True)
            resolved_cwd = cwd.resolve(strict=True)
            resolved_cwd.relative_to(resolved_root)
        except (OSError, ValueError):
            return InstallCommandResult(None, error_code="working_directory_invalid")
        if cancellation.is_cancelled:
            return InstallCommandResult(None, error_code="cancelled")

        try:
            env = _safe_environment(context, extra_environment)
        except Exception:  # noqa: BLE001 - setup details are not user-facing
            return InstallCommandResult(None, error_code="runner_setup_failed")
        started = (
            time.monotonic()
        )  # timeout starts immediately before process creation.
        try:
            process = subprocess.Popen(
                [os.fspath(executable), *args],
                cwd=cwd,
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                shell=False,
                start_new_session=True,
            )
        except (OSError, ValueError, TypeError):
            return InstallCommandResult(None, error_code="process_start_failed")

        # start_new_session makes the child PID its process-group ID. Retain that
        # identity for this invocation; never signal a process name or caller group.
        process_group_id = process.pid
        captured = {"stdout": bytearray(), "stderr": bytearray()}
        truncated = {"stdout": False, "stderr": False}
        complete = {"stdout": False, "stderr": False}
        selector: selectors.BaseSelector | None = None
        primary_error: str | None = None
        cleanup_ok = True
        cleanup_attempted = False
        parent_exit_time: float | None = None
        next_heartbeat = started + _HEARTBEAT_INTERVAL

        def stop_owned_group() -> bool:
            nonlocal cleanup_attempted, cleanup_ok
            if not cleanup_attempted:
                cleanup_attempted = True
                try:
                    cleanup_ok = _terminate_process_group(process, process_group_id)
                except KeyboardInterrupt:
                    cleanup_ok = False
                except Exception:  # noqa: BLE001 - cleanup must not mask failure
                    cleanup_ok = False
            return cleanup_ok

        try:
            selector = _create_selector(process)
            reader_failed = False
            while process.poll() is None or selector.get_map():
                now = time.monotonic()
                if cancellation.is_cancelled:
                    primary_error = "cancelled"
                    stop_owned_group()
                    break
                if timeout is not None and now - started >= timeout:
                    primary_error = "timeout"
                    stop_owned_group()
                    break

                parent_status = process.poll()
                if parent_status is not None:
                    if parent_exit_time is None:
                        parent_exit_time = now
                    elif now - parent_exit_time >= _PARENT_EXIT_DRAIN_GRACE:
                        # A descendant still owns a pipe. Bound the reader lifetime,
                        # attempt to stop this invocation's remaining process group,
                        # and never treat the output as complete.
                        primary_error = "output_incomplete"
                        stop_owned_group()
                        break

                if on_progress is not None and now >= next_heartbeat:
                    try:
                        on_progress(
                            ProgressEvent(
                                action_id,
                                ActionStatus.RUNNING,
                                "executor.action.started",
                                elapsed_seconds=max(0.0, now - started),
                            )
                        )
                    except KeyboardInterrupt:
                        cancellation.cancel()
                        primary_error = "cancelled"
                        stop_owned_group()
                        break
                    except Exception:  # noqa: BLE001 - progress is advisory
                        on_progress = None
                    next_heartbeat = now + _HEARTBEAT_INTERVAL

                events = _poll_events(selector, 0.05) if selector.get_map() else ()
                for key, _ in events:
                    stream_name = key.data
                    stream = key.fileobj
                    try:
                        chunk = _read_pipe(stream)
                    except BlockingIOError:
                        continue
                    except OSError:
                        # A read error is not EOF: keep the stream incomplete and
                        # leave the main loop through its single cleanup path.
                        primary_error = "output_incomplete"
                        try:
                            selector.unregister(stream)
                        except (KeyError, ValueError, OSError):
                            pass
                        complete[stream_name] = False
                        reader_failed = True
                        break
                    if not chunk:
                        _finish_stream(selector, stream, stream_name, complete)
                        continue
                    buffer = captured[stream_name]
                    available = _OUTPUT_LIMIT - len(buffer)
                    if available > 0:
                        buffer.extend(chunk[:available])
                    if len(chunk) > available:
                        truncated[stream_name] = True

                if reader_failed:
                    stop_owned_group()
                    break

                # Pipe EOF can precede process exit. Keep observing cancellation,
                # timeout, and heartbeat while waiting without a busy loop.
                if process.poll() is None and not selector.get_map():
                    time.sleep(0.05)

            if process.poll() is None:
                # Early exits from the loop only occur after a bounded group
                # cleanup attempt. Reap the direct child with a hard bound.
                try:
                    process.wait(timeout=_KILL_WAIT)
                except subprocess.TimeoutExpired:
                    if not cleanup_attempted:
                        stop_owned_group()
                    if process.poll() is None:
                        cleanup_ok = False
            else:
                process.wait(timeout=0)
        except KeyboardInterrupt:
            cancellation.cancel()
            stop_owned_group()
            primary_error = "cancelled"
        except Exception:  # noqa: BLE001 - keep subprocess details private
            primary_error = primary_error or "runner_internal_error"
            stop_owned_group()
        finally:
            if selector is not None:
                try:
                    _close_selector(selector, complete)
                except KeyboardInterrupt:
                    cancellation.cancel()
                    primary_error = primary_error or "cancelled"
                    stop_owned_group()
                    complete["stdout"] = False
                    complete["stderr"] = False
                except Exception:  # noqa: BLE001 - preserve safe lifecycle result
                    primary_error = primary_error or "runner_internal_error"
                    stop_owned_group()
                    complete["stdout"] = False
                    complete["stderr"] = False
            for stream_name, stream in (
                ("stdout", process.stdout),
                ("stderr", process.stderr),
            ):
                if stream is not None and not stream.closed:
                    # Selector reads are non-blocking, so closing after deregistering
                    # cannot wait on a blocked reader thread.
                    try:
                        stream.close()
                    except KeyboardInterrupt:
                        cancellation.cancel()
                        primary_error = primary_error or "cancelled"
                        stop_owned_group()
                        complete[stream_name] = False
                    except Exception:  # noqa: BLE001 - report incomplete output
                        primary_error = primary_error or "output_incomplete"
                        stop_owned_group()
                        complete[stream_name] = False

        error_code = primary_error
        cleanup_error_code = None if cleanup_ok else "process_cleanup_failed"
        if cleanup_ok and not all(complete.values()):
            error_code = error_code or "output_incomplete"
        return InstallCommandResult(
            process.returncode,
            captured["stdout"].decode("utf-8", errors="replace"),
            captured["stderr"].decode("utf-8", errors="replace"),
            error_code,
            cleanup_error_code,
            complete["stdout"],
            complete["stderr"],
            truncated["stdout"],
            truncated["stderr"],
        )


def _create_selector(process: subprocess.Popen) -> selectors.BaseSelector:
    selector = selectors.DefaultSelector()
    assert process.stdout is not None and process.stderr is not None
    try:
        for name, stream in (("stdout", process.stdout), ("stderr", process.stderr)):
            os.set_blocking(stream.fileno(), False)
            selector.register(stream, selectors.EVENT_READ, data=name)
    except Exception:
        selector.close()
        raise
    return selector


def _poll_events(selector: selectors.BaseSelector, timeout: float):
    return selector.select(timeout)


def _read_pipe(stream) -> bytes:
    return os.read(stream.fileno(), 8192)


def _finish_stream(
    selector: selectors.BaseSelector,
    stream,
    name: str,
    complete: dict[str, bool],
) -> None:
    try:
        selector.unregister(stream)
        complete[name] = True
    except (KeyError, ValueError, OSError):
        complete[name] = False
    try:
        stream.close()
    except OSError:
        complete[name] = False


def _close_selector(
    selector: selectors.BaseSelector, complete: dict[str, bool]
) -> None:
    try:
        for key in tuple(selector.get_map().values()):
            name = key.data
            try:
                selector.unregister(key.fileobj)
            except (KeyError, ValueError, OSError):
                pass
            complete[name] = False
    finally:
        selector.close()


def _process_group_exists(process_group_id: int) -> bool:
    try:
        os.killpg(process_group_id, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError as exc:
        return exc.errno == errno.EPERM
    return True


def _signal_group_once(process_group_id: int, sig: int) -> bool:
    if not _process_group_exists(process_group_id):
        return True
    try:
        os.killpg(process_group_id, sig)
    except ProcessLookupError:
        return True
    except OSError:
        return False
    return True


def _terminate_process_group(process: subprocess.Popen, process_group_id: int) -> bool:
    """Boundedly stop this invocation's session, even if its leader exited."""
    if not _signal_group_once(process_group_id, signal.SIGTERM):
        # The Popen handle still identifies our direct child even if group
        # signaling is unavailable. Stop that child, but report that group-wide
        # cleanup could not be confirmed.
        if process.poll() is None:
            try:
                process.terminate()
                process.wait(timeout=_TERMINATE_GRACE)
            except (OSError, subprocess.TimeoutExpired):
                try:
                    process.kill()
                    process.wait(timeout=_KILL_WAIT)
                except (OSError, subprocess.TimeoutExpired):
                    pass
        return False
    deadline = time.monotonic() + _TERMINATE_GRACE
    while time.monotonic() < deadline:
        if process.poll() is None:
            try:
                process.wait(timeout=min(0.05, max(0.001, deadline - time.monotonic())))
            except subprocess.TimeoutExpired:
                pass
        if not _process_group_exists(process_group_id):
            return process.poll() is not None
        time.sleep(0.02)

    # Re-check group existence immediately before the single escalation. Once the
    # group disappears, do not signal again; this narrows the PGID reuse window.
    if not _signal_group_once(process_group_id, signal.SIGKILL):
        return False
    deadline = time.monotonic() + _KILL_WAIT
    while time.monotonic() < deadline:
        if process.poll() is None:
            try:
                process.wait(timeout=min(0.05, max(0.001, deadline - time.monotonic())))
            except subprocess.TimeoutExpired:
                pass
        if not _process_group_exists(process_group_id):
            return process.poll() is not None
        time.sleep(0.02)
    return False


def _safe_environment(
    context: ExecutionContext, additions: Mapping[str, str] | None
) -> dict[str, str]:
    base = context.subprocess_environment()
    allowed = {
        "path",
        "home",
        "tmpdir",
        "tmp",
        "temp",
        "lang",
        "lc_all",
        "lc_ctype",
        "systemroot",
        "windir",
        "ssl_cert_file",
        "ssl_cert_dir",
    }
    result = {key: value for key, value in base.items() if key.lower() in allowed}
    result["HOMEBREW_NO_AUTO_UPDATE"] = "1"
    result["HOMEBREW_NO_ANALYTICS"] = "1"
    result["COREPACK_ENABLE_NETWORK"] = "0"
    result["COREPACK_ENABLE_DOWNLOAD_PROMPT"] = "0"
    if additions:
        for key, value in additions.items():
            if key not in {
                "COREPACK_HOME",
                "NPM_CONFIG_USERCONFIG",
                "NPM_CONFIG_GLOBALCONFIG",
                "UV_PROJECT_ENVIRONMENT",
                "UV_PYTHON_INSTALL_DIR",
                "UV_PYTHON_BIN_DIR",
                "UV_PYTHON_INSTALL_BIN",
                "UV_PYTHON_DOWNLOADS",
                "UV_NO_CACHE",
                "UV_NO_CONFIG",
                "UV_NO_ENV_FILE",
                "OLLAMA_HOST",
            }:
                continue
            result[key] = value
    return result


def safe_installation_environment(
    context: ExecutionContext, additions: Mapping[str, str] | None = None
) -> dict[str, str]:
    """Build the same filtered child environment for an owned long-lived process."""
    return _safe_environment(context, additions)
