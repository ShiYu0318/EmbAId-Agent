"""Interfaces for installation capabilities, separate from Doctor adapters."""

from typing import Protocol

from setup_cli.installation.context import ExecutionContext
from setup_cli.installation.models import (
    ActionResult,
    CancellationToken,
    InstallAction,
    OwnedResource,
    ProgressCallback,
    ResourceRegistrationCallback,
)


class InstallerAdapter(Protocol):
    """Platform installer contract; implementations accept typed actions only.

    The caller is responsible for plan approval and any action-specific
    confirmation before invoking ``execute``. This contract intentionally has
    no arbitrary command-string field and does not grant install capability to
    the read-only Doctor adapters.
    """

    name: str

    def supports(self, platform_info: dict[str, str | bool]) -> bool:
        """Pure capability check for the actual runtime platform."""
        ...

    def supports_action(self, action: InstallAction) -> bool:
        """Pure capability check; it must not perform the operation."""
        ...

    def execute(
        self,
        action: InstallAction,
        context: ExecutionContext,
        *,
        cancellation: CancellationToken,
        prior_results: tuple[ActionResult, ...],
        owned_resources: tuple[OwnedResource, ...],
        register_owned_resource: ResourceRegistrationCallback,
        on_progress: ProgressCallback | None = None,
    ) -> ActionResult:
        """Run one action; register temporary resources before later work can fail.

        Cleanup receives only opaque handles owned by this execution. Adapters
        must not infer ownership from a successful start or stop a reused service.
        ``prior_results`` contains safe, immutable results from this execution
        only; it excludes opaque handles and prior-run state.
        """
        ...
