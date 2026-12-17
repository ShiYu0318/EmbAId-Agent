import errno
import json
import os
import platform
import selectors
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from setup_cli.core.http import validate_loopback_http_url
from setup_cli.core.models import CheckResult, Status
from setup_cli.installation.context import ExecutionContext
from setup_cli.installation.ollama import OllamaHTTPClient, OllamaResponse
from setup_cli.installation.planner import ConfigurationFacts, ConfigurationState
from setup_cli.runtime.macos import (
    CleanupFailure,
    MacOSRuntimeAdapter,
    SessionCleanupReport,
)
from setup_cli.runtime.models import (
    InstallationReadiness,
    ProcessIdentityEvidence,
    ServiceHandle,
    ServiceId,
    ServiceOwnership,
    ServiceResult,
    ServiceResultStatus,
    ServiceState,
)
from setup_cli.runtime.preflight import (
    EndpointEvidence,
    ExecutableState,
    PortState,
    RuntimePreflightMode,
    _evaluate_session_runtime_preflight,
    _port_state,
    evaluate_runtime_preflight,
)
from setup_cli.runtime.readiness import (
    REQUIRED_REQUIREMENT_IDS,
    InstallationReadinessReport,
    RequirementResult,
    RequirementState,
)
from setup_cli.runtime.services import (
    ListenerEvidence,
    ListenerInspector,
    RuntimeServiceCoordinator,
    ServiceIntegrationReport,
    TrustedServicePreflightRevalidator,
    _http_health_probe,
    _OllamaDimensionEvidence,
)
from setup_cli.runtime.session import (
    RuntimeSessionController,
    SessionPhase,
)


class _Fixture:
    def __init__(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name) / "repo with spaces"
        for relative in (
            "apps/api",
            "apps/dashboard",
            "apps/widget",
            "tools/setup_cli",
        ):
            (self.root / relative).mkdir(parents=True, exist_ok=True)
        (self.root / "package.json").write_text(
            json.dumps(
                {
                    "name": "embaid-agent",
                    "packageManager": "pnpm@10.33.0",
                    "engines": {"node": ">=20"},
                }
            ),
            encoding="utf-8",
        )
        (self.root / ".nvmrc").write_text("22\n", encoding="utf-8")
        (self.root / "apps/api/pyproject.toml").write_text(
            '[project]\nname="embaid-api"\nrequires-python=">=3.13"\n',
            encoding="utf-8",
        )
        (self.root / "apps/dashboard/package.json").write_text(
            json.dumps({"name": "@embaid/dashboard", "scripts": {"dev": "next dev"}}),
            encoding="utf-8",
        )
        (self.root / "tools/setup_cli/pyproject.toml").write_text(
            '[project]\nname="embaid-environment-doctor"\n', encoding="utf-8"
        )
        venv = self.root / "apps/api/.venv"
        venv.mkdir()
        (venv / "pyvenv.cfg").write_text("home = /fixture/python\n", encoding="utf-8")
        self.context = ExecutionContext(
            self.root,
            node_path=self._executable(self.root / ".runtime/node"),
            pnpm_path=self._executable(self.root / ".runtime/pnpm.cjs"),
            uv_path=self._executable(self.root / ".runtime/uv"),
            api_base_python_path=self._executable(self.root / ".runtime/base-python"),
            api_base_python_identity="fixture-api-base-identity",
            api_python_path=self._executable(
                venv / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
            ),
            ollama_path=self._executable(self.root / ".runtime/ollama"),
            api_venv_path=venv,
        )
        self.environment = {
            "API_PUBLIC_URL": "http://localhost:8000",
            "DASHBOARD_URL": "http://localhost:3000",
            "CORS_ORIGINS": "http://localhost:3000",
            "DATABASE_URL": "sqlite+aiosqlite:///./data/embaid.sqlite",
            "SEARCH_BACKEND": "sqlite_faiss",
            "QUEUE_ENABLED": "false",
            "DEFAULT_CHAT_PROVIDER": "ollama",
            "DEFAULT_CHAT_MODEL": "llama3",
            "DEFAULT_EMBEDDING_PROVIDER": "ollama",
            "DEFAULT_EMBEDDING_MODEL": "nomic-embed-text",
            "EMBEDDING_DIMENSIONS": "768",
            "OLLAMA_BASE_URL": "http://localhost:11434",
            "NEXT_PUBLIC_API_URL": "http://localhost:8000",
        }
        (self.root / "apps/api/.env").write_text(
            "JWT_SECRET=runtime-service-test-secret-marker-with-enough-length\n",
            encoding="utf-8",
        )
        (self.root / "apps/dashboard/.env").write_text(
            "NEXT_PUBLIC_API_URL=http://localhost:8000\n", encoding="utf-8"
        )

    def cleanup(self):
        self.temporary.cleanup()

    @staticmethod
    def _executable(path):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("fixture executable\n", encoding="utf-8")
        path.chmod(0o700)
        return path

    def report(self, readiness=InstallationReadiness.READY, unverified=()):
        states = {key: RequirementState.SATISFIED for key in REQUIRED_REQUIREMENT_IDS}
        for key in unverified:
            states[key] = RequirementState.UNVERIFIED
        if readiness == InstallationReadiness.NOT_READY:
            states["tool.node"] = RequirementState.MISSING
        elif readiness == InstallationReadiness.ERROR:
            states["tool.node"] = RequirementState.ERROR
        facts = ConfigurationFacts(
            state=ConfigurationState.VALID_OLLAMA,
            jwt_secret_validated=True,
            chat_model=self.environment["DEFAULT_CHAT_MODEL"],
            embedding_model=self.environment["DEFAULT_EMBEDDING_MODEL"],
            embedding_dimension=int(self.environment["EMBEDDING_DIMENSIONS"]),
            ollama_base_url=self.environment["OLLAMA_BASE_URL"],
            chat_provider="ollama",
            embedding_provider="ollama",
        )
        unavailable = readiness == InstallationReadiness.UNVERIFIED
        checks = (
            CheckResult("config.provider", "configuration", Status.PASS, "ok"),
            CheckResult("ollama.installed", "provider", Status.PASS, "ok"),
            CheckResult(
                "ollama.service",
                "service",
                Status.WARNING if unavailable else Status.PASS,
                "unavailable" if unavailable else "ok",
                message_key="ollama.service.unreachable"
                if unavailable
                else "ollama.service.available",
            ),
            CheckResult(
                "ollama.chat_model",
                "provider",
                Status.SKIPPED if unavailable else Status.PASS,
                "ok",
                model_name="llama3",
                message_key="ollama.model.service_unavailable"
                if unavailable
                else "ollama.model.present",
            ),
            CheckResult(
                "ollama.embedding_model",
                "provider",
                Status.SKIPPED if unavailable else Status.PASS,
                "ok",
                model_name="nomic-embed-text",
                message_key="ollama.model.service_unavailable"
                if unavailable
                else "ollama.model.present",
            ),
        )
        return InstallationReadinessReport(
            readiness,
            tuple(
                RequirementResult(
                    key, state, f"readiness.{key.replace('.', '_')}.{state.value}"
                )
                for key, state in sorted(states.items())
            ),
            checks,
            self.context,
            facts,
        )

    def evaluate(self, report=None, *, port_state=PortState.AVAILABLE, **kwargs):
        options = {
            "environ": self.environment,
            "platform_probe": lambda: ("Darwin", "arm64"),
            "executable_probe": lambda *_args: ExecutableState.VERIFIED,
            "port_probe": lambda _endpoint: port_state,
        }
        options.update(kwargs)
        return evaluate_runtime_preflight(
            self.context, report or self.report(), **options
        )


class _FakeRegistry:
    def __init__(self):
        self.current = {}

    def handles(self, session_id):
        return tuple(
            handle
            for handle in self.current.values()
            if handle.session_id == session_id
        )


class _FakeAdapter:
    def __init__(
        self, *, cleanup_fails=False, cleanup_raises=False, cleanup_interrupts=False
    ):
        self.registry = _FakeRegistry()
        self.revalidator = None
        self.started = []
        self.cleaned = []
        self.cleanup_fails = cleanup_fails
        self.cleanup_raises = cleanup_raises
        self.cleanup_interrupts = cleanup_interrupts

    def supports(self):
        return True

    def bind_preflight_revalidator(self, revalidator):
        self.revalidator = revalidator

    def start(self, preflight, service_id, session_id):
        fresh = self.revalidator(
            preflight, service_id, self.registry.handles(session_id)
        )
        if (
            not fresh.allowed
            or service_id not in fresh.service_plan.authorized_services
        ):
            raise AssertionError("service start was not authorized")
        existing = self.registry.current.get(service_id)
        if existing is not None:
            return existing
        self.started.append(service_id)
        token = object()
        handle = SimpleNamespace()
        identity = ProcessIdentityEvidence("test.identity", token)
        from setup_cli.runtime.models import ServiceHandle

        result = ServiceHandle(
            service_id,
            session_id,
            ServiceOwnership.OWNED,
            platform_control=handle,
            identity_evidence=identity,
        )
        self.registry.current[service_id] = result
        return result

    def verify_ownership(self, handle):
        registered = self.registry.current.get(handle.service_id)
        if registered is handle:
            return handle.identity_evidence
        return None

    def state(self, service_id, handle):
        return (
            ServiceState.HEALTHY
            if self.verify_ownership(handle) is handle.identity_evidence
            else ServiceState.UNKNOWN
        )

    def cleanup_session(self, session_id):
        self.cleaned.append(session_id)
        if self.cleanup_raises:
            raise RuntimeError("private cleanup detail")
        if self.cleanup_interrupts:
            raise KeyboardInterrupt
        if self.cleanup_fails:
            return SessionCleanupReport(
                session_id,
                failures=(
                    CleanupFailure(ServiceId.BACKEND_API, "runtime.cleanup_failed"),
                ),
            )
        cleaned = tuple(self.registry.current)
        self.registry.current.clear()
        return SessionCleanupReport(session_id, cleaned=cleaned)

    def cleanup_evidence(self, _session_id):
        return tuple(self.registry.current)


class _FakeListener:
    def __init__(self, state=ListenerEvidence.SESSION_OWNED):
        self.state = state

    def inspect(self, _endpoint, handle, *, timeout=1.5):
        if timeout <= 0:
            return ListenerEvidence.UNKNOWN
        return (
            self.state
            if handle.ownership == ServiceOwnership.OWNED
            else ListenerEvidence.UNKNOWN
        )


class _FakeOllama:
    def __init__(
        self,
        models=("llama3", "nomic-embed-text"),
        dimension=768,
        state="present",
        on_tags=None,
    ):
        self.models = models
        self.dimension = dimension
        self.state = state
        self.on_tags = on_tags
        self.dimension_calls = 0

    def tags(self, _endpoint):
        if self.on_tags is not None:
            self.on_tags()
        return OllamaResponse(self.state, self.models)

    def embedding_dimension(self, _endpoint, _model):
        self.dimension_calls += 1
        return self.dimension


class _FakePopen:
    _next_pid = 880_000

    def __init__(self, command, kwargs):
        type(self)._next_pid += 1
        self.pid = type(self)._next_pid
        self.command = tuple(command)
        self.kwargs = kwargs
        self.returncode = None

    def poll(self):
        return self.returncode

    def wait(self, timeout=None):
        if self.returncode is None:
            raise subprocess.TimeoutExpired(self.command, timeout)
        return self.returncode


class RuntimeServiceIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.fixture = _Fixture()
        self.addCleanup(self.fixture.cleanup)

    def _preflight(self, port_state=PortState.OCCUPIED):
        def port_probe(endpoint):
            if endpoint.endswith(":11434"):
                return port_state
            return PortState.AVAILABLE

        return self.fixture.evaluate(
            self.fixture.report(),
            port_probe=port_probe,
            executable_probe=lambda *_args: ExecutableState.VERIFIED,
        )

    def _coordinator(
        self,
        adapter,
        *,
        ollama=None,
        health_probe=None,
        listener=None,
        preflight_options=None,
    ):
        fixture = self.fixture

        def probe(endpoint):
            if endpoint.endswith(":11434"):
                return PortState.OCCUPIED
            if (
                endpoint.endswith(":8000")
                and ServiceId.BACKEND_API in adapter.registry.current
            ):
                return PortState.OCCUPIED
            if (
                endpoint.endswith(":3000")
                and ServiceId.DASHBOARD in adapter.registry.current
            ):
                return PortState.OCCUPIED
            return PortState.AVAILABLE

        options = {
            "environ": fixture.environment,
            "platform_probe": lambda: ("Darwin", "arm64"),
            "executable_probe": lambda *_args: ExecutableState.VERIFIED,
            "port_probe": probe,
        }
        options.update(preflight_options or {})
        return RuntimeServiceCoordinator(
            adapter=adapter,
            readiness_evaluator=lambda _context: fixture.report(),
            ollama_client=ollama or _FakeOllama(),
            listener_inspector=listener or _FakeListener(),
            health_probe=health_probe or (lambda *_args: True),
            preflight_options=options,
        )

    def test_verified_external_ollama_then_api_and_dashboard(self):
        adapter = _FakeAdapter()
        report = self._coordinator(adapter).start(self._preflight(), "session-1")

        self.assertTrue(report.startup_gates_passed, repr(report))
        self.assertEqual(adapter.started, [ServiceId.BACKEND_API, ServiceId.DASHBOARD])
        self.assertEqual(
            [item.ownership for item in report.services],
            [ServiceOwnership.EXTERNAL, ServiceOwnership.OWNED, ServiceOwnership.OWNED],
        )
        self.assertEqual(adapter.cleaned, [])

    def test_external_ollama_is_not_marked_stopped_when_full_preflight_is_cancelled(
        self,
    ):
        adapter = _FakeAdapter()
        cancelled = [False]
        readiness_calls = [0]

        def readiness(_context):
            readiness_calls[0] += 1
            report = self.fixture.report()
            if readiness_calls[0] == 2:
                cancelled[0] = True
            return report

        options = {
            "environ": self.fixture.environment,
            "platform_probe": lambda: ("Darwin", "arm64"),
            "executable_probe": lambda *_args: ExecutableState.VERIFIED,
            "port_probe": lambda endpoint: (
                PortState.OCCUPIED
                if endpoint.endswith(":11434")
                else PortState.AVAILABLE
            ),
        }
        coordinator = RuntimeServiceCoordinator(
            adapter=adapter,
            readiness_evaluator=readiness,
            ollama_client=_FakeOllama(),
            listener_inspector=_FakeListener(),
            preflight_options=options,
        )
        preflight = self.fixture.evaluate(
            self.fixture.report(),
            port_probe=lambda endpoint: (
                PortState.OCCUPIED
                if endpoint.endswith(":11434")
                else PortState.AVAILABLE
            ),
            executable_probe=lambda *_args: ExecutableState.VERIFIED,
        )
        result = coordinator.start(
            preflight, "external-cancel-session", cancelled=lambda: cancelled[0]
        )
        ollama = result.services[0]
        self.assertTrue(result.cancelled)
        self.assertEqual(result.failure_code, "runtime.startup_cancelled")
        self.assertEqual(ollama.status, ServiceResultStatus.CANCELLED)
        self.assertEqual(ollama.state, ServiceState.UNKNOWN)
        self.assertEqual(ollama.ownership, ServiceOwnership.EXTERNAL)
        self.assertEqual(ollama.handle.ownership, ServiceOwnership.EXTERNAL)
        self.assertEqual(adapter.started, [])
        self.assertEqual(adapter.registry.current, {})

    def test_deferred_owned_ollama_continues_into_full_startup_once(self):
        fixture = self.fixture
        adapter = _FakeAdapter()
        readiness_calls = 0

        def readiness(_context):
            nonlocal readiness_calls
            readiness_calls += 1
            if readiness_calls <= 2:
                return fixture.report(
                    InstallationReadiness.UNVERIFIED,
                    (
                        "ollama.models_available",
                        "ollama.chat_model",
                        "ollama.embedding_model",
                        "ollama.embedding_dimension",
                    ),
                )
            return fixture.report()

        def probe(endpoint):
            service_ports = {
                ServiceId.OLLAMA: ":11434",
                ServiceId.BACKEND_API: ":8000",
                ServiceId.DASHBOARD: ":3000",
            }
            for service_id, port in service_ports.items():
                if endpoint.endswith(port) and service_id in adapter.registry.current:
                    return PortState.OCCUPIED
            return PortState.AVAILABLE

        preflight = fixture.evaluate(
            fixture.report(
                InstallationReadiness.UNVERIFIED,
                (
                    "ollama.models_available",
                    "ollama.chat_model",
                    "ollama.embedding_model",
                    "ollama.embedding_dimension",
                ),
            ),
            port_state=PortState.AVAILABLE,
            port_probe=probe,
        )
        coordinator = RuntimeServiceCoordinator(
            adapter=adapter,
            readiness_evaluator=readiness,
            ollama_client=_FakeOllama(),
            listener_inspector=_FakeListener(),
            health_probe=lambda *_args: True,
            preflight_options={
                "environ": fixture.environment,
                "platform_probe": lambda: ("Darwin", "arm64"),
                "executable_probe": lambda *_args: ExecutableState.VERIFIED,
                "port_probe": probe,
            },
        )

        report = coordinator.start(preflight, "session-deferred")

        self.assertTrue(report.startup_gates_passed, repr(report))
        self.assertEqual(
            adapter.started,
            [ServiceId.OLLAMA, ServiceId.BACKEND_API, ServiceId.DASHBOARD],
        )
        self.assertEqual(readiness_calls, 5)
        self.assertEqual(
            report.services[0].ownership,
            ServiceOwnership.OWNED,
        )
        evidence = coordinator._ollama_dimension_evidence
        self.assertEqual(evidence.session_id, "session-deferred")
        self.assertIs(
            evidence.identity_evidence, report.services[0].handle.identity_evidence
        )

    def test_dimension_evidence_is_cleared_for_each_new_startup(self):
        adapter = _FakeAdapter()
        ollama = _FakeOllama()
        coordinator = self._coordinator(adapter, ollama=ollama)
        preflight = self._preflight()
        first = coordinator.start(preflight, "dimension-session-one")
        self.assertTrue(first.startup_gates_passed)
        self.assertEqual(ollama.dimension_calls, 1)
        adapter.cleanup_session("dimension-session-one")

        second = coordinator.start(preflight, "dimension-session-two")
        self.assertTrue(second.startup_gates_passed)
        self.assertEqual(ollama.dimension_calls, 2)
        self.assertEqual(
            coordinator._ollama_dimension_evidence.ownership,
            ServiceOwnership.EXTERNAL,
        )

    def test_owned_dimension_cache_is_bound_to_exact_process_generation(self):
        fixture = self.fixture
        session_id = "dimension-generation-session"
        adapter = _FakeAdapter()
        old_handle = ServiceHandle(
            ServiceId.OLLAMA,
            session_id,
            ServiceOwnership.OWNED,
            SimpleNamespace(pid=70001),
            ProcessIdentityEvidence("test.ollama_generation", object()),
        )
        new_handle = ServiceHandle(
            ServiceId.OLLAMA,
            session_id,
            ServiceOwnership.OWNED,
            SimpleNamespace(pid=70002),
            ProcessIdentityEvidence("test.ollama_generation", object()),
        )
        adapter.registry.current[ServiceId.OLLAMA] = new_handle
        client = _FakeOllama()
        coordinator = self._coordinator(
            adapter, ollama=client, listener=_FakeListener()
        )
        coordinator._revalidator = SimpleNamespace(
            session_id=session_id,
            latest_readiness=fixture.report(),
        )
        coordinator._clock = lambda: 1.0
        plan = fixture.evaluate().service_plan
        coordinator._ollama_dimension_evidence = _OllamaDimensionEvidence(
            plan.ollama_endpoint,
            "nomic-embed-text",
            768,
            1.0,
            ServiceOwnership.OWNED,
            session_id,
            old_handle.identity_evidence,
        )
        result = ServiceResult(
            ServiceId.OLLAMA,
            ServiceResultStatus.STARTED,
            ServiceState.HEALTHY,
            ServiceOwnership.OWNED,
            handle=new_handle,
        )
        self.assertIsNone(
            coordinator._verify_ollama_dependency(
                fixture.evaluate(), result, deadline=100.0, cancelled=lambda: False
            )
        )
        self.assertEqual(client.dimension_calls, 1)
        self.assertIs(
            coordinator._ollama_dimension_evidence.identity_evidence,
            new_handle.identity_evidence,
        )

    def test_external_ollama_model_mismatch_never_starts_or_cleans_external(self):
        adapter = _FakeAdapter()
        report = self._coordinator(
            adapter, ollama=_FakeOllama(models=("llama3",))
        ).start(self._preflight(), "session-2")

        self.assertFalse(report.startup_gates_passed)
        self.assertEqual(adapter.started, [])
        self.assertEqual(adapter.cleaned, ["session-2"])
        self.assertEqual(report.failure_code, "runtime.ollama_required_model_missing")

    def test_external_ollama_invalid_protocol_and_dimension_mismatch_block_start(self):
        for client, expected in (
            (_FakeOllama(state="invalid"), "runtime.ollama_protocol_unverified"),
            (_FakeOllama(dimension=1536), "runtime.ollama_dimension_mismatch"),
        ):
            with self.subTest(expected=expected):
                adapter = _FakeAdapter()
                report = self._coordinator(adapter, ollama=client).start(
                    self._preflight(), "session-negative"
                )
                self.assertEqual(report.failure_code, expected)
                self.assertEqual(adapter.started, [])

    def test_external_api_or_dashboard_port_conflict_blocks_before_spawn(self):
        for port in (":8000", ":3000"):
            with self.subTest(port=port):
                adapter = _FakeAdapter()
                options = {
                    "environ": self.fixture.environment,
                    "platform_probe": lambda: ("Darwin", "arm64"),
                    "executable_probe": lambda *_args: ExecutableState.VERIFIED,
                    "port_probe": lambda endpoint, port=port: (
                        PortState.OCCUPIED
                        if endpoint.endswith(port)
                        else PortState.AVAILABLE
                    ),
                }
                coordinator = self._coordinator(adapter)
                coordinator._preflight_options = options
                result = coordinator.start(self._preflight(), f"conflict-{port}")
                self.assertFalse(result.startup_gates_passed)
                self.assertEqual(adapter.started, [])
                self.assertTrue(
                    result.failure_code.startswith("preflight.port_conflict")
                )

    def test_deferred_verification_still_unready_never_starts_api(self):
        fixture = self.fixture
        adapter = _FakeAdapter()
        unverified = fixture.report(
            InstallationReadiness.UNVERIFIED,
            (
                "ollama.models_available",
                "ollama.chat_model",
                "ollama.embedding_model",
                "ollama.embedding_dimension",
            ),
        )
        baseline = fixture.evaluate(unverified, port_state=PortState.AVAILABLE)
        coordinator = RuntimeServiceCoordinator(
            adapter=adapter,
            readiness_evaluator=lambda _context: unverified,
            ollama_client=_FakeOllama(),
            listener_inspector=_FakeListener(),
            preflight_options={
                "environ": fixture.environment,
                "platform_probe": lambda: ("Darwin", "arm64"),
                "executable_probe": lambda *_args: ExecutableState.VERIFIED,
                "port_probe": lambda endpoint: (
                    PortState.OCCUPIED
                    if endpoint.endswith(":11434") and adapter.registry.current
                    else PortState.AVAILABLE
                ),
            },
        )
        result = coordinator.start(baseline, "deferred-not-ready")
        self.assertEqual(result.failure_code, "runtime.installation_not_ready")
        self.assertEqual(adapter.started, [ServiceId.OLLAMA])
        self.assertNotIn(ServiceId.BACKEND_API, adapter.started)

    def test_owned_listener_disappearing_during_full_preflight_blocks_api_spawn(self):
        adapter = _FakeAdapter()

        class DisappearingListener(_FakeListener):
            inspections = 0

            def inspect(inner_self, endpoint, handle, *, timeout=1.5):
                inner_self.inspections += 1
                if inner_self.inspections >= 3:
                    return ListenerEvidence.OTHER
                return super().inspect(endpoint, handle, timeout=timeout)

        listener = DisappearingListener()
        report = self._coordinator(
            adapter,
            listener=listener,
            preflight_options={
                "port_probe": lambda endpoint: (
                    PortState.OCCUPIED
                    if endpoint.endswith(":11434")
                    and ServiceId.OLLAMA in adapter.registry.current
                    else PortState.AVAILABLE
                ),
            },
        ).start(self._preflight(PortState.AVAILABLE), "listener-disappeared")
        self.assertFalse(report.startup_gates_passed)
        self.assertEqual(adapter.started, [ServiceId.OLLAMA])
        self.assertNotIn(ServiceId.BACKEND_API, adapter.started)

    def test_pre_cancel_and_external_probe_cancellation_have_no_new_spawn(self):
        adapter = _FakeAdapter()
        coordinator = self._coordinator(adapter)
        result = coordinator.start(
            self._preflight(), "pre-cancel", cancelled=lambda: True
        )
        self.assertTrue(result.cancelled)
        self.assertEqual(adapter.started, [])

        cancelled = [False]
        client = _FakeOllama(on_tags=lambda: cancelled.__setitem__(0, True))
        adapter = _FakeAdapter()
        result = self._coordinator(adapter, ollama=client).start(
            self._preflight(), "cancel-probe", cancelled=lambda: cancelled[0]
        )
        self.assertTrue(result.cancelled)
        self.assertEqual(adapter.started, [])
        self.assertEqual(adapter.cleaned, ["cancel-probe"])

    def test_api_probe_cancellation_preserves_handle_and_cleans_owned_processes(self):
        cancelled = [False]
        adapter = _FakeAdapter()

        def health(_endpoint, path, _timeout):
            if path == "/health":
                cancelled[0] = True
                return True
            return True

        result = self._coordinator(adapter, health_probe=health).start(
            self._preflight(), "partial-cancel", cancelled=lambda: cancelled[0]
        )
        self.assertTrue(result.cancelled)
        self.assertEqual(adapter.started, [ServiceId.BACKEND_API])
        api = next(
            item for item in result.services if item.service_id == ServiceId.BACKEND_API
        )
        self.assertEqual(api.status, ServiceResultStatus.STOPPED)
        self.assertIsNotNone(api.handle)
        self.assertEqual(adapter.registry.current, {})

    def test_cancellation_during_revalidation_prevents_spawn(self):
        cancelled = [False]

        def readiness(_context):
            cancelled[0] = True
            return self.fixture.report()

        adapter = _FakeAdapter()
        coordinator = RuntimeServiceCoordinator(
            adapter=adapter,
            readiness_evaluator=readiness,
            ollama_client=_FakeOllama(),
            listener_inspector=_FakeListener(),
            preflight_options={
                "environ": self.fixture.environment,
                "platform_probe": lambda: ("Darwin", "arm64"),
                "executable_probe": lambda *_args: ExecutableState.VERIFIED,
                "port_probe": lambda _endpoint: PortState.AVAILABLE,
            },
        )
        result = coordinator.start(
            self._preflight(PortState.AVAILABLE),
            "cancel-during-revalidation",
            cancelled=lambda: cancelled[0],
        )
        self.assertEqual(result.failure_code, "runtime.startup_cancelled")
        self.assertEqual(adapter.started, [])

    def test_revalidation_and_listener_probes_cannot_finish_after_deadline(self):
        now = [0.0]
        adapter = _FakeAdapter()

        def late_readiness(_context):
            now[0] = 91.0
            return self.fixture.report()

        coordinator = RuntimeServiceCoordinator(
            adapter=adapter,
            readiness_evaluator=late_readiness,
            ollama_client=_FakeOllama(),
            listener_inspector=_FakeListener(),
            clock=lambda: now[0],
            startup_timeout=90.0,
            preflight_options={
                "environ": self.fixture.environment,
                "platform_probe": lambda: ("Darwin", "arm64"),
                "executable_probe": lambda *_args: ExecutableState.VERIFIED,
                "port_probe": lambda _endpoint: PortState.AVAILABLE,
            },
        )
        late = coordinator.start(
            self._preflight(PortState.AVAILABLE), "late-revalidation"
        )
        self.assertEqual(late.failure_code, "runtime.startup_timeout")
        self.assertEqual(adapter.started, [])

        now[0] = 0.0

        class LateListener(_FakeListener):
            def inspect(inner_self, endpoint, handle, *, timeout=1.5):
                if handle.service_id == ServiceId.OLLAMA:
                    now[0] = 91.0
                return super().inspect(endpoint, handle, timeout=timeout)

        adapter = _FakeAdapter()
        coordinator = RuntimeServiceCoordinator(
            adapter=adapter,
            readiness_evaluator=lambda _context: self.fixture.report(),
            ollama_client=_FakeOllama(),
            listener_inspector=LateListener(),
            clock=lambda: now[0],
            startup_timeout=90.0,
            preflight_options={
                "environ": self.fixture.environment,
                "platform_probe": lambda: ("Darwin", "arm64"),
                "executable_probe": lambda *_args: ExecutableState.VERIFIED,
                "port_probe": lambda _endpoint: PortState.AVAILABLE,
            },
        )
        late_listener = coordinator.start(
            self._preflight(PortState.AVAILABLE), "late-listener"
        )
        self.assertEqual(
            late_listener.failure_code,
            "runtime.startup_timeout",
            repr(late_listener),
        )
        self.assertEqual(adapter.started, [ServiceId.OLLAMA])
        self.assertNotIn(ServiceId.BACKEND_API, adapter.started)

    def test_http_success_after_deadline_is_rejected_before_next_service(self):
        now = [0.0]
        adapter = _FakeAdapter()

        def late_success(_endpoint, path, _timeout):
            if path == "/health":
                now[0] = 91.0
            return True

        coordinator = self._coordinator(adapter, health_probe=late_success)
        coordinator._clock = lambda: now[0]
        coordinator._startup_timeout = 90.0
        report = coordinator.start(self._preflight(), "late-http-success")
        self.assertEqual(report.failure_code, "runtime.startup_timeout")
        self.assertNotIn(ServiceId.DASHBOARD, adapter.started)

    def test_dashboard_requires_fresh_api_dependency_health(self):
        adapter = _FakeAdapter()
        api_probes = [0]

        def health(_endpoint, path, _timeout):
            if path == "/health":
                api_probes[0] += 1
                return api_probes[0] == 1
            return True

        result = self._coordinator(adapter, health_probe=health).start(
            self._preflight(), "api-health-expired"
        )
        self.assertFalse(result.startup_gates_passed)
        self.assertEqual(api_probes[0], 2)
        self.assertNotIn(ServiceId.DASHBOARD, adapter.started)

    def test_health_success_is_rechecked_for_process_listener_and_deadline(self):
        adapter = _FakeAdapter()
        listener = _FakeListener()

        def remove_api(_endpoint, path, _timeout):
            if path == "/health":
                adapter.registry.current.pop(ServiceId.BACKEND_API, None)
            return True

        result = self._coordinator(adapter, health_probe=remove_api).start(
            self._preflight(), "process-exit-during-probe"
        )
        self.assertEqual(result.failure_code, "runtime.ownership_unverified")
        self.assertNotIn(ServiceId.DASHBOARD, adapter.started)

        adapter = _FakeAdapter()

        def change_listener(_endpoint, path, _timeout):
            if path == "/health":
                listener.state = ListenerEvidence.OTHER
            return True

        result = self._coordinator(
            adapter, health_probe=change_listener, listener=listener
        ).start(self._preflight(), "listener-change-during-probe")
        self.assertEqual(result.failure_code, "runtime.listener_identity_unverified")
        self.assertNotIn(ServiceId.DASHBOARD, adapter.started)

    def test_dashboard_failure_cleanup_status_and_secret_safe_report(self):
        adapter = _FakeAdapter()
        now = [0.0]

        def health(_endpoint, path, _timeout):
            return path != "/login"

        coordinator = self._coordinator(adapter, health_probe=health)
        coordinator._clock = lambda: now[0]
        coordinator._sleep = lambda delay: now.__setitem__(0, now[0] + delay)
        coordinator._startup_timeout = 50.0
        result = coordinator.start(self._preflight(), "dashboard-failure")
        self.assertFalse(result.startup_gates_passed)
        self.assertEqual(adapter.started, [ServiceId.BACKEND_API, ServiceId.DASHBOARD])
        self.assertEqual(adapter.registry.current, {})
        self.assertTrue(
            all(
                item.state == ServiceState.STOPPED
                for item in result.services
                if item.ownership == ServiceOwnership.OWNED
            )
        )
        self.assertNotIn("runtime-service-test-secret-marker", repr(result))

        adapter = _FakeAdapter(cleanup_fails=True)
        coordinator = self._coordinator(adapter, health_probe=lambda *_args: False)
        coordinator._clock = lambda: now[0]
        coordinator._sleep = lambda delay: now.__setitem__(0, now[0] + delay)
        coordinator._startup_timeout = 50.0
        failed_cleanup = coordinator.start(self._preflight(), "cleanup-failure")
        self.assertTrue(failed_cleanup.cleanup_failures)
        self.assertEqual(failed_cleanup.failure_code, "runtime.startup_timeout")
        self.assertTrue(
            any(
                item.status == ServiceResultStatus.CLEANUP_FAILED
                for item in failed_cleanup.services
            )
        )

        adapter = _FakeAdapter(cleanup_raises=True)
        coordinator = self._coordinator(adapter, health_probe=lambda *_args: False)
        coordinator._clock = lambda: now[0]
        coordinator._sleep = lambda delay: now.__setitem__(0, now[0] + delay)
        coordinator._startup_timeout = 50.0
        raised_cleanup = coordinator.start(self._preflight(), "cleanup-exception")
        self.assertTrue(raised_cleanup.cleanup_failures)
        self.assertTrue(
            any(
                item.status == ServiceResultStatus.CLEANUP_FAILED
                for item in raised_cleanup.services
            )
        )
        self.assertNotIn("private cleanup detail", repr(raised_cleanup))

    def test_api_health_failure_prevents_dashboard_and_cleans_session(self):
        adapter = _FakeAdapter()
        probes = []

        def health_probe(_endpoint, path, _timeout):
            probes.append(path)
            return False

        now = [0.0]
        coordinator = self._coordinator(adapter, health_probe=health_probe)
        coordinator._clock = lambda: now[0]
        coordinator._sleep = lambda duration: now.__setitem__(0, now[0] + duration)
        coordinator._startup_timeout = 50.0
        coordinator._poll_interval = 0.001
        report = coordinator.start(self._preflight(), "session-3")

        self.assertFalse(report.startup_gates_passed)
        self.assertEqual(adapter.started, [ServiceId.BACKEND_API])
        self.assertNotIn("/login", probes)
        self.assertEqual(adapter.cleaned, ["session-3"])
        self.assertEqual(report.services[-1].service_id, ServiceId.BACKEND_API)

    def test_api_health_endpoint_requires_exact_health_contract(self):
        class Response:
            status = 200

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

            def read(self, _limit):
                return b'{"status":"ok"}'

        with patch(
            "setup_cli.runtime.services.open_without_redirect",
            return_value=Response(),
        ):
            self.assertTrue(_http_health_probe("http://127.0.0.1:8000", "/health", 1.0))

    def test_startup_time_limits_reject_non_finite_values(self):
        for keyword, value in (
            ("startup_timeout", float("nan")),
            ("startup_timeout", float("inf")),
            ("poll_interval", float("inf")),
        ):
            with (
                self.subTest(keyword=keyword, value=value),
                self.assertRaises(ValueError),
            ):
                RuntimeServiceCoordinator(adapter=_FakeAdapter(), **{keyword: value})

    def test_real_adapter_and_production_revalidator_share_trusted_contracts(self):
        fixture = self.fixture
        processes = []
        identity_snapshots = []

        def factory(command, **kwargs):
            process = _FakePopen(command, kwargs)
            processes.append(process)
            return process

        adapter = MacOSRuntimeAdapter(
            process_factory=factory,
            identity_probe=lambda process, _pgid: (
                identity_snapshots.append((process.pid, process.poll()))
                or (process.pid, process.pid, process.pid)
            ),
            platform_probe=lambda: ("Darwin", "arm64"),
            process_group_probe=lambda _group: False,
            signal_sender=lambda _group, _signal: None,
            termination_signals=(15, 9),
        )

        def port_probe(endpoint):
            if endpoint.endswith(":11434") and ServiceId.OLLAMA in (
                handle.service_id for handle in adapter.registry.handles("real-session")
            ):
                return PortState.OCCUPIED
            if endpoint.endswith(":8000") and ServiceId.BACKEND_API in (
                handle.service_id for handle in adapter.registry.handles("real-session")
            ):
                return PortState.OCCUPIED
            if endpoint.endswith(":3000") and ServiceId.DASHBOARD in (
                handle.service_id for handle in adapter.registry.handles("real-session")
            ):
                return PortState.OCCUPIED
            return PortState.AVAILABLE

        baseline = fixture.evaluate()
        coordinator = RuntimeServiceCoordinator(
            adapter=adapter,
            readiness_evaluator=lambda _context: fixture.report(),
            ollama_client=_FakeOllama(),
            listener_inspector=_FakeListener(),
            health_probe=lambda *_args: True,
            preflight_options={
                "environ": fixture.environment,
                "platform_probe": lambda: ("Darwin", "arm64"),
                "executable_probe": lambda *_args: ExecutableState.VERIFIED,
                "port_probe": port_probe,
            },
        )

        result = coordinator.start(baseline, "real-session")

        self.assertIsInstance(
            coordinator._revalidator, TrustedServicePreflightRevalidator
        )
        self.assertTrue(
            result.startup_gates_passed,
            f"{result.failure_code}: {result.services}; {result.cleanup_failures}; "
            f"processes={[(item.pid, item.returncode) for item in processes]}; "
            f"identities={identity_snapshots}",
        )
        self.assertEqual(
            [process.command for process in processes],
            [
                (str(fixture.context.ollama_path), "serve"),
                (
                    str(fixture.context.api_python_path),
                    "-m",
                    "uvicorn",
                    "src.main:app",
                    "--host",
                    "127.0.0.1",
                    "--port",
                    "8000",
                ),
                (
                    str(fixture.context.node_path),
                    str(fixture.context.pnpm_path),
                    "--filter",
                    "@embaid/dashboard",
                    "exec",
                    "next",
                    "dev",
                    "--hostname",
                    "127.0.0.1",
                    "--port",
                    "3000",
                ),
            ],
        )

    def test_api_health_failure_during_dashboard_final_revalidation_blocks_spawn(self):
        fixture = self.fixture
        processes = []
        health_calls = []

        def factory(command, **kwargs):
            process = _FakePopen(command, kwargs)
            processes.append(process)
            return process

        def sender(group_id, _signal):
            next(item for item in processes if item.pid == group_id).returncode = 0

        adapter = MacOSRuntimeAdapter(
            process_factory=factory,
            identity_probe=lambda process, group: (process.pid, group, group),
            platform_probe=lambda: ("Darwin", "arm64"),
            signal_sender=sender,
            process_group_probe=lambda _group: False,
            termination_signals=(15, 9),
        )

        def port_probe(endpoint):
            if endpoint.endswith(":11434"):
                return PortState.OCCUPIED
            service_id = (
                ServiceId.BACKEND_API
                if endpoint.endswith(":8000")
                else ServiceId.DASHBOARD
            )
            return (
                PortState.OCCUPIED
                if any(
                    handle.service_id == service_id
                    for handle in adapter.registry.handles("final-dependency-session")
                )
                else PortState.AVAILABLE
            )

        def health_probe(endpoint, path, _timeout):
            if path == "/health":
                health_calls.append(endpoint)
                return len(health_calls) < 3
            return True

        options = {
            "environ": fixture.environment,
            "platform_probe": lambda: ("Darwin", "arm64"),
            "executable_probe": lambda *_args: ExecutableState.VERIFIED,
            "port_probe": port_probe,
        }
        coordinator = RuntimeServiceCoordinator(
            adapter=adapter,
            readiness_evaluator=lambda _context: fixture.report(),
            ollama_client=_FakeOllama(),
            listener_inspector=_FakeListener(),
            health_probe=health_probe,
            preflight_options=options,
        )
        initial = fixture.evaluate(
            fixture.report(),
            port_probe=lambda endpoint: (
                PortState.OCCUPIED
                if endpoint.endswith(":11434")
                else PortState.AVAILABLE
            ),
            executable_probe=lambda *_args: ExecutableState.VERIFIED,
        )
        report = coordinator.start(initial, "final-dependency-session")
        self.assertFalse(report.startup_gates_passed)
        self.assertEqual(report.failure_code, "runtime.dependency_not_healthy")
        self.assertEqual(len(health_calls), 3)
        self.assertEqual(len(processes), 1)
        self.assertIn("uvicorn", processes[0].command)

    def test_runtime_probes_pin_localhost_to_loopback_without_rewriting_settings(self):
        fixture = self.fixture
        api_env = (fixture.root / "apps/api/.env").read_bytes()
        dashboard_env = (fixture.root / "apps/dashboard/.env").read_bytes()
        original_environment = dict(fixture.environment)

        self.assertEqual(
            validate_loopback_http_url("http://localhost:11434"),
            ("http://127.0.0.1:11434", None),
        )
        self.assertEqual(
            validate_loopback_http_url("http://127.0.0.1:8000"),
            ("http://127.0.0.1:8000", None),
        )
        self.assertEqual(
            validate_loopback_http_url("http://[::1]:3000"),
            ("http://[::1]:3000", None),
        )
        self.assertEqual(
            validate_loopback_http_url("http://runtime-probe.invalid:8000"),
            (None, "not_loopback"),
        )

        probed_endpoints = []
        fixture.evaluate(
            port_probe=lambda endpoint: (
                probed_endpoints.append(endpoint) or PortState.AVAILABLE
            )
        )
        self.assertTrue(probed_endpoints)
        self.assertTrue(all("localhost" not in url for url in probed_endpoints))
        self.assertTrue(all("127.0.0.1" in url for url in probed_endpoints))

        observed_http_urls = []
        with patch("setup_cli.runtime.services.open_without_redirect") as open_http:
            open_http.side_effect = lambda request, **_kwargs: (
                observed_http_urls.append(request.full_url) or OSError("offline")
            )
            self.assertIsNone(_http_health_probe("http://localhost:8000", "/health", 1))
        self.assertEqual(observed_http_urls, ["http://127.0.0.1:8000/health"])

        observed_ollama_urls = []

        class _Response:
            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

            def read(self, _limit):
                return b'{"models": []}'

        def open_ollama(request, **_kwargs):
            observed_ollama_urls.append(request.full_url)
            return _Response()

        with patch("setup_cli.installation.ollama.open_without_redirect", open_ollama):
            response = OllamaHTTPClient().tags("http://localhost:11434")
        self.assertEqual(response.state, "present")
        self.assertEqual(observed_ollama_urls, ["http://127.0.0.1:11434/api/tags"])

        self.assertEqual(fixture.environment, original_environment)
        self.assertEqual((fixture.root / "apps/api/.env").read_bytes(), api_env)
        self.assertEqual(
            (fixture.root / "apps/dashboard/.env").read_bytes(), dashboard_env
        )
        self.assertEqual(
            fixture.environment["OLLAMA_BASE_URL"], "http://localhost:11434"
        )
        self.assertEqual(
            fixture.environment["NEXT_PUBLIC_API_URL"], "http://localhost:8000"
        )


class RuntimeSessionProductionIntegrationTests(unittest.TestCase):
    """Exercise Session, coordinator, trusted preflight and real adapter together."""

    def setUp(self):
        self.fixture = _Fixture()
        self.addCleanup(self.fixture.cleanup)
        self.processes = []
        self.external_ollama = False
        self.clock_value = [0.0]
        self.readiness_calls = 0
        self.ollama_client = _FakeOllama()
        self.health_calls = []
        self.health_ok = True
        self.preflight_advance = 0.0
        self.deny_cleanup = False

        def process_factory(command, **kwargs):
            process = _FakePopen(command, kwargs)
            self.processes.append(process)
            return process

        def signal_sender(group_id, _signal):
            if self.deny_cleanup:
                raise PermissionError
            process = next(item for item in self.processes if item.pid == group_id)
            process.returncode = 0

        self.adapter = MacOSRuntimeAdapter(
            process_factory=process_factory,
            identity_probe=lambda process, group: (process.pid, group, group),
            platform_probe=lambda: ("Darwin", "arm64"),
            signal_sender=signal_sender,
            process_group_probe=lambda _group: False,
        )

        def session_id():
            return (
                self.controller.snapshot.process_session_id
                if hasattr(self, "controller")
                else ""
            )

        def readiness(context):
            self.readiness_calls += 1
            owned = self.adapter.registry.handles(session_id() or "")
            if self.external_ollama or any(
                item.service_id == ServiceId.OLLAMA for item in owned
            ):
                return self.fixture.report(InstallationReadiness.READY)
            return self.fixture.report(
                InstallationReadiness.UNVERIFIED,
                (
                    "ollama.models_available",
                    "ollama.chat_model",
                    "ollama.embedding_model",
                    "ollama.embedding_dimension",
                ),
            )

        def port_probe(endpoint):
            self.clock_value[0] += self.preflight_advance
            if endpoint.endswith(":11434"):
                if self.external_ollama:
                    return PortState.OCCUPIED
                if any(
                    item.service_id == ServiceId.OLLAMA
                    for item in self.adapter.registry.handles(session_id() or "")
                ):
                    return PortState.OCCUPIED
                return PortState.AVAILABLE
            if endpoint.endswith(":8000") and any(
                item.service_id == ServiceId.BACKEND_API
                for item in self.adapter.registry.handles(session_id() or "")
            ):
                return PortState.OCCUPIED
            if endpoint.endswith(":3000") and any(
                item.service_id == ServiceId.DASHBOARD
                for item in self.adapter.registry.handles(session_id() or "")
            ):
                return PortState.OCCUPIED
            return PortState.AVAILABLE

        self.preflight_options = {
            "environ": self.fixture.environment,
            "platform_probe": lambda: ("Darwin", "arm64"),
            "executable_probe": lambda *_args: ExecutableState.VERIFIED,
            "port_probe": port_probe,
        }

        def coordinator_factory(adapter):
            return RuntimeServiceCoordinator(
                adapter=adapter,
                readiness_evaluator=readiness,
                ollama_client=self.ollama_client,
                listener_inspector=_FakeListener(),
                health_probe=self._health_probe,
                preflight_options=self.preflight_options,
                clock=lambda: self.clock_value[0],
            )

        self.readiness = readiness
        self.coordinator_factory = coordinator_factory
        self.controller = RuntimeSessionController(
            execution_context=self.fixture.context,
            adapter=self.adapter,
            readiness_evaluator=readiness,
            preflight_options=self.preflight_options,
            coordinator_factory=coordinator_factory,
        )

    def _health_probe(self, endpoint, path, timeout):
        self.health_calls.append((endpoint, path, timeout))
        return timeout > 0 and self.health_ok

    def test_deferred_owned_startup_restart_and_fresh_full_verification(self):
        started = self.controller.start(session_id="production-session")
        self.assertTrue(started.runtime_ready, repr(started))
        self.assertEqual(len(self.processes), 3)
        self.assertGreaterEqual(self.readiness_calls, 3)
        first_ollama = self.adapter.registry._get(
            "production-session-g1", ServiceId.OLLAMA
        ).handle

        self.clock_value[0] = 100.0
        inspected = self.controller.inspect()
        self.assertTrue(inspected.runtime_ready, repr(inspected))

        restarted = self.controller.restart()
        self.assertTrue(restarted.runtime_ready, repr(restarted))
        self.assertEqual(len(self.processes), 6)
        second_ollama = self.adapter.registry._get(
            "production-session-g2", ServiceId.OLLAMA
        ).handle
        self.assertIsNot(first_ollama, second_ollama)

    def test_restart_waits_for_exited_leader_group_before_new_generation(self):
        started = self.controller.start(session_id="delayed-group-restart")
        self.assertTrue(started.runtime_ready, repr(started))
        old_dashboard = self.adapter.registry._get(
            "delayed-group-restart-g1", ServiceId.DASHBOARD
        )
        dashboard_pid = old_dashboard.process.pid
        dashboard_probes = iter((True, False))

        def group_probe(group_id):
            if group_id == dashboard_pid:
                return next(dashboard_probes)
            return False

        self.adapter._process_group_probe = group_probe
        restarted = self.controller.restart()

        self.assertTrue(restarted.runtime_ready, repr(restarted))
        self.assertEqual(len(self.processes), 6)
        self.assertEqual(self.adapter.cleanup_evidence("delayed-group-restart-g1"), ())

    @unittest.skipUnless(
        platform.system() == "Darwin"
        and platform.machine().casefold() in {"arm64", "aarch64"},
        "validates the supported macOS Apple Silicon TIME_WAIT restart path",
    )
    def test_restart_preflight_allows_real_api_time_wait_and_starts_new_generation(
        self,
    ):
        api_port = _create_server_side_time_wait_port(self)
        ports = self._configure_real_port_probes(api_port=api_port)
        api_endpoint = ports[ServiceId.BACKEND_API]
        self.assertEqual(_port_state(api_endpoint), PortState.AVAILABLE)

        started = self.controller.start(session_id="time-wait-restart")
        self.assertTrue(started.runtime_ready, repr(started))
        self.assertEqual(len(self.processes), 3)

        restarted = self.controller.restart()
        self.assertTrue(restarted.runtime_ready, repr(restarted))
        self.assertEqual(len(self.processes), 6)
        self.assertEqual(
            self.controller.snapshot.process_session_id, "time-wait-restart-g2"
        )

    def test_real_dashboard_listener_conflict_blocks_session_before_spawn(self):
        listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            listener.bind(("127.0.0.1", 0))
            listener.listen(1)
            dashboard_port = listener.getsockname()[1]
            endpoints = self._configure_real_port_probes(dashboard_port=dashboard_port)
            self.assertEqual(
                _port_state(endpoints[ServiceId.DASHBOARD]), PortState.OCCUPIED
            )

            result = self.controller.start(session_id="real-port-conflict")

            self.assertFalse(result.runtime_ready)
            self.assertEqual(self.processes, [])
            self.assertIn(
                result.error_code,
                {"preflight.port_conflict", "preflight.port_unknown"},
            )
        finally:
            listener.close()

    def _configure_real_port_probes(self, *, api_port=None, dashboard_port=None):
        ollama_port = _free_loopback_port()
        api_port = api_port or _free_loopback_port()
        dashboard_port = dashboard_port or _free_loopback_port()
        endpoints = {
            ServiceId.OLLAMA: f"http://127.0.0.1:{ollama_port}",
            ServiceId.BACKEND_API: f"http://127.0.0.1:{api_port}",
            ServiceId.DASHBOARD: f"http://127.0.0.1:{dashboard_port}",
        }
        environment = self.fixture.environment
        environment.update(
            {
                "OLLAMA_BASE_URL": endpoints[ServiceId.OLLAMA],
                "API_PUBLIC_URL": endpoints[ServiceId.BACKEND_API],
                "DASHBOARD_URL": endpoints[ServiceId.DASHBOARD],
                "CORS_ORIGINS": endpoints[ServiceId.DASHBOARD],
                "NEXT_PUBLIC_API_URL": endpoints[ServiceId.BACKEND_API],
            }
        )
        (self.fixture.root / "apps/dashboard/.env").write_text(
            f"NEXT_PUBLIC_API_URL={endpoints[ServiceId.BACKEND_API]}\n",
            encoding="utf-8",
        )

        def port_probe(endpoint):
            for service_id, approved_endpoint in endpoints.items():
                if endpoint == approved_endpoint and any(
                    handle.service_id == service_id
                    for handle in self.adapter.registry.handles(
                        self.controller.snapshot.process_session_id or ""
                    )
                ):
                    return PortState.OCCUPIED
            return _port_state(endpoint)

        self.preflight_options["port_probe"] = port_probe
        return endpoints

    def test_external_ollama_disappearance_allows_owned_deferred_restart(self):
        self.external_ollama = True
        started = self.controller.start(session_id="external-session")
        self.assertTrue(started.runtime_ready, repr(started))
        self.assertEqual(len(self.processes), 2)
        self.assertEqual(started.services[0].ownership, ServiceOwnership.EXTERNAL)

        self.external_ollama = False
        restarted = self.controller.restart()
        self.assertTrue(restarted.runtime_ready, repr(restarted))
        self.assertEqual(len(self.processes), 5)
        self.assertEqual(restarted.services[0].ownership, ServiceOwnership.OWNED)

    def test_non_ollama_unverified_condition_stays_blocked(self):
        self.controller._readiness_evaluator = lambda context: self.fixture.report(
            InstallationReadiness.UNVERIFIED,
            ("tool.node", "ollama.models_available"),
        )
        result = self.controller.start(session_id="invalid-deferred")
        self.assertFalse(result.runtime_ready)
        self.assertEqual(result.session_status.value, "incomplete")
        self.assertEqual(self.processes, [])

    def test_inspection_recovers_after_repeated_degraded_health_checks(self):
        self.assertTrue(
            self.controller.start(session_id="recover-session").runtime_ready
        )
        self.health_ok = False
        first = self.controller.inspect()
        second = self.controller.inspect()
        self.assertFalse(first.runtime_ready)
        self.assertFalse(second.runtime_ready)
        self.assertEqual(self.controller.snapshot.phase, SessionPhase.DEGRADED)

        self.health_ok = True
        recovered = self.controller.inspect()
        self.assertTrue(recovered.runtime_ready, repr(recovered))
        self.assertEqual(self.controller.snapshot.phase, SessionPhase.ACTIVE)

    def test_inspection_does_not_recover_after_process_generation_is_lost(self):
        self.assertTrue(self.controller.start(session_id="lost-session").runtime_ready)
        entry = self.adapter.registry._get("lost-session-g1", ServiceId.BACKEND_API)
        entry.identity_snapshot = (
            entry.identity_snapshot[0] + 1,
            *entry.identity_snapshot[1:],
        )
        degraded = self.controller.inspect()
        self.assertFalse(degraded.runtime_ready)
        self.assertEqual(self.controller.snapshot.phase, SessionPhase.DEGRADED)
        self.assertTrue(self.controller.snapshot.cleanup_obligations)
        self.assertFalse(self.controller.inspect().runtime_ready)

    def test_exited_process_never_recovers_by_health_probe_alone(self):
        self.assertTrue(
            self.controller.start(session_id="exited-session").runtime_ready
        )
        entry = self.adapter.registry._get("exited-session-g1", ServiceId.BACKEND_API)
        entry.process.returncode = 1
        self.health_ok = True
        inspected = self.controller.inspect()
        self.assertFalse(inspected.runtime_ready)
        api = next(
            item
            for item in inspected.services
            if item.service_id == ServiceId.BACKEND_API
        )
        self.assertEqual(api.state, ServiceState.FAILED)

    def test_each_inspection_has_a_fresh_deadline_and_cancellation_context(self):
        self.assertTrue(
            self.controller.start(session_id="deadline-session").runtime_ready
        )
        self.clock_value[0] = 120.0
        self.assertTrue(self.controller.inspect().runtime_ready)
        self.clock_value[0] = 240.0
        self.assertTrue(self.controller.inspect().runtime_ready)

        cancelled = self.controller.inspect(cancelled=lambda: True)
        self.assertFalse(cancelled.runtime_ready)
        self.assertEqual(cancelled.error_code, "runtime.startup_cancelled")
        self.assertTrue(self.controller.snapshot.cleanup_obligations)

    def test_revalidation_timeout_does_not_reuse_expired_startup_deadline(self):
        self.assertTrue(
            self.controller.start(session_id="operation-deadline").runtime_ready
        )
        self.preflight_advance = 46.0
        failed = self.controller.inspect()
        self.assertFalse(failed.runtime_ready)
        self.assertIn("timeout", failed.error_code or "")

    def test_restart_baseline_change_and_cleanup_failure_block_new_generation(self):
        self.assertTrue(
            self.controller.start(session_id="guarded-restart").runtime_ready
        )
        self.fixture.environment["DEFAULT_CHAT_MODEL"] = "changed-model"
        changed = self.controller.restart()
        self.assertFalse(changed.runtime_ready)
        self.assertEqual(len(self.processes), 3)

        # A new clean session demonstrates that unresolved controls block spawn.
        self.fixture.environment["DEFAULT_CHAT_MODEL"] = "llama3"
        self.controller = RuntimeSessionController(
            execution_context=self.fixture.context,
            adapter=self.adapter,
            readiness_evaluator=self.readiness,
            preflight_options=self.preflight_options,
            coordinator_factory=self.coordinator_factory,
        )
        self.assertTrue(self.controller.start(session_id="cleanup-guard").runtime_ready)
        self.deny_cleanup = True
        failed = self.controller.restart()
        self.assertTrue(failed.cleanup_failed)
        self.assertEqual(len(self.processes), 6)
        self.assertTrue(self.controller.snapshot.cleanup_obligations)

    def test_old_generation_handle_cannot_control_restarted_generation(self):
        self.assertTrue(
            self.controller.start(session_id="stale-generation").runtime_ready
        )
        old = self.adapter.registry._get("stale-generation-g1", ServiceId.OLLAMA).handle
        self.assertTrue(self.controller.restart().runtime_ready)
        new = self.adapter.registry._get("stale-generation-g2", ServiceId.OLLAMA).handle
        new_process = new.platform_control
        self.assertIsNot(old, new)
        self.assertEqual(new_process.poll(), None)
        signal_count = len(
            [item for item in self.processes if item.returncode is not None]
        )
        self.assertTrue(self.adapter.graceful_shutdown(old, old.identity_evidence))
        self.assertIsNone(new_process.poll())
        self.assertEqual(
            len([item for item in self.processes if item.returncode is not None]),
            signal_count,
        )

    def test_restart_cancellation_after_cleanup_does_not_start_new_generation(self):
        self.assertTrue(
            self.controller.start(session_id="cancelled-restart").runtime_ready
        )
        before = len(self.processes)
        result = self.controller.restart(cancelled=lambda: True)
        self.assertEqual(result.session_status.value, "cancelled")
        self.assertEqual(len(self.processes), before)
        self.assertEqual(self.controller.snapshot.cleanup_obligations, ())

    def test_overlapping_session_operation_is_rejected(self):
        entered = threading.Event()
        release = threading.Event()
        report = self.fixture.report()

        def blocked_readiness(_context):
            entered.set()
            if not release.wait(timeout=2):
                raise RuntimeError("test readiness wait timed out")
            return report

        self.controller._readiness_evaluator = blocked_readiness
        worker_results = []

        def start_session():
            worker_results.append(self.controller.start(session_id="overlap-session"))

        worker = threading.Thread(
            target=start_session,
            daemon=True,
        )
        worker.start()
        self.assertTrue(entered.wait(timeout=2))
        try:
            with self.assertRaisesRegex(
                RuntimeError, "runtime.operation_already_in_progress"
            ):
                self.controller.inspect()
        finally:
            release.set()
            worker.join(timeout=3)
        self.assertFalse(worker.is_alive())
        self.assertEqual(len(worker_results), 1)
        self.assertTrue(self.controller.snapshot.process_session_id)

    def test_real_adapter_preserves_revalidation_cancel_and_timeout_codes(self):
        fixture = self.fixture
        for kind, expected in (
            ("cancel", "runtime.startup_cancelled"),
            ("timeout", "runtime.startup_timeout"),
        ):
            with self.subTest(kind=kind):
                self._assert_real_adapter_revalidation_case(fixture, kind, expected)

    def _assert_real_adapter_revalidation_case(self, fixture, kind, expected):
        now = [0.0]
        cancelled = [False]
        readiness_calls = [0]
        processes = []

        def readiness(_context):
            readiness_calls[0] += 1
            if readiness_calls[0] == 2:
                if kind == "cancel":
                    cancelled[0] = True
                else:
                    now[0] = 6.0
            return fixture.report()

        def factory(command, **kwargs):
            process = _FakePopen(command, kwargs)
            processes.append(process)
            return process

        adapter = MacOSRuntimeAdapter(
            process_factory=factory,
            identity_probe=lambda process, _pgid: (
                process.pid,
                process.pid,
                process.pid,
            ),
            platform_probe=lambda: ("Darwin", "arm64"),
            process_group_probe=lambda _group: False,
            signal_sender=lambda _group, _signal: None,
            termination_signals=(15, 9),
        )
        coordinator = RuntimeServiceCoordinator(
            adapter=adapter,
            readiness_evaluator=readiness,
            ollama_client=_FakeOllama(),
            listener_inspector=_FakeListener(),
            clock=lambda: now[0],
            startup_timeout=5.0,
            preflight_options={
                "environ": fixture.environment,
                "platform_probe": lambda: ("Darwin", "arm64"),
                "executable_probe": lambda *_args: ExecutableState.VERIFIED,
                "port_probe": lambda _endpoint: PortState.AVAILABLE,
            },
        )
        result = coordinator.start(
            fixture.evaluate(),
            f"adapter-revalidation-{kind}",
            cancelled=lambda: cancelled[0],
        )
        self.assertEqual(result.failure_code, expected)
        self.assertEqual(processes, [])

    def test_listener_inspector_requires_exact_address_and_all_owned_listeners(self):
        process = SimpleNamespace(pid=4100)
        handle = ServiceHandle(
            ServiceId.BACKEND_API,
            "listener-session",
            ServiceOwnership.OWNED,
            process,
            ProcessIdentityEvidence("test.listener", object()),
        )
        groups = {4100: (4100, 4100), 4101: (4100, 4100), 5200: (5200, 5200)}

        def inspector(output, *, rc=0, getpgid=None, getsid=None):
            temporary = tempfile.TemporaryDirectory()
            self.addCleanup(temporary.cleanup)
            lsof = Path(temporary.name) / "lsof"
            lsof.write_text("fixture", encoding="utf-8")
            runner = lambda *_args, **_kwargs: subprocess.CompletedProcess(
                ["lsof"], rc, output, ""
            )
            return ListenerInspector(
                runner=runner,
                lsof_path=lsof,
                getpgid=getpgid or (lambda pid: groups[pid][0]),
                getsid=getsid or (lambda pid: groups[pid][1]),
            )

        def listener(pid, address):
            return f"p{pid}\0f3\0n{address}\0"

        owned = inspector(listener(4100, "127.0.0.1:8000"))
        self.assertEqual(
            owned.inspect("http://localhost:8000", handle),
            ListenerEvidence.SESSION_OWNED,
        )
        descendant = inspector(listener(4101, "127.0.0.1:8000"))
        self.assertEqual(
            descendant.inspect("http://127.0.0.1:8000", handle),
            ListenerEvidence.SESSION_OWNED,
        )
        cases = (
            (
                listener(5200, "127.0.0.1:8000"),
                "http://127.0.0.1:8000",
                ListenerEvidence.OTHER,
            ),
            (
                listener(4100, "127.0.0.1:8000") + listener(5200, "127.0.0.1:8000"),
                "http://127.0.0.1:8000",
                ListenerEvidence.OTHER,
            ),
            (
                listener(4100, "[::1]:8000"),
                "http://127.0.0.1:8000",
                ListenerEvidence.OTHER,
            ),
            (
                listener(4100, "127.0.0.1:8001"),
                "http://127.0.0.1:8000",
                ListenerEvidence.OTHER,
            ),
            (
                listener(4100, "*:8000"),
                "http://127.0.0.1:8000",
                ListenerEvidence.UNKNOWN,
            ),
            ("p4100\0f3\0garbage\0", "http://127.0.0.1:8000", ListenerEvidence.UNKNOWN),
        )
        for output, endpoint, expected in cases:
            with self.subTest(output=output, endpoint=endpoint):
                self.assertEqual(inspector(output).inspect(endpoint, handle), expected)
        self.assertEqual(
            inspector("", rc=1).inspect("http://127.0.0.1:8000", handle),
            ListenerEvidence.ABSENT,
        )
        newline_separated = (
            "p4100\0\nf3\0n127.0.0.1:8000\0\np4101\0\nf5\0n127.0.0.1:8000\0\n"
        )
        self.assertEqual(
            inspector(newline_separated).inspect("http://127.0.0.1:8000", handle),
            ListenerEvidence.SESSION_OWNED,
        )
        self.assertEqual(
            inspector("p4100\0\nf3\0").inspect("http://127.0.0.1:8000", handle),
            ListenerEvidence.UNKNOWN,
        )
        self.assertEqual(
            inspector(listener(4100, "127.0.0.1:8000"), getpgid=lambda _pid: 1).inspect(
                "http://127.0.0.1:8000", handle
            ),
            ListenerEvidence.UNKNOWN,
        )

    def test_listener_inspector_is_import_safe_without_posix_capabilities(self):
        process = SimpleNamespace(pid=4100)
        handle = ServiceHandle(
            ServiceId.BACKEND_API,
            "listener-session",
            ServiceOwnership.OWNED,
            process,
            ProcessIdentityEvidence("test.listener", object()),
        )
        with patch("setup_cli.runtime.services.os", SimpleNamespace()):
            inspector = ListenerInspector()
            self.assertEqual(
                inspector.inspect("http://127.0.0.1:8000", handle),
                ListenerEvidence.UNKNOWN,
            )

    def test_listener_inspector_fails_closed_for_missing_timeout_and_unknown_pid(self):
        process = SimpleNamespace(pid=4100)
        handle = ServiceHandle(
            ServiceId.BACKEND_API,
            "listener-session",
            ServiceOwnership.OWNED,
            process,
            ProcessIdentityEvidence("test.listener", object()),
        )
        missing = ListenerInspector(
            lsof_path=Path(self.fixture.temporary.name) / "missing-lsof",
            runner=lambda *_args, **_kwargs: self.fail("missing lsof must not run"),
            getpgid=lambda pid: pid,
            getsid=lambda pid: pid,
        )
        self.assertEqual(
            missing.inspect("http://127.0.0.1:8000", handle),
            ListenerEvidence.UNKNOWN,
        )
        path = Path(self.fixture.temporary.name) / "lsof"
        path.write_text("fixture", encoding="utf-8")
        timeout = ListenerInspector(
            runner=lambda *_args, **_kwargs: (_ for _ in ()).throw(
                subprocess.TimeoutExpired("lsof", 1)
            ),
            lsof_path=path,
            getpgid=lambda pid: pid,
            getsid=lambda pid: pid,
        )
        self.assertEqual(
            timeout.inspect("http://127.0.0.1:8000", handle),
            ListenerEvidence.UNKNOWN,
        )

        def fail_identity(_pid):
            raise ProcessLookupError

        unknown_identity = ListenerInspector(
            runner=lambda *_args, **_kwargs: subprocess.CompletedProcess(
                ["lsof"], 0, "p4100\0f3\n127.0.0.1:8000\0", ""
            ),
            lsof_path=path,
            getpgid=fail_identity,
            getsid=lambda pid: pid,
        )
        self.assertEqual(
            unknown_identity.inspect("http://127.0.0.1:8000", handle),
            ListenerEvidence.UNKNOWN,
        )

    @unittest.skipUnless(
        sys.platform == "darwin" and Path("/usr/sbin/lsof").is_file(),
        "real ListenerInspector requires macOS lsof",
    )
    def test_real_macos_listener_inspector_confirms_isolated_child_listener(self):
        code = (
            "import socket,sys,time; s=socket.socket(); "
            "s.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1); "
            "s.bind(('127.0.0.1',0)); s.listen(1); "
            "print(s.getsockname()[1],flush=True); time.sleep(30)"
        )
        process = subprocess.Popen(
            [sys.executable, "-c", code],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            start_new_session=True,
        )
        self.addCleanup(self._reap_test_listener_child, process)
        self.assertEqual(os.getpgid(process.pid), process.pid)
        self.assertEqual(os.getsid(process.pid), process.pid)
        selector = selectors.DefaultSelector()
        self.addCleanup(selector.close)
        selector.register(process.stdout, selectors.EVENT_READ)
        self.assertTrue(
            selector.select(timeout=5.0), "listener child did not report port"
        )
        port_line = process.stdout.readline()
        self.assertTrue(
            port_line.strip().isdigit(),
            f"listener child exited {process.poll()} with output {port_line!r}; "
            f"stderr={process.stderr.read() if process.poll() is not None else '<running>'!r}",
        )
        port = int(port_line)
        observed = subprocess.run(
            [
                "/usr/sbin/lsof",
                "-nP",
                "-F0pfn",
                f"-iTCP:{port}",
                "-sTCP:LISTEN",
            ],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=3.0,
            env={"PATH": "/usr/bin:/bin", "LC_ALL": "C"},
            check=False,
        )
        self.assertEqual(observed.returncode, 0)
        self.assertIn("\n", observed.stdout)
        handle = ServiceHandle(
            ServiceId.BACKEND_API,
            "real-listener-inspection",
            ServiceOwnership.OWNED,
            process,
            ProcessIdentityEvidence("test.real_listener", object()),
        )
        evidence = ListenerInspector().inspect(
            f"http://127.0.0.1:{port}", handle, timeout=3.0
        )
        self.assertEqual(evidence, ListenerEvidence.SESSION_OWNED)

    @staticmethod
    def _reap_test_listener_child(process):
        if process.poll() is None:
            try:
                os.killpg(process.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
            try:
                process.wait(timeout=2.0)
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                process.wait(timeout=2.0)
        if process.stdout is not None:
            process.stdout.close()
        if process.stderr is not None:
            process.stderr.close()

    def test_session_owned_endpoint_proof_is_session_and_registry_scoped(self):
        fixture = self.fixture
        baseline = fixture.evaluate()
        adapter = _FakeAdapter()
        evidence_handle = ServiceHandle(
            ServiceId.OLLAMA,
            "other-session",
            ServiceOwnership.OWNED,
            object(),
            ProcessIdentityEvidence("test.session", object()),
        )
        evidence = EndpointEvidence(
            ServiceId.OLLAMA,
            baseline.service_plan.ollama_endpoint,
            PortState.SESSION_OWNED,
            "port.session_owned",
            "other-session",
            evidence_handle,
        )
        from setup_cli.runtime.preflight import _evaluate_session_runtime_preflight

        rejected = _evaluate_session_runtime_preflight(
            fixture.context,
            fixture.report(),
            session_id="session-current",
            owned_endpoints={ServiceId.OLLAMA: evidence},
            environ=fixture.environment,
            platform_probe=lambda: ("Darwin", "arm64"),
            executable_probe=lambda *_args: ExecutableState.VERIFIED,
            port_probe=lambda _endpoint: PortState.OCCUPIED,
        )
        self.assertFalse(rejected.allowed)
        self.assertEqual(
            rejected.blockers[0].code,
            "preflight.owned_endpoint_session_mismatch",
        )

        same_session_handle = ServiceHandle(
            ServiceId.OLLAMA,
            "session-current",
            ServiceOwnership.OWNED,
            object(),
            ProcessIdentityEvidence("test.session", object()),
        )
        mismatched = EndpointEvidence(
            ServiceId.OLLAMA,
            baseline.service_plan.ollama_endpoint + "/other",
            PortState.SESSION_OWNED,
            "port.session_owned",
            "session-current",
            same_session_handle,
        )
        mismatch_result = _evaluate_session_runtime_preflight(
            fixture.context,
            fixture.report(),
            session_id="session-current",
            owned_endpoints={ServiceId.OLLAMA: mismatched},
            environ=fixture.environment,
            platform_probe=lambda: ("Darwin", "arm64"),
            executable_probe=lambda *_args: ExecutableState.VERIFIED,
            port_probe=lambda _endpoint: PortState.OCCUPIED,
        )
        self.assertFalse(mismatch_result.allowed)
        self.assertIn(
            "preflight.owned_endpoint_evidence_invalid",
            {item.code for item in mismatch_result.blockers},
        )

        revalidator = TrustedServicePreflightRevalidator(
            context=fixture.context,
            session_id="session-current",
            baseline=baseline,
            adapter=adapter,
            readiness_evaluator=lambda _context: fixture.report(),
            listener_inspector=_FakeListener(),
            preflight_options={
                "environ": fixture.environment,
                "platform_probe": lambda: ("Darwin", "arm64"),
                "executable_probe": lambda *_args: ExecutableState.VERIFIED,
                "port_probe": lambda _endpoint: PortState.OCCUPIED,
            },
        )
        with self.assertRaisesRegex(Exception, "dependency_identity_unverified"):
            revalidator.refresh(baseline, ServiceId.BACKEND_API, (evidence_handle,))

    def test_owned_listener_must_survive_port_and_full_preflight_checks(self):
        fixture = self.fixture
        session_id = "owned-listener-refresh"
        baseline = fixture.evaluate()
        handle = ServiceHandle(
            ServiceId.OLLAMA,
            session_id,
            ServiceOwnership.OWNED,
            SimpleNamespace(pid=98765),
            ProcessIdentityEvidence("test.owned_listener", object()),
        )

        def make_adapter():
            adapter = _FakeAdapter()
            adapter.registry.current[ServiceId.OLLAMA] = handle
            return adapter

        options = {
            "environ": fixture.environment,
            "platform_probe": lambda: ("Darwin", "arm64"),
            "executable_probe": lambda *_args: ExecutableState.VERIFIED,
            "port_probe": lambda endpoint: (
                PortState.OCCUPIED
                if endpoint.endswith(":11434")
                else PortState.AVAILABLE
            ),
        }
        disappeared = _FakeListener(ListenerEvidence.ABSENT)
        probe_calls = []
        revalidator = TrustedServicePreflightRevalidator(
            context=fixture.context,
            session_id=session_id,
            baseline=baseline,
            adapter=make_adapter(),
            readiness_evaluator=lambda _context: fixture.report(),
            listener_inspector=disappeared,
            preflight_options={
                **options,
                "port_probe": lambda endpoint: (
                    probe_calls.append(endpoint) or PortState.OCCUPIED
                ),
            },
        )
        with self.assertRaisesRegex(Exception, "listener_identity_unverified"):
            revalidator.refresh(baseline, ServiceId.BACKEND_API, (handle,))
        self.assertEqual(probe_calls, [])

        changing = _FakeListener()

        def disappear_after_preflight(*args, **kwargs):
            fresh = _evaluate_session_runtime_preflight(*args, **kwargs)
            changing.state = ListenerEvidence.OTHER
            return fresh

        revalidator = TrustedServicePreflightRevalidator(
            context=fixture.context,
            session_id=session_id,
            baseline=baseline,
            adapter=make_adapter(),
            readiness_evaluator=lambda _context: fixture.report(),
            preflight_evaluator=disappear_after_preflight,
            listener_inspector=changing,
            preflight_options=options,
        )
        with self.assertRaisesRegex(Exception, "owned_listener_changed"):
            revalidator.refresh(baseline, ServiceId.BACKEND_API, (handle,))

        intact = _FakeListener()
        revalidator = TrustedServicePreflightRevalidator(
            context=fixture.context,
            session_id=session_id,
            baseline=baseline,
            adapter=make_adapter(),
            readiness_evaluator=lambda _context: fixture.report(),
            listener_inspector=intact,
            preflight_options=options,
        )
        _report, fresh = revalidator.refresh(baseline, ServiceId.BACKEND_API, (handle,))
        self.assertTrue(fresh.allowed)
        self.assertTrue(
            any(
                item.service_id == ServiceId.OLLAMA
                and item.state == PortState.SESSION_OWNED
                for item in fresh.endpoint_evidence
            )
        )

        for port_state in (PortState.AVAILABLE, PortState.UNKNOWN):
            with self.subTest(port_state=port_state):
                state_options = {
                    **options,
                    "port_probe": lambda _endpoint, state=port_state: state,
                }
                revalidator = TrustedServicePreflightRevalidator(
                    context=fixture.context,
                    session_id=session_id,
                    baseline=baseline,
                    adapter=make_adapter(),
                    readiness_evaluator=lambda _context: fixture.report(),
                    listener_inspector=_FakeListener(),
                    preflight_options=state_options,
                )
                with self.assertRaisesRegex(Exception, "owned_listener_disappeared"):
                    revalidator.refresh(baseline, ServiceId.BACKEND_API, (handle,))


class RuntimeLiveVerificationTests(unittest.TestCase):
    def setUp(self):
        self.fixture = _Fixture()
        self.addCleanup(self.fixture.cleanup)

    def test_full_runtime_verification_rechecks_health_and_listener(self):
        adapter = _FakeAdapter()
        coordinator = RuntimeServiceIntegrationTests._coordinator(
            self, adapter, ollama=_FakeOllama(), listener=_FakeListener()
        )
        baseline = RuntimeServiceIntegrationTests._preflight(self)
        started = coordinator.start(baseline, "live-verification")
        self.assertTrue(started.startup_gates_passed, repr(started))
        coordinator._revalidator._readiness_evaluator = lambda _context: self.fail(
            "health tick must not rerun full Installation Readiness / Doctor"
        )

        verified = coordinator.verify_runtime(
            baseline, started, refresh_readiness=False
        )
        self.assertTrue(verified.startup_gates_passed, repr(verified))

        coordinator._health_probe = lambda *_args: False
        failed = coordinator.verify_runtime(baseline, verified, refresh_readiness=False)
        self.assertFalse(failed.startup_gates_passed)
        self.assertEqual(failed.failure_code, "runtime.health_check_failed")
        self.assertEqual(
            next(
                item.state
                for item in failed.services
                if item.service_id == ServiceId.BACKEND_API
            ),
            ServiceState.UNHEALTHY,
        )
        self.assertEqual(len(adapter.registry.current), 2)

    def test_live_ollama_dimension_mismatch_revokes_readiness(self):
        adapter = _FakeAdapter()
        ollama = _FakeOllama(dimension=768)
        coordinator = RuntimeServiceIntegrationTests._coordinator(
            self, adapter, ollama=ollama, listener=_FakeListener()
        )
        baseline = RuntimeServiceIntegrationTests._preflight(self)
        started = coordinator.start(baseline, "dimension-live-verification")
        self.assertTrue(started.startup_gates_passed, repr(started))
        ollama.dimension = 1536
        coordinator._ollama_dimension_evidence = None

        failed = coordinator.verify_runtime(baseline, started)
        self.assertFalse(failed.startup_gates_passed)
        self.assertEqual(failed.failure_code, "runtime.ollama_dimension_mismatch")
        self.assertEqual(adapter.cleaned, [])


class RuntimeSessionControllerTests(unittest.TestCase):
    def setUp(self):
        self.fixture = _Fixture()
        self.addCleanup(self.fixture.cleanup)
        self.adapter = _FakeAdapter()
        self.started_sessions = []
        self.verify_failure = None
        self.verify_cancelled = False
        self.readiness = InstallationReadiness.READY
        self.preflight_calls = 0
        self.change_restart_baseline = False

        def readiness_evaluator(_context):
            return self.fixture.report(self.readiness)

        def preflight_evaluator(context, report, **kwargs):
            self.preflight_calls += 1
            preflight = self.fixture.evaluate(
                report,
                port_state=PortState.AVAILABLE,
                executable_probe=lambda *_args: ExecutableState.VERIFIED,
            )
            if self.change_restart_baseline and self.preflight_calls > 1:
                from dataclasses import replace

                preflight = replace(preflight, evidence_fingerprint="a" * 64)
            return preflight

        def coordinator_factory(adapter):
            parent = self

            class Coordinator:
                def start(self, preflight, session_id, *, cancelled=lambda: False):
                    parent.started_sessions.append(session_id)
                    if cancelled():
                        return ServiceIntegrationReport(
                            session_id,
                            (),
                            InstallationReadiness.READY,
                            preflight.mode,
                            "runtime.startup_cancelled",
                            True,
                        )
                    ollama = ServiceHandle(
                        ServiceId.OLLAMA, None, ServiceOwnership.EXTERNAL
                    )
                    services = [
                        ServiceResult(
                            ServiceId.OLLAMA,
                            ServiceResultStatus.REUSED,
                            ServiceState.HEALTHY,
                            ServiceOwnership.EXTERNAL,
                            handle=ollama,
                        )
                    ]
                    for service_id in (ServiceId.BACKEND_API, ServiceId.DASHBOARD):
                        control = object()
                        identity = ProcessIdentityEvidence("test.session", object())
                        handle = ServiceHandle(
                            service_id,
                            session_id,
                            ServiceOwnership.OWNED,
                            control,
                            identity,
                        )
                        parent.adapter.registry.current[service_id] = handle
                        services.append(
                            ServiceResult(
                                service_id,
                                ServiceResultStatus.STARTED,
                                ServiceState.HEALTHY,
                                ServiceOwnership.OWNED,
                                handle=handle,
                            )
                        )
                    return ServiceIntegrationReport(
                        session_id,
                        tuple(services),
                        InstallationReadiness.READY,
                        RuntimePreflightMode.FULL_STARTUP,
                    )

                def verify_runtime(
                    self,
                    baseline,
                    integration,
                    *,
                    cancelled=lambda: False,
                    refresh_readiness=True,
                ):
                    if parent.verify_failure:
                        return ServiceIntegrationReport(
                            integration.session_id,
                            integration.services,
                            integration.readiness,
                            integration.preflight_mode,
                            parent.verify_failure,
                            parent.verify_cancelled,
                        )
                    return integration

            return Coordinator()

        self.controller = RuntimeSessionController(
            execution_context=self.fixture.context,
            adapter=self.adapter,
            readiness_evaluator=readiness_evaluator,
            preflight_evaluator=preflight_evaluator,
            coordinator_factory=coordinator_factory,
        )

    def test_start_inspect_revokes_ready_and_stop_preserves_external_service(self):
        started = self.controller.start(session_id="runtime-public")
        self.assertTrue(started.runtime_ready)
        self.assertEqual(self.controller.snapshot.phase, SessionPhase.ACTIVE)

        self.verify_failure = "runtime.health_check_failed"
        inspected = self.controller.inspect()
        self.assertFalse(inspected.runtime_ready)
        self.assertEqual(inspected.session_status.value, "active")
        self.assertEqual(self.controller.snapshot.phase, SessionPhase.DEGRADED)
        self.assertEqual(len(self.adapter.registry.current), 2)

        stopped = self.controller.stop()
        self.assertEqual(stopped.session_status.value, "completed")
        self.assertFalse(stopped.runtime_ready)
        self.assertEqual(
            [item.state for item in stopped.services],
            [ServiceState.HEALTHY, ServiceState.STOPPED, ServiceState.STOPPED],
        )
        self.assertEqual(stopped.services[0].ownership, ServiceOwnership.EXTERNAL)
        self.assertEqual(self.adapter.registry.current, {})

    def test_restart_uses_new_generation_after_confirmed_cleanup(self):
        first = self.controller.start(session_id="runtime-public")
        self.assertTrue(first.runtime_ready)
        restarted = self.controller.restart()
        self.assertTrue(restarted.runtime_ready)
        self.assertEqual(
            self.started_sessions,
            ["runtime-public-g1", "runtime-public-g2"],
        )
        self.assertEqual(self.controller.snapshot.generation, 2)
        self.assertTrue(restarted.runtime_ready)

    def test_cleanup_failure_blocks_new_generation(self):
        self.controller.start(session_id="runtime-public")
        self.adapter.cleanup_fails = True
        result = self.controller.restart()
        self.assertTrue(result.cleanup_failed)
        self.assertEqual(len(self.started_sessions), 1)
        self.assertTrue(self.controller.snapshot.cleanup_obligations)

    def test_failed_start_is_not_rewritten_as_completed_and_can_restart_cleanly(self):
        self.verify_failure = "runtime.health_check_failed"
        failed = self.controller.start(session_id="failed-generation")
        self.assertEqual(failed.session_status.value, "failed")
        self.assertEqual(failed.error_code, "runtime.health_check_failed")
        self.assertFalse(failed.cleanup_failed)

        self.verify_failure = None
        restarted = self.controller.restart()
        self.assertTrue(restarted.runtime_ready)
        self.assertEqual(
            self.started_sessions,
            ["failed-generation-g1", "failed-generation-g2"],
        )

    def test_restart_rejects_changed_launch_baseline(self):
        self.controller.start(session_id="runtime-public")
        self.change_restart_baseline = True
        result = self.controller.restart()
        self.assertFalse(result.runtime_ready)
        self.assertEqual(result.error_code, "runtime.launch_baseline_changed")
        self.assertEqual(len(self.started_sessions), 1)
        self.assertEqual(self.controller.snapshot.cleanup_obligations, ())

    def test_readiness_failure_and_restart_cancellation_do_not_spawn(self):
        self.readiness = InstallationReadiness.NOT_READY
        result = self.controller.start(session_id="not-ready")
        self.assertEqual(result.session_status.value, "incomplete")
        self.assertEqual(self.started_sessions, [])

        self.readiness = InstallationReadiness.READY
        self.controller = RuntimeSessionController(
            execution_context=self.fixture.context,
            adapter=self.adapter,
            readiness_evaluator=lambda _context: self.fixture.report(),
            preflight_evaluator=lambda context, report, **_kwargs: (
                self.fixture.evaluate(
                    report,
                    port_state=PortState.AVAILABLE,
                    executable_probe=lambda *_args: ExecutableState.VERIFIED,
                )
            ),
            coordinator_factory=self.controller._coordinator_factory,
        )
        self.controller.start(session_id="cancel-restart")
        cancelled = self.controller.restart(cancelled=lambda: True)
        self.assertEqual(cancelled.session_status.value, "cancelled")
        self.assertEqual(len(self.started_sessions), 1)

    def test_cancellation_after_readiness_or_preflight_prevents_spawn(self):
        cancelled = [False]

        def readiness(_context):
            report = self.fixture.report()
            cancelled[0] = True
            return report

        controller = RuntimeSessionController(
            execution_context=self.fixture.context,
            adapter=self.adapter,
            readiness_evaluator=readiness,
            preflight_evaluator=lambda *_args, **_kwargs: self.fail(
                "cancelled readiness must not proceed to preflight"
            ),
            coordinator_factory=self.controller._coordinator_factory,
        )
        result = controller.start(
            session_id="cancel-after-readiness", cancelled=lambda: cancelled[0]
        )
        self.assertEqual(result.session_status.value, "cancelled")
        self.assertEqual(self.started_sessions, [])

        cancelled[0] = False

        def preflight(context, report, **_kwargs):
            result = self.fixture.evaluate(
                report,
                port_state=PortState.AVAILABLE,
                executable_probe=lambda *_args: ExecutableState.VERIFIED,
            )
            cancelled[0] = True
            return result

        controller = RuntimeSessionController(
            execution_context=self.fixture.context,
            adapter=self.adapter,
            readiness_evaluator=lambda _context: self.fixture.report(),
            preflight_evaluator=preflight,
            coordinator_factory=self.controller._coordinator_factory,
        )
        result = controller.start(
            session_id="cancel-after-preflight", cancelled=lambda: cancelled[0]
        )
        self.assertEqual(result.session_status.value, "cancelled")
        self.assertEqual(self.started_sessions, [])

    def test_keyboard_interrupt_from_readiness_preflight_or_factory_is_structured(self):
        interrupt = lambda *_args, **_kwargs: (_ for _ in ()).throw(KeyboardInterrupt)
        variants = (
            (
                interrupt,
                self.controller._preflight_evaluator,
                self.controller._coordinator_factory,
            ),
            (
                lambda _context: self.fixture.report(),
                interrupt,
                self.controller._coordinator_factory,
            ),
            (
                lambda _context: self.fixture.report(),
                self.controller._preflight_evaluator,
                interrupt,
            ),
        )
        for index, (readiness, preflight, factory) in enumerate(variants):
            with self.subTest(stage=index):
                controller = RuntimeSessionController(
                    execution_context=self.fixture.context,
                    adapter=self.adapter,
                    readiness_evaluator=readiness,
                    preflight_evaluator=preflight,
                    coordinator_factory=factory,
                )
                result = controller.start(session_id=f"interrupt-{index}")
                self.assertEqual(result.session_status.value, "cancelled")
                self.assertFalse(result.cleanup_failed)
                self.assertEqual(controller.snapshot.cleanup_obligations, ())

    def test_inspection_interruption_retains_owned_cleanup_duties(self):
        self.controller.start(session_id="inspect-interrupt")
        self.controller._coordinator.verify_runtime = lambda *_args, **_kwargs: (
            _raise_keyboard_interrupt()
        )
        inspected = self.controller.inspect()
        self.assertFalse(inspected.runtime_ready)
        self.assertEqual(inspected.error_code, "runtime.startup_cancelled")
        self.assertEqual(self.controller.snapshot.phase, SessionPhase.DEGRADED)
        self.assertTrue(self.controller.snapshot.cleanup_obligations)
        stopped = self.controller.stop()
        self.assertFalse(stopped.cleanup_failed)

    def test_cleanup_interruption_preserves_obligations_and_session_failure(self):
        self.controller.start(session_id="cleanup-interrupt")
        self.adapter.cleanup_interrupts = True
        stopped = self.controller.stop()
        self.assertTrue(stopped.cleanup_failed)
        self.assertEqual(stopped.session_status.value, "failed")
        self.assertTrue(self.controller.snapshot.cleanup_obligations)
        self.assertTrue(self.controller.snapshot.integration.cleanup_failures)
        self.assertEqual(self.controller.snapshot.phase, SessionPhase.FAILED)

    def test_failed_start_cleanup_mixed_results_keep_failure_and_obligations(self):
        self.verify_failure = "runtime.startup_cancelled"
        self.verify_cancelled = True

        def mixed_cleanup(session_id):
            self.adapter.registry.current.pop(ServiceId.DASHBOARD, None)
            return SessionCleanupReport(
                session_id,
                cleaned=(ServiceId.DASHBOARD,),
                failures=(
                    CleanupFailure(ServiceId.BACKEND_API, "runtime.cleanup_failed"),
                ),
            )

        self.adapter.cleanup_session = mixed_cleanup
        result = self.controller.start(session_id="mixed-start-cleanup")
        self.assertEqual(result.session_status.value, "failed")
        self.assertTrue(result.cleanup_failed)
        self.assertEqual(result.error_code, "runtime.startup_cancelled")
        self.assertTrue(self.controller.snapshot.integration.cancelled)
        self.assertEqual(
            next(
                item.state
                for item in result.services
                if item.service_id == ServiceId.DASHBOARD
            ),
            ServiceState.STOPPED,
        )
        self.assertEqual(
            next(
                item.status
                for item in result.services
                if item.service_id == ServiceId.BACKEND_API
            ),
            ServiceResultStatus.CLEANUP_FAILED,
        )
        self.assertEqual(
            self.controller.snapshot.cleanup_obligations,
            (ServiceId.BACKEND_API,),
        )
        retried = self.controller.restart()
        self.assertTrue(retried.cleanup_failed)
        self.assertEqual(self.started_sessions, ["mixed-start-cleanup-g1"])


def _raise_keyboard_interrupt():
    raise KeyboardInterrupt


def _free_loopback_port():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as candidate:
        candidate.bind(("127.0.0.1", 0))
        return candidate.getsockname()[1]


def _create_server_side_time_wait_port(test_case):
    server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    accepted = threading.Event()
    worker = None
    client = None

    def close_server_connection():
        try:
            connection, _peer = server.accept()
        except OSError:
            return
        accepted.set()
        connection.close()

    try:
        server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        server.settimeout(2)
        server.bind(("127.0.0.1", 0))
        server.listen(1)
        port = server.getsockname()[1]
        worker = threading.Thread(target=close_server_connection, daemon=True)
        worker.start()
        client = socket.create_connection(("127.0.0.1", port), timeout=2)
        client.settimeout(2)
        test_case.assertTrue(accepted.wait(2), "test server did not accept connection")
        test_case.assertEqual(client.recv(1), b"")
    finally:
        if client is not None:
            client.close()
        server.close()
        if worker is not None:
            worker.join(timeout=2)
    test_case.assertFalse(worker.is_alive(), "test socket thread did not finish")

    test_case.assertTrue(
        _wait_for_time_wait_local_port(test_case, port),
        "test did not establish server-side TIME_WAIT for its local port",
    )
    binder = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        with test_case.assertRaises(OSError) as raised:
            binder.bind(("127.0.0.1", port))
        test_case.assertEqual(raised.exception.errno, errno.EADDRINUSE)
    finally:
        binder.close()
    test_case.assertEqual(_port_state(f"http://127.0.0.1:{port}"), PortState.AVAILABLE)
    return port


def _wait_for_time_wait_local_port(test_case, port):
    deadline = time.monotonic() + 2
    while time.monotonic() < deadline:
        result = subprocess.run(
            ["/usr/sbin/netstat", "-anv", "-p", "tcp"],
            capture_output=True,
            text=True,
            timeout=1,
            check=False,
        )
        test_case.assertEqual(result.returncode, 0, "netstat failed")
        if any(
            _netstat_local_port_and_state(line) == ("127.0.0.1", port, "TIME_WAIT")
            for line in result.stdout.splitlines()
        ):
            return True
        time.sleep(0.02)
    return False


def _netstat_local_port_and_state(line):
    fields = line.split()
    if len(fields) < 7 or not fields[0].startswith("tcp"):
        return None
    local_address = fields[3]
    local_port = local_address.rsplit(".", 1)[-1]
    if not local_port.isdigit():
        return None
    return local_address.rsplit(".", 1)[0], int(local_port), fields[5]


if __name__ == "__main__":
    unittest.main()
