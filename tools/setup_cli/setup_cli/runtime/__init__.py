"""Public contracts for the platform-independent runtime core."""

from setup_cli.runtime.interfaces import RuntimeAdapter
from setup_cli.runtime.models import (
    InstallationReadiness,
    ProcessIdentityEvidence,
    RuntimeExitCode,
    RuntimeProgressEvent,
    RuntimeProgressKind,
    RuntimeResult,
    RuntimeSessionStatus,
    ServiceHandle,
    ServiceId,
    ServiceOwnership,
    ServiceResult,
    ServiceResultStatus,
    ServiceSpec,
    ServiceState,
)
from setup_cli.runtime.readiness import (
    DOCTOR_REQUIREMENTS,
    REQUIRED_REQUIREMENT_IDS,
    InstallationReadinessReport,
    RequirementResult,
    RequirementState,
    evaluate_installation_readiness,
)
from setup_cli.runtime.setup_integration import (
    SetupAuthorization,
    SetupIntegrationResult,
    SetupIntegrationStatus,
    enter_setup_wizard,
)

__all__ = [
    "DOCTOR_REQUIREMENTS",
    "REQUIRED_REQUIREMENT_IDS",
    "InstallationReadiness",
    "InstallationReadinessReport",
    "ProcessIdentityEvidence",
    "RequirementResult",
    "RequirementState",
    "RuntimeAdapter",
    "RuntimeExitCode",
    "RuntimeProgressEvent",
    "RuntimeProgressKind",
    "RuntimeResult",
    "RuntimeSessionStatus",
    "ServiceHandle",
    "ServiceId",
    "ServiceOwnership",
    "ServiceResult",
    "ServiceResultStatus",
    "ServiceSpec",
    "ServiceState",
    "SetupAuthorization",
    "SetupIntegrationResult",
    "SetupIntegrationStatus",
    "enter_setup_wizard",
    "evaluate_installation_readiness",
]
