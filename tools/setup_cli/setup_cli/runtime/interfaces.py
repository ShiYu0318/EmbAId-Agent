"""Injectable platform operations for runtime lifecycle orchestration."""

from collections.abc import Callable
from typing import Protocol

from setup_cli.runtime.models import (
    ProcessIdentityEvidence,
    RuntimeProgressEvent,
    ServiceHandle,
    ServiceId,
    ServiceSpec,
    ServiceState,
)


class RuntimeAdapter(Protocol):
    """Platform-specific process capabilities; no UI or planning policy."""

    name: str

    def supports(self) -> bool: ...

    def start(self, spec: ServiceSpec, session_id: str) -> ServiceHandle: ...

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
