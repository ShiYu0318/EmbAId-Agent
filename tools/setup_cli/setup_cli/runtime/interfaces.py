"""Injectable platform operations for runtime lifecycle orchestration."""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, Protocol

from setup_cli.runtime.models import (
    ProcessIdentityEvidence,
    RuntimeProgressEvent,
    ServiceHandle,
    ServiceId,
    ServiceState,
)

if TYPE_CHECKING:
    from setup_cli.runtime.preflight import RuntimePreflightResult


class RuntimeAdapter(Protocol):
    """Platform-specific process capabilities; no UI or planning policy."""

    name: str

    def supports(self) -> bool: ...

    def start(
        self,
        preflight: RuntimePreflightResult,
        service_id: ServiceId,
        session_id: str,
    ) -> ServiceHandle:
        """Start only a service authorized by a freshly revalidated plan."""
        ...

    def verify_ownership(
        self, handle: ServiceHandle
    ) -> ProcessIdentityEvidence | None: ...

    def state(
        self, service_id: ServiceId, handle: ServiceHandle | None
    ) -> ServiceState: ...

    def graceful_shutdown(
        self, handle: ServiceHandle, expected_identity: ProcessIdentityEvidence
    ) -> bool:
        """Revalidate actual identity before signaling; evidence equality is not proof."""
        ...

    def force_cleanup(
        self, handle: ServiceHandle, expected_identity: ProcessIdentityEvidence
    ) -> bool:
        """Revalidate actual identity again; a PID or model flag is never authority."""
        ...

    def open_browser(self, endpoint: str) -> bool: ...


RuntimeProgressCallback = Callable[[RuntimeProgressEvent], None]
