import ast
import json
import os
import re
import shutil
from pathlib import Path, PureWindowsPath

from setup_cli.core.commands import run_command
from setup_cli.core.http import open_without_redirect, validate_loopback_http_url
from setup_cli.core.interfaces import PlatformAdapter, ProviderAdapter
from setup_cli.core.models import CheckResult, Status
from setup_cli.core.versions import at_least, is_prerelease, parse_version
from setup_cli.platforms import get_platform_adapter
from setup_cli.providers.ollama import OllamaProvider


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
    if not path.exists():
        file_values: dict[str, str] = {}
        dotenv_variables: dict[str, str] = {}
    else:
        try:
            if not path.is_file():
                return None
            lines = path.read_text(encoding="utf-8-sig").splitlines()
        except (OSError, UnicodeError):
            return None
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
) -> CheckResult:
    required_version = f"=={minimum}" if exact else f">={minimum}" if minimum else None
    tool_name = {
        "tool.homebrew": "Homebrew",
        "tool.node": "Node.js",
        "tool.pnpm": "pnpm",
        "tool.uv": "uv",
        "tool.python": "Python",
    }.get(check_id, check_id.removeprefix("tool."))
    result = (
        run_command(command, timeout=3, cwd=cwd)
        if cwd is not None
        else run_command(command, timeout=3)
    )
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


def _find_python(is_windows: bool | None = None) -> str:
    windows = (os.name == "nt") if is_windows is None else is_windows
    if not windows:
        return shutil.which("python3") or shutil.which("python") or "python3"
    store_candidate: str | None = None
    non_store_path: str | None = None
    for candidate in ("python", "python3", "py"):
        found = shutil.which(candidate)
        if not found:
            continue
        if not _is_windows_store_alias(found):
            return found
        if store_candidate is None:
            store_candidate = found
        if non_store_path is None:
            entries = [
                entry
                for entry in os.environ.get("PATH", "").split(os.pathsep)
                if entry and not _is_windows_store_alias_dir(entry)
            ]
            non_store_path = os.pathsep.join(entries)
        if non_store_path:
            alternate = shutil.which(candidate, path=non_store_path)
            if alternate and not _is_windows_store_alias(alternate):
                return alternate
    return store_candidate or "python"


def _api_venv_python(root: Path) -> Path | None:
    """Return the API environment interpreter using its Unix or Windows layout."""
    venv = root / "apps/api/.venv"
    candidates = (
        (venv / "Scripts/python.exe", venv / "bin/python")
        if os.name == "nt"
        else (venv / "bin/python", venv / "Scripts/python.exe")
    )
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return None


def _python_tool_check(root: Path, minimum: str | None) -> CheckResult:
    """Check the API interpreter first, falling back to PATH only without a venv."""
    venv = root / "apps/api/.venv"
    api_python = _api_venv_python(root)
    if api_python is not None:
        return _tool(
            "tool.python", [str(api_python), "--version"], True, minimum
        )
    if venv.exists():
        required_version = f">={minimum}" if minimum else None
        return CheckResult(
            "tool.python",
            "tool",
            Status.ERROR,
            "Could not inspect this tool.",
            "Check that the API virtual environment is intact.",
            required=True,
            required_version=required_version,
            message_key="tool.execution_error",
            message_params={"tool": "Python"},
        )
    python_executable = _find_python()
    check = _tool("tool.python", [python_executable, "--version"], True, minimum)
    if check.status == Status.ERROR and _is_windows_store_alias(python_executable):
        required_version = f">={minimum}" if minimum else None
        return CheckResult(
            "tool.python",
            "tool",
            Status.FAIL,
            "Required tool is not installed.",
            "Install this tool if your selected workflow needs it.",
            required=True,
            required_version=required_version,
            message_key="tool.missing",
            message_params={"tool": "Python"},
        )
    return check


def _frontend_dependencies(root: Path) -> CheckResult:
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
    result = run_command(["node", "-e", script, payload], timeout=5, cwd=root)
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


def _api_dependencies(root: Path) -> CheckResult:
    venv = root / "apps/api/.venv"
    venv_python = _api_venv_python(root)
    if venv_python is None:
        return CheckResult(
            "dependencies.api",
            "dependency",
            Status.FAIL,
            "The API uv environment was not found.",
            "From apps/api, run `uv sync --frozen --extra dev`.",
            required=True,
            message_key="dependencies.api.missing_environment",
        )
    site_packages = list((venv / "lib").glob("python*/site-packages"))
    windows_site = venv / "Lib/site-packages"
    if windows_site.is_dir():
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
        "import importlib.machinery,json,pathlib,sys; "
        "paths=json.loads(sys.argv[1]); "
        "version=f'python{sys.version_info.major}.{sys.version_info.minor}'; "
        "paths=[p for p in paths if pathlib.Path(p).parent.name==version or "
        "(sys.platform=='win32' and pathlib.Path(p).parent.name.lower()=='lib')]; "
        f"names={names!r}; "
        "missing=[n for n in names if importlib.machinery.PathFinder.find_spec(n,paths) is None]; "
        "print(','.join(missing)); sys.exit(bool(missing))"
    )
    result = run_command(
        [
            str(venv_python),
            "-I",
            "-S",
            "-B",
            "-c",
            script,
            json.dumps([str(path) for path in site_packages]),
        ],
        timeout=8,
    )
    if result.error or result.timed_out or result.returncode is None:
        return CheckResult(
            "dependencies.api",
            "dependency",
            Status.ERROR,
            "API dependency inspection could not complete.",
            required=True,
            message_key="dependencies.api.execution_error",
        )
    output = result.stdout.strip()
    missing = output.split(",") if output else []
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
    if (
        result.returncode != 0
        or result.stdout not in ("\n", "\r\n")
        or result.stderr.strip()
    ):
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
    env_exists = env_path.is_file()
    values = read_env(env_path, environ)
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


def run_diagnostics(
    root: Path,
    provider: ProviderAdapter | None = None,
    platform_adapter: PlatformAdapter | None = None,
) -> tuple[dict[str, str | bool], list[CheckResult]]:
    provider = provider or OllamaProvider()
    platform_adapter = platform_adapter or get_platform_adapter()
    platform_info, platform_check = platform_adapter.identify()
    checks = [platform_check]
    package = json.loads((root / "package.json").read_text(encoding="utf-8-sig"))
    node_min = package.get("engines", {}).get("node", ">=20").lstrip(">= ")
    pnpm_exact = package.get("packageManager", "pnpm").split("@")[-1].split("+")[0]
    python_project = root / "apps/api/pyproject.toml"
    pyproject = python_project.read_text(encoding="utf-8-sig")
    py_min_match = re.search(r'requires-python\s*=\s*">=([0-9.]+)"', pyproject)
    python_min = py_min_match.group(1) if py_min_match else None
    homebrew_check = (
        CheckResult(
            "tool.homebrew",
            "tool",
            Status.SKIPPED,
            "Homebrew is not applicable on Windows; check skipped.",
            "",
            required=False,
            message_key="tool.homebrew.not_applicable",
            message_params={"tool": "Homebrew"},
        )
        if platform_info.get("operating_system") == "Windows"
        else _tool("tool.homebrew", ["brew", "--version"], False)
    )
    checks.extend(
        [
            homebrew_check,
            _tool("tool.node", ["node", "--version"], True, node_min, cwd=root),
            _tool(
                "tool.pnpm",
                ["pnpm", "--version"],
                True,
                pnpm_exact,
                exact=True,
                cwd=root,
            ),
            _tool("tool.uv", ["uv", "--version"], True),
            _python_tool_check(root, python_min),
        ]
    )
    checks.append(_frontend_dependencies(root))
    checks.append(_api_dependencies(root))
    env_status, config_checks, values = _config_check(root / "apps/api/.env")
    checks.extend([env_status, *config_checks])
    ollama_needed = (
        values.get("DEFAULT_CHAT_PROVIDER") == "ollama"
        or values.get("DEFAULT_EMBEDDING_PROVIDER") == "ollama"
    )
    checks.append(
        provider.check_installation(required=True)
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
    ) -> None:
        self.provider = provider or OllamaProvider()
        self.platform_adapter = platform_adapter or get_platform_adapter()

    def diagnose(self, root: Path) -> tuple[dict[str, str | bool], list[CheckResult]]:
        return run_diagnostics(root, self.provider, self.platform_adapter)
