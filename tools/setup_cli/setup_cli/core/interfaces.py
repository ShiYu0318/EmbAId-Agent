from collections.abc import Mapping
from pathlib import Path
from typing import Protocol

from setup_cli.core.models import CheckResult


class ProviderAdapter(Protocol):
    """Small provider diagnostic contract shared by future provider adapters."""

    name: str

    def check_installation(self, required: bool = False) -> CheckResult: ...

    def check_service(self, base_url: str) -> tuple[CheckResult, list[str] | None]: ...

    def check_model(
        self, model: str, installed: list[str] | None, check_id: str, category: str
    ) -> CheckResult: ...


class ContextualProviderAdapter(Protocol):
    """Opt-in contract for provider CLI probes under an injected environment.

    The original ProviderAdapter stays unchanged. Adapters without this method
    cannot safely inspect a CLI selected by an ExecutionContext.
    """

    def check_installation_in_context(
        self,
        required: bool,
        environment: Mapping[str, str],
        executable: Path | None,
    ) -> CheckResult: ...


class PlatformAdapter(Protocol):
    """Identifies the host and reports whether this diagnostic supports it."""

    name: str

    def identify(self) -> tuple[dict[str, str | bool], CheckResult]: ...


class DeploymentAdapter(Protocol):
    """A deployment profile gathers checks without owning their presentation."""

    name: str

    def diagnose(
        self, root: Path
    ) -> tuple[dict[str, str | bool], list[CheckResult]]: ...
