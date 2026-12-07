"""UI-independent contracts for guided installation."""

from setup_cli.installation.context import ExecutionContext
from setup_cli.installation.interfaces import InstallerAdapter
from setup_cli.installation.models import (
    ActionResult,
    ActionStatus,
    ActionType,
    ConfirmationType,
    InstallAction,
    InstallationPlan,
    InstallationResult,
    InstallationStatus,
    ProgressEvent,
    SetupMode,
    WizardExitCode,
)

__all__ = [
    "ActionResult",
    "ActionStatus",
    "ActionType",
    "ConfirmationType",
    "ExecutionContext",
    "InstallAction",
    "InstallationPlan",
    "InstallationResult",
    "InstallationStatus",
    "InstallerAdapter",
    "ProgressEvent",
    "SetupMode",
    "WizardExitCode",
]
