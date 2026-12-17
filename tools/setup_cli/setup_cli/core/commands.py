import os
import shutil
import subprocess
import threading
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

MAX_STDOUT_BYTES = 1000
MAX_STDERR_BYTES = 300


def _anchored_path_value(value: str) -> str:
    """Anchor injected relative PATH entries before a child CWD can change."""
    return os.pathsep.join(
        os.path.abspath(entry) for entry in value.split(os.pathsep) if entry
    )


@dataclass(frozen=True)
class CommandResult:
    command: str
    returncode: int | None
    stdout: str = ""
    stderr: str = ""
    timed_out: bool = False
    error: str | None = None
    stdout_truncated: bool = False
    stderr_truncated: bool = False


def _child_environment(
    environment: Mapping[str, str] | None = None,
) -> dict[str, str]:
    allowed = {
        "path",
        "home",
        "userprofile",
        "homedrive",
        "homepath",
        "appdata",
        "localappdata",
        "comspec",
        "programdata",
        "programfiles",
        "programfiles(x86)",
        "tmp",
        "temp",
        "tmpdir",
        "systemroot",
        "windir",
        "pathext",
        "corepack_home",
        "pyenv_root",
        "asdf_data_dir",
        "mise_data_dir",
        "volta_home",
        "nvm_dir",
        "nvm_home",
        "nvm_symlink",
        "fnm_dir",
        "fnm_multishell_path",
        "pnpm_home",
        "xdg_config_home",
        "xdg_cache_home",
        "xdg_data_home",
        "xdg_state_home",
        "xdg_runtime_dir",
        "lang",
        "lc_all",
        "lc_ctype",
    }
    source = os.environ if environment is None else environment
    env = {key: value for key, value in source.items() if key.lower() in allowed}
    # Normalize PATH casing so lookup and Popen receive the same entry on POSIX too.
    path_value = next(
        (value for key, value in source.items() if key.lower() == "path"), None
    )
    for key in tuple(env):
        if key.lower() == "path":
            del env[key]
    if path_value is not None:
        env["PATH"] = (
            _anchored_path_value(path_value) if environment is not None else path_value
        )
    # A Corepack shim must never download pnpm as a side effect of a version check.
    env["COREPACK_ENABLE_NETWORK"] = "0"
    env["COREPACK_ENABLE_DOWNLOAD_PROMPT"] = "0"
    return env


def _read_bounded(
    stream,
    limit: int,
    result: list[bytes],
    truncated_result: list[bool],
    reader_error_result: list[bool],
) -> None:
    captured = bytearray()
    truncated = False
    reader_error = False
    try:
        while chunk := stream.read(4096):
            if len(captured) < limit:
                accepted = chunk[: limit - len(captured)]
                captured.extend(accepted)
                truncated = truncated or len(accepted) < len(chunk)
            else:
                truncated = True
    except (OSError, ValueError):
        reader_error = True
    result.append(bytes(captured))
    truncated_result.append(truncated)
    reader_error_result.append(reader_error)


def run_command(
    command: list[str],
    timeout: float = 3.0,
    cwd: Path | None = None,
    env: Mapping[str, str] | None = None,
) -> CommandResult:
    """Run a bounded non-shell command with a minimal environment and output cap."""
    if not command:
        return CommandResult("", None, error="not_found")
    source_environment = os.environ if env is None else dict(env)
    if env is not None:
        path_key = next(
            (key for key in source_environment if key.lower() == "path"), None
        )
        if path_key is not None:
            source_environment[path_key] = _anchored_path_value(
                source_environment[path_key]
            )
    if env is None:
        executable = shutil.which(command[0])
    else:
        path_value = next(
            (
                value
                for key, value in source_environment.items()
                if key.lower() == "path"
            ),
            "",
        )
        # Do not launch even an absolute executable with an absent/empty PATH:
        # it may be a shim that delegates to another executable, and empty PATH
        # can mean the current directory on some platforms.
        if not path_value:
            return CommandResult(command[0], None, error="invalid_environment")
        executable = shutil.which(command[0], path=path_value)
    if executable is None:
        return CommandResult(command[0], None, error="not_found")
    # Anchor relative PATH results before Popen changes into the child cwd.
    # abspath preserves a Corepack shim symlink instead of resolving its target.
    executable = os.path.abspath(executable)
    try:
        process = subprocess.Popen(
            [executable, *command[1:]],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=(
                _child_environment()
                if env is None
                else _child_environment(source_environment)
            ),
            cwd=cwd,
        )
    except OSError:
        return CommandResult(command[0], None, error="execution_failed")

    stdout_bytes: list[bytes] = []
    stderr_bytes: list[bytes] = []
    stdout_truncated: list[bool] = []
    stderr_truncated: list[bool] = []
    stdout_reader_error: list[bool] = []
    stderr_reader_error: list[bool] = []
    readers = [
        threading.Thread(
            target=_read_bounded,
            args=(
                process.stdout,
                MAX_STDOUT_BYTES,
                stdout_bytes,
                stdout_truncated,
                stdout_reader_error,
            ),
        ),
        threading.Thread(
            target=_read_bounded,
            args=(
                process.stderr,
                MAX_STDERR_BYTES,
                stderr_bytes,
                stderr_truncated,
                stderr_reader_error,
            ),
        ),
    ]
    for reader in readers:
        reader.start()
    try:
        process.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait()
        timed_out = True
    else:
        timed_out = False
    for reader in readers:
        reader.join(timeout=1)
    if any(reader.is_alive() for reader in readers):
        for stream in (process.stdout, process.stderr):
            if stream:
                stream.close()
        for reader in readers:
            reader.join(timeout=1)
    for stream in (process.stdout, process.stderr):
        if stream and not stream.closed:
            stream.close()
    reader_incomplete = (
        any(reader.is_alive() for reader in readers)
        or len(stdout_bytes) != 1
        or len(stderr_bytes) != 1
        or len(stdout_reader_error) != 1
        or len(stderr_reader_error) != 1
        or any(stdout_reader_error)
        or any(stderr_reader_error)
    )
    return CommandResult(
        command[0],
        process.returncode,
        stdout_bytes[0].decode("utf-8", errors="replace") if stdout_bytes else "",
        stderr_bytes[0].decode("utf-8", errors="replace") if stderr_bytes else "",
        timed_out=timed_out,
        error="timeout" if timed_out else "reader_error" if reader_incomplete else None,
        stdout_truncated=stdout_truncated[0] if stdout_truncated else True,
        stderr_truncated=stderr_truncated[0] if stderr_truncated else True,
    )
