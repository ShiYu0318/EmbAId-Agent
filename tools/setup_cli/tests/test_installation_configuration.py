from __future__ import annotations

import ast
import os
import shutil
import stat
import tempfile
import unittest
from dataclasses import asdict, replace
from pathlib import Path
from unittest.mock import patch

from setup_cli.core.models import CheckResult, DoctorReport, Status
from setup_cli.deployments.local import parse_env_text
from setup_cli.installation import configuration as configuration_module
from setup_cli.installation.configuration import (
    _API_DEFAULTS,
    _CHAT_PROVIDERS,
    _EMBED_PROVIDERS,
    ChangeKind,
    ConfigState,
    ConfigurationManager,
    ConfigurationRequest,
    SecretAction,
)
from setup_cli.installation.context import ExecutionContext
from setup_cli.installation.executor import (
    ExecutionAuthorization,
    planning_fingerprint,
)
from setup_cli.installation.models import (
    ActionResult,
    ActionStatus,
    ActionType,
    ConditionOutcome,
    ConfirmationType,
    InstallAction,
    InstallationPlan,
    SetupMode,
    validate_installation_capabilities,
)
from setup_cli.installation.planner import (
    CHECK_IDS,
    ConfigurationFacts,
    ConfigurationState,
    PlannerOptions,
    PlanningResult,
    plan_installation,
)


def setup_action(
    action_id: str,
    action_type: ActionType,
    params: dict[str, str] | None = None,
    depends_on: tuple[str, ...] = (),
    check_ids: tuple[str, ...] = (),
) -> InstallAction:
    return InstallAction(
        action_id=action_id,
        action_type=action_type,
        depends_on=depends_on,
        check_ids=check_ids,
        description_key=f"test.{action_id}",
        description_params=params or {},
        confirmation_type=ConfirmationType.INDIVIDUAL,
    )


def planning_for_actions(manager, actions):
    context = manager.context
    action_set = tuple(actions)
    root = context.repo_root
    repository = Path(__file__).resolve().parents[3]
    for relative in ("package.json", ".nvmrc", "apps/api/pyproject.toml"):
        source = repository / relative
        target = root / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        if not target.exists():
            shutil.copyfile(source, target)
    report = DoctorReport(
        {"operating_system": "Darwin", "architecture": "arm64", "supported": True},
        [
            CheckResult(
                check_id,
                "synthetic",
                {
                    "config.env": Status.WARNING,
                    "config.required": Status.FAIL,
                    "config.provider": Status.WARNING,
                }.get(check_id, Status.PASS),
                "synthetic check",
                required=check_id
                not in {"tool.homebrew", "service.api", "service.frontend"},
                message_key=f"{check_id}.synthetic",
                detected_version={
                    "tool.node": "20.0.0",
                    "tool.pnpm": "10.33.0",
                    "tool.python": "3.13.0",
                }.get(check_id),
            )
            for check_id in CHECK_IDS
        ],
    )
    base = plan_installation(
        report,
        root,
        PlannerOptions(
            configuration=ConfigurationFacts(
                state=ConfigurationState.MISSING,
                jwt_secret_validated=False,
                jwt_secret_present=False,
            ),
            configure_missing_settings=True,
            widget_bundle_present=True,
            bootstrap_ready=True,
        ),
    )
    merged = {item.action_id: item for item in base.plan.actions}
    merged.update({item.action_id: item for item in action_set})
    plan = InstallationPlan(
        base.plan.mode,
        base.plan.target_platform,
        base.plan.platform_supported,
        tuple(merged.values()),
        base.plan.deployment,
        base.plan.provider,
    )
    final = next(
        item for item in plan.actions if item.action_id == "installation.verify"
    )
    assert not validate_installation_capabilities(plan, final.check_ids), (
        validate_installation_capabilities(plan, final.check_ids)
    )
    return PlanningResult(plan, base.issues, root)


def authorized_call(manager, preview, action, actions=None):
    context = manager.context
    action_set = tuple(actions or (action,))
    planning = planning_for_actions(manager, action_set)
    authorization = authorization_for_plan(planning, context, preview)
    return manager.execute_action(action, preview, planning, authorization)


def authorization_for_plan(planning, context, preview, plan_confirmed=True):
    authorization = ExecutionAuthorization(
        planning_fingerprint(planning, context),
        plan_confirmed,
        frozenset(
            item.action_id
            for item in planning.plan.actions
            if item.confirmation_type == ConfirmationType.INDIVIDUAL
        ),
        frozenset(
            (item.action_id, preview.snapshot_id)
            for item in planning.plan.actions
            if item.action_type
            in {
                ActionType.BACKUP,
                ActionType.CONFIGURE,
                ActionType.VERIFY,
                ActionType.REUSE,
            }
        ),
    )
    return authorization


def config_action(preview) -> InstallAction:
    values = {change.key: change.value for change in preview.changes}
    params = {
        "chat_provider": values["DEFAULT_CHAT_PROVIDER"],
        "chat_model": values["DEFAULT_CHAT_MODEL"],
        "embedding_provider": values["DEFAULT_EMBEDDING_PROVIDER"],
        "embedding_model": values["DEFAULT_EMBEDDING_MODEL"],
        "ollama_base_url": values["OLLAMA_BASE_URL"],
        "jwt_action": preview.secret_action.value,
        "embedding_dimension": values.get("EMBEDDING_DIMENSIONS") or "",
    }
    if "QUEUE_ENABLED" in values:
        params["queue_enabled"] = values["QUEUE_ENABLED"]
    return setup_action(
        "config.configure",
        ActionType.CONFIGURE,
        params,
        check_ids=("config.env", "config.required", "config.provider"),
    )


def make_root(root: Path) -> Path:
    api = root / "apps" / "api"
    api.mkdir(parents=True)
    return api / ".env"


def add_repository_requirements(root: Path) -> None:
    repository = Path(__file__).resolve().parents[3]
    for relative in ("package.json", ".nvmrc", "apps/api/pyproject.toml"):
        source = repository / relative
        target = root / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        if not target.exists():
            shutil.copyfile(source, target)


VALID_OLLAMA = """JWT_SECRET=synthetic-secret-value-that-is-at-least-32-chars
DEFAULT_CHAT_PROVIDER=ollama
DEFAULT_CHAT_MODEL=llama3
DEFAULT_EMBEDDING_PROVIDER=ollama
DEFAULT_EMBEDDING_MODEL=nomic-embed-text
EMBEDDING_DIMENSIONS=768
OLLAMA_BASE_URL=http://localhost:11434
QUEUE_ENABLED=false
UNRELATED_SETTING=keep-me
"""


class ConfigurationManagerTests(unittest.TestCase):
    @unittest.skipUnless(
        os.name == "posix" and hasattr(os, "fchmod"),
        "real configuration writes require POSIX descriptor permissions",
    )
    def test_queue_setting_preview_authorization_write_and_reinspection(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            path = make_root(root)
            context = ExecutionContext(repo_root=root)
            manager = ConfigurationManager(
                context,
                environ={
                    "JWT_SECRET": "queue-test-secret-marker-with-at-least-32-chars"
                },
            )
            preview = manager.preview(ConfigurationRequest(queue_enabled=False))
            self.assertFalse(preview.blocked)
            queue_change = next(
                item for item in preview.changes if item.key == "QUEUE_ENABLED"
            )
            self.assertEqual(queue_change.kind, ChangeKind.ADD)
            self.assertEqual(queue_change.value, "false")
            self.assertFalse(path.exists())

            action = config_action(preview)
            planning = planning_for_actions(manager, (action,))
            authorization = authorization_for_plan(planning, context, preview)
            written = manager.execute_action(action, preview, planning, authorization)
            self.assertTrue(written.success, written.error_code)
            self.assertIn("QUEUE_ENABLED=false", path.read_text(encoding="utf-8"))
            inspected = manager.inspect_effective_environment()
            self.assertEqual(inspected.facts.queue_enabled, False)
            self.assertTrue(inspected.facts.queue_enabled_valid)
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)

    def test_queue_setting_requires_individual_authorization(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            path = make_root(root)
            manager = ConfigurationManager(ExecutionContext(repo_root=root), environ={})
            preview = manager.preview(ConfigurationRequest(queue_enabled=False))
            action = config_action(preview)
            planning = planning_for_actions(manager, (action,))
            authorization = authorization_for_plan(planning, manager.context, preview)
            denied = replace(
                authorization, individually_confirmed_action_ids=frozenset()
            )
            result = manager.execute_action(action, preview, planning, denied)
            self.assertFalse(result.success)
            self.assertFalse(path.exists())
            self.assertIsNone(manager.inspect().facts.queue_enabled)

    def test_new_profile_preserves_explicit_queue_opt_in(self):
        from test_installation_planner import report

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            path = make_root(root)
            add_repository_requirements(root)
            context = ExecutionContext(repo_root=root)
            manager = ConfigurationManager(
                context,
                environ={"QUEUE_ENABLED": "true"},
            )
            inspection = manager.inspect()
            planning = plan_installation(
                report(
                    {
                        "config.env": Status.WARNING,
                        "config.required": Status.FAIL,
                        "config.provider": Status.WARNING,
                    }
                ),
                root,
                PlannerOptions(
                    configuration=inspection.facts,
                    configure_missing_settings=True,
                    widget_bundle_present=True,
                    bootstrap_ready=True,
                ),
            )
            self.assertTrue(planning.is_executable, planning.blocking_issues)
            configure = next(
                action
                for action in planning.plan.actions
                if action.action_id == "config.configure"
            )
            self.assertEqual(configure.description_params["queue_enabled"], "true")
            preview = manager.preview(ConfigurationRequest(queue_enabled=True))
            queue_change = next(
                change for change in preview.changes if change.key == "QUEUE_ENABLED"
            )
            self.assertEqual(queue_change.kind, ChangeKind.PRESERVE)
            self.assertFalse(path.exists())

    def test_existing_queue_values_are_preserved_and_invalid_values_fail_closed(self):
        from test_installation_planner import report

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            path = make_root(root)
            add_repository_requirements(root)
            context = ExecutionContext(repo_root=root)
            for value, expected, canonical in (
                ("false", False, "false"),
                ("true", True, "true"),
                ("0", False, "false"),
                ("off", False, "false"),
                ("YES", True, "true"),
            ):
                base = VALID_OLLAMA.replace("QUEUE_ENABLED=false\n", "")
                path.write_text(base + f"QUEUE_ENABLED={value}\n", encoding="utf-8")
                manager = ConfigurationManager(context, environ={})
                inspection = manager.inspect()
                self.assertEqual(inspection.facts.queue_enabled, expected)
                planning = plan_installation(
                    report(
                        {
                            "config.env": Status.PASS,
                            "config.required": Status.PASS,
                            "config.provider": Status.PASS,
                        }
                    ),
                    root,
                    PlannerOptions(
                        configuration=inspection.facts,
                        widget_bundle_present=True,
                        bootstrap_ready=True,
                    ),
                )
                actions = {item.action_id: item for item in planning.plan.actions}
                self.assertIn("config.reuse", actions)
                self.assertEqual(
                    actions["config.reuse"].description_params["queue_enabled"],
                    canonical,
                )
                preview = manager.preview(ConfigurationRequest(queue_enabled=expected))
                self.assertFalse(preview.blocked, preview.error_code)
                queue_change = next(
                    item for item in preview.changes if item.key == "QUEUE_ENABLED"
                )
                self.assertEqual(queue_change.kind, ChangeKind.PRESERVE)
                self.assertEqual(queue_change.value, canonical)
                authorization = authorization_for_plan(planning, context, preview)
                reused = manager.execute_action(
                    actions["config.reuse"], preview, planning, authorization
                )
                self.assertTrue(reused.success, reused.error_code)
                self.assertIn(
                    f"QUEUE_ENABLED={value}", path.read_text(encoding="utf-8")
                )

            path.write_text(
                VALID_OLLAMA.replace("QUEUE_ENABLED=false\n", "")
                + "QUEUE_ENABLED=sometimes\n",
                encoding="utf-8",
            )
            invalid = ConfigurationManager(context, environ={}).inspect()
            self.assertEqual(invalid.state, ConfigState.INVALID)
            self.assertFalse(invalid.facts.queue_enabled_valid)
            self.assertTrue(
                ConfigurationManager(context, environ={})
                .preview(ConfigurationRequest(queue_enabled=False))
                .blocked
            )

    def test_queue_environment_boolean_aliases_match_preview_without_rewrite(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            path = make_root(root)
            path.write_text(VALID_OLLAMA, encoding="utf-8")
            for value in ("YES", "1", "on"):
                with self.subTest(value=value):
                    manager = ConfigurationManager(
                        ExecutionContext(repo_root=root),
                        environ={"QUEUE_ENABLED": value},
                    )
                    preview = manager.preview(ConfigurationRequest(queue_enabled=True))
                    self.assertFalse(preview.blocked, preview.error_code)
                    queue_change = next(
                        item for item in preview.changes if item.key == "QUEUE_ENABLED"
                    )
                    self.assertEqual(queue_change.kind, ChangeKind.PRESERVE)
                    self.assertEqual(queue_change.value, "true")
                    self.assertIn(
                        "QUEUE_ENABLED=false", path.read_text(encoding="utf-8")
                    )

    def test_queue_process_environment_override_is_not_repaired_in_dotenv(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            path = make_root(root)
            path.write_text(VALID_OLLAMA, encoding="utf-8")
            manager = ConfigurationManager(
                ExecutionContext(repo_root=root), environ={"QUEUE_ENABLED": "true"}
            )
            inspection = manager.inspect_effective_environment()
            self.assertIs(inspection.facts.queue_enabled, True)
            preview = manager.preview(ConfigurationRequest(queue_enabled=False))
            self.assertTrue(preview.blocked)
            self.assertEqual(preview.error_code, "config.process_environment_conflict")
            self.assertIn("QUEUE_ENABLED=false", path.read_text(encoding="utf-8"))

    @unittest.skipUnless(
        os.name == "posix" and hasattr(os, "fchmod"),
        "real configuration writes require POSIX descriptor permissions",
    )
    def test_legacy_local_configuration_gets_explicit_queue_repair_plan(self) -> None:
        from test_installation_planner import report

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            path = make_root(root)
            add_repository_requirements(root)
            path.write_text(
                VALID_OLLAMA.replace("QUEUE_ENABLED=false\n", ""), encoding="utf-8"
            )
            manager = ConfigurationManager(ExecutionContext(repo_root=root), environ={})
            inspection = manager.inspect()
            self.assertFalse(inspection.facts.queue_enabled_present)
            planning = plan_installation(
                report(
                    {
                        "config.env": Status.PASS,
                        "config.required": Status.PASS,
                        "config.provider": Status.PASS,
                    }
                ),
                root,
                PlannerOptions(
                    configuration=inspection.facts,
                    widget_bundle_present=True,
                    bootstrap_ready=True,
                ),
            )
            actions = {item.action_id: item for item in planning.plan.actions}
            self.assertIn("config.configure", actions)
            self.assertEqual(
                actions["config.configure"].description_params["queue_enabled"], "false"
            )
            self.assertEqual(
                path.read_text(encoding="utf-8"),
                VALID_OLLAMA.replace("QUEUE_ENABLED=false\n", ""),
            )
            from setup_cli.wizard_orchestrator import _configuration_request

            preview = manager.preview(_configuration_request(planning))
            authorization = authorization_for_plan(planning, manager.context, preview)
            for action in planning.plan.actions:
                if action.action_id.startswith("config."):
                    written = manager.execute_action(
                        action, preview, planning, authorization
                    )
                    self.assertTrue(
                        written.success, (action.action_id, written.error_code)
                    )
            self.assertIn("QUEUE_ENABLED=false", path.read_text(encoding="utf-8"))

    def test_custom_model_change_keeps_queue_repair_choice_and_final_gate(self):
        from setup_cli.wizard_orchestrator import _configuration_request
        from test_installation_planner import report

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            path = make_root(root)
            add_repository_requirements(root)
            path.write_text(
                VALID_OLLAMA.replace("QUEUE_ENABLED=false\n", ""),
                encoding="utf-8",
            )
            context = ExecutionContext(repo_root=root)
            manager = ConfigurationManager(context, environ={})
            facts = manager.inspect().facts

            planning_by_consent = {}
            for consent in (False, True):
                with self.subTest(queue_repair_consent=consent):
                    planning = plan_installation(
                        report(),
                        root,
                        PlannerOptions(
                            mode=SetupMode.CUSTOM,
                            configuration=facts,
                            configure_model_selection=True,
                            selected_chat_model="approved-chat-change",
                            configure_missing_settings=consent,
                            widget_bundle_present=True,
                            bootstrap_ready=True,
                        ),
                    )
                    self.assertTrue(planning.is_executable, planning.blocking_issues)
                    action = next(
                        item
                        for item in planning.plan.actions
                        if item.action_id == "config.models.configure"
                    )
                    if consent:
                        self.assertEqual(
                            action.description_params["queue_enabled"], "false"
                        )
                    else:
                        self.assertNotIn("queue_enabled", action.description_params)
                    preview = manager.preview(_configuration_request(planning))
                    self.assertFalse(preview.blocked, preview.error_code)
                    self.assertTrue(manager.preview_matches_plan(planning, preview))
                    planning_by_consent[consent] = (planning, action, preview)

            planning, action, preview = planning_by_consent[True]
            authorization = authorization_for_plan(planning, context, preview)
            denied = replace(
                authorization,
                individually_confirmed_action_ids=frozenset(
                    item
                    for item in authorization.individually_confirmed_action_ids
                    if item != action.action_id
                ),
            )
            result = manager.execute_action(action, preview, planning, denied)
            self.assertFalse(result.success)
            self.assertEqual(result.error_code, "config.authorization_invalid")
            self.assertNotIn("QUEUE_ENABLED=", path.read_text(encoding="utf-8"))

    def test_planner_dimension_target_matches_manager_preview(self) -> None:
        from tools.setup_cli.tests.test_installation_planner import report

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            make_root(root)
            add_repository_requirements(root)
            manager = ConfigurationManager(ExecutionContext(repo_root=root), environ={})
            facts = manager.inspect().facts
            preview = manager.preview(
                ConfigurationRequest(
                    embedding_model="custom-embed:v1",
                    embedding_dimension=1024,
                )
            )
            planning = plan_installation(
                report(
                    {
                        "config.env": Status.WARNING,
                        "config.required": Status.FAIL,
                        "config.provider": Status.WARNING,
                    }
                ),
                root,
                PlannerOptions(
                    configuration=facts,
                    configure_missing_settings=True,
                    selected_embedding_model="custom-embed:v1",
                    selected_embedding_dimension=1024,
                    bootstrap_ready=True,
                    widget_bundle_present=True,
                ),
            )
            self.assertTrue(planning.is_executable)
            action = next(
                action
                for action in planning.plan.actions
                if action.action_id == "config.configure"
            )
            preview_values = {change.key: change.value for change in preview.changes}
            self.assertEqual(
                action.description_params["embedding_model"],
                preview_values["DEFAULT_EMBEDDING_MODEL"],
            )
            self.assertEqual(
                action.description_params["embedding_dimension"],
                preview_values["EMBEDDING_DIMENSIONS"],
            )

    def test_reuse_requires_planner_target_and_noop_is_byte_stable(self) -> None:
        from test_installation_planner import report

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            env_path = make_root(root)
            add_repository_requirements(root)
            env_path.write_text(VALID_OLLAMA, encoding="utf-8")
            context = ExecutionContext(repo_root=root)
            manager = ConfigurationManager(context, environ={})
            facts = manager.inspect().facts
            planning = plan_installation(
                report(),
                root,
                PlannerOptions(
                    configuration=facts,
                    widget_bundle_present=True,
                    bootstrap_ready=True,
                ),
            )
            self.assertTrue(planning.is_executable, planning.blocking_issues)
            reuse = next(
                action
                for action in planning.plan.actions
                if action.action_id == "config.reuse"
            )
            preview = manager.preview(ConfigurationRequest(queue_enabled=False))
            auth = authorization_for_plan(planning, context, preview)
            before = (
                env_path.read_bytes(),
                env_path.stat().st_mtime_ns,
                env_path.stat().st_mode,
            )
            result = manager.execute_action(reuse, preview, planning, auth)
            self.assertTrue(result.success, result.error_code)
            after = (
                env_path.read_bytes(),
                env_path.stat().st_mtime_ns,
                env_path.stat().st_mode,
            )
            self.assertEqual(before, after)

            env_path.write_text(
                VALID_OLLAMA.replace(
                    "DEFAULT_CHAT_MODEL=llama3", "DEFAULT_CHAT_MODEL=other-chat"
                ),
                encoding="utf-8",
            )
            other_manager = ConfigurationManager(context, environ={})
            other_preview = other_manager.preview()
            other_auth = authorization_for_plan(planning, context, other_preview)
            rejected = other_manager.execute_action(
                reuse, other_preview, planning, other_auth
            )
            self.assertFalse(rejected.success)

    def test_configuration_write_fails_closed_without_fchmod_capability(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            env_path = make_root(root)
            manager = ConfigurationManager(ExecutionContext(repo_root=root), environ={})
            preview = manager.preview()
            action = config_action(preview)
            planning = planning_for_actions(manager, (action,))
            authorization = authorization_for_plan(planning, manager.context, preview)
            real_os = os

            class NoFchmod:
                name = "posix"

                def __getattr__(self, name):
                    if name == "fchmod":
                        raise AttributeError(name)
                    return getattr(real_os, name)

            with patch.object(configuration_module, "os", NoFchmod()):
                result = manager.execute_action(
                    action, preview, planning, authorization
                )

            self.assertFalse(result.success)
            self.assertEqual(result.error_code, "config.platform_unsupported")
            self.assertFalse(env_path.exists())
            self.assertEqual(list(env_path.parent.glob(".env.setup-*")), [])

    @unittest.skipUnless(
        os.name == "posix" and hasattr(os, "fchmod"),
        "atomic configuration writes require POSIX descriptor permission semantics",
    )
    def test_real_planner_executor_configuration_change_sets(self) -> None:
        from unittest.mock import patch

        from setup_cli.installation.executor import execute_installation
        from test_installation_planner import report

        from tools.setup_cli.tests.test_installation_executor import FakeInstaller

        cases = (
            ("chat-only", "other-chat", None, None, False),
            ("embedding-only", None, "other-embed:v1", 768, False),
            ("dimension-only", None, None, 1024, False),
            ("model-and-dimension", None, "other-embed:v2", 1024, False),
            ("model-same-dimension", None, "other-embed:v3", 768, False),
            ("verify-mismatch", "target-chat", None, None, True),
        )
        for label, chat, embedding, dimension, inject_mismatch in cases:
            with self.subTest(label=label), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                env_path = make_root(root)
                add_repository_requirements(root)
                env_path.write_text(VALID_OLLAMA, encoding="utf-8")
                context = ExecutionContext(repo_root=root)
                manager = ConfigurationManager(context, environ={})
                inspection = manager.inspect()
                options = PlannerOptions(
                    configuration=inspection.facts,
                    widget_bundle_present=True,
                    bootstrap_ready=True,
                    configure_model_selection=chat is not None or embedding is not None,
                    selected_chat_model=chat,
                    selected_embedding_model=embedding,
                    selected_embedding_dimension=dimension,
                    embedding_change_confirmed=dimension is not None,
                )
                planning = plan_installation(report(), root, options)
                self.assertTrue(planning.is_executable, planning.blocking_issues)
                config_actions = [
                    action
                    for action in planning.plan.actions
                    if action.action_type == ActionType.CONFIGURE
                ]
                self.assertEqual(len(config_actions), 1)
                configure = config_actions[0]
                preview = manager.preview(
                    ConfigurationRequest(
                        chat_model=configure.description_params["chat_model"],
                        embedding_model=configure.description_params["embedding_model"],
                        embedding_dimension=int(
                            configure.description_params["embedding_dimension"]
                        ),
                        ollama_base_url=configure.description_params["ollama_base_url"],
                        queue_enabled=configure.description_params.get("queue_enabled")
                        == "true",
                    )
                )
                authorization = authorization_for_plan(planning, context, preview)

                class Installer(FakeInstaller):
                    def execute(
                        self,
                        action,
                        execution_context,
                        _inject_mismatch=inject_mismatch,
                        _env_path=env_path,
                        _configure=configure,
                        _manager=manager,
                        _preview=preview,
                        _planning=planning,
                        _authorization=authorization,
                        **kwargs,
                    ):
                        if (
                            _inject_mismatch
                            and action.action_id == "config.models.verify"
                        ):
                            _env_path.write_text(
                                _env_path.read_text(encoding="utf-8").replace(
                                    "DEFAULT_CHAT_MODEL=target-chat",
                                    "DEFAULT_CHAT_MODEL=external-chat",
                                ),
                                encoding="utf-8",
                            )
                        if action.action_id == "installation.verify":
                            prior = {
                                item.action_id: item for item in kwargs["prior_results"]
                            }
                            target = _configure.description_params
                            endpoint = target["ollama_base_url"]
                            service = prior.get("ollama.service.verify")
                            service_valid = service is not None and any(
                                evidence.check_id == "ollama.service"
                                and evidence.outcome == ConditionOutcome.PRESENT
                                and evidence.service_endpoint == endpoint
                                for evidence in service.condition_evidence
                            )
                            models_valid = all(
                                (result := prior.get(f"model.{label}.final_verify"))
                                is not None
                                and any(
                                    evidence.check_id == check_id
                                    and evidence.outcome == ConditionOutcome.PRESENT
                                    and evidence.model_name == target[field]
                                    and evidence.service_endpoint == endpoint
                                    for evidence in result.condition_evidence
                                )
                                for label, check_id, field in (
                                    ("chat", "ollama.chat_model", "chat_model"),
                                    (
                                        "embedding",
                                        "ollama.embedding_model",
                                        "embedding_model",
                                    ),
                                )
                            )
                            config_valid = (
                                prior.get("config.models.verify") is not None
                                and prior["config.models.verify"].status
                                == ActionStatus.SUCCESS
                            )
                            verified = set().union(
                                *(
                                    set(item.satisfied_verification_ids)
                                    for item in prior.values()
                                )
                            )
                            if (
                                service_valid
                                and models_valid
                                and config_valid
                                and {"widget.bundle", "embedding.dimension"} <= verified
                            ):
                                return ActionResult(
                                    action.action_id,
                                    ActionStatus.SUCCESS,
                                    "test.final_verified",
                                    satisfied_check_ids=action.check_ids,
                                    satisfied_verification_ids=action.verification_ids,
                                )
                            return ActionResult(
                                action.action_id,
                                ActionStatus.FAILED,
                                "test.final_missing",
                            )
                        if action.action_id.startswith("config."):
                            return _manager.execute_action(
                                action, _preview, _planning, _authorization
                            ).to_action_result(action)
                        return super().execute(action, execution_context, **kwargs)

                original = env_path.read_text(encoding="utf-8")
                adapter = Installer()
                with (
                    patch(
                        "setup_cli.installation.executor.platform.system",
                        return_value="Darwin",
                    ),
                    patch(
                        "setup_cli.installation.executor.platform.machine",
                        return_value="arm64",
                    ),
                ):
                    result = execute_installation(
                        planning, context, adapter, authorization
                    )
                if inject_mismatch:
                    by_id = {item.action_id: item for item in result.action_results}
                    self.assertEqual(result.status.value, "failed")
                    self.assertEqual(
                        by_id["config.models.verify"].status, ActionStatus.FAILED
                    )
                    self.assertEqual(
                        by_id["ollama.service.verify"].status, ActionStatus.BLOCKED
                    )
                    self.assertNotIn("ollama.service.verify", adapter.calls)
                    continue
                self.assertEqual(
                    result.status.value,
                    "success",
                    (
                        label,
                        [
                            (item.action_id, item.status.value, item.error_code)
                            for item in result.action_results
                        ],
                    ),
                )
                self.assertTrue(result.installation_ready)
                updated = manager.inspect().facts
                self.assertEqual(
                    updated.chat_model,
                    chat or "llama3",
                )
                self.assertEqual(
                    updated.embedding_model,
                    embedding or "nomic-embed-text",
                )
                self.assertEqual(updated.embedding_dimension, dimension or 768)
                if label == "chat-only":
                    self.assertIn("DEFAULT_EMBEDDING_MODEL=nomic-embed-text", original)

    def test_partial_ollama_provider_facts_are_repairable_and_plannable(self) -> None:
        from test_installation_planner import report

        for provider_key in (
            "DEFAULT_CHAT_PROVIDER",
            "DEFAULT_EMBEDDING_PROVIDER",
        ):
            with (
                self.subTest(provider=provider_key),
                tempfile.TemporaryDirectory() as temporary,
            ):
                root = Path(temporary)
                env_path = make_root(root)
                env_path.write_text(f"{provider_key}=ollama\nKEEP_SETTING=yes\n")
                add_repository_requirements(root)
                inspection = ConfigurationManager(
                    ExecutionContext(repo_root=root), environ={}
                ).inspect()
                self.assertEqual(inspection.state, ConfigState.INCOMPLETE)
                self.assertEqual(inspection.facts.state, ConfigurationState.INCOMPLETE)
                planning = plan_installation(
                    report(
                        {
                            "config.env": Status.WARNING,
                            "config.required": Status.FAIL,
                            "config.provider": Status.WARNING,
                        }
                    ),
                    root,
                    PlannerOptions(
                        configuration=inspection.facts,
                        configure_missing_settings=True,
                        widget_bundle_present=True,
                        bootstrap_ready=True,
                    ),
                )
                self.assertTrue(planning.is_executable, planning.blocking_issues)
                self.assertIn(
                    "config.configure",
                    {item.action_id for item in planning.plan.actions},
                )
                actions = {item.action_id: item for item in planning.plan.actions}
                self.assertTrue(inspection.config_exists)
                self.assertIn("config.configure.backup", actions)
                self.assertIn(
                    "config.configure.backup",
                    actions["config.configure"].depends_on,
                )

    def test_empty_jwt_is_distinct_from_missing_and_planner_generates(self) -> None:
        from test_installation_planner import report

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            make_root(root)
            add_repository_requirements(root)
            path = root / "apps" / "api" / ".env"
            path.write_text("JWT_SECRET=\n", encoding="utf-8")
            facts = (
                ConfigurationManager(ExecutionContext(repo_root=root), environ={})
                .inspect()
                .facts
            )
            self.assertTrue(facts.jwt_secret_present)
            self.assertTrue(facts.jwt_secret_empty)
            plan = plan_installation(
                report(
                    {
                        "config.env": Status.WARNING,
                        "config.required": Status.FAIL,
                        "config.provider": Status.WARNING,
                    }
                ),
                root,
                PlannerOptions(
                    configuration=facts,
                    configure_missing_settings=True,
                    widget_bundle_present=True,
                    bootstrap_ready=True,
                ),
            )
            action = next(
                item
                for item in plan.plan.actions
                if item.action_id == "config.configure"
            )
            self.assertEqual(action.description_params["jwt_action"], "generate")
            self.assertTrue(plan.is_executable, plan.blocking_issues)

    @unittest.skipUnless(
        os.name == "posix" and hasattr(os, "fchmod"),
        "atomic configuration writes require POSIX descriptor permission semantics",
    )
    def test_existing_empty_env_is_backed_up_by_true_planner_executor_path(
        self,
    ) -> None:
        from unittest.mock import patch

        from setup_cli.installation.executor import execute_installation
        from test_installation_executor import FakeInstaller
        from test_installation_planner import report

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            api_dir = root / "apps" / "api"
            api_dir.mkdir(parents=True)
            (api_dir / ".env").write_text("# existing empty config\n", encoding="utf-8")
            add_repository_requirements(root)
            context = ExecutionContext(repo_root=root)
            manager = ConfigurationManager(context, environ={})
            inspection = manager.inspect()
            self.assertEqual(inspection.state, ConfigState.MISSING)
            self.assertTrue(inspection.config_exists)
            planning = plan_installation(
                report(
                    {
                        "config.env": Status.WARNING,
                        "config.required": Status.FAIL,
                        "config.provider": Status.WARNING,
                    }
                ),
                root,
                PlannerOptions(
                    configuration=inspection.facts,
                    configure_missing_settings=True,
                    widget_bundle_present=True,
                    bootstrap_ready=True,
                ),
            )
            self.assertTrue(planning.is_executable, planning.blocking_issues)
            actions = {item.action_id: item for item in planning.plan.actions}
            self.assertIn("config.configure.backup", actions)
            self.assertIn(
                "config.configure.backup", actions["config.configure"].depends_on
            )
            configure = actions["config.configure"]
            preview = manager.preview(
                ConfigurationRequest(
                    chat_model=configure.description_params["chat_model"],
                    embedding_model=configure.description_params["embedding_model"],
                    embedding_dimension=int(
                        configure.description_params["embedding_dimension"]
                    ),
                    ollama_base_url=configure.description_params["ollama_base_url"],
                    queue_enabled=configure.description_params.get("queue_enabled")
                    == "true",
                )
            )
            authorization = authorization_for_plan(planning, context, preview)

            class Installer(FakeInstaller):
                def execute(self, action, execution_context, **kwargs):
                    if action.action_id.startswith("config."):
                        result = manager.execute_action(
                            action, preview, planning, authorization
                        )
                        return result.to_action_result(action)
                    return super().execute(action, execution_context, **kwargs)

            with (
                patch(
                    "setup_cli.installation.executor.platform.system",
                    return_value="Darwin",
                ),
                patch(
                    "setup_cli.installation.executor.platform.machine",
                    return_value="arm64",
                ),
            ):
                result = execute_installation(
                    planning, context, Installer(), authorization
                )
            by_id = {item.action_id: item for item in result.action_results}
            self.assertEqual(result.status.value, "success", result)
            self.assertEqual(by_id["config.configure.backup"].status.value, "success")
            self.assertEqual(by_id["config.configure"].status.value, "success")
            backup_files = list((root / ".setup" / "backups").glob("*.bak"))
            self.assertEqual(len(backup_files), 1)
            self.assertEqual(backup_files[0].read_text(), "# existing empty config\n")

    def test_shared_dotenv_semantics_and_environment_precedence(self) -> None:
        parsed = parse_env_text(
            "export EMPTY=\nVALUE=${EMPTY:-fallback}\nHASH=#literal\nQUOTED='a # b'\n",
            {"EMPTY": "process", "VALUE": "override"},
        )
        self.assertEqual(parsed["EMPTY"], "process")
        self.assertEqual(parsed["VALUE"], "override")
        self.assertEqual(parsed["HASH"], "#literal")
        self.assertEqual(parsed["QUOTED"], "a # b")

    @unittest.skipUnless(
        os.name == "posix" and hasattr(os, "fchmod"),
        "atomic configuration writes require POSIX descriptor permission semantics",
    )
    def test_missing_configuration_preview_is_read_only_and_apply_generates_secret(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            env_path = make_root(root)
            manager = ConfigurationManager(ExecutionContext(repo_root=root), environ={})
            before = set(root.rglob("*"))
            preview = manager.preview()
            self.assertEqual(manager.inspect().state, ConfigState.MISSING)
            self.assertFalse(preview.blocked)
            self.assertEqual(preview.secret_action, SecretAction.GENERATE)
            self.assertNotIn("synthetic-secret", repr(preview))
            self.assertNotIn("synthetic-secret", repr(asdict(preview)))
            self.assertNotIn("raw", asdict(preview))
            self.assertEqual(set(root.rglob("*")), before)
            action = config_action(preview)
            result = authorized_call(manager, preview, action)
            self.assertTrue(result.success, result.error_code)
            text = env_path.read_text()
            self.assertIn("DEFAULT_CHAT_MODEL=qwen3.5:4b", text)
            secret = next(
                line.split("=", 1)[1]
                for line in text.splitlines()
                if line.startswith("JWT_SECRET=")
            )
            self.assertEqual(len(secret), 64)
            self.assertEqual(env_path.stat().st_mode & 0o777, 0o600)
            self.assertNotIn(secret, repr(result))

    def test_invalid_jwt_replacement_requires_explicit_preview_and_authorization(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            path = make_root(root)
            path.write_text(
                VALID_OLLAMA.replace(
                    "synthetic-secret-value-that-is-at-least-32-chars", "short"
                )
            )
            manager = ConfigurationManager(ExecutionContext(repo_root=root), environ={})
            self.assertTrue(manager.preview().blocked)
            preview = manager.preview(ConfigurationRequest(replace_invalid_jwt=True))
            self.assertFalse(preview.blocked)
            self.assertEqual(preview.secret_action, SecretAction.REPLACE)
            action = config_action(preview)
            context = manager.context
            planning = PlanningResult(
                InstallationPlan(SetupMode.QUICK, "macos-arm64", True, (action,)),
                repo_root=root,
            )
            authorization = ExecutionAuthorization(
                planning_fingerprint(planning, context),
                False,
                frozenset({action.action_id}),
                frozenset({(action.action_id, preview.snapshot_id)}),
            )
            with patch(
                "setup_cli.installation.configuration.secrets.token_hex"
            ) as token:
                result = manager.execute_action(
                    action, preview, planning, authorization
                )
            self.assertFalse(result.success)
            token.assert_not_called()
            self.assertIn("JWT_SECRET=short", path.read_text())

    def test_invalid_process_jwt_cannot_be_replaced_in_shadowed_file(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            path = make_root(root)
            path.write_text(VALID_OLLAMA)
            manager = ConfigurationManager(
                ExecutionContext(repo_root=root), environ={"JWT_SECRET": "short"}
            )
            preview = manager.preview(ConfigurationRequest(replace_invalid_jwt=True))
            self.assertTrue(preview.blocked)
            self.assertEqual(preview.error_code, "config.process_environment_conflict")

    def test_unbound_backup_result_cannot_be_relabelled_as_verify(self) -> None:
        from setup_cli.installation.configuration import ConfigurationWriteResult

        verify = setup_action("config.configure.verify", ActionType.VERIFY, {"x": "y"})
        result = ConfigurationWriteResult(True).to_action_result(verify)
        self.assertEqual(result.status.value, "failed")
        self.assertFalse(result.satisfied_check_ids)

    def test_full_plan_and_verify_must_match_authorized_configuration_target(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            path = make_root(root)
            manager = ConfigurationManager(ExecutionContext(repo_root=root), environ={})
            preview = manager.preview()
            configure = config_action(preview)
            planning = planning_for_actions(manager, (configure,))
            authorization = authorization_for_plan(planning, manager.context, preview)
            result = manager.execute_action(configure, preview, planning, authorization)
            self.assertTrue(result.success, result.error_code)
            self.assertTrue(path.is_file())

            changed = path.read_text().replace(
                "DEFAULT_CHAT_MODEL=qwen3.5:4b", "DEFAULT_CHAT_MODEL=different-valid-model"
            )
            path.write_text(changed)
            verifier = next(
                action
                for action in planning.plan.actions
                if action.action_id == "config.configure.verify"
            )
            result = manager.execute_action(verifier, preview, planning, authorization)
            self.assertFalse(result.success)
            self.assertEqual(result.error_code, "config.invalid")
            self.assertFalse(result.to_action_result(verifier).satisfied_check_ids)

    def test_incomplete_external_configuration_plan_is_rejected_before_write(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            path = make_root(root)
            manager = ConfigurationManager(ExecutionContext(repo_root=root), environ={})
            preview = manager.preview()
            action = config_action(preview)
            planning = PlanningResult(
                InstallationPlan(SetupMode.QUICK, "macos-arm64", True, (action,)),
                repo_root=root,
            )
            authorization = ExecutionAuthorization(
                planning_fingerprint(planning, manager.context),
                True,
                frozenset({action.action_id}),
                frozenset({(action.action_id, preview.snapshot_id)}),
            )
            result = manager.execute_action(action, preview, planning, authorization)
            self.assertFalse(result.success)
            self.assertEqual(result.error_code, "config.preview_plan_mismatch")
            self.assertFalse(path.exists())

    def test_preview_tampering_and_snapshot_substitution_are_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            make_root(root)
            manager = ConfigurationManager(ExecutionContext(repo_root=root), environ={})
            first = manager.preview()
            second = manager.preview()
            action = config_action(first)
            context = manager.context
            planning = planning_for_actions(manager, (action,))
            authorization = ExecutionAuthorization(
                planning_fingerprint(planning, context),
                True,
                frozenset({action.action_id}),
                frozenset({(action.action_id, first.snapshot_id)}),
            )

            changed_secret = replace(first, secret_action=SecretAction.PRESERVE)
            result = manager.execute_action(
                action, changed_secret, planning, authorization
            )
            self.assertFalse(result.success)
            self.assertEqual(result.error_code, "config.preview_expired")

            changed_changes = replace(first, changes=())
            result = manager.execute_action(
                action, changed_changes, planning, authorization
            )
            self.assertFalse(result.success)
            self.assertEqual(result.error_code, "config.preview_expired")

            substituted = replace(first, snapshot_id=second.snapshot_id)
            result = manager.execute_action(
                action, substituted, planning, authorization
            )
            self.assertFalse(result.success)
            self.assertEqual(result.error_code, "config.authorization_invalid")
            self.assertFalse(manager.config_path.exists())

    def test_empty_and_unrelated_env_files_are_missing_not_provider_selection(
        self,
    ) -> None:
        for contents in ("", "# comment only\n", "UNRELATED=value\n"):
            with (
                self.subTest(contents=contents),
                tempfile.TemporaryDirectory() as temporary,
            ):
                root = Path(temporary)
                path = make_root(root)
                path.write_text(contents)
                manager = ConfigurationManager(
                    ExecutionContext(repo_root=root), environ={}
                )
                inspection = manager.inspect()
                self.assertEqual(inspection.state, ConfigState.MISSING)
                self.assertTrue(inspection.config_exists)
                self.assertEqual(inspection.facts.state, ConfigurationState.MISSING)
                preview = manager.preview()
                self.assertFalse(preview.blocked)
                self.assertTrue(
                    all(change.kind != ChangeKind.MODIFY for change in preview.changes)
                )

    def test_dotenv_editing_blocks_unclosed_quotes_and_duplicate_managed_keys(
        self,
    ) -> None:
        cases = (
            'DEFAULT_CHAT_MODEL="unterminated\nJWT_SECRET=synthetic-not-a-secret-value\n',
            VALID_OLLAMA + "default_chat_model=shadowed\n",
        )
        for contents in cases:
            with (
                self.subTest(contents=contents[:25]),
                tempfile.TemporaryDirectory() as temporary,
            ):
                root = Path(temporary)
                path = make_root(root)
                path.write_text(contents)
                manager = ConfigurationManager(
                    ExecutionContext(repo_root=root), environ={}
                )
                inspection = manager.inspect()
                self.assertIn(
                    inspection.state, {ConfigState.INVALID, ConfigState.ERROR}
                )
                self.assertTrue(manager.preview().blocked)
                self.assertEqual(path.read_text(), contents)

    def test_multiline_unmanaged_value_does_not_create_fake_managed_field(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            path = make_root(root)
            contents = (
                VALID_OLLAMA
                + "MULTILINE='before\nDEFAULT_CHAT_MODEL=not-a-key\nafter'\n"
            )
            path.write_text(contents)
            manager = ConfigurationManager(ExecutionContext(repo_root=root), environ={})
            preview = manager.preview(ConfigurationRequest(chat_model="new-chat"))
            self.assertFalse(preview.blocked, preview.error_code)
            self.assertTrue(
                all(change.key != "MULTILINE" for change in preview.changes)
            )

    def test_unmanaged_interpolation_change_blocks_preview(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            path = make_root(root)
            path.write_text(VALID_OLLAMA + "UNMANAGED=${DEFAULT_CHAT_MODEL}\n")
            manager = ConfigurationManager(ExecutionContext(repo_root=root), environ={})
            preview = manager.preview(ConfigurationRequest(chat_model="new-chat"))
            self.assertTrue(preview.blocked)
            self.assertEqual(preview.error_code, "config.interpolation_conflict")

    def test_unknown_existing_dimension_is_not_assigned_to_default_model(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            path = make_root(root)
            path.write_text("EMBEDDING_DIMENSIONS=1536\n")
            manager = ConfigurationManager(ExecutionContext(repo_root=root), environ={})
            inspection = manager.inspect()
            self.assertEqual(inspection.state, ConfigState.INCOMPLETE)
            preview = manager.preview()
            self.assertTrue(preview.blocked)
            self.assertEqual(
                preview.error_code, "config.embedding_dimension_choice_required"
            )

    def test_valid_custom_configuration_is_preserved_without_rewrite_or_backup(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            path = make_root(root)
            contents = (
                VALID_OLLAMA.replace("llama3", "custom/chat:v2")
                .replace("nomic-embed-text", "custom/embed:v4")
                .replace("EMBEDDING_DIMENSIONS=768", "EMBEDDING_DIMENSIONS=1024")
                .replace("http://localhost:11434", "http://127.0.0.1:11435")
            )
            path.write_text(contents)
            manager = ConfigurationManager(ExecutionContext(repo_root=root), environ={})
            inspection = manager.inspect()
            self.assertEqual(inspection.state, ConfigState.VALID)
            self.assertEqual(inspection.facts.embedding_dimension, 1024)
            self.assertEqual(inspection.facts.embedding_model, "custom/embed:v4")
            preview = manager.preview()
            self.assertFalse(preview.blocked)
            self.assertTrue(
                all(change.kind == ChangeKind.PRESERVE for change in preview.changes)
            )
            before_metadata = (
                path.stat().st_mtime_ns,
                path.stat().st_mode & 0o777,
            )
            action = config_action(preview)
            result = authorized_call(manager, preview, action)
            self.assertTrue(result.success)
            self.assertEqual(path.read_text(), contents)
            self.assertEqual(
                (
                    path.stat().st_mtime_ns,
                    path.stat().st_mode & 0o777,
                ),
                before_metadata,
            )
            self.assertFalse((root / ".setup").exists())

    @unittest.skipUnless(
        os.name == "posix" and hasattr(os, "fchmod"),
        "atomic configuration writes require POSIX descriptor permission semantics",
    )
    def test_jwt_interpolation_side_effect_blocks_configure_before_replace(
        self,
    ) -> None:
        from unittest.mock import patch

        from setup_cli.installation.executor import execute_installation
        from test_installation_executor import FakeInstaller
        from test_installation_planner import report

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            env_path = make_root(root)
            add_repository_requirements(root)
            original = (
                "DEFAULT_CHAT_PROVIDER=ollama\n"
                "DEFAULT_CHAT_MODEL=llama3\n"
                "DEFAULT_EMBEDDING_PROVIDER=ollama\n"
                "DEFAULT_EMBEDDING_MODEL=nomic-embed-text\n"
                "EMBEDDING_DIMENSIONS=768\n"
                "OLLAMA_BASE_URL=http://localhost:11434\n"
                "JWT_SECRET=\n"
                "UNMANAGED_JWT_REFERENCE=${JWT_SECRET}\n"
            )
            env_path.write_text(original, encoding="utf-8")
            context = ExecutionContext(repo_root=root)
            manager = ConfigurationManager(context, environ={})
            inspection = manager.inspect()
            self.assertEqual(inspection.state, ConfigState.INCOMPLETE)
            planning = plan_installation(
                report(
                    {
                        "config.env": Status.WARNING,
                        "config.required": Status.FAIL,
                        "config.provider": Status.WARNING,
                    }
                ),
                root,
                PlannerOptions(
                    configuration=inspection.facts,
                    configure_missing_settings=True,
                    widget_bundle_present=True,
                    bootstrap_ready=True,
                ),
            )
            self.assertTrue(planning.is_executable, planning.blocking_issues)
            configure = next(
                action
                for action in planning.plan.actions
                if action.action_id == "config.configure"
            )
            preview = manager.preview()
            self.assertEqual(preview.secret_action, SecretAction.GENERATE)
            authorization = authorization_for_plan(planning, context, preview)

            from setup_cli.installation.macos import MacOSInstallerAdapter

            macos = MacOSInstallerAdapter(
                configuration_manager=manager,
                configuration_preview=preview,
                planning_result=planning,
                authorization=authorization,
            )

            class Installer(FakeInstaller):
                def validate_execution_binding(
                    self, current_plan, current_context, current_authorization
                ):
                    return macos.validate_execution_binding(
                        current_plan, current_context, current_authorization
                    )

                def execute(self, action, execution_context, **kwargs):
                    if action.action_id.startswith("config."):
                        return macos.execute(
                            action,
                            execution_context,
                            cancellation=kwargs["cancellation"],
                            prior_results=kwargs["prior_results"],
                            owned_resources=kwargs["owned_resources"],
                            register_owned_resource=kwargs["register_owned_resource"],
                            on_progress=kwargs.get("on_progress"),
                        )
                    return super().execute(action, execution_context, **kwargs)

            with (
                patch(
                    "setup_cli.installation.executor.platform.system",
                    return_value="Darwin",
                ),
                patch(
                    "setup_cli.installation.executor.platform.machine",
                    return_value="arm64",
                ),
            ):
                result = execute_installation(
                    planning, context, Installer(), authorization
                )
            by_id = {item.action_id: item for item in result.action_results}
            self.assertEqual(by_id[configure.action_id].status, ActionStatus.FAILED)
            self.assertEqual(
                by_id[configure.action_id].error_code,
                "config.interpolation_conflict",
            )
            self.assertEqual(env_path.read_text(encoding="utf-8"), original)
            self.assertNotIn("synthetic-secret", repr(result))

    def test_backup_failure_blocks_real_planner_configuration_write(self) -> None:
        from unittest.mock import patch

        from setup_cli.installation.executor import execute_installation

        from tools.setup_cli.tests.test_installation_executor import FakeInstaller
        from tools.setup_cli.tests.test_installation_planner import report

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            env_path = make_root(root)
            add_repository_requirements(root)
            original = "KEEP_SETTING=preserve\n"
            env_path.write_text(original, encoding="utf-8")
            outside = root / "outside"
            outside.mkdir()
            (root / ".setup").symlink_to(outside, target_is_directory=True)
            context = ExecutionContext(repo_root=root)
            manager = ConfigurationManager(context, environ={})
            planning = plan_installation(
                report(
                    {
                        "config.env": Status.WARNING,
                        "config.required": Status.FAIL,
                        "config.provider": Status.WARNING,
                    }
                ),
                root,
                PlannerOptions(
                    configuration=manager.inspect().facts,
                    configure_missing_settings=True,
                    widget_bundle_present=True,
                    bootstrap_ready=True,
                ),
            )
            self.assertTrue(planning.is_executable, planning.blocking_issues)
            configure = next(
                action
                for action in planning.plan.actions
                if action.action_id == "config.configure"
            )
            preview = manager.preview(
                ConfigurationRequest(
                    chat_model=configure.description_params["chat_model"],
                    embedding_model=configure.description_params["embedding_model"],
                    embedding_dimension=int(
                        configure.description_params["embedding_dimension"]
                    ),
                    ollama_base_url=configure.description_params["ollama_base_url"],
                    queue_enabled=configure.description_params.get("queue_enabled")
                    == "true",
                )
            )
            authorization = authorization_for_plan(planning, context, preview)

            class Installer(FakeInstaller):
                def execute(self, action, execution_context, **kwargs):
                    if action.action_id.startswith("config."):
                        return manager.execute_action(
                            action, preview, planning, authorization
                        ).to_action_result(action)
                    return super().execute(action, execution_context, **kwargs)

            with (
                patch(
                    "setup_cli.installation.executor.platform.system",
                    return_value="Darwin",
                ),
                patch(
                    "setup_cli.installation.executor.platform.machine",
                    return_value="arm64",
                ),
            ):
                result = execute_installation(
                    planning, context, Installer(), authorization
                )
            by_id = {item.action_id: item for item in result.action_results}
            self.assertEqual(result.status.value, "failed")
            self.assertEqual(
                by_id["config.configure.backup"].status, ActionStatus.FAILED
            )
            self.assertEqual(
                by_id["config.configure.backup"].error_code, "config.backup_failed"
            )
            self.assertEqual(by_id["config.configure"].status, ActionStatus.BLOCKED)
            self.assertEqual(env_path.read_text(encoding="utf-8"), original)
            self.assertEqual(list(outside.iterdir()), [])

    @unittest.skipUnless(
        os.name == "posix" and hasattr(os, "fchmod"),
        "atomic configuration writes require POSIX descriptor permission semantics",
    )
    def test_existing_modification_requires_snapshot_backup_and_preserves_comments(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            path = make_root(root)
            original = VALID_OLLAMA.replace(
                "DEFAULT_CHAT_MODEL=llama3", "DEFAULT_CHAT_MODEL=llama3 # keep note"
            )
            path.write_text(original)
            manager = ConfigurationManager(ExecutionContext(repo_root=root), environ={})
            preview = manager.preview(ConfigurationRequest(chat_model="new-chat-model"))
            configure = config_action(preview)
            backup_action = setup_action(
                "config.backup", ActionType.BACKUP, configure.description_params
            )
            configure = setup_action(
                "config.configure",
                ActionType.CONFIGURE,
                configure.description_params,
                ("config.backup",),
                ("config.env", "config.required", "config.provider"),
            )
            plan_actions = (backup_action, configure)
            failed_preview = manager.preview(
                ConfigurationRequest(chat_model="new-chat-model")
            )
            failed_result = authorized_call(
                manager, failed_preview, configure, plan_actions
            )
            self.assertFalse(failed_result.success)
            self.assertEqual(failed_result.error_code, "config.backup_required")
            backup = authorized_call(manager, preview, backup_action, plan_actions)
            self.assertTrue(backup.success, backup.error_code)
            backups = list((root / ".setup" / "backups").glob("*.bak"))
            self.assertEqual(len(backups), 1)
            self.assertEqual(backups[0].read_text(), original)
            self.assertEqual(
                (root / ".setup" / "backups").stat().st_mode & 0o777, 0o700
            )
            self.assertEqual(backups[0].stat().st_mode & 0o777, 0o600)
            result = authorized_call(manager, preview, configure, plan_actions)
            self.assertTrue(result.success)
            self.assertIn(
                "DEFAULT_CHAT_MODEL=new-chat-model # keep note", path.read_text()
            )
            self.assertIn("UNRELATED_SETTING=keep-me", path.read_text())

    def test_backup_receipt_is_revalidated_before_configure(self) -> None:
        for tamper in ("delete", "modify", "replace"):
            with (
                self.subTest(tamper=tamper),
                tempfile.TemporaryDirectory() as temporary,
            ):
                root = Path(temporary)
                path = make_root(root)
                path.write_text(VALID_OLLAMA)
                manager = ConfigurationManager(
                    ExecutionContext(repo_root=root), environ={}
                )
                preview = manager.preview(
                    ConfigurationRequest(chat_model="changed-chat")
                )
                params = config_action(preview).description_params
                backup = setup_action("config.backup", ActionType.BACKUP, params)
                configure = setup_action(
                    "config.configure",
                    ActionType.CONFIGURE,
                    params,
                    (backup.action_id,),
                    ("config.env", "config.required", "config.provider"),
                )
                backup = setup_action(backup.action_id, ActionType.BACKUP, params)
                actions = (backup, configure)
                result = authorized_call(manager, preview, backup, actions)
                self.assertTrue(result.success, result.error_code)
                backup_path = next((root / ".setup" / "backups").glob("*.bak"))
                if tamper == "delete":
                    backup_path.unlink()
                elif tamper == "modify":
                    backup_path.write_text("altered synthetic content")
                else:
                    replacement = backup_path.with_suffix(".replacement")
                    replacement.write_text(VALID_OLLAMA)
                    replacement.chmod(0o600)
                    replacement.replace(backup_path)
                result = authorized_call(manager, preview, configure, actions)
                self.assertFalse(result.success)
                self.assertEqual(result.error_code, "config.backup_required")
                self.assertEqual(path.read_text(), VALID_OLLAMA)

    def test_concurrent_edit_blocks_backup_and_write(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            path = make_root(root)
            path.write_text(VALID_OLLAMA)
            manager = ConfigurationManager(ExecutionContext(repo_root=root), environ={})
            preview = manager.preview(ConfigurationRequest(chat_model="changed"))
            path.write_text(VALID_OLLAMA + "# concurrent change\n")
            configure = config_action(preview)
            backup = setup_action("config.backup", ActionType.BACKUP)
            configure = setup_action(
                configure.action_id,
                ActionType.CONFIGURE,
                dict(configure.description_params),
                (backup.action_id,),
                ("config.env", "config.required", "config.provider"),
            )
            result = authorized_call(manager, preview, configure, (backup, configure))
            self.assertFalse(result.success)
            self.assertEqual(result.error_code, "config.concurrent_modification")
            self.assertIn("# concurrent change", path.read_text())

    def test_unconfirmed_or_stale_authorization_cannot_write(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            path = make_root(root)
            manager = ConfigurationManager(ExecutionContext(repo_root=root), environ={})
            preview = manager.preview()
            action = config_action(preview)
            context = manager.context
            planning = planning_for_actions(manager, (action,))
            auth = ExecutionAuthorization(
                planning_fingerprint(planning, context),
                False,
                frozenset({action.action_id}),
            )
            result = manager.execute_action(action, preview, planning, auth)
            self.assertFalse(result.success)
            self.assertEqual(result.error_code, "config.authorization_invalid")
            self.assertFalse(path.exists())

    @unittest.skipUnless(
        os.name == "posix" and hasattr(os, "fchmod"),
        "atomic configuration writes require POSIX descriptor permission semantics",
    )
    def test_replace_failure_preserves_original_and_removes_temp_file(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            path = make_root(root)
            path.write_text(VALID_OLLAMA)
            manager = ConfigurationManager(ExecutionContext(repo_root=root), environ={})
            preview = manager.preview(ConfigurationRequest(chat_model="updated"))
            backup_action = setup_action(
                "config.backup",
                ActionType.BACKUP,
                config_action(preview).description_params,
            )
            configure = setup_action(
                "config.configure",
                ActionType.CONFIGURE,
                config_action(preview).description_params,
                ("config.backup",),
                ("config.env", "config.required", "config.provider"),
            )
            actions = (backup_action, configure)
            self.assertTrue(
                authorized_call(manager, preview, backup_action, actions).success
            )
            with patch(
                "setup_cli.installation.configuration.os.replace", side_effect=OSError
            ):
                result = authorized_call(manager, preview, configure, actions)
            self.assertFalse(result.success)
            self.assertEqual(result.error_code, "config.replace_failed")
            self.assertEqual(path.read_text(), VALID_OLLAMA)
            self.assertEqual(list(path.parent.glob(".env.setup-*")), [])

    def test_existing_backup_symlink_directory_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            path = make_root(root)
            path.write_text(VALID_OLLAMA)
            manager = ConfigurationManager(ExecutionContext(repo_root=root), environ={})
            preview = manager.preview(ConfigurationRequest(chat_model="updated"))
            outside = root / "outside"
            outside.mkdir()
            (root / ".setup").symlink_to(outside, target_is_directory=True)
            configure = config_action(preview)
            backup = setup_action("config.backup", ActionType.BACKUP)
            configure = setup_action(
                configure.action_id,
                ActionType.CONFIGURE,
                dict(configure.description_params),
                (backup.action_id,),
                ("config.env", "config.required", "config.provider"),
            )
            result = authorized_call(manager, preview, backup, (backup, configure))
            self.assertFalse(result.success)
            self.assertEqual(result.error_code, "config.backup_failed")
            self.assertEqual(path.read_text(), VALID_OLLAMA)

    def test_process_environment_overrides_file_and_is_not_copied_or_exposed(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            path = make_root(root)
            path.write_text(VALID_OLLAMA)
            secret = "env-secret-synthetic-value-that-is-long-enough-123"
            env = {
                "JWT_SECRET": secret,
                "DEFAULT_CHAT_PROVIDER": "ollama",
                "DEFAULT_CHAT_MODEL": "environment-chat",
                "DEFAULT_EMBEDDING_PROVIDER": "ollama",
                "DEFAULT_EMBEDDING_MODEL": "environment-embed",
                "EMBEDDING_DIMENSIONS": "1024",
                "OLLAMA_BASE_URL": "http://localhost:11434",
            }
            manager = ConfigurationManager(
                ExecutionContext(repo_root=root), environ=env
            )
            inspection = manager.inspect()
            self.assertEqual(inspection.facts.chat_model, "environment-chat")
            self.assertTrue(inspection.facts.jwt_secret_validated)
            preview = manager.preview()
            self.assertNotIn(secret, repr(inspection))
            self.assertNotIn(secret, repr(preview))
            self.assertEqual(preview.secret_action, SecretAction.PRESERVE)
            self.assertEqual(preview.changes[1].value, "environment-chat")
            # Environment-provided credentials are not copied into a generated file.
            action = config_action(preview)
            result = authorized_call(manager, preview, action)
            self.assertTrue(result.success)
            self.assertNotIn(secret, path.read_text())

    def test_invalid_configuration_and_provider_switch_are_blocked(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            path = make_root(root)
            path.write_text(VALID_OLLAMA.replace("ollama", "unknown-provider", 1))
            manager = ConfigurationManager(ExecutionContext(repo_root=root), environ={})
            self.assertEqual(manager.inspect().state, ConfigState.INVALID)
            self.assertTrue(manager.preview().blocked)

    def test_provider_allowlists_and_api_defaults_match_settings_source(self) -> None:
        repository = Path(__file__).resolve().parents[3]
        source = (repository / "apps/api/src/config.py").read_text()
        settings = next(
            node
            for node in ast.parse(source).body
            if isinstance(node, ast.ClassDef) and node.name == "Settings"
        )
        literals: dict[str, set[str]] = {}
        defaults: dict[str, str] = {}
        field_map = {
            "default_chat_provider": "DEFAULT_CHAT_PROVIDER",
            "default_chat_model": "DEFAULT_CHAT_MODEL",
            "default_embedding_provider": "DEFAULT_EMBEDDING_PROVIDER",
            "default_embedding_model": "DEFAULT_EMBEDDING_MODEL",
            "embedding_dimensions": "EMBEDDING_DIMENSIONS",
            "ollama_base_url": "OLLAMA_BASE_URL",
            "jwt_secret": "JWT_SECRET",
        }
        for node in settings.body:
            if not isinstance(node, ast.AnnAssign) or not isinstance(
                node.target, ast.Name
            ):
                continue
            target = field_map.get(node.target.id)
            if target is None or node.value is None:
                continue
            value = ast.literal_eval(node.value)
            defaults[target] = str(value)
            if (
                isinstance(node.annotation, ast.Subscript)
                and isinstance(node.annotation.value, ast.Name)
                and node.annotation.value.id == "Literal"
            ):
                literal_node = node.annotation.slice
                values = (
                    literal_node.elts
                    if isinstance(literal_node, ast.Tuple)
                    else [literal_node]
                )
                literals[node.target.id] = {ast.literal_eval(item) for item in values}
        self.assertEqual(literals["default_chat_provider"], set(_CHAT_PROVIDERS))
        self.assertEqual(literals["default_embedding_provider"], set(_EMBED_PROVIDERS))
        self.assertEqual(defaults, _API_DEFAULTS)
        with self.assertRaises(ValueError):
            ConfigurationRequest(chat_provider="bedrock")

    def test_non_ollama_provider_is_not_silently_rewritten(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            path = make_root(root)
            contents = VALID_OLLAMA.replace(
                "DEFAULT_CHAT_PROVIDER=ollama", "DEFAULT_CHAT_PROVIDER=anthropic"
            )
            path.write_text(contents)
            manager = ConfigurationManager(ExecutionContext(repo_root=root), environ={})
            self.assertEqual(manager.inspect().facts.state.value, "valid_other")
            self.assertTrue(manager.preview().blocked)
            self.assertEqual(path.read_text(), contents)

    def test_symlink_and_hardlink_config_files_are_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            path = make_root(root)
            target = path.with_name("target.env")
            target.write_text(VALID_OLLAMA)
            path.symlink_to(target)
            manager = ConfigurationManager(ExecutionContext(repo_root=root), environ={})
            self.assertEqual(manager.inspect().state, ConfigState.UNSAFE)
            path.unlink()
            os.link(target, path)
            self.assertEqual(manager.inspect().state, ConfigState.UNSAFE)

    def test_missing_secret_is_not_generated_during_preview_or_for_valid_environment(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            path = make_root(root)
            env = {
                "JWT_SECRET": "environment-secret-synthetic-value-long-enough-123",
                "DEFAULT_CHAT_PROVIDER": "ollama",
                "DEFAULT_CHAT_MODEL": "llama3",
                "DEFAULT_EMBEDDING_PROVIDER": "ollama",
                "DEFAULT_EMBEDDING_MODEL": "nomic-embed-text",
                "EMBEDDING_DIMENSIONS": "768",
            }
            manager = ConfigurationManager(
                ExecutionContext(repo_root=root), environ=env
            )
            preview = manager.preview()
            self.assertEqual(preview.secret_action, SecretAction.PRESERVE)
            self.assertFalse(path.exists())
            action = config_action(preview)
            result = authorized_call(manager, preview, action)
            self.assertTrue(result.success)
            self.assertFalse(path.exists())

    def test_real_planner_and_executor_route_configuration_actions_through_manager(
        self,
    ) -> None:
        from unittest.mock import patch

        from setup_cli.installation.executor import execute_installation

        from tools.setup_cli.tests.test_installation_executor import FakeInstaller

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            api_dir = root / "apps" / "api"
            api_dir.mkdir(parents=True)
            repository = Path(__file__).resolve().parents[3]
            for relative in ("package.json", ".nvmrc", "apps/api/pyproject.toml"):
                source = repository / relative
                target = root / relative
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(source, target)

            check_statuses = {
                "config.env": Status.WARNING,
                "config.required": Status.FAIL,
                "config.provider": Status.WARNING,
            }
            report = DoctorReport(
                {
                    "operating_system": "Darwin",
                    "architecture": "arm64",
                    "supported": True,
                },
                [
                    CheckResult(
                        check_id,
                        "synthetic",
                        check_statuses.get(check_id, Status.PASS),
                        "synthetic result",
                        required=check_id
                        not in {"tool.homebrew", "service.api", "service.frontend"},
                        message_key=f"{check_id}.synthetic",
                        detected_version={
                            "tool.node": "20.0.0",
                            "tool.pnpm": "10.33.0",
                            "tool.python": "3.13.0",
                        }.get(check_id),
                        model_name=(
                            "qwen3.5:4b"
                            if check_id == "ollama.chat_model"
                            else "nomic-embed-text:latest"
                            if check_id == "ollama.embedding_model"
                            else None
                        ),
                    )
                    for check_id in CHECK_IDS
                ],
            )
            context = ExecutionContext(repo_root=root)
            manager = ConfigurationManager(context, environ={})
            inspection = manager.inspect()
            self.assertEqual(inspection.state, ConfigState.MISSING)
            self.assertFalse(inspection.config_exists)
            planning = plan_installation(
                report,
                root,
                PlannerOptions(
                    configuration=inspection.facts,
                    configure_missing_settings=True,
                    widget_bundle_present=True,
                    bootstrap_ready=True,
                ),
            )
            self.assertTrue(planning.is_executable, planning.blocking_issues)
            partial_manager = ConfigurationManager(
                context,
                environ={
                    "DEFAULT_CHAT_PROVIDER": "ollama",
                    "DEFAULT_CHAT_MODEL": "llama3",
                    "DEFAULT_EMBEDDING_PROVIDER": "ollama",
                    "DEFAULT_EMBEDDING_MODEL": "nomic-embed-text",
                },
            )
            partial_inspection = partial_manager.inspect()
            self.assertEqual(partial_inspection.state, ConfigState.INCOMPLETE)
            self.assertEqual(
                partial_inspection.facts.state, ConfigurationState.INCOMPLETE
            )
            self.assertEqual(partial_inspection.facts.chat_model, "llama3")
            partial_plan = plan_installation(
                report,
                root,
                PlannerOptions(
                    configuration=partial_inspection.facts,
                    configure_missing_settings=True,
                    widget_bundle_present=True,
                    bootstrap_ready=True,
                ),
            )
            self.assertTrue(partial_plan.is_executable, partial_plan.blocking_issues)
            self.assertIn(
                "config.configure",
                {action.action_id for action in partial_plan.plan.actions},
            )
            invalid_jwt_manager = ConfigurationManager(
                context,
                environ={
                    "DEFAULT_CHAT_PROVIDER": "ollama",
                    "DEFAULT_CHAT_MODEL": "llama3",
                    "DEFAULT_EMBEDDING_PROVIDER": "ollama",
                    "DEFAULT_EMBEDDING_MODEL": "nomic-embed-text",
                    "EMBEDDING_DIMENSIONS": "768",
                    "JWT_SECRET": "synthetic-short-jwt",
                },
            )
            invalid_jwt_inspection = invalid_jwt_manager.inspect()
            self.assertFalse(invalid_jwt_inspection.facts.jwt_secret_validated)
            self.assertTrue(invalid_jwt_inspection.facts.jwt_secret_present)
            self.assertTrue(invalid_jwt_inspection.facts.jwt_secret_from_environment)
            refused_plan = plan_installation(
                report,
                root,
                PlannerOptions(
                    configuration=invalid_jwt_inspection.facts,
                    configure_missing_settings=True,
                    widget_bundle_present=True,
                    bootstrap_ready=True,
                ),
            )
            self.assertFalse(refused_plan.is_executable)
            replace_plan = plan_installation(
                report,
                root,
                PlannerOptions(
                    configuration=invalid_jwt_inspection.facts,
                    configure_missing_settings=True,
                    replace_invalid_jwt=True,
                    widget_bundle_present=True,
                    bootstrap_ready=True,
                ),
            )
            self.assertFalse(replace_plan.is_executable)
            self.assertIn(
                "jwt_environment_unverified",
                {issue.code for issue in replace_plan.blocking_issues},
            )
            configure = next(
                action
                for action in planning.plan.actions
                if action.action_id == "config.configure"
            )
            params = configure.description_params
            preview = manager.preview(
                ConfigurationRequest(
                    chat_model=params["chat_model"],
                    embedding_model=params["embedding_model"],
                    embedding_dimension=int(params["embedding_dimension"]),
                    ollama_base_url=params["ollama_base_url"],
                    queue_enabled=params.get("queue_enabled") == "true",
                )
            )
            authorization = ExecutionAuthorization(
                planning_fingerprint(planning, context),
                True,
                frozenset(
                    action.action_id
                    for action in planning.plan.actions
                    if action.confirmation_type == ConfirmationType.INDIVIDUAL
                ),
                frozenset(
                    (action.action_id, preview.snapshot_id)
                    for action in planning.plan.actions
                    if action.action_type
                    in {
                        ActionType.BACKUP,
                        ActionType.CONFIGURE,
                        ActionType.VERIFY,
                        ActionType.REUSE,
                    }
                    and action.action_id.startswith("config.")
                ),
            )

            from setup_cli.installation.macos import MacOSInstallerAdapter

            macos = MacOSInstallerAdapter(
                configuration_manager=manager,
                configuration_preview=preview,
                planning_result=planning,
                authorization=authorization,
            )

            class ConfigurationFakeInstaller(FakeInstaller):
                def __init__(self):
                    super().__init__()
                    self.binding_results = []

                def validate_execution_binding(
                    self, current_plan, current_context, current_authorization
                ):
                    binding = macos.validate_execution_binding(
                        current_plan, current_context, current_authorization
                    )
                    self.binding_results.append(binding)
                    return binding

                def execute(self, action, execution_context, **kwargs):
                    if action.action_id in {
                        "config.configure.backup",
                        "config.configure",
                        "config.configure.verify",
                    }:
                        return macos.execute(
                            action,
                            execution_context,
                            cancellation=kwargs["cancellation"],
                            prior_results=kwargs["prior_results"],
                            owned_resources=kwargs["owned_resources"],
                            register_owned_resource=kwargs["register_owned_resource"],
                            on_progress=kwargs.get("on_progress"),
                        )
                    return super().execute(action, execution_context, **kwargs)

            adapter = ConfigurationFakeInstaller()
            self.assertTrue(
                adapter.validate_execution_binding(planning, context, authorization)
            )
            self.assertTrue(
                macos.validate_execution_binding(planning, context, authorization),
                (planning.repo_root, context.repo_root, preview, authorization),
            )
            mismatched_authorization = ExecutionAuthorization(
                authorization.plan_fingerprint,
                authorization.plan_confirmed,
                authorization.individually_confirmed_action_ids,
                frozenset(
                    binding
                    for binding in authorization.configuration_preview_bindings
                    if binding[0] != "config.configure"
                ),
            )
            with (
                patch.object(
                    adapter,
                    "validate_execution_binding",
                    wraps=adapter.validate_execution_binding,
                ) as binding_mock,
                patch(
                    "setup_cli.installation.executor.platform.system",
                    return_value="Darwin",
                ),
                patch(
                    "setup_cli.installation.executor.platform.machine",
                    return_value="arm64",
                ),
            ):
                rejected = execute_installation(
                    planning, context, adapter, mismatched_authorization
                )
                self.assertNotEqual(rejected.status.value, "success")
                self.assertFalse((api_dir / ".env").exists())
                result = execute_installation(planning, context, adapter, authorization)
            self.assertEqual(
                result.status.value,
                "success",
                (
                    adapter.binding_results,
                    [
                        (
                            item.action_id,
                            item.status.value,
                            item.error_code,
                            item.satisfied_check_ids,
                        )
                        for item in result.action_results
                    ],
                ),
            )
            self.assertTrue(binding_mock.called)
            self.assertEqual(adapter.binding_results, [True, False, True])
            self.assertTrue(result.installation_ready)
            by_id = {item.action_id: item for item in result.action_results}
            self.assertEqual(
                by_id["config.configure"].status.value,
                "success",
                by_id["config.configure"],
            )
            self.assertEqual(
                by_id["config.configure.verify"].status.value,
                "success",
                by_id["config.configure.verify"],
            )
            self.assertTrue((api_dir / ".env").is_file())
            self.assertNotIn("synthetic-secret", repr(result))


if __name__ == "__main__":
    unittest.main()
