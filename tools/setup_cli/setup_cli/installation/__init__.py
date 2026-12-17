"""UI-independent contracts for guided installation."""

from setup_cli.installation.context import ExecutionContext
from setup_cli.installation.executor import (
    ExecutionAuthorization,
    execute_installation,
    planning_fingerprint,
)
from setup_cli.installation.factory import (
    UnsupportedInstallerAdapter,
    default_installer_adapter,
)
from setup_cli.installation.interfaces import InstallerAdapter
from setup_cli.installation.linux import LinuxInstallerAdapter
from setup_cli.installation.windows import WindowsInstallerAdapter
from setup_cli.installation.models import (
    ActionCondition,
    ActionResult,
    ActionStatus,
    ActionType,
    CancellationToken,
    ConditionEvidence,
    ConditionOutcome,
    ConfirmationType,
    DependencyPolicy,
    ExecutionContextUpdate,
    InstallAction,
    InstallationPlan,
    InstallationResult,
    InstallationStatus,
    OwnedResource,
    ProgressEvent,
    SetupMode,
    WizardExitCode,
    validate_installation_capabilities,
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
    "CancellationToken",
    "ConditionEvidence",
    "ConditionOutcome",
    "ConfigurationFacts",
    "ConfigurationState",
    "ConfirmationType",
    "DependencyPolicy",
    "ExecutionAuthorization",
    "ExecutionContext",
    "ExecutionContextUpdate",
    "InstallAction",
    "InstallationPlan",
    "InstallationResult",
    "InstallationStatus",
    "InstallerAdapter",
    "LinuxInstallerAdapter",
    "OwnedResource",
    "PlanIssue",
    "PlannerOptions",
    "PlanningResult",
    "ProgressEvent",
    "SetupMode",
    "UnsupportedInstallerAdapter",
    "WindowsInstallerAdapter",
    "WizardExitCode",
    "default_installer_adapter",
    "execute_installation",
    "plan_installation",
    "planning_fingerprint",
    "validate_installation_capabilities",
]
