import json
import urllib.error
import urllib.request
from collections.abc import Mapping
from pathlib import Path

from setup_cli.core.commands import run_command
from setup_cli.core.http import open_without_redirect, validate_loopback_http_url
from setup_cli.core.models import CheckResult, Status
from setup_cli.core.versions import parse_version


def check_installation(
    required: bool = False,
) -> CheckResult:
    return _check_installation(["ollama", "--version"], required)


def check_installation_in_context(
    required: bool,
    environment: Mapping[str, str],
    executable: Path | None,
) -> CheckResult:
    command = (
        [str(executable), "--version"]
        if executable is not None
        else ["ollama", "--version"]
    )
    return _check_installation(command, required, environment)


def _check_installation(
    command: list[str],
    required: bool,
    environment: Mapping[str, str] | None = None,
) -> CheckResult:
    options = {"timeout": 3}
    if environment is not None:
        options["env"] = environment
    result = run_command(command, **options)
    if result.error == "not_found":
        return CheckResult(
            "ollama.installed",
            "provider",
            Status.FAIL if required else Status.WARNING,
            "Ollama CLI was not found.",
            "Install Ollama if you plan to use local models.",
            required=required,
            message_key="ollama.installation.missing",
        )
    if result.timed_out or result.error or result.returncode != 0:
        return CheckResult(
            "ollama.installed",
            "provider",
            Status.ERROR,
            "Could not read the Ollama version.",
            "Check the Ollama installation and try again.",
            required=required,
            message_key="ollama.installation.error",
        )
    output = (result.stdout or result.stderr).strip()
    import re

    match = re.search(r"\d+(?:\.\d+){0,3}", output)
    version = match.group(0) if match else None
    if not version or parse_version(version) is None:
        return CheckResult(
            "ollama.installed",
            "provider",
            Status.WARNING,
            "Ollama is installed, but its version could not be parsed.",
            required=required,
            message_key="ollama.installation.version_unknown",
        )
    return CheckResult(
        "ollama.installed",
        "provider",
        Status.PASS,
        "Ollama CLI is installed.",
        detected_version=version,
        required=required,
        message_key="ollama.installation.available",
    )


def fetch_models(
    base_url: str, timeout: float = 3.0
) -> tuple[list[str] | None, str | None]:
    safe_url, url_error = validate_loopback_http_url(base_url)
    if url_error:
        return None, url_error
    request = urllib.request.Request(f"{safe_url}/api/tags", method="GET")
    try:
        with open_without_redirect(request, timeout=timeout) as response:
            payload = json.loads(response.read(1_000_000))
    except (OSError, TimeoutError, urllib.error.URLError):
        return None, "unreachable"
    except (ValueError, TypeError):
        return None, "invalid_response"
    if not isinstance(payload, dict) or not isinstance(payload.get("models", []), list):
        return None, "invalid_response"
    models = payload.get("models", [])
    names = [
        item["name"]
        for item in models
        if isinstance(item, dict) and isinstance(item.get("name"), str)
    ]
    if len(names) != len(models):
        return None, "invalid_response"
    return names, None


def check_service(base_url: str) -> tuple[CheckResult, list[str] | None]:
    models, error = fetch_models(base_url)
    if error == "unreachable":
        return CheckResult(
            "ollama.service",
            "service",
            Status.WARNING,
            "Ollama service is not reachable.",
            "Start Ollama and confirm OLLAMA_BASE_URL.",
            required=False,
            message_key="ollama.service.unreachable",
        ), None
    if error:
        return CheckResult(
            "ollama.service",
            "service",
            Status.ERROR,
            "Ollama returned an invalid model list response.",
            "Check that the configured local service is Ollama.",
            required=True,
            message_key="ollama.service.invalid_response",
        ), None
    return CheckResult(
        "ollama.service",
        "service",
        Status.PASS,
        "Ollama service is reachable.",
        message_key="ollama.service.available",
    ), models


def check_model(
    model: str, installed: list[str] | None, check_id: str, category: str
) -> CheckResult:
    if installed is None:
        return CheckResult(
            check_id,
            category,
            Status.SKIPPED,
            "Model check skipped because the Ollama service is unavailable.",
            required=True,
            model_name=model,
            message_key="ollama.model.service_unavailable",
        )
    if canonical_model_name(model) in {
        canonical_model_name(name) for name in installed
    }:
        return CheckResult(
            check_id,
            category,
            Status.PASS,
            "Configured model is present.",
            required=True,
            model_name=model,
            message_key="ollama.model.present",
        )
    return CheckResult(
        check_id,
        category,
        Status.FAIL,
        "Configured model is not downloaded.",
        "Download the configured model with Ollama when ready.",
        required=True,
        model_name=model,
        message_key="ollama.model.missing",
    )


def canonical_model_name(name: str) -> str:
    """Normalize an omitted tag to Ollama's default `latest` without dropping namespace."""
    normalized = name.strip()
    last_slash = normalized.rfind("/")
    last_colon = normalized.rfind(":")
    if last_colon <= last_slash:
        return f"{normalized}:latest"
    return normalized


class OllamaProvider:
    """Ollama implementation of the provider diagnostic interface."""

    name = "ollama"
    check_installation = staticmethod(check_installation)
    check_installation_in_context = staticmethod(check_installation_in_context)
    check_service = staticmethod(check_service)
    check_model = staticmethod(check_model)
