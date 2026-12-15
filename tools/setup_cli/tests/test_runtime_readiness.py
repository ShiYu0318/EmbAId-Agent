import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

from setup_cli.core.models import CheckResult, ProbeFailureReason, Status
from setup_cli.deployments.local import _config_check
from setup_cli.installation.configuration import (
    ConfigState,
    ConfigurationManager,
)
from setup_cli.installation.context import ExecutionContext
from setup_cli.installation.ollama import OllamaResponse
from setup_cli.installation.planner import ConfigurationFacts, ConfigurationState
from setup_cli.runtime import (
    InstallationReadiness,
    RequirementResult,
    RequirementState,
    evaluate_installation_readiness,
)
from setup_cli.runtime.readiness import (
    DOCTOR_REQUIREMENTS,
    REQUIRED_REQUIREMENT_IDS,
    InstallationReadinessReport,
    _aggregate,
)

ROOT = Path(__file__).resolve().parents[3]
MODELS = ("llama3:latest", "nomic-embed-text:latest")


def _checks(overrides=None):
    overrides = overrides or {}
    checks = []
    for check_id in DOCTOR_REQUIREMENTS:
        status = overrides.get(check_id, Status.PASS)
        message_key = f"{check_id}.fixture"
        if check_id == "ollama.service" and status == Status.WARNING:
            message_key = "ollama.service.unreachable"
        if check_id in {"ollama.chat_model", "ollama.embedding_model"}:
            message_key = (
                "ollama.model.missing"
                if status == Status.FAIL
                else "ollama.model.service_unavailable"
                if status == Status.SKIPPED
                else "ollama.model.present"
            )
        if check_id == "config.provider" and status in {Status.FAIL, Status.WARNING}:
            message_key = "config.provider.unsupported"
        if check_id == "config.required" and status == Status.FAIL:
            message_key = "config.required.missing"
        if check_id.startswith("tool.") and status == Status.FAIL:
            message_key = "tool.missing"
        checks.append(
            CheckResult(
                check_id,
                "test",
                status,
                "test evidence",
                required=True,
                message_key=message_key,
                model_name=(
                    "llama3"
                    if check_id == "ollama.chat_model"
                    else "nomic-embed-text"
                    if check_id == "ollama.embedding_model"
                    else None
                ),
            )
        )
    checks.extend(
        (
            CheckResult("service.api", "service", Status.FAIL, "stopped"),
            CheckResult("service.frontend", "service", Status.FAIL, "stopped"),
        )
    )
    return checks


def _facts():
    return ConfigurationFacts(
        state=ConfigurationState.VALID_OLLAMA,
        jwt_secret_validated=True,
        chat_model="llama3",
        embedding_model="nomic-embed-text",
        embedding_dimension=768,
        ollama_base_url="http://localhost:11434",
        chat_provider="ollama",
        embedding_provider="ollama",
    )


class RuntimeReadinessTests(unittest.TestCase):
    def setUp(self):
        self.context = ExecutionContext(ROOT)

    def evaluate(
        self,
        statuses=None,
        *,
        actual_dimension=None,
        tags=None,
        tags_probe=None,
        widget=(True, True),
        config_state=ConfigState.VALID,
        facts=None,
        diagnostics=None,
        dimension_probe=None,
    ):
        chosen_tags = tags if tags is not None else OllamaResponse("present", MODELS)
        chosen_statuses = dict(statuses or {})
        if config_state == ConfigState.MISSING:
            chosen_statuses["config.provider"] = Status.WARNING
        elif config_state == ConfigState.INVALID:
            chosen_statuses["config.required"] = Status.FAIL
            chosen_statuses["config.provider"] = Status.WARNING
        return evaluate_installation_readiness(
            self.context,
            diagnostics=diagnostics
            or (
                lambda *_args, **_kwargs: (
                    {
                        "operating_system": "Darwin",
                        "architecture": "arm64",
                        "supported": True,
                    },
                    _checks(chosen_statuses),
                )
            ),
            configuration_factory=lambda _context: SimpleNamespace(
                inspect_effective_environment=lambda: SimpleNamespace(
                    state=config_state,
                    facts=facts or _facts(),
                )
            ),
            bootstrap_check=lambda _context: True,
            widget_probe=lambda _root: widget,
            tags_probe=tags_probe or (lambda _endpoint: chosen_tags),
            dimension_probe=dimension_probe
            or (lambda _endpoint, _model: actual_dimension),
        )

    def test_complete_fixed_requirement_set_is_required_for_ready(self):
        report = self.evaluate(actual_dimension=768)
        self.assertEqual(report.readiness, InstallationReadiness.READY)
        self.assertEqual(
            {item.requirement_id for item in report.requirements},
            REQUIRED_REQUIREMENT_IDS,
        )
        self.assertTrue(
            all(
                item.state == RequirementState.SATISFIED for item in report.requirements
            )
        )

    def test_empty_incomplete_unknown_and_duplicate_requirements_fail_closed(self):
        self.assertEqual(_aggregate(()), InstallationReadiness.UNVERIFIED)
        one = RequirementResult(
            "repository.identity", RequirementState.SATISFIED, "readiness.test"
        )
        self.assertEqual(_aggregate((one,)), InstallationReadiness.UNVERIFIED)
        with self.assertRaises(ValueError):
            RequirementResult(
                "fixture.condition", RequirementState.SATISFIED, "readiness.test"
            )
        with self.assertRaises(TypeError):
            DOCTOR_REQUIREMENTS["unknown.check"] = "unknown.requirement"
        with self.assertRaises(ValueError):
            InstallationReadinessReport(InstallationReadiness.READY, ())
        complete = tuple(
            RequirementResult(item, RequirementState.SATISFIED, "readiness.test")
            for item in sorted(REQUIRED_REQUIREMENT_IDS)
        )
        with self.assertRaises(ValueError):
            InstallationReadinessReport(
                InstallationReadiness.READY, (*complete, complete[0])
            )

    def test_aggregation_precedence_is_error_then_missing_then_unverified(self):
        complete = [
            RequirementResult(item, RequirementState.SATISFIED, "readiness.test")
            for item in sorted(REQUIRED_REQUIREMENT_IDS)
        ]
        self.assertEqual(_aggregate(complete), InstallationReadiness.READY)
        complete[0] = RequirementResult(
            complete[0].requirement_id, RequirementState.UNVERIFIED, "readiness.test"
        )
        self.assertEqual(_aggregate(complete), InstallationReadiness.UNVERIFIED)
        complete[1] = RequirementResult(
            complete[1].requirement_id, RequirementState.MISSING, "readiness.test"
        )
        self.assertEqual(_aggregate(complete), InstallationReadiness.NOT_READY)
        complete[2] = RequirementResult(
            complete[2].requirement_id, RequirementState.ERROR, "readiness.test"
        )
        self.assertEqual(_aggregate(complete), InstallationReadiness.ERROR)

    def test_widget_missing_or_unsafe_and_dimension_mismatch_never_ready(self):
        missing_widget = self.evaluate(actual_dimension=768, widget=(True, False))
        unsafe_widget = self.evaluate(actual_dimension=768, widget=(False, False))
        mismatch = self.evaluate(actual_dimension=1024)
        self.assertEqual(missing_widget.readiness, InstallationReadiness.NOT_READY)
        self.assertEqual(unsafe_widget.readiness, InstallationReadiness.ERROR)
        self.assertEqual(mismatch.readiness, InstallationReadiness.NOT_READY)

    def test_dimension_probe_error_is_error_and_no_result_is_unverified(self):
        failed = self.evaluate(
            dimension_probe=lambda _endpoint, _model: (_ for _ in ()).throw(
                RuntimeError("secret marker")
            )
        )
        unknown = self.evaluate(actual_dimension=None)
        self.assertEqual(failed.readiness, InstallationReadiness.ERROR)
        self.assertEqual(unknown.readiness, InstallationReadiness.UNVERIFIED)
        self.assertNotIn("secret marker", repr(failed))

    def test_ollama_unreachable_is_unverified_but_confirmed_missing_model_is_not_ready(
        self,
    ):
        unreachable = self.evaluate(
            {
                "ollama.service": Status.WARNING,
                "ollama.chat_model": Status.SKIPPED,
                "ollama.embedding_model": Status.SKIPPED,
            },
            tags=OllamaResponse("unavailable"),
        )
        missing = self.evaluate(
            {"ollama.chat_model": Status.FAIL},
            tags=OllamaResponse("present", ("nomic-embed-text:latest",)),
        )
        self.assertEqual(unreachable.readiness, InstallationReadiness.UNVERIFIED)
        self.assertEqual(missing.readiness, InstallationReadiness.NOT_READY)

    def test_ollama_doctor_error_is_not_downgraded_by_tags(self):
        checks = _checks()
        index = next(
            i
            for i, item in enumerate(checks)
            if item.check_id == "ollama.embedding_model"
        )
        checks[index] = replace(checks[index], status=Status.ERROR)
        dimension = Mock(return_value=768)
        report = self.evaluate(
            diagnostics=lambda *_args, **_kwargs: (
                {
                    "operating_system": "Darwin",
                    "architecture": "arm64",
                    "supported": True,
                },
                checks,
            ),
            tags=OllamaResponse("present", MODELS),
            dimension_probe=dimension,
        )
        states = {item.requirement_id: item.state for item in report.requirements}
        self.assertEqual(states["ollama.embedding_model"], RequirementState.ERROR)
        self.assertEqual(report.readiness, InstallationReadiness.ERROR)
        dimension.assert_not_called()

    def test_pass_with_probe_failure_is_error_even_when_tags_pass(self):
        checks = _checks()
        index = next(
            i
            for i, item in enumerate(checks)
            if item.check_id == "ollama.embedding_model"
        )
        checks[index] = replace(
            checks[index], probe_failure_reason=ProbeFailureReason.EXECUTION_ERROR
        )
        dimension = Mock(return_value=768)
        report = self.evaluate(
            diagnostics=lambda *_args, **_kwargs: (
                {
                    "operating_system": "Darwin",
                    "architecture": "arm64",
                    "supported": True,
                },
                checks,
            ),
            tags=OllamaResponse("present", MODELS),
            dimension_probe=dimension,
        )
        states = {item.requirement_id: item.state for item in report.requirements}
        self.assertEqual(states["ollama.embedding_model"], RequirementState.ERROR)
        dimension.assert_not_called()

    def test_facts_not_ready_preserves_ollama_error_and_skips_dimension_probe(self):
        checks = _checks()
        index = next(
            i for i, item in enumerate(checks) if item.check_id == "ollama.chat_model"
        )
        checks[index] = replace(checks[index], status=Status.ERROR)
        dimension = Mock(return_value=768)
        report = self.evaluate(
            config_state=ConfigState.INVALID,
            diagnostics=lambda *_args, **_kwargs: (
                {
                    "operating_system": "Darwin",
                    "architecture": "arm64",
                    "supported": True,
                },
                checks,
            ),
            dimension_probe=dimension,
        )
        states = {item.requirement_id: item.state for item in report.requirements}
        self.assertEqual(states["ollama.chat_model"], RequirementState.ERROR)
        dimension.assert_not_called()

    def test_configuration_and_chat_model_errors_skip_embedding_probe(self):
        for check_id in ("config.provider", "ollama.chat_model"):
            with self.subTest(check_id=check_id):
                checks = _checks()
                index = next(
                    i for i, item in enumerate(checks) if item.check_id == check_id
                )
                checks[index] = replace(checks[index], status=Status.ERROR)
                dimension = Mock(return_value=768)
                report = self.evaluate(
                    diagnostics=lambda *_args, selected_checks=checks, **_kwargs: (
                        {
                            "operating_system": "Darwin",
                            "architecture": "arm64",
                            "supported": True,
                        },
                        selected_checks,
                    ),
                    dimension_probe=dimension,
                )
                self.assertEqual(report.readiness, InstallationReadiness.ERROR)
                dimension.assert_not_called()

    def test_tool_missing_is_not_ready_but_probe_failure_is_error_or_unverified(self):
        missing = self.evaluate(
            {"tool.node": Status.FAIL},
            actual_dimension=768,
        )
        self.assertEqual(missing.readiness, InstallationReadiness.NOT_READY)
        checks = _checks()
        node_idx = next(
            i for i, item in enumerate(checks) if item.check_id == "tool.node"
        )
        checks[node_idx] = CheckResult(
            "tool.node",
            "tool",
            Status.ERROR,
            "probe",
            message_key="tool.execution_error",
        )
        error = self.evaluate(
            diagnostics=lambda *_a, **_k: (
                {
                    "operating_system": "Darwin",
                    "architecture": "arm64",
                    "supported": True,
                },
                checks,
            )
        )
        self.assertEqual(error.readiness, InstallationReadiness.ERROR)
        checks[node_idx] = CheckResult(
            "tool.node",
            "tool",
            Status.WARNING,
            "unknown",
            message_key="tool.version_unparsed",
            probe_failure_reason=ProbeFailureReason.VERSION_PARSE_FAILURE,
        )
        unverified = self.evaluate(
            diagnostics=lambda *_a, **_k: (
                {
                    "operating_system": "Darwin",
                    "architecture": "arm64",
                    "supported": True,
                },
                checks,
            ),
            actual_dimension=768,
        )
        self.assertEqual(unverified.readiness, InstallationReadiness.UNVERIFIED)

        checks[node_idx] = CheckResult(
            "tool.node",
            "tool",
            Status.PASS,
            "contradictory probe evidence",
            probe_failure_reason=ProbeFailureReason.EXECUTION_ERROR,
        )
        contradictory = self.evaluate(
            diagnostics=lambda *_a, **_k: (
                {
                    "operating_system": "Darwin",
                    "architecture": "arm64",
                    "supported": True,
                },
                checks,
            ),
            actual_dimension=768,
        )
        self.assertEqual(contradictory.readiness, InstallationReadiness.ERROR)

    def test_configuration_states_and_secret_marker_are_read_only(self):
        for state, expected in (
            (ConfigState.MISSING, InstallationReadiness.NOT_READY),
            (ConfigState.INVALID, InstallationReadiness.NOT_READY),
            (ConfigState.UNSAFE, InstallationReadiness.ERROR),
            (ConfigState.ERROR, InstallationReadiness.ERROR),
        ):
            with self.subTest(state=state):
                self.assertEqual(self.evaluate(config_state=state).readiness, expected)

        secret = "RUNTIME_TEST_SECRET_MARKER_932174"
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            api = root / "apps" / "api"
            api.mkdir(parents=True)
            config = api / ".env"
            original = (
                f"JWT_SECRET={secret}\n"
                "DEFAULT_CHAT_PROVIDER=ollama\nDEFAULT_CHAT_MODEL=llama3\n"
                "DEFAULT_EMBEDDING_PROVIDER=ollama\n"
                "DEFAULT_EMBEDDING_MODEL=nomic-embed-text\n"
                "EMBEDDING_DIMENSIONS=768\n"
                "OLLAMA_BASE_URL=http://localhost:11434\n"
            )
            config.write_text(original, encoding="utf-8")
            inspection = ConfigurationManager(
                ExecutionContext(root), environ={}
            ).inspect_effective_environment()
            self.assertEqual(config.read_text(encoding="utf-8"), original)
            self.assertNotIn(secret, repr(inspection))
            _env_check, diagnostic_checks, _effective_values = _config_check(
                config, environ={}
            )
            public_checks = [item.as_dict() for item in diagnostic_checks]
            self.assertNotIn(secret, repr(public_checks))

    def test_doctor_and_configuration_model_disagreement_is_error(self):
        checks = _checks()
        idx = next(
            i for i, item in enumerate(checks) if item.check_id == "ollama.chat_model"
        )
        checks[idx] = CheckResult(
            "ollama.chat_model",
            "provider",
            Status.PASS,
            "present",
            model_name="other-model",
            message_key="ollama.model.present",
        )
        report = self.evaluate(
            diagnostics=lambda *_a, **_k: (
                {
                    "operating_system": "Darwin",
                    "architecture": "arm64",
                    "supported": True,
                },
                checks,
            ),
            actual_dimension=768,
        )
        self.assertEqual(report.readiness, InstallationReadiness.ERROR)

    def test_non_mac_platform_does_not_inherit_doctor_pass(self):
        report = self.evaluate(
            diagnostics=lambda *_a, **_k: (
                {
                    "operating_system": "Linux",
                    "architecture": "x86_64",
                    "supported": True,
                },
                _checks(),
            ),
            actual_dimension=768,
        )
        self.assertEqual(report.readiness, InstallationReadiness.NOT_READY)

    def test_untrusted_repository_stops_before_any_other_probe(self):
        with tempfile.TemporaryDirectory() as temp:
            context = ExecutionContext(Path(temp))
            diagnostics = Mock()
            manager_factory = Mock()
            bootstrap = Mock()
            widget = Mock()
            report = evaluate_installation_readiness(
                context,
                diagnostics=diagnostics,
                configuration_factory=manager_factory,
                bootstrap_check=bootstrap,
                widget_probe=widget,
            )
            self.assertEqual(report.readiness, InstallationReadiness.ERROR)
            diagnostics.assert_not_called()
            manager_factory.assert_not_called()
            bootstrap.assert_not_called()
            widget.assert_not_called()

    def test_missing_doctor_check_is_unverified_and_diagnostic_failure_is_reportable(
        self,
    ):
        missing_checks = _checks()
        missing_checks = [
            item for item in missing_checks if item.check_id != "tool.node"
        ]
        missing = self.evaluate(
            diagnostics=lambda *_a, **_k: (
                {
                    "operating_system": "Darwin",
                    "architecture": "arm64",
                    "supported": True,
                },
                missing_checks,
            )
        )
        self.assertEqual(missing.readiness, InstallationReadiness.UNVERIFIED)
        self.assertIn("tool.node", missing.unverified_requirements)

        failed = self.evaluate(
            diagnostics=lambda *_a, **_k: (_ for _ in ()).throw(
                RuntimeError("private diagnostic detail")
            )
        )
        self.assertEqual(failed.readiness, InstallationReadiness.ERROR)
        self.assertIn("doctor.diagnostics", failed.error_requirements)
        self.assertNotIn("private diagnostic detail", repr(failed))

    def test_configuration_is_inspected_once_and_unsafe_endpoint_is_not_probed(self):
        manager = Mock()
        manager.inspect_effective_environment.return_value = SimpleNamespace(
            state=ConfigState.VALID,
            facts=_facts(),
        )
        factory = Mock(return_value=manager)
        tags = Mock(return_value=OllamaResponse("present", MODELS))
        evaluate_installation_readiness(
            self.context,
            diagnostics=lambda *_a, **_k: (
                {
                    "operating_system": "Darwin",
                    "architecture": "arm64",
                    "supported": True,
                },
                _checks(),
            ),
            configuration_factory=factory,
            bootstrap_check=lambda _context: True,
            widget_probe=lambda _root: (True, True),
            tags_probe=tags,
            dimension_probe=lambda _endpoint, _model: 768,
        )
        factory.assert_called_once_with(self.context)
        manager.inspect_effective_environment.assert_called_once_with()

        unsafe_facts = SimpleNamespace(
            **{
                **_facts().__dict__,
                "ollama_base_url": "http://example.invalid",
            }
        )
        tags.reset_mock()
        invalid = self.evaluate(facts=unsafe_facts, tags_probe=tags)
        self.assertEqual(invalid.readiness, InstallationReadiness.ERROR)
        tags.assert_not_called()

    def test_report_rejects_inconsistent_readiness_and_unsafe_message_identifier(self):
        with self.assertRaises(ValueError):
            RequirementResult(
                "repository.identity", RequirementState.ERROR, "unsafe message marker"
            )
        all_ready = tuple(
            RequirementResult(item, RequirementState.MISSING, "readiness.test")
            for item in sorted(REQUIRED_REQUIREMENT_IDS)
        )
        with self.assertRaises(ValueError):
            InstallationReadinessReport(InstallationReadiness.READY, all_ready)


if __name__ == "__main__":
    unittest.main()
