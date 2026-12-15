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

__all__ = [
    "InstallationReadiness",
    "ProcessIdentityEvidence",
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
]
