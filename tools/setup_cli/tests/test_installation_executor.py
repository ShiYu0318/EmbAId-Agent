from __future__ import annotations

import os
import subprocess
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from setup_cli.core.models import CheckResult, DoctorReport, Status
from setup_cli.installation.context import ExecutionContext
from setup_cli.installation.executor import (
    ExecutionAuthorization,
    execute_installation,
    planning_fingerprint,
)
from setup_cli.installation.models import (
    ActionCondition,
    ActionResult,
    ActionStatus,
    ActionType,
    CancellationToken,
    ConditionEvidence,
    ConditionOutcome,
    ConfirmationType,
    ExecutionContextUpdate,
    InstallAction,
    InstallationStatus,
    ProgressEvent,
    WizardExitCode,
)
from setup_cli.installation.planner import (
    CHECK_IDS,
    ConfigurationFacts,
    ConfigurationState,
    PlannerOptions,
    plan_installation,
)

ROOT = Path(__file__).resolve().parents[3]
CHAT_MODEL = "qwen3.5:4b"
EMBED_MODEL = "nomic-embed-text"
ENDPOINT = "http://localhost:11434"


def doctor_report(**statuses: Status) -> DoctorReport:
    values = {
        "tool.node": "20.0.0",
        "tool.pnpm": "10.33.0",
        "tool.python": "3.13.0",
    }
    checks = [
        CheckResult(
            check_id,
            check_id,
            statuses.get(check_id, Status.PASS),
            "synthetic",
            required=check_id
            not in {"tool.homebrew", "service.api", "service.frontend"},
            detected_version=values.get(check_id),
            model_name=(
                CHAT_MODEL
                if check_id == "ollama.chat_model"
                else EMBED_MODEL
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


def options(**kwargs) -> PlannerOptions:
    defaults = {
        "configuration": ConfigurationFacts(
            state=ConfigurationState.VALID_OLLAMA,
            chat_model=CHAT_MODEL,
            embedding_model=EMBED_MODEL,
            jwt_secret_validated=True,
            embedding_dimension=768,
            ollama_base_url=ENDPOINT,
        ),
        "widget_bundle_present": True,
        "bootstrap_ready": True,
    }
    defaults.update(kwargs)
    return PlannerOptions(**defaults)


class FakeInstaller:
    name = "synthetic"

    def __init__(self, *, missing_models: set[str] | None = None, failures=()):
        self.missing_models = set(missing_models or ())
        self.failures = set(failures)
        self.calls: list[str] = []
        self.owned: list[object] = []
        self.events: list[ProgressEvent] = []
        self.final_prior_action_ids: tuple[str, ...] = ()

    def supports(self, platform_info):
        return platform_info["supported"] is True

    def supports_action(self, action):
        return True

    def execute(
        self,
        action,
        context,
        *,
        cancellation,
        prior_results=(),
        owned_resources,
        register_owned_resource,
        on_progress=None,
    ):
        self.calls.append(action.action_id)
        if action.action_id == "installation.verify":
            self.final_prior_action_ids = tuple(
                item.action_id for item in prior_results
            )
        if action.action_type == ActionType.START_TEMPORARY_SERVICE:
            handle = object()
            register_owned_resource(handle)
            self.owned.append(handle)
        if action.action_type == ActionType.STOP_TEMPORARY_SERVICE:
            self.assert_owned(owned_resources)
        if on_progress:
            on_progress(
                ProgressEvent(
                    action.action_id,
                    ActionStatus.RUNNING,
                    "adapter.untrusted",
                    message_params={"secret": "not forwarded"},
                )
            )
        if action.action_id in self.failures:
            if action.action_type == ActionType.DOWNLOAD:
                return ActionResult(
                    action.action_id, ActionStatus.FAILED, "raw.failure"
                )
            if action.action_type == ActionType.START_TEMPORARY_SERVICE:
                raise RuntimeError("synthetic-secret-value")
            return ActionResult(action.action_id, ActionStatus.FAILED, "raw.failure")
        if action.action_type == ActionType.VERIFY:
            if action.action_id == "installation.verify":
                prior_by_id = {item.action_id: item for item in prior_results}
                verified = (
                    set().union(
                        *(
                            set(item.satisfied_verification_ids)
                            for item in prior_results
                        )
                    )
                    if prior_results
                    else set()
                )
                required_prior = {"widget.bundle", "embedding.dimension"}
                if not required_prior <= verified:
                    return ActionResult(
                        action.action_id, ActionStatus.FAILED, "verify.missing"
                    )
                service_result = prior_by_id.get("ollama.service.verify")
                if (
                    service_result is None
                    or service_result.status != ActionStatus.SUCCESS
                    or not any(
                        evidence.check_id == "ollama.service"
                        and evidence.outcome == ConditionOutcome.PRESENT
                        and evidence.service_endpoint == ENDPOINT
                        for evidence in service_result.condition_evidence
                    )
                ):
                    return ActionResult(
                        action.action_id, ActionStatus.FAILED, "verify.service_missing"
                    )
                if not all(
                    (item := prior_by_id.get(f"model.{label}.final_verify")) is not None
                    and item.status == ActionStatus.SUCCESS
                    and any(
                        evidence.check_id == check_id
                        and evidence.outcome == ConditionOutcome.PRESENT
                        and evidence.model_name == model
                        and evidence.service_endpoint == ENDPOINT
                        for evidence in item.condition_evidence
                    )
                    for label, check_id, model in (
                        ("chat", "ollama.chat_model", CHAT_MODEL),
                        ("embedding", "ollama.embedding_model", EMBED_MODEL),
                    )
                ):
                    return ActionResult(
                        action.action_id, ActionStatus.FAILED, "verify.models_missing"
                    )
            evidence = ()
            satisfied = action.check_ids
            if action.service_endpoint is not None:
                outcome = (
                    ConditionOutcome.MISSING
                    if action.model_name in self.missing_models
                    and not action.action_id.endswith("final_verify")
                    and action.model_name is not None
                    else ConditionOutcome.PRESENT
                )
                evidence = tuple(
                    ConditionEvidence(
                        check_id, outcome, action.model_name, action.service_endpoint
                    )
                    for check_id in action.check_ids
                )
                satisfied = (
                    action.check_ids if outcome == ConditionOutcome.PRESENT else ()
                )
            return ActionResult(
                action.action_id,
                ActionStatus.SUCCESS,
                "fake.result",
                satisfied_check_ids=satisfied,
                satisfied_verification_ids=action.verification_ids,
                condition_evidence=evidence,
                bootstrap_ready=True
                if action.action_id == "bootstrap.verify"
                else None,
            )
        return ActionResult(
            action.action_id,
            ActionStatus.SUCCESS,
            "fake.result",
            satisfied_check_ids=action.check_ids,
            satisfied_verification_ids=action.verification_ids,
        )

    @staticmethod
    def assert_owned(resources):
        if not resources:
            raise AssertionError("cleanup must receive the owned resource")


def authorized(result, *, confirm=True, context=None) -> ExecutionAuthorization:
    context = context or ExecutionContext(ROOT)
    return ExecutionAuthorization(
        planning_fingerprint(result, context),
        confirm,
        frozenset(
            action.action_id
            for action in result.plan.actions
            if action.confirmation_type == ConfirmationType.INDIVIDUAL
        ),
    )


class InstallationExecutorTests(unittest.TestCase):
    def make_plan(self, report=None, **kwargs):
        return plan_installation(report or doctor_report(), ROOT, options(**kwargs))

    def run_plan(self, planned, adapter=None, auth=None, *, context=None, **kwargs):
        from unittest.mock import patch

        adapter = adapter or FakeInstaller()
        with (
            patch(
                "setup_cli.installation.executor.platform.system", return_value="Darwin"
            ),
            patch(
                "setup_cli.installation.executor.platform.machine", return_value="arm64"
            ),
        ):
            result = execute_installation(
                planned,
                context or ExecutionContext(ROOT),
                adapter,
                auth or authorized(planned, context=context or ExecutionContext(ROOT)),
                **kwargs,
            )
        return result, adapter

    def test_verified_tool_context_handoff_reaches_dependent_actions(self):
        planned = self.make_plan(
            doctor_report(**{"tool.node": Status.FAIL, "tool.pnpm": Status.FAIL})
        )
        with tempfile.TemporaryDirectory() as temporary:
            executable = Path(temporary) / "node"
            executable.write_text("synthetic node", encoding="utf-8")
            executable.chmod(0o700)
            context = ExecutionContext(ROOT)

            class ContextInstaller(FakeInstaller):
                def __init__(self):
                    super().__init__()
                    self.contexts = []

                def execute(self, action, context, **kwargs):
                    self.contexts.append((action.action_id, context.node_path))
                    if action.action_id == "node.install":
                        return ActionResult(
                            action.action_id,
                            ActionStatus.SUCCESS,
                            "installer.verified",
                            satisfied_check_ids=action.check_ids,
                            context_update=ExecutionContextUpdate(
                                action.action_id, "node", executable
                            ),
                        )
                    return super().execute(action, context, **kwargs)

            adapter = ContextInstaller()
            result, _ = self.run_plan(planned, adapter, context=context)
            self.assertEqual(result.status, InstallationStatus.SUCCESS)
            install_position = next(
                index
                for index, (action_id, _) in enumerate(adapter.contexts)
                if action_id == "node.install"
            )
            later_contexts = [
                selected for _, selected in adapter.contexts[install_position + 1 :]
            ]
            self.assertTrue(later_contexts)
            self.assertTrue(all(selected == executable for selected in later_contexts))
            self.assertEqual(context.node_path, None)

    def test_tool_reuse_handoff_reaches_later_actions(self):
        planned = self.make_plan()
        with tempfile.TemporaryDirectory() as temporary:
            executable = Path(temporary) / "selected-node"
            executable.write_text("synthetic", encoding="utf-8")
            executable.chmod(0o700)
            context = ExecutionContext(ROOT)

            class ReuseContextInstaller(FakeInstaller):
                def __init__(self):
                    super().__init__()
                    self.contexts = []

                def execute(self, action, context, **kwargs):
                    self.contexts.append((action.action_id, context.node_path))
                    if action.action_id == "node.reuse":
                        return ActionResult(
                            action.action_id,
                            ActionStatus.SUCCESS,
                            "installer.verified",
                            satisfied_check_ids=action.check_ids,
                            context_update=ExecutionContextUpdate(
                                action.action_id, "node", executable
                            ),
                        )
                    return super().execute(action, context, **kwargs)

            adapter = ReuseContextInstaller()
            result, _ = self.run_plan(planned, adapter, context=context)
            self.assertEqual(result.status, InstallationStatus.SUCCESS)
            pnpm_context = next(
                selected
                for action_id, selected in adapter.contexts
                if action_id in {"pnpm.reuse", "pnpm.verify"}
            )
            self.assertEqual(pnpm_context, executable)
            self.assertIsNone(context.node_path)

    def test_success_without_check_evidence_blocks_required_dependency(self):
        planned = self.make_plan()

        class MissingCheckEvidenceInstaller(FakeInstaller):
            def execute(self, action, context, **kwargs):
                if action.action_id == "node.reuse":
                    self.calls.append(action.action_id)
                    return ActionResult(
                        action.action_id,
                        ActionStatus.SUCCESS,
                        "installer.completed_without_probe_evidence",
                    )
                return super().execute(action, context, **kwargs)

        adapter = MissingCheckEvidenceInstaller()
        result, _ = self.run_plan(planned, adapter)
        by_id = {item.action_id: item for item in result.action_results}
        self.assertEqual(by_id["node.reuse"].status, ActionStatus.SUCCESS)
        self.assertEqual(by_id["pnpm.reuse"].status, ActionStatus.BLOCKED)
        self.assertNotIn("pnpm.reuse", adapter.calls)
        self.assertNotEqual(result.status, InstallationStatus.SUCCESS)

    def test_context_update_without_matching_success_evidence_is_rejected(self):
        planned = self.make_plan()
        with tempfile.TemporaryDirectory() as temporary:
            executable = Path(temporary) / "node"
            executable.write_text("synthetic", encoding="utf-8")
            executable.chmod(0o700)

            class InvalidEvidenceInstaller(FakeInstaller):
                def __init__(self):
                    super().__init__()
                    self.actions_seen = []

                def execute(self, action, context, **kwargs):
                    self.actions_seen.append(action.action_id)
                    if action.action_id == "node.reuse":
                        return ActionResult(
                            action.action_id,
                            ActionStatus.SUCCESS,
                            "installer.verified",
                            context_update=ExecutionContextUpdate(
                                action.action_id, "node", executable
                            ),
                        )
                    return super().execute(action, context, **kwargs)

            adapter = InvalidEvidenceInstaller()
            result, _ = self.run_plan(planned, adapter)
            node_result = next(
                item for item in result.action_results if item.action_id == "node.reuse"
            )
            self.assertEqual(node_result.status, ActionStatus.FAILED)
            self.assertEqual(node_result.error_code, "adapter_result_invalid")
            self.assertNotIn("pnpm.reuse", adapter.actions_seen)

    def test_reuse_context_update_cannot_replace_explicit_tool_selection(self):
        planned = self.make_plan()
        with tempfile.TemporaryDirectory() as temporary:
            selected = Path(temporary) / "selected-node"
            replacement = Path(temporary) / "replacement-node"
            for executable in (selected, replacement):
                executable.write_text("synthetic", encoding="utf-8")
                executable.chmod(0o700)
            context = ExecutionContext(ROOT, node_path=selected)

            class ReplacementInstaller(FakeInstaller):
                def __init__(self):
                    super().__init__()
                    self.actions_seen = []

                def execute(self, action, context, **kwargs):
                    self.actions_seen.append(action.action_id)
                    if action.action_id == "node.reuse":
                        return ActionResult(
                            action.action_id,
                            ActionStatus.SUCCESS,
                            "installer.verified",
                            satisfied_check_ids=action.check_ids,
                            context_update=ExecutionContextUpdate(
                                action.action_id, "node", replacement
                            ),
                        )
                    return super().execute(action, context, **kwargs)

            adapter = ReplacementInstaller()
            result, _ = self.run_plan(planned, adapter, context=context)
            node_result = next(
                item for item in result.action_results if item.action_id == "node.reuse"
            )
            self.assertEqual(node_result.status, ActionStatus.FAILED)
            self.assertEqual(node_result.error_code, "adapter_result_invalid")
            self.assertNotIn("pnpm.reuse", adapter.actions_seen)

    def test_homebrew_backed_install_requires_individual_authorization(self):
        planned = self.make_plan(doctor_report(**{"tool.node": Status.FAIL}))
        context = ExecutionContext(ROOT)
        auth = ExecutionAuthorization(
            planning_fingerprint(planned, context), True, frozenset()
        )
        result, adapter = self.run_plan(planned, FakeInstaller(), auth, context=context)
        self.assertEqual(adapter.calls, [])
        node_result = next(
            item for item in result.action_results if item.action_id == "node.install"
        )
        self.assertEqual(node_result.status, ActionStatus.BLOCKED)

    def test_ollama_homebrew_install_requires_individual_authorization(self):
        planned = self.make_plan(doctor_report(**{"ollama.installed": Status.FAIL}))
        context = ExecutionContext(ROOT)
        auth = ExecutionAuthorization(
            planning_fingerprint(planned, context), True, frozenset()
        )
        result, adapter = self.run_plan(planned, FakeInstaller(), auth, context=context)
        self.assertEqual(adapter.calls, [])
        install = next(
            item for item in planned.plan.actions if item.action_id == "ollama.install"
        )
        self.assertEqual(install.confirmation_type, ConfirmationType.INDIVIDUAL)
        outcome = next(
            item for item in result.action_results if item.action_id == "ollama.install"
        )
        self.assertEqual(outcome.status, ActionStatus.BLOCKED)

    def test_healthy_real_plan_reuses_present_models_and_reaches_ready(self):
        planned = self.make_plan()
        result, adapter = self.run_plan(planned)
        self.assertEqual(result.status, InstallationStatus.SUCCESS)
        self.assertEqual(result.exit_code, WizardExitCode.SUCCESS)
        self.assertTrue(result.installation_ready)
        self.assertNotIn("model.chat.download", adapter.calls)
        self.assertNotIn("model.embedding.download", adapter.calls)
        self.assertIn("widget.verify", adapter.final_prior_action_ids)
        self.assertIn("embedding.dimension.verify", adapter.final_prior_action_ids)
        self.assertIn("model.chat.final_verify", adapter.final_prior_action_ids)

    def test_real_planner_tool_and_dependency_repairs_follow_prerequisites(self):
        from setup_cli.installation.models import SetupMode

        planned = self.make_plan(
            doctor_report(
                **{
                    "tool.node": Status.FAIL,
                    "tool.pnpm": Status.FAIL,
                    "tool.uv": Status.FAIL,
                    "tool.python": Status.FAIL,
                    "dependencies.frontend": Status.FAIL,
                    "dependencies.api": Status.FAIL,
                }
            ),
            mode=SetupMode.QUICK,
        )
        self.assertTrue(planned.is_executable)
        result, adapter = self.run_plan(planned)
        self.assertEqual(result.status, InstallationStatus.SUCCESS)
        self.assertLess(
            adapter.calls.index("node.install"), adapter.calls.index("pnpm.install")
        )
        self.assertLess(
            adapter.calls.index("pnpm.install"), adapter.calls.index("frontend.sync")
        )
        self.assertLess(
            adapter.calls.index("uv.install"), adapter.calls.index("api.sync")
        )

    def test_pnpm_cleanup_failure_after_owned_ollama_start_is_cleaned_once(self):
        import json
        from unittest.mock import patch

        from setup_cli.installation.command import InstallCommandResult
        from setup_cli.installation.macos import MacOSInstallerAdapter
        from setup_cli.installation.models import CommandFailureReason
        from setup_cli.installation.ollama import OllamaResponse

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "package.json").write_text(
                json.dumps(
                    {
                        "engines": {"node": ">=20"},
                        "packageManager": "pnpm@10.33.0",
                    }
                ),
                encoding="utf-8",
            )
            (root / ".nvmrc").write_text("22\n", encoding="utf-8")
            api = root / "apps" / "api"
            api.mkdir(parents=True)
            (api / "pyproject.toml").write_text(
                '[project]\nname = "fixture-api"\nversion = "0.0.0"\n'
                'requires-python = ">=3.13"\n',
                encoding="utf-8",
            )
            tool_bin = root / "tools" / "bin"
            tool_bin.mkdir(parents=True)
            node = tool_bin / "node"
            node.write_text("controlled node\n", encoding="utf-8")
            node.chmod(0o700)
            npm = tool_bin / "npm"
            npm.write_text("#!/usr/bin/env node\n// npm entrypoint\n", encoding="utf-8")
            npm.chmod(0o700)
            ollama_executable = root / "ollama"
            ollama_executable.write_text("controlled ollama\n", encoding="utf-8")
            ollama_executable.chmod(0o700)

            planned = plan_installation(
                doctor_report(
                    **{
                        "tool.pnpm": Status.FAIL,
                        "ollama.service": Status.WARNING,
                    }
                ),
                root,
                options(prepare_temporary_ollama=True),
            )
            self.assertTrue(planned.is_executable, planned.blocking_issues)
            action_ids = {action.action_id for action in planned.plan.actions}
            self.assertTrue(
                {
                    "ollama.service.start_temp",
                    "pnpm.install",
                    "frontend.sync",
                    "widget.build",
                    "ollama.service.stop_temp",
                }
                <= action_ids
            )
            self.assertLess(
                next(
                    i
                    for i, action in enumerate(planned.plan.actions)
                    if action.action_id == "ollama.service.start_temp"
                ),
                next(
                    i
                    for i, action in enumerate(planned.plan.actions)
                    if action.action_id == "pnpm.install"
                ),
            )

            context = ExecutionContext(
                root, node_path=node, ollama_path=ollama_executable
            )
            authorization = authorized(planned, context=context)
            sentinel = "synthetic-private-npm-token"

            class FailingNpmRunner:
                def __init__(self):
                    self.calls = []

                def run(self, executable, args, selected_context, **kwargs):
                    self.calls.append((executable, args, kwargs["action_id"]))
                    return InstallCommandResult(
                        1, stderr=f"npm error code EACCES\n{sentinel}\n"
                    )

            class CleanupFailureLease:
                userconfig = root / "private" / "user.npmrc"
                globalconfig = root / "private" / "global.npmrc"

                def cleanup(self):
                    return False

            class FakeProcess:
                pid = 24680

                def __init__(self):
                    self.returncode = None
                    self.terminate_count = 0

                def poll(self):
                    return self.returncode

            process = FakeProcess()
            tag_calls = []

            class FakeOllama:
                @staticmethod
                def tags(_endpoint):
                    tag_calls.append("probe")
                    return OllamaResponse(
                        "unavailable" if len(tag_calls) == 1 else "present"
                    )

            service = MacOSInstallerAdapter(
                runner=FailingNpmRunner(),
                planning_result=planned,
                authorization=authorization,
                ollama_client=FakeOllama(),
                process_factory=lambda *_args, **_kwargs: process,
            )
            service._process_owns_endpoint = lambda *_args: True

            class ProductionBackedTestAdapter(FakeInstaller):
                def validate_execution_binding(
                    self, received_plan, received_context, received_authorization
                ):
                    return (
                        received_plan == planned
                        and received_context == context
                        and received_authorization == authorization
                        and service._planning_result == planned
                        and service._authorization == authorization
                    )

                def supports_action(self, _action):
                    return True

                def execute(self, action, selected_context, **kwargs):
                    if action.action_id in {
                        "ollama.service.start_temp",
                        "ollama.service.stop_temp",
                        "pnpm.install",
                    }:
                        self.calls.append(action.action_id)
                        return service.execute(action, selected_context, **kwargs)
                    return super().execute(action, selected_context, **kwargs)

            adapter = ProductionBackedTestAdapter()
            npm_runner = service._runner
            from setup_cli.installation.executor import execute_installation

            def inspect(check_id, _tool, executable, _context):
                if check_id == "tool.pnpm":
                    return CheckResult(check_id, "pnpm", Status.FAIL, "missing")
                return CheckResult(
                    check_id,
                    "ollama",
                    Status.PASS,
                    "available",
                    detected_version="0.40.21",
                )

            def stop_process(_process, _pgid):
                process.terminate_count += 1
                process.returncode = 0
                return True

            with (
                patch(
                    "setup_cli.installation.executor.platform.system",
                    return_value="Darwin",
                ),
                patch(
                    "setup_cli.installation.executor.platform.machine",
                    return_value="arm64",
                ),
                patch(
                    "setup_cli.installation.macos.platform.system",
                    return_value="Darwin",
                ),
                patch(
                    "setup_cli.installation.macos.platform.machine",
                    return_value="arm64",
                ),
                patch(
                    "setup_cli.installation.macos._inspect_tool", side_effect=inspect
                ),
                patch(
                    "setup_cli.installation.macos._create_npm_config_files",
                    return_value=CleanupFailureLease(),
                ),
                patch(
                    "setup_cli.installation.command._terminate_process_group",
                    side_effect=stop_process,
                ),
            ):
                result = execute_installation(
                    planned,
                    context,
                    adapter,
                    authorization,
                )

            by_id = {item.action_id: item for item in result.action_results}
            self.assertEqual(result.status, InstallationStatus.FAILED)
            self.assertFalse(result.installation_ready)
            self.assertEqual(
                [
                    action_id
                    for action_id in adapter.calls
                    if action_id
                    in {
                        "ollama.service.start_temp",
                        "pnpm.install",
                        "ollama.service.stop_temp",
                    }
                ],
                [
                    "ollama.service.start_temp",
                    "pnpm.install",
                    "ollama.service.stop_temp",
                ],
            )
            self.assertEqual(adapter.calls.count("ollama.service.stop_temp"), 1)
            self.assertEqual(process.terminate_count, 1)
            self.assertEqual(
                by_id["pnpm.install"].error_code,
                "installer.npm_config_cleanup_failed",
            )
            self.assertEqual(
                by_id["pnpm.install"].command_failure_diagnostic.reason,
                CommandFailureReason.NONZERO_EXIT,
            )
            self.assertTrue(
                by_id[
                    "pnpm.install"
                ].command_failure_diagnostic.npm_config_cleanup_failed
            )
            self.assertEqual(by_id["pnpm.install"].satisfied_check_ids, ())
            self.assertIsNone(by_id["pnpm.install"].context_update)
            self.assertEqual(
                by_id["ollama.service.start_temp"].status, ActionStatus.SUCCESS
            )
            self.assertEqual(
                by_id["ollama.service.stop_temp"].status, ActionStatus.SUCCESS
            )
            self.assertEqual(by_id["frontend.sync"].status, ActionStatus.BLOCKED)
            self.assertEqual(by_id["widget.build"].status, ActionStatus.BLOCKED)
            self.assertEqual(npm_runner.calls[0][2], "pnpm.install")
            self.assertNotIn(sentinel, repr(result))
            self.assertNotIn(str(root), repr(result))

    def test_missing_models_are_downloaded_only_after_fresh_probe(self):
        planned = self.make_plan(doctor_report(**{"ollama.chat_model": Status.FAIL}))
        adapter = FakeInstaller(missing_models={CHAT_MODEL})
        result, adapter = self.run_plan(planned, adapter)
        self.assertEqual(result.status, InstallationStatus.SUCCESS)
        self.assertIn("model.chat.download", adapter.calls)
        self.assertLess(
            adapter.calls.index("model.chat.verify"),
            adapter.calls.index("model.chat.download"),
        )

    def test_temporary_service_is_cleaned_after_all_model_verification(self):
        planned = self.make_plan(
            doctor_report(**{"ollama.service": Status.WARNING}),
            prepare_temporary_ollama=True,
        )
        result, adapter = self.run_plan(planned)
        self.assertEqual(result.status, InstallationStatus.SUCCESS)
        cleanup = adapter.calls.index("ollama.service.stop_temp")
        self.assertLess(adapter.calls.index("model.chat.final_verify"), cleanup)
        self.assertLess(adapter.calls.index("embedding.dimension.verify"), cleanup)

    def test_blocked_planning_result_never_invokes_adapter(self):
        from setup_cli.installation.models import SetupMode

        planned = self.make_plan(
            doctor_report(**{"tool.node": Status.FAIL, "tool.pnpm": Status.FAIL}),
            mode=SetupMode.CUSTOM,
        )
        adapter = FakeInstaller()
        result, _ = self.run_plan(planned, adapter)
        self.assertNotEqual(result.status, InstallationStatus.SUCCESS)
        self.assertEqual(adapter.calls, [])

    def test_plan_confirmation_is_bound_to_exact_plan(self):
        planned = self.make_plan()
        wrong = ExecutionAuthorization(
            "0" * 64,
            True,
            authorized(planned).individually_confirmed_action_ids,
        )
        result, adapter = self.run_plan(planned, auth=wrong)
        self.assertEqual(adapter.calls, [])
        self.assertNotEqual(result.status, InstallationStatus.SUCCESS)

    def test_individual_confirmation_cannot_be_omitted_for_model_download(self):
        planned = self.make_plan(doctor_report(**{"ollama.chat_model": Status.FAIL}))
        approved = authorized(planned)
        auth = ExecutionAuthorization(
            approved.plan_fingerprint,
            True,
            approved.individually_confirmed_action_ids - {"model.chat.download"},
        )
        adapter = FakeInstaller(missing_models={CHAT_MODEL})
        result, adapter = self.run_plan(planned, adapter, auth)
        self.assertNotIn("model.chat.download", adapter.calls)
        download = next(
            item
            for item in result.action_results
            if item.action_id == "model.chat.download"
        )
        self.assertEqual(download.status, ActionStatus.BLOCKED)
        self.assertNotEqual(result.status, InstallationStatus.SUCCESS)

    def test_adapter_capability_is_checked_before_execution(self):
        planned = self.make_plan()

        class Unsupported(FakeInstaller):
            def supports_action(self, action):
                return action.action_id != "node.reuse"

        adapter = Unsupported()
        result, _ = self.run_plan(planned, adapter)
        self.assertEqual(adapter.calls, [])
        self.assertNotEqual(result.status, InstallationStatus.SUCCESS)

    def test_unsupported_runtime_platform_is_rejected_before_adapter_call(self):
        from unittest.mock import patch

        planned = self.make_plan()
        adapter = FakeInstaller()
        with (
            patch(
                "setup_cli.installation.executor.platform.system", return_value="Linux"
            ),
            patch(
                "setup_cli.installation.executor.platform.machine",
                return_value="aarch64",
            ),
        ):
            result = execute_installation(
                planned, ExecutionContext(ROOT), adapter, authorized(planned)
            )
        self.assertEqual(adapter.calls, [])
        self.assertEqual(result.status, InstallationStatus.INCOMPLETE)

    def test_unconfirmed_required_temporary_service_fails_before_any_operation(self):
        planned = self.make_plan(
            doctor_report(**{"ollama.service": Status.WARNING}),
            prepare_temporary_ollama=True,
        )
        approvals = authorized(planned)
        auth = ExecutionAuthorization(
            approvals.plan_fingerprint,
            True,
            approvals.individually_confirmed_action_ids - {"ollama.service.start_temp"},
        )
        result, adapter = self.run_plan(planned, auth=auth)
        self.assertEqual(adapter.calls, [])
        self.assertNotEqual(result.status, InstallationStatus.SUCCESS)

    def test_bootstrap_gate_must_provide_fresh_success_evidence(self):
        from setup_cli.installation.models import SetupMode

        planned = self.make_plan(
            doctor_report(**{"tool.node": Status.FAIL, "tool.pnpm": Status.FAIL}),
            mode=SetupMode.CUSTOM,
            selected_installations=frozenset({"node", "pnpm"}),
        )

        class UnverifiedBootstrap(FakeInstaller):
            def execute(self, action, context, **kwargs):
                if action.action_id == "bootstrap.verify":
                    self.calls.append(action.action_id)
                    return ActionResult(
                        action.action_id,
                        ActionStatus.SUCCESS,
                        "bootstrap.unknown",
                        bootstrap_ready=False,
                    )
                return super().execute(action, context, **kwargs)

        adapter = UnverifiedBootstrap()
        result, _ = self.run_plan(planned, adapter)
        self.assertNotIn("node.install", adapter.calls)
        self.assertNotIn("pnpm.install", adapter.calls)
        self.assertNotEqual(result.status, InstallationStatus.SUCCESS)

    def test_bootstrap_failure_code_is_preserved_and_blocks_mutation(self):
        planned = self.make_plan(
            doctor_report(**{"tool.node": Status.FAIL, "tool.pnpm": Status.FAIL})
        )

        class BootstrapNotReady(FakeInstaller):
            def execute(self, action, context, **kwargs):
                if action.action_id == "bootstrap.verify":
                    self.calls.append(action.action_id)
                    return ActionResult(
                        action.action_id,
                        ActionStatus.FAILED,
                        "installer.bootstrap.not_ready",
                        error_code="installer.bootstrap_not_ready",
                    )
                return super().execute(action, context, **kwargs)

        adapter = BootstrapNotReady()
        result, _ = self.run_plan(planned, adapter)
        by_id = {item.action_id: item for item in result.action_results}
        self.assertEqual(
            by_id["bootstrap.verify"].error_code,
            "installer.bootstrap_not_ready",
        )
        self.assertNotIn("node.install", adapter.calls)
        self.assertNotIn("pnpm.install", adapter.calls)
        self.assertEqual(result.status, InstallationStatus.FAILED)

    def test_required_failure_blocks_dependents_and_keeps_completed_results(self):
        from setup_cli.installation.models import SetupMode

        planned = self.make_plan(
            doctor_report(**{"tool.node": Status.FAIL, "tool.pnpm": Status.FAIL}),
            mode=SetupMode.CUSTOM,
            selected_installations=frozenset({"node", "pnpm"}),
        )
        adapter = FakeInstaller(failures={"node.install"})
        result, adapter = self.run_plan(planned, adapter)
        self.assertEqual(result.status, InstallationStatus.FAILED)
        self.assertIn("node.install", adapter.calls)
        self.assertNotIn("pnpm.install", adapter.calls)
        self.assertTrue(result.completed_actions)

    def test_cancellation_after_temporary_start_still_cleans_owned_resource(self):
        planned = self.make_plan(
            doctor_report(**{"ollama.service": Status.WARNING}),
            prepare_temporary_ollama=True,
        )
        token = CancellationToken()

        class CancellingInstaller(FakeInstaller):
            def execute(self, action, context, **kwargs):
                result = super().execute(action, context, **kwargs)
                if action.action_id == "model.chat.verify":
                    token.cancel()
                return result

        adapter = CancellingInstaller()
        result, adapter = self.run_plan(planned, adapter, cancellation=token)
        self.assertEqual(result.status, InstallationStatus.CANCELLED)
        self.assertIn("ollama.service.stop_temp", adapter.calls)
        self.assertNotIn(
            ActionStatus.RUNNING, {item.status for item in result.action_results}
        )

    def test_adapter_cancellation_after_temporary_start_still_cleans_resource(self):
        planned = self.make_plan(
            doctor_report(**{"ollama.service": Status.WARNING}),
            prepare_temporary_ollama=True,
        )

        class CancelAtProbe(FakeInstaller):
            def execute(self, action, context, **kwargs):
                if action.action_id == "model.chat.verify":
                    self.calls.append(action.action_id)
                    return ActionResult(
                        action.action_id, ActionStatus.CANCELLED, "cancel"
                    )
                return super().execute(action, context, **kwargs)

        adapter = CancelAtProbe()
        result, adapter = self.run_plan(planned, adapter)
        self.assertEqual(result.status, InstallationStatus.CANCELLED)
        self.assertIn("ollama.service.stop_temp", adapter.calls)

    def test_missing_final_verification_evidence_is_not_ready(self):
        planned = self.make_plan()

        class MissingFinalEvidence(FakeInstaller):
            def execute(self, action, context, **kwargs):
                if action.action_id == "installation.verify":
                    self.calls.append(action.action_id)
                    return ActionResult(
                        action.action_id, ActionStatus.SUCCESS, "verify.unproven"
                    )
                return super().execute(action, context, **kwargs)

        result, _ = self.run_plan(planned, MissingFinalEvidence())
        self.assertEqual(result.status, InstallationStatus.INCOMPLETE)
        self.assertFalse(result.installation_ready)

    def test_progress_callback_interrupt_does_not_prevent_cleanup(self):
        planned = self.make_plan(
            doctor_report(**{"ollama.service": Status.WARNING}),
            prepare_temporary_ollama=True,
        )
        interrupted = False

        def interrupt_once(event):
            nonlocal interrupted
            if (
                not interrupted
                and event.action_id == "model.chat.verify"
                and event.status == ActionStatus.RUNNING
            ):
                interrupted = True
                raise KeyboardInterrupt

        result, adapter = self.run_plan(planned, on_progress=interrupt_once)
        self.assertEqual(result.status, InstallationStatus.CANCELLED)
        self.assertIn("ollama.service.stop_temp", adapter.calls)

    def test_progress_callback_error_stops_notifications_without_cancelling(self):
        planned = self.make_plan(
            doctor_report(**{"ollama.service": Status.WARNING}),
            prepare_temporary_ollama=True,
        )
        called = False

        def fail_once(event):
            nonlocal called
            if not called:
                called = True
                raise RuntimeError("synthetic callback failure")

        result, adapter = self.run_plan(planned, on_progress=fail_once)
        self.assertEqual(result.status, InstallationStatus.SUCCESS)
        self.assertIn("ollama.service.stop_temp", adapter.calls)
        self.assertIn("executor.progress.callback_failed", result.known_limitations)

    def test_cancel_before_start_does_not_call_adapter(self):
        planned = self.make_plan()
        token = CancellationToken()
        token.cancel()
        result, adapter = self.run_plan(planned, cancellation=token)
        self.assertEqual(result.status, InstallationStatus.CANCELLED)
        self.assertEqual(result.exit_code, WizardExitCode.CANCELLED)
        self.assertEqual(adapter.calls, [])
        self.assertFalse(
            any(
                item.status in {ActionStatus.PENDING, ActionStatus.RUNNING}
                for item in result.action_results
            )
        )

    def test_download_failure_still_cleans_owned_temporary_service(self):
        planned = self.make_plan(
            doctor_report(
                **{
                    "ollama.service": Status.WARNING,
                    "ollama.chat_model": Status.FAIL,
                }
            ),
            prepare_temporary_ollama=True,
        )
        adapter = FakeInstaller(
            missing_models={CHAT_MODEL}, failures={"model.chat.download"}
        )
        result, adapter = self.run_plan(planned, adapter)
        self.assertEqual(result.status, InstallationStatus.FAILED)
        self.assertLess(
            adapter.calls.index("model.chat.download"),
            adapter.calls.index("ollama.service.stop_temp"),
        )

    def test_start_success_without_owned_handle_does_not_stop_existing_service(self):
        planned = self.make_plan(
            doctor_report(**{"ollama.service": Status.WARNING}),
            prepare_temporary_ollama=True,
        )

        class ReuseExistingService(FakeInstaller):
            def execute(self, action, context, **kwargs):
                if action.action_type == ActionType.START_TEMPORARY_SERVICE:
                    self.calls.append(action.action_id)
                    return ActionResult(
                        action.action_id,
                        ActionStatus.SUCCESS,
                        "service.reused",
                    )
                return super().execute(action, context, **kwargs)

        adapter = ReuseExistingService()
        result, adapter = self.run_plan(planned, adapter)
        self.assertEqual(result.status, InstallationStatus.SUCCESS)
        self.assertNotIn("ollama.service.stop_temp", adapter.calls)
        cleanup = next(
            item
            for item in result.action_results
            if item.action_id == "ollama.service.stop_temp"
        )
        self.assertEqual(cleanup.status, ActionStatus.SKIPPED)

    def test_unknown_probe_evidence_never_authorizes_download(self):
        planned = self.make_plan(doctor_report(**{"ollama.chat_model": Status.FAIL}))

        class UnknownProbe(FakeInstaller):
            def execute(self, action, context, **kwargs):
                if action.action_id == "model.chat.verify":
                    self.calls.append(action.action_id)
                    return ActionResult(
                        action.action_id,
                        ActionStatus.SUCCESS,
                        "probe.complete",
                        condition_evidence=(
                            ConditionEvidence(
                                "ollama.chat_model",
                                ConditionOutcome.UNKNOWN,
                                CHAT_MODEL,
                                ENDPOINT,
                            ),
                        ),
                    )
                return super().execute(action, context, **kwargs)

        adapter = UnknownProbe()
        result, adapter = self.run_plan(planned, adapter)
        self.assertNotIn("model.chat.download", adapter.calls)
        download = next(
            item
            for item in result.action_results
            if item.action_id == "model.chat.download"
        )
        self.assertEqual(download.status, ActionStatus.BLOCKED)

    def test_invalid_adapter_result_is_sanitized_and_stops_required_work(self):
        planned = self.make_plan()

        class InvalidResult(FakeInstaller):
            def execute(self, action, context, **kwargs):
                self.calls.append(action.action_id)
                if action.action_id == "node.reuse":
                    return ActionResult(
                        "another.action", ActionStatus.SUCCESS, "secret"
                    )
                return super().execute(action, context, **kwargs)

        adapter = InvalidResult()
        result, _ = self.run_plan(planned, adapter)
        node_result = next(
            item for item in result.action_results if item.action_id == "node.reuse"
        )
        self.assertEqual(node_result.status, ActionStatus.FAILED)
        self.assertEqual(node_result.error_code, "adapter_result_invalid")
        self.assertNotIn("secret", repr(result))
        self.assertNotIn("pnpm.reuse", adapter.calls)

    def test_cleanup_failure_prevents_installation_ready(self):
        planned = self.make_plan(
            doctor_report(**{"ollama.service": Status.WARNING}),
            prepare_temporary_ollama=True,
        )

        class CleanupFailure(FakeInstaller):
            def execute(self, action, context, **kwargs):
                if action.action_type == ActionType.STOP_TEMPORARY_SERVICE:
                    self.calls.append(action.action_id)
                    return ActionResult(action.action_id, ActionStatus.FAILED, "secret")
                return super().execute(action, context, **kwargs)

        result, adapter = self.run_plan(planned, CleanupFailure())
        self.assertEqual(result.status, InstallationStatus.FAILED)
        self.assertFalse(result.installation_ready)
        self.assertIn("ollama.service.stop_temp", adapter.calls)

    def test_executor_never_launches_a_subprocess(self):
        planned = self.make_plan()
        with patch.object(
            subprocess, "Popen", side_effect=AssertionError("must not run")
        ):
            result, _ = self.run_plan(planned)
        self.assertEqual(result.status, InstallationStatus.SUCCESS)

    def test_adapter_exception_does_not_expose_exception_text_and_cleanup_runs(self):
        planned = self.make_plan(
            doctor_report(**{"ollama.service": Status.WARNING}),
            prepare_temporary_ollama=True,
        )
        adapter = FakeInstaller(failures={"ollama.service.start_temp"})
        result, adapter = self.run_plan(planned, adapter)
        self.assertEqual(result.status, InstallationStatus.FAILED)
        self.assertIn("ollama.service.stop_temp", adapter.calls)
        self.assertNotIn("synthetic-secret-value", repr(result))
        self.assertNotIn("synthetic-secret-value", str(result.known_limitations))

    def test_context_repository_mismatch_prevents_adapter_execution(self):
        planned = self.make_plan()
        other_root = ROOT / "other"
        result, adapter = self.run_plan(
            planned,
            context=ExecutionContext(other_root),
        )
        self.assertEqual(adapter.calls, [])
        self.assertNotEqual(result.status, InstallationStatus.SUCCESS)

    def test_progress_events_are_executor_owned_and_ordered(self):
        planned = self.make_plan()
        emitted = []
        result, _ = self.run_plan(planned, on_progress=emitted.append)
        self.assertEqual(result.status, InstallationStatus.SUCCESS)
        self.assertTrue(emitted)
        self.assertTrue(
            all(event.message_key.startswith("executor.") for event in emitted)
        )
        self.assertTrue(all("secret" not in event.message_params for event in emitted))
        for action in planned.plan.actions:
            action_events = [
                event for event in emitted if event.action_id == action.action_id
            ]
            terminal = [
                event for event in action_events if event.status != ActionStatus.RUNNING
            ]
            self.assertEqual(len(terminal), 1, action.action_id)
            self.assertEqual(action_events[-1].status, terminal[0].status)
            self.assertFalse(
                any(
                    event.status == ActionStatus.RUNNING
                    for event in action_events[action_events.index(terminal[0]) + 1 :]
                ),
                action.action_id,
            )

    def test_no_global_cwd_or_environment_mutation(self):
        planned = self.make_plan()
        cwd = Path.cwd()
        environment = dict(os.environ)
        self.run_plan(planned)
        self.assertEqual(Path.cwd(), cwd)
        self.assertEqual(dict(os.environ), environment)

    def test_preflight_rejects_plan_without_typed_widget_and_dimension_paths(self):
        from dataclasses import replace

        planned = self.make_plan()
        actions = tuple(
            replace(action, verification_ids=())
            if action.action_id
            in {"widget.build", "embedding.dimension.verify", "installation.verify"}
            else action
            for action in planned.plan.actions
        )
        forged = replace(
            planned,
            plan=replace(planned.plan, actions=actions),
        )
        adapter = FakeInstaller()
        result, _ = self.run_plan(forged, adapter, authorized(forged))
        self.assertEqual(adapter.calls, [])
        self.assertNotEqual(result.status, InstallationStatus.SUCCESS)

    def test_authorization_is_bound_to_explicit_tool_paths(self):
        planned = self.make_plan()
        context_a = ExecutionContext(ROOT, node_path=ROOT / "tools-a" / "node")
        context_b = ExecutionContext(ROOT, node_path=ROOT / "tools-b" / "node")
        auth = authorized(planned, context=context_a)
        result, adapter = self.run_plan(planned, auth=auth, context=context_b)
        self.assertEqual(adapter.calls, [])
        self.assertNotEqual(result.status, InstallationStatus.SUCCESS)

    def test_external_unconditional_model_download_is_rejected(self):
        planned = self.make_plan()
        actions = tuple(
            replace(
                action,
                condition=ActionCondition.ALWAYS,
                condition_check_ids=(),
                condition_source_action_ids=(),
            )
            if action.action_id == "model.chat.download"
            else action
            for action in planned.plan.actions
        )
        forged = replace(planned, plan=replace(planned.plan, actions=actions))
        result, adapter = self.run_plan(forged, auth=authorized(forged))
        self.assertEqual(adapter.calls, [])
        self.assertNotEqual(result.status, InstallationStatus.SUCCESS)

    def test_independent_unsupported_optional_action_does_not_block_required_work(self):
        planned = self.make_plan()
        optional = InstallAction(
            "optional.extra",
            ActionType.VERIFY,
            (),
            required=False,
            confirmation_type=ConfirmationType.NONE,
            description_key="optional.extra",
        )
        expanded = replace(
            planned,
            plan=replace(planned.plan, actions=(*planned.plan.actions, optional)),
        )

        class Selective(FakeInstaller):
            def supports_action(self, action):
                return action.action_id != "optional.extra"

        result, adapter = self.run_plan(expanded, Selective(), authorized(expanded))
        self.assertEqual(result.status, InstallationStatus.SUCCESS)
        self.assertNotIn("optional.extra", adapter.calls)
        self.assertEqual(
            next(
                x for x in result.action_results if x.action_id == "optional.extra"
            ).status,
            ActionStatus.BLOCKED,
        )

    def test_preflight_rejects_optional_conditional_model_download(self):
        planned = self.make_plan(doctor_report(**{"ollama.chat_model": Status.FAIL}))
        actions = tuple(
            replace(action, required=False)
            if action.action_id == "model.chat.download"
            else action
            for action in planned.plan.actions
        )
        optional = replace(planned, plan=replace(planned.plan, actions=actions))
        approvals = authorized(optional)
        auth = ExecutionAuthorization(
            approvals.plan_fingerprint,
            True,
            approvals.individually_confirmed_action_ids - {"model.chat.download"},
        )
        result, adapter = self.run_plan(
            optional, FakeInstaller(missing_models={CHAT_MODEL}), auth
        )
        self.assertEqual(adapter.calls, [])
        download = next(
            x for x in result.action_results if x.action_id == "model.chat.download"
        )
        self.assertEqual(download.status, ActionStatus.BLOCKED)
        self.assertIn("executor.plan.invalid", result.known_limitations)

    def test_missing_widget_typed_evidence_blocks_final_verification(self):
        planned = self.make_plan(widget_bundle_present=False)

        class OmitsWidgetEvidence(FakeInstaller):
            def execute(self, action, context, **kwargs):
                if action.action_id == "widget.build":
                    self.calls.append(action.action_id)
                    return ActionResult(action.action_id, ActionStatus.SUCCESS, "built")
                return super().execute(action, context, **kwargs)

        result, adapter = self.run_plan(planned, OmitsWidgetEvidence())
        self.assertNotEqual(result.status, InstallationStatus.SUCCESS)
        self.assertNotIn("installation.verify", adapter.calls)
        widget = next(x for x in result.action_results if x.action_id == "widget.build")
        self.assertEqual(widget.status, ActionStatus.SUCCESS)
        self.assertNotIn("widget.bundle", widget.satisfied_verification_ids)

    def test_preflight_rejects_missing_core_tool_dependencies(self):
        planned = self.make_plan(
            doctor_report(
                **{
                    "tool.node": Status.FAIL,
                    "tool.pnpm": Status.FAIL,
                    "tool.uv": Status.FAIL,
                    "tool.python": Status.FAIL,
                    "dependencies.frontend": Status.FAIL,
                    "dependencies.api": Status.FAIL,
                }
            )
        )
        for action_id in (
            "pnpm.install",
            "frontend.sync",
            "api.sync",
            "embedding.dimension.verify",
        ):
            with self.subTest(action_id=action_id):
                actions = tuple(
                    replace(
                        action,
                        depends_on=("config.reuse",)
                        if action.action_id == "embedding.dimension.verify"
                        else (),
                    )
                    if action.action_id == action_id
                    else action
                    for action in planned.plan.actions
                )
                forged = replace(planned, plan=replace(planned.plan, actions=actions))
                result, adapter = self.run_plan(forged, auth=authorized(forged))
                self.assertEqual(adapter.calls, [])
                self.assertNotEqual(result.status, InstallationStatus.SUCCESS)

    def test_preflight_rejects_noncanonical_final_model_evidence_source(self):
        planned = self.make_plan()
        actions = tuple(
            replace(
                action,
                action_id="model.embedding.final_check",
            )
            if action.action_id == "model.embedding.final_verify"
            else action
            for action in planned.plan.actions
        )
        actions = tuple(
            replace(
                action,
                depends_on=tuple(
                    "model.embedding.final_check"
                    if dependency == "model.embedding.final_verify"
                    else dependency
                    for dependency in action.depends_on
                ),
            )
            for action in actions
        )
        forged = replace(planned, plan=replace(planned.plan, actions=actions))
        _result, adapter = self.run_plan(forged, auth=authorized(forged))
        self.assertEqual(adapter.calls, [])

    def test_preflight_rejects_final_configuration_target_mismatch_before_actions(self):
        planned = self.make_plan()
        actions = tuple(
            replace(
                action,
                description_params={
                    **action.description_params,
                    "embedding_dimension": "1024",
                },
            )
            if action.action_id == "installation.verify"
            else action
            for action in planned.plan.actions
        )
        inconsistent = replace(planned, plan=replace(planned.plan, actions=actions))
        result, adapter = self.run_plan(inconsistent)
        self.assertNotEqual(result.status, InstallationStatus.SUCCESS)
        self.assertEqual(adapter.calls, [])
        self.assertIn("executor.plan.invalid", result.known_limitations)
        self.assertIn("executor.plan.invalid", result.known_limitations)

    def test_cleanup_uses_independent_uncancelled_token(self):
        planned = self.make_plan(
            doctor_report(**{"ollama.service": Status.WARNING}),
            prepare_temporary_ollama=True,
        )
        ordinary = CancellationToken()

        class Cooperative(FakeInstaller):
            cleanup_error = None

            def execute(self, action, context, *, cancellation, **kwargs):
                if action.action_type == ActionType.STOP_TEMPORARY_SERVICE:
                    if cancellation.is_cancelled:
                        raise AssertionError("cleanup token must remain independent")
                elif action.action_id == "model.chat.verify":
                    ordinary.cancel()
                    self.calls.append(action.action_id)
                    if cancellation.is_cancelled:
                        return ActionResult(
                            action.action_id, ActionStatus.CANCELLED, "cancelled"
                        )
                    return super().execute(
                        action, context, cancellation=cancellation, **kwargs
                    )
                try:
                    return super().execute(
                        action, context, cancellation=cancellation, **kwargs
                    )
                except Exception as exc:
                    self.cleanup_error = type(exc).__name__
                    raise

        result, adapter = self.run_plan(planned, Cooperative(), cancellation=ordinary)
        self.assertEqual(result.status, InstallationStatus.CANCELLED)
        self.assertIsNone(adapter.cleanup_error)
        self.assertIn("ollama.service.stop_temp", adapter.calls)

    def test_owned_cleanup_runs_if_runtime_capability_check_would_fail_or_raise(self):
        planned = self.make_plan(
            doctor_report(**{"ollama.service": Status.WARNING}),
            prepare_temporary_ollama=True,
        )
        for failure_mode in ("false", "raise"):
            with self.subTest(failure_mode=failure_mode):

                class CapabilityChangesAfterStart(FakeInstaller):
                    stop_capability_checks = 0

                    def supports_action(self, action, mode=failure_mode):
                        if action.action_type == ActionType.STOP_TEMPORARY_SERVICE:
                            self.stop_capability_checks += 1
                            if self.owned:
                                if mode == "raise":
                                    raise RuntimeError("late capability error")
                                return False
                        return True

                adapter = CapabilityChangesAfterStart()
                result, _ = self.run_plan(planned, adapter)
                cleanup = next(
                    item
                    for item in result.action_results
                    if item.action_id == "ollama.service.stop_temp"
                )
                self.assertEqual(result.status, InstallationStatus.SUCCESS)
                self.assertEqual(cleanup.status, ActionStatus.SUCCESS)
                self.assertEqual(adapter.calls.count("ollama.service.stop_temp"), 1)
                self.assertEqual(adapter.stop_capability_checks, 1)

    def test_blocked_temporary_start_records_no_ownership_and_skips_cleanup(self):
        planned = self.make_plan(
            doctor_report(**{"ollama.service": Status.WARNING}),
            prepare_temporary_ollama=True,
        )

        class StartBecomesUnsupported(FakeInstaller):
            start_capability_checks = 0

            def supports_action(self, action):
                if action.action_type == ActionType.START_TEMPORARY_SERVICE:
                    self.start_capability_checks += 1
                    return self.start_capability_checks == 1
                return True

        adapter = StartBecomesUnsupported()
        result, _ = self.run_plan(planned, adapter)
        start = next(
            item
            for item in result.action_results
            if item.action_id == "ollama.service.start_temp"
        )
        cleanup = next(
            item
            for item in result.action_results
            if item.action_id == "ollama.service.stop_temp"
        )
        self.assertEqual(start.status, ActionStatus.BLOCKED)
        self.assertIs(start.owned_service_started, False)
        self.assertEqual(cleanup.status, ActionStatus.SKIPPED)
        self.assertIs(cleanup.condition_was_met, False)
        self.assertNotIn("ollama.service.start_temp", adapter.calls)
        self.assertNotIn("ollama.service.stop_temp", adapter.calls)
        self.assertNotEqual(result.status, InstallationStatus.SUCCESS)

    def test_cleanup_failure_takes_precedence_over_cancellation(self):
        planned = self.make_plan(
            doctor_report(**{"ollama.service": Status.WARNING}),
            prepare_temporary_ollama=True,
        )
        token = CancellationToken()

        class CancelAndFailCleanup(FakeInstaller):
            def execute(self, action, context, *, cancellation, **kwargs):
                if action.action_id == "model.chat.verify":
                    token.cancel()
                    self.calls.append(action.action_id)
                    return ActionResult(
                        action.action_id, ActionStatus.CANCELLED, "cancel"
                    )
                if action.action_type == ActionType.STOP_TEMPORARY_SERVICE:
                    self.calls.append(action.action_id)
                    return ActionResult(action.action_id, ActionStatus.FAILED, "secret")
                return super().execute(
                    action, context, cancellation=cancellation, **kwargs
                )

        result, adapter = self.run_plan(
            planned, CancelAndFailCleanup(), cancellation=token
        )
        self.assertEqual(result.status, InstallationStatus.FAILED)
        self.assertIn("ollama.service.stop_temp", adapter.calls)
        self.assertIn("executor.cleanup.resource_still_owned", result.known_limitations)

    def test_stale_resource_registration_callback_is_rejected(self):
        planned = self.make_plan(
            doctor_report(**{"ollama.service": Status.WARNING}),
            prepare_temporary_ollama=True,
        )
        callbacks = []

        class SaveCallback(FakeInstaller):
            def execute(self, action, context, *, register_owned_resource, **kwargs):
                if action.action_type == ActionType.START_TEMPORARY_SERVICE:
                    callbacks.append(register_owned_resource)
                return super().execute(
                    action,
                    context,
                    register_owned_resource=register_owned_resource,
                    **kwargs,
                )

        self.run_plan(planned, SaveCallback())
        with self.assertRaises(ValueError):
            callbacks[0](object())

    def test_outer_executor_failure_after_resource_registration_attempts_cleanup(self):
        planned = self.make_plan(
            doctor_report(**{"ollama.service": Status.WARNING}),
            prepare_temporary_ollama=True,
        )
        original = __import__(
            "setup_cli.installation.models", fromlist=["InstallationResult"]
        ).InstallationResult._dependency_satisfied

        def fail_after_start(consumer, dependency, result):
            if consumer.action_id == "ollama.service.verify":
                raise RuntimeError("synthetic-secret-value")
            return original(consumer, dependency, result)

        with patch.object(
            __import__(
                "setup_cli.installation.models", fromlist=["InstallationResult"]
            ).InstallationResult,
            "_dependency_satisfied",
            side_effect=fail_after_start,
        ):
            result, adapter = self.run_plan(planned)
        self.assertIn("ollama.service.stop_temp", adapter.calls)
        self.assertNotIn("synthetic-secret-value", repr(result))
        self.assertNotEqual(result.status, InstallationStatus.SUCCESS)

    def test_registered_start_resource_is_cleaned_after_result_construction_error(self):
        planned = self.make_plan(
            doctor_report(**{"ollama.service": Status.WARNING}),
            prepare_temporary_ollama=True,
        )
        executor_module = __import__(
            "setup_cli.installation.executor", fromlist=["_safe_result"]
        )
        original = executor_module._safe_result
        raised = False

        def fail_once(action, status, message_key, **kwargs):
            nonlocal raised
            if action.action_type == ActionType.START_TEMPORARY_SERVICE and not raised:
                raised = True
                raise RuntimeError("synthetic-secret")
            return original(action, status, message_key, **kwargs)

        with patch.object(executor_module, "_safe_result", side_effect=fail_once):
            result, adapter = self.run_plan(planned)
        start = next(
            x
            for x in result.action_results
            if x.action_id == "ollama.service.start_temp"
        )
        cleanup = next(
            x
            for x in result.action_results
            if x.action_id == "ollama.service.stop_temp"
        )
        self.assertIs(start.owned_service_started, True)
        self.assertEqual(cleanup.status, ActionStatus.SUCCESS)
        self.assertEqual(adapter.calls.count("ollama.service.stop_temp"), 1)
        self.assertNotIn("synthetic-secret", repr(result))
        self.assertEqual(result.status, InstallationStatus.FAILED)

    def test_registered_start_resource_is_cleaned_after_keyboard_interrupt(self):
        planned = self.make_plan(
            doctor_report(**{"ollama.service": Status.WARNING}),
            prepare_temporary_ollama=True,
        )
        callbacks = []

        class RegisterThenInterrupt(FakeInstaller):
            def execute(self, action, context, *, register_owned_resource, **kwargs):
                if action.action_type == ActionType.START_TEMPORARY_SERVICE:
                    self.calls.append(action.action_id)
                    register_owned_resource("owned synthetic handle")
                    callbacks.append(register_owned_resource)
                    raise KeyboardInterrupt
                return super().execute(
                    action,
                    context,
                    register_owned_resource=register_owned_resource,
                    **kwargs,
                )

        result, adapter = self.run_plan(planned, RegisterThenInterrupt())
        start = next(
            x
            for x in result.action_results
            if x.action_id == "ollama.service.start_temp"
        )
        cleanup = next(
            x
            for x in result.action_results
            if x.action_id == "ollama.service.stop_temp"
        )
        self.assertIs(start.owned_service_started, True)
        self.assertEqual(cleanup.status, ActionStatus.SUCCESS)
        self.assertEqual(adapter.calls.count("ollama.service.stop_temp"), 1)
        self.assertEqual(result.status, InstallationStatus.CANCELLED)
        with self.assertRaises(ValueError):
            callbacks[0](object())

    def test_progress_events_have_one_start_and_terminal_in_order(self):
        planned = self.make_plan()
        events = []
        self.run_plan(planned, on_progress=events.append)
        for action in planned.plan.actions:
            action_events = [
                event for event in events if event.action_id == action.action_id
            ]
            terminal = [
                event for event in action_events if event.status != ActionStatus.RUNNING
            ]
            self.assertLessEqual(len(terminal), 1)
            if terminal:
                self.assertTrue(action_events)
                self.assertEqual(action_events[-1].status, terminal[0].status)
                if ActionStatus.RUNNING in {event.status for event in action_events}:
                    self.assertEqual(action_events[0].status, ActionStatus.RUNNING)
                else:
                    self.assertEqual(len(action_events), 1)


if __name__ == "__main__":
    unittest.main()
