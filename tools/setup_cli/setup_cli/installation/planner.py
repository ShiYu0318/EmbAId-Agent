"""Deterministic, read-only conversion of Doctor results into a typed plan."""

from __future__ import annotations

import json
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path, PurePosixPath, PureWindowsPath

from setup_cli.core.http import validate_loopback_http_url
from setup_cli.core.models import CheckResult, DoctorReport, Status
from setup_cli.core.versions import at_least, is_prerelease
from setup_cli.installation.models import (
    ActionCondition,
    ActionType,
    ConfirmationType,
    DependencyPolicy,
    InstallAction,
    InstallationPlan,
    SetupMode,
    topological_actions,
    validate_installation_capabilities,
)
from setup_cli.installation.requirements import read_repository_requirements
from setup_cli.platforms.linux import is_supported_linux_platform
from setup_cli.platforms.windows import is_supported_windows_platform

CHECK_IDS = (
    "platform.support",
    "tool.homebrew",
    "tool.node",
    "tool.pnpm",
    "tool.uv",
    "tool.python",
    "dependencies.frontend",
    "dependencies.api",
    "config.env",
    "config.required",
    "config.provider",
    "ollama.installed",
    "ollama.service",
    "ollama.chat_model",
    "ollama.embedding_model",
    "service.api",
    "service.frontend",
)
INSTALLATION_CHOICES = frozenset({"node", "pnpm", "uv", "api_python", "ollama"})
DEFAULT_CHAT_MODEL = "qwen3.5:4b"
DEFAULT_EMBEDDING_MODEL = "nomic-embed-text"
DEFAULT_EMBEDDING_DIMENSION = 768
DEFAULT_OLLAMA_BASE_URL = "http://localhost:11434"
_SAFE_MODEL_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/@+-]{0,255}$")


class ConfigurationState(StrEnum):
    UNKNOWN = "unknown"
    MISSING = "missing"
    INCOMPLETE = "incomplete"
    VALID_OLLAMA = "valid_ollama"
    VALID_OTHER = "valid_other"
    INVALID = "invalid"


@dataclass(frozen=True)
class ConfigurationFacts:
    """Non-secret facts supplied by a caller; never contains .env values/secrets."""

    state: ConfigurationState = ConfigurationState.UNKNOWN
    chat_model: str | None = field(default=None, repr=False)
    embedding_model: str | None = field(default=None, repr=False)
    jwt_secret_validated: bool | None = None
    jwt_secret_present: bool | None = None
    jwt_secret_empty: bool | None = None
    jwt_secret_from_environment: bool | None = None
    config_file_exists: bool | None = None
    embedding_dimension: int | None = None
    ollama_base_url: str | None = None
    chat_provider: str | None = None
    embedding_provider: str | None = None
    queue_enabled: bool | None = None
    queue_enabled_valid: bool | None = None
    queue_enabled_present: bool | None = None
    configuration_sources: tuple[str, ...] = field(default=("unknown",), repr=False)

    def __post_init__(self) -> None:
        if not isinstance(self.state, ConfigurationState):
            raise TypeError("state must be a ConfigurationState")
        if self.state not in {
            ConfigurationState.UNKNOWN,
            ConfigurationState.MISSING,
            ConfigurationState.INCOMPLETE,
            ConfigurationState.VALID_OLLAMA,
            ConfigurationState.VALID_OTHER,
            ConfigurationState.INVALID,
        }:
            raise ValueError("unsupported configuration state")
        if self.jwt_secret_validated is not None and not isinstance(
            self.jwt_secret_validated, bool
        ):
            raise TypeError("jwt_secret_validated must be a boolean or None")
        if self.jwt_secret_present is not None and not isinstance(
            self.jwt_secret_present, bool
        ):
            raise TypeError("jwt_secret_present must be a boolean or None")
        if self.jwt_secret_empty is not None and not isinstance(
            self.jwt_secret_empty, bool
        ):
            raise TypeError("jwt_secret_empty must be a boolean or None")
        if self.jwt_secret_from_environment is not None and not isinstance(
            self.jwt_secret_from_environment, bool
        ):
            raise TypeError("jwt_secret_from_environment must be a boolean or None")
        if self.config_file_exists is not None and not isinstance(
            self.config_file_exists, bool
        ):
            raise TypeError("config_file_exists must be a boolean or None")
        if self.queue_enabled is not None and not isinstance(self.queue_enabled, bool):
            raise TypeError("queue_enabled must be a boolean or None")
        if self.queue_enabled_valid is not None and not isinstance(
            self.queue_enabled_valid, bool
        ):
            raise TypeError("queue_enabled_valid must be a boolean or None")
        if self.queue_enabled_present is not None and not isinstance(
            self.queue_enabled_present, bool
        ):
            raise TypeError("queue_enabled_present must be a boolean or None")
        if self.queue_enabled is not None and self.queue_enabled_valid is False:
            raise ValueError("invalid Queue evidence cannot contain a parsed value")
        if self.queue_enabled_present is False and self.queue_enabled is not None:
            raise ValueError("absent Queue setting cannot contain a value")
        if (
            self.queue_enabled_present is True
            and self.queue_enabled_valid is True
            and self.queue_enabled is None
        ):
            raise ValueError("valid Queue setting evidence requires a parsed value")
        if self.queue_enabled_valid is False and self.queue_enabled_present is not True:
            raise ValueError(
                "invalid Queue setting evidence must be explicitly present"
            )
        sources = tuple(self.configuration_sources)
        allowed_sources = {
            "process_environment",
            "dotenv",
            "api_defaults",
            "missing",
            "unknown",
        }
        if not sources or any(source not in allowed_sources for source in sources):
            raise ValueError("configuration_sources contains an invalid source")
        if len(set(sources)) != len(sources):
            raise ValueError("configuration_sources must be unique")
        object.__setattr__(self, "configuration_sources", sources)
        if self.embedding_dimension is not None and (
            not isinstance(self.embedding_dimension, int)
            or isinstance(self.embedding_dimension, bool)
            or self.embedding_dimension <= 0
        ):
            raise ValueError("embedding_dimension must be a positive integer")
        for value in (self.chat_model, self.embedding_model):
            if value is not None and (not isinstance(value, str) or not value.strip()):
                raise ValueError("model selections must be non-empty strings or None")
            if value is not None and (
                len(value) > 256 or any(ord(ch) < 32 or ord(ch) == 127 for ch in value)
            ):
                raise ValueError("model selections must be safe display identifiers")
            if value is not None and not _SAFE_MODEL_NAME.fullmatch(value):
                raise ValueError("model selections must be safe identifiers")
            if value is not None and (
                PurePosixPath(value).is_absolute()
                or PureWindowsPath(value).is_absolute()
            ):
                raise ValueError("model selections must not be absolute local paths")
        if self.ollama_base_url is not None:
            _, error = validate_loopback_http_url(self.ollama_base_url)
            if error is not None:
                raise ValueError(
                    "ollama_base_url must be a credential-free loopback URL"
                )
        for provider in (self.chat_provider, self.embedding_provider):
            if provider is not None and (
                not isinstance(provider, str)
                or not provider.strip()
                or len(provider) > 64
                or any(ord(ch) < 32 or ord(ch) == 127 for ch in provider)
            ):
                raise ValueError("provider facts must be safe identifiers")


@dataclass(frozen=True)
class PlannerOptions:
    """Structured choices only; choices do not grant execution authorization."""

    mode: SetupMode = SetupMode.QUICK
    selected_installations: frozenset[str] = frozenset()
    install_homebrew: bool = False
    configure_missing_settings: bool = False
    prepare_temporary_ollama: bool = False
    configuration: ConfigurationFacts = ConfigurationFacts()
    widget_bundle_present: bool | None = None
    bootstrap_ready: bool | None = None
    embedding_change_confirmed: bool = False
    selected_chat_model: str | None = field(default=None, repr=False)
    selected_embedding_model: str | None = field(default=None, repr=False)
    configure_model_selection: bool = False
    replace_invalid_jwt: bool = False
    selected_embedding_dimension: int | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.mode, SetupMode):
            raise TypeError("mode must be a SetupMode")
        if not isinstance(self.selected_installations, (set, frozenset)):
            raise TypeError("selected_installations must be a set of identifiers")
        selections = frozenset(self.selected_installations)
        if any(not isinstance(item, str) for item in selections):
            raise TypeError("selected_installations must contain identifiers")
        if selections - INSTALLATION_CHOICES:
            raise ValueError("selected_installations contains an unknown tool")
        object.__setattr__(self, "selected_installations", selections)
        if not isinstance(self.configuration, ConfigurationFacts):
            raise TypeError("configuration must be ConfigurationFacts")
        for name in (
            "install_homebrew",
            "configure_missing_settings",
            "prepare_temporary_ollama",
            "embedding_change_confirmed",
            "configure_model_selection",
            "replace_invalid_jwt",
        ):
            if not isinstance(getattr(self, name), bool):
                raise TypeError(f"{name} must be a boolean")
        for name in ("widget_bundle_present", "bootstrap_ready"):
            value = getattr(self, name)
            if value is not None and not isinstance(value, bool):
                raise TypeError(f"{name} must be a boolean or None")
        for value in (self.selected_chat_model, self.selected_embedding_model):
            if value is not None and (not isinstance(value, str) or not value.strip()):
                raise ValueError(
                    "selected model names must be non-empty strings or None"
                )
            if value is not None and (
                PurePosixPath(value).is_absolute()
                or PureWindowsPath(value).is_absolute()
            ):
                raise ValueError(
                    "selected model names must not be absolute local paths"
                )
            if value is not None and (
                len(value) > 256 or any(ord(ch) < 32 or ord(ch) == 127 for ch in value)
            ):
                raise ValueError(
                    "selected model names must be safe display identifiers"
                )
        if self.selected_embedding_dimension is not None and (
            not isinstance(self.selected_embedding_dimension, int)
            or isinstance(self.selected_embedding_dimension, bool)
            or self.selected_embedding_dimension <= 0
        ):
            raise ValueError("selected_embedding_dimension must be positive or None")


@dataclass(frozen=True)
class PlanIssue:
    code: str
    message_key: str
    check_id: str | None = None
    blocking: bool = True

    def __post_init__(self) -> None:
        if not isinstance(self.code, str) or not self.code.strip():
            raise ValueError("issue code must be non-empty")
        if not isinstance(self.message_key, str) or not self.message_key.strip():
            raise ValueError("issue message_key must be non-empty")
        if self.check_id is not None and not isinstance(self.check_id, str):
            raise TypeError("issue check_id must be a string or None")
        if not isinstance(self.blocking, bool):
            raise TypeError("issue blocking must be a boolean")


@dataclass(frozen=True)
class PlanningResult:
    plan: InstallationPlan
    issues: tuple[PlanIssue, ...] = ()
    repo_root: Path | None = field(default=None, repr=False)

    def __post_init__(self) -> None:
        if not isinstance(self.plan, InstallationPlan):
            raise TypeError("plan must be an InstallationPlan")
        issues = tuple(self.issues)
        if any(not isinstance(issue, PlanIssue) for issue in issues):
            raise TypeError("issues must contain PlanIssue values")
        object.__setattr__(self, "issues", issues)
        if self.repo_root is not None:
            object.__setattr__(
                self,
                "repo_root",
                Path(os.path.abspath(os.fspath(self.repo_root))),
            )

    @property
    def blocking_issues(self) -> tuple[PlanIssue, ...]:
        return tuple(issue for issue in self.issues if issue.blocking)

    @property
    def is_executable(self) -> bool:
        """Structural readiness only; this is never execution authorization."""
        return bool(
            self.plan.platform_supported
            and self.plan.actions
            and not self.blocking_issues
        )


def _planning_result(
    plan: InstallationPlan, issues: list[PlanIssue], repo_root: Path
) -> PlanningResult:
    ordered_issues = tuple(
        sorted(
            issues,
            key=lambda issue: (issue.code, issue.check_id or "", issue.message_key),
        )
    )
    return PlanningResult(plan, ordered_issues, repo_root)


def _requirements(root: Path) -> tuple[str, str, str, str | None]:
    requirements = read_repository_requirements(root)
    return (
        requirements.node,
        requirements.pnpm,
        requirements.python,
        requirements.preferred_node,
    )


_topological = topological_actions


def _jwt_action(
    config: ConfigurationFacts,
    options: PlannerOptions,
    issues: list[PlanIssue],
) -> str:
    if config.jwt_secret_validated is True:
        return "preserve"
    if config.jwt_secret_from_environment is True:
        issues.append(
            PlanIssue(
                "jwt_environment_unverified",
                "planner.configuration.jwt_unverified",
                "config.required",
            )
        )
        return "preserve"
    if config.jwt_secret_present is False or config.jwt_secret_empty is True:
        return "generate"
    if config.jwt_secret_present is True and options.replace_invalid_jwt:
        return "replace"
    issues.append(
        PlanIssue(
            "jwt_secret_replacement_confirmation_required"
            if config.jwt_secret_present is True
            else "jwt_secret_state_unknown",
            "planner.configuration.jwt_unverified",
            "config.required",
        )
    )
    return "preserve"


def plan_installation(
    report: DoctorReport,
    repo_root: Path,
    options: PlannerOptions = PlannerOptions(),
) -> PlanningResult:
    """Build a stable plan without invoking commands or changing local state.

    Doctor messages are deliberately not parsed. Check IDs/status and explicit
    non-secret ``ConfigurationFacts`` are the only decision inputs.
    """
    repo_root = Path(os.path.abspath(os.fspath(repo_root)))
    platform = report.platform
    is_darwin = (
        platform.get("supported") is True
        and platform.get("operating_system") == "Darwin"
        and platform.get("architecture") in {"arm64", "aarch64"}
    )
    is_linux = is_supported_linux_platform(platform)
    is_windows = is_supported_windows_platform(platform)
    supported = is_darwin or is_linux or is_windows
    target = f"{platform.get('operating_system', 'unknown')}/{platform.get('architecture', 'unknown')}"
    issues: list[PlanIssue] = []
    checks: dict[str, CheckResult] = {}
    for check in report.checks:
        if not isinstance(check.check_id, str) or not isinstance(check.status, Status):
            issues.append(PlanIssue("invalid_checks", "planner.checks.invalid"))
        elif check.check_id not in CHECK_IDS or check.check_id in checks:
            issues.append(
                PlanIssue("invalid_checks", "planner.checks.invalid", check.check_id)
            )
        else:
            checks[check.check_id] = check
    missing = set(CHECK_IDS) - checks.keys()
    if missing:
        issues.extend(
            PlanIssue("missing_check", "planner.check.missing", item)
            for item in sorted(missing)
        )
    if (
        not supported
        or checks.get("platform.support", None) is None
        or checks["platform.support"].status != Status.PASS
    ):
        issues.append(
            PlanIssue(
                "unsupported_platform",
                "planner.platform.unsupported",
                "platform.support",
            )
        )
        return _planning_result(
            InstallationPlan(options.mode, target, False, ()), issues, repo_root
        )
    if issues:
        return _planning_result(
            InstallationPlan(options.mode, target, True, ()), issues, repo_root
        )

    try:
        node_req, pnpm_req, python_req, node_preferred = _requirements(repo_root)
    except (
        OSError,
        UnicodeError,
        ValueError,
        TypeError,
        AttributeError,
        json.JSONDecodeError,
    ):
        issues.append(
            PlanIssue("requirements_unavailable", "planner.requirements.unavailable")
        )
        return _planning_result(
            InstallationPlan(options.mode, target, True, ()), issues, repo_root
        )

    for check_id, required in (
        ("tool.node", node_req),
        ("tool.python", f">={python_req}"),
    ):
        check = checks[check_id]
        if check.status == Status.PASS and check.detected_version is None:
            issues.append(
                PlanIssue(
                    "version_evidence_missing",
                    "planner.requirements.version_conflict",
                    check_id,
                )
            )
        elif check.status == Status.PASS:
            compatible = at_least(check.detected_version, required.removeprefix(">="))
            if compatible is not True:
                issues.append(
                    PlanIssue(
                        "version_evidence_conflict",
                        "planner.requirements.version_conflict",
                        check_id,
                    )
                )
    pnpm_check = checks["tool.pnpm"]
    if pnpm_check.status == Status.PASS and pnpm_check.detected_version is None:
        issues.append(
            PlanIssue(
                "version_evidence_missing",
                "planner.requirements.version_conflict",
                "tool.pnpm",
            )
        )
    elif pnpm_check.status == Status.PASS:
        detected = re.search(
            r"\d+\.\d+\.\d+(?:[-+][A-Za-z0-9.-]+)?", pnpm_check.detected_version
        )
        if (
            detected is None
            or detected.group(0).split("+", 1)[0] != pnpm_req
            or is_prerelease(detected.group(0))
        ):
            issues.append(
                PlanIssue(
                    "version_evidence_conflict",
                    "planner.requirements.version_conflict",
                    "tool.pnpm",
                )
            )
    if any(issue.blocking for issue in issues):
        return _planning_result(
            InstallationPlan(options.mode, target, True, ()), issues, repo_root
        )

    actions: list[InstallAction] = []
    ids: dict[str, str] = {}

    def add(
        key: str,
        kind: ActionType,
        check_ids: tuple[str, ...],
        *,
        deps: tuple[str, ...] = (),
        required: bool = True,
        confirm: ConfirmationType = ConfirmationType.PLAN,
        privilege: bool = False,
        condition: ActionCondition = ActionCondition.ALWAYS,
        condition_checks: tuple[str, ...] = (),
        condition_action: str | None = None,
        condition_sources: tuple[str, ...] = (),
        dep_policy: DependencyPolicy = DependencyPolicy.REQUIRE_SUCCESS,
        params: Mapping[str, str] | None = None,
        model_name: str | None = None,
        service_endpoint: str | None = None,
        verification_ids: tuple[str, ...] = (),
    ) -> str:
        action_id = key
        if kind in {
            ActionType.INSTALL,
            ActionType.SYNC,
            ActionType.CONFIGURE,
            ActionType.BACKUP,
            ActionType.DOWNLOAD,
            ActionType.BUILD,
            ActionType.START_TEMPORARY_SERVICE,
        } and key not in {"bootstrap.verify", "platform.verify"}:
            deps = tuple(dict.fromkeys(("bootstrap.verify", "platform.verify", *deps)))
        ids[key] = action_id
        actions.append(
            InstallAction(
                action_id,
                kind,
                check_ids,
                deps,
                required,
                confirm,
                privilege,
                f"planner.action.{kind.value}",
                description_params=params or {},
                condition=condition,
                condition_check_ids=condition_checks,
                condition_action_id=condition_action,
                condition_source_action_ids=condition_sources,
                dependency_policy=dep_policy,
                model_name=model_name,
                service_endpoint=service_endpoint,
                verification_ids=verification_ids,
            )
        )
        return action_id

    # ERROR and contradictory provider selection fail closed before mutations.
    for check_id, check in checks.items():
        if check.status == Status.ERROR:
            optional = check_id in {"tool.homebrew", "service.api", "service.frontend"}
            if check_id == "tool.homebrew" and is_darwin and options.install_homebrew:
                optional = False
            issues.append(
                PlanIssue(
                    "diagnostic_error", "planner.check.error", check_id, not optional
                )
            )
    config = options.configuration
    service_check = checks["ollama.service"]
    if service_check.status == Status.FAIL and service_check.message_key in {
        "ollama.service.url_invalid",
        "ollama.service.url_not_loopback",
    }:
        issues.append(
            PlanIssue(
                "ollama_url_invalid", "planner.ollama.url_invalid", "ollama.service"
            )
        )
    if config.state == ConfigurationState.VALID_OTHER or any(
        value is not None and value != "ollama"
        for value in (config.chat_provider, config.embedding_provider)
    ):
        issues.append(
            PlanIssue(
                "provider_unsupported",
                "planner.provider.unsupported",
                "config.provider",
            )
        )
    if config.state == ConfigurationState.INVALID:
        issues.append(
            PlanIssue(
                "configuration_invalid",
                "planner.configuration.invalid",
                "config.required",
            )
        )
    if (
        config.queue_enabled_valid is False
        and config.state != ConfigurationState.INVALID
    ):
        issues.append(
            PlanIssue(
                "queue_configuration_invalid",
                "planner.configuration.invalid",
                "config.env",
            )
        )
    if config.state == ConfigurationState.UNKNOWN:
        issues.append(
            PlanIssue(
                "configuration_unknown",
                "planner.configuration.unverified",
                "config.required",
            )
        )

    if config.state == ConfigurationState.INCOMPLETE and any(
        model is not None and provider is None
        for model, provider in (
            (config.chat_model, config.chat_provider),
            (config.embedding_model, config.embedding_provider),
        )
    ):
        issues.append(
            PlanIssue(
                "provider_model_association_unknown",
                "planner.configuration.inconsistent",
                "config.provider",
            )
        )
    if config.state == ConfigurationState.VALID_OLLAMA and (
        checks["config.required"].status != Status.PASS
        or checks["config.provider"].status != Status.PASS
    ):
        issues.append(
            PlanIssue(
                "configuration_inconsistent",
                "planner.configuration.inconsistent",
                "config.required",
            )
        )
    if (
        config.state == ConfigurationState.MISSING
        and checks["config.required"].status == Status.PASS
        and not (
            config.configuration_sources == ("missing",)
            and checks["config.required"].configuration_sources == ("api_defaults",)
        )
    ):
        issues.append(
            PlanIssue(
                "configuration_inconsistent",
                "planner.configuration.inconsistent",
                "config.required",
            )
        )
    ollama_install_requested = checks["ollama.installed"].status == Status.FAIL and (
        options.mode == SetupMode.QUICK or "ollama" in options.selected_installations
    )
    if (
        is_darwin
        and ollama_install_requested
        and checks["tool.homebrew"].status != Status.PASS
    ):
        brew_missing = (
            checks["tool.homebrew"].status == Status.WARNING
            and checks["tool.homebrew"].message_key == "tool.optional_missing"
        )
        issues.append(
            PlanIssue(
                "ollama_homebrew_missing"
                if brew_missing
                else "ollama_homebrew_unverified",
                "planner.ollama.homebrew_missing"
                if brew_missing
                else "planner.ollama.homebrew_unverified",
                "tool.homebrew",
            )
        )
    if any(issue.blocking for issue in issues):
        return _planning_result(
            InstallationPlan(options.mode, target, True, ()), issues, repo_root
        )

    add("platform.verify", ActionType.VERIFY, ("platform.support",))
    add("bootstrap.verify", ActionType.VERIFY, (), required=True)
    if options.bootstrap_ready is not True:
        issues.append(PlanIssue("bootstrap_unverified", "planner.bootstrap.unverified"))
    if is_darwin and checks["tool.homebrew"].status == Status.PASS:
        add("homebrew.reuse", ActionType.REUSE, ("tool.homebrew",), required=False)

    # Optional Homebrew is only planned on macOS when explicitly selected.
    if (
        is_darwin
        and options.install_homebrew
        and checks["tool.homebrew"].status != Status.PASS
    ):
        issues.append(
            PlanIssue(
                "homebrew_install_route_unselected",
                "planner.homebrew.route_unselected",
                "tool.homebrew",
                False,
            )
        )
        add(
            "homebrew.install",
            ActionType.INSTALL,
            ("tool.homebrew",),
            required=False,
            confirm=ConfirmationType.INDIVIDUAL,
            privilege=True,
        )
    elif (
        not is_darwin
        or checks["tool.homebrew"].status
        in {
            Status.FAIL,
            Status.WARNING,
            Status.SKIPPED,
        }
    ):
        add(
            "homebrew.skip",
            ActionType.SKIP,
            ("tool.homebrew",),
            required=False,
            confirm=ConfirmationType.NONE,
        )

    tool_specs = (
        ("tool.node", "node", ActionType.INSTALL, node_req, node_preferred),
        ("tool.pnpm", "pnpm", ActionType.INSTALL, f"=={pnpm_req}", None),
        ("tool.uv", "uv", ActionType.INSTALL, "", None),
        ("tool.python", "api_python", ActionType.INSTALL, f">={python_req}", None),
    )
    for check_id, key, kind, required_version, preferred_version in tool_specs:
        status = checks[check_id].status
        tool_deps = ()
        tool_params = {"required_version": required_version} if required_version else {}
        if preferred_version:
            tool_params["preferred_version"] = preferred_version
        if key == "pnpm":
            node_dependency = (
                ids.get("node.reuse")
                or ids.get("node.install")
                or ids.get("node.verify")
            )
            tool_deps = (node_dependency,) if node_dependency else ()
            if status == Status.PASS and checks["tool.node"].status != Status.PASS:
                status = Status.SKIPPED
            if node_dependency is None:
                issues.append(
                    PlanIssue(
                        "pnpm_node_gate_missing",
                        "planner.pnpm.runtime_unverified",
                        check_id,
                    )
                )
                if (
                    status == Status.FAIL
                    and options.mode == SetupMode.CUSTOM
                    and key in options.selected_installations
                ):
                    continue
        if (is_linux or is_windows) and key == "api_python" and status != Status.PASS:
            uv_dependency = ids.get("uv.reuse") or ids.get("uv.install")
            if uv_dependency is not None:
                tool_deps = (uv_dependency,)
            elif (
                status == Status.FAIL
                and (
                    options.mode == SetupMode.QUICK
                    or key in options.selected_installations
                )
            ) or (
                status == Status.WARNING
                and checks[check_id].message_key == "tool.version_mismatch"
                and options.mode == SetupMode.CUSTOM
                and key in options.selected_installations
            ):
                issues.append(
                    PlanIssue(
                        "api_python_uv_gate_missing",
                        "planner.api_python.uv_required",
                        check_id,
                    )
                )
                continue
        if key == "pnpm" and status == Status.PASS and not tool_deps:
            add(
                "pnpm.verify",
                ActionType.VERIFY,
                (check_id,),
                params=tool_params,
            )
            issues.append(
                PlanIssue(
                    "pnpm_runtime_unverified", "planner.tool.unverified", check_id
                )
            )
        elif status == Status.PASS:
            add(
                f"{key}.reuse",
                ActionType.REUSE,
                (check_id,),
                deps=tool_deps,
                params=tool_params,
            )
        elif status == Status.FAIL:
            permitted = (
                options.mode == SetupMode.QUICK or key in options.selected_installations
            )
            if permitted:
                if (
                    options.mode == SetupMode.CUSTOM
                    and key not in options.selected_installations
                ):
                    issues.append(
                        PlanIssue(
                            "choice_required", "planner.choice.required", check_id
                        )
                    )
                    continue
                add(
                    f"{key}.install",
                    kind,
                    (check_id,),
                    deps=tool_deps,
                    params=tool_params,
                    confirm=(
                        ConfirmationType.INDIVIDUAL
                        if key in {"node", "uv", "api_python"}
                        else ConfirmationType.PLAN
                    ),
                )
            else:
                issues.append(
                    PlanIssue("choice_required", "planner.choice.required", check_id)
                )
        elif (
            status == Status.WARNING
            and checks[check_id].message_key == "tool.version_mismatch"
            and options.mode == SetupMode.CUSTOM
            and key in options.selected_installations
        ):
            add(
                f"{key}.install",
                kind,
                (check_id,),
                deps=tool_deps,
                params=tool_params,
                confirm=(
                    ConfirmationType.INDIVIDUAL
                    if key in {"node", "uv", "api_python"}
                    else ConfirmationType.PLAN
                ),
            )
        elif status in {Status.SKIPPED, Status.WARNING}:
            # Neither state proves that the tool is missing.
            add(
                f"{key}.verify",
                ActionType.VERIFY,
                (check_id,),
                deps=tool_deps,
                params=tool_params,
            )
            issues.append(
                PlanIssue("tool_unverified", "planner.tool.unverified", check_id)
            )

    # API sync and frontend sync use the repository's locked dependency state.
    node_action = ids.get("node.reuse") or ids.get("node.install")
    pnpm_action = (
        ids.get("pnpm.reuse") or ids.get("pnpm.install") or ids.get("pnpm.verify")
    )
    uv_action = ids.get("uv.reuse") or ids.get("uv.install")
    python_action = ids.get("api_python.reuse") or ids.get("api_python.install")
    frontend_status = checks["dependencies.frontend"].status
    frontend_params = {
        "node_requirement": node_req,
        "pnpm_version": pnpm_req,
        "preferred_node": node_preferred or "",
    }
    # A changed Node/pnpm runtime invalidates the Doctor probe's environment
    # evidence; resync the frozen workspace before relying on it.
    tool_actions = {action.action_id: action for action in actions}
    if (
        frontend_status == Status.PASS
        and node_action in tool_actions
        and pnpm_action in tool_actions
        and tool_actions[node_action].action_type == ActionType.REUSE
        and tool_actions[pnpm_action].action_type == ActionType.REUSE
    ):
        frontend = add(
            "frontend.reuse",
            ActionType.REUSE,
            ("dependencies.frontend",),
            deps=tuple(x for x in (node_action, pnpm_action) if x),
            params=frontend_params,
        )
    elif (
        frontend_status in {Status.PASS, Status.FAIL, Status.SKIPPED}
        and node_action
        and pnpm_action
    ):
        frontend = add(
            "frontend.sync",
            ActionType.SYNC,
            ("dependencies.frontend",),
            deps=(node_action, pnpm_action),
            params=frontend_params,
        )
    else:
        frontend = add(
            "frontend.verify",
            ActionType.VERIFY,
            ("dependencies.frontend",),
            deps=tuple(x for x in (node_action, pnpm_action) if x),
            params=frontend_params,
        )
        if frontend_status in {Status.FAIL, Status.SKIPPED, Status.ERROR}:
            issues.append(
                PlanIssue(
                    "frontend_unverified",
                    "planner.frontend.unverified",
                    "dependencies.frontend",
                )
            )

    api_status = checks["dependencies.api"].status
    # Replacing the API interpreter means the existing site-packages evidence
    # belongs to a different environment and must be re-established by uv sync.
    if (
        api_status == Status.PASS
        and uv_action in tool_actions
        and python_action in tool_actions
        and tool_actions[uv_action].action_type == ActionType.REUSE
        and tool_actions[python_action].action_type == ActionType.REUSE
    ):
        add(
            "api.reuse",
            ActionType.REUSE,
            ("dependencies.api",),
            deps=tuple(x for x in (uv_action, python_action) if x),
            params={"python_requirement": f">={python_req}"},
        )
    elif (
        api_status in {Status.PASS, Status.FAIL, Status.SKIPPED}
        and uv_action
        and python_action
    ):
        add(
            "api.sync",
            ActionType.SYNC,
            ("dependencies.api",),
            deps=(uv_action, python_action),
            params={"python_requirement": f">={python_req}"},
        )
    else:
        add(
            "api.verify",
            ActionType.VERIFY,
            ("dependencies.api",),
            deps=tuple(x for x in (uv_action, python_action) if x),
            params={"python_requirement": f">={python_req}"},
        )
        if api_status in {Status.FAIL, Status.SKIPPED, Status.ERROR}:
            issues.append(
                PlanIssue(
                    "api_unverified", "planner.api.unverified", "dependencies.api"
                )
            )

    # Widget artifacts are independent of whether workspace dependencies exist.
    build_tools = tuple(x for x in (node_action, pnpm_action) if x)
    can_build_widget = node_action is not None and pnpm_action is not None
    build_required = can_build_widget and (
        options.widget_bundle_present is not True
        or ids.get("node.install") is not None
        or ids.get("pnpm.install") is not None
        or frontend == "frontend.sync"
    )
    add(
        "widget.build" if build_required else "widget.verify",
        ActionType.BUILD if build_required else ActionType.VERIFY,
        (),
        deps=(frontend, *build_tools),
        required=True,
        verification_ids=("widget.bundle",),
        params=frontend_params,
    )
    if not can_build_widget:
        issues.append(
            PlanIssue(
                "widget_build_unavailable",
                "planner.widget.build_unavailable",
                "dependencies.frontend",
            )
        )

    # Runtime servers are not started by Installation Ready; report existing
    # availability as optional reuse/skip or leave an explicit optional verify.
    for service_id, label in (("service.api", "api"), ("service.frontend", "frontend")):
        status = checks[service_id].status
        if status == Status.PASS:
            add(
                f"service.{label}.reuse",
                ActionType.REUSE,
                (service_id,),
                required=False,
            )
        elif status in {Status.WARNING, Status.SKIPPED}:
            add(
                f"service.{label}.skip",
                ActionType.SKIP,
                (service_id,),
                required=False,
                confirm=ConfirmationType.NONE,
            )
        else:
            add(
                f"service.{label}.verify",
                ActionType.VERIFY,
                (service_id,),
                required=False,
            )
            if status == Status.ERROR:
                issues.append(
                    PlanIssue(
                        "optional_service_error",
                        "planner.optional_service.error",
                        service_id,
                        False,
                    )
                )

    selected_model_changed = config.state in {
        ConfigurationState.VALID_OLLAMA,
        ConfigurationState.INCOMPLETE,
    } and (
        (
            options.selected_chat_model is not None
            and options.selected_chat_model != config.chat_model
        )
        or (
            options.selected_embedding_model is not None
            and options.selected_embedding_model != config.embedding_model
        )
    )
    use_requested_models = (
        not selected_model_changed or options.configure_model_selection
    )
    chat = (
        (options.selected_chat_model if use_requested_models else None)
        or config.chat_model
        or (
            DEFAULT_CHAT_MODEL
            if config.state
            in {ConfigurationState.MISSING, ConfigurationState.INCOMPLETE}
            else None
        )
    )
    embed = (
        (options.selected_embedding_model if use_requested_models else None)
        or config.embedding_model
        or (
            DEFAULT_EMBEDDING_MODEL
            if config.state
            in {ConfigurationState.MISSING, ConfigurationState.INCOMPLETE}
            else None
        )
    )
    if selected_model_changed and not options.configure_model_selection:
        issues.append(
            PlanIssue(
                "model_selection_confirmation_required",
                "planner.models.change_confirmation",
            )
        )

    # Configuration is never inferred safe from Doctor's required-field PASS.
    config_actions: tuple[str, ...] = ()
    dimension_changed = (
        options.selected_embedding_dimension is not None
        and config.embedding_dimension is not None
        and options.selected_embedding_dimension != config.embedding_dimension
    )
    update_valid_ollama = config.state == ConfigurationState.VALID_OLLAMA and (
        (options.configure_model_selection and selected_model_changed)
        or (options.embedding_change_confirmed and dimension_changed)
    )
    queue_setting_missing = (
        config.state == ConfigurationState.VALID_OLLAMA
        and config.jwt_secret_validated is True
        and config.queue_enabled is None
        and config.queue_enabled_present is False
    )
    if update_valid_ollama:
        embedding_model_changed = (
            options.selected_embedding_model is not None
            and options.selected_embedding_model != config.embedding_model
        )
        if embedding_model_changed and options.selected_embedding_dimension is None:
            issues.append(
                PlanIssue(
                    "embedding_dimension_choice_required",
                    "planner.embedding.dimension_confirmation",
                    "ollama.embedding_model",
                )
            )
        if embedding_model_changed:
            issues.append(
                PlanIssue(
                    "embedding_model_index_compatibility_unknown",
                    "planner.embedding.index_compatibility_unknown",
                    "ollama.embedding_model",
                    False,
                )
            )
        target_dimension = options.selected_embedding_dimension
        if target_dimension is None:
            target_dimension = config.embedding_dimension
        model_params = {
            "chat_provider": "ollama",
            "chat_model": chat or "",
            "embedding_provider": "ollama",
            "embedding_model": embed or "",
            "ollama_base_url": config.ollama_base_url or "",
            "jwt_action": "preserve",
            "embedding_dimension": str(target_dimension or ""),
        }
        if config.queue_enabled_present is True or (
            queue_setting_missing
            and (options.mode == SetupMode.QUICK or options.configure_missing_settings)
        ):
            model_params["queue_enabled"] = "true" if config.queue_enabled else "false"
        model_backup = add(
            "config.models.backup",
            ActionType.BACKUP,
            ("config.env",),
            confirm=ConfirmationType.INDIVIDUAL,
        )
        model_config = add(
            "config.models.configure",
            ActionType.CONFIGURE,
            ("config.required", "config.provider"),
            deps=(model_backup,),
            confirm=ConfirmationType.INDIVIDUAL,
            params=model_params,
        )
        model_config_verify = add(
            "config.models.verify",
            ActionType.VERIFY,
            ("config.env", "config.required", "config.provider"),
            deps=(model_config,),
        )
        config_actions = (model_config_verify,)
    elif queue_setting_missing:
        queue_repair_params = {
            "chat_provider": config.chat_provider or "ollama",
            "chat_model": config.chat_model or "",
            "embedding_provider": config.embedding_provider or "ollama",
            "embedding_model": config.embedding_model or "",
            "embedding_dimension": str(config.embedding_dimension or ""),
            "ollama_base_url": config.ollama_base_url or DEFAULT_OLLAMA_BASE_URL,
            "jwt_action": "preserve",
            "queue_enabled": ("true" if config.queue_enabled is True else "false"),
        }
        if options.mode == SetupMode.CUSTOM and not options.configure_missing_settings:
            config_verification = add(
                "config.verify",
                ActionType.VERIFY,
                ("config.env", "config.required", "config.provider"),
            )
            config_actions = (config_verification,)
            issues.append(
                PlanIssue(
                    "configuration_choice_required",
                    "planner.configuration.choice_required",
                    "config.required",
                )
            )
        else:
            queue_backup = add(
                "config.configure.backup",
                ActionType.BACKUP,
                ("config.env",),
                confirm=ConfirmationType.INDIVIDUAL,
            )
            queue_configure = add(
                "config.configure",
                ActionType.CONFIGURE,
                ("config.env", "config.required", "config.provider"),
                deps=(queue_backup,),
                confirm=ConfirmationType.INDIVIDUAL,
                params=queue_repair_params,
            )
            config_actions = (
                add(
                    "config.configure.verify",
                    ActionType.VERIFY,
                    ("config.env", "config.required", "config.provider"),
                    deps=(queue_configure,),
                ),
            )
    elif (
        config.state == ConfigurationState.VALID_OLLAMA
        and config.jwt_secret_validated is True
    ):
        reuse_params = {
            "chat_provider": config.chat_provider or "ollama",
            "chat_model": config.chat_model or "",
            "embedding_provider": config.embedding_provider or "ollama",
            "embedding_model": config.embedding_model or "",
            "embedding_dimension": str(config.embedding_dimension or ""),
            "ollama_base_url": config.ollama_base_url or DEFAULT_OLLAMA_BASE_URL,
            "jwt_action": "preserve",
        }
        if config.queue_enabled_present is True:
            reuse_params["queue_enabled"] = "true" if config.queue_enabled else "false"
        config_actions = (
            add(
                "config.reuse",
                ActionType.REUSE,
                ("config.env", "config.required", "config.provider"),
                params=reuse_params,
            ),
        )
    elif config.state in {ConfigurationState.MISSING, ConfigurationState.INCOMPLETE}:
        config_params = {
            "chat_provider": "ollama",
            "chat_model": chat or DEFAULT_CHAT_MODEL,
            "embedding_provider": "ollama",
            "embedding_model": embed or DEFAULT_EMBEDDING_MODEL,
            "ollama_base_url": config.ollama_base_url or DEFAULT_OLLAMA_BASE_URL,
            "jwt_action": _jwt_action(config, options, issues),
            # Preserve an explicit opt-in for deployments which require a
            # Queue Worker. Only a missing value receives the local default.
            "queue_enabled": "true" if config.queue_enabled is True else "false",
        }
        selected_dimension = options.selected_embedding_dimension
        dimension_choice_missing = (
            config.embedding_dimension is None
            and embed != DEFAULT_EMBEDDING_MODEL
            and selected_dimension is None
        )
        embedding_model_changed = (
            options.selected_embedding_model is not None
            and config.embedding_model is not None
            and options.selected_embedding_model != config.embedding_model
        )
        if embedding_model_changed:
            issues.append(
                PlanIssue(
                    "embedding_model_index_compatibility_unknown",
                    "planner.embedding.index_compatibility_unknown",
                    "ollama.embedding_model",
                    False,
                )
            )
        elif (
            config.embedding_model is not None
            and config.embedding_dimension is None
            and selected_dimension is not None
        ):
            issues.append(
                PlanIssue(
                    "embedding_index_compatibility_unknown",
                    "planner.embedding.index_compatibility_unknown",
                    "ollama.embedding_model",
                    False,
                )
            )
        if dimension_choice_missing or (
            embedding_model_changed and selected_dimension is None
        ):
            issues.append(
                PlanIssue(
                    "embedding_dimension_choice_required",
                    "planner.embedding.dimension_confirmation",
                    "ollama.embedding_model",
                )
            )
        if (
            config.embedding_dimension is not None
            and selected_dimension is not None
            and config.embedding_dimension != selected_dimension
            and not options.embedding_change_confirmed
        ):
            issues.append(
                PlanIssue(
                    "embedding_dimension_conflict",
                    "planner.embedding.dimension_confirmation",
                    "ollama.embedding_model",
                )
            )
        if (
            config.embedding_dimension is not None
            and config.embedding_model is None
            and selected_dimension is None
        ):
            issues.append(
                PlanIssue(
                    "embedding_dimension_unknown",
                    "planner.embedding.dimension_confirmation",
                    "ollama.embedding_model",
                )
            )
        if selected_dimension is not None and (
            config.embedding_dimension is None
            or config.embedding_dimension == selected_dimension
            or options.embedding_change_confirmed
        ):
            config_params["embedding_dimension"] = str(selected_dimension)
        elif config.embedding_dimension is not None and not embedding_model_changed:
            config_params["embedding_dimension"] = str(config.embedding_dimension)
        elif config.embedding_dimension is None and embed == DEFAULT_EMBEDDING_MODEL:
            config_params["embedding_dimension"] = str(DEFAULT_EMBEDDING_DIMENSION)
        if options.mode == SetupMode.CUSTOM and not options.configure_missing_settings:
            config_verification = add(
                "config.verify",
                ActionType.VERIFY,
                ("config.env", "config.required", "config.provider"),
            )
            config_actions = (config_verification,)
            issues.append(
                PlanIssue(
                    "configuration_choice_required",
                    "planner.configuration.choice_required",
                    "config.required",
                )
            )
        elif dimension_choice_missing:
            # Keep a blocked plan inspectable without emitting a malformed
            # CONFIGURE action that lacks the required dimension target.
            config_verification = add(
                "config.verify",
                ActionType.VERIFY,
                ("config.env", "config.required", "config.provider"),
            )
            config_actions = (config_verification,)
        else:
            backup_action = None
            if config.config_file_exists is True:
                backup_action = add(
                    "config.configure.backup",
                    ActionType.BACKUP,
                    ("config.env",),
                    confirm=ConfirmationType.INDIVIDUAL,
                )
            configured = add(
                "config.configure",
                ActionType.CONFIGURE,
                ("config.env", "config.required", "config.provider"),
                deps=(backup_action,) if backup_action else (),
                confirm=ConfirmationType.INDIVIDUAL,
                params=config_params,
            )
            configured_verify = add(
                "config.configure.verify",
                ActionType.VERIFY,
                ("config.env", "config.required", "config.provider"),
                deps=(configured,),
            )
            config_actions = (configured_verify,)
    else:
        add(
            "config.verify",
            ActionType.VERIFY,
            ("config.env", "config.required", "config.provider"),
        )
        issues.append(
            PlanIssue(
                "configuration_unverified",
                "planner.configuration.unverified",
                "config.required",
            )
        )
    if (
        config.state == ConfigurationState.VALID_OLLAMA
        and config.jwt_secret_validated is not True
    ):
        issues.append(
            PlanIssue(
                "jwt_secret_unverified",
                "planner.configuration.jwt_unverified",
                "config.required",
            )
        )

    # Model selection prefers structured existing choices; defaults only apply
    # to an explicitly absent configuration, never an unknown/other provider.
    cleanup_service = None
    service = None
    endpoint = config.ollama_base_url or (
        DEFAULT_OLLAMA_BASE_URL
        if config.state in {ConfigurationState.MISSING, ConfigurationState.INCOMPLETE}
        else None
    )
    model_ops: list[str] = []
    if not chat or not embed:
        issues.append(PlanIssue("model_selection_unknown", "planner.models.unknown"))
        add("ollama.verify", ActionType.VERIFY, ("ollama.installed",))
        service = add(
            "ollama.service.verify",
            ActionType.VERIFY,
            ("ollama.service",),
            deps=config_actions,
            service_endpoint=endpoint,
        )
        add("model.chat.verify", ActionType.VERIFY, ("ollama.chat_model",))
        add("model.embedding.verify", ActionType.VERIFY, ("ollama.embedding_model",))
    else:
        ollama_installed = checks["ollama.installed"].status
        if ollama_installed == Status.PASS:
            ollama_cli = add("ollama.reuse", ActionType.REUSE, ("ollama.installed",))
        elif ollama_installed == Status.FAIL:
            if (
                "ollama" in options.selected_installations
                or options.mode == SetupMode.QUICK
            ):
                ollama_cli = add(
                    "ollama.install",
                    ActionType.INSTALL,
                    ("ollama.installed",),
                    confirm=ConfirmationType.INDIVIDUAL,
                )
            else:
                ollama_cli = add(
                    "ollama.verify", ActionType.VERIFY, ("ollama.installed",)
                )
                issues.append(
                    PlanIssue(
                        "ollama_choice_required",
                        "planner.choice.required",
                        "ollama.installed",
                    )
                )
        else:
            ollama_cli = add("ollama.verify", ActionType.VERIFY, ("ollama.installed",))
            issues.append(
                PlanIssue(
                    "ollama_unverified", "planner.ollama.unverified", "ollama.installed"
                )
            )

        service_status = checks["ollama.service"].status
        service_start = None
        if endpoint is None:
            service = add(
                "ollama.service.verify",
                ActionType.VERIFY,
                ("ollama.service",),
                deps=(ollama_cli, *config_actions),
            )
            issues.append(
                PlanIssue(
                    "ollama_endpoint_unknown",
                    "planner.ollama.endpoint_unknown",
                    "ollama.service",
                )
            )
        elif (
            service_status != Status.PASS
            and options.prepare_temporary_ollama
            and service_status
            in {
                Status.WARNING,
                Status.SKIPPED,
                Status.FAIL,
            }
        ):
            service_start = add(
                "ollama.service.start_temp",
                ActionType.START_TEMPORARY_SERVICE,
                ("ollama.service",),
                deps=(ollama_cli, *config_actions),
                confirm=ConfirmationType.INDIVIDUAL,
                service_endpoint=endpoint,
            )
            service = add(
                "ollama.service.verify",
                ActionType.VERIFY,
                ("ollama.service",),
                deps=(service_start, *config_actions),
                service_endpoint=endpoint,
            )
        else:
            service = add(
                "ollama.service.verify",
                ActionType.VERIFY,
                ("ollama.service",),
                deps=(ollama_cli, *config_actions),
                service_endpoint=endpoint,
            )
            if service_status != Status.PASS:
                issues.append(
                    PlanIssue(
                        "ollama_service_unverified",
                        "planner.ollama.service_unverified",
                        "ollama.service",
                    )
                )

        for check_id, label, model in (
            ("ollama.chat_model", "chat", chat),
            ("ollama.embedding_model", "embedding", embed),
        ):
            status = checks[check_id].status
            model_identity_matches = checks[check_id].model_name == model
            verify_model = add(
                f"model.{label}.verify",
                ActionType.VERIFY,
                (check_id,),
                deps=(service, *config_actions),
                required=False,
                model_name=model,
                service_endpoint=endpoint,
            )
            if (
                status != Status.PASS
                or not model_identity_matches
                or selected_model_changed
            ):
                issues.append(
                    PlanIssue(
                        "model_requires_recheck",
                        "planner.model.recheck",
                        check_id,
                        False,
                    )
                )
            model_action = add(
                f"model.{label}.download",
                ActionType.DOWNLOAD,
                (check_id,),
                deps=(service, *config_actions, verify_model),
                confirm=ConfirmationType.INDIVIDUAL,
                condition=ActionCondition.IF_CHECKS_FAIL,
                condition_checks=(check_id,),
                condition_sources=(verify_model,),
                model_name=model,
                service_endpoint=endpoint,
            )
            model_ops.append(
                add(
                    f"model.{label}.final_verify",
                    ActionType.VERIFY,
                    (check_id,),
                    deps=(service, *config_actions, model_action),
                    model_name=model,
                    service_endpoint=endpoint,
                )
            )
        if service_start is not None:
            cleanup_service = service_start

    incomplete_embedding_model_changed = (
        config.state == ConfigurationState.INCOMPLETE
        and options.configure_model_selection
        and options.selected_embedding_model is not None
        and config.embedding_model is not None
        and options.selected_embedding_model != config.embedding_model
    )
    if options.selected_embedding_dimension is not None:
        if config.state not in {
            ConfigurationState.VALID_OLLAMA,
            ConfigurationState.MISSING,
            ConfigurationState.INCOMPLETE,
        }:
            issues.append(
                PlanIssue(
                    "embedding_configuration_unknown",
                    "planner.configuration.unverified",
                    "ollama.embedding_model",
                )
            )
        elif config.state in {
            ConfigurationState.MISSING,
            ConfigurationState.INCOMPLETE,
        }:
            embedding_model_changed = incomplete_embedding_model_changed
            if (
                not embedding_model_changed
                and config.embedding_dimension is not None
                and config.embedding_dimension != options.selected_embedding_dimension
                and not options.embedding_change_confirmed
            ):
                issues.append(
                    PlanIssue(
                        "embedding_change_confirmation_required",
                        "planner.embedding.dimension_confirmation",
                        "ollama.embedding_model",
                    )
                )
            elif (
                not embedding_model_changed
                and config.embedding_dimension is not None
                and config.embedding_dimension != options.selected_embedding_dimension
            ):
                issues.append(
                    PlanIssue(
                        "embedding_index_compatibility_unknown",
                        "planner.embedding.index_compatibility_unknown",
                        "ollama.embedding_model",
                        False,
                    )
                )
        elif config.embedding_dimension is None:
            issues.append(
                PlanIssue(
                    "embedding_dimension_unknown",
                    "planner.embedding.dimension_confirmation",
                    "ollama.embedding_model",
                )
            )
        elif (
            config.embedding_dimension != options.selected_embedding_dimension
            and not options.embedding_change_confirmed
        ):
            issues.append(
                PlanIssue(
                    "embedding_change_confirmation_required",
                    "planner.embedding.dimension_confirmation",
                    "ollama.embedding_model",
                )
            )
    dimension_deps = list(config_actions)
    if service is not None:
        dimension_deps.append(service)
    if len(model_ops) > 1:
        dimension_deps.append(model_ops[1])
    dimension_action = add(
        "embedding.dimension.verify",
        ActionType.VERIFY,
        (),
        deps=tuple(dict.fromkeys(dimension_deps)),
        model_name=embed,
        service_endpoint=endpoint,
        params=(
            {
                "embedding_dimension": str(
                    options.selected_embedding_dimension
                    if options.selected_embedding_dimension is not None
                    else DEFAULT_EMBEDDING_DIMENSION
                    if embed == DEFAULT_EMBEDDING_MODEL
                    and config.embedding_dimension is None
                    else config.embedding_dimension
                    if embed == config.embedding_model
                    else ""
                )
            }
        ),
        verification_ids=("embedding.dimension",),
    )

    if cleanup_service is not None:
        # Cleanup is deliberately after all service-dependent model and dimension checks.
        add(
            "ollama.service.stop_temp",
            ActionType.STOP_TEMPORARY_SERVICE,
            (),
            deps=(cleanup_service, *model_ops, dimension_action),
            required=True,
            confirm=ConfirmationType.NONE,
            condition=ActionCondition.IF_ACTION_STARTED,
            condition_action=cleanup_service,
            dep_policy=DependencyPolicy.REQUIRE_COMPLETION,
            service_endpoint=endpoint,
        )

    # Required final evidence is a planned verification, not a ready claim.
    verify_deps = tuple(action.action_id for action in actions if action.required)
    add(
        "installation.verify",
        ActionType.VERIFY,
        tuple(
            check_id
            for check_id in CHECK_IDS
            if check_id not in {"tool.homebrew", "service.api", "service.frontend"}
        ),
        deps=verify_deps,
        required=True,
        params={
            "chat_provider": "ollama",
            "chat_model": chat or "",
            "embedding_provider": "ollama",
            "embedding_model": embed or "",
            "embedding_dimension": str(
                options.selected_embedding_dimension
                if options.selected_embedding_dimension is not None
                else DEFAULT_EMBEDDING_DIMENSION
                if embed == DEFAULT_EMBEDDING_MODEL
                and config.embedding_dimension is None
                else config.embedding_dimension
                if embed == config.embedding_model
                else ""
            ),
            "ollama_base_url": endpoint or "",
        },
        verification_ids=("widget.bundle", "embedding.dimension"),
    )

    try:
        ordered = _topological(actions)
        plan = InstallationPlan(options.mode, target, True, ordered)
    except ValueError:
        issues.append(PlanIssue("invalid_plan_graph", "planner.graph.invalid"))
        plan = InstallationPlan(options.mode, target, True, ())
    if not any(issue.blocking for issue in issues):
        for code in validate_installation_capabilities(
            plan,
            tuple(
                check_id
                for check_id in CHECK_IDS
                if check_id not in {"tool.homebrew", "service.api", "service.frontend"}
            ),
        ):
            issues.append(PlanIssue(code, f"planner.{code}"))
    return _planning_result(plan, issues, repo_root)
