import json
import os
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

from setup_cli.core.models import CheckResult, Status
from setup_cli.installation.context import ExecutionContext
from setup_cli.installation.planner import ConfigurationFacts, ConfigurationState
from setup_cli.runtime import (
    InstallationReadiness,
    RequirementResult,
    RequirementState,
    ServiceId,
    evaluate_runtime_preflight,
    revalidate_runtime_preflight,
)
from setup_cli.runtime.preflight import (
    ExecutableState,
    PortState,
    RuntimePreflightMode,
    RuntimePreflightResult,
    RuntimeServicePlan,
)
from setup_cli.runtime.readiness import (
    REQUIRED_REQUIREMENT_IDS,
    InstallationReadinessReport,
)


class RuntimePreflightTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name) / "repo with spaces"
        self._make_repository()
        self.context = self._make_context()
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
            "JWT_SECRET=preflight-test-secret-marker-with-enough-length\n",
            encoding="utf-8",
        )
        (self.root / "apps/dashboard/.env").write_text(
            "NEXT_PUBLIC_API_URL=http://localhost:8000\n", encoding="utf-8"
        )

    def _make_repository(self):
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
            json.dumps(
                {
                    "name": "@embaid/dashboard",
                    "scripts": {"dev": "next dev"},
                }
            ),
            encoding="utf-8",
        )
        (self.root / "tools/setup_cli/pyproject.toml").write_text(
            '[project]\nname="embaid-environment-doctor"\n', encoding="utf-8"
        )

    def _touch_executable(self, path):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("fixture executable\n", encoding="utf-8")
        path.chmod(0o700)
        return path

    def _make_context(self):
        venv = self.root / "apps/api/.venv"
        venv.mkdir(parents=True)
        (venv / "pyvenv.cfg").write_text("home = /fixture/python\n", encoding="utf-8")
        python = venv / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
        self._touch_executable(python)
        return ExecutionContext(
            self.root,
            node_path=self._touch_executable(self.root / ".runtime/node"),
            pnpm_path=self._touch_executable(self.root / ".runtime/pnpm.cjs"),
            uv_path=self._touch_executable(self.root / ".runtime/uv"),
            api_base_python_path=self._touch_executable(
                self.root / ".runtime/base-python"
            ),
            api_base_python_identity="fixture-api-base-identity",
            api_python_path=python,
            ollama_path=self._touch_executable(self.root / ".runtime/ollama"),
            api_venv_path=venv,
        )

    def _report(self, readiness=InstallationReadiness.READY, unverified=()):
        states = {item: RequirementState.SATISFIED for item in REQUIRED_REQUIREMENT_IDS}
        for item in unverified:
            states[item] = RequirementState.UNVERIFIED
        report_readiness = readiness
        if readiness == InstallationReadiness.UNVERIFIED:
            for item in unverified:
                states[item] = RequirementState.UNVERIFIED
        elif readiness == InstallationReadiness.NOT_READY:
            states["tool.node"] = RequirementState.MISSING
        elif readiness == InstallationReadiness.ERROR:
            states["tool.node"] = RequirementState.ERROR
        facts = ConfigurationFacts(
            state=ConfigurationState.VALID_OLLAMA,
            jwt_secret_validated=True,
            chat_model="llama3",
            embedding_model="nomic-embed-text",
            embedding_dimension=768,
            ollama_base_url="http://localhost:11434",
            chat_provider="ollama",
            embedding_provider="ollama",
        )
        checks = (
            CheckResult("config.provider", "configuration", Status.PASS, "ok"),
            CheckResult("ollama.installed", "provider", Status.PASS, "ok"),
            CheckResult(
                "ollama.service",
                "service",
                Status.WARNING
                if report_readiness == InstallationReadiness.UNVERIFIED
                else Status.PASS,
                "service unavailable"
                if report_readiness == InstallationReadiness.UNVERIFIED
                else "ok",
                message_key="ollama.service.unreachable"
                if report_readiness == InstallationReadiness.UNVERIFIED
                else "ollama.service.available",
            ),
            CheckResult(
                "ollama.chat_model",
                "provider",
                Status.SKIPPED
                if report_readiness == InstallationReadiness.UNVERIFIED
                else Status.PASS,
                "ok",
                model_name="llama3",
                message_key="ollama.model.service_unavailable"
                if report_readiness == InstallationReadiness.UNVERIFIED
                else "ollama.model.present",
            ),
            CheckResult(
                "ollama.embedding_model",
                "provider",
                Status.SKIPPED
                if report_readiness == InstallationReadiness.UNVERIFIED
                else Status.PASS,
                "ok",
                model_name="nomic-embed-text",
                message_key="ollama.model.service_unavailable"
                if report_readiness == InstallationReadiness.UNVERIFIED
                else "ollama.model.present",
            ),
        )
        return InstallationReadinessReport(
            report_readiness,
            tuple(
                RequirementResult(
                    key,
                    state,
                    f"readiness.{key.replace('.', '_')}.{state.value}",
                )
                for key, state in sorted(states.items())
            ),
            checks,
            self.context,
            facts,
        )

    def _evaluate(self, report=None, *, port_state=PortState.AVAILABLE, **kwargs):
        options = {
            "environ": self.environment,
            "platform_probe": lambda: ("Darwin", "arm64"),
            "executable_probe": lambda *_args: ExecutableState.VERIFIED,
            "port_probe": lambda _endpoint: port_state,
        }
        options.update(kwargs)
        return evaluate_runtime_preflight(
            self.context,
            report or self._report(),
            **options,
        )

    def test_full_ready_plan_has_fixed_services_commands_and_dependencies(self):
        result = self._evaluate()
        self.assertEqual(result.mode, RuntimePreflightMode.FULL_STARTUP)
        self.assertTrue(result.allowed)
        plan = result.service_plan
        self.assertEqual(
            tuple(item.service_id for item in plan.services),
            (ServiceId.OLLAMA, ServiceId.BACKEND_API, ServiceId.DASHBOARD),
        )
        self.assertEqual(plan.services[1].dependencies, (ServiceId.OLLAMA,))
        self.assertEqual(plan.services[2].dependencies, (ServiceId.BACKEND_API,))
        self.assertIn("uvicorn", plan.services[1].command)
        self.assertNotIn("--reload", plan.services[1].command)
        self.assertEqual(plan.services[1].working_directory, self.root / "apps/api")
        self.assertEqual(plan.services[2].working_directory, self.root)
        self.assertFalse(plan.ollama_reuse_candidate)

    def test_unsupported_platform_and_readiness_states_block(self):
        cases = (
            (
                lambda: self._evaluate(platform_probe=lambda: ("Linux", "x86_64")),
                "preflight.platform_unsupported",
            ),
            (
                lambda: self._evaluate(self._report(InstallationReadiness.NOT_READY)),
                "preflight.installation_missing",
            ),
            (
                lambda: self._evaluate(self._report(InstallationReadiness.ERROR)),
                "preflight.installation_error",
            ),
        )
        for run, expected in cases:
            with self.subTest(expected=expected):
                result = run()
                self.assertFalse(result.allowed)
                self.assertIn(expected, {item.code for item in result.blockers})

    def test_only_ollama_conditions_may_enter_deferred_verification(self):
        deferred_ids = (
            "ollama.models_available",
            "ollama.chat_model",
            "ollama.embedding_model",
            "ollama.embedding_dimension",
        )
        deferred = self._evaluate(
            self._report(InstallationReadiness.UNVERIFIED, deferred_ids)
        )
        self.assertEqual(deferred.mode, RuntimePreflightMode.OLLAMA_DEFERRED)
        self.assertEqual(deferred.pending_requirements, tuple(sorted(deferred_ids)))
        self.assertEqual(deferred.service_plan.authorized_services, (ServiceId.OLLAMA,))
        self.assertTrue(deferred.service_plan.permits(ServiceId.OLLAMA))
        self.assertFalse(deferred.service_plan.permits(ServiceId.BACKEND_API))
        self.assertFalse(deferred.service_plan.permits(ServiceId.DASHBOARD))
        blocked = self._evaluate(
            self._report(
                InstallationReadiness.UNVERIFIED,
                ("tool.node", "ollama.models_available"),
            )
        )
        self.assertFalse(blocked.allowed)

    def test_real_ollama_unreachable_doctor_evidence_allows_deferred_only(self):
        deferred_ids = (
            "ollama.models_available",
            "ollama.chat_model",
            "ollama.embedding_model",
            "ollama.embedding_dimension",
        )
        result = self._evaluate(
            self._report(InstallationReadiness.UNVERIFIED, deferred_ids)
        )
        self.assertEqual(result.mode, RuntimePreflightMode.OLLAMA_DEFERRED)
        self.assertEqual(result.service_plan.authorized_services, (ServiceId.OLLAMA,))

    def test_deferred_model_error_or_confirmed_missing_still_blocks(self):
        for state, status, key, readiness in (
            (
                RequirementState.ERROR,
                Status.ERROR,
                "ollama.model.error",
                InstallationReadiness.ERROR,
            ),
            (
                RequirementState.MISSING,
                Status.FAIL,
                "ollama.model.missing",
                InstallationReadiness.NOT_READY,
            ),
        ):
            report = self._report(
                InstallationReadiness.UNVERIFIED,
                (
                    "ollama.models_available",
                    "ollama.chat_model",
                    "ollama.embedding_model",
                ),
            )
            requirements = tuple(
                replace(
                    item,
                    state=state,
                    message_key=f"readiness.ollama_chat_model.{state.value}",
                )
                if item.requirement_id == "ollama.chat_model"
                else item
                for item in report.requirements
            )
            checks = tuple(
                replace(item, status=status, message_key=key)
                if item.check_id == "ollama.chat_model"
                else item
                for item in report.doctor_checks
            )
            altered = InstallationReadinessReport(
                readiness,
                requirements,
                checks,
                self.context,
                report.configuration_facts,
            )
            with self.subTest(state=state):
                result = self._evaluate(altered)
                self.assertFalse(result.allowed)

    def test_full_startup_rejects_unverified_model_evidence(self):
        ready = self._report()
        checks = tuple(
            replace(
                item,
                status=Status.SKIPPED,
                message_key="ollama.model.service_unavailable",
            )
            if item.check_id == "ollama.chat_model"
            else item
            for item in ready.doctor_checks
        )
        inconsistent = replace(ready, doctor_checks=checks)
        result = self._evaluate(inconsistent)
        self.assertFalse(result.allowed)
        self.assertIn(
            "preflight.model_evidence_mismatch", {x.code for x in result.blockers}
        )

    def test_context_repository_and_required_evidence_must_match(self):
        foreign = ExecutionContext(Path(self.temporary.name))
        assessment = self._report()
        mismatch = InstallationReadinessReport(
            assessment.readiness,
            assessment.requirements,
            assessment.doctor_checks,
            foreign,
            assessment.configuration_facts,
        )
        result = evaluate_runtime_preflight(
            self.context,
            mismatch,
            platform_probe=lambda: ("Darwin", "arm64"),
        )
        self.assertIn("preflight.context_mismatch", {x.code for x in result.blockers})
        no_facts = InstallationReadinessReport(
            assessment.readiness,
            assessment.requirements,
            assessment.doctor_checks,
            self.context,
        )
        self.assertIn(
            "preflight.configuration_evidence_missing",
            {x.code for x in self._evaluate(no_facts).blockers},
        )

    def test_api_python_must_be_target_venv_not_cli_or_arbitrary_python(self):
        wrong_context = ExecutionContext(
            self.root,
            node_path=self.context.node_path,
            pnpm_path=self.context.pnpm_path,
            api_python_path=self.context.node_path,
            api_venv_path=self.context.api_venv_path,
            ollama_path=self.context.ollama_path,
        )
        wrong = evaluate_runtime_preflight(
            wrong_context,
            self._report_for(wrong_context),
            environ=self.environment,
            platform_probe=lambda: ("Darwin", "arm64"),
            executable_probe=lambda *_args: ExecutableState.VERIFIED,
            port_probe=lambda _endpoint: PortState.AVAILABLE,
        )
        self.assertIn("preflight.api_python_mismatch", {x.code for x in wrong.blockers})

    def _report_for(self, context):
        report = self._report()
        return InstallationReadinessReport(
            report.readiness,
            report.requirements,
            report.doctor_checks,
            context,
            report.configuration_facts,
        )

    def test_unsupported_provider_database_search_and_queue_block(self):
        overrides = (
            {"DEFAULT_CHAT_PROVIDER": "openai"},
            {"DATABASE_URL": "postgresql://user:credential-marker@db/app"},
            {"SEARCH_BACKEND": "qdrant"},
            {"QUEUE_ENABLED": "true"},
            {"NEXT_PUBLIC_API_URL": "https://remote.example"},
        )
        for change in overrides:
            with self.subTest(change=tuple(change)):
                environment = {**self.environment, **change}
                result = self._evaluate(environ=environment)
                self.assertFalse(result.allowed)
                self.assertNotIn("credential-marker", repr(result))

    def test_effective_environment_precedence_and_dashboard_layered_env(self):
        api_env = self.root / "apps/api/.env"
        api_env.write_text(
            api_env.read_text(encoding="utf-8") + "QUEUE_ENABLED=true\n",
            encoding="utf-8",
        )
        # API process environment has higher priority than apps/api/.env.
        self.assertTrue(self._evaluate().allowed)
        layered = self.root / "apps/dashboard/.env.development.local"
        layered.write_text(
            "NEXT_PUBLIC_API_URL=http://localhost:9000\n", encoding="utf-8"
        )
        without_process_override = dict(self.environment)
        without_process_override.pop("NEXT_PUBLIC_API_URL")
        result = self._evaluate(environ=without_process_override)
        self.assertIn(
            "preflight.dashboard_api_mismatch", {item.code for item in result.blockers}
        )
        # A process override wins over Next's development dotenv layers.
        self.assertTrue(self._evaluate().allowed)

    def test_endpoint_cors_and_port_conflicts_are_conservative(self):
        for change, expected in (
            (
                {"OLLAMA_BASE_URL": "http://user:pw@localhost:11434"},
                "preflight.endpoint_unsupported",
            ),
            (
                {"API_PUBLIC_URL": "http://localhost:65536"},
                "preflight.endpoint_unsupported",
            ),
            ({"CORS_ORIGINS": "http://localhost:3001"}, "preflight.cors_mismatch"),
        ):
            result = self._evaluate(environ={**self.environment, **change})
            self.assertIn(expected, {item.code for item in result.blockers})
        conflict = self._evaluate(port_state=PortState.OCCUPIED)
        self.assertIn(
            "preflight.port_conflict", {item.code for item in conflict.blockers}
        )
        unknown = self._evaluate(port_state=PortState.UNKNOWN)
        self.assertIn(
            "preflight.port_unknown", {item.code for item in unknown.blockers}
        )

    def test_endpoints_require_explicit_ports_and_consistent_bind_ports(self):
        for change in (
            {"API_PUBLIC_URL": "http://localhost"},
            {"API_PUBLIC_URL": "http://localhost:0"},
            {"DASHBOARD_URL": "http://localhost:65536"},
            {"OLLAMA_BASE_URL": "http://localhost"},
            {"API_PUBLIC_URL": "http://127.0.0.2:8000"},
        ):
            with self.subTest(change=change):
                result = self._evaluate(environ={**self.environment, **change})
                self.assertFalse(result.allowed)
                self.assertIn(
                    "preflight.endpoint_unsupported", {x.code for x in result.blockers}
                )

        conflict_env = {
            **self.environment,
            "DASHBOARD_URL": "http://localhost:8000",
            "CORS_ORIGINS": "http://localhost:8000",
        }
        conflict = self._evaluate(environ=conflict_env)
        self.assertIn(
            "preflight.service_port_collision", {x.code for x in conflict.blockers}
        )

        observed = []
        result = self._evaluate(
            port_probe=lambda endpoint: observed.append(endpoint) or PortState.AVAILABLE
        )
        self.assertTrue(result.allowed)
        plan = result.service_plan
        self.assertEqual(
            tuple(observed), tuple(item.endpoint for item in result.endpoint_evidence)
        )
        self.assertEqual(plan.api_endpoint, result.endpoint_evidence[1].endpoint)
        self.assertEqual(plan.services[1].command[-1], "8000")
        self.assertEqual(plan.dashboard_endpoint, result.endpoint_evidence[2].endpoint)
        self.assertEqual(plan.services[2].command[-1], "3000")

    def test_dashboard_environment_names_are_case_sensitive_and_expansion_fails_closed(
        self,
    ):
        no_process_override = dict(self.environment)
        no_process_override.pop("NEXT_PUBLIC_API_URL")
        dashboard_env = self.root / "apps/dashboard/.env"
        dashboard_env.write_text(
            "next_public_api_url=http://remote.invalid:8000\n", encoding="utf-8"
        )
        self.assertTrue(self._evaluate(environ=no_process_override).allowed)
        dashboard_env.write_text(
            "NEXT_PUBLIC_API_URL=$API_PUBLIC_URL\n", encoding="utf-8"
        )
        expanded = self._evaluate(environ=no_process_override)
        self.assertIn(
            "preflight.dashboard_environment_unverified",
            {x.code for x in expanded.blockers},
        )
        dashboard_env.write_text(
            "NEXT_PUBLIC_API_URL http://localhost:8000\n", encoding="utf-8"
        )
        malformed = self._evaluate(environ=no_process_override)
        self.assertIn(
            "preflight.configuration_invalid", {x.code for x in malformed.blockers}
        )

    def test_ollama_bind_intent_is_explicit_safe_and_revalidated(self):
        result = self._evaluate()
        self.assertTrue(result.allowed)
        plan = result.service_plan
        self.assertEqual(plan.ollama_bind_host, "127.0.0.1")
        self.assertEqual(plan.ollama_bind_port, 11434)
        self.assertEqual(plan.ollama_host_environment, "127.0.0.1:11434")
        self.assertFalse(plan.ollama_reuse_candidate)
        self.assertFalse(hasattr(plan, "ollama_ownership"))
        alias = self._evaluate(
            environ={**self.environment, "OLLAMA_HOST": "localhost:11434"}
        )
        self.assertTrue(alias.allowed)
        self.assertEqual(alias.service_plan.ollama_host_environment, "127.0.0.1:11434")
        mismatch = self._evaluate(
            environ={**self.environment, "OLLAMA_HOST": "0.0.0.0:11434"}
        )
        self.assertIn(
            "preflight.ollama_bind_mismatch", {x.code for x in mismatch.blockers}
        )
        changed = revalidate_runtime_preflight(
            result,
            self.context,
            self._report(),
            environ={**self.environment, "OLLAMA_HOST": "127.0.0.1:11415"},
            platform_probe=lambda: ("Darwin", "arm64"),
            executable_probe=lambda *_args: ExecutableState.VERIFIED,
            port_probe=lambda _endpoint: PortState.AVAILABLE,
        )
        self.assertFalse(changed.allowed)
        self.assertIn(
            "preflight.ollama_bind_mismatch", {x.code for x in changed.blockers}
        )

    def test_deferred_to_full_requires_fresh_ready_report_not_old_fingerprint_match(
        self,
    ):
        deferred_ids = (
            "ollama.models_available",
            "ollama.chat_model",
            "ollama.embedding_model",
            "ollama.embedding_dimension",
        )
        previous = self._evaluate(
            self._report(InstallationReadiness.UNVERIFIED, deferred_ids)
        )
        self.assertEqual(previous.mode, RuntimePreflightMode.OLLAMA_DEFERRED)
        fresh = revalidate_runtime_preflight(
            previous,
            self.context,
            self._report(),
            environ=self.environment,
            platform_probe=lambda: ("Darwin", "arm64"),
            executable_probe=lambda *_args: ExecutableState.VERIFIED,
            port_probe=lambda endpoint: (
                PortState.OCCUPIED if "11434" in endpoint else PortState.AVAILABLE
            ),
        )
        self.assertTrue(fresh.allowed)
        self.assertEqual(fresh.mode, RuntimePreflightMode.FULL_STARTUP)
        self.assertTrue(fresh.service_plan.permits(ServiceId.BACKEND_API))
        self.assertTrue(fresh.service_plan.ollama_reuse_candidate)

    def test_ollama_occupied_is_only_a_reuse_candidate(self):
        result = self._evaluate(port_state=PortState.OCCUPIED)
        self.assertFalse(result.allowed)
        evidence = self._evaluate(
            port_probe=lambda endpoint: (
                PortState.OCCUPIED if "11434" in endpoint else PortState.AVAILABLE
            )
        )
        self.assertTrue(evidence.allowed)
        self.assertTrue(evidence.service_plan.ollama_reuse_candidate)

    def test_invalid_or_incomplete_plan_is_rejected(self):
        plan = self._evaluate().service_plan
        with self.assertRaises(ValueError):
            RuntimeServicePlan(
                plan.services[:-1],
                plan.execution_context,
                plan.mode,
                plan.authorized_services,
                plan.ollama_reuse_candidate,
                plan.ollama_endpoint,
                plan.ollama_bind_host,
                plan.ollama_bind_port,
                plan.ollama_host_environment,
                plan.api_endpoint,
                plan.dashboard_endpoint,
                plan.api_bind_host,
                plan.dashboard_bind_host,
            )
        cyclic_api = replace(plan.services[1], dependencies=(ServiceId.DASHBOARD,))
        with self.assertRaises(ValueError):
            RuntimeServicePlan(
                (plan.services[0], cyclic_api, plan.services[2]),
                plan.execution_context,
                plan.mode,
                plan.authorized_services,
                plan.ollama_reuse_candidate,
                plan.ollama_endpoint,
                plan.ollama_bind_host,
                plan.ollama_bind_port,
                plan.ollama_host_environment,
                plan.api_endpoint,
                plan.dashboard_endpoint,
                plan.api_bind_host,
                plan.dashboard_bind_host,
            )
        with self.assertRaises(ValueError):
            RuntimeServicePlan(
                (plan.services[0], plan.services[1], plan.services[1]),
                plan.execution_context,
                plan.mode,
                plan.authorized_services,
                plan.ollama_reuse_candidate,
                plan.ollama_endpoint,
                plan.ollama_bind_host,
                plan.ollama_bind_port,
                plan.ollama_host_environment,
                plan.api_endpoint,
                plan.dashboard_endpoint,
                plan.api_bind_host,
                plan.dashboard_bind_host,
            )

    def test_preflight_is_read_only_and_result_does_not_leak_secret(self):
        env_path = self.root / "apps/api/.env"
        original = env_path.read_bytes()
        result = self._evaluate()
        self.assertEqual(env_path.read_bytes(), original)
        self.assertNotIn("preflight-test-secret-marker", repr(result))

    def test_allowed_result_cannot_drop_endpoint_evidence_or_change_plan_mode(self):
        result = self._evaluate()
        with self.assertRaises(ValueError):
            RuntimePreflightResult(
                result.mode,
                execution_context=self.context,
                service_plan=result.service_plan,
                endpoint_evidence=(),
                evidence_fingerprint=result.evidence_fingerprint,
                assessment_fingerprint=result.assessment_fingerprint,
            )
        with self.assertRaises(ValueError):
            RuntimePreflightResult(
                RuntimePreflightMode.OLLAMA_DEFERRED,
                execution_context=self.context,
                service_plan=result.service_plan,
                endpoint_evidence=result.endpoint_evidence,
                evidence_fingerprint=result.evidence_fingerprint,
                assessment_fingerprint=result.assessment_fingerprint,
            )

    def test_revalidation_blocks_when_configuration_evidence_changes(self):
        initial = self._evaluate()
        changed_env = {**self.environment, "QUEUE_ENABLED": "true"}
        fresh = revalidate_runtime_preflight(
            initial,
            self.context,
            self._report(),
            environ=changed_env,
            platform_probe=lambda: ("Darwin", "arm64"),
            executable_probe=lambda *_args: ExecutableState.VERIFIED,
            port_probe=lambda _endpoint: PortState.AVAILABLE,
        )
        self.assertFalse(fresh.allowed)
        self.assertIn("preflight.queue_unsupported", {x.code for x in fresh.blockers})

    def test_revalidation_detects_ports_or_assessment_changing(self):
        initial = self._evaluate()
        changed_port = revalidate_runtime_preflight(
            initial,
            self.context,
            self._report(),
            environ=self.environment,
            platform_probe=lambda: ("Darwin", "arm64"),
            executable_probe=lambda *_args: ExecutableState.VERIFIED,
            port_probe=lambda endpoint: (
                PortState.OCCUPIED if "8000" in endpoint else PortState.AVAILABLE
            ),
        )
        self.assertIn(
            "preflight.port_conflict", {x.code for x in changed_port.blockers}
        )
        invalid_context = ExecutionContext(Path(self.temporary.name))
        rejected = revalidate_runtime_preflight(
            initial, invalid_context, self._report()
        )
        self.assertIn(
            "preflight.revalidation_context_invalid",
            {item.code for item in rejected.blockers},
        )

    def test_runtime_directory_writes_do_not_change_launch_baseline(self):
        initial = self._evaluate()
        (self.root / "apps/api/data").mkdir(parents=True)
        (self.root / "apps/dashboard/.next/cache").mkdir(parents=True)
        fresh = revalidate_runtime_preflight(
            initial,
            self.context,
            self._report(),
            environ=self.environment,
            platform_probe=lambda: ("Darwin", "arm64"),
            executable_probe=lambda *_args: ExecutableState.VERIFIED,
            port_probe=lambda _endpoint: PortState.AVAILABLE,
        )
        self.assertTrue(fresh.allowed)

    def test_replacing_repository_directory_invalidates_launch_baseline(self):
        initial = self._evaluate()
        moved = self.root.with_name("repo replaced")
        self.root.rename(moved)
        self.root.mkdir()
        fresh = revalidate_runtime_preflight(
            initial,
            self.context,
            self._report(),
            environ=self.environment,
            platform_probe=lambda: ("Darwin", "arm64"),
            executable_probe=lambda *_args: ExecutableState.VERIFIED,
            port_probe=lambda _endpoint: PortState.AVAILABLE,
        )
        self.assertFalse(fresh.allowed)
        self.assertTrue(fresh.blockers)

    def test_launch_baseline_still_binds_executable_configuration_and_manifests(self):
        def recheck(initial):
            return revalidate_runtime_preflight(
                initial,
                self.context,
                self._report(),
                environ=self.environment,
                platform_probe=lambda: ("Darwin", "arm64"),
                executable_probe=lambda *_args: ExecutableState.VERIFIED,
                port_probe=lambda _endpoint: PortState.AVAILABLE,
            )

        initial = self._evaluate()
        original = self.context.node_path.read_bytes()
        self.context.node_path.write_bytes(original + b"replacement")
        self.assertIn(
            "preflight.evidence_changed", {x.code for x in recheck(initial).blockers}
        )

        initial = self._evaluate()
        (self.root / "apps/api/.env").write_text(
            "JWT_SECRET=changed-runtime-secret-marker-with-enough-length\n",
            encoding="utf-8",
        )
        self.assertFalse(recheck(initial).allowed)

        (self.root / "apps/api/.env").write_text(
            "JWT_SECRET=preflight-test-secret-marker-with-enough-length\n",
            encoding="utf-8",
        )
        initial = self._evaluate()
        (self.root / "apps/dashboard/package.json").write_text(
            '{"name":"@embaid/dashboard","scripts":{"dev":"next dev --turbo"}}',
            encoding="utf-8",
        )
        self.assertFalse(recheck(initial).allowed)

    def test_session_owned_port_override_is_not_a_public_preflight_input(self):
        with self.assertRaises(TypeError):
            evaluate_runtime_preflight(
                self.context,
                self._report(),
                environ=self.environment,
                owned_endpoints={},
            )

    def test_malformed_database_url_and_unsupported_node_env_are_blocked(self):
        malformed = self._evaluate(
            environ={
                **self.environment,
                "DATABASE_URL": "sqlite+aiosqlite://[malformed",
            }
        )
        self.assertFalse(malformed.allowed)
        self.assertIn(
            "preflight.database_unsupported",
            {item.code for item in malformed.blockers},
        )
        production = self._evaluate(
            environ={**self.environment, "NODE_ENV": "production"}
        )
        self.assertFalse(production.allowed)
        self.assertIn(
            "preflight.dashboard_node_env_unsupported",
            {item.code for item in production.blockers},
        )


if __name__ == "__main__":
    unittest.main()
