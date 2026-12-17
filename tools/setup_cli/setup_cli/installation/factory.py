"""Platform installer adapter selection, separate from read-only Doctor adapters."""

from __future__ import annotations

import platform

from setup_cli.installation.context import ExecutionContext
from setup_cli.installation.interfaces import InstallerAdapter
from setup_cli.installation.linux import LinuxInstallerAdapter
from setup_cli.installation.macos import MacOSInstallerAdapter
from setup_cli.installation.windows import WindowsInstallerAdapter
from setup_cli.installation.models import (
    ActionResult,
    ActionStatus,
    CancellationToken,
    InstallAction,
    OwnedResource,
    ProgressCallback,
    ResourceRegistrationCallback,
)
from setup_cli.installation.planner import PlanningResult


class UnsupportedInstallerAdapter:
    """Fail-closed installer adapter returned on unsupported host platforms."""

    name = "unsupported"

    def supports(self, platform_info: dict[str, str | bool]) -> bool:
        return False

    def supports_action(self, action: InstallAction) -> bool:
        return False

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
        return ActionResult(
            action.action_id,
            ActionStatus.FAILED,
            "executor.action.failed",
            error_code="installer.platform_unsupported",
        )


def default_installer_adapter(
    *,
    planning_result: PlanningResult | None = None,
    **kwargs,
) -> InstallerAdapter:
    """Select the installer adapter matching the planned target or current host."""
    target = (
        planning_result.plan.target_platform.casefold()
        if planning_result is not None
        else ""
    )
    if target.startswith("darwin/"):
        return MacOSInstallerAdapter(planning_result=planning_result, **kwargs)
    if target.startswith("linux/"):
        return LinuxInstallerAdapter(planning_result=planning_result, **kwargs)
    if target.startswith("windows/"):
        return WindowsInstallerAdapter(planning_result=planning_result, **kwargs)
    if not target:
        current = platform.system()
        if current == "Darwin":
            return MacOSInstallerAdapter(planning_result=planning_result, **kwargs)
        if current == "Linux":
            return LinuxInstallerAdapter(planning_result=planning_result, **kwargs)
        if current == "Windows":
            return WindowsInstallerAdapter(planning_result=planning_result, **kwargs)
    return UnsupportedInstallerAdapter()


__all__ = ["UnsupportedInstallerAdapter", "default_installer_adapter"]
