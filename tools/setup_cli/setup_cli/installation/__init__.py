"""UI-independent contracts for guided installation."""

from setup_cli.installation.context import ExecutionContext
from setup_cli.installation.interfaces import InstallerAdapter
from setup_cli.installation.models import (
    ActionCondition,
    ActionResult,
    ActionStatus,
    ActionType,
    ConditionEvidence,
    ConditionOutcome,
    ConfirmationType,
    DependencyPolicy,
    InstallAction,
    InstallationPlan,
    InstallationResult,
    InstallationStatus,
    ProgressEvent,
    SetupMode,
    WizardExitCode,
)
from setup_cli.installation.planner import (
    ConfigurationFacts,
    ConfigurationState,
    PlanIssue,
    PlannerOptions,
    PlanningResult,
    plan_installation,
)

__all__ = [
    "ActionCondition",
    "ActionResult",
    "ActionStatus",
    "ActionType",
    "ConditionEvidence",
    "ConditionOutcome",
    "ConfigurationFacts",
    "ConfigurationState",
    "ConfirmationType",
    "DependencyPolicy",
    "ExecutionContext",
    "InstallAction",
    "InstallationPlan",
    "InstallationResult",
    "InstallationStatus",
    "InstallerAdapter",
    "PlanIssue",
    "PlannerOptions",
    "PlanningResult",
    "ProgressEvent",
    "SetupMode",
    "WizardExitCode",
    "plan_installation",
]
