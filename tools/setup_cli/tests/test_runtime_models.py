import os
import unittest
from pathlib import Path

from setup_cli.installation.context import ExecutionContext
from setup_cli.runtime import (
    InstallationReadiness,
    ProcessIdentityEvidence,
    RuntimeExitCode,
    RuntimeProgressEvent,
    RuntimeProgressKind,
    RuntimeResult,
    RuntimeSessionStatus,
    ServiceHandle,
    ServiceId,
    ServiceOwnership,
    ServiceResult,
    ServiceResultStatus,
    ServiceSpec,
    ServiceState,
)


class RuntimeModelsTests(unittest.TestCase):
    def setUp(self):
        self.root = Path.cwd() / "runtime-contract-test"
        self.api_directory = self.root / "apps" / "api"
        executable_name = "runtime-test.exe" if os.name == "nt" else "runtime-test"
        self.executable = self.root / "bin" / executable_name

    def test_service_ids_are_stable_and_localized_labels_are_not_used(self):
        self.assertEqual(ServiceId.OLLAMA.value, "ollama")
        self.assertEqual(ServiceId.BACKEND_API.value, "backend_api")
        self.assertEqual(ServiceId.DASHBOARD.value, "dashboard")

    def test_state_and_ownership_are_independent_facts(self):
        healthy_external = ServiceResult(
            ServiceId.OLLAMA,
            ServiceResultStatus.REUSED,
            ServiceState.HEALTHY,
            ServiceOwnership.EXTERNAL,
            handle=ServiceHandle(ServiceId.OLLAMA, None, ServiceOwnership.EXTERNAL),
        )
        owned_unhealthy = ServiceResult(
            ServiceId.BACKEND_API,
            ServiceResultStatus.STARTED,
            ServiceState.UNHEALTHY,
            ServiceOwnership.OWNED,
            handle=ServiceHandle(
                ServiceId.BACKEND_API,
                "session-1",
                ServiceOwnership.OWNED,
                platform_control=object(),
                identity_evidence=ProcessIdentityEvidence("opaque", object()),
            ),
        )
        unknown = ServiceResult(
            ServiceId.DASHBOARD, ServiceResultStatus.INCOMPLETE, ServiceState.UNKNOWN
        )
        self.assertEqual(healthy_external.ownership, ServiceOwnership.EXTERNAL)
        self.assertEqual(owned_unhealthy.state, ServiceState.UNHEALTHY)
        self.assertEqual(unknown.ownership, ServiceOwnership.UNKNOWN)

    def test_unknown_ownership_cannot_be_inferred_as_owned(self):
        result = ServiceResult(
            ServiceId.OLLAMA, ServiceResultStatus.INCOMPLETE, ServiceState.HEALTHY
        )
        self.assertEqual(result.ownership, ServiceOwnership.UNKNOWN)
        with self.assertRaises(ValueError):
            ServiceHandle(ServiceId.OLLAMA, "session", ServiceOwnership.OWNED)

    def test_owned_handle_requires_session_and_identity_evidence_not_pid(self):
        with self.assertRaises(TypeError):
            ProcessIdentityEvidence("pid", None)
        with self.assertRaises(ValueError):
            ServiceHandle(
                ServiceId.OLLAMA,
                None,
                ServiceOwnership.OWNED,
                identity_evidence=ProcessIdentityEvidence("opaque", object()),
            )
        handle = ServiceHandle(
            ServiceId.OLLAMA,
            "session",
            ServiceOwnership.OWNED,
            platform_control=object(),
            identity_evidence=ProcessIdentityEvidence("kernel-token", object()),
        )
        self.assertNotIn("kernel-token", repr(handle))
        self.assertNotIn("object at", repr(handle))

    def test_distinct_opaque_evidence_and_process_controls_are_not_equal(self):
        first_evidence = ProcessIdentityEvidence("kernel", object())
        second_evidence = ProcessIdentityEvidence("kernel", object())
        self.assertNotEqual(first_evidence, second_evidence)
        shared_evidence = ProcessIdentityEvidence("kernel", object())
        first_control = ServiceHandle(
            ServiceId.OLLAMA,
            "session",
            ServiceOwnership.OWNED,
            platform_control=object(),
            identity_evidence=shared_evidence,
        )
        second_control = ServiceHandle(
            ServiceId.OLLAMA,
            "session",
            ServiceOwnership.OWNED,
            platform_control=object(),
            identity_evidence=shared_evidence,
        )
        self.assertNotEqual(first_control, second_control)
        self.assertNotIn("object at", repr(first_control))

    def test_service_result_rejects_handle_mismatch_and_reused_owned_service(self):
        external = ServiceHandle(ServiceId.OLLAMA, None, ServiceOwnership.EXTERNAL)
        with self.assertRaisesRegex(ValueError, "match"):
            ServiceResult(
                ServiceId.DASHBOARD,
                ServiceResultStatus.REUSED,
                ServiceState.HEALTHY,
                ServiceOwnership.EXTERNAL,
                handle=external,
            )
        with self.assertRaisesRegex(ValueError, "reused"):
            ServiceResult(
                ServiceId.OLLAMA,
                ServiceResultStatus.REUSED,
                ServiceState.HEALTHY,
                ServiceOwnership.OWNED,
            )
        with self.assertRaisesRegex(ValueError, "EXTERNAL"):
            ServiceResult(
                ServiceId.OLLAMA,
                ServiceResultStatus.REUSED,
                ServiceState.HEALTHY,
                ServiceOwnership.UNKNOWN,
            )
        with self.assertRaises(TypeError):
            ServiceResult(
                ServiceId.OLLAMA,
                ServiceResultStatus.INCOMPLETE,
                ServiceState.UNKNOWN,
                handle=object(),
            )
        with self.assertRaisesRegex(ValueError, "service handle"):
            ServiceResult(
                ServiceId.OLLAMA,
                ServiceResultStatus.STARTED,
                ServiceState.STARTING,
                ServiceOwnership.OWNED,
            )
        with self.assertRaisesRegex(ValueError, "process control"):
            ServiceHandle(
                ServiceId.OLLAMA,
                None,
                ServiceOwnership.EXTERNAL,
                platform_control=object(),
            )

    def test_failed_or_cancelled_started_service_retains_cleanup_handle(self):
        handle = self._owned_handle(ServiceId.BACKEND_API)
        failed = ServiceResult(
            ServiceId.BACKEND_API,
            ServiceResultStatus.FAILED,
            ServiceState.FAILED,
            ServiceOwnership.OWNED,
            handle=handle,
            error_code="service.start.failed",
        )
        cancelled = ServiceResult(
            ServiceId.BACKEND_API,
            ServiceResultStatus.CANCELLED,
            ServiceState.STOPPING,
            ServiceOwnership.OWNED,
            handle=handle,
        )
        cleanup_failed = ServiceResult(
            ServiceId.BACKEND_API,
            ServiceResultStatus.CLEANUP_FAILED,
            ServiceState.FAILED,
            ServiceOwnership.OWNED,
            handle=handle,
        )
        self.assertIs(failed.handle, handle)
        self.assertIs(cancelled.handle, handle)
        self.assertIs(cleanup_failed.handle, handle)

    def test_service_results_reject_success_without_required_state_or_ownership(self):
        with self.assertRaisesRegex(ValueError, "health verification"):
            ServiceResult(
                ServiceId.OLLAMA,
                ServiceResultStatus.REUSED,
                ServiceState.UNKNOWN,
                ServiceOwnership.EXTERNAL,
            )
        with self.assertRaisesRegex(ValueError, "require OWNED"):
            ServiceResult(
                ServiceId.OLLAMA,
                ServiceResultStatus.STARTED,
                ServiceState.STARTING,
            )
        with self.assertRaisesRegex(ValueError, "FAILED state"):
            ServiceResult(
                ServiceId.OLLAMA,
                ServiceResultStatus.FAILED,
                ServiceState.UNKNOWN,
            )

    def test_health_check_failure_cannot_claim_healthy_state(self):
        with self.assertRaisesRegex(ValueError, "HEALTHY"):
            ServiceResult(
                ServiceId.OLLAMA,
                ServiceResultStatus.HEALTH_CHECK_FAILED,
                ServiceState.HEALTHY,
            )

    def test_service_spec_validates_command_working_directory_and_endpoint(self):
        spec = ServiceSpec(
            ServiceId.BACKEND_API,
            (str(self.executable), "-m", "api"),
            self.api_directory,
            endpoint="http://127.0.0.1:8000/health",
            dependencies=(ServiceId.OLLAMA,),
            execution_context=ExecutionContext(self.root),
        )
        self.assertEqual(spec.dependencies, (ServiceId.OLLAMA,))
        self.assertIsInstance(spec.execution_context, ExecutionContext)
        for command, cwd, endpoint in (
            ((), self.root, None),
            ((str(self.executable), ""), self.root, None),
            (("relative-executable",), self.root, None),
            ((str(self.executable),), Path("relative"), None),
            ((str(self.executable),), self.root, "not-url"),
            ((str(self.executable),), self.root, "http://user:password@localhost:8000"),
            ((str(self.executable),), self.root, "http://localhost:0"),
            ((str(self.executable),), self.root, "http://localhost:65536"),
            ((str(self.executable),), self.root, "http://localhost:abc"),
            ((str(self.executable),), self.root, "http://localhost:"),
            ((str(self.executable),), self.root, "http://bad host:8080"),
            ((str(self.executable),), self.root, "http://bad..host:8080"),
            ((str(self.executable),), self.root, "http://%zz:8080"),
            ((str(self.executable),), self.root, "http://:8080"),
            ((str(self.executable) + "\x00",), self.root, None),
        ):
            with (
                self.subTest(command=command, cwd=cwd, endpoint=endpoint),
                self.assertRaises((TypeError, ValueError)),
            ):
                ServiceSpec(ServiceId.OLLAMA, command, cwd, endpoint=endpoint)
        for command in (
            "/absolute/program",
            b"/absolute/program",
            bytearray(b"/absolute/program"),
        ):
            with self.subTest(command=command), self.assertRaises(TypeError):
                ServiceSpec(ServiceId.OLLAMA, command, self.root)
        normalized = ServiceSpec(
            ServiceId.OLLAMA,
            [str(self.executable), "serve"],
            self.root,
        )
        self.assertIsInstance(normalized.command, tuple)

    def test_absolute_executable_path_fixture_is_platform_compatible(self):
        self.assertTrue(self.executable.is_absolute())
        self.assertTrue(
            ServiceSpec(ServiceId.OLLAMA, (str(self.executable),), self.root)
        )

    def test_service_spec_rejects_duplicate_or_self_dependencies(self):
        for dependencies in (
            (ServiceId.DASHBOARD,),
            (ServiceId.OLLAMA, ServiceId.OLLAMA),
        ):
            with self.subTest(dependencies=dependencies), self.assertRaises(ValueError):
                ServiceSpec(
                    ServiceId.DASHBOARD,
                    (str(self.executable), "server"),
                    self.root,
                    dependencies=dependencies,
                )

    def test_execution_context_is_not_exposed_in_spec_repr(self):
        spec = ServiceSpec(
            ServiceId.OLLAMA,
            (str(self.executable), "serve"),
            self.root,
            endpoint="http://127.0.0.1:11434/?token=secret",
            execution_context=ExecutionContext(self.root),
        )
        self.assertNotIn("ExecutionContext", repr(spec))
        self.assertNotIn("serve", repr(spec))
        self.assertNotIn(str(self.root), repr(spec))
        self.assertNotIn("secret", repr(spec))

    def test_readiness_states_remain_distinct(self):
        self.assertEqual(
            {state.value for state in InstallationReadiness},
            {"ready", "not_ready", "unverified", "error"},
        )
        self.assertNotEqual(
            InstallationReadiness.READY, InstallationReadiness.UNVERIFIED
        )

    def test_runtime_ready_is_distinct_from_active_session_completion(self):
        healthy_external = ServiceResult(
            ServiceId.OLLAMA,
            ServiceResultStatus.REUSED,
            ServiceState.HEALTHY,
            ServiceOwnership.EXTERNAL,
        )
        result = RuntimeResult(
            InstallationReadiness.READY,
            RuntimeSessionStatus.ACTIVE,
            (healthy_external,),
            runtime_ready=True,
            expected_required_services=(ServiceId.OLLAMA,),
        )
        self.assertTrue(result.runtime_ready)
        self.assertIsNone(result.exit_code)
        with self.assertRaisesRegex(ValueError, "active session"):
            RuntimeResult(
                InstallationReadiness.READY,
                RuntimeSessionStatus.COMPLETED,
                (healthy_external,),
                runtime_ready=True,
                expected_required_services=(ServiceId.OLLAMA,),
            )
        completed = RuntimeResult(
            InstallationReadiness.READY, RuntimeSessionStatus.COMPLETED
        )
        self.assertEqual(completed.exit_code, RuntimeExitCode.COMPLETED)

    def test_runtime_result_exit_codes_cover_complete_incomplete_failed_and_cancelled(
        self,
    ):
        cases = (
            (
                RuntimeSessionStatus.COMPLETED,
                RuntimeExitCode.COMPLETED,
                InstallationReadiness.READY,
            ),
            (
                RuntimeSessionStatus.INCOMPLETE,
                RuntimeExitCode.INCOMPLETE,
                InstallationReadiness.NOT_READY,
            ),
            (
                RuntimeSessionStatus.FAILED,
                RuntimeExitCode.FAILED,
                InstallationReadiness.ERROR,
            ),
            (
                RuntimeSessionStatus.CANCELLED,
                RuntimeExitCode.CANCELLED,
                InstallationReadiness.UNVERIFIED,
            ),
        )
        for status, code, readiness in cases:
            with self.subTest(status=status):
                result = RuntimeResult(
                    readiness,
                    status,
                    error_code="operation.failed"
                    if status == RuntimeSessionStatus.FAILED
                    else None,
                )
                self.assertEqual(result.exit_code, code)

    def test_cleanup_failure_cannot_be_hidden_by_stop_or_cancellation(self):
        for status in (RuntimeSessionStatus.COMPLETED, RuntimeSessionStatus.CANCELLED):
            with (
                self.subTest(status=status),
                self.assertRaisesRegex(ValueError, "cleanup failure"),
            ):
                RuntimeResult(InstallationReadiness.READY, status, cleanup_failed=True)
        failed = RuntimeResult(
            InstallationReadiness.READY,
            RuntimeSessionStatus.FAILED,
            cleanup_failed=True,
        )
        self.assertEqual(failed.exit_code, RuntimeExitCode.FAILED)

    def test_failed_session_requires_machine_readable_reason(self):
        with self.assertRaisesRegex(ValueError, "safe error code"):
            RuntimeResult(InstallationReadiness.ERROR, RuntimeSessionStatus.FAILED)
        with self.assertRaises(ValueError):
            RuntimeResult(
                InstallationReadiness.ERROR,
                RuntimeSessionStatus.FAILED,
                error_code="secret token",
            )

    def test_runtime_ready_requires_ready_installation_and_no_failed_health_check(self):
        failed_check = ServiceResult(
            ServiceId.OLLAMA,
            ServiceResultStatus.HEALTH_CHECK_FAILED,
            ServiceState.UNHEALTHY,
        )
        with self.assertRaisesRegex(ValueError, "runtime_ready"):
            RuntimeResult(
                InstallationReadiness.NOT_READY,
                RuntimeSessionStatus.ACTIVE,
                runtime_ready=True,
            )
        with self.assertRaisesRegex(ValueError, "required service"):
            RuntimeResult(
                InstallationReadiness.READY,
                RuntimeSessionStatus.ACTIVE,
                runtime_ready=True,
            )

        handle = ServiceHandle(
            ServiceId.OLLAMA,
            "session",
            ServiceOwnership.OWNED,
            platform_control=object(),
            identity_evidence=ProcessIdentityEvidence("opaque", object()),
        )
        required_healthy = ServiceResult(
            ServiceId.OLLAMA,
            ServiceResultStatus.STARTED,
            ServiceState.HEALTHY,
            ServiceOwnership.OWNED,
            handle=handle,
        )
        optional_unhealthy = ServiceResult(
            ServiceId.DASHBOARD,
            ServiceResultStatus.HEALTH_CHECK_FAILED,
            ServiceState.UNHEALTHY,
            required=False,
        )
        self.assertTrue(
            RuntimeResult(
                InstallationReadiness.READY,
                RuntimeSessionStatus.ACTIVE,
                (required_healthy, optional_unhealthy),
                runtime_ready=True,
                expected_required_services=(ServiceId.OLLAMA,),
            ).runtime_ready
        )
        with self.assertRaisesRegex(ValueError, "runtime_ready"):
            RuntimeResult(
                InstallationReadiness.READY,
                RuntimeSessionStatus.ACTIVE,
                (failed_check,),
                runtime_ready=True,
                expected_required_services=(ServiceId.OLLAMA,),
            )

    def test_runtime_ready_requires_complete_expected_deployment_services(self):
        expected = (ServiceId.OLLAMA, ServiceId.BACKEND_API, ServiceId.DASHBOARD)
        services = (
            ServiceResult(
                ServiceId.OLLAMA,
                ServiceResultStatus.REUSED,
                ServiceState.HEALTHY,
                ServiceOwnership.EXTERNAL,
            ),
            self._owned_healthy(ServiceId.BACKEND_API),
            self._owned_healthy(ServiceId.DASHBOARD),
        )
        result = RuntimeResult(
            InstallationReadiness.READY,
            RuntimeSessionStatus.ACTIVE,
            services,
            runtime_ready=True,
            expected_required_services=expected,
        )
        self.assertTrue(result.runtime_ready)

        for missing_id in (ServiceId.BACKEND_API, ServiceId.DASHBOARD):
            with (
                self.subTest(missing=missing_id),
                self.assertRaisesRegex(
                    ValueError, "complete healthy required services"
                ),
            ):
                RuntimeResult(
                    InstallationReadiness.READY,
                    RuntimeSessionStatus.ACTIVE,
                    tuple(
                        service
                        for service in services
                        if service.service_id != missing_id
                    ),
                    runtime_ready=True,
                    expected_required_services=expected,
                )

        optional_api = ServiceResult(
            ServiceId.BACKEND_API,
            ServiceResultStatus.STARTED,
            ServiceState.HEALTHY,
            ServiceOwnership.OWNED,
            required=False,
            handle=self._owned_handle(ServiceId.BACKEND_API),
        )
        with self.assertRaisesRegex(ValueError, "complete healthy required services"):
            RuntimeResult(
                InstallationReadiness.READY,
                RuntimeSessionStatus.ACTIVE,
                (services[0], optional_api, services[2]),
                runtime_ready=True,
                expected_required_services=expected,
            )

        with self.assertRaisesRegex(ValueError, "complete healthy required services"):
            RuntimeResult(
                InstallationReadiness.READY,
                RuntimeSessionStatus.ACTIVE,
                services,
                runtime_ready=True,
                expected_required_services=(),
            )

    def test_runtime_ready_rejects_non_active_sessions_and_cleanup_failures(self):
        required = self._owned_healthy(ServiceId.BACKEND_API)
        expected = (ServiceId.BACKEND_API,)
        for status in (
            RuntimeSessionStatus.FAILED,
            RuntimeSessionStatus.COMPLETED,
            RuntimeSessionStatus.CANCELLED,
            RuntimeSessionStatus.INCOMPLETE,
        ):
            with (
                self.subTest(status=status),
                self.assertRaisesRegex(ValueError, "active session"),
            ):
                RuntimeResult(
                    InstallationReadiness.READY,
                    status,
                    (required,),
                    runtime_ready=True,
                    error_code="runtime.failed"
                    if status == RuntimeSessionStatus.FAILED
                    else None,
                    expected_required_services=expected,
                )

        cleanup_result = ServiceResult(
            ServiceId.BACKEND_API,
            ServiceResultStatus.CLEANUP_FAILED,
            ServiceState.FAILED,
            ServiceOwnership.OWNED,
            handle=self._owned_handle(ServiceId.BACKEND_API),
        )
        with self.assertRaisesRegex(ValueError, "reflected by the session"):
            RuntimeResult(
                InstallationReadiness.READY,
                RuntimeSessionStatus.ACTIVE,
                (cleanup_result,),
                runtime_ready=True,
                cleanup_failed=False,
                expected_required_services=expected,
            )
        cleanup_report = RuntimeResult(
            InstallationReadiness.READY,
            RuntimeSessionStatus.FAILED,
            (cleanup_result,),
            cleanup_failed=True,
            expected_required_services=expected,
        )
        self.assertEqual(cleanup_report.exit_code, RuntimeExitCode.FAILED)
        with self.assertRaisesRegex(ValueError, "runtime_ready"):
            RuntimeResult(
                InstallationReadiness.READY,
                RuntimeSessionStatus.FAILED,
                (required,),
                runtime_ready=True,
                error_code="runtime.failed",
                expected_required_services=expected,
            )
        with self.assertRaisesRegex(ValueError, "failed session result"):
            RuntimeResult(
                InstallationReadiness.READY,
                RuntimeSessionStatus.CANCELLED,
                cleanup_failed=True,
            )

    def _owned_handle(self, service_id):
        return ServiceHandle(
            service_id,
            "session",
            ServiceOwnership.OWNED,
            platform_control=object(),
            identity_evidence=ProcessIdentityEvidence("opaque", object()),
        )

    def _owned_healthy(self, service_id):
        return ServiceResult(
            service_id,
            ServiceResultStatus.STARTED,
            ServiceState.HEALTHY,
            ServiceOwnership.OWNED,
            handle=self._owned_handle(service_id),
        )

    def test_runtime_results_reject_duplicate_service_ids_and_wrong_types(self):
        handle = ServiceHandle(
            ServiceId.OLLAMA,
            "session",
            ServiceOwnership.OWNED,
            platform_control=object(),
            identity_evidence=ProcessIdentityEvidence("opaque", object()),
        )
        service = ServiceResult(
            ServiceId.OLLAMA,
            ServiceResultStatus.STARTED,
            ServiceState.STARTING,
            ServiceOwnership.OWNED,
            handle=handle,
        )
        with self.assertRaisesRegex(ValueError, "unique"):
            RuntimeResult(
                InstallationReadiness.UNVERIFIED,
                RuntimeSessionStatus.ACTIVE,
                (service, service),
            )
        with self.assertRaises(TypeError):
            RuntimeResult(
                InstallationReadiness.UNVERIFIED,
                RuntimeSessionStatus.ACTIVE,
                (object(),),
            )
        with self.assertRaisesRegex(
            ValueError, "expected required service IDs must be unique"
        ):
            RuntimeResult(
                InstallationReadiness.READY,
                RuntimeSessionStatus.ACTIVE,
                expected_required_services=(ServiceId.OLLAMA, ServiceId.OLLAMA),
            )

    def test_progress_event_is_structured_ui_independent_and_associates_service(self):
        event = RuntimeProgressEvent(
            RuntimeProgressKind.HEALTH_CHECK,
            "runtime.health.checking",
            ServiceId.OLLAMA,
            ServiceState.STARTING,
            InstallationReadiness.READY,
        )
        self.assertEqual(event.service_id, ServiceId.OLLAMA)
        self.assertEqual(event.state, ServiceState.STARTING)
        self.assertFalse(hasattr(event, "percent_complete"))
        self.assertFalse(hasattr(event, "message"))

    def test_progress_event_rejects_untyped_values_and_unsafe_message(self):
        with self.assertRaises(ValueError):
            RuntimeProgressEvent(RuntimeProgressKind.FAILURE, "raw secret value")
        with self.assertRaises(TypeError):
            RuntimeProgressEvent(
                RuntimeProgressKind.FAILURE, "runtime.failed", service_id="ollama"
            )
        for message_key in (None, "", "has space", "有字元"):
            with self.subTest(message_key=message_key), self.assertRaises(ValueError):
                RuntimeProgressEvent(RuntimeProgressKind.FAILURE, message_key)
        event = RuntimeProgressEvent(RuntimeProgressKind.FAILURE, "runtime.failed")
        self.assertIsNone(event.error_code)

    def test_machine_errors_reject_free_form_sensitive_text(self):
        with self.assertRaises(ValueError):
            ServiceResult(
                ServiceId.OLLAMA,
                ServiceResultStatus.FAILED,
                ServiceState.FAILED,
                error_code="password=abc",
            )


if __name__ == "__main__":
    unittest.main()
