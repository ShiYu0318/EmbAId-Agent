"""Read-only runtime preflight and trusted local service launch plan."""

from __future__ import annotations

import errno
import hashlib
import ipaddress
import json
import os
import platform
import re
import socket
import stat
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from urllib.parse import urlsplit

from setup_cli.core.commands import run_command
from setup_cli.core.http import validate_loopback_http_url
from setup_cli.core.models import Status
from setup_cli.core.versions import at_least, is_prerelease, parse_version
from setup_cli.deployments.local import parse_env_text
from setup_cli.installation.configuration import ConfigState, ConfigurationManager
from setup_cli.installation.context import (
    ExecutionContext,
    is_pnpm_javascript_entrypoint,
)
from setup_cli.installation.requirements import read_repository_requirements
from setup_cli.providers.ollama import check_installation_in_context
from setup_cli.runtime.models import (
    InstallationReadiness,
    ServiceHandle,
    ServiceId,
    ServiceOwnership,
    ServiceSpec,
)
from setup_cli.runtime.readiness import (
    REQUIRED_REQUIREMENT_IDS,
    InstallationReadinessReport,
    RequirementState,
)
from setup_cli.wizard_orchestrator import repository_root

_OLLAMA_DEFERRED_REQUIREMENTS = frozenset(
    {
        "ollama.models_available",
        "ollama.chat_model",
        "ollama.embedding_model",
        "ollama.embedding_dimension",
    }
)
_ALL_SERVICES = (
    ServiceId.OLLAMA,
    ServiceId.BACKEND_API,
    ServiceId.DASHBOARD,
)
_EXPECTED_DEPENDENCIES = {
    ServiceId.OLLAMA: (),
    ServiceId.BACKEND_API: (ServiceId.OLLAMA,),
    ServiceId.DASHBOARD: (ServiceId.BACKEND_API,),
}
_SAFE_MODEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/@+-]{0,255}\Z", re.ASCII)
_VERSION_OUTPUT = re.compile(
    r"v?((?:0|[1-9]\d*)(?:\.(?:0|[1-9]\d*)){1,3}"
    r"(?:-[0-9A-Za-z]+(?:[.-][0-9A-Za-z]+)*)?"
    r"(?:\+[0-9A-Za-z]+(?:[.-][0-9A-Za-z]+)*)?)\Z",
    re.ASCII,
)
_NODE_MINIMUM = re.compile(r">=((?:0|[1-9]\d*)(?:\.(?:0|[1-9]\d*)){0,3})\Z", re.ASCII)


class RuntimePreflightMode(StrEnum):
    BLOCKED = "blocked"
    OLLAMA_DEFERRED = "ollama_deferred"
    FULL_STARTUP = "full_startup"


class PortState(StrEnum):
    AVAILABLE = "available"
    OCCUPIED = "occupied"
    SESSION_OWNED = "session_owned"
    UNKNOWN = "unknown"


class ExecutableState(StrEnum):
    VERIFIED = "verified"
    MISSING = "missing"
    UNVERIFIED = "unverified"
    ERROR = "error"


@dataclass(frozen=True)
class PreflightBlocker:
    code: str
    requirement_id: str | None = None
    service_id: ServiceId | None = None

    def __post_init__(self) -> None:
        if (
            type(self.code) is not str
            or re.fullmatch(r"[a-z][a-z0-9_.-]*", self.code) is None
        ):
            raise ValueError("code must be a stable identifier")
        if self.requirement_id is not None and (
            type(self.requirement_id) is not str
            or self.requirement_id not in REQUIRED_REQUIREMENT_IDS
        ):
            raise ValueError("requirement_id is outside the readiness contract")
        if self.service_id is not None and not isinstance(self.service_id, ServiceId):
            raise TypeError("service_id must be a ServiceId or None")


@dataclass(frozen=True)
class EndpointEvidence:
    service_id: ServiceId
    endpoint: str = field(repr=False)
    state: PortState
    reason_code: str
    owner_session_id: str | None = None
    owner_handle: ServiceHandle | None = field(default=None, repr=False)

    def __post_init__(self) -> None:
        if not isinstance(self.service_id, ServiceId):
            raise TypeError("service_id must be a ServiceId")
        if not isinstance(self.state, PortState):
            raise TypeError("state must be a PortState")
        if type(self.endpoint) is not str or type(self.reason_code) is not str:
            raise TypeError("endpoint and reason_code must be strings")
        if re.fullmatch(r"[a-z][a-z0-9_.-]*", self.reason_code) is None:
            raise ValueError("reason_code must be a stable identifier")
        if self.state == PortState.SESSION_OWNED:
            if (
                type(self.owner_session_id) is not str
                or not self.owner_session_id.strip()
                or not isinstance(self.owner_handle, ServiceHandle)
                or self.owner_handle.ownership != ServiceOwnership.OWNED
                or self.owner_handle.session_id != self.owner_session_id
                or self.owner_handle.service_id != self.service_id
            ):
                raise ValueError(
                    "session-owned endpoint evidence needs its owned handle"
                )
        elif self.owner_session_id is not None or self.owner_handle is not None:
            raise ValueError("owner data is valid only for session-owned evidence")


@dataclass(frozen=True)
class RuntimeServicePlan:
    """Immutable, fixed-shape local launch intent; never implies a process is running."""

    services: tuple[ServiceSpec, ...]
    execution_context: ExecutionContext = field(repr=False, compare=False)
    mode: RuntimePreflightMode
    authorized_services: tuple[ServiceId, ...]
    ollama_reuse_candidate: bool
    ollama_endpoint: str = field(repr=False)
    ollama_bind_host: str
    ollama_bind_port: int
    ollama_host_environment: str = field(repr=False)
    api_endpoint: str = field(repr=False)
    dashboard_endpoint: str = field(repr=False)
    api_bind_host: str
    dashboard_bind_host: str

    def __post_init__(self) -> None:
        if not isinstance(self.execution_context, ExecutionContext):
            raise TypeError("execution_context must be an ExecutionContext")
        if self.mode not in {
            RuntimePreflightMode.OLLAMA_DEFERRED,
            RuntimePreflightMode.FULL_STARTUP,
        }:
            raise ValueError("a plan must have an allowed preflight mode")
        if type(self.ollama_reuse_candidate) is not bool:
            raise TypeError("ollama_reuse_candidate must be a boolean")
        if type(self.services) is not tuple or any(
            not isinstance(item, ServiceSpec) for item in self.services
        ):
            raise TypeError("services must be a tuple of ServiceSpec values")
        identifiers = tuple(item.service_id for item in self.services)
        if identifiers != _ALL_SERVICES:
            raise ValueError(
                "plan must contain each fixed required service exactly once"
            )
        specs = {item.service_id: item for item in self.services}
        context = self.execution_context
        expected_working_directories = {
            ServiceId.OLLAMA: context.repo_root,
            ServiceId.BACKEND_API: context.repo_root / "apps" / "api",
            ServiceId.DASHBOARD: context.repo_root,
        }
        for service_id, spec in specs.items():
            if (
                not spec.required
                or spec.execution_context is not context
                or spec.working_directory != expected_working_directories[service_id]
                or spec.dependencies != _EXPECTED_DEPENDENCIES[service_id]
            ):
                raise ValueError("service plan context, cwd, or dependency is invalid")
        if specs[ServiceId.OLLAMA].command != (
            str(context.ollama_path),
            "serve",
        ):
            raise ValueError("Ollama launch command is outside the fixed contract")
        if specs[ServiceId.OLLAMA].endpoint != self.ollama_endpoint:
            raise ValueError("Ollama endpoint does not match the service plan")
        for endpoint in (
            self.ollama_endpoint,
            self.api_endpoint,
            self.dashboard_endpoint,
        ):
            if _loopback_url(endpoint) is None:
                raise ValueError(
                    "service endpoints must be explicit safe loopback URLs"
                )
        plan_ports = tuple(
            _endpoint_port(endpoint)
            for endpoint in (
                self.ollama_endpoint,
                self.api_endpoint,
                self.dashboard_endpoint,
            )
        )
        if len(set(plan_ports)) != len(plan_ports):
            raise ValueError("service plan endpoints cannot share loopback ports")
        api = specs[ServiceId.BACKEND_API]
        api_port = _endpoint_port(self.api_endpoint)
        if (
            api.endpoint != self.api_endpoint
            or _loopback_url(self.api_endpoint)[1] != self.api_bind_host
            or api.command
            != (
                str(context.api_python_path),
                "-m",
                "uvicorn",
                "src.main:app",
                "--host",
                self.api_bind_host,
                "--port",
                str(api_port),
            )
        ):
            raise ValueError("API launch command is outside the fixed contract")
        dashboard = specs[ServiceId.DASHBOARD]
        dashboard_port = _endpoint_port(self.dashboard_endpoint)
        if (
            dashboard.endpoint != self.dashboard_endpoint
            or _loopback_url(self.dashboard_endpoint)[1] != self.dashboard_bind_host
            or dashboard.command
            != (
                str(context.node_path),
                str(context.pnpm_path),
                "--filter",
                "@embaid/dashboard",
                "exec",
                "next",
                "dev",
                "--hostname",
                self.dashboard_bind_host,
                "--port",
                str(dashboard_port),
            )
        ):
            raise ValueError("Dashboard launch command is outside the fixed contract")
        expected_authorized = (
            (ServiceId.OLLAMA,)
            if self.mode == RuntimePreflightMode.OLLAMA_DEFERRED
            else _ALL_SERVICES
        )
        if self.authorized_services != expected_authorized:
            raise ValueError("authorized services do not match the preflight mode")
        if not self.api_bind_host in {
            "127.0.0.1",
            "::1",
        } or not self.dashboard_bind_host in {
            "127.0.0.1",
            "::1",
        }:
            raise ValueError("service bind hosts must be loopback literals")
        ollama_endpoint = _loopback_url(self.ollama_endpoint)
        if (
            self.ollama_bind_host not in {"127.0.0.1", "::1"}
            or type(self.ollama_bind_port) is not int
            or not 1 <= self.ollama_bind_port <= 65535
            or ollama_endpoint is None
            or (ollama_endpoint[1], ollama_endpoint[2])
            != (self.ollama_bind_host, self.ollama_bind_port)
            or self.ollama_host_environment
            != _ollama_host_value(self.ollama_bind_host, self.ollama_bind_port)
        ):
            raise ValueError("Ollama bind intent does not match its endpoint")

    def permits(self, service_id: ServiceId) -> bool:
        """Report the only service IDs allowed by this preflight snapshot."""
        return service_id in self.authorized_services


@dataclass(frozen=True)
class RuntimePreflightResult:
    mode: RuntimePreflightMode
    blockers: tuple[PreflightBlocker, ...] = ()
    pending_requirements: tuple[str, ...] = ()
    execution_context: ExecutionContext | None = field(default=None, repr=False)
    service_plan: RuntimeServicePlan | None = field(default=None, repr=False)
    endpoint_evidence: tuple[EndpointEvidence, ...] = ()
    evidence_fingerprint: str | None = field(default=None, repr=False)
    assessment_fingerprint: str | None = field(default=None, repr=False)

    def __post_init__(self) -> None:
        if not isinstance(self.mode, RuntimePreflightMode):
            raise TypeError("mode must be a RuntimePreflightMode")
        if type(self.blockers) is not tuple or any(
            not isinstance(item, PreflightBlocker) for item in self.blockers
        ):
            raise TypeError("blockers must contain PreflightBlocker values")
        if type(self.pending_requirements) is not tuple or any(
            item not in REQUIRED_REQUIREMENT_IDS for item in self.pending_requirements
        ):
            raise ValueError("pending requirements must use known requirement IDs")
        if type(self.endpoint_evidence) is not tuple or any(
            not isinstance(item, EndpointEvidence) for item in self.endpoint_evidence
        ):
            raise TypeError("endpoint_evidence must contain EndpointEvidence values")
        if self.mode == RuntimePreflightMode.BLOCKED and (
            self.service_plan is not None or not self.blockers
        ):
            raise ValueError("blocked preflight requires blockers and no service plan")
        if self.mode != RuntimePreflightMode.BLOCKED and (
            self.service_plan is None
            or self.execution_context is not self.service_plan.execution_context
            or self.mode != self.service_plan.mode
            or self.blockers
        ):
            raise ValueError(
                "allowed preflight requires a matching plan and no blockers"
            )
        if self.mode != RuntimePreflightMode.BLOCKED:
            service_ids = tuple(item.service_id for item in self.endpoint_evidence)
            if service_ids != _ALL_SERVICES:
                raise ValueError(
                    "allowed preflight requires all fixed endpoint evidence"
                )
            endpoint_by_service = {
                item.service_id: item for item in self.endpoint_evidence
            }
            plan_endpoints = {
                ServiceId.OLLAMA: self.service_plan.ollama_endpoint,
                ServiceId.BACKEND_API: self.service_plan.api_endpoint,
                ServiceId.DASHBOARD: self.service_plan.dashboard_endpoint,
            }
            if any(
                endpoint_by_service[key].endpoint != endpoint
                or endpoint_by_service[key].state == PortState.UNKNOWN
                or (
                    key != ServiceId.OLLAMA
                    and endpoint_by_service[key].state == PortState.OCCUPIED
                )
                or (
                    endpoint_by_service[key].state == PortState.SESSION_OWNED
                    and (
                        endpoint_by_service[key].owner_handle is None
                        or endpoint_by_service[key].owner_handle.service_id != key
                    )
                )
                for key, endpoint in plan_endpoints.items()
            ):
                raise ValueError("allowed preflight endpoint evidence is inconsistent")
            if self.mode == RuntimePreflightMode.OLLAMA_DEFERRED and (
                not self.pending_requirements
                or set(self.pending_requirements) - _OLLAMA_DEFERRED_REQUIREMENTS
            ):
                raise ValueError(
                    "deferred preflight requires only pending Ollama checks"
                )
            if (
                self.mode == RuntimePreflightMode.FULL_STARTUP
                and self.pending_requirements
            ):
                raise ValueError(
                    "full startup preflight cannot have pending requirements"
                )
            if self.service_plan.ollama_reuse_candidate != any(
                item.service_id == ServiceId.OLLAMA and item.state == PortState.OCCUPIED
                for item in self.endpoint_evidence
            ):
                raise ValueError("Ollama reuse candidate must match endpoint evidence")
            for fingerprint in (
                self.evidence_fingerprint,
                self.assessment_fingerprint,
            ):
                if (
                    type(fingerprint) is not str
                    or re.fullmatch(r"[a-f0-9]{64}", fingerprint) is None
                ):
                    raise ValueError(
                        "allowed preflight requires stable evidence fingerprints"
                    )

    @property
    def allowed(self) -> bool:
        return self.mode != RuntimePreflightMode.BLOCKED


@dataclass(frozen=True)
class _RuntimeConfiguration:
    environment: str
    api_public_url: str = field(repr=False)
    dashboard_url: str = field(repr=False)
    cors_origins: tuple[str, ...] = field(repr=False)
    database_url: str = field(repr=False)
    search_backend: str = field(repr=False)
    queue_enabled: bool
    chat_provider: str
    chat_model: str = field(repr=False)
    embedding_provider: str
    embedding_model: str = field(repr=False)
    embedding_dimensions: int
    ollama_base_url: str = field(repr=False)
    ollama_host: str | None = field(repr=False)
    dashboard_api_url: str = field(repr=False)


def _blocked(
    blockers: list[PreflightBlocker],
    *,
    context: ExecutionContext | None = None,
    pending: tuple[str, ...] = (),
    endpoints: tuple[EndpointEvidence, ...] = (),
    fingerprint: str | None = None,
    assessment_fingerprint: str | None = None,
) -> RuntimePreflightResult:
    return RuntimePreflightResult(
        RuntimePreflightMode.BLOCKED,
        tuple(_dedupe_blockers(blockers)),
        pending,
        context,
        None,
        endpoints,
        fingerprint,
        assessment_fingerprint,
    )


def _dedupe_blockers(items: list[PreflightBlocker]) -> list[PreflightBlocker]:
    seen: set[tuple[str, str | None, ServiceId | None]] = set()
    result = []
    for item in items:
        key = (item.code, item.requirement_id, item.service_id)
        if key not in seen:
            seen.add(key)
            result.append(item)
    return result


def _assessment_fingerprint(report: InstallationReadinessReport) -> str:
    payload = {
        "readiness": report.readiness.value,
        "requirements": sorted(
            (item.requirement_id, item.state.value) for item in report.requirements
        ),
        "checks": sorted(
            (
                item.check_id,
                item.status.value,
                item.message_key,
                item.model_name,
                item.probe_failure_reason.value
                if item.probe_failure_reason is not None
                else None,
            )
            for item in report.doctor_checks
        ),
        "facts": None
        if report.configuration_facts is None
        else {
            "state": report.configuration_facts.state.value,
            "chat_provider": report.configuration_facts.chat_provider,
            "chat_model": report.configuration_facts.chat_model,
            "embedding_provider": report.configuration_facts.embedding_provider,
            "embedding_model": report.configuration_facts.embedding_model,
            "embedding_dimension": report.configuration_facts.embedding_dimension,
            "ollama_base_url": report.configuration_facts.ollama_base_url,
        },
    }
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()


def _read_safe_file(path: Path) -> tuple[bytes, str | None]:
    try:
        info = path.lstat()
    except FileNotFoundError:
        return b"", None
    except OSError:
        return b"", "preflight.configuration_unreadable"
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        return b"", "preflight.configuration_unsafe"
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    try:
        descriptor = os.open(path, flags)
        with os.fdopen(descriptor, "rb") as stream:
            opened = os.fstat(stream.fileno())
            if (
                not stat.S_ISREG(opened.st_mode)
                or opened.st_nlink != 1
                or (info.st_dev, info.st_ino) != (opened.st_dev, opened.st_ino)
            ):
                return b"", "preflight.configuration_changed"
            raw = stream.read(1_000_001)
        after = path.lstat()
    except (OSError, UnicodeError):
        return b"", "preflight.configuration_unreadable"
    if len(raw) > 1_000_000:
        return b"", "preflight.configuration_too_large"
    if (info.st_dev, info.st_ino) != (after.st_dev, after.st_ino):
        return b"", "preflight.configuration_changed"
    return raw, None


def _environment_snapshot(
    root: Path, environ: Mapping[str, str]
) -> tuple[_RuntimeConfiguration | None, str, str | None]:
    api_dir = root / "apps" / "api"
    dashboard_dir = root / "apps" / "dashboard"
    if any(item.is_symlink() or not item.is_dir() for item in (api_dir, dashboard_dir)):
        return None, "", "preflight.configuration_unsafe"
    api_bytes, api_error = _read_safe_file(api_dir / ".env")
    dashboard_files: list[tuple[str, bytes]] = []
    for filename in (
        ".env",
        ".env.development",
        ".env.local",
        ".env.development.local",
    ):
        raw, error = _read_safe_file(dashboard_dir / filename)
        if error is not None:
            return None, "", error
        dashboard_files.append((filename, raw))
    if api_error:
        return None, "", api_error
    if environ.get("NODE_ENV", "development") != "development":
        return None, "", "preflight.dashboard_node_env_unsupported"
    try:
        api_values = parse_env_text(api_bytes.decode("utf-8-sig"), environ)
        dashboard_values: dict[str, str] = {}
        dashboard_digest = hashlib.sha256()
        for filename, raw in dashboard_files:
            text = raw.decode("utf-8-sig")
            if re.search(r"\$(?:[A-Za-z_][A-Za-z0-9_]*|\{[^}]*\})", text):
                return None, "", "preflight.dashboard_environment_unverified"
            for line in text.splitlines():
                match = re.match(
                    r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=", line
                )
                if match is None:
                    if re.match(r"^\s*(?:export\s+)?NEXT_PUBLIC_API_URL\b", line):
                        return None, "", "preflight.configuration_invalid"
                    continue
                key = match.group(1)
                if key == "NEXT_PUBLIC_API_URL":
                    parsed = parse_env_text(line, {})
                    if "NEXT_PUBLIC_API_URL" not in parsed:
                        return None, "", "preflight.configuration_invalid"
                    dashboard_values[key] = parsed[key]
            dashboard_digest.update(filename.encode())
            dashboard_digest.update(b"\0")
            dashboard_digest.update(raw)
        for key, value in environ.items():
            if key == "NEXT_PUBLIC_API_URL":
                dashboard_values[key] = value
        values = {
            "ENVIRONMENT": "development",
            "API_PUBLIC_URL": "http://localhost:8000",
            "DASHBOARD_URL": "http://localhost:3000",
            "CORS_ORIGINS": "http://localhost:3000",
            "DATABASE_URL": "sqlite+aiosqlite:///./data/embaid.sqlite",
            "SEARCH_BACKEND": "sqlite_faiss",
            "QUEUE_ENABLED": "true",
            "DEFAULT_CHAT_PROVIDER": "anthropic",
            "DEFAULT_CHAT_MODEL": "claude-sonnet-5",
            "DEFAULT_EMBEDDING_PROVIDER": "openai",
            "DEFAULT_EMBEDDING_MODEL": "text-embedding-3-small",
            "EMBEDDING_DIMENSIONS": "1536",
            "OLLAMA_BASE_URL": "http://localhost:11434",
        }
        values.update({key: api_values[key] for key in values if key in api_values})
        dashboard_api = dashboard_values.get(
            "NEXT_PUBLIC_API_URL", "http://localhost:8000"
        )
        if re.search(r"\$(?:[A-Za-z_][A-Za-z0-9_]*|\{[^}]*\})", dashboard_api):
            return None, "", "preflight.dashboard_environment_unverified"
        queue_text = values["QUEUE_ENABLED"].casefold()
        if queue_text not in {"true", "false", "1", "0", "yes", "no", "on", "off"}:
            raise ValueError
        if values["EMBEDDING_DIMENSIONS"].isdigit():
            dimensions = int(values["EMBEDDING_DIMENSIONS"])
        else:
            raise ValueError
        cors = tuple(
            item.strip() for item in values["CORS_ORIGINS"].split(",") if item.strip()
        )
        config = _RuntimeConfiguration(
            environment=values["ENVIRONMENT"],
            api_public_url=values["API_PUBLIC_URL"],
            dashboard_url=values["DASHBOARD_URL"],
            cors_origins=cors,
            database_url=values["DATABASE_URL"],
            search_backend=values["SEARCH_BACKEND"],
            queue_enabled=queue_text in {"true", "1", "yes", "on"},
            chat_provider=values["DEFAULT_CHAT_PROVIDER"],
            chat_model=values["DEFAULT_CHAT_MODEL"],
            embedding_provider=values["DEFAULT_EMBEDDING_PROVIDER"],
            embedding_model=values["DEFAULT_EMBEDDING_MODEL"],
            embedding_dimensions=dimensions,
            ollama_base_url=values["OLLAMA_BASE_URL"],
            ollama_host=environ.get("OLLAMA_HOST"),
            dashboard_api_url=dashboard_api,
        )
    except (UnicodeError, ValueError, TypeError, RecursionError):
        return None, "", "preflight.configuration_invalid"
    digest = hashlib.sha256()
    digest.update(api_bytes)
    digest.update(b"\0dashboard\0")
    digest.update(dashboard_digest.digest())
    for key in sorted(environ):
        digest.update(key.encode("utf-8", errors="replace"))
        digest.update(b"\0")
        digest.update(environ[key].encode("utf-8", errors="replace"))
        digest.update(b"\0")
    return config, digest.hexdigest(), None


def _loopback_url(url: str) -> tuple[str, str, int] | None:
    normalized, error = validate_loopback_http_url(url)
    if error is not None or normalized is None:
        return None
    parts = urlsplit(url)
    if parts.scheme.lower() != "http" or parts.path not in {"", "/"}:
        return None
    try:
        port = parts.port
    except ValueError:
        return None
    host = parts.hostname
    if host is None or port is None or not 1 <= port <= 65535:
        return None
    try:
        address = ipaddress.ip_address(host)
        bind_host = address.compressed
        if bind_host not in {"127.0.0.1", "::1"}:
            return None
    except ValueError:
        if host.casefold() != "localhost":
            return None
        bind_host = "127.0.0.1"
    return normalized, bind_host, port


def _origin(url: str) -> tuple[str, str, int] | None:
    parsed = _loopback_url(url)
    if parsed is None:
        return None
    normalized, _host, port = parsed
    parts = urlsplit(normalized)
    hostname = parts.hostname
    if hostname is None:
        return None
    return parts.scheme, hostname.casefold(), port


def _configuration_check(
    config: _RuntimeConfiguration,
    report: InstallationReadinessReport,
    mode: RuntimePreflightMode,
) -> tuple[list[PreflightBlocker], dict[str, tuple[str, str, int]]]:
    blockers: list[PreflightBlocker] = []
    endpoints: dict[str, tuple[str, str, int]] = {}
    if config.environment != "development":
        blockers.append(PreflightBlocker("preflight.environment_unsupported"))
    urls = {
        "ollama": config.ollama_base_url,
        "api": config.api_public_url,
        "dashboard": config.dashboard_url,
        "dashboard_api": config.dashboard_api_url,
    }
    for key, url in urls.items():
        parsed = _loopback_url(url)
        if parsed is None:
            blockers.append(PreflightBlocker("preflight.endpoint_unsupported"))
        else:
            endpoints[key] = parsed
    if len(endpoints) != len(urls):
        return blockers, endpoints
    service_endpoints = [endpoints[key] for key in ("ollama", "api", "dashboard")]
    for index, first in enumerate(service_endpoints):
        for second in service_endpoints[index + 1 :]:
            # Treat same-port loopback endpoints as overlapping conservatively.
            if first[2] == second[2]:
                blockers.append(PreflightBlocker("preflight.service_port_collision"))
    if endpoints["api"][0] != endpoints["dashboard_api"][0]:
        blockers.append(PreflightBlocker("preflight.dashboard_api_mismatch"))
    if _origin(config.dashboard_url) is None or _origin(config.api_public_url) is None:
        blockers.append(PreflightBlocker("preflight.endpoint_unsupported"))
    dashboard_origin = _origin(config.dashboard_url)
    cors_origins = tuple(_origin(value) for value in config.cors_origins)
    if (
        not config.cors_origins
        or dashboard_origin not in cors_origins
        or any(item is None for item in cors_origins)
    ):
        blockers.append(PreflightBlocker("preflight.cors_mismatch"))
    try:
        database = urlsplit(config.database_url)
        database_invalid = (
            database.scheme != "sqlite+aiosqlite"
            or database.netloc
            or not database.path
            or database.query
            or database.fragment
        )
    except ValueError:
        database_invalid = True
    if database_invalid:
        blockers.append(PreflightBlocker("preflight.database_unsupported"))
    if config.search_backend != "sqlite_faiss":
        blockers.append(PreflightBlocker("preflight.search_unsupported"))
    if config.queue_enabled:
        blockers.append(PreflightBlocker("preflight.queue_unsupported"))
    if config.chat_provider != "ollama" or config.embedding_provider != "ollama":
        blockers.append(PreflightBlocker("preflight.provider_unsupported"))
    if (
        not _SAFE_MODEL.fullmatch(config.chat_model)
        or not _SAFE_MODEL.fullmatch(config.embedding_model)
        or config.embedding_dimensions <= 0
    ):
        blockers.append(PreflightBlocker("preflight.model_configuration_invalid"))
    facts = report.configuration_facts
    if facts is None:
        blockers.append(PreflightBlocker("preflight.configuration_evidence_missing"))
    elif (
        facts.jwt_secret_validated is not True
        or facts.chat_provider != config.chat_provider
        or facts.embedding_provider != config.embedding_provider
        or facts.chat_model != config.chat_model
        or facts.embedding_model != config.embedding_model
        or facts.embedding_dimension != config.embedding_dimensions
        or facts.ollama_base_url != config.ollama_base_url
    ):
        blockers.append(PreflightBlocker("preflight.configuration_evidence_mismatch"))
    ollama = endpoints["ollama"]
    if config.ollama_host is not None and not _ollama_host_matches(
        config.ollama_host, ollama
    ):
        blockers.append(PreflightBlocker("preflight.ollama_bind_mismatch"))
    check_map = {item.check_id: item for item in report.doctor_checks}
    requirement_map = {item.requirement_id: item.state for item in report.requirements}
    service_check = check_map.get("ollama.service")
    if mode == RuntimePreflightMode.OLLAMA_DEFERRED:
        if (
            requirement_map.get("ollama.models_available")
            != RequirementState.UNVERIFIED
            or service_check is None
            or service_check.status != Status.WARNING
            or service_check.message_key != "ollama.service.unreachable"
        ):
            blockers.append(
                PreflightBlocker(
                    "preflight.ollama_service_evidence_mismatch",
                    "ollama.models_available",
                )
            )
    elif (
        requirement_map.get("ollama.models_available") != RequirementState.SATISFIED
        or service_check is None
        or service_check.status != Status.PASS
    ):
        blockers.append(
            PreflightBlocker(
                "preflight.ollama_service_evidence_mismatch",
                "ollama.models_available",
            )
        )
    for check_id, model in (
        ("ollama.chat_model", config.chat_model),
        ("ollama.embedding_model", config.embedding_model),
    ):
        check = check_map.get(check_id)
        requirement_id = f"ollama.{check_id.split('.')[-1]}"
        deferred_evidence = (
            mode == RuntimePreflightMode.OLLAMA_DEFERRED
            and requirement_map.get(requirement_id) == RequirementState.UNVERIFIED
            and check is not None
            and check.status == Status.SKIPPED
            and check.message_key == "ollama.model.service_unavailable"
            and check.model_name is not None
        )
        full_evidence = (
            mode == RuntimePreflightMode.FULL_STARTUP
            and requirement_map.get(requirement_id) == RequirementState.SATISFIED
            and check is not None
            and check.status == Status.PASS
        )
        if (
            check is None
            or not (deferred_evidence or full_evidence)
            or check.model_name is None
            or _canonical_model(check.model_name) != _canonical_model(model)
        ):
            blockers.append(
                PreflightBlocker(
                    "preflight.model_evidence_mismatch",
                    f"ollama.{check_id.split('.')[-1]}",
                )
            )
    provider_check = check_map.get("config.provider")
    if provider_check is None or provider_check.status != Status.PASS:
        blockers.append(PreflightBlocker("preflight.provider_evidence_missing"))
    return blockers, endpoints


def _canonical_model(value: str) -> str:
    return value.casefold().removesuffix(":latest")


def _dashboard_entrypoint_supported(root: Path) -> bool:
    raw, error = _read_safe_file(root / "apps" / "dashboard" / "package.json")
    if error is not None:
        return False
    try:
        package = json.loads(raw)
        return (
            isinstance(package, dict)
            and package.get("name") == "@embaid/dashboard"
            and package.get("scripts", {}).get("dev") == "next dev"
        )
    except (json.JSONDecodeError, TypeError, AttributeError):
        return False


def _default_platform() -> tuple[str, str]:
    return platform.system(), platform.machine().casefold()


def _path_state(path: Path | None) -> ExecutableState:
    if path is None:
        return ExecutableState.MISSING
    if not path.is_absolute():
        return ExecutableState.ERROR
    try:
        info = path.lstat()
        target = path.resolve(strict=True)
        target_info = target.stat()
    except FileNotFoundError:
        return ExecutableState.MISSING
    except OSError:
        return ExecutableState.ERROR
    if (
        not (stat.S_ISREG(info.st_mode) or stat.S_ISLNK(info.st_mode))
        or not stat.S_ISREG(target_info.st_mode)
        or not os.access(path, os.X_OK)
    ):
        return ExecutableState.ERROR
    return ExecutableState.VERIFIED


def _run_version(
    name: str,
    path: Path,
    context: ExecutionContext,
    *,
    node: Path | None = None,
) -> tuple[ExecutableState, str]:
    state = _path_state(path)
    if state != ExecutableState.VERIFIED:
        return state, ""
    if name == "ollama":
        check = check_installation_in_context(
            True, context.subprocess_environment(), path
        )
        if check.status == Status.PASS and check.detected_version:
            return ExecutableState.VERIFIED, check.detected_version
        return (
            ExecutableState.ERROR
            if check.status == Status.ERROR
            else ExecutableState.UNVERIFIED,
            "",
        )
    command = [str(path), "--version"]
    if name == "pnpm":
        if node is None or _path_state(node) != ExecutableState.VERIFIED:
            return ExecutableState.ERROR, ""
        if not is_pnpm_javascript_entrypoint(path):
            return ExecutableState.ERROR, ""
        command = [str(node), str(path), "--version"]
    result = run_command(
        command,
        timeout=3,
        cwd=context.repo_root,
        env=context.subprocess_environment(),
    )
    if result.error or result.timed_out or result.returncode != 0:
        return ExecutableState.ERROR, ""
    output_lines = tuple(
        line.strip()
        for stream in (result.stdout, result.stderr)
        for line in stream.splitlines()
        if line.strip()
    )
    version_text = next(
        (candidate for line in output_lines if (candidate := _reported_version(line))),
        None,
    )
    if version_text is None:
        return ExecutableState.UNVERIFIED, ""
    output = version_text
    version = parse_version(version_text)
    if name == "node":
        try:
            node_requirement = read_repository_requirements(context.repo_root).node
        except (OSError, UnicodeError, ValueError, TypeError):
            return ExecutableState.ERROR, ""
        requirement_match = _NODE_MINIMUM.fullmatch(node_requirement)
        if requirement_match is None:
            return ExecutableState.ERROR, ""
        required_node = requirement_match.group(1)
        compatible = at_least(version_text, required_node)
        return (
            (ExecutableState.VERIFIED, output)
            if version is not None and compatible is True
            else (ExecutableState.UNVERIFIED, "")
        )
    if name == "pnpm":
        try:
            expected = read_repository_requirements(context.repo_root).pnpm
        except (OSError, UnicodeError, ValueError, TypeError):
            return ExecutableState.ERROR, ""
        expected_version = parse_version(expected)
        return (
            (ExecutableState.VERIFIED, output)
            if version is not None
            and version == expected_version
            and not is_prerelease(version_text)
            else (ExecutableState.UNVERIFIED, "")
        )
    return ExecutableState.ERROR, ""


def _reported_version(output: str) -> str | None:
    match = _VERSION_OUTPUT.fullmatch(output)
    return match.group(1) if match is not None else None


def _verify_api_python(context: ExecutionContext) -> ExecutableState:
    executable = context.api_python_path
    if executable is None:
        return ExecutableState.MISSING
    root = context.repo_root
    expected_venv = root / "apps" / "api" / ".venv"
    venv = context.api_venv_path or expected_venv
    if venv != expected_venv or _path_state(executable) != ExecutableState.VERIFIED:
        return ExecutableState.ERROR
    try:
        from setup_cli.deployments.local import _api_venv_python

        if _api_venv_python(root, executable, venv) != executable:
            return ExecutableState.ERROR
    except (OSError, ValueError):
        return ExecutableState.ERROR
    script = (
        "import importlib.util,json,sys; "
        "print(json.dumps({'executable':sys.executable,'prefix':sys.prefix,"
        "'version':list(sys.version_info[:3]),'uvicorn':importlib.util.find_spec('uvicorn') is not None}))"
    )
    result = run_command(
        [str(executable), "-c", script],
        timeout=4,
        cwd=root / "apps" / "api",
        env=context.subprocess_environment(),
    )
    if result.error or result.timed_out or result.returncode != 0:
        return ExecutableState.ERROR
    try:
        info = json.loads(result.stdout)
        prefix = Path(info["prefix"]).resolve(strict=True)
        actual = Path(info["executable"]).resolve(strict=True)
        selected = executable.resolve(strict=True)
        version = tuple(info["version"])
        try:
            required_python = parse_version(
                read_repository_requirements(root).python.removeprefix(">=").strip()
            )
        except (OSError, UnicodeError, ValueError, TypeError):
            return ExecutableState.ERROR
        valid = (
            prefix == venv.resolve(strict=True)
            and actual == selected
            and required_python is not None
            and version >= required_python
            and info["uvicorn"] is True
        )
    except (OSError, ValueError, TypeError, KeyError, json.JSONDecodeError):
        return ExecutableState.ERROR
    return ExecutableState.VERIFIED if valid else ExecutableState.UNVERIFIED


def _port_state(endpoint: str) -> PortState:
    normalized, error = validate_loopback_http_url(endpoint)
    if error or normalized is None:
        return PortState.UNKNOWN
    parts = urlsplit(normalized)
    host = parts.hostname
    if host is None:
        return PortState.UNKNOWN
    try:
        port = parts.port or (443 if parts.scheme == "https" else 80)
        addresses = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except (OSError, ValueError):
        return PortState.UNKNOWN
    other_loopback = "::1" if host == "127.0.0.1" else "127.0.0.1"
    try:
        addresses.extend(
            socket.getaddrinfo(other_loopback, port, type=socket.SOCK_STREAM)
        )
    except OSError:
        pass
    if not addresses:
        return PortState.UNKNOWN
    reuse_time_wait: bool | None = None
    available = False
    for family, socktype, proto, _canonname, sockaddr in addresses:
        try:
            with socket.socket(family, socktype, proto) as probe:
                probe.settimeout(0.35)
                result = probe.connect_ex(sockaddr)
        except (OSError, AttributeError):
            return PortState.UNKNOWN
        if result == 0:
            return PortState.OCCUPIED
        if result not in {errno.ECONNREFUSED, 10061}:
            return PortState.UNKNOWN
        if reuse_time_wait is None:
            try:
                system, architecture = _default_platform()
            except Exception:  # noqa: BLE001 - unknown platform fails closed
                return PortState.UNKNOWN
            reuse_time_wait = system == "Darwin" and architecture.casefold() in {
                "arm64",
                "aarch64",
            }
        try:
            with socket.socket(family, socktype, proto) as binder:
                if reuse_time_wait:
                    try:
                        binder.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                    except (OSError, AttributeError):
                        return PortState.UNKNOWN
                try:
                    binder.bind(sockaddr)
                except OSError as error:
                    if error.errno in {errno.EADDRINUSE, 10048}:
                        return PortState.OCCUPIED
                    return PortState.UNKNOWN
            available = True
        except (OSError, AttributeError):
            return PortState.UNKNOWN
    return PortState.AVAILABLE if available else PortState.UNKNOWN


def _endpoint_port(endpoint: str) -> int:
    try:
        port = urlsplit(endpoint).port
    except ValueError:
        raise ValueError("endpoint port is invalid") from None
    if port is None or not 1 <= port <= 65535:
        raise ValueError("endpoint must have an explicit valid port")
    return port


def _ollama_host_value(host: str, port: int) -> str:
    return f"[{host}]:{port}" if ":" in host else f"{host}:{port}"


def _ollama_host_matches(value: str, endpoint: tuple[str, str, int]) -> bool:
    if type(value) is not str or "://" in value:
        return False
    parsed = _loopback_url(f"http://{value}")
    return parsed is not None and parsed[1:] == endpoint[1:]


def _input_fingerprint(
    context: ExecutionContext,
    configuration_fingerprint: str,
) -> str:
    digest = hashlib.sha256(configuration_fingerprint.encode())
    for path in (
        context.node_path,
        context.pnpm_path,
        context.api_python_path,
        context.ollama_path,
        context.api_venv_path,
        context.api_base_python_path,
        context.repo_root / "apps" / "api",
        context.repo_root / "apps" / "dashboard",
        context.repo_root / ".nvmrc",
        context.repo_root / "package.json",
        context.repo_root / "apps" / "api" / "pyproject.toml",
        context.repo_root / "apps" / "dashboard" / "package.json",
        context.repo_root,
    ):
        if path is None:
            digest.update(b"<none>")
            continue
        try:
            info = path.lstat()
            target = path.resolve(strict=True)
            target_info = target.stat()
            if stat.S_ISDIR(target_info.st_mode):
                link_stamp = (
                    f"{info.st_dev}:{info.st_ino}:{stat.S_IFMT(info.st_mode)}:"
                    f"{stat.S_IMODE(info.st_mode)}"
                )
                if stat.S_ISLNK(info.st_mode):
                    link_stamp += f":{info.st_mtime_ns}"
                stamp = (
                    f"directory|{path}|{target}|{link_stamp}|"
                    f"{target_info.st_dev}:{target_info.st_ino}:"
                    f"{stat.S_IFMT(target_info.st_mode)}:"
                    f"{stat.S_IMODE(target_info.st_mode)}"
                )
            else:
                stamp = (
                    f"file|{path}|{target}|{info.st_dev}:{info.st_ino}:"
                    f"{stat.S_IFMT(info.st_mode)}:{stat.S_IMODE(info.st_mode)}:"
                    f"{info.st_mtime_ns}|{target_info.st_dev}:{target_info.st_ino}:"
                    f"{stat.S_IFMT(target_info.st_mode)}:{stat.S_IMODE(target_info.st_mode)}:"
                    f"{target_info.st_size}:{target_info.st_mtime_ns}"
                )
            digest.update(stamp.encode())
        except OSError:
            digest.update(f"{path}|missing".encode())
    return digest.hexdigest()


def _readiness_gate(
    report: InstallationReadinessReport,
    context: ExecutionContext,
) -> tuple[list[PreflightBlocker], RuntimePreflightMode | None, tuple[str, ...]]:
    blockers: list[PreflightBlocker] = []
    if report.execution_context is not context:
        return [PreflightBlocker("preflight.context_mismatch")], None, ()
    try:
        verified_root = repository_root(context.repo_root)
    except Exception:  # noqa: BLE001 - root parser errors may include local paths
        return [PreflightBlocker("preflight.repository_invalid")], None, ()
    try:
        context_root = context.repo_root.resolve(strict=True)
    except OSError:
        return [PreflightBlocker("preflight.repository_invalid")], None, ()
    if verified_root != context_root:
        return [PreflightBlocker("preflight.repository_mismatch")], None, ()
    requirements = {item.requirement_id: item.state for item in report.requirements}
    if set(requirements) != REQUIRED_REQUIREMENT_IDS:
        return [PreflightBlocker("preflight.requirements_incomplete")], None, ()
    if requirements.get("repository.identity") != RequirementState.SATISFIED:
        return (
            [
                PreflightBlocker(
                    "preflight.repository_unverified", "repository.identity"
                )
            ],
            None,
            (),
        )
    if report.readiness == InstallationReadiness.NOT_READY:
        blockers.extend(
            PreflightBlocker("preflight.installation_missing", key)
            for key, state in requirements.items()
            if state == RequirementState.MISSING
        )
        return (
            blockers or [PreflightBlocker("preflight.installation_not_ready")],
            None,
            (),
        )
    if report.readiness == InstallationReadiness.ERROR:
        blockers.extend(
            PreflightBlocker("preflight.installation_error", key)
            for key, state in requirements.items()
            if state == RequirementState.ERROR
        )
        return blockers or [PreflightBlocker("preflight.installation_error")], None, ()
    unverified = tuple(
        sorted(
            key
            for key, state in requirements.items()
            if state == RequirementState.UNVERIFIED
        )
    )
    if report.readiness == InstallationReadiness.UNVERIFIED:
        if not unverified or set(unverified) - _OLLAMA_DEFERRED_REQUIREMENTS:
            return (
                [
                    PreflightBlocker("preflight.installation_unverified", key)
                    for key in unverified
                ]
                or [PreflightBlocker("preflight.installation_unverified")],
                None,
                unverified,
            )
        if any(
            state != RequirementState.SATISFIED
            for key, state in requirements.items()
            if key not in _OLLAMA_DEFERRED_REQUIREMENTS
        ):
            return (
                [PreflightBlocker("preflight.non_ollama_requirement_unverified")],
                None,
                unverified,
            )
        if requirements.get("ollama.installed") != RequirementState.SATISFIED:
            return (
                [
                    PreflightBlocker(
                        "preflight.ollama_not_installed", "ollama.installed"
                    )
                ],
                None,
                unverified,
            )
        return blockers, RuntimePreflightMode.OLLAMA_DEFERRED, unverified
    if report.readiness != InstallationReadiness.READY or any(
        state != RequirementState.SATISFIED for state in requirements.values()
    ):
        return [PreflightBlocker("preflight.readiness_inconsistent")], None, unverified
    return blockers, RuntimePreflightMode.FULL_STARTUP, ()


def evaluate_runtime_preflight(
    context: ExecutionContext,
    installation_report: InstallationReadinessReport,
    *,
    environ: Mapping[str, str] | None = None,
    platform_probe: Callable[[], tuple[str, str]] = _default_platform,
    executable_probe: Callable[[str, Path, ExecutionContext], ExecutableState]
    | None = None,
    port_probe: Callable[[str], PortState] = _port_state,
) -> RuntimePreflightResult:
    """Validate current local deployment evidence without changing or starting anything.

    A returned plan is a snapshot, not an authorization that remains valid forever.
    Call :func:`revalidate_runtime_preflight` immediately before process startup.
    """
    return _evaluate_runtime_preflight(
        context,
        installation_report,
        environ=environ,
        platform_probe=platform_probe,
        executable_probe=executable_probe,
        port_probe=port_probe,
    )


def _evaluate_session_runtime_preflight(
    context: ExecutionContext,
    installation_report: InstallationReadinessReport,
    *,
    session_id: str,
    owned_endpoints: Mapping[ServiceId, EndpointEvidence],
    environ: Mapping[str, str] | None = None,
    platform_probe: Callable[[], tuple[str, str]] = _default_platform,
    executable_probe: Callable[[str, Path, ExecutionContext], ExecutableState]
    | None = None,
    port_probe: Callable[[str], PortState] = _port_state,
) -> RuntimePreflightResult:
    """Internal path for already registry/listener-verified session evidence.

    Callers must verify every handle against the same adapter registry and
    inspect the live listener immediately before invoking this helper.
    """
    if type(session_id) is not str or not session_id.strip():
        return _blocked([PreflightBlocker("preflight.session_invalid")])
    if any(
        evidence.owner_session_id != session_id
        or evidence.owner_handle is None
        or evidence.owner_handle.session_id != session_id
        for evidence in owned_endpoints.values()
    ):
        return _blocked([PreflightBlocker("preflight.owned_endpoint_session_mismatch")])
    return _evaluate_runtime_preflight(
        context,
        installation_report,
        environ=environ,
        platform_probe=platform_probe,
        executable_probe=executable_probe,
        port_probe=port_probe,
        owned_endpoints=owned_endpoints,
    )


def _evaluate_runtime_preflight(
    context: ExecutionContext,
    installation_report: InstallationReadinessReport,
    *,
    environ: Mapping[str, str] | None = None,
    platform_probe: Callable[[], tuple[str, str]] = _default_platform,
    executable_probe: Callable[[str, Path, ExecutionContext], ExecutableState]
    | None = None,
    port_probe: Callable[[str], PortState] = _port_state,
    owned_endpoints: Mapping[ServiceId, EndpointEvidence] | None = None,
) -> RuntimePreflightResult:
    if not isinstance(context, ExecutionContext):
        raise TypeError("context must be an ExecutionContext")
    if not isinstance(installation_report, InstallationReadinessReport):
        raise TypeError("installation_report must be an InstallationReadinessReport")
    gate, mode, pending = _readiness_gate(installation_report, context)
    if gate:
        return _blocked(gate, context=context, pending=pending)
    try:
        system, architecture = platform_probe()
    except Exception:  # noqa: BLE001
        return _blocked(
            [PreflightBlocker("preflight.platform_unknown")], context=context
        )
    if system != "Darwin" or architecture.casefold() not in {"arm64", "aarch64"}:
        return _blocked(
            [PreflightBlocker("preflight.platform_unsupported")], context=context
        )

    process_environment = dict(os.environ if environ is None else environ)
    config, config_fingerprint, config_error = _environment_snapshot(
        context.repo_root, process_environment
    )
    if config_error or config is None:
        return _blocked(
            [PreflightBlocker(config_error or "preflight.configuration_invalid")],
            context=context,
            pending=pending,
        )
    blockers, endpoints = _configuration_check(config, installation_report, mode)
    if not _dashboard_entrypoint_supported(context.repo_root):
        blockers.append(PreflightBlocker("preflight.dashboard_entrypoint_unsupported"))
    try:
        inspection = ConfigurationManager(
            context, process_environment
        ).inspect_effective_environment()
    except Exception:  # noqa: BLE001 - keep configuration details private
        inspection = None
    if (
        inspection is None
        or inspection.state != ConfigState.VALID
        or inspection.facts.jwt_secret_validated is not True
    ):
        blockers.append(PreflightBlocker("preflight.api_configuration_invalid"))
    elif (
        inspection.facts.chat_provider != config.chat_provider
        or inspection.facts.embedding_provider != config.embedding_provider
        or inspection.facts.chat_model != config.chat_model
        or inspection.facts.embedding_model != config.embedding_model
        or inspection.facts.embedding_dimension != config.embedding_dimensions
        or inspection.facts.ollama_base_url != config.ollama_base_url
    ):
        blockers.append(PreflightBlocker("preflight.configuration_evidence_mismatch"))
    latest_config, latest_fingerprint, latest_error = _environment_snapshot(
        context.repo_root, process_environment
    )
    if (
        latest_error is not None
        or latest_config != config
        or latest_fingerprint != config_fingerprint
    ):
        blockers.append(PreflightBlocker("preflight.configuration_changed"))

    api_dir = context.repo_root / "apps" / "api"
    try:
        if not api_dir.resolve(strict=True).is_relative_to(
            context.repo_root.resolve(strict=True)
        ):
            blockers.append(PreflightBlocker("preflight.cwd_unsafe"))
    except OSError:
        blockers.append(PreflightBlocker("preflight.cwd_missing"))
    tool_specs = (
        ("node", context.node_path),
        ("pnpm", context.pnpm_path),
        ("api_python", context.api_python_path),
        ("ollama", context.ollama_path),
    )
    if executable_probe is None:

        def verify(name: str, path: Path, ctx: ExecutionContext) -> ExecutableState:
            if name == "api_python":
                return _verify_api_python(ctx)
            return _run_version(
                name,
                path,
                ctx,
                node=ctx.node_path if name == "pnpm" else None,
            )[0]
    else:
        verify = executable_probe
    expected_venv = context.repo_root / "apps" / "api" / ".venv"
    try:
        from setup_cli.deployments.local import _api_venv_python

        api_python_matches_venv = (
            context.api_venv_path in {None, expected_venv}
            and context.api_python_path is not None
            and _api_venv_python(
                context.repo_root,
                context.api_python_path,
                context.api_venv_path,
            )
            == context.api_python_path
        )
    except (OSError, ValueError):
        api_python_matches_venv = False
    if not api_python_matches_venv:
        blockers.append(PreflightBlocker("preflight.api_python_mismatch"))
    initial_input_fingerprint = _input_fingerprint(context, config_fingerprint)
    for name, path in tool_specs:
        if path is None:
            blockers.append(PreflightBlocker("preflight.executable_missing"))
            continue
        try:
            state = verify(name, path, context)
        except Exception:  # noqa: BLE001
            state = ExecutableState.ERROR
        if state != ExecutableState.VERIFIED:
            code = (
                "preflight.executable_missing"
                if state == ExecutableState.MISSING
                else "preflight.executable_unverified"
                if state == ExecutableState.UNVERIFIED
                else "preflight.executable_error"
            )
            blockers.append(PreflightBlocker(code))

    endpoint_evidence: list[EndpointEvidence] = []
    trusted_owned = {} if owned_endpoints is None else dict(owned_endpoints)
    if any(
        key != evidence.service_id or evidence.state != PortState.SESSION_OWNED
        for key, evidence in trusted_owned.items()
    ):
        return _blocked(
            [PreflightBlocker("preflight.owned_endpoint_evidence_invalid")],
            context=context,
            pending=pending,
        )
    if not blockers:
        for service_id, name in (
            (ServiceId.OLLAMA, "ollama"),
            (ServiceId.BACKEND_API, "api"),
            (ServiceId.DASHBOARD, "dashboard"),
        ):
            url, _host, _port = endpoints[name]
            try:
                state = port_probe(url)
            except Exception:  # noqa: BLE001
                state = PortState.UNKNOWN
            if state == PortState.SESSION_OWNED:
                state = PortState.UNKNOWN
            owned = trusted_owned.get(service_id)
            if owned is not None:
                if (
                    owned.endpoint != url
                    or owned.owner_handle is None
                    or owned.owner_handle.service_id != service_id
                    or owned.owner_handle.session_id != owned.owner_session_id
                    or owned.owner_handle.ownership != ServiceOwnership.OWNED
                ):
                    blockers.append(
                        PreflightBlocker(
                            "preflight.owned_endpoint_evidence_invalid",
                            service_id=service_id,
                        )
                    )
                    endpoint_evidence.append(
                        EndpointEvidence(service_id, url, state, "port.owned_mismatch")
                    )
                    continue
                if state != PortState.OCCUPIED:
                    blockers.append(
                        PreflightBlocker(
                            "preflight.owned_listener_disappeared",
                            service_id=service_id,
                        )
                    )
                    endpoint_evidence.append(
                        EndpointEvidence(
                            service_id, url, state, "port.owned_disappeared"
                        )
                    )
                    continue
                endpoint_evidence.append(owned)
                continue
            reason = {
                PortState.AVAILABLE: "port.available",
                PortState.OCCUPIED: "port.occupied",
                PortState.SESSION_OWNED: "port.session_owned",
                PortState.UNKNOWN: "port.unknown",
            }[state]
            endpoint_evidence.append(EndpointEvidence(service_id, url, state, reason))
            if state == PortState.UNKNOWN:
                blockers.append(
                    PreflightBlocker("preflight.port_unknown", service_id=service_id)
                )
            elif state == PortState.OCCUPIED and service_id != ServiceId.OLLAMA:
                blockers.append(
                    PreflightBlocker("preflight.port_conflict", service_id=service_id)
                )

    latest_config, latest_fingerprint, latest_error = _environment_snapshot(
        context.repo_root, process_environment
    )
    if (
        latest_error is not None
        or latest_config != config
        or latest_fingerprint != config_fingerprint
    ):
        blockers.append(PreflightBlocker("preflight.configuration_changed"))
    assessment_fingerprint = _assessment_fingerprint(installation_report)
    input_fingerprint = _input_fingerprint(context, config_fingerprint)
    if input_fingerprint != initial_input_fingerprint:
        blockers.append(PreflightBlocker("preflight.launch_inputs_changed"))
    if blockers:
        return _blocked(
            blockers,
            context=context,
            pending=pending,
            endpoints=tuple(endpoint_evidence),
            fingerprint=input_fingerprint,
            assessment_fingerprint=assessment_fingerprint,
        )

    selected_mode = mode or RuntimePreflightMode.FULL_STARTUP
    allowed = (
        (ServiceId.OLLAMA,)
        if selected_mode == RuntimePreflightMode.OLLAMA_DEFERRED
        else _ALL_SERVICES
    )
    specs = _build_specs(context, config, endpoints)
    plan = RuntimeServicePlan(
        services=specs,
        execution_context=context,
        mode=selected_mode,
        authorized_services=allowed,
        ollama_reuse_candidate=any(
            item.service_id == ServiceId.OLLAMA and item.state == PortState.OCCUPIED
            for item in endpoint_evidence
        ),
        ollama_endpoint=endpoints["ollama"][0],
        ollama_bind_host=endpoints["ollama"][1],
        ollama_bind_port=endpoints["ollama"][2],
        ollama_host_environment=_ollama_host_value(
            endpoints["ollama"][1], endpoints["ollama"][2]
        ),
        api_endpoint=endpoints["api"][0],
        dashboard_endpoint=endpoints["dashboard"][0],
        api_bind_host=endpoints["api"][1],
        dashboard_bind_host=endpoints["dashboard"][1],
    )
    return RuntimePreflightResult(
        selected_mode,
        (),
        pending,
        context,
        plan,
        tuple(endpoint_evidence),
        input_fingerprint,
        assessment_fingerprint,
    )


def _build_specs(
    context: ExecutionContext,
    config: _RuntimeConfiguration,
    endpoints: Mapping[str, tuple[str, str, int]],
) -> tuple[ServiceSpec, ...]:
    root = context.repo_root
    ollama, api, dashboard = (endpoints[key] for key in ("ollama", "api", "dashboard"))
    api_command = (
        str(context.api_python_path),
        "-m",
        "uvicorn",
        "src.main:app",
        "--host",
        api[1],
        "--port",
        str(api[2]),
    )
    dashboard_command = (
        str(context.node_path),
        str(context.pnpm_path),
        "--filter",
        "@embaid/dashboard",
        "exec",
        "next",
        "dev",
        "--hostname",
        dashboard[1],
        "--port",
        str(dashboard[2]),
    )
    return (
        ServiceSpec(
            ServiceId.OLLAMA,
            (str(context.ollama_path), "serve"),
            root,
            endpoint=ollama[0],
            execution_context=context,
        ),
        ServiceSpec(
            ServiceId.BACKEND_API,
            api_command,
            root / "apps" / "api",
            endpoint=api[0],
            dependencies=(ServiceId.OLLAMA,),
            execution_context=context,
        ),
        ServiceSpec(
            ServiceId.DASHBOARD,
            dashboard_command,
            root,
            endpoint=dashboard[0],
            dependencies=(ServiceId.BACKEND_API,),
            execution_context=context,
        ),
    )


def revalidate_runtime_preflight(
    previous: RuntimePreflightResult,
    context: ExecutionContext,
    installation_report: InstallationReadinessReport,
    **kwargs,
) -> RuntimePreflightResult:
    """Re-run preflight immediately before startup; snapshots are not permanent grants.

    A deferred Ollama result may advance to full startup only from a new READY
    assessment and a complete fresh preflight. The expected assessment and
    Ollama port evidence may change during that transition; configuration,
    executable selection, and API/Dashboard evidence remain bound to this run.
    The eventual adapter must still recheck executable, cwd, environment, and
    endpoint immediately before spawning each process.
    """
    if (
        not isinstance(previous, RuntimePreflightResult)
        or not previous.allowed
        or previous.execution_context is not context
    ):
        return _blocked([PreflightBlocker("preflight.revalidation_context_invalid")])
    fresh = evaluate_runtime_preflight(context, installation_report, **kwargs)
    if not fresh.allowed:
        return fresh
    deferred_to_full = (
        previous.mode == RuntimePreflightMode.OLLAMA_DEFERRED
        and fresh.mode == RuntimePreflightMode.FULL_STARTUP
    )
    if deferred_to_full:
        old_by_service = {item.service_id: item for item in previous.endpoint_evidence}
        fresh_by_service = {item.service_id: item for item in fresh.endpoint_evidence}
        stable_non_ollama = all(
            old_by_service[key].endpoint == fresh_by_service[key].endpoint
            and old_by_service[key].state == fresh_by_service[key].state
            for key in (ServiceId.BACKEND_API, ServiceId.DASHBOARD)
        )
        ollama_endpoint_stable = (
            old_by_service[ServiceId.OLLAMA].endpoint
            == fresh_by_service[ServiceId.OLLAMA].endpoint
        )
        if (
            fresh.evidence_fingerprint != previous.evidence_fingerprint
            or not stable_non_ollama
            or not ollama_endpoint_stable
        ):
            return _blocked(
                [PreflightBlocker("preflight.evidence_changed")],
                context=context,
                endpoints=fresh.endpoint_evidence,
                fingerprint=fresh.evidence_fingerprint,
                assessment_fingerprint=fresh.assessment_fingerprint,
            )
        return fresh
    if (
        fresh.evidence_fingerprint != previous.evidence_fingerprint
        or fresh.assessment_fingerprint != previous.assessment_fingerprint
        or fresh.endpoint_evidence != previous.endpoint_evidence
    ):
        return _blocked(
            [PreflightBlocker("preflight.evidence_changed")],
            context=context,
            pending=fresh.pending_requirements,
            endpoints=fresh.endpoint_evidence,
            fingerprint=fresh.evidence_fingerprint,
            assessment_fingerprint=fresh.assessment_fingerprint,
        )
    return fresh
