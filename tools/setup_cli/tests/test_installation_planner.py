from __future__ import annotations

import json
import os
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from setup_cli.core.models import CheckResult, DoctorReport, Status
from setup_cli.installation.models import (
    ActionCondition,
    ActionResult,
    ActionStatus,
    ActionType,
    ConditionEvidence,
    ConditionOutcome,
    ConfirmationType,
    DependencyPolicy,
    InstallAction,
    InstallationPlan,
    InstallationResult,
    InstallationStatus,
    SetupMode,
)
from setup_cli.installation.planner import (
    CHECK_IDS,
    ConfigurationFacts,
    ConfigurationState,
    PlannerOptions,
    _topological,
    plan_installation,
)

ROOT = Path(__file__).resolve().parents[3]


def report(statuses: dict[str, Status] | None = None) -> DoctorReport:
    statuses = statuses or {}
    checks = [
        CheckResult(
            check_id,
            "test",
            statuses.get(check_id, Status.PASS),
            "synthetic check result",
            required=check_id
            not in {"tool.homebrew", "service.api", "service.frontend"},
            message_key=(
                "ollama.service.url_not_loopback"
                if check_id == "ollama.service"
                and statuses.get(check_id) == Status.FAIL
                else f"{check_id}.synthetic"
            ),
            detected_version={
                "tool.node": "20.0.0",
                "tool.pnpm": "10.33.0",
                "tool.python": "3.13.0",
            }.get(check_id),
            model_name=(
                "registry.example/team/chat:v2"
                if check_id == "ollama.chat_model"
                else "nomic-embed-text:latest"
                if check_id == "ollama.embedding_model"
                else None
            ),
        )
        for check_id in CHECK_IDS
    ]
    return DoctorReport(
        {"operating_system": "Darwin", "architecture": "arm64", "supported": True},
        checks,
    )


def ready_options(**kwargs) -> PlannerOptions:
    defaults = {
        "configuration": ConfigurationFacts(
            state=ConfigurationState.VALID_OLLAMA,
            chat_model="registry.example/team/chat:v2",
            embedding_model="nomic-embed-text:latest",
            jwt_secret_validated=True,
            embedding_dimension=768,
            ollama_base_url="http://localhost:11434",
        ),
        "widget_bundle_present": True,
        "bootstrap_ready": True,
    }
    defaults.update(kwargs)
    return PlannerOptions(**defaults)


class PlannerTests(unittest.TestCase):
    def test_quick_plan_is_stable_and_topologically_ordered(self) -> None:
        source = report()
        forward = plan_installation(source, ROOT, ready_options())
        reverse = plan_installation(
            DoctorReport(source.platform, list(reversed(source.checks))),
            ROOT,
            ready_options(),
        )
        self.assertEqual(forward, reverse)
        positions = {a.action_id: i for i, a in enumerate(forward.plan.actions)}
        for action in forward.plan.actions:
            for dep in action.depends_on:
                self.assertLess(positions[dep], positions[action.action_id])
        self.assertIn("installation.verify", positions)
        self.assertEqual(
            set().union(*(set(action.check_ids) for action in forward.plan.actions)),
            set(CHECK_IDS),
        )
        self.assertEqual(positions["installation.verify"], len(positions) - 1)

    def test_repository_versions_are_attached_without_inventing_uv_minimum(
        self,
    ) -> None:
        result = plan_installation(
            report(
                {
                    "tool.node": Status.FAIL,
                    "tool.pnpm": Status.FAIL,
                    "tool.uv": Status.FAIL,
                    "tool.python": Status.FAIL,
                }
            ),
            ROOT,
            ready_options(),
        )
        actions = {action.action_id: action for action in result.plan.actions}
        self.assertEqual(
            actions["node.install"].description_params["required_version"], ">=20"
        )
        self.assertEqual(
            actions["node.install"].description_params["preferred_version"], "22"
        )
        self.assertEqual(
            actions["pnpm.install"].description_params["required_version"], "==10.33.0"
        )
        self.assertEqual(
            actions["api_python.install"].description_params["required_version"],
            ">=3.13",
        )
        self.assertNotIn("required_version", actions["uv.install"].description_params)

    def test_runtime_services_are_optional_and_never_started(self) -> None:
        result = plan_installation(
            report({"service.api": Status.WARNING, "service.frontend": Status.WARNING}),
            ROOT,
            ready_options(),
        )
        services = [
            a for a in result.plan.actions if a.action_id.startswith("service.")
        ]
        self.assertTrue(all(not a.required for a in services))
        self.assertFalse(
            any(
                a.action_type
                in {
                    ActionType.START_TEMPORARY_SERVICE,
                    ActionType.STOP_TEMPORARY_SERVICE,
                }
                for a in services
            )
        )

    def test_jwt_is_not_inferred_from_doctor_configured_status(self) -> None:
        result = plan_installation(
            report(),
            ROOT,
            ready_options(
                configuration=ConfigurationFacts(
                    state=ConfigurationState.VALID_OLLAMA,
                    chat_model="llama3",
                    embedding_model="nomic-embed-text",
                    jwt_secret_validated=None,
                )
            ),
        )
        self.assertNotIn("config.reuse", {a.action_id for a in result.plan.actions})
        self.assertTrue(
            any(issue.code == "jwt_secret_unverified" for issue in result.issues)
        )

    def test_missing_tools_and_dependencies_create_typed_ordered_actions(self) -> None:
        result = plan_installation(
            report(
                {
                    "tool.node": Status.FAIL,
                    "tool.pnpm": Status.FAIL,
                    "tool.uv": Status.FAIL,
                    "tool.python": Status.FAIL,
                    "dependencies.frontend": Status.SKIPPED,
                    "dependencies.api": Status.SKIPPED,
                }
            ),
            ROOT,
            ready_options(),
        )
        by_id = {a.action_id: a for a in result.plan.actions}
        self.assertEqual(by_id["node.install"].action_type, ActionType.INSTALL)
        for install_id in ("node.install", "uv.install", "api_python.install"):
            self.assertEqual(
                by_id[install_id].confirmation_type, ConfirmationType.INDIVIDUAL
            )
        self.assertIn("node.install", by_id["pnpm.install"].depends_on)
        self.assertIn("pnpm.install", by_id["frontend.sync"].depends_on)
        self.assertIn("uv.install", by_id["api.sync"].depends_on)
        self.assertIn("api_python.install", by_id["api.sync"].depends_on)
        self.assertNotIn("homebrew.install", by_id)

    def test_runtime_replacement_invalidates_dependency_probe_evidence(self) -> None:
        result = plan_installation(
            report(
                {
                    "tool.node": Status.FAIL,
                    "tool.python": Status.FAIL,
                    "dependencies.frontend": Status.PASS,
                    "dependencies.api": Status.PASS,
                }
            ),
            ROOT,
            ready_options(),
        )
        action_ids = {action.action_id for action in result.plan.actions}
        self.assertIn("frontend.sync", action_ids)
        self.assertIn("api.sync", action_ids)
        self.assertNotIn("frontend.reuse", action_ids)
        self.assertNotIn("api.reuse", action_ids)

    def test_uv_replacement_forces_api_dependency_sync(self):
        result = plan_installation(
            report({"tool.uv": Status.FAIL}), ROOT, ready_options()
        )
        by_id = {item.action_id: item for item in result.plan.actions}
        self.assertIn("uv.install", by_id)
        self.assertIn("api.sync", by_id)
        self.assertIn("uv.install", by_id["api.sync"].depends_on)

    def test_frontend_sync_invalidates_existing_widget_bundle(self):
        result = plan_installation(
            report({"tool.node": Status.FAIL}),
            ROOT,
            ready_options(widget_bundle_present=True),
        )
        by_id = {item.action_id: item for item in result.plan.actions}
        self.assertEqual(by_id["frontend.sync"].action_type, ActionType.SYNC)
        self.assertEqual(by_id["widget.build"].action_type, ActionType.BUILD)
        self.assertIn("frontend.sync", by_id["widget.build"].depends_on)

    def test_ready_widget_uses_canonical_verify_action_pair(self):
        planning = plan_installation(
            report(), ROOT, ready_options(widget_bundle_present=True)
        )
        self.assertTrue(planning.is_executable)
        widget = next(
            action
            for action in planning.plan.actions
            if "widget.bundle" in action.verification_ids
        )
        self.assertEqual(
            (widget.action_id, widget.action_type), ("widget.verify", ActionType.VERIFY)
        )
        from setup_cli.installation.macos import MacOSInstallerAdapter

        self.assertTrue(MacOSInstallerAdapter().supports_action(widget))

    def test_custom_mode_only_plans_explicit_tool_selections(self) -> None:
        result = plan_installation(
            report({"tool.node": Status.FAIL, "tool.pnpm": Status.FAIL}),
            ROOT,
            ready_options(
                mode=SetupMode.CUSTOM, selected_installations=frozenset({"node"})
            ),
        )
        actions = {a.action_id: a for a in result.plan.actions}
        self.assertIn("node.install", actions)
        self.assertNotIn("pnpm.install", actions)
        self.assertTrue(
            any(
                i.code == "choice_required" and i.check_id == "tool.pnpm"
                for i in result.issues
            )
        )

    def test_homebrew_is_optional_and_requires_explicit_individual_confirmation(
        self,
    ) -> None:
        without_choice = plan_installation(
            report({"tool.homebrew": Status.FAIL}), ROOT, ready_options()
        )
        self.assertNotIn(
            "homebrew.install", {a.action_id for a in without_choice.plan.actions}
        )
        with_choice = plan_installation(
            report({"tool.homebrew": Status.FAIL}),
            ROOT,
            ready_options(install_homebrew=True),
        )
        action = next(
            a for a in with_choice.plan.actions if a.action_id == "homebrew.install"
        )
        self.assertTrue(
            any(
                issue.code == "homebrew_install_route_unselected"
                for issue in with_choice.issues
            )
        )
        self.assertTrue(action.requires_privilege)
        self.assertEqual(action.confirmation_type, ConfirmationType.INDIVIDUAL)

    def test_missing_duplicate_and_error_checks_fail_closed(self) -> None:
        source = report()
        missing = DoctorReport(source.platform, source.checks[:-1])
        result = plan_installation(missing, ROOT, ready_options())
        self.assertEqual(result.plan.actions, ())
        self.assertTrue(any(issue.code == "missing_check" for issue in result.issues))
        duplicate = DoctorReport(source.platform, [*source.checks, source.checks[0]])
        self.assertEqual(
            plan_installation(duplicate, ROOT, ready_options()).plan.actions, ()
        )
        errored = plan_installation(
            report({"tool.node": Status.ERROR}), ROOT, ready_options()
        )
        self.assertEqual(errored.plan.actions, ())
        self.assertTrue(
            any(issue.code == "diagnostic_error" for issue in errored.issues)
        )

    def test_unsupported_platform_has_no_executable_actions(self) -> None:
        source = report()
        source.platform["architecture"] = "x86_64"
        result = plan_installation(source, ROOT, ready_options())
        self.assertFalse(result.plan.platform_supported)
        self.assertEqual(result.plan.actions, ())

    def test_ollama_skipped_models_get_recheck_guarded_downloads(self) -> None:
        result = plan_installation(
            report(
                {
                    "ollama.service": Status.WARNING,
                    "ollama.chat_model": Status.SKIPPED,
                    "ollama.embedding_model": Status.SKIPPED,
                }
            ),
            ROOT,
            ready_options(),
        )
        actions = {a.action_id: a for a in result.plan.actions}
        self.assertIn("model.chat.verify", actions)
        self.assertIn("model.embedding.verify", actions)
        self.assertEqual(
            actions["model.chat.download"].condition, ActionCondition.IF_CHECKS_FAIL
        )
        self.assertEqual(
            actions["model.embedding.download"].condition,
            ActionCondition.IF_CHECKS_FAIL,
        )
        self.assertIn("model.chat.verify", actions["model.chat.download"].depends_on)
        self.assertIn(
            "model.embedding.verify", actions["model.embedding.download"].depends_on
        )

    def test_confirmed_missing_model_is_conditional_download(self) -> None:
        result = plan_installation(
            report({"ollama.chat_model": Status.FAIL}), ROOT, ready_options()
        )
        action = next(
            a for a in result.plan.actions if a.action_id == "model.chat.download"
        )
        self.assertEqual(action.condition, ActionCondition.IF_CHECKS_FAIL)
        self.assertEqual(action.condition_check_ids, ("ollama.chat_model",))
        self.assertEqual(action.confirmation_type, ConfirmationType.INDIVIDUAL)
        self.assertEqual(action.model_name, "registry.example/team/chat:v2")

    def test_absolute_local_paths_cannot_be_attached_as_model_names(self) -> None:
        from setup_cli.installation.models import InstallAction

        with self.assertRaises(ValueError):
            InstallAction(
                "unsafe.model",
                ActionType.DOWNLOAD,
                description_key="planner.action.download",
                model_name="/opt/local/private/model",
            )
        with self.assertRaises(ValueError):
            InstallAction(
                "unsafe.windows.model",
                ActionType.DOWNLOAD,
                description_key="planner.action.download",
                model_name="C:\\Users\\person\\model",
            )

    def test_custom_model_change_is_explicit_and_individually_confirmed(self) -> None:
        unconfirmed = plan_installation(
            report(),
            ROOT,
            ready_options(selected_chat_model="custom/chat:v3"),
        )
        self.assertTrue(
            any(
                issue.code == "model_selection_confirmation_required"
                for issue in unconfirmed.issues
            )
        )
        confirmed = plan_installation(
            report(),
            ROOT,
            ready_options(
                selected_chat_model="custom/chat:v3", configure_model_selection=True
            ),
        )
        actions = {action.action_id: action for action in confirmed.plan.actions}
        self.assertEqual(
            actions["config.models.backup"].confirmation_type,
            ConfirmationType.INDIVIDUAL,
        )
        self.assertEqual(
            actions["config.models.configure"].confirmation_type,
            ConfirmationType.INDIVIDUAL,
        )
        self.assertEqual(actions["model.chat.verify"].model_name, "custom/chat:v3")
        self.assertEqual(
            actions["model.chat.download"].condition, ActionCondition.IF_CHECKS_FAIL
        )

    def test_temporary_service_cleanup_runs_after_completion_even_on_failure(
        self,
    ) -> None:
        result = plan_installation(
            report({"ollama.service": Status.WARNING}),
            ROOT,
            ready_options(prepare_temporary_ollama=True),
        )
        by_id = {a.action_id: a for a in result.plan.actions}
        cleanup = by_id["ollama.service.stop_temp"]
        self.assertEqual(cleanup.condition, ActionCondition.IF_ACTION_STARTED)
        self.assertEqual(cleanup.condition_action_id, "ollama.service.start_temp")
        self.assertEqual(cleanup.dependency_policy, DependencyPolicy.REQUIRE_COMPLETION)
        self.assertIn("installation.verify", by_id)

    def test_configuration_defaults_only_apply_when_explicitly_missing(self) -> None:
        missing = PlannerOptions(
            configuration=ConfigurationFacts(state=ConfigurationState.MISSING),
            configure_missing_settings=False,
            widget_bundle_present=False,
            bootstrap_ready=True,
        )
        result = plan_installation(
            report(
                {
                    "config.provider": Status.WARNING,
                    "config.required": Status.FAIL,
                }
            ),
            ROOT,
            missing,
        )
        self.assertNotIn("config.backup", {a.action_id for a in result.plan.actions})
        self.assertIn("config.configure", {a.action_id for a in result.plan.actions})
        custom_declined = plan_installation(
            report(
                {
                    "config.provider": Status.WARNING,
                    "config.required": Status.FAIL,
                }
            ),
            ROOT,
            PlannerOptions(
                mode=SetupMode.CUSTOM,
                configuration=ConfigurationFacts(state=ConfigurationState.MISSING),
                bootstrap_ready=True,
            ),
        )
        custom_ids = {a.action_id for a in custom_declined.plan.actions}
        self.assertNotIn("config.configure", custom_ids)
        self.assertIn("config.verify", custom_ids)
        self.assertIn(
            "configuration_choice_required",
            {issue.code for issue in custom_declined.blocking_issues},
        )
        unknown = plan_installation(
            report(),
            ROOT,
            ready_options(
                configuration=ConfigurationFacts(state=ConfigurationState.UNKNOWN),
                configure_missing_settings=True,
            ),
        )
        self.assertNotIn("config.backup", {a.action_id for a in unknown.plan.actions})
        self.assertNotIn(
            "config.configure", {a.action_id for a in unknown.plan.actions}
        )
        self.assertTrue(
            any(
                issue.code == "configuration_unknown"
                for issue in unknown.blocking_issues
            )
        )
        other = ready_options(
            configuration=ConfigurationFacts(state=ConfigurationState.VALID_OTHER)
        )
        self.assertEqual(plan_installation(report(), ROOT, other).plan.actions, ())

    def test_api_fallback_defaults_do_not_conflict_with_confirmed_missing_profile(self):
        checks = [
            replace(
                check,
                configuration_sources=("api_defaults",)
                if check.check_id == "config.required"
                else check.configuration_sources,
            )
            for check in report().checks
        ]
        source = DoctorReport(report().platform, checks)
        options = ready_options(
            configuration=ConfigurationFacts(
                state=ConfigurationState.MISSING,
                configuration_sources=("missing",),
                config_file_exists=False,
            )
        )
        result = plan_installation(source, ROOT, options)
        self.assertNotIn(
            "configuration_inconsistent", {issue.code for issue in result.issues}
        )
        self.assertIn(
            "config.configure", {action.action_id for action in result.plan.actions}
        )

        for source_name in ("unknown", "dotenv", "process_environment"):
            with self.subTest(source=source_name):
                unconfirmed = replace(
                    options,
                    configuration=replace(
                        options.configuration,
                        configuration_sources=(source_name,),
                    ),
                )
                blocked = plan_installation(source, ROOT, unconfirmed)
                self.assertIn(
                    "configuration_inconsistent",
                    {issue.code for issue in blocked.blocking_issues},
                )

    def test_valid_custom_embedding_dimension_is_preserved(self) -> None:
        result = plan_installation(
            report(),
            ROOT,
            ready_options(
                configuration=ConfigurationFacts(
                    state=ConfigurationState.VALID_OLLAMA,
                    chat_model="mine",
                    embedding_model="mine-embed",
                    jwt_secret_validated=True,
                    embedding_dimension=1024,
                )
            ),
        )
        self.assertFalse(
            any(
                i.code == "embedding_change_confirmation_required"
                for i in result.issues
            )
        )
        self.assertNotIn(
            "embedding.dimension.configure", {a.action_id for a in result.plan.actions}
        )

    def test_graph_rejects_cycles(self) -> None:
        from setup_cli.installation.models import InstallAction

        a = InstallAction(
            "a", ActionType.VERIFY, depends_on=("b",), description_key="a"
        )
        b = InstallAction(
            "b", ActionType.VERIFY, depends_on=("a",), description_key="b"
        )
        with self.assertRaisesRegex(ValueError, "cyclic"):
            _topological([a, b])

    def test_planner_has_no_process_or_filesystem_side_effects(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "apps" / "api").mkdir(parents=True)
            (root / "package.json").write_text(
                json.dumps(
                    {
                        "engines": {"node": ">=20"},
                        "packageManager": "pnpm@10.33.0",
                    }
                ),
                encoding="utf-8",
            )
            (root / ".nvmrc").write_text("20\n", encoding="utf-8")
            (root / "apps" / "api" / "pyproject.toml").write_text(
                '[project]\nrequires-python = ">=3.13"\n', encoding="utf-8"
            )
            (root / ".env").write_text(
                "synthetic-test-only=untouched\n", encoding="utf-8"
            )
            before = {
                path.relative_to(root): path.read_bytes()
                for path in root.rglob("*")
                if path.is_file()
            }
            cwd = Path.cwd()
            env = dict(os.environ)
            original_read_text = Path.read_text

            def guarded_read_text(path, *args, **kwargs):
                if path.name == ".env":
                    raise AssertionError("Planner must not read .env")
                return original_read_text(path, *args, **kwargs)

            with (
                patch(
                    "subprocess.Popen", side_effect=AssertionError("must not execute")
                ),
                patch(
                    "pathlib.Path.read_text",
                    autospec=True,
                    side_effect=guarded_read_text,
                ),
                patch(
                    "pathlib.Path.write_text",
                    side_effect=AssertionError("must not write"),
                ),
                patch(
                    "pathlib.Path.write_bytes",
                    side_effect=AssertionError("must not write"),
                ),
            ):
                plan_installation(report(), root, ready_options())
            after = {
                path.relative_to(root): path.read_bytes()
                for path in root.rglob("*")
                if path.is_file()
            }
            self.assertEqual(before, after)
            self.assertEqual(Path.cwd(), cwd)
            self.assertEqual(dict(os.environ), env)

    def test_ollama_actions_share_configured_endpoint_and_config_gate(self):
        endpoint = "http://127.0.0.1:11435"
        result = plan_installation(
            report(
                {
                    "ollama.service": Status.WARNING,
                    "config.provider": Status.WARNING,
                    "config.required": Status.FAIL,
                }
            ),
            ROOT,
            PlannerOptions(
                configuration=ConfigurationFacts(
                    state=ConfigurationState.MISSING,
                    ollama_base_url=endpoint,
                ),
                configure_missing_settings=True,
                prepare_temporary_ollama=True,
                widget_bundle_present=False,
                bootstrap_ready=True,
            ),
        )
        by_id = {item.action_id: item for item in result.plan.actions}
        self.assertEqual(
            by_id["config.configure"].description_params["ollama_base_url"], endpoint
        )
        self.assertIn(
            "config.configure.verify", by_id["ollama.service.start_temp"].depends_on
        )
        self.assertEqual(by_id["ollama.service.verify"].service_endpoint, endpoint)
        for action in result.plan.actions:
            if action.action_id.startswith(("model.", "embedding.dimension")):
                self.assertEqual(action.service_endpoint, endpoint)
        self.assertIn(
            "ollama.service.verify", by_id["model.embedding.final_verify"].depends_on
        )

    def test_valid_ollama_configuration_without_endpoint_is_blocked(self):
        result = plan_installation(
            report(),
            ROOT,
            ready_options(
                configuration=ConfigurationFacts(
                    state=ConfigurationState.VALID_OLLAMA,
                    chat_model="chat:v1",
                    embedding_model="embed:v1",
                    jwt_secret_validated=True,
                    embedding_dimension=1024,
                )
            ),
        )
        self.assertFalse(result.is_executable)
        self.assertIn(
            "ollama_endpoint_unknown", {issue.code for issue in result.blocking_issues}
        )

    def test_invalid_ollama_url_does_not_trigger_service_install_or_download(
        self,
    ) -> None:
        result = plan_installation(
            report({"ollama.service": Status.FAIL}),
            ROOT,
            ready_options(prepare_temporary_ollama=True),
        )
        self.assertEqual(result.plan.actions, ())
        self.assertTrue(any(i.code == "ollama_url_invalid" for i in result.issues))

    def test_planning_result_blocks_execution_but_keeps_preview_plan(self) -> None:
        blocked = plan_installation(
            report({"tool.node": Status.FAIL}),
            ROOT,
            ready_options(bootstrap_ready=False),
        )
        self.assertTrue(blocked.plan.actions)
        self.assertTrue(blocked.blocking_issues)
        self.assertFalse(blocked.is_executable)
        unsupported_report = report()
        unsupported_report.platform["architecture"] = "x86_64"
        unsupported = plan_installation(unsupported_report, ROOT, ready_options())
        self.assertFalse(unsupported.is_executable)

    def test_platform_and_bootstrap_are_direct_gates_for_mutations(self) -> None:
        result = plan_installation(
            report({"tool.node": Status.FAIL, "tool.uv": Status.FAIL}),
            ROOT,
            ready_options(),
        )
        by_id = {item.action_id: item for item in result.plan.actions}
        for key in ("node.install", "uv.install"):
            self.assertIn("platform.verify", by_id[key].depends_on)
            self.assertIn("bootstrap.verify", by_id[key].depends_on)

    def test_custom_node_omission_does_not_plan_pnpm_install_or_frontend_sync(
        self,
    ) -> None:
        result = plan_installation(
            report(
                {
                    "tool.node": Status.FAIL,
                    "tool.pnpm": Status.FAIL,
                    "dependencies.frontend": Status.FAIL,
                }
            ),
            ROOT,
            ready_options(
                mode=SetupMode.CUSTOM, selected_installations=frozenset({"pnpm"})
            ),
        )
        ids = {item.action_id for item in result.plan.actions}
        self.assertNotIn("pnpm.install", ids)
        self.assertNotIn("frontend.sync", ids)
        self.assertFalse(result.is_executable)

    def test_homebrew_install_is_not_a_dependency_of_other_reused_tools(self) -> None:
        result = plan_installation(
            report({"tool.homebrew": Status.FAIL}),
            ROOT,
            ready_options(install_homebrew=True),
        )
        by_id = {item.action_id: item for item in result.plan.actions}
        self.assertNotIn("homebrew.install", by_id["node.reuse"].depends_on)

    def test_temporary_cleanup_is_after_model_and_dimension_verification(self) -> None:
        result = plan_installation(
            report({"ollama.service": Status.WARNING}),
            ROOT,
            ready_options(prepare_temporary_ollama=True),
        )
        by_id = {item.action_id: item for item in result.plan.actions}
        cleanup = by_id["ollama.service.stop_temp"]
        self.assertIn("embedding.dimension.verify", cleanup.depends_on)
        positions = {
            item.action_id: index for index, item in enumerate(result.plan.actions)
        }
        for key in (
            "model.chat.final_verify",
            "model.embedding.final_verify",
            "embedding.dimension.verify",
        ):
            self.assertLess(positions[key], positions[cleanup.action_id])
        self.assertIn(
            "ollama.service.verify", by_id["embedding.dimension.verify"].depends_on
        )
        self.assertIn(
            "model.embedding.final_verify",
            by_id["embedding.dimension.verify"].depends_on,
        )

    def test_same_embedding_dimension_still_has_service_dependent_verification(self):
        for status, expects_cleanup in (
            (Status.PASS, False),
            (Status.WARNING, True),
        ):
            with self.subTest(status=status):
                result = plan_installation(
                    report({"ollama.service": status}),
                    ROOT,
                    ready_options(
                        prepare_temporary_ollama=expects_cleanup,
                        selected_embedding_dimension=768,
                        embedding_change_confirmed=True,
                    ),
                )
                by_id = {item.action_id: item for item in result.plan.actions}
                self.assertIn("embedding.dimension.verify", by_id)
                self.assertNotIn("embedding.dimension.configure", by_id)
                self.assertIn(
                    "ollama.service.verify",
                    by_id["embedding.dimension.verify"].depends_on,
                )
                self.assertIn(
                    "model.embedding.final_verify",
                    by_id["embedding.dimension.verify"].depends_on,
                )
                self.assertEqual("ollama.service.stop_temp" in by_id, expects_cleanup)

    def test_changed_dimension_keeps_separate_required_verification(self):
        result = plan_installation(
            report(),
            ROOT,
            ready_options(
                selected_embedding_dimension=1024,
                embedding_change_confirmed=True,
            ),
        )
        by_id = {item.action_id: item for item in result.plan.actions}
        configure = by_id["config.models.configure"]
        verify = by_id["embedding.dimension.verify"]
        self.assertIn("config.models.backup", configure.depends_on)
        self.assertTrue(verify.required)
        self.assertIn("config.models.verify", verify.depends_on)
        self.assertIn(configure.action_id, by_id["config.models.verify"].depends_on)
        self.assertIn("ollama.service.verify", verify.depends_on)
        self.assertIn("model.embedding.final_verify", verify.depends_on)

    def test_embedding_model_change_with_same_dimension_is_called_out(self) -> None:
        result = plan_installation(
            report(),
            ROOT,
            ready_options(
                selected_embedding_model="another-embed:v1",
                selected_embedding_dimension=768,
                configure_model_selection=True,
                configuration=ConfigurationFacts(
                    state=ConfigurationState.VALID_OLLAMA,
                    chat_model="registry.example/team/chat:v2",
                    embedding_model="nomic-embed-text:latest",
                    jwt_secret_validated=True,
                    embedding_dimension=768,
                ),
            ),
        )
        self.assertTrue(
            any(
                issue.code == "embedding_model_index_compatibility_unknown"
                for issue in result.issues
            )
        )
        self.assertTrue(
            any(
                action.action_id == "config.models.configure"
                and action.confirmation_type == ConfirmationType.INDIVIDUAL
                for action in result.plan.actions
            )
        )
        model_change = next(
            action
            for action in result.plan.actions
            if action.action_id == "config.models.configure"
        )
        self.assertEqual(model_change.description_params["embedding_dimension"], "768")

    def test_embedding_model_change_requires_explicit_dimension_selection(self) -> None:
        result = plan_installation(
            report(),
            ROOT,
            ready_options(
                selected_embedding_model="another-embed:v1",
                configure_model_selection=True,
            ),
        )
        self.assertFalse(result.is_executable)
        self.assertIn(
            "embedding_dimension_choice_required",
            {issue.code for issue in result.blocking_issues},
        )

    def test_missing_custom_embedding_dimension_blocks_configuration(self) -> None:
        result = plan_installation(
            report(
                {
                    "config.env": Status.WARNING,
                    "config.required": Status.FAIL,
                    "config.provider": Status.WARNING,
                }
            ),
            ROOT,
            ready_options(
                configuration=ConfigurationFacts(
                    state=ConfigurationState.MISSING,
                    config_file_exists=False,
                    jwt_secret_present=False,
                    jwt_secret_empty=True,
                ),
                selected_embedding_model="custom-embed:v1",
            ),
        )
        self.assertFalse(result.is_executable)
        self.assertIn(
            "embedding_dimension_choice_required",
            {issue.code for issue in result.blocking_issues},
        )
        self.assertNotIn(
            "config.configure", {action.action_id for action in result.plan.actions}
        )

    def test_explicit_custom_embedding_dimension_is_used_as_configuration_target(
        self,
    ) -> None:
        result = plan_installation(
            report(
                {
                    "config.env": Status.WARNING,
                    "config.required": Status.FAIL,
                    "config.provider": Status.WARNING,
                }
            ),
            ROOT,
            ready_options(
                configuration=ConfigurationFacts(
                    state=ConfigurationState.INCOMPLETE,
                    config_file_exists=True,
                    chat_model="llama3",
                    chat_provider="ollama",
                    embedding_model="custom-embed:v1",
                    embedding_provider="ollama",
                    jwt_secret_present=False,
                    jwt_secret_empty=True,
                ),
                selected_embedding_model="custom-embed:v1",
                selected_embedding_dimension=1024,
            ),
        )
        self.assertTrue(result.is_executable)
        action = next(
            action
            for action in result.plan.actions
            if action.action_id == "config.configure"
        )
        self.assertEqual(
            action.description_params["embedding_model"], "custom-embed:v1"
        )
        self.assertEqual(action.description_params["embedding_dimension"], "1024")

    def test_default_nomic_embedding_dimension_remains_768(self) -> None:
        result = plan_installation(
            report(
                {
                    "config.env": Status.WARNING,
                    "config.required": Status.FAIL,
                    "config.provider": Status.WARNING,
                }
            ),
            ROOT,
            ready_options(
                configuration=ConfigurationFacts(
                    state=ConfigurationState.MISSING,
                    config_file_exists=False,
                    jwt_secret_present=False,
                    jwt_secret_empty=True,
                )
            ),
        )
        self.assertTrue(result.is_executable)
        action = next(
            action
            for action in result.plan.actions
            if action.action_id == "config.configure"
        )
        self.assertEqual(
            action.description_params["embedding_model"], "nomic-embed-text"
        )
        self.assertEqual(action.description_params["embedding_dimension"], "768")

    def test_incomplete_embedding_model_change_warns_even_with_same_dimension(
        self,
    ) -> None:
        result = plan_installation(
            report(
                {
                    "config.env": Status.WARNING,
                    "config.required": Status.FAIL,
                    "config.provider": Status.WARNING,
                }
            ),
            ROOT,
            ready_options(
                configuration=ConfigurationFacts(
                    state=ConfigurationState.INCOMPLETE,
                    config_file_exists=True,
                    chat_model="llama3",
                    chat_provider="ollama",
                    embedding_model="old-embed:v1",
                    embedding_provider="ollama",
                    embedding_dimension=1024,
                    jwt_secret_present=False,
                    jwt_secret_empty=True,
                ),
                selected_embedding_model="new-embed:v1",
                selected_embedding_dimension=1024,
                configure_model_selection=True,
            ),
        )
        self.assertTrue(result.is_executable)
        self.assertTrue(
            any(
                issue.code == "embedding_model_index_compatibility_unknown"
                and not issue.blocking
                for issue in result.issues
            )
        )
        action = next(
            action
            for action in result.plan.actions
            if action.action_id == "config.configure"
        )
        self.assertEqual(action.description_params["embedding_model"], "new-embed:v1")
        self.assertEqual(action.description_params["embedding_dimension"], "1024")

    def test_model_probe_download_and_final_verification_result_contract(self) -> None:
        result = plan_installation(
            report({"ollama.chat_model": Status.FAIL}), ROOT, ready_options()
        )
        by_id = {item.action_id: item for item in result.plan.actions}
        self.assertEqual(
            by_id["model.chat.download"].dependency_policy,
            DependencyPolicy.REQUIRE_SUCCESS,
        )
        self.assertIn("config.reuse", by_id["model.chat.download"].depends_on)
        self.assertIn("ollama.service.verify", by_id["model.chat.download"].depends_on)

        endpoint = "http://localhost:11434"
        config = InstallAction("config", ActionType.REUSE, description_key="config")
        service = InstallAction(
            "service",
            ActionType.VERIFY,
            ("ollama.service",),
            depends_on=("config",),
            description_key="service",
            service_endpoint=endpoint,
        )
        probe = InstallAction(
            "probe",
            ActionType.VERIFY,
            ("ollama.chat_model",),
            depends_on=("service", "config"),
            required=False,
            description_key="probe",
            model_name="llama3",
            service_endpoint=endpoint,
        )
        download = InstallAction(
            "download",
            ActionType.DOWNLOAD,
            ("ollama.chat_model",),
            depends_on=("service", "config", "probe"),
            description_key="download",
            condition=ActionCondition.IF_CHECKS_FAIL,
            condition_check_ids=("ollama.chat_model",),
            condition_source_action_ids=("probe",),
            model_name="llama3",
            service_endpoint=endpoint,
        )
        final = InstallAction(
            "final",
            ActionType.VERIFY,
            ("ollama.chat_model",),
            depends_on=("service", "config", "download"),
            description_key="final",
            model_name="llama3",
            service_endpoint=endpoint,
        )
        plan = InstallationPlan(
            SetupMode.QUICK,
            "darwin-arm64",
            True,
            (config, service, probe, download, final),
        )
        evidence = ActionResult(
            "probe",
            ActionStatus.SUCCESS,
            "probe.complete",
            condition_evidence=(
                ConditionEvidence(
                    "ollama.chat_model", ConditionOutcome.MISSING, "llama3", endpoint
                ),
            ),
        )
        ready = InstallationResult(
            InstallationStatus.SUCCESS,
            plan,
            (
                ActionResult("config", ActionStatus.SUCCESS, "config.valid"),
                ActionResult(
                    "service",
                    ActionStatus.SUCCESS,
                    "service.ready",
                    satisfied_check_ids=("ollama.service",),
                    condition_evidence=(
                        ConditionEvidence(
                            "ollama.service",
                            ConditionOutcome.PRESENT,
                            service_endpoint=endpoint,
                        ),
                    ),
                ),
                evidence,
                ActionResult(
                    "download",
                    ActionStatus.SUCCESS,
                    "download.done",
                    condition_was_met=True,
                ),
                ActionResult(
                    "final",
                    ActionStatus.SUCCESS,
                    "final.done",
                    satisfied_check_ids=("ollama.chat_model",),
                    condition_evidence=(
                        ConditionEvidence(
                            "ollama.chat_model",
                            ConditionOutcome.PRESENT,
                            "llama3",
                            endpoint,
                        ),
                    ),
                ),
            ),
            True,
        )
        self.assertTrue(ready.installation_ready)

    def test_model_present_allows_download_skip_with_fresh_matching_evidence(
        self,
    ) -> None:
        endpoint = "http://localhost:11434"
        service = InstallAction(
            "service",
            ActionType.VERIFY,
            ("ollama.service",),
            description_key="service",
            service_endpoint=endpoint,
        )
        probe = InstallAction(
            "probe",
            ActionType.VERIFY,
            ("ollama.chat_model",),
            depends_on=("service",),
            required=False,
            description_key="probe",
            model_name="llama3",
            service_endpoint=endpoint,
        )
        download = InstallAction(
            "download",
            ActionType.DOWNLOAD,
            ("ollama.chat_model",),
            depends_on=("service", "probe"),
            description_key="download",
            condition=ActionCondition.IF_CHECKS_FAIL,
            condition_check_ids=("ollama.chat_model",),
            condition_source_action_ids=("probe",),
            model_name="llama3",
            service_endpoint=endpoint,
        )
        final = InstallAction(
            "final",
            ActionType.VERIFY,
            ("ollama.chat_model",),
            depends_on=("service", "download"),
            description_key="final",
            model_name="llama3",
            service_endpoint=endpoint,
        )
        plan = InstallationPlan(
            SetupMode.QUICK, "darwin-arm64", True, (service, probe, download, final)
        )
        result = InstallationResult(
            InstallationStatus.SUCCESS,
            plan,
            (
                ActionResult(
                    "service",
                    ActionStatus.SUCCESS,
                    "service.ready",
                    satisfied_check_ids=("ollama.service",),
                    condition_evidence=(
                        ConditionEvidence(
                            "ollama.service",
                            ConditionOutcome.PRESENT,
                            service_endpoint=endpoint,
                        ),
                    ),
                ),
                ActionResult(
                    "probe",
                    ActionStatus.SUCCESS,
                    "probe.complete",
                    condition_evidence=(
                        ConditionEvidence(
                            "ollama.chat_model",
                            ConditionOutcome.PRESENT,
                            "llama3",
                            endpoint,
                        ),
                    ),
                ),
                ActionResult(
                    "download",
                    ActionStatus.SKIPPED,
                    "download.not_needed",
                    condition_was_met=False,
                ),
                ActionResult(
                    "final",
                    ActionStatus.SUCCESS,
                    "final.done",
                    satisfied_check_ids=("ollama.chat_model",),
                    condition_evidence=(
                        ConditionEvidence(
                            "ollama.chat_model",
                            ConditionOutcome.PRESENT,
                            "llama3",
                            endpoint,
                        ),
                    ),
                ),
            ),
            True,
        )
        self.assertTrue(result.installation_ready)

    def test_download_is_rejected_without_fresh_missing_model_evidence(self) -> None:
        service = InstallAction("service", ActionType.REUSE, description_key="reuse")
        probe = InstallAction(
            "probe",
            ActionType.VERIFY,
            ("ollama.chat_model",),
            depends_on=("service",),
            required=False,
            description_key="probe",
            model_name="llama3",
        )
        download = InstallAction(
            "download",
            ActionType.DOWNLOAD,
            ("ollama.chat_model",),
            depends_on=("service", "probe"),
            description_key="download",
            condition=ActionCondition.IF_CHECKS_FAIL,
            condition_check_ids=("ollama.chat_model",),
            condition_source_action_ids=("probe",),
            model_name="llama3",
        )
        plan = InstallationPlan(
            SetupMode.QUICK, "darwin-arm64", True, (service, probe, download)
        )
        with self.assertRaisesRegex(ValueError, "known probe outcomes"):
            InstallationResult(
                InstallationStatus.INCOMPLETE,
                plan,
                (
                    ActionResult("service", ActionStatus.SUCCESS, "reuse"),
                    ActionResult(
                        "probe",
                        ActionStatus.SUCCESS,
                        "probe.complete",
                        condition_evidence=(
                            ConditionEvidence(
                                "ollama.chat_model", ConditionOutcome.ERROR, "llama3"
                            ),
                        ),
                    ),
                    ActionResult(
                        "download",
                        ActionStatus.SUCCESS,
                        "download.done",
                        condition_was_met=True,
                    ),
                ),
                False,
            )

    def test_model_download_result_cannot_succeed_without_service_and_configuration(
        self,
    ):
        config = InstallAction("config", ActionType.REUSE, description_key="config")
        service = InstallAction(
            "service",
            ActionType.REUSE,
            depends_on=("config",),
            description_key="service",
        )
        probe = InstallAction(
            "probe",
            ActionType.VERIFY,
            ("ollama.chat_model",),
            depends_on=("config", "service"),
            required=False,
            description_key="probe",
            model_name="llama3",
        )
        download = InstallAction(
            "download",
            ActionType.DOWNLOAD,
            ("ollama.chat_model",),
            depends_on=("config", "service", "probe"),
            description_key="download",
            condition=ActionCondition.IF_CHECKS_FAIL,
            condition_check_ids=("ollama.chat_model",),
            condition_source_action_ids=("probe",),
            model_name="llama3",
        )
        plan = InstallationPlan(
            SetupMode.QUICK, "darwin-arm64", True, (config, service, probe, download)
        )
        with self.assertRaisesRegex(ValueError, "unsatisfied dependency"):
            InstallationResult(
                InstallationStatus.FAILED,
                plan,
                (
                    ActionResult("config", ActionStatus.FAILED, "config.failed"),
                    ActionResult("service", ActionStatus.BLOCKED, "service.blocked"),
                    ActionResult(
                        "probe",
                        ActionStatus.SUCCESS,
                        "probe.done",
                        condition_evidence=(
                            ConditionEvidence(
                                "ollama.chat_model", ConditionOutcome.MISSING, "llama3"
                            ),
                        ),
                    ),
                    ActionResult(
                        "download",
                        ActionStatus.SUCCESS,
                        "download.done",
                        condition_was_met=True,
                    ),
                ),
                False,
            )

    def test_repository_requirement_declarations_are_validated(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "apps/api").mkdir(parents=True)
            (root / "package.json").write_text(
                json.dumps({"packageManager": "pnpm@10.33.0", "engines": {"node": ""}})
            )
            (root / "apps/api/pyproject.toml").write_text(
                'requires-python = ">=3.13"\n'
            )
            (root / ".nvmrc").write_text("lts/*\n")
            result = plan_installation(report(), root, ready_options())
        self.assertFalse(result.is_executable)
        self.assertTrue(
            any(
                issue.code == "requirements_unavailable"
                for issue in result.blocking_issues
            )
        )

    def test_python_requirement_must_be_a_supported_nonempty_declaration(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "apps/api").mkdir(parents=True)
            (root / "package.json").write_text(
                json.dumps(
                    {"packageManager": "pnpm@10.33.0", "engines": {"node": ">=20"}}
                )
            )
            (root / "apps/api/pyproject.toml").write_text(
                '[project]\nrequires-python = ""\n'
            )
            result = plan_installation(report(), root, ready_options())
        self.assertTrue(
            any(
                issue.code == "requirements_unavailable"
                for issue in result.blocking_issues
            )
        )

    def test_nvmrc_preference_does_not_override_engine_compatible_node(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "apps/api").mkdir(parents=True)
            (root / "package.json").write_text(
                json.dumps(
                    {"packageManager": "pnpm@10.33.0", "engines": {"node": ">=20"}}
                )
            )
            (root / "apps/api/pyproject.toml").write_text(
                '[project]\nrequires-python = ">=3.13"\n'
            )
            (root / ".nvmrc").write_text("22\n")
            result = plan_installation(report(), root, ready_options())
        self.assertFalse(
            any(issue.check_id == "tool.node" for issue in result.blocking_issues)
        )
        node_reuse = next(
            action for action in result.plan.actions if action.action_id == "node.reuse"
        )
        self.assertEqual(node_reuse.description_params["required_version"], ">=20")

    def test_doctor_pass_conflicting_with_repository_version_is_blocked(self) -> None:
        source = report()
        source.checks = [
            replace(check, detected_version="18.19.0")
            if check.check_id == "tool.node"
            else check
            for check in source.checks
        ]
        result = plan_installation(source, ROOT, ready_options())
        self.assertTrue(
            any(
                issue.code == "version_evidence_conflict"
                for issue in result.blocking_issues
            )
        )
        self.assertEqual(result.plan.actions, ())

    def test_pnpm_prerelease_pass_cannot_satisfy_exact_repository_pin(self):
        source = report()
        source.checks = [
            replace(check, detected_version="10.33.0-rc.1")
            if check.check_id == "tool.pnpm"
            else check
            for check in source.checks
        ]
        result = plan_installation(source, ROOT, ready_options())
        self.assertTrue(
            any(
                issue.code == "version_evidence_conflict"
                and issue.check_id == "tool.pnpm"
                for issue in result.blocking_issues
            )
        )

    def test_configuration_facts_reject_non_boolean_jwt_and_unsafe_ollama_url(
        self,
    ) -> None:
        with self.assertRaises(TypeError):
            ConfigurationFacts(jwt_secret_validated="yes")
        with self.assertRaises(ValueError):
            ConfigurationFacts(ollama_base_url="http://user:secret@localhost:11434")
        with self.assertRaises(ValueError):
            ConfigurationFacts(chat_model="model name with spaces")
        self.assertEqual(
            ConfigurationFacts(
                ollama_base_url="https://localhost:11434"
            ).ollama_base_url,
            "https://localhost:11434",
        )


if __name__ == "__main__":
    unittest.main()
