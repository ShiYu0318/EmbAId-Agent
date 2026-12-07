"""Interfaces for installation capabilities, separate from Doctor adapters."""

from typing import Protocol

from setup_cli.installation.context import ExecutionContext
from setup_cli.installation.models import (
    ActionResult,
    InstallAction,
    ProgressCallback,
)


class InstallerAdapter(Protocol):
    """Platform installer contract; implementations accept typed actions only.

    The caller is responsible for plan approval and any action-specific
    confirmation before invoking ``execute``. This contract intentionally has
    no arbitrary command-string field and does not grant install capability to
    the read-only Doctor adapters.
    """

    name: str

    def supports(self, platform_info: dict[str, str | bool]) -> bool: ...

    def execute(
        self,
        action: InstallAction,
        context: ExecutionContext,
        on_progress: ProgressCallback | None = None,
    ) -> ActionResult: ...
