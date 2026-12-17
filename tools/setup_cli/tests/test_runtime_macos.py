import errno
import os
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from setup_cli.installation.context import ExecutionContext
from setup_cli.runtime.macos import (
    MacOSRuntimeAdapter,
    RuntimeLifecycleError,
    RuntimeProcessRegistry,
    _process_group_exists,
)
from setup_cli.runtime.models import (
    ServiceHandle,
    ServiceId,
    ServiceOwnership,
    ServiceSpec,
    ServiceState,
)
from setup_cli.runtime.preflight import (
    EndpointEvidence,
    PortState,
    RuntimePreflightMode,
    RuntimePreflightResult,
    RuntimeServicePlan,
)

_FAKE_SIGTERM = 15
_FAKE_SIGKILL = 9


class FakeProcess:
    _next_pid = 700_000

    def __init__(self, command, kwargs, *, ignore_term=False, fail_wait=False):
        type(self)._next_pid += 1
        self.pid = type(self)._next_pid
        self.command = tuple(command)
        self.kwargs = kwargs
        self.returncode = None
        self.ignore_term = ignore_term
        self.fail_wait = fail_wait

    def poll(self):
        return self.returncode

    def wait(self, timeout=None):
        if self.fail_wait or self.returncode is None:
            raise subprocess.TimeoutExpired(self.command, timeout)
        return self.returncode

    def terminate(self):
        if not self.ignore_term:
            self.returncode = -_FAKE_SIGTERM

    def kill(self):
        self.returncode = -_FAKE_SIGKILL


class RuntimeMacOSTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name) / "repository"
        (self.root / "apps/api").mkdir(parents=True)
        (self.root / "apps/dashboard").mkdir()
        self.context = ExecutionContext(
            self.root,
            node_path=self._executable(".runtime/node"),
            pnpm_path=self._executable(".runtime/pnpm.cjs"),
            api_python_path=self._executable("apps/api/.venv/bin/python"),
            ollama_path=self._executable(".runtime/ollama"),
        )
        self.preflight = self._preflight()
        self.processes = []
        self.signals = []
        self.registry = RuntimeProcessRegistry()

    def _executable(self, relative):
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        path.chmod(0o700)
        return path

    def _preflight(
        self,
        mode=RuntimePreflightMode.FULL_STARTUP,
        *,
        ollama_port_state=PortState.AVAILABLE,
        ollama_reuse_candidate=None,
    ):
        ollama = self.root / ".runtime/ollama"
        python = self.root / "apps/api/.venv/bin/python"
        node = self.root / ".runtime/node"
        pnpm = self.root / ".runtime/pnpm.cjs"
        services = (
            ServiceSpec(
                ServiceId.OLLAMA,
                (str(ollama), "serve"),
                self.root,
                endpoint="http://localhost:11434",
                execution_context=self.context,
            ),
            ServiceSpec(
                ServiceId.BACKEND_API,
                (
                    str(python),
                    "-m",
                    "uvicorn",
                    "src.main:app",
                    "--host",
                    "127.0.0.1",
                    "--port",
                    "8000",
                ),
                self.root / "apps/api",
                endpoint="http://localhost:8000",
                dependencies=(ServiceId.OLLAMA,),
                execution_context=self.context,
            ),
            ServiceSpec(
                ServiceId.DASHBOARD,
                (
                    str(node),
                    str(pnpm),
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
                self.root,
                endpoint="http://localhost:3000",
                dependencies=(ServiceId.BACKEND_API,),
                execution_context=self.context,
            ),
        )
        allowed = (
            (ServiceId.OLLAMA,)
            if mode == RuntimePreflightMode.OLLAMA_DEFERRED
            else (
                ServiceId.OLLAMA,
                ServiceId.BACKEND_API,
                ServiceId.DASHBOARD,
            )
        )
        plan = RuntimeServicePlan(
            services=services,
            execution_context=self.context,
            mode=mode,
            authorized_services=allowed,
            ollama_reuse_candidate=(
                ollama_port_state is PortState.OCCUPIED
                if ollama_reuse_candidate is None
                else ollama_reuse_candidate
            ),
            ollama_endpoint="http://localhost:11434",
            ollama_bind_host="127.0.0.1",
            ollama_bind_port=11434,
            ollama_host_environment="127.0.0.1:11434",
            api_endpoint="http://localhost:8000",
            dashboard_endpoint="http://localhost:3000",
            api_bind_host="127.0.0.1",
            dashboard_bind_host="127.0.0.1",
        )
        return RuntimePreflightResult(
            mode,
            pending_requirements=("ollama.models_available",)
            if mode == RuntimePreflightMode.OLLAMA_DEFERRED
            else (),
            execution_context=self.context,
            service_plan=plan,
            endpoint_evidence=(
                EndpointEvidence(
                    ServiceId.OLLAMA,
                    "http://localhost:11434",
                    ollama_port_state,
                    "port.available",
                ),
                EndpointEvidence(
                    ServiceId.BACKEND_API,
                    "http://localhost:8000",
                    PortState.AVAILABLE,
                    "port.available",
                ),
                EndpointEvidence(
                    ServiceId.DASHBOARD,
                    "http://localhost:3000",
                    PortState.AVAILABLE,
                    "port.available",
                ),
            ),
            evidence_fingerprint="a" * 64,
            assessment_fingerprint="b" * 64,
        )

    def _factory(self, **options):
        def create(command, **kwargs):
            process = FakeProcess(command, kwargs, **options)
            self.processes.append(process)
            return process

        return create

    def _sender(self, *, fail_services=()):
        def send(group_id, sig):
            self.signals.append((group_id, sig))
            process = next((p for p in self.processes if p.pid == group_id), None)
            if process is None or process in fail_services:
                raise PermissionError
            if sig == _FAKE_SIGKILL or not process.ignore_term:
                process.returncode = -sig

        return send

    def _adapter(self, **kwargs):
        defaults = {
            "preflight_revalidator": lambda report, _service, _handles: replace(report),
            "process_factory": self._factory(),
            "identity_probe": lambda process, group: (
                process.pid,
                group,
                group,
            ),
            "platform_probe": lambda: ("Darwin", "arm64"),
            "signal_sender": self._sender(),
            "process_group_probe": lambda _group: False,
            "termination_signals": (_FAKE_SIGTERM, _FAKE_SIGKILL),
            "registry": self.registry,
        }
        defaults.update(kwargs)
        return MacOSRuntimeAdapter(**defaults)

    def test_platform_is_explicit_and_unsupported_fails_before_spawn(self):
        adapter = self._adapter(platform_probe=lambda: ("Linux", "arm64"))
        with self.assertRaisesRegex(
            RuntimeLifecycleError, "runtime.platform_unsupported"
        ):
            adapter.start(self.preflight, ServiceId.OLLAMA, "session-a")
        self.assertEqual(self.processes, [])

    def test_authorized_spawn_uses_fixed_argv_cwd_env_and_isolated_session(self):
        before = os.environ.copy()
        adapter = self._adapter()
        handle = adapter.start(self.preflight, ServiceId.OLLAMA, "session-a")
        self.assertEqual(handle.ownership, ServiceOwnership.OWNED)
        process = self.processes[0]
        self.assertEqual(process.command, (str(self.context.ollama_path), "serve"))
        self.assertEqual(process.kwargs["cwd"], self.root)
        self.assertEqual(process.kwargs["env"]["OLLAMA_HOST"], "127.0.0.1:11434")
        self.assertIs(process.kwargs["stdin"], subprocess.DEVNULL)
        self.assertIs(process.kwargs["stdout"], subprocess.DEVNULL)
        self.assertIs(process.kwargs["stderr"], subprocess.DEVNULL)
        self.assertIs(process.kwargs["shell"], False)
        self.assertIs(process.kwargs["start_new_session"], True)
        self.assertEqual(os.environ.copy(), before)
        self.assertEqual(adapter.state(ServiceId.OLLAMA, handle), ServiceState.STARTING)

    def test_approved_ollama_host_is_per_process_and_conflicting_inherited_value_fails(
        self,
    ):
        with patch.dict(os.environ, {"OLLAMA_HOST": "localhost:11434"}):
            adapter = self._adapter()
            handle = adapter.start(self.preflight, ServiceId.OLLAMA, "session-a")
            self.assertEqual(
                self.processes[-1].kwargs["env"]["OLLAMA_HOST"], "127.0.0.1:11434"
            )
            self.assertIsNotNone(adapter.verify_ownership(handle))
        with patch.dict(os.environ, {"OLLAMA_HOST": "0.0.0.0:11434"}):
            adapter = self._adapter()
            with self.assertRaisesRegex(
                RuntimeLifecycleError, "runtime.ollama_bind_mismatch"
            ):
                adapter.start(self.preflight, ServiceId.OLLAMA, "session-b")
            self.assertEqual(len(self.processes), 1)

    def test_deferred_preflight_cannot_start_api_or_dashboard(self):
        adapter = self._adapter()
        deferred = self._preflight(RuntimePreflightMode.OLLAMA_DEFERRED)
        for service_id in (ServiceId.BACKEND_API, ServiceId.DASHBOARD):
            with (
                self.subTest(service_id=service_id),
                self.assertRaises(RuntimeLifecycleError),
            ):
                adapter.start(deferred, service_id, "session-a")
        self.assertEqual(self.processes, [])

    def test_deferred_owned_ollama_remains_owned_after_full_preflight(self):
        seen_handles = []

        full = self._preflight(
            RuntimePreflightMode.FULL_STARTUP,
            ollama_port_state=PortState.OCCUPIED,
            ollama_reuse_candidate=True,
        )

        def revalidate(report, _service, handles):
            seen_handles.append(handles)
            if report.mode is RuntimePreflightMode.OLLAMA_DEFERRED:
                return replace(report)
            return replace(full)

        adapter = self._adapter(preflight_revalidator=revalidate)
        deferred = self._preflight(RuntimePreflightMode.OLLAMA_DEFERRED)
        self.assertEqual(deferred.endpoint_evidence[0].state, PortState.AVAILABLE)
        self.assertFalse(deferred.service_plan.ollama_reuse_candidate)
        self.assertEqual(deferred.evidence_fingerprint, full.evidence_fingerprint)
        first = adapter.start(deferred, ServiceId.OLLAMA, "session-a")
        second = adapter.start(full, ServiceId.OLLAMA, "session-a")
        self.assertIs(first, second)
        self.assertIs(first.ownership, ServiceOwnership.OWNED)
        self.assertEqual(len(self.processes), 1)
        self.assertEqual(seen_handles, [(), (first,)])

    def test_owned_ollama_rejects_changed_input_fingerprint_without_losing_ownership(
        self,
    ):
        full = self._preflight(
            RuntimePreflightMode.FULL_STARTUP,
            ollama_port_state=PortState.OCCUPIED,
            ollama_reuse_candidate=True,
        )

        def revalidate(report, _service, _handles):
            if report.mode is RuntimePreflightMode.OLLAMA_DEFERRED:
                return replace(report)
            return replace(report, evidence_fingerprint="d" * 64)

        adapter = self._adapter(preflight_revalidator=revalidate)
        deferred = self._preflight(RuntimePreflightMode.OLLAMA_DEFERRED)
        owned = adapter.start(deferred, ServiceId.OLLAMA, "session-a")
        with self.assertRaisesRegex(
            RuntimeLifecycleError, "runtime.preflight_revalidation_failed"
        ):
            adapter.start(full, ServiceId.OLLAMA, "session-a")
        self.assertEqual(len(self.processes), 1)
        self.assertIsNotNone(adapter.registry._get_handle(owned))
        self.assertIs(adapter.verify_ownership(owned), owned.identity_evidence)

    def test_unregistered_occupied_ollama_requires_service_identity_integration(self):
        occupied = self._preflight(
            ollama_port_state=PortState.OCCUPIED,
            ollama_reuse_candidate=True,
        )
        adapter = self._adapter(
            preflight_revalidator=lambda _old, _service, _handles: replace(occupied)
        )
        with self.assertRaisesRegex(
            RuntimeLifecycleError, "runtime.ollama_reuse_required"
        ):
            adapter.start(occupied, ServiceId.OLLAMA, "session-a")
        self.assertEqual(self.processes, [])

    def test_revalidator_cannot_return_previous_report_object(self):
        adapter = self._adapter(
            preflight_revalidator=lambda report, _service, _handles: report
        )
        with self.assertRaisesRegex(
            RuntimeLifecycleError, "runtime.preflight_revalidation_failed"
        ):
            adapter.start(self.preflight, ServiceId.OLLAMA, "session-a")
        self.assertEqual(self.processes, [])

    def test_preflight_revalidation_is_mandatory_and_must_preserve_context_and_inputs(
        self,
    ):
        no_revalidator = self._adapter(preflight_revalidator=None)
        with self.assertRaisesRegex(
            RuntimeLifecycleError, "runtime.preflight_revalidator_required"
        ):
            no_revalidator.start(self.preflight, ServiceId.OLLAMA, "session-a")

        wrong = self._adapter(
            preflight_revalidator=lambda report, _service, _handles: (
                RuntimePreflightResult(
                    report.mode,
                    blockers=(),
                    pending_requirements=report.pending_requirements,
                    execution_context=ExecutionContext(self.root),
                    service_plan=report.service_plan,
                    endpoint_evidence=report.endpoint_evidence,
                    evidence_fingerprint=report.evidence_fingerprint,
                    assessment_fingerprint=report.assessment_fingerprint,
                )
            )
        )
        with self.assertRaisesRegex(
            RuntimeLifecycleError, "runtime.preflight_revalidation_failed"
        ):
            wrong.start(self.preflight, ServiceId.OLLAMA, "session-a")

    def test_executable_or_cwd_change_during_revalidation_blocks_spawn(self):
        def remove_executable(report, _service, _handles):
            self.context.ollama_path.unlink()
            return replace(report)

        adapter = self._adapter(preflight_revalidator=remove_executable)
        with self.assertRaisesRegex(
            RuntimeLifecycleError, "runtime.executable_unavailable"
        ):
            adapter.start(self.preflight, ServiceId.OLLAMA, "session-a")
        self.assertEqual(self.processes, [])

    def test_registration_and_identity_failures_clean_partial_process(self):
        adapter = self._adapter(identity_probe=lambda _process, _group: None)
        with self.assertRaisesRegex(
            RuntimeLifecycleError, "runtime.process_identity_unverified"
        ):
            adapter.start(self.preflight, ServiceId.OLLAMA, "session-a")
        self.assertEqual(self.processes[0].poll(), -_FAKE_SIGTERM)
        self.assertEqual(adapter.registry.entries("session-a"), ())

        class BrokenRegistry(RuntimeProcessRegistry):
            def _reserve(self, _session_id, _service_id, _process, _launch_spec):
                raise RuntimeError("opaque registry failure")

        broken = self._adapter(registry=BrokenRegistry())
        with self.assertRaisesRegex(
            RuntimeLifecycleError, "runtime.partial_start_failed"
        ):
            broken.start(self.preflight, ServiceId.OLLAMA, "session-b")
        self.assertEqual(self.processes[-1].poll(), -_FAKE_SIGTERM)

        class BrokenHandleRegistry(RuntimeProcessRegistry):
            def _attach_identity(self, _entry, _snapshot):
                raise RuntimeError("opaque handle construction failure")

        broken_handle = self._adapter(registry=BrokenHandleRegistry())
        with self.assertRaisesRegex(
            RuntimeLifecycleError, "runtime.partial_start_failed"
        ):
            broken_handle.start(self.preflight, ServiceId.OLLAMA, "session-c")
        self.assertEqual(self.processes[-1].poll(), -_FAKE_SIGTERM)

    def test_spawn_failure_does_not_register_a_process(self):
        def fail_spawn(_command, **_kwargs):
            raise OSError("private spawn detail")

        adapter = self._adapter(process_factory=fail_spawn)
        with self.assertRaisesRegex(
            RuntimeLifecycleError, "runtime.process_start_failed"
        ):
            adapter.start(self.preflight, ServiceId.OLLAMA, "session-a")
        self.assertEqual(adapter.registry.entries("session-a"), ())
        self.assertEqual(self.processes, [])

    def test_interruption_after_spawn_keeps_cleanup_duty_and_terminates(self):
        def interrupt_after_spawn(_process, _group):
            raise KeyboardInterrupt

        adapter = self._adapter(identity_probe=interrupt_after_spawn)
        with self.assertRaises(KeyboardInterrupt):
            adapter.start(self.preflight, ServiceId.OLLAMA, "session-a")
        self.assertEqual(self.processes[0].poll(), -_FAKE_SIGTERM)
        self.assertEqual(adapter.registry.entries("session-a"), ())

    def test_partial_cleanup_failure_is_structured_and_registry_retains_control(self):
        adapter = self._adapter(
            identity_probe=lambda _process, _group: None,
            process_factory=self._factory(ignore_term=True, fail_wait=True),
        )
        adapter._process_group_probe = lambda _group: True
        with patch("setup_cli.runtime.macos._process_group_exists", return_value=True):
            with self.assertRaises(RuntimeLifecycleError) as raised:
                adapter.start(self.preflight, ServiceId.OLLAMA, "session-a")
            self.assertTrue(raised.exception.cleanup_failed)
            report = adapter.cleanup_session("session-a")
        self.assertFalse(report.succeeded)
        self.assertEqual(report.failures[0].code, "runtime.partial_cleanup_failed")

    def test_partial_start_leader_exit_does_not_claim_group_cleanup(self):
        class BrokenRegistry(RuntimeProcessRegistry):
            def _reserve(self, session_id, service_id, process, launch_spec):
                raise RuntimeError("reservation failed")

        adapter = self._adapter(
            registry=BrokenRegistry(),
            signal_sender=self._sender(),
        )
        adapter._process_group_probe = lambda _group: True
        with patch("setup_cli.runtime.macos._process_group_exists", return_value=True):
            with self.assertRaises(RuntimeLifecycleError) as raised:
                adapter.start(self.preflight, ServiceId.OLLAMA, "session-a")
            self.assertTrue(raised.exception.cleanup_failed)
            with self.assertRaisesRegex(
                RuntimeLifecycleError, "runtime.cleanup_pending"
            ):
                adapter.start(self.preflight, ServiceId.OLLAMA, "session-a")
            report = adapter.cleanup_session("session-a")
        self.assertFalse(report.succeeded)
        self.assertEqual(len(adapter._pending_controls), 1)

    def test_registry_reservation_that_raises_after_insert_keeps_and_cleans_entry(self):
        class InsertThenFailRegistry(RuntimeProcessRegistry):
            def _reserve(self, session_id, service_id, process, launch_spec):
                super()._reserve(session_id, service_id, process, launch_spec)
                raise RuntimeError("post-registration failure")

        adapter = self._adapter(registry=InsertThenFailRegistry())
        with self.assertRaisesRegex(
            RuntimeLifecycleError, "runtime.partial_start_failed"
        ):
            adapter.start(self.preflight, ServiceId.OLLAMA, "session-a")
        self.assertEqual(self.processes[0].poll(), -_FAKE_SIGTERM)
        self.assertEqual(adapter.registry.entries("session-a"), ())

    def test_shutdown_timeouts_must_be_finite_positive_numbers(self):
        for timeout in (0, -1, float("nan"), float("inf"), -float("inf")):
            with self.subTest(timeout=timeout), self.assertRaises(ValueError):
                self._adapter(graceful_timeout=timeout)

    def test_pending_controls_are_not_cleaned_twice_when_registry_has_entry(self):
        adapter = self._adapter()
        handle = adapter.start(self.preflight, ServiceId.OLLAMA, "session-a")
        adapter._pending_controls.append(
            ("session-a", ServiceId.OLLAMA, handle.platform_control)
        )
        with patch("setup_cli.runtime.macos._process_group_exists", return_value=False):
            report = adapter.cleanup_session("session-a")
        self.assertTrue(report.succeeded)
        self.assertEqual(report.cleaned, (ServiceId.OLLAMA,))
        self.assertEqual(self.signals, [(handle.platform_control.pid, _FAKE_SIGTERM)])

    def test_ownership_requires_exact_session_registry_handle_and_identity(self):
        adapter = self._adapter()
        handle = adapter.start(self.preflight, ServiceId.OLLAMA, "session-a")
        self.assertIsNotNone(adapter.verify_ownership(handle))
        wrong_session = ServiceHandle(
            handle.service_id,
            "session-b",
            handle.ownership,
            handle.platform_control,
            handle.identity_evidence,
        )
        unregistered = ServiceHandle(
            ServiceId.BACKEND_API,
            "session-a",
            ServiceOwnership.OWNED,
            handle.platform_control,
            handle.identity_evidence,
        )
        self.assertIsNone(adapter.verify_ownership(wrong_session))
        self.assertIsNone(adapter.verify_ownership(unregistered))
        external = ServiceHandle(ServiceId.OLLAMA, None, ServiceOwnership.EXTERNAL)
        unknown = ServiceHandle(ServiceId.OLLAMA, None, ServiceOwnership.UNKNOWN)
        self.assertIsNone(adapter.verify_ownership(external))
        self.assertIsNone(adapter.verify_ownership(unknown))
        self.assertFalse(adapter.graceful_shutdown(external, handle.identity_evidence))
        self.assertFalse(adapter.force_cleanup(unknown, handle.identity_evidence))

    def test_identity_and_group_mismatch_never_signals(self):
        snapshots = {}

        def changing_identity(process, group):
            current = snapshots.get(process.pid, (process.pid, group, group))
            return current

        adapter = self._adapter(identity_probe=changing_identity)
        handle = adapter.start(self.preflight, ServiceId.OLLAMA, "session-a")
        snapshots[self.processes[0].pid] = (
            self.processes[0].pid,
            self.processes[0].pid + 1,
            self.processes[0].pid,
        )
        self.assertIsNone(adapter.verify_ownership(handle))
        self.assertFalse(adapter.graceful_shutdown(handle, handle.identity_evidence))
        self.assertEqual(self.signals, [])

    def test_same_pid_with_replaced_process_control_is_not_owned(self):
        adapter = self._adapter()
        handle = adapter.start(self.preflight, ServiceId.OLLAMA, "session-a")
        entry = adapter.registry._get("session-a", ServiceId.OLLAMA)
        replacement = FakeProcess(handle.platform_control.command, {})
        replacement.pid = handle.platform_control.pid
        entry.process = replacement
        self.assertIsNone(adapter.verify_ownership(handle))
        self.assertFalse(adapter.graceful_shutdown(handle, handle.identity_evidence))
        self.assertEqual(self.signals, [])

    def test_graceful_shutdown_is_bounded_and_repeatable(self):
        adapter = self._adapter()
        handle = adapter.start(self.preflight, ServiceId.OLLAMA, "session-a")
        with patch("setup_cli.runtime.macos._process_group_exists", return_value=False):
            self.assertTrue(adapter.graceful_shutdown(handle, handle.identity_evidence))
            self.assertTrue(adapter.graceful_shutdown(handle, handle.identity_evidence))
            self.assertEqual(
                adapter.state(ServiceId.OLLAMA, handle), ServiceState.STOPPED
            )
        self.assertEqual(self.signals, [(self.processes[0].pid, _FAKE_SIGTERM)])

    def test_completed_handle_identity_is_exact_and_generation_scoped(self):
        adapter = self._adapter()
        old_handle = adapter.start(self.preflight, ServiceId.OLLAMA, "session-a")
        with patch("setup_cli.runtime.macos._process_group_exists", return_value=False):
            self.assertTrue(
                adapter.graceful_shutdown(old_handle, old_handle.identity_evidence)
            )
            self.assertTrue(
                adapter.graceful_shutdown(old_handle, old_handle.identity_evidence)
            )
            forged = ServiceHandle(
                old_handle.service_id,
                old_handle.session_id,
                old_handle.ownership,
                old_handle.platform_control,
                old_handle.identity_evidence,
            )
            self.assertFalse(
                adapter.graceful_shutdown(forged, forged.identity_evidence)
            )
            self.assertIs(adapter.state(ServiceId.OLLAMA, None), ServiceState.UNKNOWN)
            new_handle = adapter.start(self.preflight, ServiceId.OLLAMA, "session-a")
            self.assertIsNot(old_handle, new_handle)
            self.assertFalse(
                adapter.graceful_shutdown(old_handle, old_handle.identity_evidence)
            )
        self.assertEqual(len(self.processes), 2)

    def test_force_cleanup_revalidates_after_graceful_timeout(self):
        adapter = self._adapter(
            process_factory=self._factory(ignore_term=True),
            signal_sender=self._sender(),
            graceful_timeout=0.01,
        )
        handle = adapter.start(self.preflight, ServiceId.OLLAMA, "session-a")
        with patch("setup_cli.runtime.macos._process_group_exists", return_value=False):
            self.assertFalse(
                adapter.graceful_shutdown(handle, handle.identity_evidence)
            )
            self.assertTrue(adapter.force_cleanup(handle, handle.identity_evidence))
        self.assertEqual(
            [sig for _group, sig in self.signals],
            [_FAKE_SIGTERM, _FAKE_SIGKILL],
        )

    def test_force_cleanup_refuses_changed_identity_or_permission_error(self):
        snapshots = {}

        def changing_identity(process, group):
            return snapshots.get(process.pid, (process.pid, group, group))

        adapter = self._adapter(
            process_factory=self._factory(ignore_term=True),
            identity_probe=changing_identity,
        )
        handle = adapter.start(self.preflight, ServiceId.OLLAMA, "session-a")
        with patch("setup_cli.runtime.macos._process_group_exists", return_value=False):
            self.assertFalse(
                adapter.graceful_shutdown(handle, handle.identity_evidence)
            )
        snapshots[self.processes[0].pid] = (
            self.processes[0].pid,
            self.processes[0].pid + 7,
            self.processes[0].pid,
        )
        self.assertFalse(adapter.force_cleanup(handle, handle.identity_evidence))
        self.assertEqual([sig for _group, sig in self.signals], [_FAKE_SIGTERM])

        denied = self._adapter(
            signal_sender=lambda _group, _sig: (_ for _ in ()).throw(PermissionError())
        )
        denied_handle = denied.start(self.preflight, ServiceId.OLLAMA, "session-b")
        self.assertFalse(
            denied.graceful_shutdown(denied_handle, denied_handle.identity_evidence)
        )
        self.assertEqual(
            denied.registry.failure("session-b", ServiceId.OLLAMA),
            "runtime.signal_permission_denied",
        )

    def test_leader_exit_with_unverified_descendants_is_not_signalled_again(self):
        adapter = self._adapter()
        handle = adapter.start(self.preflight, ServiceId.OLLAMA, "session-a")
        process = self.processes[0]
        process.returncode = 0
        adapter._process_group_probe = lambda _group: True
        with patch("setup_cli.runtime.macos._process_group_exists", return_value=True):
            self.assertEqual(
                adapter.state(ServiceId.OLLAMA, handle), ServiceState.UNKNOWN
            )
            self.assertFalse(adapter.force_cleanup(handle, handle.identity_evidence))
        self.assertEqual(self.signals, [])
        self.assertEqual(
            adapter.registry.failure("session-a", ServiceId.OLLAMA),
            "runtime.ownership_unverified",
        )

    def test_exited_leader_group_wait_confirms_disappearance_within_fixed_deadline(
        self,
    ):
        clock = [0.0]
        probes = iter((True, True, False))
        adapter = self._adapter(
            graceful_timeout=0.2,
            monotonic=lambda: clock[0],
            sleep=lambda duration: clock.__setitem__(0, clock[0] + duration),
            process_group_probe=lambda _group: next(probes),
        )
        handle = adapter.start(self.preflight, ServiceId.OLLAMA, "session-a")
        process = self.processes[0]
        process.returncode = 0

        self.assertTrue(adapter.graceful_shutdown(handle, handle.identity_evidence))
        self.assertEqual(clock[0], 0.1)
        self.assertEqual(self.signals, [])
        self.assertEqual(adapter.cleanup_evidence("session-a"), ())

    def test_exited_leader_group_present_until_deadline_keeps_obligation(self):
        clock = [0.0]
        probes = []

        def group_probe(_group):
            probes.append(clock[0])
            return True

        adapter = self._adapter(
            graceful_timeout=0.12,
            monotonic=lambda: clock[0],
            sleep=lambda duration: clock.__setitem__(0, clock[0] + duration),
            process_group_probe=group_probe,
        )
        handle = adapter.start(self.preflight, ServiceId.OLLAMA, "session-a")
        self.processes[0].returncode = 0

        self.assertFalse(adapter.graceful_shutdown(handle, handle.identity_evidence))
        self.assertAlmostEqual(clock[0], 0.12)
        self.assertEqual(len(probes), 4)
        self.assertEqual(self.signals, [])
        self.assertEqual(adapter.cleanup_evidence("session-a"), (ServiceId.OLLAMA,))

    def test_exited_leader_unknown_group_probe_until_deadline_keeps_obligation(self):
        clock = [0.0]
        adapter = self._adapter(
            graceful_timeout=0.12,
            monotonic=lambda: clock[0],
            sleep=lambda duration: clock.__setitem__(0, clock[0] + duration),
            process_group_probe=lambda _group: None,
        )
        handle = adapter.start(self.preflight, ServiceId.OLLAMA, "session-a")
        self.processes[0].returncode = 0

        self.assertFalse(adapter.graceful_shutdown(handle, handle.identity_evidence))
        self.assertAlmostEqual(clock[0], 0.12)
        self.assertEqual(self.signals, [])
        self.assertEqual(adapter.cleanup_evidence("session-a"), (ServiceId.OLLAMA,))

    def test_exited_leader_unknown_group_probe_can_later_confirm_absence(self):
        clock = [0.0]
        probes = iter((None, None, False))
        adapter = self._adapter(
            graceful_timeout=0.2,
            monotonic=lambda: clock[0],
            sleep=lambda duration: clock.__setitem__(0, clock[0] + duration),
            process_group_probe=lambda _group: next(probes),
        )
        handle = adapter.start(self.preflight, ServiceId.OLLAMA, "session-a")
        self.processes[0].returncode = 0

        self.assertTrue(adapter.graceful_shutdown(handle, handle.identity_evidence))
        self.assertEqual(clock[0], 0.1)
        self.assertEqual(adapter.cleanup_evidence("session-a"), ())

    def test_exited_leader_group_absence_completes_without_wait(self):
        clock = [0.0]
        sleeps = []
        adapter = self._adapter(
            monotonic=lambda: clock[0],
            sleep=sleeps.append,
            process_group_probe=lambda _group: False,
        )
        handle = adapter.start(self.preflight, ServiceId.OLLAMA, "session-a")
        self.processes[0].returncode = 0

        self.assertTrue(adapter.graceful_shutdown(handle, handle.identity_evidence))
        self.assertEqual(sleeps, [])
        self.assertEqual(adapter.cleanup_evidence("session-a"), ())

    def test_group_probe_does_not_reset_deadline(self):
        clock = [0.0]
        probes = []

        def slow_probe(_group):
            clock[0] += 0.06
            probes.append(clock[0])
            return True

        adapter = self._adapter(
            graceful_timeout=0.2,
            monotonic=lambda: clock[0],
            sleep=lambda duration: clock.__setitem__(0, clock[0] + duration),
            process_group_probe=slow_probe,
        )
        handle = adapter.start(self.preflight, ServiceId.OLLAMA, "session-a")
        self.processes[0].returncode = 0

        self.assertFalse(adapter.graceful_shutdown(handle, handle.identity_evidence))
        self.assertEqual(len(probes), 3)
        self.assertEqual(adapter.cleanup_evidence("session-a"), (ServiceId.OLLAMA,))
        self.assertEqual(self.signals, [])

    @unittest.skipUnless(hasattr(os, "killpg"), "requires POSIX process groups")
    def test_process_group_probe_fails_closed_for_errno_values(self):
        with patch(
            "setup_cli.runtime.macos.os.killpg",
            side_effect=OSError(errno.ESRCH, "gone"),
        ):
            self.assertFalse(_process_group_exists(12345))
        for error_number in (errno.EPERM, errno.EIO, errno.EINVAL):
            with (
                self.subTest(errno=error_number),
                patch(
                    "setup_cli.runtime.macos.os.killpg",
                    side_effect=OSError(error_number, "probe error"),
                ),
            ):
                self.assertTrue(_process_group_exists(12345))

    @unittest.skipUnless(os.name == "posix", "requires POSIX process sessions")
    def test_real_child_has_isolated_session_unblocked_sigterm_and_graceful_reap(self):
        adapter, handle, process, marker = self._start_real_child(ignore_sigterm=False)
        self._wait_for_marker(marker, process)
        fields = marker.read_text(encoding="utf-8").split(",")
        self.assertEqual(int(fields[0]), process.pid)
        self.assertEqual(int(fields[1]), process.pid)
        self.assertEqual(int(fields[2]), process.pid)
        self.assertEqual(fields[3], "unblocked")

        self.assertTrue(adapter.graceful_shutdown(handle, handle.identity_evidence))
        self.assertEqual(process.returncode, 0)
        self.assertIs(process.poll(), 0)

    @unittest.skipUnless(os.name == "posix", "requires POSIX process groups")
    def test_real_sigterm_ignoring_child_is_force_cleaned_and_reaped(self):
        adapter, handle, process, marker = self._start_real_child(ignore_sigterm=True)
        self._wait_for_marker(marker, process)
        self.assertFalse(adapter.graceful_shutdown(handle, handle.identity_evidence))
        self.assertTrue(adapter.force_cleanup(handle, handle.identity_evidence))
        self.assertEqual(process.returncode, -signal.SIGKILL)
        self.assertIsNotNone(process.poll())

    @unittest.skipUnless(os.name == "posix", "requires POSIX process sessions")
    def test_real_leader_exits_before_delayed_child_and_first_cleanup_succeeds(self):
        marker = self.root / "delayed-child.ready"
        child_code = (
            "import os,signal,time; signal.signal(signal.SIGTERM, signal.SIG_IGN); "
            f"open({str(marker)!r},'w').write(str(os.getpid())); "
            "time.sleep(0.75)"
        )
        parent_code = (
            "import signal,subprocess,sys; "
            "signal.signal(signal.SIGTERM, lambda *_: sys.exit(0)); "
            f"child=subprocess.Popen([sys.executable,'-c',{child_code!r}]); "
            "signal.pause()"
        )
        controls = []

        def real_factory(_command, **kwargs):
            process = subprocess.Popen([sys.executable, "-c", parent_code], **kwargs)
            controls.append(process)
            self.addCleanup(self._reap_real_child, process)
            return process

        adapter = self._adapter(
            process_factory=real_factory,
            identity_probe=None,
            signal_sender=None,
            process_group_probe=None,
            graceful_timeout=2.0,
            force_timeout=0.5,
        )
        original_sender = adapter._signal_sender
        signal_groups = []

        def capture_signal(group_id, sig):
            signal_groups.append((group_id, sig))
            original_sender(group_id, sig)

        adapter._signal_sender = capture_signal
        handle = adapter.start(self.preflight, ServiceId.OLLAMA, "real-delay-session")
        process = controls[0]
        self.addCleanup(self._cleanup_real_group, process)
        self._wait_for_marker(marker, process)

        started = time.monotonic()
        self.assertTrue(adapter.graceful_shutdown(handle, handle.identity_evidence))
        elapsed = time.monotonic() - started

        self.assertGreaterEqual(elapsed, 0.5)
        self.assertLess(elapsed, 2.0)
        self.assertEqual(process.returncode, 0)
        self.assertIsNotNone(process.poll())
        self.assertEqual(signal_groups, [(process.pid, signal.SIGTERM)])
        self.assertEqual(adapter.cleanup_evidence("real-delay-session"), ())

    def _cleanup_real_group(self, process):
        if process.poll() is None:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        try:
            process.wait(timeout=2.0)
        except subprocess.TimeoutExpired:
            self.fail("test-owned process leader was not reaped")

    def _start_real_child(self, *, ignore_sigterm):
        marker = self.root / f"child-{ignore_sigterm}.ready"
        signal_setup = (
            "signal.signal(signal.SIGTERM, signal.SIG_IGN)"
            if ignore_sigterm
            else "signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))"
        )
        code = (
            "import os,signal,sys,time; "
            f"{signal_setup}; "
            "mask=signal.pthread_sigmask(signal.SIG_BLOCK, set()); "
            f"open({str(marker)!r}, 'w').write("
            "str(os.getpid())+','+str(os.getsid(0))+','+str(os.getpgrp())+','+ "
            "('blocked' if signal.SIGTERM in mask else 'unblocked')); "
            "time.sleep(60)"
        )
        controls = []

        def real_factory(_command, **kwargs):
            process = subprocess.Popen([sys.executable, "-c", code], **kwargs)
            controls.append(process)
            self.addCleanup(self._reap_real_child, process)
            return process

        preflight = self._preflight()
        adapter = self._adapter(
            process_factory=real_factory,
            registry=RuntimeProcessRegistry(),
            identity_probe=None,
            signal_sender=None,
            preflight_revalidator=lambda report, _service, _handles: replace(report),
            graceful_timeout=0.5,
            force_timeout=1.0,
        )
        handle = adapter.start(preflight, ServiceId.OLLAMA, "real-child-session")
        return adapter, handle, controls[0], marker

    def _wait_for_marker(self, marker, process):
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            if marker.exists():
                return
            if process.poll() is not None:
                self.fail(f"isolated child exited early with {process.returncode}")
            time.sleep(0.01)
        self.fail("isolated child did not become ready before timeout")

    def _reap_real_child(self, process):
        if process.poll() is None:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            process.wait(timeout=2.0)

    def test_session_cleanup_reverses_order_and_continues_after_failure(self):
        denied_pid = None

        def sender(group_id, sig):
            self.signals.append((group_id, sig))
            if group_id == denied_pid:
                raise PermissionError
            process = next(p for p in self.processes if p.pid == group_id)
            process.returncode = -sig

        adapter = self._adapter(signal_sender=sender)
        ollama = adapter.start(self.preflight, ServiceId.OLLAMA, "session-a")
        api = adapter.start(self.preflight, ServiceId.BACKEND_API, "session-a")
        dashboard = adapter.start(self.preflight, ServiceId.DASHBOARD, "session-a")
        denied_pid = api.platform_control.pid
        with patch("setup_cli.runtime.macos._process_group_exists", return_value=False):
            report = adapter.cleanup_session("session-a")
        self.assertEqual(
            [group for group, _sig in self.signals],
            [
                dashboard.platform_control.pid,
                api.platform_control.pid,
                api.platform_control.pid,
                ollama.platform_control.pid,
            ],
        )
        self.assertFalse(report.succeeded)
        self.assertEqual(report.cleaned, (ServiceId.DASHBOARD, ServiceId.OLLAMA))
        self.assertEqual(report.failures[0].service_id, ServiceId.BACKEND_API)
        self.assertEqual(len(adapter.registry.entries("session-a")), 1)

    def test_session_cleanup_preserves_interruption_and_other_cleanup_duties(self):
        interrupted_pid = None

        def sender(group_id, sig):
            self.signals.append((group_id, sig))
            if group_id == interrupted_pid:
                raise KeyboardInterrupt
            process = next(p for p in self.processes if p.pid == group_id)
            process.returncode = -sig

        adapter = self._adapter(signal_sender=sender)
        ollama = adapter.start(self.preflight, ServiceId.OLLAMA, "session-a")
        api = adapter.start(self.preflight, ServiceId.BACKEND_API, "session-a")
        dashboard = adapter.start(self.preflight, ServiceId.DASHBOARD, "session-a")
        interrupted_pid = dashboard.platform_control.pid
        with (
            patch("setup_cli.runtime.macos._process_group_exists", return_value=False),
            self.assertRaises(KeyboardInterrupt),
        ):
            adapter.cleanup_session("session-a")
        self.assertEqual(api.platform_control.poll(), -_FAKE_SIGTERM)
        self.assertEqual(ollama.platform_control.poll(), -_FAKE_SIGTERM)
        self.assertIsNone(dashboard.platform_control.poll())
        self.assertEqual(len(adapter.registry.entries("session-a")), 1)
        self.assertEqual(
            adapter.registry.failure("session-a", ServiceId.DASHBOARD),
            "runtime.shutdown_interrupted",
        )

    def test_general_cleanup_exceptions_are_reported_and_other_controls_continue(
        self,
    ):
        adapter = self._adapter()
        ollama = adapter.start(self.preflight, ServiceId.OLLAMA, "session-a")
        adapter.start(self.preflight, ServiceId.BACKEND_API, "session-a")

        class BrokenPendingControl:
            pid = 987_654_321

            def poll(self):
                raise RuntimeError("opaque poll failure")

            def terminate(self):
                raise RuntimeError("opaque terminate failure")

            def wait(self, timeout=None):
                raise RuntimeError("opaque wait failure")

        broken = BrokenPendingControl()
        adapter._pending_controls.append(("session-a", ServiceId.DASHBOARD, broken))
        original_shutdown = adapter.graceful_shutdown

        def shutdown(handle, identity):
            if handle is ollama:
                raise RuntimeError("opaque cleanup exception")
            return original_shutdown(handle, identity)

        with patch.object(adapter, "graceful_shutdown", side_effect=shutdown):
            report = adapter.cleanup_session("session-a")

        self.assertEqual(report.cleaned, (ServiceId.BACKEND_API,))
        self.assertEqual(
            {failure.service_id for failure in report.failures},
            {ServiceId.OLLAMA, ServiceId.DASHBOARD},
        )
        self.assertIn(
            ("session-a", ServiceId.DASHBOARD, broken), adapter._pending_controls
        )
        self.assertEqual(
            adapter.registry.failure("session-a", ServiceId.OLLAMA),
            "runtime.cleanup_failed",
        )

    def test_open_browser_only_accepts_loopback_http_endpoint(self):
        adapter = self._adapter()
        with patch(
            "setup_cli.runtime.macos.webbrowser.open", return_value=True
        ) as open_browser:
            self.assertTrue(adapter.open_browser("http://localhost:3000"))
            open_browser.assert_called_once_with(
                "http://127.0.0.1:3000", new=2, autoraise=True
            )
            self.assertFalse(adapter.open_browser("https://example.invalid/"))
            self.assertFalse(adapter.open_browser("file:///tmp/dashboard"))
            open_browser.assert_called_once()
        self.assertEqual(self.processes, [])


if __name__ == "__main__":
    unittest.main()
