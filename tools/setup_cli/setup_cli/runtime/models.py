"""Platform and UI independent contracts for a future local runtime launcher."""

from __future__ import annotations

import ipaddress
import re
from dataclasses import dataclass, field
from enum import IntEnum, StrEnum
from pathlib import Path
from urllib.parse import urlsplit

from setup_cli.installation.context import ExecutionContext


class ServiceId(StrEnum):
    """Stable programmatic identities; never use localized display labels here."""

    OLLAMA = "ollama"
    BACKEND_API = "backend_api"
    DASHBOARD = "dashboard"


class ServiceState(StrEnum):
    UNKNOWN = "unknown"
    STOPPED = "stopped"
    STARTING = "starting"
    HEALTHY = "healthy"
    UNHEALTHY = "unhealthy"
    STOPPING = "stopping"
    FAILED = "failed"


class ServiceOwnership(StrEnum):
    OWNED = "owned"
    EXTERNAL = "external"
    UNKNOWN = "unknown"


class InstallationReadiness(StrEnum):
    READY = "ready"
    NOT_READY = "not_ready"
    UNVERIFIED = "unverified"
    ERROR = "error"


class ServiceResultStatus(StrEnum):
    STARTED = "started"
    REUSED = "reused"
    FAILED = "failed"
    INCOMPLETE = "incomplete"
    CANCELLED = "cancelled"
    HEALTH_CHECK_FAILED = "health_check_failed"
    STOPPED = "stopped"
    CLEANUP_FAILED = "cleanup_failed"


class RuntimeSessionStatus(StrEnum):
    """Session outcome is independent of whether runtime readiness was reached."""

    ACTIVE = "active"
    COMPLETED = "completed"
    INCOMPLETE = "incomplete"
    FAILED = "failed"
    CANCELLED = "cancelled"


class RuntimeExitCode(IntEnum):
    COMPLETED = 0
    FAILED = 1
    INCOMPLETE = 2
    CANCELLED = 130


class RuntimeProgressKind(StrEnum):
    INSTALLATION_READINESS = "installation_readiness"
    PREFLIGHT = "preflight"
    SERVICE_START = "service_start"
    HEALTH_CHECK = "health_check"
    RUNTIME_READY = "runtime_ready"
    SERVICE_STOP = "service_stop"
    RESTART = "restart"
    CLEANUP = "cleanup"
    FAILURE = "failure"


def _nonempty(value: str, name: str) -> None:
    if type(value) is not str or not value.strip():
        raise ValueError(f"{name} must be a non-empty string")


def _safe_key(value: str | None, name: str) -> None:
    if value is not None and (
        type(value) is not str
        or not value
        or any(not (char.isalnum() or char in "_.-") for char in value)
    ):
        raise ValueError(f"{name} must be a safe identifier")


_IDENTIFIER = re.compile(r"[A-Za-z][A-Za-z0-9_.-]*\Z", re.ASCII)
_DNS_LABEL = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\Z", re.ASCII)


def _required_identifier(value: str, name: str) -> None:
    if type(value) is not str or _IDENTIFIER.fullmatch(value) is None:
        raise ValueError(f"{name} must be a non-empty ASCII identifier")


@dataclass(frozen=True)
class ServiceSpec:
    """Launch intent with absolute argv[0], not verified executable identity.

    Existence, identity, working-directory containment and TOCTOU checks belong
    to later preflight/adapter operations.
    """

    service_id: ServiceId
    command: tuple[str, ...] = field(repr=False)
    working_directory: Path = field(repr=False)
    endpoint: str | None = field(default=None, repr=False)
    dependencies: tuple[ServiceId, ...] = ()
    required: bool = True
    execution_context: ExecutionContext | None = field(
        default=None, repr=False, compare=False
    )

    def __post_init__(self) -> None:
        if not isinstance(self.service_id, ServiceId):
            raise TypeError("service_id must be a ServiceId")
        if isinstance(self.command, (str, bytes, bytearray)):
            raise TypeError("command must be an argv sequence, not a string or bytes")
        command = tuple(self.command)
        if not command or any(type(arg) is not str or not arg for arg in command):
            raise ValueError("command must contain non-empty argument strings")
        if any("\x00" in arg for arg in command):
            raise ValueError("command arguments must not contain NUL")
        if not Path(command[0]).is_absolute():
            raise ValueError("argv[0] must be an absolute executable path")
        if not isinstance(self.working_directory, Path):
            raise TypeError("working_directory must be a Path")
        if not self.working_directory.is_absolute():
            raise ValueError("working_directory must be absolute")
        if self.endpoint is not None:
            if type(self.endpoint) is not str:
                raise TypeError("endpoint must be a string or None")
            parsed = urlsplit(self.endpoint)
            if parsed.scheme not in {"http", "https"} or not parsed.hostname:
                raise ValueError("endpoint must be an absolute HTTP(S) URL")
            if parsed.username is not None or parsed.password is not None:
                raise ValueError("endpoint must not contain credentials")
            if any(
                char.isspace() or ord(char) < 32 or ord(char) == 127
                for char in self.endpoint
            ):
                raise ValueError(
                    "endpoint must not contain whitespace or control characters"
                )
            if parsed.netloc.endswith(":"):
                raise ValueError("endpoint port is invalid")
            try:
                port = parsed.port
            except ValueError as error:
                raise ValueError("endpoint port is invalid") from error
            if port is not None and not 1 <= port <= 65535:
                raise ValueError("endpoint port must be between 1 and 65535")
            _validate_endpoint_hostname(parsed.hostname)
        dependencies = tuple(self.dependencies)
        if any(not isinstance(item, ServiceId) for item in dependencies):
            raise TypeError("dependencies must contain ServiceId values")
        if self.service_id in dependencies or len(set(dependencies)) != len(
            dependencies
        ):
            raise ValueError("dependencies must be unique and cannot include itself")
        if type(self.required) is not bool:
            raise TypeError("required must be a boolean")
        if self.execution_context is not None and not isinstance(
            self.execution_context, ExecutionContext
        ):
            raise TypeError("execution_context must be an ExecutionContext or None")
        object.__setattr__(self, "command", command)
        object.__setattr__(self, "dependencies", dependencies)


def _validate_endpoint_hostname(hostname: str) -> None:
    """Reject malformed host syntax without applying endpoint security policy."""
    if ":" in hostname:
        try:
            ipaddress.IPv6Address(hostname)
        except ipaddress.AddressValueError as error:
            raise ValueError("endpoint hostname is invalid") from error
        return
    if re.fullmatch(r"[0-9.]+", hostname):
        try:
            ipaddress.IPv4Address(hostname)
        except ipaddress.AddressValueError as error:
            raise ValueError("endpoint hostname is invalid") from error
        return
    try:
        ascii_hostname = hostname.encode("idna").decode("ascii")
    except UnicodeError as error:
        raise ValueError("endpoint hostname is invalid") from error
    normalized_hostname = ascii_hostname.removesuffix(".")
    labels = normalized_hostname.split(".")
    if (
        not ascii_hostname
        or len(ascii_hostname) > 254
        or not labels
        or any(_DNS_LABEL.fullmatch(label) is None for label in labels)
    ):
        raise ValueError("endpoint hostname is invalid")


@dataclass(frozen=True)
class ProcessIdentityEvidence:
    """Opaque identity marker; equality is not proof and adapters must revalidate it."""

    evidence_type: str
    token: object = field(repr=False, compare=False)

    def __post_init__(self) -> None:
        _required_identifier(self.evidence_type, "evidence_type")
        if self.token is None or isinstance(self.token, (str, bytes, int, float, bool)):
            raise TypeError(
                "identity evidence token must be opaque, not a scalar or PID"
            )

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, ProcessIdentityEvidence):
            return NotImplemented
        return self.evidence_type == other.evidence_type and self.token is other.token

    def __hash__(self) -> int:
        return hash((self.evidence_type, id(self.token)))


@dataclass(frozen=True)
class ServiceHandle:
    service_id: ServiceId
    session_id: str | None
    ownership: ServiceOwnership
    platform_control: object | None = field(default=None, repr=False, compare=False)
    identity_evidence: ProcessIdentityEvidence | None = field(default=None, repr=False)

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, ServiceHandle):
            return NotImplemented
        return (
            self.service_id == other.service_id
            and self.session_id == other.session_id
            and self.ownership == other.ownership
            and self.platform_control is other.platform_control
            and self.identity_evidence == other.identity_evidence
        )

    def __hash__(self) -> int:
        return hash(
            (
                self.service_id,
                self.session_id,
                self.ownership,
                id(self.platform_control),
                self.identity_evidence,
            )
        )

    def __post_init__(self) -> None:
        if not isinstance(self.service_id, ServiceId):
            raise TypeError("service_id must be a ServiceId")
        if not isinstance(self.ownership, ServiceOwnership):
            raise TypeError("ownership must be a ServiceOwnership")
        if self.session_id is not None:
            _nonempty(self.session_id, "session_id")
        if self.ownership == ServiceOwnership.OWNED and (
            self.session_id is None
            or self.identity_evidence is None
            or self.platform_control is None
        ):
            raise ValueError(
                "owned handles require session, control handle, and identity evidence"
            )
        if (
            self.ownership != ServiceOwnership.OWNED
            and self.platform_control is not None
        ):
            raise ValueError("only owned handles may carry launcher process control")
        if self.identity_evidence is not None and not isinstance(
            self.identity_evidence, ProcessIdentityEvidence
        ):
            raise TypeError("identity_evidence must be ProcessIdentityEvidence")


@dataclass(frozen=True)
class ServiceResult:
    service_id: ServiceId
    status: ServiceResultStatus
    state: ServiceState
    ownership: ServiceOwnership = ServiceOwnership.UNKNOWN
    required: bool = True
    error_code: str | None = None
    handle: ServiceHandle | None = field(default=None, repr=False, compare=False)

    def __post_init__(self) -> None:
        if not isinstance(self.service_id, ServiceId):
            raise TypeError("service_id must be a ServiceId")
        if not isinstance(self.status, ServiceResultStatus):
            raise TypeError("status must be a ServiceResultStatus")
        if not isinstance(self.state, ServiceState):
            raise TypeError("state must be a ServiceState")
        if not isinstance(self.ownership, ServiceOwnership):
            raise TypeError("ownership must be a ServiceOwnership")
        if type(self.required) is not bool:
            raise TypeError("required must be a boolean")
        _safe_key(self.error_code, "error_code")
        if self.handle is not None and not isinstance(self.handle, ServiceHandle):
            raise TypeError("handle must be a ServiceHandle or None")
        if self.handle is not None and (
            self.handle.service_id != self.service_id
            or self.handle.ownership != self.ownership
        ):
            raise ValueError("service result and handle identity/ownership must match")
        if (
            self.status == ServiceResultStatus.REUSED
            and self.ownership != ServiceOwnership.EXTERNAL
        ):
            raise ValueError("reused services must have EXTERNAL ownership")
        if (
            self.status == ServiceResultStatus.REUSED
            and self.state != ServiceState.HEALTHY
        ):
            raise ValueError("reused services must pass health verification")
        if self.status == ServiceResultStatus.STARTED and (
            self.ownership != ServiceOwnership.OWNED or self.handle is None
        ):
            raise ValueError(
                "started services require OWNED ownership and a service handle"
            )
        if (
            self.status == ServiceResultStatus.HEALTH_CHECK_FAILED
            and self.state == ServiceState.HEALTHY
        ):
            raise ValueError("failed health verification cannot report HEALTHY")
        if (
            self.status == ServiceResultStatus.FAILED
            and self.state != ServiceState.FAILED
        ):
            raise ValueError("failed service result must use FAILED state")
        if (
            self.status == ServiceResultStatus.STOPPED
            and self.state != ServiceState.STOPPED
        ):
            raise ValueError("stopped service result must use STOPPED state")


@dataclass(frozen=True)
class RuntimeResult:
    """One runtime snapshot; required IDs must come from trusted deployment planning."""

    readiness: InstallationReadiness
    session_status: RuntimeSessionStatus
    services: tuple[ServiceResult, ...] = ()
    runtime_ready: bool = False
    cleanup_failed: bool = False
    error_code: str | None = None
    expected_required_services: tuple[ServiceId, ...] = ()

    def __post_init__(self) -> None:
        if not isinstance(self.readiness, InstallationReadiness):
            raise TypeError("readiness must be an InstallationReadiness")
        if not isinstance(self.session_status, RuntimeSessionStatus):
            raise TypeError("session_status must be a RuntimeSessionStatus")
        if (
            type(self.runtime_ready) is not bool
            or type(self.cleanup_failed) is not bool
        ):
            raise TypeError("runtime_ready and cleanup_failed must be booleans")
        _safe_key(self.error_code, "error_code")
        services = tuple(self.services)
        if any(not isinstance(item, ServiceResult) for item in services):
            raise TypeError("services must contain ServiceResult values")
        ids = [item.service_id for item in services]
        if len(ids) != len(set(ids)):
            raise ValueError("service results must have unique service IDs")
        expected = tuple(self.expected_required_services)
        if any(not isinstance(item, ServiceId) for item in expected):
            raise TypeError("expected_required_services must contain ServiceId values")
        if len(expected) != len(set(expected)):
            raise ValueError("expected required service IDs must be unique")
        results_by_id = {item.service_id: item for item in services}
        required_services = tuple(
            results_by_id[item] for item in expected if item in results_by_id
        )
        service_cleanup_failed = any(
            item.status == ServiceResultStatus.CLEANUP_FAILED for item in services
        )
        if service_cleanup_failed and not self.cleanup_failed:
            raise ValueError("service cleanup failure must be reflected by the session")
        if self.cleanup_failed and self.session_status != RuntimeSessionStatus.FAILED:
            raise ValueError("cleanup failure must produce a failed session result")
        if self.runtime_ready and (
            self.session_status != RuntimeSessionStatus.ACTIVE
            or self.readiness != InstallationReadiness.READY
            or not expected
            or len(required_services) != len(expected)
            or {item.service_id for item in services if item.required} != set(expected)
            or any(
                not item.required
                or item.status
                not in {ServiceResultStatus.STARTED, ServiceResultStatus.REUSED}
                or item.state != ServiceState.HEALTHY
                for item in required_services
            )
            or self.cleanup_failed
            or service_cleanup_failed
        ):
            raise ValueError(
                "runtime_ready requires an active session and complete healthy required services"
            )
        if self.session_status == RuntimeSessionStatus.FAILED and not (
            self.error_code or self.cleanup_failed
        ):
            raise ValueError(
                "failed session requires a safe error code or cleanup failure"
            )
        object.__setattr__(self, "services", services)
        object.__setattr__(self, "expected_required_services", expected)

    @property
    def exit_code(self) -> RuntimeExitCode | None:
        if self.session_status == RuntimeSessionStatus.ACTIVE:
            return None
        return {
            RuntimeSessionStatus.COMPLETED: RuntimeExitCode.COMPLETED,
            RuntimeSessionStatus.INCOMPLETE: RuntimeExitCode.INCOMPLETE,
            RuntimeSessionStatus.FAILED: RuntimeExitCode.FAILED,
            RuntimeSessionStatus.CANCELLED: RuntimeExitCode.CANCELLED,
        }[self.session_status]


@dataclass(frozen=True)
class RuntimeProgressEvent:
    kind: RuntimeProgressKind
    message_key: str
    service_id: ServiceId | None = None
    state: ServiceState | None = None
    readiness: InstallationReadiness | None = None
    error_code: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.kind, RuntimeProgressKind):
            raise TypeError("kind must be a RuntimeProgressKind")
        # Syntax validation is not sanitization; keys must come from trusted internal identifiers.
        _required_identifier(self.message_key, "message_key")
        if self.service_id is not None and not isinstance(self.service_id, ServiceId):
            raise TypeError("service_id must be a ServiceId or None")
        if self.state is not None and not isinstance(self.state, ServiceState):
            raise TypeError("state must be a ServiceState or None")
        if self.readiness is not None and not isinstance(
            self.readiness, InstallationReadiness
        ):
            raise TypeError("readiness must be an InstallationReadiness or None")
        _safe_key(self.error_code, "error_code")
