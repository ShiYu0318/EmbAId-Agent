"""Small immutable data models shared by future setup workflow components."""

from __future__ import annotations

import math
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from enum import IntEnum, StrEnum
from pathlib import PurePosixPath, PureWindowsPath
from types import MappingProxyType
from urllib.parse import urlsplit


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


class ActionStatus(StrEnum):
    """Observed operation outcome; ``SKIPPED`` means no operation was run."""

    PENDING = "pending"
    RUNNING = "running"
    SUCCESS = "success"
    FAILED = "failed"
    SKIPPED = "skipped"
    CANCELLED = "cancelled"
    BLOCKED = "blocked"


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
        if self.service_endpoint is not None and (
            not isinstance(self.service_endpoint, str)
            or len(self.service_endpoint) > 512
            or any(ord(ch) < 32 or ord(ch) == 127 for ch in self.service_endpoint)
        ):
            raise ValueError("service_endpoint must be a safe HTTP URL")
        if self.service_endpoint is not None:
            parsed = urlsplit(self.service_endpoint)
            port = parsed.port
            if (
                parsed.scheme != "http"
                or parsed.hostname not in {"localhost", "127.0.0.1", "::1"}
                or parsed.username is not None
                or parsed.password is not None
                or parsed.query
                or parsed.fragment
                or (port is not None and not 1 <= port <= 65535)
            ):
                raise ValueError("service_endpoint must be a loopback HTTP URL")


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
        object.__setattr__(self, "actions", actions)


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
            raise ValueError(
                "condition evidence requires a successfully completed probe"
            )
        if self.condition_was_met is not None and not isinstance(
            self.condition_was_met, bool
        ):
            raise TypeError("condition_was_met must be a boolean or None")
        if self.owned_service_started is not None and (
            not isinstance(self.owned_service_started, bool)
        ):
            raise TypeError("owned_service_started must be a boolean or None")
        _validate_params(self.message_params)
        if len(set(self.satisfied_check_ids)) != len(self.satisfied_check_ids):
            raise ValueError("satisfied_check_ids must be unique")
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
            if not set(result.satisfied_check_ids) <= set(action.check_ids):
                raise ValueError("satisfied checks must belong to the action")
            if (
                action.action_type == ActionType.SKIP
                and result.status == ActionStatus.SUCCESS
            ):
                raise ValueError("a planned skip must have SKIPPED status")
            if result.condition_evidence:
                if action.action_type != ActionType.VERIFY:
                    raise ValueError(
                        "only VERIFY actions may produce condition evidence"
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
                if result.status == ActionStatus.SKIPPED and (
                    result.condition_was_met is not False
                    or any(outcome != ConditionOutcome.PRESENT for outcome in outcomes)
                ):
                    raise ValueError(
                        "a skipped download requires fresh evidence that the model is present"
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
        if result.status == ActionStatus.SUCCESS:
            if action.action_type == ActionType.SKIP:
                return False
            if action.action_type != ActionType.VERIFY or not action.check_ids:
                return True
            if not set(action.check_ids) <= set(result.satisfied_check_ids):
                return False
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
