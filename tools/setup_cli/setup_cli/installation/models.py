"""Small immutable data models shared by future setup workflow components."""

from __future__ import annotations

import math
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from enum import IntEnum, StrEnum
from types import MappingProxyType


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

    def __post_init__(self) -> None:
        _nonempty(self.action_id, "action_id")
        if not isinstance(self.action_type, ActionType):
            raise TypeError("action_type must be an ActionType")
        if not isinstance(self.confirmation_type, ConfirmationType):
            raise TypeError("confirmation_type must be a ConfirmationType")
        if not isinstance(self.required, bool) or not isinstance(
            self.requires_privilege, bool
        ):
            raise TypeError("required and requires_privilege must be booleans")
        _nonempty(self.description_key, "description_key")
        if len(set(self.check_ids)) != len(self.check_ids):
            raise ValueError("check_ids must be unique")
        if len(set(self.depends_on)) != len(self.depends_on):
            raise ValueError("depends_on must be unique")
        if self.action_id in self.depends_on:
            raise ValueError("an action cannot depend on itself")
        _validate_params(self.description_params)
        object.__setattr__(self, "check_ids", tuple(self.check_ids))
        object.__setattr__(self, "depends_on", tuple(self.depends_on))
        object.__setattr__(
            self, "description_params", MappingProxyType(dict(self.description_params))
        )

    @property
    def requires_confirmation(self) -> bool:
        return self.confirmation_type != ConfirmationType.NONE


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
        _validate_params(self.message_params)
        if len(set(self.satisfied_check_ids)) != len(self.satisfied_check_ids):
            raise ValueError("satisfied_check_ids must be unique")
        object.__setattr__(self, "satisfied_check_ids", tuple(self.satisfied_check_ids))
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
        for result in results:
            action = actions_by_id[result.action_id]
            if not set(result.satisfied_check_ids) <= set(action.check_ids):
                raise ValueError("satisfied checks must belong to the action")
            if (
                action.action_type == ActionType.SKIP
                and result.status == ActionStatus.SUCCESS
            ):
                raise ValueError("a planned skip must have SKIPPED status")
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
                and action.action_type in {ActionType.VERIFY, ActionType.REUSE}
                and action.check_ids
                and action.action_id in satisfied_action_ids
                for action in self.plan.actions
            ) or any(
                actions_by_id[result.action_id].required
                and result.action_id in satisfied_action_ids
                and result.satisfied_check_ids
                for result in results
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
            if (
                result.status == ActionStatus.SUCCESS
                and action.action_type != ActionType.SKIP
            ) or (
                result.status == ActionStatus.SKIPPED
                and action.check_ids
                and set(action.check_ids) <= set(result.satisfied_check_ids)
            ):
                satisfied.add(action_id)
        return satisfied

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
