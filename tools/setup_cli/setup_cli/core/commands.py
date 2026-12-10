import os
import shutil
import subprocess
import threading
from dataclasses import dataclass
from pathlib import Path

MAX_STDOUT_BYTES = 1000
MAX_STDERR_BYTES = 300


@dataclass(frozen=True)
class CommandResult:
    command: str
    returncode: int | None
    stdout: str = ""
    stderr: str = ""
    timed_out: bool = False
    error: str | None = None


def _child_environment() -> dict[str, str]:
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
    }
    env = {key: value for key, value in os.environ.items() if key.lower() in allowed}
    # A Corepack shim must never download pnpm as a side effect of a version check.
    env["COREPACK_ENABLE_NETWORK"] = "0"
    env["COREPACK_ENABLE_DOWNLOAD_PROMPT"] = "0"
    return env


def _read_bounded(stream, limit: int, result: list[bytes]) -> None:
    captured = bytearray()
    try:
        while chunk := stream.read(4096):
            if len(captured) < limit:
                captured.extend(chunk[: limit - len(captured)])
    except (OSError, ValueError):
        pass
    result.append(bytes(captured))


def run_command(
    command: list[str], timeout: float = 3.0, cwd: Path | None = None
) -> CommandResult:
    """Run a bounded non-shell command with a minimal environment and output cap."""
    if not command:
        return CommandResult("", None, error="not_found")
    executable = shutil.which(command[0])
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
            env=_child_environment(),
            cwd=cwd,
        )
    except OSError:
        return CommandResult(command[0], None, error="execution_failed")

    stdout_bytes: list[bytes] = []
    stderr_bytes: list[bytes] = []
    readers = [
        threading.Thread(
            target=_read_bounded, args=(process.stdout, MAX_STDOUT_BYTES, stdout_bytes)
        ),
        threading.Thread(
            target=_read_bounded, args=(process.stderr, MAX_STDERR_BYTES, stderr_bytes)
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
    return CommandResult(
        command[0],
        process.returncode,
        stdout_bytes[0].decode("utf-8", errors="replace") if stdout_bytes else "",
        stderr_bytes[0].decode("utf-8", errors="replace") if stderr_bytes else "",
        timed_out=timed_out,
        error="timeout" if timed_out else None,
    )
