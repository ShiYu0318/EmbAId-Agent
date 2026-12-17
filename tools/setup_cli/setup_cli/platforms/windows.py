import os
import platform
from collections.abc import Mapping

from setup_cli.core.models import CheckResult, Status

SUPPORTED_WINDOWS_RELEASES = frozenset({"10", "11"})
SUPPORTED_WINDOWS_ARCHITECTURES = frozenset({"amd64", "x86_64"})


def is_supported_windows_platform(platform_info: Mapping[str, str | bool]) -> bool:
    """Return whether platform metadata matches the supported native Windows profile."""
    if (
        platform_info.get("supported") is not True
        or platform_info.get("operating_system") != "Windows"
        or platform_info.get("wsl") is True
    ):
        return False
    release = str(platform_info.get("os_release", "")).strip()
    arch = str(platform_info.get("architecture", "")).strip().lower()
    python_arch = str(platform_info.get("python_architecture", "64bit")).strip()
    return (
        release in SUPPORTED_WINDOWS_RELEASES
        and arch in SUPPORTED_WINDOWS_ARCHITECTURES
        and python_arch == "64bit"
    )


class WindowsPlatformAdapter:
    """Reports host information and the supported native Windows x64 profile."""

    name = "windows"

    def identify(self) -> tuple[dict[str, str | bool], CheckResult]:
        system = platform.system()
        release = platform.release()
        version = platform.version()
        machine = platform.machine().lower()
        python_architecture = platform.architecture()[0]
        wsl = bool(os.environ.get("WSL_DISTRO_NAME") or os.environ.get("WSL_INTEROP"))
        is_supported = (
            system == "Windows"
            and not wsl
            and release in SUPPORTED_WINDOWS_RELEASES
            and machine in SUPPORTED_WINDOWS_ARCHITECTURES
            and python_architecture == "64bit"
        )
        details: dict[str, str | bool] = {
            "operating_system": system,
            "os_release": release,
            "os_version": version,
            "architecture": machine,
            "python_architecture": python_architecture,
            "python_version": platform.python_version(),
            "supported": is_supported,
        }
        if is_supported:
            check = CheckResult(
                "platform.support",
                "platform",
                Status.PASS,
                "Supported: Windows 10/11 (64-bit x64).",
                required=True,
                message_key="platform.supported.windows",
            )
        else:
            check = CheckResult(
                "platform.support",
                "platform",
                Status.WARNING,
                "This Windows host is outside the supported Windows 10/11 (64-bit x64) scope.",
                "Use native 64-bit Windows 10 or Windows 11 (x64) with 64-bit Python.",
                required=True,
                message_key="platform.unsupported.windows",
            )
        return details, check


def identify() -> tuple[dict[str, str | bool], CheckResult]:
    """Convenience function mirroring the Darwin platform module."""
    return WindowsPlatformAdapter().identify()
