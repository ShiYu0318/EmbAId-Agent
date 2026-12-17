import os
import platform
from collections.abc import Mapping
from pathlib import Path

from setup_cli.core.models import CheckResult, Status

SUPPORTED_LINUX_DISTRIBUTIONS: dict[str, frozenset[str]] = {
    "debian": frozenset({"12", "13"}),
    "ubuntu": frozenset({"22.04", "24.04"}),
}
SUPPORTED_LINUX_ARCHITECTURES = frozenset({"x86_64", "amd64"})


def is_supported_linux_platform(platform_info: Mapping[str, str | bool]) -> bool:
    """Return whether platform metadata matches the supported native Linux profile."""
    if (
        platform_info.get("supported") is not True
        or platform_info.get("operating_system") != "Linux"
        or platform_info.get("wsl") is True
    ):
        return False
    distro = str(platform_info.get("distribution", "")).strip().lower()
    version = str(platform_info.get("distribution_version", "")).strip()
    arch = str(platform_info.get("architecture", "")).strip().lower()
    python_arch = str(platform_info.get("python_architecture", "64bit")).strip()
    return (
        distro in SUPPORTED_LINUX_DISTRIBUTIONS
        and version in SUPPORTED_LINUX_DISTRIBUTIONS[distro]
        and arch in SUPPORTED_LINUX_ARCHITECTURES
        and python_arch == "64bit"
    )


def _read_os_release() -> dict[str, str]:
    """Read Linux distribution metadata from freedesktop os-release files."""
    try:
        return dict(platform.freedesktop_os_release())
    except OSError:
        return {}


def _is_wsl(kernel_release: str) -> bool:
    """Detect Windows Subsystem for Linux so it is not treated as native Linux."""
    lowered_release = kernel_release.lower()
    if "microsoft" in lowered_release or "wsl" in lowered_release:
        return True
    if os.environ.get("WSL_DISTRO_NAME") or os.environ.get("WSL_INTEROP"):
        return True
    try:
        proc_version = Path("/proc/version").read_text(
            encoding="utf-8", errors="ignore"
        ).lower()
    except OSError:
        return False
    return "microsoft" in proc_version or "wsl" in proc_version


class LinuxPlatformAdapter:
    """Reports host information and the supported native Debian/Ubuntu LTS x86_64 profile."""

    name = "linux"

    def identify(self) -> tuple[dict[str, str | bool], CheckResult]:
        system = platform.system()
        kernel_release = platform.release()
        machine = platform.machine().lower()
        python_architecture = platform.architecture()[0]
        os_release = _read_os_release() if system == "Linux" else {}
        distro_id = os_release.get("ID", "").strip().lower() or "unknown"
        distro_version = os_release.get("VERSION_ID", "").strip() or "unknown"
        distro_name = (
            os_release.get("PRETTY_NAME") or os_release.get("NAME") or ""
        ).strip() or "unknown"
        wsl = _is_wsl(kernel_release) if system == "Linux" else False
        is_supported = (
            system == "Linux"
            and not wsl
            and distro_id in SUPPORTED_LINUX_DISTRIBUTIONS
            and distro_version in SUPPORTED_LINUX_DISTRIBUTIONS[distro_id]
            and machine in SUPPORTED_LINUX_ARCHITECTURES
            and python_architecture == "64bit"
        )
        details: dict[str, str | bool] = {
            "operating_system": system,
            "os_release": kernel_release,
            "distribution": distro_id,
            "distribution_version": distro_version,
            "distribution_name": distro_name,
            "architecture": machine,
            "python_architecture": python_architecture,
            "python_version": platform.python_version(),
            "wsl": wsl,
            "supported": is_supported,
        }
        if is_supported:
            check = CheckResult(
                "platform.support",
                "platform",
                Status.PASS,
                "Supported: Debian 12/13 or Ubuntu 22.04/24.04 LTS (64-bit x86_64).",
                required=True,
                message_key="platform.supported.linux",
            )
        else:
            check = CheckResult(
                "platform.support",
                "platform",
                Status.WARNING,
                "This Linux host is outside the supported native Debian 12/13 and Ubuntu 22.04/24.04 LTS (64-bit x86_64) scope.",
                "Use native 64-bit Debian 12/13 or Ubuntu 22.04/24.04 LTS (x86_64, non-WSL) with 64-bit Python.",
                required=True,
                message_key="platform.unsupported.linux",
            )
        return details, check


def identify() -> tuple[dict[str, str | bool], CheckResult]:
    """Convenience function mirroring the Darwin and Windows platform modules."""
    return LinuxPlatformAdapter().identify()
