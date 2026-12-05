"""Platform adapter selection for the currently supported host profile."""

import platform

from setup_cli.core.interfaces import PlatformAdapter
from setup_cli.platforms.darwin import DarwinPlatformAdapter
from setup_cli.platforms.unsupported import UnsupportedPlatformAdapter


def get_platform_adapter(system: str | None = None) -> PlatformAdapter:
    """Select a platform diagnostic without implying support for other systems."""
    current_system = platform.system() if system is None else system
    if current_system == "Darwin":
        return DarwinPlatformAdapter()
    return UnsupportedPlatformAdapter()
