import errno
import json
import os
import platform
import socket
import subprocess
import tempfile
import threading
import time
import unittest
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from setup_cli.core.models import CheckResult, Status
from setup_cli.installation.configuration import ConfigurationManager
from setup_cli.installation.context import ExecutionContext
from setup_cli.installation.executor import ExecutionAuthorization, planning_fingerprint
from setup_cli.installation.models import SetupMode
from setup_cli.installation.planner import (
    ConfigurationFacts,
    ConfigurationState,
    PlannerOptions,
    plan_installation,
)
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
    _port_state,
    _run_version,
    _verify_api_python,
)
from setup_cli.runtime.readiness import (
    REQUIRED_REQUIREMENT_IDS,
    InstallationReadinessReport,
)
from setup_cli.wizard_orchestrator import _configuration_request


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

    def _version_state(self, tool, version):
        with patch(
            "setup_cli.runtime.preflight.run_command",
            return_value=SimpleNamespace(
                error=None,
                timed_out=False,
                returncode=0,
                stdout=version,
                stderr="",
            ),
        ):
            return _run_version(
                tool,
                getattr(self.context, f"{tool}_path"),
                self.context,
                node=self.context.node_path if tool == "pnpm" else None,
            )[0]

    def _version_state_with_output(self, tool, *, stdout, stderr):
        with patch(
            "setup_cli.runtime.preflight.run_command",
            return_value=SimpleNamespace(
                error=None,
                timed_out=False,
                returncode=0,
                stdout=stdout,
                stderr=stderr,
            ),
        ):
            return _run_version(
                tool,
                getattr(self.context, f"{tool}_path"),
                self.context,
            )[0]

    def test_node_major_only_minimum_uses_shared_version_comparison(self):
        for detected, expected in (
            ("v19.9.0", ExecutableState.UNVERIFIED),
            ("v20.0.0", ExecutableState.VERIFIED),
            ("v20.1.0", ExecutableState.VERIFIED),
            ("v26.13.0", ExecutableState.VERIFIED),
            ("v20.0.0-rc.1", ExecutableState.UNVERIFIED),
            ("not-a-version", ExecutableState.UNVERIFIED),
        ):
            with self.subTest(detected=detected):
                self.assertEqual(self._version_state("node", detected), expected)

    def test_node_complete_minimum_and_pnpm_exact_prerelease_policy(self):
        package = json.loads((self.root / "package.json").read_text())
        package["engines"]["node"] = ">=20.1.5"
        (self.root / "package.json").write_text(json.dumps(package), encoding="utf-8")
        self.assertEqual(
            self._version_state("node", "v20.1.4"), ExecutableState.UNVERIFIED
        )
        self.assertEqual(
            self._version_state("node", "v20.1.5"), ExecutableState.VERIFIED
        )
        self.assertEqual(
            self._version_state("node", "v20.2.0"), ExecutableState.VERIFIED
        )
        self.assertEqual(
            self._version_state("pnpm", "10.33.0"), ExecutableState.VERIFIED
        )
        self.assertEqual(
            self._version_state("pnpm", "10.34.0"), ExecutableState.UNVERIFIED
        )
        self.assertEqual(
            self._version_state("pnpm", "10.33.0-rc.1"), ExecutableState.UNVERIFIED
        )

    def test_invalid_node_requirement_fails_closed(self):
        package = json.loads((self.root / "package.json").read_text())
        for requirement in (">=twenty", ">=20garbage", ">=20 is required"):
            with self.subTest(requirement=requirement):
                package["engines"]["node"] = requirement
                (self.root / "package.json").write_text(
                    json.dumps(package), encoding="utf-8"
                )
                self.assertEqual(
                    self._version_state("node", "v26.13.0"), ExecutableState.ERROR
                )

    def test_empty_and_whitespace_version_output_is_unverified(self):
        for output in ("", " \n\t\n"):
            with self.subTest(output=repr(output)):
                self.assertEqual(
                    self._version_state("node", output), ExecutableState.UNVERIFIED
                )

    def test_version_output_can_be_read_from_stderr_without_empty_stdout_crash(self):
        self.assertEqual(
            self._version_state_with_output("node", stdout="  \n", stderr="v20.0.0\n"),
            ExecutableState.VERIFIED,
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

    def test_selected_api_python_identity_mismatch_is_not_silently_replaced(self):
        wrong_prefix = self.root / ".different-venv"
        wrong_prefix.mkdir()
        selected = self.context.api_python_path
        payload = {
            "executable": str(selected),
            "prefix": str(wrong_prefix),
            "version": [3, 13, 15],
            "uvicorn": True,
        }
        with patch(
            "setup_cli.runtime.preflight.run_command",
            return_value=SimpleNamespace(
                error=None,
                timed_out=False,
                returncode=0,
                stdout=json.dumps(payload),
                stderr="",
            ),
        ):
            self.assertEqual(
                _verify_api_python(self.context), ExecutableState.UNVERIFIED
            )
        self.assertEqual(self.context.api_python_path, selected)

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
            {"QUEUE_ENABLED": "not-a-boolean"},
            {"NEXT_PUBLIC_API_URL": "https://remote.example"},
        )
        for change in overrides:
            with self.subTest(change=tuple(change)):
                environment = {**self.environment, **change}
                result = self._evaluate(environ=environment)
                self.assertFalse(result.allowed)
                self.assertNotIn("credential-marker", repr(result))

    def test_process_environment_true_overrides_env_false(self):
        api_env = self.root / "apps/api/.env"
        api_env.write_text(
            api_env.read_text(encoding="utf-8") + "QUEUE_ENABLED=false\n",
            encoding="utf-8",
        )
        effective = {**self.environment, "QUEUE_ENABLED": "true"}
        result = self._evaluate(environ=effective)
        self.assertIn(
            "preflight.queue_unsupported", {item.code for item in result.blockers}
        )
        self.assertIn("QUEUE_ENABLED=false", api_env.read_text(encoding="utf-8"))

    def test_environment_override_queue_false_enables_runtime_preflight(self):
        api_env = self.root / "apps/api/.env"
        api_env.write_text(
            api_env.read_text(encoding="utf-8") + "QUEUE_ENABLED=false\n",
            encoding="utf-8",
        )
        effective = dict(self.environment)
        effective.pop("QUEUE_ENABLED")
        result = self._evaluate(environ=effective)
        self.assertTrue(result.allowed, result.blockers)

    def test_queue_false_environment_aliases_are_supported(self):
        for value in ("0", "no", "OFF"):
            with self.subTest(value=value):
                effective = {**self.environment, "QUEUE_ENABLED": value}
                result = self._evaluate(environ=effective)
                self.assertTrue(result.allowed, result.blockers)

    @unittest.skipUnless(
        os.name == "posix" and hasattr(os, "fchmod"),
        "real configuration writes require POSIX descriptor permissions",
    )
    def test_wizard_generated_queue_setting_is_used_by_preflight(self):
        from test_installation_planner import report

        manager = ConfigurationManager(self.context, environ={})
        planning = plan_installation(
            report(
                {
                    "config.env": Status.WARNING,
                    "config.required": Status.FAIL,
                    "config.provider": Status.WARNING,
                }
            ),
            self.root,
            PlannerOptions(
                mode=SetupMode.QUICK,
                configuration=manager.inspect().facts,
                configure_missing_settings=True,
                widget_bundle_present=True,
                bootstrap_ready=True,
            ),
        )
        self.assertTrue(planning.is_executable, planning.blocking_issues)
        request = _configuration_request(planning)
        self.assertIs(request.queue_enabled, False)
        preview = manager.preview(request)
        self.assertFalse(preview.blocked, preview.error_code)
        config_actions = tuple(
            action
            for action in planning.plan.actions
            if action.action_id.startswith("config.")
        )
        authorization = ExecutionAuthorization(
            planning_fingerprint(planning, self.context),
            True,
            frozenset(
                action.action_id
                for action in config_actions
                if action.confirmation_type.value == "individual"
            ),
            frozenset(
                (action.action_id, preview.snapshot_id) for action in config_actions
            ),
        )
        for action in config_actions:
            result = manager.execute_action(action, preview, planning, authorization)
            self.assertTrue(result.success, (action.action_id, result.error_code))

        generated = self.root / "apps/api/.env"
        self.assertIn("QUEUE_ENABLED=false", generated.read_text(encoding="utf-8"))
        self.assertIs(
            manager.inspect_effective_environment().facts.queue_enabled, False
        )
        effective = dict(self.environment)
        effective.pop("QUEUE_ENABLED")
        self.assertTrue(self._evaluate(environ=effective).allowed)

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


class RuntimePortProbeTests(unittest.TestCase):
    class ProbeSocket:
        def __init__(
            self,
            *,
            connect_result=errno.ECONNREFUSED,
            bind_error=None,
            setsockopt_error=None,
        ):
            self.connect_result = connect_result
            self.bind_error = bind_error
            self.setsockopt_error = setsockopt_error
            self.operations = []
            self.closed = False

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            self.closed = True

        def settimeout(self, timeout):
            self.operations.append(("timeout", timeout))

        def connect_ex(self, address):
            self.operations.append(("connect_ex", address))
            return self.connect_result

        def setsockopt(self, level, option, value):
            self.operations.append(("setsockopt", level, option, value))
            if self.setsockopt_error is not None:
                raise self.setsockopt_error

        def bind(self, address):
            self.operations.append(("bind", address))
            if self.bind_error is not None:
                raise self.bind_error

    def _run_probe(
        self,
        *,
        family=socket.AF_INET,
        connect_result=errno.ECONNREFUSED,
        bind_error=None,
        setsockopt_error=None,
        system="Darwin",
        architecture="arm64",
    ):
        host = "127.0.0.1" if family == socket.AF_INET else "::1"
        port = 43210
        sockaddr = (host, port) if family == socket.AF_INET else (host, port, 0, 0)
        connect_socket = self.ProbeSocket(connect_result=connect_result)
        bind_socket = self.ProbeSocket(
            bind_error=bind_error, setsockopt_error=setsockopt_error
        )
        socket_families = []
        sockets = iter((connect_socket, bind_socket))

        def make_socket(actual_family, *_args):
            socket_families.append(actual_family)
            return next(sockets)

        endpoint_host = host if family == socket.AF_INET else f"[{host}]"
        with (
            patch(
                "setup_cli.runtime.preflight.socket.getaddrinfo",
                side_effect=[
                    [(family, socket.SOCK_STREAM, 6, "", sockaddr)],
                    OSError(errno.EADDRNOTAVAIL, "other loopback unavailable"),
                ],
            ),
            patch(
                "setup_cli.runtime.preflight.socket.socket",
                side_effect=make_socket,
            ),
            patch(
                "setup_cli.runtime.preflight._default_platform",
                return_value=(system, architecture),
            ),
        ):
            state = _port_state(f"http://{endpoint_host}:{port}")
        return state, connect_socket, bind_socket, socket_families

    def test_sets_reuse_address_before_bind_only_on_supported_runtime(self):
        state, connect_socket, bind_socket, socket_families = self._run_probe()
        self.assertEqual(state, PortState.AVAILABLE)
        self.assertTrue(connect_socket.closed)
        self.assertTrue(bind_socket.closed)
        self.assertEqual(
            bind_socket.operations,
            [
                ("setsockopt", socket.SOL_SOCKET, socket.SO_REUSEADDR, 1),
                ("bind", ("127.0.0.1", 43210)),
            ],
        )
        self.assertEqual(socket_families, [socket.AF_INET, socket.AF_INET])

    def test_connect_success_is_occupied_and_closes_probe_socket(self):
        state, connect_socket, _bind_socket, _families = self._run_probe(
            connect_result=0
        )
        self.assertEqual(state, PortState.OCCUPIED)
        self.assertTrue(connect_socket.closed)

    def test_refused_connect_and_successful_bind_is_available(self):
        state, connect_socket, bind_socket, _families = self._run_probe()
        self.assertEqual(state, PortState.AVAILABLE)
        self.assertTrue(connect_socket.closed)
        self.assertTrue(bind_socket.closed)

    def test_bind_eaddrinuse_remains_occupied(self):
        state, _connect_socket, bind_socket, _families = self._run_probe(
            bind_error=OSError(errno.EADDRINUSE, "busy")
        )
        self.assertEqual(state, PortState.OCCUPIED)
        self.assertTrue(bind_socket.closed)

    def test_unknown_connect_or_bind_error_remains_unknown(self):
        cases = (
            {"connect_result": errno.EHOSTUNREACH},
            {"bind_error": OSError(errno.EACCES, "denied")},
        )
        for options in cases:
            with self.subTest(options=options):
                state, connect_socket, bind_socket, _families = self._run_probe(
                    **options
                )
                self.assertEqual(state, PortState.UNKNOWN)
                self.assertTrue(connect_socket.closed)
                if "bind_error" in options:
                    self.assertTrue(bind_socket.closed)

    def test_setsockopt_failure_is_unknown_and_closes_both_sockets(self):
        for error in (
            OSError(errno.ENOPROTOOPT, "unsupported option"),
            OSError(errno.EADDRINUSE, "setsockopt error is not a bind conflict"),
        ):
            with self.subTest(error=error):
                state, connect_socket, bind_socket, _families = self._run_probe(
                    setsockopt_error=error
                )
                self.assertEqual(state, PortState.UNKNOWN)
                self.assertTrue(connect_socket.closed)
                self.assertTrue(bind_socket.closed)

    def test_non_macos_arm_probe_keeps_previous_bind_contract(self):
        state, _connect_socket, bind_socket, _families = self._run_probe(
            system="Linux", architecture="x86_64"
        )
        self.assertEqual(state, PortState.AVAILABLE)
        self.assertEqual(
            [item for item in bind_socket.operations if item[0] == "setsockopt"], []
        )

    def test_ipv4_and_ipv6_address_families_are_preserved(self):
        for family in (socket.AF_INET, socket.AF_INET6):
            with self.subTest(family=family):
                state, connect_socket, bind_socket, socket_families = self._run_probe(
                    family=family
                )
                self.assertEqual(state, PortState.AVAILABLE)
                self.assertEqual(socket_families, [family, family])
                self.assertEqual(
                    connect_socket.operations[1][1][0],
                    "127.0.0.1" if family == socket.AF_INET else "::1",
                )
                self.assertEqual(bind_socket.operations[-1][0], "bind")

    @unittest.skipUnless(
        platform.system() == "Darwin"
        and platform.machine().casefold() in {"arm64", "aarch64"},
        "exercises the macOS Apple Silicon TIME_WAIT probe contract",
    )
    def test_real_ipv4_server_side_time_wait_is_available(self):
        port = self._create_server_side_time_wait(socket.AF_INET, "127.0.0.1")
        self.assertEqual(_port_state(f"http://127.0.0.1:{port}"), PortState.AVAILABLE)

    @unittest.skipUnless(
        platform.system() == "Darwin"
        and platform.machine().casefold() in {"arm64", "aarch64"},
        "exercises the macOS Apple Silicon TIME_WAIT probe contract",
    )
    def test_real_ipv6_server_side_time_wait_is_available(self):
        try:
            port = self._create_server_side_time_wait(socket.AF_INET6, "::1")
        except OSError as error:
            if error.errno in {
                errno.EAFNOSUPPORT,
                errno.EADDRNOTAVAIL,
                errno.EPROTONOSUPPORT,
            }:
                self.skipTest(f"IPv6 loopback unavailable: errno {error.errno}")
            raise
        self.assertEqual(_port_state(f"http://[::1]:{port}"), PortState.AVAILABLE)

    def test_real_ipv4_listener_and_bound_socket_remain_occupied(self):
        for listen in (True, False):
            with self.subTest(listen=listen):
                occupied = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                try:
                    occupied.bind(("127.0.0.1", 0))
                    port = occupied.getsockname()[1]
                    if listen:
                        occupied.listen(1)
                    state = _port_state(f"http://127.0.0.1:{port}")
                    self.assertNotEqual(state, PortState.AVAILABLE)
                    if listen:
                        self.assertEqual(state, PortState.OCCUPIED)
                finally:
                    occupied.close()

    def test_real_ipv6_listener_and_bound_socket_remain_occupied_when_supported(self):
        for listen in (True, False):
            with self.subTest(listen=listen):
                try:
                    occupied = socket.socket(socket.AF_INET6, socket.SOCK_STREAM)
                except OSError as error:
                    if error.errno in {
                        errno.EAFNOSUPPORT,
                        errno.EADDRNOTAVAIL,
                        errno.ENOPROTOOPT,
                        errno.EPROTONOSUPPORT,
                    }:
                        self.skipTest(f"IPv6 sockets unavailable: errno {error.errno}")
                    raise
                try:
                    occupied.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
                    occupied.bind(("::1", 0, 0, 0))
                except OSError as error:
                    occupied.close()
                    if error.errno in {
                        errno.EAFNOSUPPORT,
                        errno.EADDRNOTAVAIL,
                        errno.ENOPROTOOPT,
                        errno.EPROTONOSUPPORT,
                    }:
                        self.skipTest(f"IPv6 loopback unavailable: errno {error.errno}")
                    raise
                try:
                    port = occupied.getsockname()[1]
                    if listen:
                        occupied.listen(1)
                    state = _port_state(f"http://[::1]:{port}")
                    self.assertNotEqual(state, PortState.AVAILABLE)
                    if listen:
                        self.assertEqual(state, PortState.OCCUPIED)
                finally:
                    occupied.close()

    def _create_server_side_time_wait(self, family, host):
        server = socket.socket(family, socket.SOCK_STREAM)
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
            if family == socket.AF_INET6:
                server.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
                address = (host, 0, 0, 0)
            else:
                address = (host, 0)
            server.settimeout(2)
            server.bind(address)
            server.listen(1)
            port = server.getsockname()[1]
            worker = threading.Thread(target=close_server_connection, daemon=True)
            worker.start()
            client = socket.create_connection((host, port), timeout=2)
            client.settimeout(2)
            if not accepted.wait(2):
                self.fail("temporary loopback server did not accept connection")
            self.assertEqual(client.recv(1), b"")
        finally:
            if client is not None:
                client.close()
            server.close()
            if worker is not None:
                worker.join(timeout=2)
        if worker is not None:
            self.assertFalse(
                worker.is_alive(), "temporary socket thread did not finish"
            )
        if platform.system() == "Darwin":
            matching_time_wait = self._wait_for_time_wait_local_port(host, port)
            self.assertTrue(
                matching_time_wait,
                "test did not establish server-side TIME_WAIT for its local port",
            )
            self._assert_no_reuseaddr_bind_conflicts(family, host, port)
            endpoint_host = f"[{host}]" if family == socket.AF_INET6 else host
            self.assertEqual(
                _port_state(f"http://{endpoint_host}:{port}"), PortState.AVAILABLE
            )
        return port

    def _wait_for_time_wait_local_port(self, host, port):
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline:
            result = subprocess.run(
                ["/usr/sbin/netstat", "-anv", "-p", "tcp"],
                capture_output=True,
                text=True,
                timeout=1,
                check=False,
            )
            self.assertEqual(result.returncode, 0, "netstat failed")
            if any(
                self._netstat_local_port_and_state(line) == (host, port, "TIME_WAIT")
                for line in result.stdout.splitlines()
            ):
                return True
            time.sleep(0.02)
        return False

    @staticmethod
    def _netstat_local_port_and_state(line):
        fields = line.split()
        if len(fields) < 7 or not fields[0].startswith("tcp"):
            return None
        local_address = fields[3]
        local_port = local_address.rsplit(".", 1)[-1]
        if not local_port.isdigit():
            return None
        return local_address.rsplit(".", 1)[0], int(local_port), fields[5]

    def _assert_no_reuseaddr_bind_conflicts(self, family, host, port):
        binder = socket.socket(family, socket.SOCK_STREAM)
        try:
            address = (host, port, 0, 0) if family == socket.AF_INET6 else (host, port)
            with self.assertRaises(OSError) as raised:
                binder.bind(address)
            self.assertEqual(raised.exception.errno, errno.EADDRINUSE)
        finally:
            binder.close()


if __name__ == "__main__":
    unittest.main()
