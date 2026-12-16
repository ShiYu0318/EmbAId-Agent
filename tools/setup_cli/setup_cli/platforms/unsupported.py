import platform

from setup_cli.core.models import CheckResult, Status


class UnsupportedPlatformAdapter:
    """Reports host details while clearly marking the host as unsupported."""

    name = "unsupported"

    def identify(self) -> tuple[dict[str, str | bool], CheckResult]:
        system = platform.system()
        details: dict[str, str | bool] = {
            "operating_system": system,
            "os_release": platform.release(),
            "architecture": platform.machine().lower(),
            "python_architecture": platform.architecture()[0],
            "python_version": platform.python_version(),
            "supported": False,
        }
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
