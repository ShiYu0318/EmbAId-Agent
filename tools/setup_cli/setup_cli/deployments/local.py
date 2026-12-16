from __future__ import annotations

import ast
import json
import os
import re
import shutil
import stat
import sys
from collections.abc import Mapping
from pathlib import Path, PureWindowsPath
from typing import TYPE_CHECKING

from setup_cli.core.commands import _anchored_path_value, run_command
from setup_cli.core.http import open_without_redirect, validate_loopback_http_url
from setup_cli.core.interfaces import PlatformAdapter, ProviderAdapter
from setup_cli.core.models import CheckResult, ProbeFailureReason, Status
from setup_cli.core.versions import at_least, is_prerelease, parse_version
from setup_cli.platforms import get_platform_adapter
from setup_cli.providers.ollama import OllamaProvider

DEFAULT_TOOL_VERSION_PROBE_TIMEOUT_SECONDS = 3.0
WINDOWS_TOOL_VERSION_PROBE_TIMEOUT_SECONDS = 6.0


def _default_tool_version_probe_timeout_seconds() -> float:
    return (
        WINDOWS_TOOL_VERSION_PROBE_TIMEOUT_SECONDS
        if os.name == "nt"
        else DEFAULT_TOOL_VERSION_PROBE_TIMEOUT_SECONDS
    )


if TYPE_CHECKING:
    from setup_cli.installation.context import ExecutionContext


def _clean_value(value: str) -> str:
    return "".join(
        character
        for character in value
        if character in ("\t", "\n", "\r")
        or (ord(character) >= 32 and not 127 <= ord(character) <= 159)
    ).strip()


def _parse_dotenv_value(raw: str, quote: str | None) -> str:
    if quote:
        if quote == "'":
            raw = re.sub(r"\\([\\'])", r"\1", raw)
        else:
            escapes = {"n": "\n", "r": "\r", "t": "\t", '"': '"', "\\": "\\"}
            raw = re.sub(r"\\([nrt\"\\])", lambda match: escapes[match.group(1)], raw)
        return raw
    return re.split(r"\s+#", raw, maxsplit=1)[0].strip()


def read_env(
    path: Path, environ: dict[str, str] | None = None
) -> dict[str, str] | None:
    """Read effective string settings without importing API dependencies or exposing values."""
    process_env = os.environ if environ is None else environ
    if path.exists():
        try:
            if not path.is_file():
                return None
            lines = path.read_text(encoding="utf-8-sig").splitlines()
        except (OSError, UnicodeError):
            return None
        return parse_env_text("\n".join(lines), process_env)
    return parse_env_text("", process_env)


def parse_env_text(
    text: str, process_env: Mapping[str, str] | None = None
) -> dict[str, str]:
    """Parse dotenv text with the Doctor's supported semantics and env precedence."""
    process_env = os.environ if process_env is None else process_env
    if text.startswith("\ufeff"):
        text = text[1:]
    lines = text.splitlines()
    if not text:
        file_values: dict[str, str] = {}
        dotenv_variables: dict[str, str] = {}
    else:
        file_values = {}
        dotenv_variables = {}
        index = 0
        while index < len(lines):
            line = lines[index]
            index += 1
            match = re.match(
                r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*(?:=\s*(.*))?$",
                line,
            )
            if not match:
                continue
            if match.group(2) is None:
                # python-dotenv treats an exported key without '=' as unset.
                continue
            original_key = match.group(1)
            key = original_key.upper()
            raw = (match.group(2) or "").strip()
            if not raw:
                # Keep empty assignments in the interpolation environment. A
                # defined empty value must not select the ${NAME:-default} fallback.
                dotenv_variables[original_key] = ""
                file_values[key] = ""
                continue
            quote = raw[0] if raw[0] in "\"'" else None
            if quote:
                value = raw[1:]
                while True:
                    closing = re.search(rf"(?<!\\){re.escape(quote)}", value)
                    if closing:
                        value = value[: closing.start()]
                        break
                    if index >= len(lines):
                        value = ""
                        break
                    value += "\n" + lines[index]
                    index += 1
                parsed = _parse_dotenv_value(value, quote)
            else:
                parsed = _parse_dotenv_value(raw, None)
            # Match python-dotenv's dotenv_values(..., override=True) expansion:
            # earlier file values override process values, while an existing empty
            # string remains empty instead of selecting the ${NAME:-default} value.
            expansion_env = dict(process_env)
            expansion_env.update(dotenv_variables)

            def resolve_variable(
                item: re.Match[str], env: dict[str, str] = expansion_env
            ) -> str:
                value = env.get(item.group(1), item.group(2))
                return "" if value is None else value

            parsed = re.sub(
                r"\$\{([A-Za-z_][A-Za-z0-9_]*)(?::-([^}]*))?\}",
                resolve_variable,
                parsed,
            )
            parsed = _clean_value(parsed)
            dotenv_variables[original_key] = parsed
            file_values[key] = parsed

    effective = dict(file_values)
    for key, value in process_env.items():
        effective[key.upper()] = _clean_value(value)
    return effective


def _tool(
    check_id: str,
    command: list[str],
    required: bool,
    minimum: str | None = None,
    exact: bool = False,
    cwd: Path | None = None,
    environment: Mapping[str, str] | None = None,
    executable: Path | None = None,
    node_executable: Path | None = None,
    timeout: float | None = None,
) -> CheckResult:
    required_version = f"=={minimum}" if exact else f">={minimum}" if minimum else None
    tool_name = {
        "tool.homebrew": "Homebrew",
        "tool.node": "Node.js",
        "tool.pnpm": "pnpm",
        "tool.uv": "uv",
        "tool.python": "Python",
    }.get(check_id, check_id.removeprefix("tool."))
    selected_command = (
        [str(node_executable), str(executable), *command[1:]]
        if executable is not None and node_executable is not None
        else [str(executable), *command[1:]]
        if executable
        else command
    )
    options = {
        "timeout": (
            _default_tool_version_probe_timeout_seconds()
            if timeout is None
            else timeout
        )
    }
    if cwd is not None:
        options["cwd"] = cwd
    if environment is not None:
        options["env"] = environment
    result = run_command(selected_command, **options)
    if result.error == "not_found":
        status = Status.FAIL if required else Status.WARNING
        return CheckResult(
            check_id,
            "tool",
            status,
            "Required tool is not installed."
            if required
            else "Optional tool is not installed.",
            "Install this tool if your selected workflow needs it.",
            required=required,
            required_version=required_version,
            message_key="tool.missing" if required else "tool.optional_missing",
            message_params={"tool": tool_name},
            probe_failure_reason=ProbeFailureReason.EXECUTABLE_NOT_FOUND,
        )
    if result.timed_out or result.error or result.returncode != 0:
        return CheckResult(
            check_id,
            "tool",
            Status.ERROR,
            "Could not inspect this tool.",
            "Check that the tool is executable.",
            required=required,
            required_version=required_version,
            message_key="tool.execution_error",
            message_params={"tool": tool_name},
            probe_failure_reason=(
                ProbeFailureReason.TIMEOUT
                if result.timed_out
                else ProbeFailureReason.NONZERO_EXIT
                if result.returncode not in (0, None)
                else ProbeFailureReason.EXECUTION_ERROR
            ),
        )
    text = (result.stdout or result.stderr).strip()
    version_line = text.splitlines()[0].strip() if text else ""
    version_match = re.search(
        r"(?<!\d)(\d+(?:\.\d+){0,3}(?:(?:[-+][0-9A-Za-z.-]+)|(?:a|b|rc|dev|alpha|beta)[0-9A-Za-z.-]*)?)",
        version_line,
        re.IGNORECASE,
    )
    version = version_match.group(1) if version_match else ""
    parsed = parse_version(version)
    if parsed is None:
        return CheckResult(
            check_id,
            "tool",
            Status.WARNING,
            "Tool is present, but its version could not be parsed.",
            required=required,
            required_version=required_version,
            message_key="tool.version_unparsed",
            message_params={"tool": tool_name},
            probe_failure_reason=ProbeFailureReason.VERSION_PARSE_FAILURE,
        )
    if minimum:
        compatible = at_least(version, minimum)
        if exact and (
            parse_version(version) != parse_version(minimum) or is_prerelease(version)
        ):
            compatible = False
        if compatible is False:
            message = (
                "Tool does not match the pinned version."
                if exact
                else "Tool is older than required."
            )
            recommendation = (
                f"Install the pinned {tool_name} version {minimum}."
                if exact
                else f"Upgrade {tool_name} to {minimum} or newer."
            )
            return CheckResult(
                check_id,
                "tool",
                Status.FAIL if required else Status.WARNING,
                message,
                recommendation,
                required=required,
                detected_version=version,
                required_version=required_version,
                message_key="tool.version_mismatch",
                message_params={"tool": tool_name},
                probe_failure_reason=ProbeFailureReason.VERSION_MISMATCH,
            )
    return CheckResult(
        check_id,
        "tool",
        Status.PASS,
        "Tool is available.",
        required=required,
        detected_version=version,
        required_version=(f"=={minimum}" if exact else f">={minimum}")
        if minimum
        else None,
        message_key="tool.available",
        message_params={"tool": tool_name},
    )


def _is_windows_store_alias_dir(directory: str) -> bool:
    """Return True if a PATH entry points to the Microsoft Store WindowsApps shim folder."""
    parts = [part.lower() for part in PureWindowsPath(directory).parts]
    return len(parts) >= 2 and parts[-2:] == ["microsoft", "windowsapps"]


def _is_windows_store_alias(executable: str) -> bool:
    """Return True if an executable path points to a Microsoft Store App Execution Alias."""
    parts = [part.lower() for part in PureWindowsPath(executable).parts]
    return len(parts) >= 3 and parts[-3:-1] == ["microsoft", "windowsapps"]


def _find_python(
    environment: Mapping[str, str] | None = None,
    is_windows: bool | None = None,
) -> str | None:
    path_value = None
    if environment is not None:
        path_value = next(
            (value for key, value in environment.items() if key.lower() == "path"),
            "",
        )
        if not path_value:
            return None
        path_value = _anchored_path_value(path_value)
        if not path_value:
            return None
    windows = (os.name == "nt") if is_windows is None else is_windows
    if not windows:
        for name in ("python3", "python"):
            executable = shutil.which(name, path=path_value)
            if executable is not None:
                return os.path.abspath(executable)
        return None
    # Windows: skip Microsoft Store App Execution Alias stubs when a real interpreter exists.
    store_candidate: str | None = None
    non_store_path: str | None = None
    for name in ("python", "python3", "py"):
        found = shutil.which(name, path=path_value)
        if not found:
            continue
        if not _is_windows_store_alias(found):
            return found
        if store_candidate is None:
            store_candidate = found
        if non_store_path is None:
            search = (
                path_value if path_value is not None else os.environ.get("PATH", "")
            )
            non_store_path = os.pathsep.join(
                entry
                for entry in search.split(os.pathsep)
                if entry and not _is_windows_store_alias_dir(entry)
            )
        if non_store_path:
            alternate = shutil.which(name, path=non_store_path)
            if alternate and not _is_windows_store_alias(alternate):
                return alternate
    return store_candidate


def _apple_python_shim_state(
    executable: str, environment: Mapping[str, str] | None
) -> str:
    """Return available/missing/unknown without executing Apple's Python shim."""
    if sys.platform != "darwin":
        return "available"
    try:
        candidate = Path(executable)
        if not candidate.is_absolute():
            search_path = (environment or {}).get("PATH")
            if environment is not None and not search_path:
                return "unknown"
            located = shutil.which(
                executable,
                path=search_path if environment is not None else None,
            )
            if located is None:
                return "unknown"
            candidate = Path(located)
        resolved = candidate.resolve(strict=True)
    except OSError:
        return "unknown"
    if resolved != Path("/usr/bin/python3"):
        return "available"
    if not Path("/usr/bin/xcode-select").is_file():
        return "unknown"
    result = run_command(["/usr/bin/xcode-select", "-p"], timeout=3, env=environment)
    if result.error or result.timed_out:
        return "unknown"
    if result.returncode == 0:
        output = result.stdout.strip()
        return (
            "available"
            if output.startswith("/") and Path(output).is_dir()
            else "unknown"
        )
    detail = (result.stderr + "\n" + result.stdout).lower()
    if "unable to get active developer directory" in detail:
        return "missing"
    return "unknown"


def _api_venv_python(
    root: Path,
    selected: Path | None = None,
    venv_path: Path | None = None,
) -> Path | None:
    """Select a configured venv interpreter in a recognized platform layout."""
    venv = venv_path or root / "apps/api/.venv"
    if not venv.is_dir() or not _has_venv_config(venv):
        return None
    candidates = (
        (venv / "Scripts/python.exe", venv / "bin/python", venv / "bin/python3")
        if os.name == "nt"
        else (venv / "bin/python", venv / "bin/python3", venv / "Scripts/python.exe")
    )
    if selected is not None:
        if (
            not selected.is_file()
            or not _path_is_within(selected, venv)
            or selected.parent not in {candidate.parent for candidate in candidates}
            or not selected.name.casefold().startswith("python")
        ):
            return None
        return selected
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return None


def _has_venv_config(venv: Path) -> bool:
    config = venv / "pyvenv.cfg"
    try:
        return config.is_file() and any(
            line.partition("=")[0].strip().casefold() == "home"
            and bool(line.partition("=")[2].strip())
            for line in config.read_text(encoding="utf-8").splitlines()
        )
    except (OSError, UnicodeError):
        return False


def _path_exists_or_symlink(path: Path) -> bool:
    return path.exists() or path.is_symlink()


_API_VENV_FRAMEWORK_HOME_CODE = """
def verified_framework_home_link(home, base_resolved, base_name, version):
    # Require the executable to be directly inside the versioned Framework
    # bin directory; a matching path fragment deeper in a path is not proof.
    binary_dir = base_resolved.parent
    version_dir = binary_dir.parent
    versions_dir = version_dir.parent
    framework_dir = versions_dir.parent
    if (
        binary_dir.name != "bin"
        or version_dir.name != version
        or versions_dir.name != "Versions"
        or framework_dir.name != "Python.framework"
    ):
        return False
    candidate = home / base_name
    try:
        return (
            not home.is_symlink()
            and candidate.is_symlink()
            and candidate.is_file()
            and os.path.samefile(candidate, base_resolved)
        )
    except OSError:
        return False
"""


_API_VENV_IDENTITY_CODE = """
import os, pathlib, sys
venv = pathlib.Path(sys.argv[1])
expected = pathlib.Path(sys.argv[2])
base_value = getattr(sys, "_base_executable", None)
base = pathlib.Path(base_value) if base_value else None
config = venv / "pyvenv.cfg"
try:
    home_value = next(
        line.partition("=")[2].strip()
        for line in config.read_text(encoding="utf-8").splitlines()
        if line.partition("=")[0].strip().casefold() == "home"
    )
    home = pathlib.Path(home_value)
    norm = lambda path: os.path.normcase(os.path.abspath(os.fspath(path)))
    def is_within(path, parent):
        try:
            return os.path.commonpath((norm(path), norm(parent))) == norm(parent)
        except ValueError:
            # On Windows, paths on different drives have no common path and
            # cannot be descendants of one another.
            return False
    reported = pathlib.Path(sys.executable)
    resolved_venv = venv.resolve(strict=True)
    reported_prefix = pathlib.Path(sys.prefix).resolve(strict=True)
    base_prefix = pathlib.Path(sys.base_prefix).resolve(strict=True)
    reported_identity_path = reported.parent.resolve(strict=True) / reported.name
    within = is_within(reported_identity_path, resolved_venv)
    # Python 3.13 applies venv prefixes in site initialization; with -S the
    # prefix intentionally remains the base prefix. In that isolated mode,
    # the selected executable's verified in-venv entry is the prefix evidence.
    prefix_matches = (
        within
        if sys.flags.no_site
        else norm(reported_prefix) == norm(resolved_venv)
    )
    base_resolved = base.resolve(strict=True) if base is not None else None
    framework_home_matches = (
        base_resolved is not None
        and base is not None
        and verified_framework_home_link(
            home,
            base_resolved,
            base.name,
            f"{sys.version_info.major}.{sys.version_info.minor}",
        )
    )
    # Normalize parent aliases (such as macOS /var -> /private/var), but keep
    # the executable entry name. samefile() alone accepts another venv entry
    # that happens to resolve to the same base binary.
    reported_entry = reported.parent.resolve(strict=True) / reported.name
    expected_entry = expected.parent.resolve(strict=True) / expected.name
    reported_matches = norm(reported_entry) == norm(expected_entry)
    identity_valid = (
        reported_matches
        and within
        and prefix_matches
        and not is_within(base_prefix, resolved_venv)
        and base is not None
        and base.is_file()
        and not is_within(base_resolved, resolved_venv)
        and home.is_dir()
        and (
            os.path.samefile(home, base.parent) or framework_home_matches
        )
    )
except (OSError, StopIteration, ValueError, IndexError):
    identity_valid = False
"""
_API_VENV_IDENTITY_CODE = _API_VENV_IDENTITY_CODE.replace(
    "import os, pathlib, sys\n",
    "import os, pathlib, sys\n" + _API_VENV_FRAMEWORK_HOME_CODE,
    1,
)

_BASE_PYTHON_IDENTITY_CODE = """
import os, pathlib, platform, sys, sysconfig
expected = pathlib.Path(sys.argv[1]).resolve(strict=True)
reported = pathlib.Path(sys.executable).resolve(strict=True)
prefix = pathlib.Path(sys.prefix).resolve(strict=True)
base_prefix = pathlib.Path(sys.base_prefix).resolve(strict=True)
api_venv = pathlib.Path(sys.argv[2])
cli_venv = pathlib.Path(sys.argv[3])
norm = lambda path: os.path.normcase(os.path.abspath(os.fspath(path)))
def within(path, parent):
    try:
        return os.path.commonpath((norm(path), norm(parent))) == norm(parent)
    except ValueError:
        # On Windows, paths on different drives have no common path and cannot
        # be descendants of one another. Treat that relation as false while
        # retaining the executable and prefix identity checks below.
        return False
is_supported_arch = (
    platform.machine().lower() in ("arm64", "aarch64")
    if sys.platform == "darwin"
    else (
        platform.machine().lower() in ("x86_64", "amd64")
        and platform.architecture()[0] == "64bit"
    )
    if sys.platform == "linux"
    else (
        sysconfig.get_platform().lower() == "win-amd64"
        and platform.architecture()[0] == "64bit"
    )
    if sys.platform == "win32"
    else True
)
valid = (
    norm(reported) == norm(expected)
    and norm(prefix) == norm(base_prefix)
    and not within(reported, api_venv)
    and not within(reported, cli_venv)
    and is_supported_arch
)
print(f"Python {sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}")
sys.exit(0 if valid else 2)
"""


def _path_is_within(path: Path, parent: Path) -> bool:
    normalize = lambda value: os.path.normcase(
        os.path.normpath(os.path.abspath(os.fspath(value)))
    )
    try:
        return os.path.commonpath((normalize(path), normalize(parent))) == normalize(
            parent
        )
    except ValueError:
        return False


def _python_tool_check(
    root: Path,
    minimum: str | None,
    environment: Mapping[str, str] | None = None,
    selected_python: Path | None = None,
    api_venv_path: Path | None = None,
    selected_base_python: Path | None = None,
    selected_base_python_identity: str | None = None,
    timeout: float | None = None,
) -> CheckResult:
    """Check the API interpreter first, falling back to PATH only without a venv."""
    venv = api_venv_path or root / "apps/api/.venv"
    api_python = _api_venv_python(root, selected_python, api_venv_path)
    venv_present = _path_exists_or_symlink(venv)
    if (
        venv_present
        and selected_python is not None
        and selected_base_python is not None
        and selected_python == selected_base_python
    ):
        # A base-runtime handoff never substitutes for the API venv once it exists.
        selected_python = None
        api_python = _api_venv_python(root, None, api_venv_path)
    if selected_base_python is not None and not venv_present:
        if selected_python is not None and selected_python != selected_base_python:
            return CheckResult(
                "tool.python",
                "tool",
                Status.ERROR,
                "The selected API Python does not match the verified base interpreter.",
                required=True,
                required_version=f">={minimum}" if minimum else None,
                message_key="tool.execution_error",
                message_params={"tool": "Python"},
            )
        return _base_python_check(
            root,
            minimum,
            environment,
            selected_base_python,
            selected_base_python_identity,
            timeout=timeout,
        )
    selected_inside_venv = selected_python is not None and _path_is_within(
        selected_python, venv
    )
    if selected_python is not None and not venv_present and not selected_inside_venv:
        # Without an API venv, an explicitly selected interpreter is the normal fallback.
        shim_state = _apple_python_shim_state(str(selected_python), environment)
        if shim_state in {"missing", "unknown"}:
            status = Status.FAIL if shim_state == "missing" else Status.ERROR
            return CheckResult(
                "tool.python",
                "tool",
                status,
                "No usable Python interpreter was found."
                if status == Status.FAIL
                else "Could not safely inspect the selected Python interpreter.",
                required=True,
                required_version=f">={minimum}" if minimum else None,
                message_key="tool.missing"
                if status == Status.FAIL
                else "tool.execution_error",
                message_params={"tool": "Python"},
            )
        return _tool(
            "tool.python",
            [str(selected_python), "--version"],
            True,
            minimum,
            environment=environment,
            **({} if timeout is None else {"timeout": timeout}),
        )
    if api_python is not None:
        # A venv executable can itself be a symlink to Apple's developer-tools
        # shim. Check the resolved target before the identity probe executes it.
        # An existing unusable venv is an error; never fall back to PATH here.
        shim_state = _apple_python_shim_state(str(api_python), environment)
        if shim_state in {"missing", "unknown"}:
            return CheckResult(
                "tool.python",
                "tool",
                Status.ERROR,
                "Could not safely inspect the selected API Python environment.",
                required=True,
                required_version=f">={minimum}" if minimum else None,
                message_key="tool.execution_error",
                message_params={"tool": "Python"},
            )
        identity_version_probe = (
            _API_VENV_IDENTITY_CODE
            + "\nprint(f'Python {sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}')\n"
            + "sys.exit(0 if identity_valid else 2)\n"
        )
        return _tool(
            "tool.python",
            [
                str(api_python),
                "-I",
                "-S",
                "-B",
                "-c",
                identity_version_probe,
                str(venv),
                str(api_python),
            ],
            True,
            minimum,
            environment=environment,
            **({} if timeout is None else {"timeout": timeout}),
        )
    if selected_python is not None or venv_present:
        required_version = f">={minimum}" if minimum else None
        return CheckResult(
            "tool.python",
            "tool",
            Status.ERROR,
            "Could not inspect this tool.",
            "Check that the selected API Python environment is available.",
            required=True,
            required_version=required_version,
            message_key="tool.execution_error",
            message_params={"tool": "Python"},
        )
    discovered = _find_python(environment)
    if discovered is not None and not _is_windows_store_alias(discovered):
        shim_state = _apple_python_shim_state(discovered, environment)
        if shim_state == "missing":
            return CheckResult(
                "tool.python",
                "tool",
                Status.FAIL,
                "No usable Python interpreter was found.",
                "Prepare a compatible Python runtime before API setup.",
                required=True,
                required_version=f">={minimum}" if minimum else None,
                message_key="tool.missing",
                message_params={"tool": "Python"},
            )
        if shim_state == "unknown":
            return CheckResult(
                "tool.python",
                "tool",
                Status.ERROR,
                "Could not safely inspect the system Python shim.",
                required=True,
                required_version=f">={minimum}" if minimum else None,
                message_key="tool.execution_error",
                message_params={"tool": "Python"},
            )
    python_executable = discovered or "python3"
    check = _tool(
        "tool.python",
        [python_executable, "--version"],
        True,
        minimum,
        environment=environment,
        **({} if timeout is None else {"timeout": timeout}),
    )
    if check.status == Status.ERROR and _is_windows_store_alias(python_executable):
        return CheckResult(
            "tool.python",
            "tool",
            Status.FAIL,
            "Required tool is not installed.",
            "Install this tool if your selected workflow needs it.",
            required=True,
            required_version=f">={minimum}" if minimum else None,
            message_key="tool.missing",
            message_params={"tool": "Python"},
        )
    return check


def _base_python_check(
    root: Path,
    minimum: str | None,
    environment: Mapping[str, str] | None,
    executable: Path,
    expected_identity: str | None = None,
    timeout: float | None = None,
) -> CheckResult:
    """Revalidate an explicitly handed-off base interpreter, never a venv."""
    required_version = f">={minimum}" if minimum else None
    try:
        if not executable.is_file() or not os.access(executable, os.X_OK):
            raise OSError
        resolved = executable.resolve(strict=True)
        if resolved == (root / "apps/api/.venv").resolve(strict=False) or resolved == (
            root / "tools/setup_cli/.venv"
        ).resolve(strict=False):
            raise OSError
        if expected_identity is not None:
            identity_lines = expected_identity.splitlines()
            info = resolved.stat()
            current_identity = (
                f"{info.st_dev}:{info.st_ino}:{format(stat.S_IMODE(info.st_mode), 'o')}"
                f":{info.st_size}:{int(info.st_mtime)}"
            )
            if (
                len(identity_lines) != 2
                or identity_lines[0] != str(resolved)
                or identity_lines[1] != current_identity
            ):
                raise OSError
    except OSError:
        return CheckResult(
            "tool.python",
            "tool",
            Status.ERROR,
            "Could not inspect this tool.",
            required=True,
            required_version=required_version,
            message_key="tool.execution_error",
            message_params={"tool": "Python"},
        )
    shim_state = _apple_python_shim_state(str(resolved), environment)
    if shim_state in {"missing", "unknown"}:
        status = Status.FAIL if shim_state == "missing" else Status.ERROR
        return CheckResult(
            "tool.python",
            "tool",
            status,
            "No usable Python interpreter was found."
            if status == Status.FAIL
            else "Could not safely inspect the selected Python interpreter.",
            required=True,
            required_version=required_version,
            message_key="tool.missing"
            if status == Status.FAIL
            else "tool.execution_error",
            message_params={"tool": "Python"},
        )
    cli_venv = root / "tools/setup_cli/.venv"
    api_venv = root / "apps/api/.venv"
    probe = run_command(
        [
            str(resolved),
            "-I",
            "-S",
            "-B",
            "-c",
            _BASE_PYTHON_IDENTITY_CODE,
            str(resolved),
            str(api_venv),
            str(cli_venv),
        ],
        timeout=5 if timeout is None else timeout,
        cwd=root,
        env=environment,
    )
    if probe.error or probe.timed_out or probe.returncode != 0:
        return CheckResult(
            "tool.python",
            "tool",
            Status.ERROR,
            "Could not inspect this tool.",
            required=True,
            required_version=required_version,
            message_key="tool.execution_error",
            message_params={"tool": "Python"},
        )
    return _tool(
        "tool.python",
        [str(resolved), "--version"],
        True,
        minimum,
        environment=environment,
    )


def _frontend_dependencies(
    root: Path,
    environment: Mapping[str, str] | None = None,
    node_path: Path | None = None,
) -> CheckResult:
    required_modules = {
        "@embaid/dashboard": (root / "apps/dashboard", ["next", "react", "react-dom"]),
        "@embaid/widget": (root / "apps/widget", ["esbuild"]),
        "@embaid/sdk-js": (root / "packages/sdk-js", ["tsup"]),
    }
    # Build the probe argument directly, without invoking pnpm install/list or network access.
    script = (
        "const entries=JSON.parse(process.argv[1]);"
        "for(const e of entries){"
        "for(const name of e.mods){"
        "try{require.resolve(name,{paths:[e.pkg]})}"
        "catch{console.log(name);process.exitCode=1}"
        "}}"
    )
    payload = json.dumps(
        [
            {"pkg": str(directory), "mods": modules}
            for directory, modules in required_modules.values()
        ]
    )
    command = [str(node_path) if node_path else "node", "-e", script, payload]
    options = {"timeout": 10 if os.name == "nt" else 5, "cwd": root}
    if environment is not None:
        options["env"] = environment
    result = run_command(command, **options)
    if result.error == "not_found":
        return CheckResult(
            "dependencies.frontend",
            "dependency",
            Status.SKIPPED,
            "Frontend dependency check skipped because Node.js is unavailable.",
            required=True,
            message_key="dependencies.frontend.prerequisite_missing",
        )
    if result.error or result.timed_out:
        return CheckResult(
            "dependencies.frontend",
            "dependency",
            Status.ERROR,
            "Frontend dependency inspection could not complete.",
            required=True,
            message_key="dependencies.frontend.execution_error",
        )
    if result.returncode != 0:
        return CheckResult(
            "dependencies.frontend",
            "dependency",
            Status.FAIL,
            "Some workspace package dependencies could not be resolved locally.",
            "Run the documented frozen pnpm install, then rerun the doctor.",
            required=True,
            message_key="dependencies.frontend.incomplete",
        )
    return CheckResult(
        "dependencies.frontend",
        "dependency",
        Status.PASS,
        "Dashboard, widget, and SDK runtime/build dependencies resolve locally.",
        required=True,
        message_key="dependencies.frontend.available",
    )


def _api_dependencies(
    root: Path,
    environment: Mapping[str, str] | None = None,
    api_python_path: Path | None = None,
    api_venv_path: Path | None = None,
) -> CheckResult:
    venv = api_venv_path or root / "apps/api/.venv"
    if not _path_exists_or_symlink(venv):
        return CheckResult(
            "dependencies.api",
            "dependency",
            Status.FAIL,
            "The API uv environment was not found.",
            "From apps/api, run `uv sync --frozen --extra dev`.",
            required=True,
            message_key="dependencies.api.missing_environment",
        )
    venv_python = _api_venv_python(root, api_python_path, api_venv_path)
    if not venv.is_dir() or venv_python is None:
        return CheckResult(
            "dependencies.api",
            "dependency",
            Status.ERROR,
            "API environment interpreter could not be selected safely.",
            required=True,
            message_key="dependencies.api.missing_interpreter",
        )
    site_packages: list[Path] = []
    seen_site_packages: set[Path] = set()
    for lib_dir_name in ("lib", "lib64"):
        for candidate in sorted((venv / lib_dir_name).glob("python*/site-packages")):
            if not candidate.is_dir():
                continue
            resolved = candidate.resolve()
            if resolved not in seen_site_packages:
                seen_site_packages.add(resolved)
                site_packages.append(candidate)
    windows_site = venv / "Lib/site-packages"
    if windows_site.is_dir():
        resolved_windows_site = windows_site.resolve()
        if resolved_windows_site not in seen_site_packages:
            seen_site_packages.add(resolved_windows_site)
            site_packages.append(windows_site)
    if not site_packages:
        return CheckResult(
            "dependencies.api",
            "dependency",
            Status.FAIL,
            "API site-packages could not be located in its uv environment.",
            "Run `uv sync --frozen --extra dev` from apps/api, then rerun the doctor.",
            required=True,
            message_key="dependencies.api.missing_site_packages",
        )
    names = ("fastapi", "uvicorn", "pydantic", "sqlalchemy", "faiss")
    script = (
        _API_VENV_IDENTITY_CODE
        + f"""
import importlib.machinery, json, site
if not identity_valid:
    print(json.dumps({{"venv_valid": False, "missing": []}}))
    sys.exit(2)
paths = json.loads(sys.argv[3])
# Ask for the venv's site layout explicitly. Python 3.13 with -S keeps the base prefix.
runtime_paths = {{pathlib.Path(p).resolve() for p in site.getsitepackages([str(venv)])}}
paths = [p for p in paths if pathlib.Path(p).resolve() in runtime_paths]
names = {names!r}
missing = [n for n in names if importlib.machinery.PathFinder.find_spec(n, paths) is None]
print(json.dumps({{"venv_valid": True, "missing": missing}}))
sys.exit(bool(missing))
"""
    )
    command = [
        str(venv_python),
        "-I",
        "-S",
        "-B",
        "-c",
        script,
        str(venv),
        str(venv_python),
        json.dumps([str(path) for path in site_packages]),
    ]
    options = {"timeout": 8}
    if environment is not None:
        options["env"] = environment
    result = run_command(command, **options)
    if result.error or result.timed_out or result.returncode is None:
        return CheckResult(
            "dependencies.api",
            "dependency",
            Status.ERROR,
            "API dependency inspection could not complete.",
            required=True,
            message_key="dependencies.api.execution_error",
        )
    try:
        payload = json.loads(result.stdout)
    except (TypeError, ValueError):
        payload = None
    if (
        not isinstance(payload, dict)
        or set(payload) != {"venv_valid", "missing"}
        or not isinstance(payload["venv_valid"], bool)
        or not isinstance(payload["missing"], list)
        or any(not isinstance(item, str) for item in payload["missing"])
    ):
        return CheckResult(
            "dependencies.api",
            "dependency",
            Status.ERROR,
            "API dependency inspection could not complete.",
            required=True,
            message_key="dependencies.api.execution_error",
        )
    if not payload["venv_valid"]:
        return CheckResult(
            "dependencies.api",
            "dependency",
            Status.ERROR,
            "API interpreter does not match the configured virtual environment.",
            required=True,
            message_key="dependencies.api.missing_interpreter",
        )
    missing = payload["missing"]
    confirmed_missing = (
        result.returncode == 1
        and not result.stderr.strip()
        and bool(missing)
        and len(set(missing)) == len(missing)
        and all(name in names for name in missing)
    )
    if confirmed_missing:
        return CheckResult(
            "dependencies.api",
            "dependency",
            Status.FAIL,
            "One or more core API packages are not discoverable in the existing environment.",
            "Run `uv sync --frozen --extra dev` from apps/api, then rerun the doctor.",
            required=True,
            message_key="dependencies.api.incomplete",
        )
    if result.returncode != 0 or bool(missing) or result.stderr.strip():
        return CheckResult(
            "dependencies.api",
            "dependency",
            Status.ERROR,
            "API dependency inspection could not complete.",
            required=True,
            message_key="dependencies.api.execution_error",
        )
    return CheckResult(
        "dependencies.api",
        "dependency",
        Status.PASS,
        "Core API packages are discoverable in the existing API virtual environment.",
        required=True,
        message_key="dependencies.api.available",
    )


def _config_check(
    env_path: Path, environ: dict[str, str] | None = None
) -> tuple[CheckResult, list[CheckResult], dict[str, str]]:
    process_environment = os.environ if environ is None else environ
    env_exists = env_path.is_file()
    values = read_env(env_path, process_environment)
    if values is None:
        return (
            CheckResult(
                "config.env",
                "configuration",
                Status.ERROR,
                "API .env file could not be read.",
                "Check local file permissions; the doctor will not print its contents.",
                required=True,
                message_key="config.env.read_error",
            ),
            [],
            {},
        )
    # Restrict secrets to the process lifetime; they are never attached to a CheckResult.
    api_defaults = _read_api_setting_defaults(env_path.parent / "src/config.py")
    model_sources = _configuration_value_sources(
        env_path,
        process_environment,
        api_defaults,
        ("DEFAULT_CHAT_MODEL", "DEFAULT_EMBEDDING_MODEL"),
    )
    provider_sources = _configuration_value_sources(
        env_path,
        process_environment,
        api_defaults,
        ("DEFAULT_CHAT_PROVIDER", "DEFAULT_EMBEDDING_PROVIDER"),
    )
    for key, default in api_defaults.items():
        # API's _clean_env_strings replaces a cleaned string beginning with '#'
        # with that setting's default. Keep this check local and side-effect free.
        value = values.get(key)
        if isinstance(value, str) and value.startswith("#"):
            values[key] = default
        values.setdefault(key, default)
    missing = [
        key for key in api_defaults if key.endswith("MODEL") and not values.get(key)
    ]
    defaults_unavailable = not api_defaults and not all(
        values.get(key) for key in ("DEFAULT_CHAT_MODEL", "DEFAULT_EMBEDDING_MODEL")
    )
    checks = [
        CheckResult(
            "config.required",
            "configuration",
            Status.SKIPPED
            if defaults_unavailable
            else Status.FAIL
            if missing
            else Status.PASS,
            "API settings defaults could not be read."
            if defaults_unavailable
            else "Required configuration fields are missing."
            if missing
            else "Required configuration fields are present.",
            "Check apps/api/src/config.py and rerun the doctor."
            if defaults_unavailable
            else f"Set these fields in apps/api/.env: {', '.join(missing)}."
            if missing
            else "",
            required=True,
            message_key=(
                "config.defaults.unavailable"
                if defaults_unavailable
                else "config.required.missing"
                if missing
                else "config.required.present"
            ),
            configuration_sources=model_sources,
        )
    ]
    chat_provider = values.get("DEFAULT_CHAT_PROVIDER", "anthropic")
    embed_provider = values.get("DEFAULT_EMBEDDING_PROVIDER", "openai")
    supported = chat_provider == "ollama" and embed_provider == "ollama"
    checks.append(
        CheckResult(
            "config.provider",
            "configuration",
            Status.PASS if supported else Status.WARNING,
            "Both configured model providers use Ollama."
            if supported
            else "The current configuration is outside the Ollama-only doctor scope.",
            "Set DEFAULT_CHAT_PROVIDER and DEFAULT_EMBEDDING_PROVIDER to ollama."
            if not supported
            else "",
            required=True,
            message_key="config.provider.supported"
            if supported
            else "config.provider.unsupported",
            configuration_sources=provider_sources,
        )
    )
    env_check = CheckResult(
        "config.env",
        "configuration",
        Status.PASS if env_exists else Status.WARNING,
        "API .env file is present." if env_exists else "API .env file is missing.",
        ""
        if env_exists
        else "Effective process environment variables were also checked.",
        required=False,
        message_key="config.env.present" if env_exists else "config.env.missing",
    )
    return env_check, checks, values


def _configuration_value_sources(
    env_path: Path,
    process_environment: Mapping[str, str],
    api_defaults: Mapping[str, str],
    keys: tuple[str, ...],
) -> tuple[str, ...]:
    """Classify effective values without returning any configuration values."""
    try:
        dotenv_text = (
            env_path.read_text(encoding="utf-8-sig") if env_path.is_file() else ""
        )
        dotenv_keys = set(parse_env_text(dotenv_text, {}))
    except (OSError, UnicodeError, ValueError):
        return ("unknown",)
    environment_keys = {key.upper() for key in process_environment}
    sources = set()
    for key in keys:
        if key in environment_keys:
            sources.add("process_environment")
        elif key in dotenv_keys:
            sources.add("dotenv")
        elif key in api_defaults:
            sources.add("api_defaults")
        else:
            sources.add("missing")
    return tuple(sorted(sources)) if sources else ("unknown",)


def _read_api_setting_defaults(config_path: Path) -> dict[str, str]:
    """Read literal Pydantic Settings defaults without importing API code."""
    try:
        tree = ast.parse(config_path.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeError, SyntaxError):
        return {}
    defaults: dict[str, str] = {}
    wanted = {
        "jwt_secret",
        "default_chat_provider",
        "default_chat_model",
        "default_embedding_provider",
        "default_embedding_model",
        "ollama_base_url",
    }
    for node in ast.walk(tree):
        if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            if node.target.id not in wanted or not isinstance(node.value, ast.Constant):
                continue
            if isinstance(node.value.value, str):
                defaults[node.target.id.upper()] = node.value.value
    return defaults


def _service(check_id: str, url: str, required: bool) -> CheckResult:
    import urllib.error
    import urllib.request

    try:
        request = urllib.request.Request(url, method="GET")
        with open_without_redirect(request, timeout=2) as response:
            ok = 200 <= response.status < 300
    except (OSError, TimeoutError, urllib.error.URLError):
        ok = False
    if ok:
        text = (
            "Backend API liveness endpoint is responding."
            if check_id == "service.api"
            else "Frontend development server is responding."
        )
        return CheckResult(
            check_id,
            "service",
            Status.PASS,
            text,
            "",
            required=required,
            message_key=f"{check_id}.available",
        )
    text = (
        "Backend API is not running or its liveness endpoint is unreachable."
        if check_id == "service.api"
        else "Frontend development server is not running or is unreachable."
    )
    recommendation = (
        "Start the API with the README command. /health checks liveness, not full RAG readiness."
        if check_id == "service.api"
        else "Start the Dashboard development server if you want to check it."
    )
    return CheckResult(
        check_id,
        "service",
        Status.WARNING,
        text,
        recommendation,
        required=required,
        message_key=f"{check_id}.unavailable",
    )


def _same_repository_root(root: Path, context_root: Path) -> bool:
    try:
        if os.path.samefile(root, context_root):
            return True
    except OSError:
        pass
    normalize = lambda path: os.path.normcase(
        os.path.normpath(os.path.abspath(os.fspath(path)))
    )
    return normalize(root) == normalize(context_root)


def _provider_installation_check(
    provider: ProviderAdapter,
    environment: Mapping[str, str] | None,
    executable: Path | None,
) -> CheckResult:
    if environment is None:
        return provider.check_installation(required=True)
    contextual_check = getattr(provider, "check_installation_in_context", None)
    if not callable(contextual_check):
        return CheckResult(
            "ollama.installed",
            "provider",
            Status.ERROR,
            "The provider cannot inspect its CLI in the selected environment.",
            "Use a provider adapter that supports the selected execution context.",
            required=True,
            message_key="ollama.installation.context_unsupported",
        )
    return contextual_check(
        required=True,
        environment=environment,
        executable=executable,
    )


def diagnose_ollama_installation_target(
    execution_context: ExecutionContext,
    provider: ProviderAdapter | None = None,
) -> CheckResult:
    """Read-only Ollama executable probe for a Wizard-selected local target.

    Doctor's normal Ollama checks intentionally follow the API's effective
    provider configuration. The Wizard may choose a local Ollama target while
    that configuration is still absent, so it needs a separate tool-only
    probe. This result is not a rewrite of Doctor's original SKIPPED check.
    """
    executable = execution_context.ollama_path
    if executable is None:
        try:
            from setup_cli.installation.context import discover_repository_ollama

            executable = discover_repository_ollama(execution_context.repo_root)
        except (OSError, ValueError):
            return CheckResult(
                "ollama.installed",
                "provider",
                Status.ERROR,
                "Could not safely inspect the repository-local Ollama executable.",
                required=True,
                message_key="ollama.installation.error",
            )
    if executable is not None and (
        not executable.is_file() or not os.access(executable, os.X_OK)
    ):
        return CheckResult(
            "ollama.installed",
            "provider",
            Status.ERROR,
            "The explicitly selected Ollama executable cannot be verified.",
            required=True,
            message_key="ollama.installation.error",
        )
    result = _provider_installation_check(
        provider or OllamaProvider(),
        execution_context.subprocess_environment(),
        executable,
    )
    if executable is not None and result.status == Status.FAIL:
        # A selected path that disappears between lstat and process creation is
        # a verification race, not proof that no Ollama executable is selected.
        return CheckResult(
            "ollama.installed",
            "provider",
            Status.ERROR,
            "The explicitly selected Ollama executable could not be verified.",
            required=True,
            message_key="ollama.installation.error",
        )
    return result


def run_diagnostics(
    root: Path,
    provider: ProviderAdapter | None = None,
    platform_adapter: PlatformAdapter | None = None,
    execution_context: ExecutionContext | None = None,
) -> tuple[dict[str, str | bool], list[CheckResult]]:
    if execution_context is not None and not _same_repository_root(
        root, execution_context.repo_root
    ):
        raise ValueError("diagnostic root and execution context root must match")
    provider = provider or OllamaProvider()
    platform_adapter = platform_adapter or get_platform_adapter()
    platform_info, platform_check = platform_adapter.identify()
    environment = (
        execution_context.subprocess_environment()
        if execution_context is not None
        else None
    )
    selected_tools = {}
    if execution_context is not None:
        selected_tools = {
            "node": execution_context.node_path,
            "pnpm": execution_context.pnpm_path,
            "uv": execution_context.uv_path,
            "api_base_python": execution_context.api_base_python_path,
            "api_python": execution_context.api_python_path,
            "ollama": execution_context.ollama_path,
        }
        if selected_tools.get(
            "api_python"
        ) == execution_context.api_base_python_path and _path_exists_or_symlink(
            execution_context.api_venv_path or root / "apps/api/.venv"
        ):
            selected_tools["api_python"] = None
    local_node_error = False
    if selected_tools.get("node") is None:
        try:
            from setup_cli.installation.context import discover_repository_node

            selected_tools["node"] = discover_repository_node(root)
        except (OSError, ValueError):
            local_node_error = True
    local_ollama_error = False
    if selected_tools.get("ollama") is None:
        try:
            from setup_cli.installation.context import discover_repository_ollama

            selected_tools["ollama"] = discover_repository_ollama(root)
        except (OSError, ValueError):
            local_ollama_error = True
    local_pnpm_error = False
    local_pnpm_selected = False
    if selected_tools.get("pnpm") is None:
        try:
            from setup_cli.installation.context import discover_repository_pnpm

            selected_tools["pnpm"] = discover_repository_pnpm(root)
            local_pnpm_selected = selected_tools["pnpm"] is not None
        except (OSError, ValueError):
            local_pnpm_error = True
    else:
        try:
            from setup_cli.installation.context import discover_repository_pnpm

            local_pnpm_selected = selected_tools["pnpm"] == discover_repository_pnpm(
                root
            )
        except (OSError, ValueError):
            local_pnpm_error = True
    checks = [platform_check]
    package = json.loads((root / "package.json").read_text(encoding="utf-8-sig"))
    node_min = package.get("engines", {}).get("node", ">=20").lstrip(">= ")
    pnpm_exact = package.get("packageManager", "pnpm").split("@")[-1].split("+")[0]
    python_project = root / "apps/api/pyproject.toml"
    pyproject = python_project.read_text(encoding="utf-8-sig")
    py_min_match = re.search(r'requires-python\s*=\s*">=([0-9.]+)"', pyproject)
    python_min = py_min_match.group(1) if py_min_match else None
    operating_system = platform_info.get("operating_system")
    selected_pnpm = selected_tools.get("pnpm")
    pnpm_needs_node = local_pnpm_selected
    if (
        not pnpm_needs_node
        and selected_pnpm is not None
        and selected_pnpm.suffix.casefold() in {".js", ".cjs", ".mjs"}
    ):
        try:
            from setup_cli.installation.context import is_pnpm_javascript_entrypoint

            if is_pnpm_javascript_entrypoint(selected_pnpm):
                pnpm_needs_node = True
        except (OSError, ValueError):
            local_pnpm_error = True
    pnpm_node = selected_tools.get("node")
    if pnpm_node is None and pnpm_needs_node:
        path_value = (
            next(
                (value for key, value in environment.items() if key.lower() == "path"),
                "",
            )
            if environment is not None
            else None
        )
        node_value = shutil.which("node", path=path_value)
        pnpm_node = Path(os.path.abspath(node_value)) if node_value else None
        if pnpm_node is None:
            local_pnpm_error = True
    if local_pnpm_selected:
        try:
            from setup_cli.installation.context import is_pnpm_javascript_entrypoint

            if not is_pnpm_javascript_entrypoint(selected_pnpm):
                local_pnpm_error = True
        except (OSError, ValueError):
            local_pnpm_error = True
    pnpm_check = (
        CheckResult(
            "tool.pnpm",
            "tool",
            Status.ERROR,
            "Could not safely inspect the repository-local package manager.",
            required=True,
            message_key="tool.execution_error",
            message_params={"tool": "pnpm"},
        )
        if local_pnpm_error
        else _tool(
            "tool.pnpm",
            ["pnpm", "--version"],
            True,
            pnpm_exact,
            exact=True,
            cwd=root,
            environment=environment,
            executable=selected_pnpm,
            node_executable=pnpm_node if pnpm_needs_node else None,
        )
    )
    homebrew_check = (
        CheckResult(
            "tool.homebrew",
            "tool",
            Status.SKIPPED,
            f"Homebrew is not applicable on {operating_system}; check skipped.",
            "",
            required=False,
            message_key="tool.homebrew.not_applicable",
            message_params={"tool": "Homebrew"},
        )
        if operating_system in {"Windows", "Linux"}
        else _tool(
            "tool.homebrew", ["brew", "--version"], False, environment=environment
        )
    )
    node_check = (
        CheckResult(
            "tool.node",
            "tool",
            Status.ERROR,
            "Could not safely inspect the repository-local Node.js runtime.",
            required=True,
            message_key="tool.execution_error",
            message_params={"tool": "Node.js"},
        )
        if local_node_error
        else _tool(
            "tool.node",
            ["node", "--version"],
            True,
            node_min,
            cwd=root,
            environment=environment,
            executable=selected_tools.get("node"),
        )
    )
    checks.extend(
        [
            homebrew_check,
            node_check,
            pnpm_check,
            _tool(
                "tool.uv",
                ["uv", "--version"],
                True,
                environment=environment,
                executable=selected_tools.get("uv"),
            ),
            _python_tool_check(
                root,
                python_min,
                environment,
                selected_tools.get("api_python"),
                execution_context.api_venv_path
                if execution_context is not None
                else None,
                selected_base_python=(
                    selected_tools.get("api_base_python")
                    if execution_context is not None
                    and not _path_exists_or_symlink(
                        execution_context.api_venv_path or root / "apps/api/.venv"
                    )
                    else None
                ),
                selected_base_python_identity=(
                    execution_context.api_base_python_identity
                    if execution_context is not None
                    and not _path_exists_or_symlink(
                        execution_context.api_venv_path or root / "apps/api/.venv"
                    )
                    else None
                ),
            ),
        ]
    )
    checks.append(_frontend_dependencies(root, environment, selected_tools.get("node")))
    checks.append(
        _api_dependencies(
            root,
            environment,
            selected_tools.get("api_python"),
            execution_context.api_venv_path if execution_context is not None else None,
        )
    )
    env_status, config_checks, values = _config_check(root / "apps/api/.env")
    checks.extend([env_status, *config_checks])
    ollama_needed = (
        values.get("DEFAULT_CHAT_PROVIDER") == "ollama"
        or values.get("DEFAULT_EMBEDDING_PROVIDER") == "ollama"
    )
    checks.append(
        CheckResult(
            "ollama.installed",
            "provider",
            Status.ERROR,
            "Could not safely inspect the repository-local Ollama executable.",
            required=True,
            message_key="ollama.installation.error",
        )
        if ollama_needed and local_ollama_error
        else (
            _provider_installation_check(
                provider, environment, selected_tools.get("ollama")
            )
        )
        if ollama_needed
        else CheckResult(
            "ollama.installed",
            "provider",
            Status.SKIPPED,
            "Ollama check skipped because the configuration does not select it.",
            required=False,
            message_key="ollama.installation.not_selected",
        )
    )
    ollama_models: list[str] | None = None
    if ollama_needed:
        base_url = values.get("OLLAMA_BASE_URL") or "http://localhost:11434"
        safe_url, url_error = validate_loopback_http_url(base_url)
        if url_error:
            not_loopback = url_error == "not_loopback"
            checks.append(
                CheckResult(
                    "ollama.service",
                    "service",
                    Status.FAIL,
                    "Configured Ollama URL is invalid or outside the supported loopback scope.",
                    "Use an HTTP(S) loopback URL without credentials, query, or fragment.",
                    required=True,
                    message_key="ollama.service.url_not_loopback"
                    if not_loopback
                    else "ollama.service.url_invalid",
                )
            )
        else:
            ollama_service, ollama_models = provider.check_service(safe_url)
            checks.append(ollama_service)
        chat_model = values.get("DEFAULT_CHAT_MODEL", "")
        embed_model = values.get("DEFAULT_EMBEDDING_MODEL", "")
        if values.get("DEFAULT_CHAT_PROVIDER") == "ollama" and chat_model:
            checks.append(
                provider.check_model(
                    chat_model, ollama_models, "ollama.chat_model", "provider"
                )
            )
        else:
            checks.append(
                CheckResult(
                    "ollama.chat_model",
                    "provider",
                    Status.SKIPPED,
                    "Chat model is not configured for Ollama.",
                    required=False,
                    message_key="ollama.chat_model.not_selected",
                )
            )
        if values.get("DEFAULT_EMBEDDING_PROVIDER") == "ollama" and embed_model:
            checks.append(
                provider.check_model(
                    embed_model, ollama_models, "ollama.embedding_model", "provider"
                )
            )
        else:
            checks.append(
                CheckResult(
                    "ollama.embedding_model",
                    "provider",
                    Status.SKIPPED,
                    "Embedding model is not configured for Ollama.",
                    required=False,
                    message_key="ollama.embedding_model.not_selected",
                )
            )
    else:
        checks.extend(
            [
                CheckResult(
                    "ollama.service",
                    "service",
                    Status.SKIPPED,
                    "Ollama check skipped because the configuration does not select it.",
                    message_key="ollama.service.not_selected",
                ),
                CheckResult(
                    "ollama.chat_model",
                    "provider",
                    Status.SKIPPED,
                    "Ollama model check skipped.",
                    message_key="ollama.chat_model.not_selected",
                ),
                CheckResult(
                    "ollama.embedding_model",
                    "provider",
                    Status.SKIPPED,
                    "Ollama model check skipped.",
                    message_key="ollama.embedding_model.not_selected",
                ),
            ]
        )
    checks.extend(
        [
            _service("service.api", "http://127.0.0.1:8000/health", False),
            _service("service.frontend", "http://127.0.0.1:3000/", False),
        ]
    )
    return platform_info, checks


class LocalDeployment:
    """Current local deployment profile implementing the deployment interface."""

    name = "local"

    def __init__(
        self,
        provider: ProviderAdapter | None = None,
        platform_adapter: PlatformAdapter | None = None,
        execution_context: ExecutionContext | None = None,
    ) -> None:
        self.provider = provider or OllamaProvider()
        self.platform_adapter = platform_adapter or get_platform_adapter()
        self.execution_context = execution_context

    def diagnose(self, root: Path) -> tuple[dict[str, str | bool], list[CheckResult]]:
        return run_diagnostics(
            root, self.provider, self.platform_adapter, self.execution_context
        )
