"""Read-only installation readiness assessment for Launcher callers."""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from types import MappingProxyType

from setup_cli.core.http import validate_loopback_http_url
from setup_cli.core.models import CheckResult, Status
from setup_cli.deployments.local import run_diagnostics
from setup_cli.installation.bootstrap import cli_bootstrap_ready
from setup_cli.installation.configuration import ConfigState, ConfigurationManager
from setup_cli.installation.context import ExecutionContext
from setup_cli.installation.macos import inspect_widget_artifact
from setup_cli.installation.ollama import OllamaHTTPClient, OllamaResponse
from setup_cli.installation.planner import CHECK_IDS, ConfigurationFacts
from setup_cli.providers.ollama import canonical_model_name
from setup_cli.runtime.models import InstallationReadiness


class RequirementState(StrEnum):
    SATISFIED = "satisfied"
    MISSING = "missing"
    UNVERIFIED = "unverified"
    ERROR = "error"


@dataclass(frozen=True)
class RequirementResult:
    requirement_id: str
    state: RequirementState
    message_key: str
    check_ids: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not isinstance(self.state, RequirementState):
            raise TypeError("state must be a RequirementState")
        if (
            type(self.requirement_id) is not str
            or self.requirement_id not in REQUIRED_REQUIREMENT_IDS
        ):
            raise ValueError("requirement_id is not part of the readiness contract")
        if (
            type(self.message_key) is not str
            or re.fullmatch(r"[a-z][a-z0-9_.-]*", self.message_key) is None
        ):
            raise ValueError("message_key must be a stable identifier")
        if type(self.check_ids) is not tuple or any(
            type(value) is not str or value not in CHECK_IDS for value in self.check_ids
        ):
            raise ValueError("check_ids must contain known Doctor identifiers")


@dataclass(frozen=True)
class InstallationReadinessReport:
    readiness: InstallationReadiness
    requirements: tuple[RequirementResult, ...]
    doctor_checks: tuple[CheckResult, ...] = field(default=(), repr=False)
    execution_context: ExecutionContext | None = field(default=None, repr=False)
    configuration_facts: ConfigurationFacts | None = field(default=None, repr=False)

    def __post_init__(self) -> None:
        if not isinstance(self.readiness, InstallationReadiness):
            raise TypeError("readiness must be an InstallationReadiness")
        if type(self.requirements) is not tuple or any(
            not isinstance(item, RequirementResult) for item in self.requirements
        ):
            raise TypeError("requirements must be a tuple of RequirementResult values")
        identifiers = tuple(item.requirement_id for item in self.requirements)
        if len(set(identifiers)) != len(identifiers):
            raise ValueError("requirement IDs must be unique")
        if set(identifiers) != REQUIRED_REQUIREMENT_IDS:
            raise ValueError(
                "report must contain the complete required requirement set"
            )
        if type(self.doctor_checks) is not tuple or any(
            not isinstance(item, CheckResult) for item in self.doctor_checks
        ):
            raise TypeError("doctor_checks must contain CheckResult values")
        if self.execution_context is not None and not isinstance(
            self.execution_context, ExecutionContext
        ):
            raise TypeError("execution_context must be an ExecutionContext or None")
        if self.configuration_facts is not None and not isinstance(
            self.configuration_facts, ConfigurationFacts
        ):
            raise TypeError("configuration_facts must be ConfigurationFacts or None")
        if _aggregate(self.requirements) != self.readiness:
            raise ValueError("readiness must agree with the structured requirements")

    @property
    def missing_requirements(self) -> tuple[str, ...]:
        return tuple(
            item.requirement_id
            for item in self.requirements
            if item.state == RequirementState.MISSING
        )

    @property
    def unverified_requirements(self) -> tuple[str, ...]:
        return tuple(
            item.requirement_id
            for item in self.requirements
            if item.state == RequirementState.UNVERIFIED
        )

    @property
    def error_requirements(self) -> tuple[str, ...]:
        return tuple(
            item.requirement_id
            for item in self.requirements
            if item.state == RequirementState.ERROR
        )


# Explicit allow-list. Optional Doctor checks and API/dashboard service checks are
# deliberately excluded; they describe runtime availability, not installation.
DOCTOR_REQUIREMENTS = MappingProxyType(
    {
        "platform.support": "platform.supported",
        "tool.node": "tool.node",
        "tool.pnpm": "tool.pnpm",
        "tool.uv": "tool.uv",
        "tool.python": "tool.api_python",
        "dependencies.frontend": "dependencies.frontend",
        "dependencies.api": "dependencies.api",
        "config.required": "configuration.required",
        "config.provider": "configuration.provider",
        "ollama.installed": "ollama.installed",
        "ollama.service": "ollama.models_available",
        "ollama.chat_model": "ollama.chat_model",
        "ollama.embedding_model": "ollama.embedding_model",
    }
)

EXTRA_REQUIREMENT_IDS = frozenset(
    {
        "repository.identity",
        "bootstrap.cli_runtime",
        "configuration.jwt_and_required_fields",
        "configuration.local_ollama_profile",
        "configuration.jwt_secret",
        "widget.build_artifact",
        "ollama.embedding_dimension",
        "doctor.diagnostics",
    }
)
REQUIRED_REQUIREMENT_IDS = (
    frozenset(DOCTOR_REQUIREMENTS.values()) | EXTRA_REQUIREMENT_IDS
)


def _doctor_state(check: CheckResult | None, check_id: str) -> RequirementState:
    if check is None:
        return RequirementState.UNVERIFIED
    if not isinstance(check.status, Status):
        return RequirementState.ERROR
    if check.status == Status.PASS and check.probe_failure_reason is not None:
        return RequirementState.ERROR
    if check.status == Status.PASS:
        return RequirementState.SATISFIED
    if check.status == Status.ERROR:
        return RequirementState.ERROR
    if check.probe_failure_reason is not None:
        if check.probe_failure_reason.value in {
            "execution_error",
            "timeout",
            "nonzero_exit",
        }:
            return RequirementState.ERROR
        if check.probe_failure_reason.value in {
            "version_parse_failure",
            "preference_mismatch",
        }:
            return RequirementState.UNVERIFIED
        if check.probe_failure_reason.value in {
            "executable_not_found",
            "version_mismatch",
        }:
            return RequirementState.MISSING
    if (
        check_id == "config.required"
        and check.message_key == "config.defaults.unavailable"
    ):
        return RequirementState.ERROR
    if (
        check_id == "ollama.service"
        and check.message_key == "ollama.service.unreachable"
    ):
        return RequirementState.UNVERIFIED
    if (
        check_id == "config.provider"
        and check.message_key == "config.provider.unsupported"
    ):
        return RequirementState.MISSING
    if (
        check_id in {"ollama.chat_model", "ollama.embedding_model"}
        and check.status == Status.SKIPPED
    ):
        return RequirementState.UNVERIFIED
    if check.status == Status.FAIL:
        explicit_missing = {
            ("tool.node", "tool.missing"),
            ("tool.pnpm", "tool.missing"),
            ("tool.uv", "tool.missing"),
            ("tool.python", "tool.missing"),
            ("dependencies.frontend", "dependencies.frontend.incomplete"),
            ("dependencies.api", "dependencies.api.missing_environment"),
            ("dependencies.api", "dependencies.api.missing_site_packages"),
            ("config.required", "config.required.missing"),
            ("config.provider", "config.provider.unsupported"),
            ("ollama.installed", "ollama.installation.missing"),
            ("ollama.chat_model", "ollama.model.missing"),
            ("ollama.embedding_model", "ollama.model.missing"),
        }
        if (check_id, check.message_key) in explicit_missing:
            return RequirementState.MISSING
        return RequirementState.UNVERIFIED
    return RequirementState.UNVERIFIED


def _aggregate(items: Iterable[RequirementResult]) -> InstallationReadiness:
    values = tuple(items)
    identifiers = tuple(item.requirement_id for item in values)
    if len(set(identifiers)) != len(identifiers):
        raise ValueError("requirement IDs must be unique")
    if set(identifiers) - REQUIRED_REQUIREMENT_IDS:
        raise ValueError("unknown requirement ID")
    if set(identifiers) != REQUIRED_REQUIREMENT_IDS:
        return InstallationReadiness.UNVERIFIED
    states = {item.state for item in values}
    if RequirementState.ERROR in states:
        return InstallationReadiness.ERROR
    if RequirementState.MISSING in states:
        return InstallationReadiness.NOT_READY
    if RequirementState.UNVERIFIED in states:
        return InstallationReadiness.UNVERIFIED
    return InstallationReadiness.READY


def _make_report(
    states: dict[str, RequirementState],
    context: ExecutionContext | None,
    doctor_checks: tuple[CheckResult, ...] = (),
    configuration_facts: ConfigurationFacts | None = None,
) -> InstallationReadinessReport:
    requirement_for_check = {value: key for key, value in DOCTOR_REQUIREMENTS.items()}
    results = tuple(
        RequirementResult(
            requirement_id,
            states.get(requirement_id, RequirementState.UNVERIFIED),
            f"readiness.{requirement_id.replace('.', '_')}.{states.get(requirement_id, RequirementState.UNVERIFIED).value}",
            (requirement_for_check[requirement_id],)
            if requirement_id in requirement_for_check
            else (),
        )
        for requirement_id in sorted(REQUIRED_REQUIREMENT_IDS)
    )
    return InstallationReadinessReport(
        _aggregate(results), results, doctor_checks, context, configuration_facts
    )


def evaluate_installation_readiness(
    context: ExecutionContext,
    *,
    diagnostics: Callable = run_diagnostics,
    configuration_factory: Callable = ConfigurationManager,
    bootstrap_check: Callable[[ExecutionContext], bool] = cli_bootstrap_ready,
    widget_probe: Callable[[Path], tuple[bool, bool]] = inspect_widget_artifact,
    dimension_probe: Callable[[str, str], int | None] | None = None,
    tags_probe: Callable[[str], OllamaResponse] | None = None,
) -> InstallationReadinessReport:
    """Assess current installation evidence without authorizing or performing changes.

    The embedding request is bounded and may load the configured model into
    Ollama; it does not change installation files or configuration.
    """
    if not isinstance(context, ExecutionContext):
        raise TypeError("context must be an ExecutionContext")
    states: dict[str, RequirementState] = {}
    host_supported = False
    try:
        from setup_cli.wizard_orchestrator import repository_root

        root = repository_root(context.repo_root)
        if root != context.repo_root:
            raise ValueError
        states["repository.identity"] = RequirementState.SATISFIED
    except Exception:  # noqa: BLE001 - do not publish filesystem/parser exception text
        states["repository.identity"] = RequirementState.ERROR
        states["doctor.diagnostics"] = RequirementState.UNVERIFIED
        return _make_report(states, context)

    try:
        ready = bootstrap_check(context)
        states["bootstrap.cli_runtime"] = (
            RequirementState.SATISFIED if ready else RequirementState.UNVERIFIED
        )
    except Exception:  # noqa: BLE001
        states["bootstrap.cli_runtime"] = RequirementState.ERROR

    try:
        configuration_manager = configuration_factory(context)
        inspection = configuration_manager.inspect_effective_environment()
        if (
            inspection.state == ConfigState.ERROR
            or inspection.state == ConfigState.UNSAFE
        ):
            config_state = RequirementState.ERROR
        elif inspection.state in {
            ConfigState.MISSING,
            ConfigState.INCOMPLETE,
            ConfigState.INVALID,
        }:
            config_state = RequirementState.MISSING
        elif inspection.state == ConfigState.VALID:
            config_state = RequirementState.SATISFIED
        else:
            config_state = RequirementState.UNVERIFIED
        facts = inspection.facts
        states["configuration.jwt_and_required_fields"] = config_state
        if config_state != RequirementState.SATISFIED:
            states["configuration.local_ollama_profile"] = config_state
        elif facts.state.value == "valid_ollama":
            states["configuration.local_ollama_profile"] = RequirementState.SATISFIED
        elif facts.state.value == "valid_other":
            states["configuration.local_ollama_profile"] = RequirementState.MISSING
        else:
            states["configuration.local_ollama_profile"] = RequirementState.ERROR
        states["configuration.jwt_secret"] = (
            RequirementState.SATISFIED
            if facts.jwt_secret_validated is True
            else RequirementState.MISSING
            if facts.jwt_secret_validated is False
            else RequirementState.UNVERIFIED
        )
    except Exception:  # noqa: BLE001
        configuration_manager = None
        inspection = None
        facts = None
        states["configuration.jwt_and_required_fields"] = RequirementState.ERROR
        states["configuration.local_ollama_profile"] = RequirementState.ERROR
        states["configuration.jwt_secret"] = RequirementState.ERROR

    checks: tuple[CheckResult, ...] = ()
    platform_info: dict[str, str | bool] = {}
    try:
        platform_info, raw_checks = diagnostics(
            context.repo_root, execution_context=context
        )
        if not isinstance(raw_checks, (list, tuple)) or any(
            not isinstance(item, CheckResult)
            or type(item.check_id) is not str
            or not isinstance(item.status, Status)
            for item in raw_checks
        ):
            raise ValueError
        check_map = {item.check_id: item for item in raw_checks}
        if len(check_map) != len(raw_checks) or any(
            item.check_id not in CHECK_IDS for item in raw_checks
        ):
            raise ValueError
        checks = tuple(raw_checks)
        states["doctor.diagnostics"] = RequirementState.SATISFIED
        for check_id, requirement_id in DOCTOR_REQUIREMENTS.items():
            states[requirement_id] = _doctor_state(check_map.get(check_id), check_id)
        if inspection is not None:
            required_config = check_map.get("config.required")
            doctor_provider = check_map.get("config.provider")
            config_is_valid = inspection.state == ConfigState.VALID
            if (
                config_is_valid
                and required_config is not None
                and required_config.status == Status.FAIL
            ):
                states["configuration.jwt_and_required_fields"] = RequirementState.ERROR
            doctor_says_ollama = (
                doctor_provider is not None and doctor_provider.status == Status.PASS
            )
            facts_say_ollama = facts is not None and facts.state.value == "valid_ollama"
            if (
                config_is_valid
                and doctor_provider is not None
                and doctor_says_ollama != facts_say_ollama
            ):
                states["configuration.local_ollama_profile"] = RequirementState.ERROR
            if facts is not None and facts.state.value == "valid_ollama":
                for check_id, model in (
                    ("ollama.chat_model", facts.chat_model),
                    ("ollama.embedding_model", facts.embedding_model),
                ):
                    check = check_map.get(check_id)
                    if (
                        check is not None
                        and check.model_name is not None
                        and model is not None
                        and canonical_model_name(check.model_name)
                        != canonical_model_name(model)
                    ):
                        states[DOCTOR_REQUIREMENTS[check_id]] = RequirementState.ERROR
        supported_host = (
            platform_info.get("operating_system") == "Darwin"
            and platform_info.get("architecture") in {"arm64", "aarch64"}
            and platform_info.get("supported") is True
        )
        host_supported = supported_host
        if supported_host:
            states["platform.supported"] = _doctor_state(
                check_map.get("platform.support"), "platform.support"
            )
        elif isinstance(platform_info, dict) and platform_info.get("operating_system"):
            states["platform.supported"] = RequirementState.MISSING
        else:
            states["platform.supported"] = RequirementState.UNVERIFIED
    except Exception:  # noqa: BLE001
        states["doctor.diagnostics"] = RequirementState.ERROR
        for requirement_id in DOCTOR_REQUIREMENTS.values():
            states[requirement_id] = RequirementState.UNVERIFIED

    # Repository identity was validated before any probes were allowed.
    try:
        safe, present = widget_probe(context.repo_root)
        widget_state = (
            RequirementState.ERROR
            if not safe
            else RequirementState.SATISFIED
            if present
            else RequirementState.MISSING
        )
    except Exception:  # noqa: BLE001
        widget_state = RequirementState.ERROR
    states["widget.build_artifact"] = widget_state

    check_map = {item.check_id: item for item in checks}
    facts_ready = (
        host_supported
        and states.get("platform.supported") == RequirementState.SATISFIED
        and inspection is not None
        and inspection.state == ConfigState.VALID
        and facts is not None
        and facts.state.value == "valid_ollama"
    )
    if facts_ready:
        endpoint = facts.ollama_base_url or "http://localhost:11434"
        client = OllamaHTTPClient()
        safe_endpoint, endpoint_error = validate_loopback_http_url(endpoint)
        doctor_service = check_map.get("ollama.service")
        if endpoint_error is not None:
            tags = OllamaResponse("invalid")
            states["ollama.models_available"] = RequirementState.ERROR
        elif doctor_service is None:
            tags = OllamaResponse("unknown")
            states["ollama.models_available"] = RequirementState.UNVERIFIED
        else:
            try:
                tags = (tags_probe or client.tags)(safe_endpoint)
                if not isinstance(tags, OllamaResponse):
                    raise TypeError
            except Exception:  # noqa: BLE001
                tags = OllamaResponse("unknown")
                states["ollama.models_available"] = RequirementState.ERROR
            else:
                doctor_service_state = _doctor_state(doctor_service, "ollama.service")
                if doctor_service_state == RequirementState.ERROR:
                    states["ollama.models_available"] = RequirementState.ERROR
                elif doctor_service_state != RequirementState.SATISFIED:
                    states["ollama.models_available"] = (
                        RequirementState.MISSING
                        if doctor_service_state == RequirementState.MISSING
                        else RequirementState.UNVERIFIED
                    )
                elif tags.state == "present":
                    states["ollama.models_available"] = RequirementState.SATISFIED
                elif tags.state in {"unavailable", "unknown"}:
                    states["ollama.models_available"] = RequirementState.UNVERIFIED
                else:
                    states["ollama.models_available"] = RequirementState.ERROR
        configured_models = {
            "ollama.chat_model": facts.chat_model,
            "ollama.embedding_model": facts.embedding_model,
        }
        installed_models = {canonical_model_name(name) for name in tags.models}
        for check_id, model in configured_models.items():
            requirement_id = DOCTOR_REQUIREMENTS[check_id]
            # Earlier Doctor evidence can establish an error (including
            # contradictory PASS + probe failure). Tags are a second source,
            # and must not downgrade that finding.
            if states.get(requirement_id) == RequirementState.ERROR:
                continue
            doctor_check = check_map.get(check_id)
            if doctor_check is None:
                states[requirement_id] = RequirementState.UNVERIFIED
                continue
            if tags.state != "present" or not model:
                states[requirement_id] = (
                    RequirementState.ERROR
                    if tags.state == "invalid"
                    else RequirementState.UNVERIFIED
                )
                continue
            expected = canonical_model_name(model)
            if doctor_check.model_name is None:
                states[requirement_id] = RequirementState.ERROR
                continue
            if canonical_model_name(doctor_check.model_name) != expected:
                states[requirement_id] = RequirementState.ERROR
                continue
            if doctor_check.status not in {Status.PASS, Status.FAIL}:
                states[requirement_id] = RequirementState.UNVERIFIED
                continue
            doctor_has_model = doctor_check.status == Status.PASS
            current_has_model = expected in installed_models
            if doctor_has_model != current_has_model:
                states[requirement_id] = RequirementState.ERROR
                continue
            states[requirement_id] = (
                RequirementState.SATISFIED
                if expected in installed_models
                else RequirementState.MISSING
            )
        if dimension_probe is None:
            dimension_probe = client.embedding_dimension
        dimension_evidence_safe = (
            endpoint_error is None
            and safe_endpoint is not None
            and states.get("ollama.models_available") == RequirementState.SATISFIED
            and states.get("ollama.embedding_model") == RequirementState.SATISFIED
            and states.get("ollama.installed") == RequirementState.SATISFIED
            and states.get("ollama.service") != RequirementState.ERROR
            and states.get("ollama.chat_model") != RequirementState.ERROR
            and all(
                value != RequirementState.ERROR
                for key, value in states.items()
                if key.startswith("configuration.")
            )
            and states.get("ollama.embedding_dimension") != RequirementState.ERROR
        )
        if (
            dimension_evidence_safe
            and tags.state == "present"
            and facts.embedding_model
            and canonical_model_name(facts.embedding_model) in installed_models
            and facts.embedding_dimension is not None
        ):
            try:
                actual = dimension_probe(safe_endpoint, facts.embedding_model)
                states["ollama.embedding_dimension"] = (
                    RequirementState.MISSING
                    if isinstance(actual, int)
                    and not isinstance(actual, bool)
                    and actual > 0
                    and actual != facts.embedding_dimension
                    else RequirementState.SATISFIED
                    if isinstance(actual, int)
                    and not isinstance(actual, bool)
                    and actual == facts.embedding_dimension
                    else RequirementState.UNVERIFIED
                )
            except Exception:  # noqa: BLE001
                states["ollama.embedding_dimension"] = RequirementState.ERROR
        else:
            if states.get("ollama.embedding_dimension") != RequirementState.ERROR:
                states["ollama.embedding_dimension"] = RequirementState.UNVERIFIED
    else:
        for requirement_id in (
            "ollama.models_available",
            "ollama.chat_model",
            "ollama.embedding_model",
            "ollama.embedding_dimension",
        ):
            if states.get(requirement_id) != RequirementState.ERROR:
                states[requirement_id] = RequirementState.UNVERIFIED

    return _make_report(
        states,
        context,
        checks,
        facts if isinstance(facts, ConfigurationFacts) else None,
    )
