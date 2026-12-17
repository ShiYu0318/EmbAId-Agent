"""Bounded subprocess runner for explicitly authorized installation actions."""

from __future__ import annotations

import ctypes
import errno
import math
import os
import selectors
import signal
import subprocess
import threading
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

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
    """Run fixed argv commands and manage only the new process group / Windows job.

    This runner is intended for trusted installer adapters. It is not a sandbox;
    commands and their descendants still have the user's authority.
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
        if os.name not in {"posix", "nt"}:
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

        if os.name == "nt":
            return _run_windows_command(
                executable,
                args,
                cwd=cwd,
                env=env,
                cancellation=cancellation,
                action_id=action_id,
                on_progress=on_progress,
                timeout=timeout,
            )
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


def _terminate_process_group(
    process: subprocess.Popen,
    process_group_id: int,
    *,
    job_handle: Any = None,
) -> bool:
    """Boundedly stop this invocation's session or Windows Job, even if leader exited."""
    if os.name == "nt":
        return _terminate_windows_process(process, job_handle)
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


_JOB_OBJECT_EXTENDED_LIMIT_INFORMATION = 9
_JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x2000


class _WindowsJobHandle:
    """Thin owner for a Win32 Job Object handle created for one subprocess."""

    def __init__(self, handle: int) -> None:
        self.handle: int | None = handle

    def terminate(self, exit_code: int = 1) -> bool:
        if self.handle is None:
            return True
        try:
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel32.TerminateJobObject.argtypes = [ctypes.c_void_p, ctypes.c_uint]
            kernel32.TerminateJobObject.restype = ctypes.c_int
            return bool(kernel32.TerminateJobObject(self.handle, exit_code))
        except (AttributeError, OSError):
            return False

    def close(self) -> None:
        if self.handle is None:
            return
        handle = self.handle
        self.handle = None
        try:
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
            kernel32.CloseHandle.restype = ctypes.c_int
            kernel32.CloseHandle(handle)
        except (AttributeError, OSError):
            pass


def create_windows_job_for_process(process: Any) -> _WindowsJobHandle | None:
    """Create a kill-on-close Win32 Job Object and assign ``process`` to it."""
    if os.name != "nt":
        return None
    proc_handle = getattr(process, "_handle", None)
    if proc_handle is None:
        return None
    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CreateJobObjectW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p]
        kernel32.CreateJobObjectW.restype = ctypes.c_void_p
        kernel32.SetInformationJobObject.argtypes = [
            ctypes.c_void_p,
            ctypes.c_int,
            ctypes.c_void_p,
            ctypes.c_uint32,
        ]
        kernel32.SetInformationJobObject.restype = ctypes.c_int
        kernel32.AssignProcessToJobObject.argtypes = [
            ctypes.c_void_p,
            ctypes.c_void_p,
        ]
        kernel32.AssignProcessToJobObject.restype = ctypes.c_int
        kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
        kernel32.CloseHandle.restype = ctypes.c_int

        job = kernel32.CreateJobObjectW(None, None)
        if not job:
            return None

        class _IO_COUNTERS(ctypes.Structure):
            _fields_ = [
                ("ReadOperationCount", ctypes.c_uint64),
                ("WriteOperationCount", ctypes.c_uint64),
                ("OtherOperationCount", ctypes.c_uint64),
                ("ReadTransferCount", ctypes.c_uint64),
                ("WriteTransferCount", ctypes.c_uint64),
                ("OtherTransferCount", ctypes.c_uint64),
            ]

        class _JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
            _fields_ = [
                ("PerProcessUserTimeLimit", ctypes.c_int64),
                ("PerJobUserTimeLimit", ctypes.c_int64),
                ("LimitFlags", ctypes.c_uint32),
                ("MinimumWorkingSetSize", ctypes.c_size_t),
                ("MaximumWorkingSetSize", ctypes.c_size_t),
                ("ActiveProcessLimit", ctypes.c_uint32),
                ("Affinity", ctypes.c_size_t),
                ("PriorityClass", ctypes.c_uint32),
                ("SchedulingClass", ctypes.c_uint32),
            ]

        class _JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
            _fields_ = [
                ("BasicLimitInformation", _JOBOBJECT_BASIC_LIMIT_INFORMATION),
                ("IoInfo", _IO_COUNTERS),
                ("ProcessMemoryLimit", ctypes.c_size_t),
                ("JobMemoryLimit", ctypes.c_size_t),
                ("PeakProcessMemoryUsed", ctypes.c_size_t),
                ("PeakJobMemoryUsed", ctypes.c_size_t),
            ]

        info = _JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
        info.BasicLimitInformation.LimitFlags = _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if not kernel32.SetInformationJobObject(
            job,
            _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION,
            ctypes.byref(info),
            ctypes.sizeof(info),
        ):
            kernel32.CloseHandle(job)
            return None
        if not kernel32.AssignProcessToJobObject(job, int(proc_handle)):
            kernel32.CloseHandle(job)
            return None
        return _WindowsJobHandle(int(job))
    except (AttributeError, OSError, TypeError, ValueError):
        return None


def _terminate_windows_process(process: Any, job_handle: Any = None) -> bool:
    """Terminate an owned Windows child (and its Job descendants) with bounded waits."""
    job_terminated = True
    try:
        if job_handle is not None and hasattr(job_handle, "terminate"):
            job_terminated = bool(job_handle.terminate(1))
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
        if process.poll() is None:
            try:
                process.wait(timeout=_KILL_WAIT)
            except (OSError, subprocess.TimeoutExpired):
                pass
        return bool(job_terminated and process.poll() is not None)
    except Exception:  # noqa: BLE001 - cleanup must not mask primary errors
        return False
    finally:
        if job_handle is not None and hasattr(job_handle, "close"):
            job_handle.close()


def _run_windows_command(
    executable: Path,
    args: tuple[str, ...],
    *,
    cwd: Path,
    env: dict[str, str],
    cancellation: CancellationToken,
    action_id: str,
    on_progress: ProgressCallback | None,
    timeout: float | None,
) -> InstallCommandResult:
    started = time.monotonic()
    creationflags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) | getattr(
        subprocess, "CREATE_NO_WINDOW", 0
    )
    try:
        process = subprocess.Popen(
            [os.fspath(executable), *args],
            cwd=cwd,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            shell=False,
            creationflags=creationflags,
        )
    except (OSError, ValueError, TypeError):
        return InstallCommandResult(None, error_code="process_start_failed")

    job_handle = create_windows_job_for_process(process)
    captured = {"stdout": bytearray(), "stderr": bytearray()}
    truncated = {"stdout": False, "stderr": False}
    complete = {"stdout": False, "stderr": False}
    reader_error = {"stdout": False, "stderr": False}
    done_events = {"stdout": threading.Event(), "stderr": threading.Event()}

    def read_stream(name: str, stream) -> None:
        try:
            while True:
                chunk = stream.read(8192)
                if not chunk:
                    complete[name] = True
                    break
                buffer = captured[name]
                available = _OUTPUT_LIMIT - len(buffer)
                if available > 0:
                    buffer.extend(chunk[:available])
                if len(chunk) > available:
                    truncated[name] = True
        except (OSError, ValueError):
            reader_error[name] = True
            complete[name] = False
        finally:
            done_events[name].set()

    readers = [
        threading.Thread(
            target=read_stream,
            args=("stdout", process.stdout),
            name="setup-cmd-stdout",
            daemon=True,
        ),
        threading.Thread(
            target=read_stream,
            args=("stderr", process.stderr),
            name="setup-cmd-stderr",
            daemon=True,
        ),
    ]
    for reader in readers:
        reader.start()

    primary_error: str | None = None
    cleanup_ok = True
    cleanup_attempted = False
    parent_exit_time: float | None = None
    next_heartbeat = started + _HEARTBEAT_INTERVAL

    def stop_owned() -> bool:
        nonlocal cleanup_attempted, cleanup_ok
        if not cleanup_attempted:
            cleanup_attempted = True
            try:
                cleanup_ok = _terminate_windows_process(process, job_handle)
            except KeyboardInterrupt:
                cleanup_ok = False
            except Exception:  # noqa: BLE001 - cleanup must not mask failure
                cleanup_ok = False
        return cleanup_ok

    try:
        while process.poll() is None or not (
            done_events["stdout"].is_set() and done_events["stderr"].is_set()
        ):
            now = time.monotonic()
            if cancellation.is_cancelled:
                primary_error = "cancelled"
                stop_owned()
                break
            if timeout is not None and now - started >= timeout:
                primary_error = "timeout"
                stop_owned()
                break
            if reader_error["stdout"] or reader_error["stderr"]:
                primary_error = "output_incomplete"
                stop_owned()
                break
            if process.poll() is not None:
                if parent_exit_time is None:
                    parent_exit_time = now
                elif now - parent_exit_time >= _PARENT_EXIT_DRAIN_GRACE:
                    primary_error = "output_incomplete"
                    stop_owned()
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
                    stop_owned()
                    break
                except Exception:  # noqa: BLE001 - progress is advisory
                    on_progress = None
                next_heartbeat = now + _HEARTBEAT_INTERVAL
            time.sleep(0.05)

        if process.poll() is None:
            try:
                process.wait(timeout=_KILL_WAIT)
            except subprocess.TimeoutExpired:
                if not cleanup_attempted:
                    stop_owned()
                if process.poll() is None:
                    cleanup_ok = False
        else:
            process.wait(timeout=0)
    except KeyboardInterrupt:
        cancellation.cancel()
        stop_owned()
        primary_error = "cancelled"
    except Exception:  # noqa: BLE001 - keep subprocess details private
        primary_error = primary_error or "runner_internal_error"
        stop_owned()
    finally:
        if job_handle is not None:
            if not cleanup_attempted:
                # Reap any lingering descendants even after a normal direct exit.
                job_handle.terminate(0)
            job_handle.close()
        for reader in readers:
            reader.join(timeout=0.5)
        for stream_name, stream in (
            ("stdout", process.stdout),
            ("stderr", process.stderr),
        ):
            if stream is not None and not stream.closed:
                try:
                    stream.close()
                except OSError:
                    complete[stream_name] = False
        for reader in readers:
            if reader.is_alive():
                reader.join(timeout=0.5)
        for name, reader in zip(("stdout", "stderr"), readers):
            if reader.is_alive() or reader_error[name]:
                complete[name] = False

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
    if os.name == "nt":
        allowed.update(
            {
                "userprofile",
                "homedrive",
                "homepath",
                "appdata",
                "localappdata",
                "comspec",
                "programdata",
                "programfiles",
                "programfiles(x86)",
                "commonprogramfiles",
                "commonprogramfiles(x86)",
                "pathext",
                "systemdrive",
                "os",
                "number_of_processors",
                "processor_architecture",
            }
        )
    result: dict[str, str] = {}
    seen_lower: set[str] = set()
    for key, value in base.items():
        lowered = key.lower()
        if lowered not in allowed:
            continue
        if os.name == "nt":
            if lowered in seen_lower:
                continue
            seen_lower.add(lowered)
            target_key = "PATH" if lowered == "path" else key
        else:
            target_key = key
        result[target_key] = value
    result["HOMEBREW_NO_AUTO_UPDATE"] = "1"
    result["HOMEBREW_NO_ANALYTICS"] = "1"
    result["COREPACK_ENABLE_NETWORK"] = "0"
    result["COREPACK_ENABLE_DOWNLOAD_PROMPT"] = "0"
    if os.name == "nt":
        result["PYTHONUTF8"] = "1"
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
