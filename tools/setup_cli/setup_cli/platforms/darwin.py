import platform

from setup_cli.core.models import CheckResult, Status


class DarwinPlatformAdapter:
    """Reports host information and the currently supported Darwin profile."""

    name = "darwin"

    def identify(self) -> tuple[dict[str, str | bool], CheckResult]:
        system = platform.system()
        machine = platform.machine().lower()
        is_supported = system == "Darwin" and machine in {"arm64", "aarch64"}
        details: dict[str, str | bool] = {
            "operating_system": system,
            "os_release": platform.mac_ver()[0]
            if system == "Darwin"
            else platform.release(),
            "architecture": machine,
            "python_architecture": platform.architecture()[0],
            "python_version": platform.python_version(),
            "supported": is_supported,
        }
        if is_supported:
            check = CheckResult(
                "platform.support",
                "platform",
                Status.PASS,
                "Supported: macOS Apple Silicon.",
                required=True,
                message_key="platform.supported",
            )
        else:
            check = CheckResult(
                "platform.support",
                "platform",
                Status.WARNING,
                "This host is outside the supported macOS Apple Silicon, Windows 10/11 (64-bit x64), and native Debian/Ubuntu LTS (64-bit x86_64) scope.",
                "Use macOS on Apple Silicon, native 64-bit Windows 10/11 (x64), or native 64-bit Debian 12/13 / Ubuntu 22.04/24.04 LTS (x86_64) for the supported local Ollama configuration.",
                required=True,
                message_key="platform.unsupported",
            )
        return details, check


def identify() -> tuple[dict[str, str | bool], CheckResult]:
    """Backward-compatible function for existing callers."""
    return DarwinPlatformAdapter().identify()
