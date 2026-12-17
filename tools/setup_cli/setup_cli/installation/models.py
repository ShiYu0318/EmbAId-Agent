"""Small immutable data models shared by future setup workflow components."""

from __future__ import annotations

import math
import re
import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from enum import IntEnum, StrEnum
from pathlib import Path, PurePosixPath, PureWindowsPath
from types import MappingProxyType

from setup_cli.core.http import validate_loopback_http_url
from setup_cli.core.models import ProbeFailureReason, Status


class SetupMode(StrEnum):
    QUICK = "quick"
    CUSTOM = "custom"


class ActionType(StrEnum):
    """Planned operation kind; ``SKIP`` means the plan intentionally omits work."""

    REUSE = "reuse"
    INSTALL = "install"
    SYNC = "sync"
    CONFIGURE = "configure"
    BACKUP = "backup"
    DOWNLOAD = "download"
    BUILD = "build"
    VERIFY = "verify"
    SKIP = "skip"
    START_TEMPORARY_SERVICE = "start_temporary_service"
    STOP_TEMPORARY_SERVICE = "stop_temporary_service"


_CHECK_EVIDENCE_ACTION_TYPES = frozenset(
    {
        ActionType.REUSE,
        ActionType.INSTALL,
        ActionType.SYNC,
        ActionType.CONFIGURE,
        ActionType.VERIFY,
    }
)


class ActionStatus(StrEnum):
    """Observed operation outcome; ``SKIPPED`` means no operation was run."""

    PENDING = "pending"
    RUNNING = "running"
    SUCCESS = "success"
    FAILED = "failed"
    SKIPPED = "skipped"
    CANCELLED = "cancelled"
    BLOCKED = "blocked"


class PostInstallTool(StrEnum):
    NODE = "node"
    OLLAMA = "ollama"


class PostInstallStage(StrEnum):
    PROBE = "post_install_probe"
    NODE_PREFERENCE = "node_preference"


class CommandFailureTool(StrEnum):
    PNPM = "pnpm"


class CommandFailureStage(StrEnum):
    NPM_INSTALL = "npm_install"


class CommandFailureReason(StrEnum):
    NONZERO_EXIT = "nonzero_exit"
    TIMEOUT = "timeout"
    PROCESS_START_FAILURE = "process_start_failure"
    CANCELLED = "cancelled"
    OUTPUT_INCOMPLETE = "output_incomplete"
    CLEANUP_FAILURE = "cleanup_failure"
    RUNNER_ERROR = "runner_error"


class NpmErrorCode(StrEnum):
    """npm error codes safe to display without including command output."""

    EACCES = "EACCES"
    EBADENGINE = "EBADENGINE"
    ECONNABORTED = "ECONNABORTED"
    ECONNREFUSED = "ECONNREFUSED"
    ECONNRESET = "ECONNRESET"
    EAI_AGAIN = "EAI_AGAIN"
    EAI_FAIL = "EAI_FAIL"
    EEXIST = "EEXIST"
    EINVALIDCONFIG = "EINVALIDCONFIG"
    EINVALIDPACKAGENAME = "EINVALIDPACKAGENAME"
    EINVALIDTAGNAME = "EINVALIDTAGNAME"
    ENOENT = "ENOENT"
    ENOSPC = "ENOSPC"
    ENOTFOUND = "ENOTFOUND"
    EPIPE = "EPIPE"
    ERESOLVE = "ERESOLVE"
    EROFS = "EROFS"
    ETIMEDOUT = "ETIMEDOUT"
    E401 = "E401"
    E403 = "E403"
    E404 = "E404"
    E500 = "E500"
    E502 = "E502"
    E503 = "E503"
    E504 = "E504"
    CERT_HAS_EXPIRED = "CERT_HAS_EXPIRED"
    SELF_SIGNED_CERT_IN_CHAIN = "SELF_SIGNED_CERT_IN_CHAIN"
    UNABLE_TO_VERIFY_LEAF_SIGNATURE = "UNABLE_TO_VERIFY_LEAF_SIGNATURE"
    ERR_INVALID_URL = "ERR_INVALID_URL"
    ERR_SOCKET_TIMEOUT = "ERR_SOCKET_TIMEOUT"


@dataclass(frozen=True)
class CommandFailureDiagnostic:
    """Validated, bounded command failure metadata; never contains raw output."""

    action_id: str
    tool: CommandFailureTool
    stage: CommandFailureStage
    reason: CommandFailureReason
    returncode: int | None
    stdout_complete: bool
    stderr_complete: bool
    stdout_truncated: bool
    stderr_truncated: bool
    npm_error_code: NpmErrorCode | None = None
    npm_config_cleanup_failed: bool = False

    def __post_init__(self) -> None:
        if type(self.action_id) is not str or self.action_id != "pnpm.install":
            raise ValueError("unsupported command diagnostic action")
        if type(self.tool) is not CommandFailureTool:
            raise TypeError("tool must be a CommandFailureTool")
        if self.tool != CommandFailureTool.PNPM:
            raise ValueError("unsupported command diagnostic tool")
        if type(self.stage) is not CommandFailureStage:
            raise TypeError("stage must be a CommandFailureStage")
        if self.stage != CommandFailureStage.NPM_INSTALL:
            raise ValueError("unsupported command diagnostic stage")
        if type(self.reason) is not CommandFailureReason:
            raise TypeError("reason must be a CommandFailureReason")
        if self.returncode is not None and (
            type(self.returncode) is not int or not -255 <= self.returncode <= 255
        ):
            raise ValueError("returncode is outside the supported range")
        for name in (
            "stdout_complete",
            "stderr_complete",
            "stdout_truncated",
            "stderr_truncated",
            "npm_config_cleanup_failed",
        ):
            if type(getattr(self, name)) is not bool:
                raise TypeError(f"{name} must be a boolean")
        if self.reason == CommandFailureReason.NONZERO_EXIT and (
            self.returncode is None or self.returncode == 0
        ):
            raise ValueError("nonzero exit requires a nonzero return code")
        if self.reason == CommandFailureReason.OUTPUT_INCOMPLETE and (
            self.stdout_complete and self.stderr_complete
        ):
            raise ValueError("incomplete output requires an incomplete stream")
        if self.npm_error_code is not None and (
            type(self.npm_error_code) is not NpmErrorCode
            or self.reason != CommandFailureReason.NONZERO_EXIT
            or not self.stdout_complete
            or not self.stderr_complete
            or self.stdout_truncated
            or self.stderr_truncated
        ):
            raise ValueError("npm error code requires complete nonzero output")


class ExecutableDiscovery(StrEnum):
    FOUND = "found"
    MISSING = "missing"
    INVALID = "invalid"


class ExecutablePathClass(StrEnum):
    HOMEBREW_OPT = "homebrew_opt"
    HOMEBREW_CELLAR = "homebrew_cellar"
    PATH = "path"
    OTHER = "other"
    UNAVAILABLE = "unavailable"


_POST_INSTALL_MESSAGE_KEYS = {
    PostInstallTool.NODE: frozenset(
        {
            "tool.execution_error",
            "tool.missing",
            "tool.version_unparsed",
            "tool.version_mismatch",
            "tool.available",
        }
    ),
    PostInstallTool.OLLAMA: frozenset(
        {
            "ollama.installation.error",
            "ollama.installation.missing",
            "ollama.installation.version_unknown",
            "ollama.installation.available",
        }
    ),
}


class InstallationStatus(StrEnum):
    SUCCESS = "success"
    INCOMPLETE = "incomplete"
    FAILED = "failed"
    CANCELLED = "cancelled"


class ConfirmationType(StrEnum):
    NONE = "none"
    PLAN = "plan"
    INDIVIDUAL = "individual"


class ActionCondition(StrEnum):
    """Typed execution guards; these are planning hints, not authorization."""

    ALWAYS = "always"
    IF_CHECKS_FAIL = "if_checks_fail"
    IF_ACTION_STARTED = "if_action_started"


class DependencyPolicy(StrEnum):
    REQUIRE_SUCCESS = "require_success"
    REQUIRE_COMPLETION = "require_completion"


class ConditionOutcome(StrEnum):
    """Fresh probe outcome used by conditional actions; distinct from execution status."""

    PRESENT = "present"
    MISSING = "missing"
    UNKNOWN = "unknown"
    ERROR = "error"


@dataclass(frozen=True)
class ConditionEvidence:
    check_id: str
    outcome: ConditionOutcome
    model_name: str | None = field(default=None, repr=False)
    service_endpoint: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.check_id, str):
            raise TypeError("check_id must be a string")
        _nonempty(self.check_id, "check_id")
        if not isinstance(self.outcome, ConditionOutcome):
            raise TypeError("outcome must be a ConditionOutcome")
        if self.model_name is not None and (
            not isinstance(self.model_name, str) or not self.model_name.strip()
        ):
            raise ValueError("model_name must be a non-empty string or None")
        if self.model_name is not None and (
            PurePosixPath(self.model_name).is_absolute()
            or PureWindowsPath(self.model_name).is_absolute()
            or len(self.model_name) > 256
            or any(ord(ch) < 32 or ord(ch) == 127 for ch in self.model_name)
        ):
            raise ValueError("model_name must be a safe model identifier")
        if self.service_endpoint is not None:
            safe, error = validate_loopback_http_url(self.service_endpoint)
            if error is not None or safe is None:
                raise ValueError("service_endpoint must be a loopback HTTP(S) URL")


@dataclass(frozen=True)
class OwnedResource:
    """Opaque, per-run handle registered immediately after resource acquisition."""

    action_id: str
    handle: object = field(repr=False, compare=False)

    def __post_init__(self) -> None:
        _nonempty(self.action_id, "action_id")
        if self.handle is None:
            raise ValueError("owned resource handle must not be None")


@dataclass(frozen=True)
class ExecutionContextUpdate:
    """Verified executable handoff emitted only by the action that prepared it."""

    action_id: str
    tool: str
    executable: Path = field(repr=False)
    api_venv_path: Path | None = field(default=None, repr=False)

    def __post_init__(self) -> None:
        allowed = {
            "node.reuse": "node",
            "node.verify": "node",
            "node.install": "node",
            "pnpm.reuse": "pnpm",
            "pnpm.verify": "pnpm",
            "pnpm.install": "pnpm",
            "uv.reuse": "uv",
            "uv.verify": "uv",
            "uv.install": "uv",
            "api_python.reuse": "api_python",
            "api_python.verify": "api_python",
            "api_python.install": "api_python",
            "api.sync": "api_python",
            "ollama.reuse": "ollama",
            "ollama.verify": "ollama",
            "ollama.install": "ollama",
        }
        if allowed.get(self.action_id) != self.tool:
            raise ValueError("context update does not match its producing action")
        if not isinstance(self.executable, Path) or not self.executable.is_absolute():
            raise ValueError("context executable must be an absolute Path")
        if self.action_id in {"api.sync", "api_python.reuse", "api_python.verify"}:
            if self.api_venv_path is not None and not self.api_venv_path.is_absolute():
                raise ValueError("API venv path must be absolute")
            if self.action_id == "api.sync" and self.api_venv_path is None:
                raise ValueError("API sync must provide its venv path")
        elif self.api_venv_path is not None:
            raise ValueError("only API Python actions may update the API venv path")


class CancellationToken:
    """Cooperative cancellation signal shared with synchronous adapters."""

    def __init__(self) -> None:
        self._event = threading.Event()
        self._signal_cancelled = False

    def cancel(self) -> None:
        self._event.set()

    def cancel_from_signal(self) -> None:
        """Record signal intent without acquiring Event's condition lock."""
        self._signal_cancelled = True

    @property
    def is_cancelled(self) -> bool:
        return self._signal_cancelled or self._event.is_set()


class WizardExitCode(IntEnum):
    SUCCESS = 0
    FAILED = 1
    INCOMPLETE = 2
    CANCELLED = 130


def _nonempty(value: str, field_name: str) -> None:
    if not value.strip():
        raise ValueError(f"{field_name} must not be empty")


def _validate_params(params: Mapping[str, str]) -> None:
    if any(
        not isinstance(key, str) or not isinstance(value, str)
        for key, value in params.items()
    ):
        raise TypeError("message parameters must contain string keys and values")


def _validate_error_code(value: str | None) -> None:
    if value is not None and not re.fullmatch(r"[a-zA-Z0-9_.-]+", value):
        raise ValueError("error_code must be a safe identifier")


@dataclass(frozen=True)
class InstallAction:
    action_id: str
    action_type: ActionType
    check_ids: tuple[str, ...] = ()
    depends_on: tuple[str, ...] = ()
    required: bool = True
    confirmation_type: ConfirmationType = ConfirmationType.PLAN
    requires_privilege: bool = False
    description_key: str = ""
    description_params: Mapping[str, str] = field(default_factory=dict, repr=False)
    condition: ActionCondition = ActionCondition.ALWAYS
    condition_check_ids: tuple[str, ...] = ()
    condition_action_id: str | None = None
    condition_source_action_ids: tuple[str, ...] = ()
    dependency_policy: DependencyPolicy = DependencyPolicy.REQUIRE_SUCCESS
    model_name: str | None = field(default=None, repr=False)
    service_endpoint: str | None = None
    verification_ids: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        _nonempty(self.action_id, "action_id")
        if not isinstance(self.action_type, ActionType):
            raise TypeError("action_type must be an ActionType")
        if not isinstance(self.confirmation_type, ConfirmationType):
            raise TypeError("confirmation_type must be a ConfirmationType")
        if not isinstance(self.condition, ActionCondition):
            raise TypeError("condition must be an ActionCondition")
        if not isinstance(self.dependency_policy, DependencyPolicy):
            raise TypeError("dependency_policy must be a DependencyPolicy")
        for name in (
            "check_ids",
            "depends_on",
            "condition_check_ids",
            "condition_source_action_ids",
            "verification_ids",
        ):
            values = getattr(self, name)
            if any(not isinstance(value, str) for value in values):
                raise TypeError(f"{name} must contain strings")
        if not isinstance(self.required, bool) or not isinstance(
            self.requires_privilege, bool
        ):
            raise TypeError("required and requires_privilege must be booleans")
        _nonempty(self.description_key, "description_key")
        if self.model_name is not None:
            if not isinstance(self.model_name, str):
                raise TypeError("model_name must be a string or None")
            _nonempty(self.model_name, "model_name")
            if (
                PurePosixPath(self.model_name).is_absolute()
                or PureWindowsPath(self.model_name).is_absolute()
            ):
                raise ValueError("model_name must not be an absolute local path")
        if self.service_endpoint is not None:
            ConditionEvidence(
                "endpoint.check",
                ConditionOutcome.UNKNOWN,
                service_endpoint=self.service_endpoint,
            )
        if len(set(self.check_ids)) != len(self.check_ids):
            raise ValueError("check_ids must be unique")
        if len(set(self.verification_ids)) != len(self.verification_ids) or any(
            not isinstance(value, str) or not value.strip()
            for value in self.verification_ids
        ):
            raise ValueError("verification_ids must be unique non-empty strings")
        if self.verification_ids and self.action_type not in {
            ActionType.VERIFY,
            ActionType.BUILD,
        }:
            raise ValueError(
                "only verification or build actions may declare verification IDs"
            )
        if len(set(self.depends_on)) != len(self.depends_on):
            raise ValueError("depends_on must be unique")
        if self.action_id in self.depends_on:
            raise ValueError("an action cannot depend on itself")
        if self.condition == ActionCondition.IF_CHECKS_FAIL:
            if (
                self.action_type != ActionType.DOWNLOAD
                or not self.condition_check_ids
                or not self.condition_source_action_ids
                or self.condition_action_id is not None
                or self.dependency_policy != DependencyPolicy.REQUIRE_SUCCESS
            ):
                raise ValueError(
                    "IF_CHECKS_FAIL requires a guarded download and fresh probe sources"
                )
        elif self.condition == ActionCondition.IF_ACTION_STARTED:
            if (
                self.action_type != ActionType.STOP_TEMPORARY_SERVICE
                or self.condition_action_id is None
                or self.condition_check_ids
                or self.condition_source_action_ids
                or self.dependency_policy != DependencyPolicy.REQUIRE_COMPLETION
            ):
                raise ValueError(
                    "IF_ACTION_STARTED is reserved for temporary service cleanup"
                )
            if self.condition_action_id not in self.depends_on:
                raise ValueError("condition action must also be a dependency")
        elif (
            self.condition_check_ids
            or self.condition_action_id is not None
            or self.condition_source_action_ids
        ):
            raise ValueError("ALWAYS does not accept condition inputs")
        if len(set(self.condition_check_ids)) != len(self.condition_check_ids):
            raise ValueError("condition_check_ids must be unique")
        if len(set(self.condition_source_action_ids)) != len(
            self.condition_source_action_ids
        ):
            raise ValueError("condition source action IDs must be unique")
        if self.condition == ActionCondition.IF_CHECKS_FAIL and not self.model_name:
            raise ValueError("conditional model download requires a target model name")
        if self.condition == ActionCondition.IF_CHECKS_FAIL and not set(
            self.condition_check_ids
        ) <= {"ollama.chat_model", "ollama.embedding_model"}:
            raise ValueError("conditional downloads require model check IDs")
        if (
            self.dependency_policy == DependencyPolicy.REQUIRE_COMPLETION
            and self.action_type != ActionType.STOP_TEMPORARY_SERVICE
        ):
            raise ValueError("REQUIRE_COMPLETION is reserved for cleanup operations")
        if (
            self.action_type == ActionType.STOP_TEMPORARY_SERVICE
            and self.condition != ActionCondition.IF_ACTION_STARTED
        ):
            raise ValueError(
                "temporary service cleanup requires an ownership condition"
            )
        _validate_params(self.description_params)
        object.__setattr__(self, "check_ids", tuple(self.check_ids))
        object.__setattr__(self, "depends_on", tuple(self.depends_on))
        object.__setattr__(self, "condition_check_ids", tuple(self.condition_check_ids))
        object.__setattr__(
            self, "condition_source_action_ids", tuple(self.condition_source_action_ids)
        )
        object.__setattr__(
            self, "description_params", MappingProxyType(dict(self.description_params))
        )

    @property
    def requires_confirmation(self) -> bool:
        return self.confirmation_type != ConfirmationType.NONE


def topological_actions(
    actions: tuple[InstallAction, ...],
) -> tuple[InstallAction, ...]:
    """Validate dependency references and cycles, returning stable graph order."""
    by_id = {action.action_id: action for action in actions}
    if len(by_id) != len(actions):
        raise ValueError("action_id values must be unique")
    for action in actions:
        refs = set(action.depends_on)
        refs.update(action.condition_source_action_ids)
        if action.condition_action_id:
            refs.add(action.condition_action_id)
        if refs - by_id.keys():
            raise ValueError("unknown action dependency")
    pending = {key: set(action.depends_on) for key, action in by_id.items()}
    ordered: list[InstallAction] = []
    while pending:
        ready = sorted(key for key, deps in pending.items() if not deps)
        if not ready:
            raise ValueError("cyclic action dependencies")
        for key in ready:
            ordered.append(by_id[key])
            del pending[key]
        for deps in pending.values():
            deps.difference_update(ready)
    return tuple(ordered)


@dataclass(frozen=True)
class InstallationPlan:
    mode: SetupMode
    target_platform: str
    platform_supported: bool
    actions: tuple[InstallAction, ...]
    deployment: str = "local"
    provider: str = "ollama"

    def __post_init__(self) -> None:
        if not isinstance(self.mode, SetupMode):
            raise TypeError("mode must be a SetupMode")
        if not isinstance(self.platform_supported, bool):
            raise TypeError("platform_supported must be a boolean")
        _nonempty(self.target_platform, "target_platform")
        _nonempty(self.deployment, "deployment")
        _nonempty(self.provider, "provider")
        actions = tuple(self.actions)
        ids = [action.action_id for action in actions]
        if len(ids) != len(set(ids)):
            raise ValueError("action_id values must be unique")
        known = set(ids)
        for action in actions:
            missing = set(action.depends_on) - known
            if missing:
                raise ValueError(
                    f"unknown action dependencies: {', '.join(sorted(missing))}"
                )
            if (
                action.condition_action_id is not None
                and action.condition_action_id not in known
            ):
                raise ValueError("unknown condition action")
            if (
                action.condition_action_id is not None
                and next(
                    item
                    for item in actions
                    if item.action_id == action.condition_action_id
                ).action_type
                != ActionType.START_TEMPORARY_SERVICE
            ):
                raise ValueError(
                    "cleanup condition must reference a temporary service start"
                )
            if not set(action.condition_source_action_ids) <= known:
                raise ValueError("unknown condition evidence source")
            if action.condition == ActionCondition.IF_CHECKS_FAIL:
                if set(action.condition_check_ids) != set(action.check_ids):
                    raise ValueError(
                        "conditional download checks must match its target checks"
                    )
                if len(action.condition_source_action_ids) != 1:
                    raise ValueError(
                        "conditional model checks require one unambiguous probe source"
                    )
                if not set(action.condition_source_action_ids) <= set(
                    action.depends_on
                ):
                    raise ValueError("condition evidence sources must be dependencies")
                sources = {item.action_id: item for item in actions}
                for source_id in action.condition_source_action_ids:
                    source = sources[source_id]
                    if (
                        source.action_type != ActionType.VERIFY
                        or not set(action.condition_check_ids) <= set(source.check_ids)
                        or source.model_name != action.model_name
                        or source.service_endpoint != action.service_endpoint
                    ):
                        raise ValueError(
                            "conditional checks must come from VERIFY dependencies"
                        )
        topological_actions(actions)
        starts = {
            action.action_id: action
            for action in actions
            if action.action_type == ActionType.START_TEMPORARY_SERVICE
        }
        cleanups: dict[str, list[InstallAction]] = {key: [] for key in starts}
        for action in actions:
            if action.action_type == ActionType.STOP_TEMPORARY_SERVICE:
                if action.condition_action_id not in starts:
                    raise ValueError("cleanup must pair with a planned service start")
                cleanups[action.condition_action_id].append(action)
                if not action.required:
                    raise ValueError("temporary service cleanup must be required")
        if any(len(items) != 1 for items in cleanups.values()):
            raise ValueError(
                "each temporary service start requires exactly one cleanup"
            )
        by_id = {action.action_id: action for action in actions}
        for paired in cleanups.values():
            cleanup = paired[0]
            ancestors: set[str] = set()
            pending = list(cleanup.depends_on)
            while pending:
                current = pending.pop()
                if current in ancestors:
                    continue
                ancestors.add(current)
                pending.extend(by_id[current].depends_on)
            service_actions = {
                action.action_id
                for action in actions
                if action.required
                and action.service_endpoint is not None
                and action.action_type != ActionType.STOP_TEMPORARY_SERVICE
            }
            if not service_actions <= ancestors:
                raise ValueError(
                    "cleanup must follow all required service-dependent actions"
                )
        object.__setattr__(self, "actions", actions)


def validate_installation_capabilities(
    plan: InstallationPlan,
    required_check_ids: tuple[str, ...],
    required_verification_ids: tuple[str, ...] = (
        "widget.bundle",
        "embedding.dimension",
    ),
) -> tuple[str, ...]:
    """Return structural omissions that make Installation Ready unverifiable.

    Shared by Planner and Executor. This validates declared paths only; it does
    not claim that a tool, setting, model, bundle, or dimension was verified.
    """
    actions = {action.action_id: action for action in plan.actions}
    final = actions.get("installation.verify")
    if final is None or final.action_type != ActionType.VERIFY or not final.required:
        return ("installation_verification_missing",)

    def ancestors(action: InstallAction) -> set[str]:
        found: set[str] = set()
        pending = list(action.depends_on)
        while pending:
            current = pending.pop()
            if current in found or current not in actions:
                continue
            found.add(current)
            pending.extend(actions[current].depends_on)
        return found

    final_ancestors = ancestors(final)
    issues: list[str] = []
    suitable_types = {
        "platform.support": {ActionType.VERIFY},
        "tool.node": {ActionType.REUSE, ActionType.INSTALL, ActionType.VERIFY},
        "tool.pnpm": {ActionType.REUSE, ActionType.INSTALL, ActionType.VERIFY},
        "tool.uv": {ActionType.REUSE, ActionType.INSTALL, ActionType.VERIFY},
        "tool.python": {ActionType.REUSE, ActionType.INSTALL, ActionType.VERIFY},
        "tool.homebrew": {ActionType.REUSE, ActionType.INSTALL, ActionType.VERIFY},
        "ollama.installed": {ActionType.REUSE, ActionType.INSTALL, ActionType.VERIFY},
        "dependencies.frontend": {ActionType.REUSE, ActionType.SYNC, ActionType.VERIFY},
        "dependencies.api": {ActionType.REUSE, ActionType.SYNC, ActionType.VERIFY},
        "config.env": {ActionType.REUSE, ActionType.CONFIGURE, ActionType.VERIFY},
        "config.required": {ActionType.REUSE, ActionType.CONFIGURE, ActionType.VERIFY},
        "config.provider": {ActionType.REUSE, ActionType.CONFIGURE, ActionType.VERIFY},
        "ollama.service": {ActionType.REUSE, ActionType.VERIFY},
        "ollama.chat_model": {ActionType.VERIFY},
        "ollama.embedding_model": {ActionType.VERIFY},
    }
    for check_id in required_check_ids:
        candidates = [
            action.required
            and action.action_id != final.action_id
            and check_id in action.check_ids
            and action.action_id in final_ancestors
            and action.action_type in suitable_types.get(check_id, set())
            for action in plan.actions
        ]
        if check_id not in final.check_ids or not any(candidates):
            issues.append("installation_capability_missing")
            break
    for verification_id in required_verification_ids:
        sources = [
            action
            for action in plan.actions
            if action.required
            and action.action_id != final.action_id
            and verification_id in action.verification_ids
            and action.action_id in final_ancestors
        ]
        allowed_source_ids = (
            {"widget.build", "widget.verify"}
            if verification_id == "widget.bundle"
            else {"embedding.dimension.verify"}
        )
        if (
            verification_id not in final.verification_ids
            or len(sources) != 1
            or sources[0].action_id not in allowed_source_ids
        ):
            issues.append("installation_verification_missing")
            break
    for action in plan.actions:
        if action.action_type == ActionType.DOWNLOAD and (
            action.condition != ActionCondition.IF_CHECKS_FAIL
            or action.confirmation_type != ConfirmationType.INDIVIDUAL
            or not action.model_name
            or not action.service_endpoint
            or not action.required
        ):
            issues.append("model_download_guard_invalid")
            break
    for check_id in ("ollama.chat_model", "ollama.embedding_model"):
        matching_verifiers = [
            action
            for action in plan.actions
            if action.required
            and action.action_type == ActionType.VERIFY
            and check_id in action.check_ids
            and action.model_name
            and action.service_endpoint
            and action.action_id in final_ancestors
        ]
        if check_id in required_check_ids and not matching_verifiers:
            issues.append("model_verification_missing")
            continue
        if check_id in required_check_ids and (
            len(matching_verifiers) != 1
            or matching_verifiers[0].action_id
            != (
                "model.chat.final_verify"
                if check_id == "ollama.chat_model"
                else "model.embedding.final_verify"
            )
        ):
            issues.append("model_verification_source_ambiguous")
            continue
        if matching_verifiers:
            verifier = matching_verifiers[-1]
            lineage = ancestors(verifier)
            service_paths = [
                action
                for action in plan.actions
                if action.required
                and action.action_type == ActionType.VERIFY
                and "ollama.service" in action.check_ids
                and action.service_endpoint == verifier.service_endpoint
                and action.action_id in lineage
            ]
            config_paths = [
                action
                for action in plan.actions
                if action.required
                and action.action_id in lineage
                and {"config.required", "config.provider"} <= set(action.check_ids)
                and action.action_type
                in {ActionType.REUSE, ActionType.CONFIGURE, ActionType.VERIFY}
            ]
            if not service_paths or not config_paths:
                issues.append("model_prerequisite_missing")

    def has_ancestor_check(action: InstallAction, check_id: str) -> bool:
        return any(
            candidate.required
            and check_id in candidate.check_ids
            and candidate.action_id in ancestors(action)
            for candidate in plan.actions
        )

    for action in plan.actions:
        if not action.required or action.action_id == final.action_id:
            continue
        if "tool.pnpm" in action.check_ids and not has_ancestor_check(
            action, "tool.node"
        ):
            issues.append("pnpm_node_prerequisite_missing")
        if (
            action.action_type == ActionType.SYNC
            and "dependencies.frontend" in action.check_ids
            and (
                not has_ancestor_check(action, "tool.node")
                or not has_ancestor_check(action, "tool.pnpm")
            )
        ):
            issues.append("frontend_tool_prerequisite_missing")
        if (
            action.action_type == ActionType.SYNC
            and "dependencies.api" in action.check_ids
            and (
                not has_ancestor_check(action, "tool.uv")
                or not has_ancestor_check(action, "tool.python")
            )
        ):
            issues.append("api_tool_prerequisite_missing")
        if "widget.bundle" in action.verification_ids:
            if action.action_type not in {ActionType.BUILD, ActionType.VERIFY}:
                issues.append("widget_verification_type_invalid")
            if not all(
                has_ancestor_check(action, check_id)
                for check_id in ("tool.node", "tool.pnpm", "dependencies.frontend")
            ):
                issues.append("widget_prerequisite_missing")
        if "embedding.dimension" in action.verification_ids:
            if action.action_type != ActionType.VERIFY:
                issues.append("embedding_dimension_verification_invalid")
            same_endpoint_service = any(
                candidate.required
                and candidate.action_type == ActionType.VERIFY
                and "ollama.service" in candidate.check_ids
                and candidate.service_endpoint == action.service_endpoint
                and candidate.action_id in ancestors(action)
                for candidate in plan.actions
            )
            same_target_model = any(
                candidate.required
                and candidate.action_type == ActionType.VERIFY
                and "ollama.embedding_model" in candidate.check_ids
                and candidate.model_name
                and candidate.service_endpoint == action.service_endpoint
                and candidate.action_id in ancestors(action)
                for candidate in plan.actions
            )
            if not same_endpoint_service or not same_target_model:
                issues.append("embedding_dimension_prerequisite_missing")
    return tuple(dict.fromkeys(issues))


@dataclass(frozen=True)
class PostInstallDiagnostic:
    """Validated, path-redacted evidence for a failed tool post-install check."""

    tool: PostInstallTool
    stage: PostInstallStage
    check_status: Status
    message_key: str
    failure_reason: ProbeFailureReason
    detected_version: str | None
    required_version: str | None
    preferred_major: str | None
    executable_discovery: ExecutableDiscovery
    executable_path_class: ExecutablePathClass

    def __post_init__(self) -> None:
        if not isinstance(self.tool, PostInstallTool):
            raise TypeError("tool must be a PostInstallTool")
        if not isinstance(self.stage, PostInstallStage):
            raise TypeError("stage must be a PostInstallStage")
        if not isinstance(self.check_status, Status):
            raise TypeError("check_status must be a Status")
        if (
            type(self.message_key) is not str
            or self.message_key not in (_POST_INSTALL_MESSAGE_KEYS[self.tool])
        ):
            raise ValueError("message_key is not approved for this tool")
        if not isinstance(self.failure_reason, ProbeFailureReason):
            raise TypeError("failure_reason must be a ProbeFailureReason")
        if not isinstance(self.executable_discovery, ExecutableDiscovery):
            raise TypeError("executable_discovery must be an ExecutableDiscovery")
        if not isinstance(self.executable_path_class, ExecutablePathClass):
            raise TypeError("executable_path_class must be an ExecutablePathClass")
        if self.tool == PostInstallTool.OLLAMA and self.stage != PostInstallStage.PROBE:
            raise ValueError("Ollama supports only the post-install probe stage")
        if self.stage == PostInstallStage.NODE_PREFERENCE and (
            self.tool != PostInstallTool.NODE
            or self.check_status != Status.PASS
            or self.failure_reason != ProbeFailureReason.PREFERENCE_MISMATCH
        ):
            raise ValueError("Node preference diagnostics must describe a passed probe")
        expected_status = {
            ProbeFailureReason.EXECUTABLE_NOT_FOUND: {Status.FAIL, Status.ERROR},
            ProbeFailureReason.TIMEOUT: {Status.ERROR},
            ProbeFailureReason.NONZERO_EXIT: {Status.ERROR},
            ProbeFailureReason.EXECUTION_ERROR: {Status.ERROR},
            ProbeFailureReason.VERSION_PARSE_FAILURE: {Status.WARNING},
            ProbeFailureReason.VERSION_MISMATCH: {Status.FAIL},
            ProbeFailureReason.PREFERENCE_MISMATCH: {Status.PASS},
        }[self.failure_reason]
        if self.check_status not in expected_status:
            raise ValueError("check status does not match the diagnostic cause")
        expected_keys = {
            ProbeFailureReason.EXECUTABLE_NOT_FOUND: (
                {"tool.missing", "tool.execution_error"}
                if self.tool == PostInstallTool.NODE
                else {"ollama.installation.missing", "ollama.installation.error"}
            ),
            ProbeFailureReason.TIMEOUT: (
                {"tool.execution_error"}
                if self.tool == PostInstallTool.NODE
                else {"ollama.installation.error"}
            ),
            ProbeFailureReason.NONZERO_EXIT: (
                {"tool.execution_error"}
                if self.tool == PostInstallTool.NODE
                else {"ollama.installation.error"}
            ),
            ProbeFailureReason.EXECUTION_ERROR: (
                {"tool.execution_error"}
                if self.tool == PostInstallTool.NODE
                else {"ollama.installation.error"}
            ),
            ProbeFailureReason.VERSION_PARSE_FAILURE: (
                {"tool.version_unparsed"}
                if self.tool == PostInstallTool.NODE
                else {"ollama.installation.version_unknown"}
            ),
            ProbeFailureReason.VERSION_MISMATCH: {"tool.version_mismatch"},
            ProbeFailureReason.PREFERENCE_MISMATCH: {"tool.available"},
        }[self.failure_reason]
        if self.message_key not in expected_keys:
            raise ValueError("message key does not match the diagnostic cause")
        if self.detected_version is not None and (
            type(self.detected_version) is not str
            or len(self.detected_version) > 32
            or not re.fullmatch(r"\d{1,3}(?:\.\d{1,3}){0,3}", self.detected_version)
        ):
            raise ValueError("detected_version is not a safe numeric version")
        if self.required_version is not None and (
            type(self.required_version) is not str
            or len(self.required_version) > 32
            or not re.fullmatch(
                r"(?:>=|==)\d{1,3}(?:\.\d{1,3}){0,2}", self.required_version
            )
        ):
            raise ValueError("required_version is not a safe requirement")
        if self.preferred_major is not None and (
            type(self.preferred_major) is not str
            or not re.fullmatch(r"[1-9]\d{0,2}", self.preferred_major)
        ):
            raise ValueError("preferred_major is not a safe numeric major")


@dataclass(frozen=True)
class ActionResult:
    """Safe outcome metadata only; never store process output or exception text.

    Message parameters must be non-sensitive display values. No heuristic can
    reliably detect every secret, so callers and later serializers must uphold
    this contract explicitly. ``satisfied_check_ids`` is valid only for SUCCESS
    or SKIPPED outcomes; failed, blocked, pending, running, and cancelled work
    cannot provide verification evidence.
    """

    action_id: str
    status: ActionStatus
    message_key: str
    message_params: Mapping[str, str] = field(default_factory=dict, repr=False)
    satisfied_check_ids: tuple[str, ...] = ()
    condition_evidence: tuple[ConditionEvidence, ...] = ()
    condition_was_met: bool | None = None
    owned_service_started: bool | None = None
    error_code: str | None = None
    exit_code: int | None = None
    bootstrap_ready: bool | None = None
    satisfied_verification_ids: tuple[str, ...] = ()
    context_update: ExecutionContextUpdate | None = field(default=None, repr=False)
    post_install_diagnostic: PostInstallDiagnostic | None = field(
        default=None, repr=False
    )
    command_failure_diagnostic: CommandFailureDiagnostic | None = field(
        default=None, repr=False
    )

    def __post_init__(self) -> None:
        _nonempty(self.action_id, "action_id")
        _nonempty(self.message_key, "message_key")
        if not isinstance(self.status, ActionStatus):
            raise TypeError("status must be an ActionStatus")
        if self.satisfied_check_ids and self.status not in {
            ActionStatus.SUCCESS,
            ActionStatus.SKIPPED,
        }:
            raise ValueError(
                "only successful or explicitly skipped actions may satisfy checks"
            )
        if self.condition_evidence and self.status != ActionStatus.SUCCESS:
            is_present_download_skip = (
                self.status == ActionStatus.SKIPPED
                and self.action_id
                in {"model.chat.download", "model.embedding.download"}
                and all(
                    item.outcome == ConditionOutcome.PRESENT
                    for item in self.condition_evidence
                )
            )
            if not is_present_download_skip:
                raise ValueError(
                    "condition evidence requires a successfully completed probe or a guarded download skip"
                )
        if self.condition_was_met is not None and not isinstance(
            self.condition_was_met, bool
        ):
            raise TypeError("condition_was_met must be a boolean or None")
        if self.owned_service_started is not None and (
            not isinstance(self.owned_service_started, bool)
        ):
            raise TypeError("owned_service_started must be a boolean or None")
        if self.bootstrap_ready is not None and not isinstance(
            self.bootstrap_ready, bool
        ):
            raise TypeError("bootstrap_ready must be a boolean or None")
        if self.bootstrap_ready is not None and self.status != ActionStatus.SUCCESS:
            raise ValueError("bootstrap readiness requires a successful verification")
        if self.context_update is not None and (
            not isinstance(self.context_update, ExecutionContextUpdate)
            or self.context_update.action_id != self.action_id
            or self.status != ActionStatus.SUCCESS
        ):
            raise ValueError("context update requires matching successful action")
        if self.post_install_diagnostic is not None:
            expected_tool = {
                "node.install": PostInstallTool.NODE,
                "ollama.install": PostInstallTool.OLLAMA,
            }.get(self.action_id)
            if (
                type(self.post_install_diagnostic) is not PostInstallDiagnostic
                or expected_tool != self.post_install_diagnostic.tool
                or self.status != ActionStatus.FAILED
                or self.error_code != "installer.post_install_validation_failed"
            ):
                raise ValueError(
                    "post-install diagnostics require a matching failed install action"
                )
        if self.command_failure_diagnostic is not None:
            diagnostic = self.command_failure_diagnostic
            if (
                type(diagnostic) is not CommandFailureDiagnostic
                or self.action_id != "pnpm.install"
                or self.status not in {ActionStatus.FAILED, ActionStatus.CANCELLED}
                or diagnostic.action_id != self.action_id
            ):
                raise ValueError("command diagnostic requires a matching pnpm failure")
            expected_errors = {
                CommandFailureReason.NONZERO_EXIT: {"installer.command_failed"},
                CommandFailureReason.TIMEOUT: {"installer.command_timeout"},
                CommandFailureReason.PROCESS_START_FAILURE: {
                    "installer.process_start_failed"
                },
                CommandFailureReason.CANCELLED: {
                    "installer.cancelled",
                    "adapter_cancelled",
                },
                CommandFailureReason.OUTPUT_INCOMPLETE: {"installer.output_incomplete"},
                CommandFailureReason.CLEANUP_FAILURE: {
                    "installer.process_cleanup_failed"
                },
                CommandFailureReason.RUNNER_ERROR: {
                    "installer.executable_unavailable",
                    "installer.working_directory_invalid",
                    "installer.invalid_timeout",
                    "installer.runner_internal_error",
                    "installer.runner_setup_failed",
                    "installer.platform_unsupported",
                },
            }
            if diagnostic.npm_config_cleanup_failed:
                if self.error_code != "installer.npm_config_cleanup_failed":
                    raise ValueError(
                        "cleanup diagnostic requires npm config cleanup failure"
                    )
            elif self.error_code not in expected_errors[diagnostic.reason]:
                raise ValueError("command diagnostic does not match the failure code")
        _validate_params(self.message_params)
        if len(set(self.satisfied_check_ids)) != len(self.satisfied_check_ids):
            raise ValueError("satisfied_check_ids must be unique")
        if self.satisfied_verification_ids and self.status not in {
            ActionStatus.SUCCESS,
            ActionStatus.SKIPPED,
        }:
            raise ValueError("only completed actions may satisfy verification IDs")
        if len(set(self.satisfied_verification_ids)) != len(
            self.satisfied_verification_ids
        ):
            raise ValueError("satisfied_verification_ids must be unique")
        if any(
            not isinstance(value, str) or not value.strip()
            for value in self.satisfied_verification_ids
        ):
            raise ValueError("satisfied_verification_ids must be non-empty strings")
        object.__setattr__(
            self, "satisfied_verification_ids", tuple(self.satisfied_verification_ids)
        )
        if any(
            not isinstance(check_id, str) or not check_id.strip()
            for check_id in self.satisfied_check_ids
        ):
            raise ValueError("satisfied_check_ids must contain non-empty strings")
        object.__setattr__(self, "satisfied_check_ids", tuple(self.satisfied_check_ids))
        evidence = tuple(self.condition_evidence)
        if any(not isinstance(item, ConditionEvidence) for item in evidence):
            raise TypeError("condition_evidence must contain ConditionEvidence values")
        if len({item.check_id for item in evidence}) != len(evidence):
            raise ValueError("condition evidence check IDs must be unique")
        evidence_by_check = {item.check_id: item for item in evidence}
        for check_id in self.satisfied_check_ids:
            item = evidence_by_check.get(check_id)
            if item is not None and item.outcome in {
                ConditionOutcome.MISSING,
                ConditionOutcome.UNKNOWN,
                ConditionOutcome.ERROR,
            }:
                raise ValueError(
                    "unsatisfied or unknown condition evidence cannot satisfy a check"
                )
        object.__setattr__(self, "condition_evidence", evidence)
        if self.exit_code is not None and (
            not isinstance(self.exit_code, int) or isinstance(self.exit_code, bool)
        ):
            raise TypeError("exit_code must be an integer or None")
        _validate_error_code(self.error_code)
        object.__setattr__(
            self, "message_params", MappingProxyType(dict(self.message_params))
        )


@dataclass(frozen=True)
class InstallationResult:
    status: InstallationStatus
    plan: InstallationPlan
    action_results: tuple[ActionResult, ...]
    installation_ready: bool
    known_limitations: tuple[str, ...] = field(default=(), repr=False)

    def __post_init__(self) -> None:
        if not isinstance(self.status, InstallationStatus):
            raise TypeError("status must be an InstallationStatus")
        if not isinstance(self.installation_ready, bool):
            raise TypeError("installation_ready must be a boolean")
        results = tuple(self.action_results)
        ids = [result.action_id for result in results]
        if len(ids) != len(set(ids)):
            raise ValueError("action results must have unique action_id values")
        plan_ids = {action.action_id for action in self.plan.actions}
        if not set(ids) <= plan_ids:
            raise ValueError("action results must refer to actions in the plan")
        object.__setattr__(self, "action_results", results)
        object.__setattr__(self, "known_limitations", tuple(self.known_limitations))
        actions_by_id = {action.action_id: action for action in self.plan.actions}
        results_by_id = {result.action_id: result for result in results}
        for result in results:
            action = actions_by_id[result.action_id]
            if (
                result.owned_service_started is not None
                and action.action_type != ActionType.START_TEMPORARY_SERVICE
            ):
                raise ValueError(
                    "service ownership evidence belongs to a temporary start action"
                )
            if result.bootstrap_ready is not None and (
                action.action_id != "bootstrap.verify"
                or action.action_type != ActionType.VERIFY
            ):
                raise ValueError(
                    "bootstrap readiness evidence belongs to bootstrap.verify"
                )
            if not set(result.satisfied_check_ids) <= set(action.check_ids):
                raise ValueError("satisfied checks must belong to the action")
            if not set(result.satisfied_verification_ids) <= set(
                action.verification_ids
            ):
                raise ValueError("satisfied verification IDs must belong to the action")
            if (
                action.action_type == ActionType.SKIP
                and result.status == ActionStatus.SUCCESS
            ):
                raise ValueError("a planned skip must have SKIPPED status")
            if result.condition_evidence:
                is_guarded_download_skip = (
                    action.action_id
                    in {"model.chat.download", "model.embedding.download"}
                    and action.action_type == ActionType.DOWNLOAD
                    and result.status == ActionStatus.SKIPPED
                    and action.condition == ActionCondition.IF_CHECKS_FAIL
                    and all(
                        item.outcome == ConditionOutcome.PRESENT
                        for item in result.condition_evidence
                    )
                )
                if (
                    action.action_type != ActionType.VERIFY
                    and not is_guarded_download_skip
                ):
                    raise ValueError(
                        "only probes and guarded download skips may produce condition evidence"
                    )
                if not {item.check_id for item in result.condition_evidence} <= set(
                    action.check_ids
                ):
                    raise ValueError("condition evidence must belong to the action")
                if any(
                    item.model_name != action.model_name
                    or item.service_endpoint != action.service_endpoint
                    for item in result.condition_evidence
                ):
                    raise ValueError(
                        "condition evidence model must match the probe target"
                    )
            if (
                result.condition_was_met is not None
                and action.condition == ActionCondition.ALWAYS
            ):
                raise ValueError(
                    "only conditional actions may report condition evaluation"
                )
            if (
                action.condition != ActionCondition.ALWAYS
                and result.status in {ActionStatus.SUCCESS, ActionStatus.SKIPPED}
                and result.condition_was_met is None
            ):
                raise ValueError(
                    "conditional action results must record the guard outcome"
                )
            if action.condition == ActionCondition.IF_CHECKS_FAIL and result.status in {
                ActionStatus.SUCCESS,
                ActionStatus.SKIPPED,
            }:
                evidence_by_check: dict[str, ConditionOutcome] = {}
                for source_id in action.condition_source_action_ids:
                    source_result = results_by_id.get(source_id)
                    if (
                        source_result is None
                        or source_result.status != ActionStatus.SUCCESS
                    ):
                        raise ValueError(
                            "conditional download requires successful fresh probes"
                        )
                    evidence_by_check.update(
                        (item.check_id, item.outcome)
                        for item in source_result.condition_evidence
                    )
                outcomes = [
                    evidence_by_check.get(check_id)
                    for check_id in action.condition_check_ids
                ]
                if any(
                    outcome in {None, ConditionOutcome.UNKNOWN, ConditionOutcome.ERROR}
                    for outcome in outcomes
                ):
                    raise ValueError(
                        "conditional download requires known probe outcomes"
                    )
                if result.status == ActionStatus.SUCCESS and (
                    result.condition_was_met is not True
                    or any(outcome != ConditionOutcome.MISSING for outcome in outcomes)
                ):
                    raise ValueError(
                        "a successful conditional download requires a true guard"
                    )
                race_evidence = {
                    item.check_id: item for item in result.condition_evidence
                }
                race_present = (
                    result.status == ActionStatus.SKIPPED
                    and set(race_evidence) == set(action.condition_check_ids)
                    and all(
                        race_evidence[check_id].outcome == ConditionOutcome.PRESENT
                        and race_evidence[check_id].model_name == action.model_name
                        and race_evidence[check_id].service_endpoint
                        == action.service_endpoint
                        for check_id in action.condition_check_ids
                    )
                )
                if result.status == ActionStatus.SKIPPED and (
                    result.condition_was_met is not False
                    or not (
                        all(outcome == ConditionOutcome.PRESENT for outcome in outcomes)
                        or (
                            all(
                                outcome == ConditionOutcome.MISSING
                                for outcome in outcomes
                            )
                            and race_present
                        )
                    )
                ):
                    raise ValueError(
                        "a skipped download requires fresh present evidence"
                    )
            if (
                action.action_type == ActionType.STOP_TEMPORARY_SERVICE
                and result.status == ActionStatus.SUCCESS
            ):
                if result.condition_was_met is not True:
                    raise ValueError("cleanup success requires a true ownership guard")
                start = next(
                    item
                    for item in self.plan.actions
                    if item.action_id == action.condition_action_id
                )
                start_result = next(
                    (item for item in results if item.action_id == start.action_id),
                    None,
                )
                if (
                    start_result is None
                    or start_result.owned_service_started is not True
                ):
                    raise ValueError(
                        "cleanup success requires explicit ownership evidence"
                    )
            if (
                action.action_type == ActionType.STOP_TEMPORARY_SERVICE
                and result.status == ActionStatus.SKIPPED
                and result.condition_was_met is not False
            ):
                raise ValueError(
                    "cleanup may be skipped only when no owned service was started"
                )
            if (
                action.action_type == ActionType.STOP_TEMPORARY_SERVICE
                and result.status in {ActionStatus.SUCCESS, ActionStatus.SKIPPED}
            ):
                start_result = results_by_id.get(action.condition_action_id or "")
                expected_owned = result.status == ActionStatus.SUCCESS
                if (
                    start_result is None
                    or start_result.owned_service_started is not expected_owned
                ):
                    raise ValueError(
                        "cleanup outcome must match explicit service ownership evidence"
                    )
            if result.status in {ActionStatus.SUCCESS, ActionStatus.SKIPPED}:
                for dependency in action.depends_on:
                    dependency_result = results_by_id.get(dependency)
                    if action.dependency_policy == DependencyPolicy.REQUIRE_COMPLETION:
                        acceptable = (
                            dependency_result is not None
                            and dependency_result.status
                            not in {
                                ActionStatus.PENDING,
                                ActionStatus.RUNNING,
                            }
                        )
                    else:
                        dependency_action = actions_by_id[dependency]
                        acceptable = self._dependency_satisfied(
                            action,
                            dependency_action,
                            dependency_result,
                        )
                    if not acceptable:
                        raise ValueError(
                            "completed action has an unsatisfied dependency"
                        )
        if self.status == InstallationStatus.SUCCESS and not self.installation_ready:
            raise ValueError("successful installation must be Installation Ready")
        if self.status != InstallationStatus.SUCCESS and self.installation_ready:
            raise ValueError("only successful installation can be Installation Ready")
        if self.status == InstallationStatus.SUCCESS:
            if not self.plan.platform_supported:
                raise ValueError("unsupported platforms cannot be Installation Ready")
            required_ids = {
                action.action_id for action in self.plan.actions if action.required
            }
            if not required_ids:
                raise ValueError(
                    "successful installation requires required plan actions"
                )
            if any(
                result.status in {ActionStatus.PENDING, ActionStatus.RUNNING}
                for result in results
            ):
                raise ValueError(
                    "successful installation cannot contain pending or running actions"
                )
            satisfied_action_ids = self._satisfied_action_ids(actions_by_id, results)
            if not required_ids <= satisfied_action_ids:
                raise ValueError(
                    "successful installation requires all required actions to succeed or be satisfied"
                )
            verification_evidence = any(
                action.required
                and action.action_type == ActionType.VERIFY
                and action.check_ids
                and action.action_id in satisfied_action_ids
                and set(action.check_ids)
                <= set(
                    next(
                        r for r in results if r.action_id == action.action_id
                    ).satisfied_check_ids
                )
                for action in self.plan.actions
            )
            if not verification_evidence:
                raise ValueError(
                    "successful installation requires verification evidence"
                )
            required_verifications = {
                verification_id
                for action in self.plan.actions
                if action.required and action.action_id == "installation.verify"
                for verification_id in action.verification_ids
            }
            satisfied_verifications = {
                verification_id
                for result in results
                if result.action_id == "installation.verify"
                and result.action_id in satisfied_action_ids
                for verification_id in result.satisfied_verification_ids
            }
            if not required_verifications <= satisfied_verifications:
                raise ValueError(
                    "successful installation requires all typed verification evidence"
                )

    @staticmethod
    def _satisfied_action_ids(
        actions_by_id: Mapping[str, InstallAction], results: tuple[ActionResult, ...]
    ) -> set[str]:
        results_by_id = {result.action_id: result for result in results}
        satisfied: set[str] = set()
        for action_id, action in actions_by_id.items():
            result = results_by_id.get(action_id)
            if result is None:
                continue
            if InstallationResult._action_satisfied(action, result):
                satisfied.add(action_id)
        return satisfied

    @staticmethod
    def _action_satisfied(action: InstallAction, result: ActionResult) -> bool:
        if action.action_id == "bootstrap.verify":
            return (
                action.action_type == ActionType.VERIFY
                and result.status == ActionStatus.SUCCESS
                and result.bootstrap_ready is True
                and set(action.verification_ids)
                <= set(result.satisfied_verification_ids)
            )
        if result.status == ActionStatus.SUCCESS:
            if action.action_type == ActionType.SKIP:
                return False
            # Typed verification declarations are obligations for every
            # successful action, including BUILD and check-less VERIFY.
            # Probe success (including a valid MISSING model outcome) remains
            # distinct from satisfying the condition being probed.
            if not set(action.verification_ids) <= set(
                result.satisfied_verification_ids
            ):
                return False
            # A completed operation is not proof that its declared Doctor
            # checks passed. Conditional probe completion is handled separately
            # by _dependency_satisfied and retains PRESENT/MISSING semantics.
            if (
                action.check_ids
                and action.action_type in _CHECK_EVIDENCE_ACTION_TYPES
                and not set(action.check_ids) <= set(result.satisfied_check_ids)
            ):
                return False
            if action.action_type != ActionType.VERIFY or not action.check_ids:
                return True
            evidence = {item.check_id: item for item in result.condition_evidence}
            endpoint_checks = (
                set(action.check_ids)
                & {
                    "ollama.service",
                    "ollama.chat_model",
                    "ollama.embedding_model",
                }
                if action.service_endpoint is not None or action.model_name is not None
                else set()
            )
            for check_id in endpoint_checks:
                item = evidence.get(check_id)
                if (
                    item is None
                    or item.outcome != ConditionOutcome.PRESENT
                    or item.model_name != action.model_name
                    or item.service_endpoint != action.service_endpoint
                ):
                    return False
            return True
        if result.status != ActionStatus.SKIPPED:
            return False
        # A typed verification cannot be inferred from an ordinary skip.
        # Only a fresh successful VERIFY/BUILD result may satisfy this contract.
        if action.verification_ids:
            return False
        if action.action_type == ActionType.VERIFY and (
            action.model_name is not None or action.service_endpoint is not None
        ):
            # A normal skip cannot prove a fresh endpoint/model probe occurred.
            return False
        if action.condition != ActionCondition.ALWAYS:
            return result.condition_was_met is False
        return bool(action.check_ids) and set(action.check_ids) <= set(
            result.satisfied_check_ids
        )

    @staticmethod
    def _dependency_satisfied(
        consumer: InstallAction,
        dependency: InstallAction,
        result: ActionResult | None,
    ) -> bool:
        if result is None:
            return False
        if dependency.verification_ids and not InstallationResult._action_satisfied(
            dependency, result
        ):
            return False
        # A condition probe can complete successfully while finding the model
        # missing. Only its guarded consumer may use that as successful probe
        # completion; it does not satisfy the model condition itself.
        if dependency.action_id in consumer.condition_source_action_ids:
            if result.status != ActionStatus.SUCCESS:
                return False
            evidence = {item.check_id: item for item in result.condition_evidence}
            return all(
                (item := evidence.get(check_id)) is not None
                and item.model_name == consumer.model_name
                and item.service_endpoint == consumer.service_endpoint
                and item.outcome in {ConditionOutcome.PRESENT, ConditionOutcome.MISSING}
                for check_id in consumer.condition_check_ids
            )
        return InstallationResult._action_satisfied(dependency, result)

    @property
    def completed_actions(self) -> tuple[ActionResult, ...]:
        actions = {action.action_id: action for action in self.plan.actions}
        return tuple(
            result
            for result in self.action_results
            if result.status == ActionStatus.SUCCESS
            and actions[result.action_id].action_type != ActionType.SKIP
        )

    @property
    def satisfied_actions(self) -> tuple[ActionResult, ...]:
        satisfied = self._satisfied_action_ids(
            {action.action_id: action for action in self.plan.actions},
            self.action_results,
        )
        return tuple(
            result for result in self.action_results if result.action_id in satisfied
        )

    @property
    def skipped_actions(self) -> tuple[ActionResult, ...]:
        return tuple(r for r in self.action_results if r.status == ActionStatus.SKIPPED)

    @property
    def incomplete_actions(self) -> tuple[InstallAction, ...]:
        results = {r.action_id: r.status for r in self.action_results}
        return tuple(
            action
            for action in self.plan.actions
            if action.action_type != ActionType.SKIP
            if results.get(action.action_id)
            in {None, ActionStatus.PENDING, ActionStatus.RUNNING}
        )

    @property
    def unsatisfied_required_actions(self) -> tuple[InstallAction, ...]:
        """Required plan actions not completed or explicitly satisfied."""
        satisfied = self._satisfied_action_ids(
            {action.action_id: action for action in self.plan.actions},
            self.action_results,
        )
        return tuple(
            action
            for action in self.plan.actions
            if action.required and action.action_id not in satisfied
        )

    @property
    def failed_actions(self) -> tuple[ActionResult, ...]:
        return tuple(r for r in self.action_results if r.status == ActionStatus.FAILED)

    @property
    def blocked_actions(self) -> tuple[ActionResult, ...]:
        return tuple(r for r in self.action_results if r.status == ActionStatus.BLOCKED)

    @property
    def cancelled_actions(self) -> tuple[ActionResult, ...]:
        return tuple(
            r for r in self.action_results if r.status == ActionStatus.CANCELLED
        )

    @property
    def exit_code(self) -> WizardExitCode:
        return {
            InstallationStatus.SUCCESS: WizardExitCode.SUCCESS,
            InstallationStatus.FAILED: WizardExitCode.FAILED,
            InstallationStatus.INCOMPLETE: WizardExitCode.INCOMPLETE,
            InstallationStatus.CANCELLED: WizardExitCode.CANCELLED,
        }[self.status]


@dataclass(frozen=True)
class ProgressEvent:
    action_id: str
    status: ActionStatus
    message_key: str
    message_params: Mapping[str, str] = field(default_factory=dict, repr=False)
    completed: float | None = None
    total: float | None = None
    unit: str | None = None
    elapsed_seconds: float | None = None
    speed: float | None = None
    eta_seconds: float | None = None

    def __post_init__(self) -> None:
        _nonempty(self.action_id, "action_id")
        _nonempty(self.message_key, "message_key")
        if not isinstance(self.status, ActionStatus):
            raise TypeError("status must be an ActionStatus")
        if self.unit is not None and not isinstance(self.unit, str):
            raise TypeError("unit must be a string or None")
        _validate_params(self.message_params)
        object.__setattr__(
            self, "message_params", MappingProxyType(dict(self.message_params))
        )
        for name in ("completed", "total", "elapsed_seconds", "speed", "eta_seconds"):
            value = getattr(self, name)
            if value is not None and (
                isinstance(value, bool)
                or not isinstance(value, (int, float))
                or not math.isfinite(value)
                or value < 0
            ):
                raise ValueError(f"{name} must be a finite non-negative number")
        if (
            self.completed is not None
            and self.total is not None
            and self.completed > self.total
        ):
            raise ValueError("completed cannot exceed total")

    @property
    def percent_complete(self) -> float | None:
        if self.completed is None or self.total is None or self.total == 0:
            return None
        return self.completed / self.total * 100


ProgressCallback = Callable[[ProgressEvent], None]
ResourceRegistrationCallback = Callable[[object], None]
