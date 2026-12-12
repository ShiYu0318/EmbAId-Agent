import unittest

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
    ProgressEvent,
    SetupMode,
    WizardExitCode,
)


def action(action_id: str, **kwargs) -> InstallAction:
    kwargs.setdefault("check_ids", (f"check.{action_id}",))
    action_type = kwargs.pop("action_type", ActionType.VERIFY)
    return InstallAction(
        action_id, action_type, description_key="action.verify", **kwargs
    )


class InstallationModelTests(unittest.TestCase):
    def test_modes_action_types_and_statuses_are_separate_from_doctor(self):
        self.assertEqual(SetupMode.QUICK.value, "quick")
        self.assertEqual(SetupMode.CUSTOM.value, "custom")
        self.assertEqual(ActionStatus.BLOCKED.value, "blocked")
        self.assertEqual(InstallationStatus.INCOMPLETE.value, "incomplete")
        self.assertIn(ActionType.START_TEMPORARY_SERVICE, ActionType)
        self.assertIn(ActionType.STOP_TEMPORARY_SERVICE, ActionType)

    def test_action_defaults_and_confirmation(self):
        item = action("verify-api")
        self.assertTrue(item.required)
        self.assertTrue(item.requires_confirmation)
        self.assertEqual(item.confirmation_type, ConfirmationType.PLAN)
        self.assertEqual(item.check_ids, ("check.verify-api",))

    def test_plan_validates_unique_ids_and_dependency_references(self):
        plan = InstallationPlan(
            SetupMode.QUICK,
            "darwin-arm64",
            True,
            (action("prepare"), action("verify", depends_on=("prepare",))),
        )
        self.assertEqual(len(plan.actions), 2)
        with self.assertRaisesRegex(ValueError, "unique"):
            InstallationPlan(
                SetupMode.QUICK, "darwin-arm64", True, (action("x"), action("x"))
            )
        with self.assertRaisesRegex(ValueError, "unknown"):
            InstallationPlan(
                SetupMode.QUICK,
                "darwin-arm64",
                True,
                (action("x", depends_on=("absent",)),),
            )
        with self.assertRaisesRegex(ValueError, "cyclic"):
            InstallationPlan(
                SetupMode.QUICK,
                "darwin-arm64",
                True,
                (action("a", depends_on=("b",)), action("b", depends_on=("a",))),
            )

    def test_temporary_service_start_requires_one_paired_cleanup(self):
        start = action(
            "temporary.start",
            action_type=ActionType.START_TEMPORARY_SERVICE,
            confirmation_type=ConfirmationType.INDIVIDUAL,
            service_endpoint="http://localhost:11434",
        )
        with self.assertRaisesRegex(ValueError, "exactly one cleanup"):
            InstallationPlan(SetupMode.QUICK, "darwin-arm64", True, (start,))

    def test_condition_evidence_cannot_both_prove_missing_and_satisfied(self):
        with self.assertRaisesRegex(ValueError, "cannot satisfy"):
            ActionResult(
                "probe",
                ActionStatus.SUCCESS,
                "probe.complete",
                satisfied_check_ids=("ollama.chat_model",),
                condition_evidence=(
                    ConditionEvidence(
                        "ollama.chat_model", ConditionOutcome.MISSING, "llama3"
                    ),
                ),
            )

    def test_valid_skipped_evidence_is_accepted_as_dependency(self):
        probe = action("probe", action_type=ActionType.VERIFY)
        consumer = action(
            "consumer", action_type=ActionType.REUSE, depends_on=("probe",)
        )
        plan = InstallationPlan(
            SetupMode.QUICK, "darwin-arm64", True, (probe, consumer)
        )
        result = InstallationResult(
            InstallationStatus.INCOMPLETE,
            plan,
            (
                ActionResult(
                    "probe",
                    ActionStatus.SKIPPED,
                    "already.satisfied",
                    satisfied_check_ids=probe.check_ids,
                ),
                ActionResult("consumer", ActionStatus.SUCCESS, "reused"),
            ),
            False,
        )
        self.assertEqual(result.completed_actions[0].action_id, "consumer")

    def test_verify_without_satisfaction_evidence_is_not_a_dependency(self):
        probe = action("probe", action_type=ActionType.VERIFY)
        consumer = action(
            "consumer", action_type=ActionType.REUSE, depends_on=("probe",)
        )
        plan = InstallationPlan(
            SetupMode.QUICK, "darwin-arm64", True, (probe, consumer)
        )
        with self.assertRaisesRegex(ValueError, "unsatisfied dependency"):
            InstallationResult(
                InstallationStatus.INCOMPLETE,
                plan,
                (
                    ActionResult("probe", ActionStatus.SUCCESS, "probe.done"),
                    ActionResult("consumer", ActionStatus.SUCCESS, "reused"),
                ),
                False,
            )

    def test_check_producing_success_requires_matching_check_evidence(self):
        reused = InstallAction(
            "api.reuse",
            ActionType.REUSE,
            ("dependencies.api",),
            description_key="action.reuse",
        )
        dependent = InstallAction(
            "widget.build",
            ActionType.BUILD,
            (),
            depends_on=("api.reuse",),
            description_key="action.build",
            verification_ids=("widget.bundle",),
        )
        missing_evidence = ActionResult(
            "api.reuse", ActionStatus.SUCCESS, "action.succeeded"
        )
        self.assertFalse(InstallationResult._action_satisfied(reused, missing_evidence))
        self.assertFalse(
            InstallationResult._dependency_satisfied(
                dependent, reused, missing_evidence
            )
        )

    def test_typed_verification_requires_evidence_for_success_and_dependency(self):
        widget = action(
            "widget.build",
            action_type=ActionType.BUILD,
            check_ids=(),
            verification_ids=("widget.bundle",),
        )
        consumer = action(
            "installation.verify",
            action_type=ActionType.VERIFY,
            check_ids=(),
            depends_on=("widget.build",),
            verification_ids=("widget.bundle",),
        )
        plan = InstallationPlan(
            SetupMode.QUICK, "darwin-arm64", True, (widget, consumer)
        )
        missing = ActionResult("widget.build", ActionStatus.SUCCESS, "built")
        self.assertFalse(InstallationResult._action_satisfied(widget, missing))
        self.assertFalse(
            InstallationResult._dependency_satisfied(consumer, widget, missing)
        )
        with self.assertRaisesRegex(ValueError, "unsatisfied dependency"):
            InstallationResult(
                InstallationStatus.INCOMPLETE,
                plan,
                (
                    missing,
                    ActionResult(
                        "installation.verify", ActionStatus.SUCCESS, "verified"
                    ),
                ),
                False,
            )

    def test_typed_verification_skipped_is_not_fresh_satisfaction(self):
        verify = action(
            "widget.verify",
            action_type=ActionType.VERIFY,
            check_ids=(),
            verification_ids=("widget.bundle",),
        )
        skipped = ActionResult(
            "widget.verify",
            ActionStatus.SKIPPED,
            "widget.skipped",
            satisfied_verification_ids=("widget.bundle",),
        )
        self.assertFalse(InstallationResult._action_satisfied(verify, skipped))

    def test_widget_and_dimension_verifiers_require_their_typed_evidence(self):
        for verification_id, action_type in (
            ("widget.bundle", ActionType.BUILD),
            ("widget.bundle", ActionType.VERIFY),
            ("embedding.dimension", ActionType.VERIFY),
        ):
            with self.subTest(verification_id=verification_id, action_type=action_type):
                verifier = action(
                    "typed.verify",
                    action_type=action_type,
                    check_ids=(),
                    verification_ids=(verification_id,),
                )
                self.assertFalse(
                    InstallationResult._action_satisfied(
                        verifier,
                        ActionResult("typed.verify", ActionStatus.SUCCESS, "verified"),
                    )
                )

    def test_skipped_endpoint_or_model_verification_cannot_be_satisfied(self):
        for action_value in (
            action(
                "service-probe",
                check_ids=("ollama.service",),
                service_endpoint="http://localhost:11434",
            ),
            action(
                "model-probe",
                check_ids=("ollama.chat_model",),
                model_name="llama3",
            ),
        ):
            result = ActionResult(
                action_value.action_id,
                ActionStatus.SKIPPED,
                "probe.skipped",
                satisfied_check_ids=action_value.check_ids,
            )
            self.assertFalse(InstallationResult._action_satisfied(action_value, result))

    def test_bootstrap_gate_requires_typed_readiness_evidence(self):
        gate = action("bootstrap.verify", check_ids=(), action_type=ActionType.VERIFY)
        ready = ActionResult(
            "bootstrap.verify",
            ActionStatus.SUCCESS,
            "bootstrap.verified",
            bootstrap_ready=True,
        )
        unknown = ActionResult(
            "bootstrap.verify", ActionStatus.SUCCESS, "bootstrap.unknown"
        )
        self.assertTrue(InstallationResult._action_satisfied(gate, ready))
        self.assertFalse(InstallationResult._action_satisfied(gate, unknown))
        wrong_type = action(
            "bootstrap.verify", check_ids=(), action_type=ActionType.REUSE
        )
        self.assertFalse(InstallationResult._action_satisfied(wrong_type, ready))

    def test_action_rejects_self_dependency(self):
        with self.assertRaisesRegex(ValueError, "itself"):
            action("self", depends_on=("self",))

    def test_action_result_contains_safe_key_not_process_output(self):
        result = ActionResult(
            "verify",
            ActionStatus.FAILED,
            "action.failed",
            error_code="probe_failed",
            exit_code=5,
        )
        self.assertEqual(result.error_code, "probe_failed")
        self.assertFalse(hasattr(result, "stdout"))
        self.assertFalse(hasattr(result, "exception"))
        with self.assertRaisesRegex(ValueError, "safe identifier"):
            ActionResult(
                "verify",
                ActionStatus.FAILED,
                "action.failed",
                error_code="private exception",
            )

    def test_action_result_identity_and_satisfaction_evidence_validation(self):
        plan = InstallationPlan(
            SetupMode.QUICK,
            "darwin-arm64",
            True,
            (action("verify", check_ids=("check.model",)),),
        )
        valid = ActionResult(
            "verify",
            ActionStatus.SUCCESS,
            "verify.done",
            satisfied_check_ids=("check.model",),
        )
        with self.assertRaisesRegex(ValueError, "unique action_id"):
            InstallationResult(
                InstallationStatus.INCOMPLETE, plan, (valid, valid), False
            )
        with self.assertRaisesRegex(ValueError, "refer to actions"):
            InstallationResult(
                InstallationStatus.INCOMPLETE,
                plan,
                (ActionResult("unknown", ActionStatus.SUCCESS, "done"),),
                False,
            )
        with self.assertRaisesRegex(ValueError, "belong to the action"):
            InstallationResult(
                InstallationStatus.INCOMPLETE,
                plan,
                (
                    ActionResult(
                        "verify",
                        ActionStatus.SUCCESS,
                        "verify.done",
                        satisfied_check_ids=("check.other",),
                    ),
                ),
                False,
            )

    def test_only_successful_or_skipped_status_can_provide_satisfaction_evidence(self):
        for status in (
            ActionStatus.FAILED,
            ActionStatus.BLOCKED,
            ActionStatus.CANCELLED,
            ActionStatus.PENDING,
            ActionStatus.RUNNING,
        ):
            with (
                self.subTest(status=status),
                self.assertRaisesRegex(
                    ValueError, "only successful or explicitly skipped"
                ),
            ):
                ActionResult(
                    "verify",
                    status,
                    "verify.state",
                    satisfied_check_ids=("check.model",),
                )
        with self.assertRaises(TypeError):
            ActionResult(
                "verify", "FAILED", "verify.state", satisfied_check_ids=("check.model",)
            )

    def test_conditional_actions_require_typed_fresh_model_probe_contract(self):
        with self.assertRaisesRegex(ValueError, "guarded download"):
            InstallAction(
                "bad",
                ActionType.CONFIGURE,
                description_key="bad",
                condition=ActionCondition.IF_CHECKS_FAIL,
                condition_check_ids=("ollama.chat_model",),
                condition_source_action_ids=("probe",),
                model_name="llama3",
            )
        with self.assertRaisesRegex(ValueError, "successfully completed probe"):
            ActionResult(
                "probe",
                ActionStatus.FAILED,
                "probe.failed",
                condition_evidence=(
                    ConditionEvidence(
                        "ollama.chat_model", ConditionOutcome.MISSING, "llama3"
                    ),
                ),
            )
        probe = InstallAction(
            "probe",
            ActionType.REUSE,
            ("ollama.chat_model",),
            description_key="probe",
            model_name="llama3",
        )
        download = InstallAction(
            "download",
            ActionType.DOWNLOAD,
            ("ollama.chat_model",),
            depends_on=("probe",),
            description_key="download",
            condition=ActionCondition.IF_CHECKS_FAIL,
            condition_check_ids=("ollama.chat_model",),
            condition_source_action_ids=("probe",),
            model_name="llama3",
        )
        with self.assertRaisesRegex(ValueError, "VERIFY dependencies"):
            InstallationPlan(SetupMode.QUICK, "darwin-arm64", True, (probe, download))
        with self.assertRaisesRegex(ValueError, "condition_check_ids must be unique"):
            InstallAction(
                "duplicate-condition",
                ActionType.DOWNLOAD,
                description_key="download",
                condition=ActionCondition.IF_CHECKS_FAIL,
                condition_check_ids=("ollama.chat_model", "ollama.chat_model"),
                condition_source_action_ids=("probe",),
                depends_on=("probe",),
                model_name="llama3",
            )

    def test_cleanup_requires_explicit_service_ownership_and_allows_safe_skip(self):
        start = InstallAction(
            "start", ActionType.START_TEMPORARY_SERVICE, description_key="start"
        )
        stop = InstallAction(
            "stop",
            ActionType.STOP_TEMPORARY_SERVICE,
            depends_on=("start",),
            description_key="stop",
            condition=ActionCondition.IF_ACTION_STARTED,
            condition_action_id="start",
            dependency_policy=DependencyPolicy.REQUIRE_COMPLETION,
        )
        final = action("final", check_ids=("check.final",), depends_on=("stop",))
        plan = InstallationPlan(
            SetupMode.QUICK, "darwin-arm64", True, (start, stop, final)
        )
        skipped = InstallationResult(
            InstallationStatus.INCOMPLETE,
            plan,
            (
                ActionResult(
                    "start",
                    ActionStatus.SUCCESS,
                    "start.reused",
                    owned_service_started=False,
                ),
                ActionResult(
                    "stop",
                    ActionStatus.SKIPPED,
                    "stop.not_owned",
                    condition_was_met=False,
                ),
            ),
            False,
        )
        self.assertNotIn(
            "ollama.service", skipped.action_results[1].satisfied_check_ids
        )
        self.assertEqual(skipped.unsatisfied_required_actions, (final,))
        with self.assertRaisesRegex(ValueError, "ownership evidence"):
            InstallationResult(
                InstallationStatus.INCOMPLETE,
                plan,
                (
                    ActionResult("start", ActionStatus.SUCCESS, "start.done"),
                    ActionResult(
                        "stop",
                        ActionStatus.SUCCESS,
                        "stop.done",
                        condition_was_met=True,
                    ),
                ),
                False,
            )

        ready_plan = InstallationPlan(
            SetupMode.QUICK,
            "darwin-arm64",
            True,
            (start, stop, final),
        )
        ready = InstallationResult(
            InstallationStatus.SUCCESS,
            ready_plan,
            (
                ActionResult(
                    "start",
                    ActionStatus.SUCCESS,
                    "start.owned",
                    owned_service_started=True,
                ),
                ActionResult(
                    "stop", ActionStatus.SUCCESS, "stop.done", condition_was_met=True
                ),
                ActionResult(
                    "final",
                    ActionStatus.SUCCESS,
                    "final.done",
                    satisfied_check_ids=("check.final",),
                ),
            ),
            True,
        )
        self.assertTrue(ready.installation_ready)

    def test_installation_result_exit_codes_and_action_groups(self):
        plan = InstallationPlan(
            SetupMode.CUSTOM, "darwin-arm64", True, (action("ok"), action("blocked"))
        )
        cases = (
            (
                InstallationStatus.SUCCESS,
                ActionStatus.SUCCESS,
                True,
                WizardExitCode.SUCCESS,
            ),
            (
                InstallationStatus.FAILED,
                ActionStatus.FAILED,
                False,
                WizardExitCode.FAILED,
            ),
            (
                InstallationStatus.INCOMPLETE,
                ActionStatus.BLOCKED,
                False,
                WizardExitCode.INCOMPLETE,
            ),
            (
                InstallationStatus.CANCELLED,
                ActionStatus.CANCELLED,
                False,
                WizardExitCode.CANCELLED,
            ),
        )
        for status, action_status, ready, exit_code in cases:
            result = InstallationResult(
                status,
                plan,
                (
                    ActionResult(
                        "ok",
                        action_status,
                        "result.state",
                        satisfied_check_ids=("check.ok",)
                        if action_status == ActionStatus.SUCCESS
                        else (),
                    ),
                    ActionResult(
                        "blocked",
                        action_status,
                        "result.state",
                        satisfied_check_ids=("check.blocked",)
                        if action_status == ActionStatus.SUCCESS
                        else (),
                    ),
                ),
                ready,
                ("runtime not verified",),
            )
            self.assertEqual(result.exit_code, exit_code)
            self.assertEqual(
                len(result.incomplete_actions),
                0,
            )
            self.assertEqual(
                len(result.failed_actions),
                2 if action_status == ActionStatus.FAILED else 0,
            )
            self.assertEqual(
                len(result.blocked_actions),
                2 if action_status == ActionStatus.BLOCKED else 0,
            )
            self.assertEqual(
                len(result.cancelled_actions),
                2 if action_status == ActionStatus.CANCELLED else 0,
            )
            self.assertFalse(hasattr(result, "runtime_ready"))

    def test_success_requires_installation_ready(self):
        plan = InstallationPlan(SetupMode.QUICK, "darwin-arm64", True, (action("a"),))
        with self.assertRaisesRegex(ValueError, "Installation Ready"):
            InstallationResult(InstallationStatus.SUCCESS, plan, (), False)

    def test_ready_is_only_valid_for_supported_success_with_verification(self):
        plan = InstallationPlan(
            SetupMode.QUICK, "darwin-arm64", True, (action("verify"),)
        )
        successful = ActionResult(
            "verify",
            ActionStatus.SUCCESS,
            "verify.done",
            satisfied_check_ids=("check.verify",),
        )
        for status in (
            InstallationStatus.INCOMPLETE,
            InstallationStatus.FAILED,
            InstallationStatus.CANCELLED,
        ):
            with (
                self.subTest(status=status),
                self.assertRaisesRegex(ValueError, "only successful"),
            ):
                InstallationResult(status, plan, (successful,), True)

        unsupported = InstallationPlan(
            SetupMode.QUICK, "win-x64", False, (action("verify"),)
        )
        with self.assertRaisesRegex(ValueError, "unsupported"):
            InstallationResult(
                InstallationStatus.SUCCESS,
                unsupported,
                (
                    ActionResult(
                        "verify",
                        ActionStatus.SUCCESS,
                        "verify.done",
                        satisfied_check_ids=("check.verify",),
                    ),
                ),
                True,
            )

    def test_success_requires_nonempty_required_verification_evidence(self):
        empty = InstallationPlan(SetupMode.QUICK, "darwin-arm64", True, ())
        with self.assertRaisesRegex(ValueError, "required plan actions"):
            InstallationResult(InstallationStatus.SUCCESS, empty, (), True)

        install = InstallAction(
            "install", ActionType.INSTALL, description_key="install", required=True
        )
        no_verification = InstallationPlan(
            SetupMode.QUICK, "darwin-arm64", True, (install,)
        )
        with self.assertRaisesRegex(ValueError, "verification evidence"):
            InstallationResult(
                InstallationStatus.SUCCESS,
                no_verification,
                (ActionResult("install", ActionStatus.SUCCESS, "install.done"),),
                True,
            )

    def test_skipped_required_action_needs_explicit_satisfaction(self):
        skipped = InstallAction(
            "reuse", ActionType.REUSE, ("check.model",), description_key="reuse"
        )
        plan = InstallationPlan(SetupMode.QUICK, "darwin-arm64", True, (skipped,))
        without_evidence = ActionResult("reuse", ActionStatus.SKIPPED, "reuse.skipped")
        with self.assertRaisesRegex(ValueError, "required actions"):
            InstallationResult(
                InstallationStatus.SUCCESS, plan, (without_evidence,), True
            )
        # Construct a non-ready report to verify the explicit unsatisfied classification.
        incomplete = InstallationResult(
            InstallationStatus.INCOMPLETE, plan, (without_evidence,), False
        )
        self.assertEqual(incomplete.unsatisfied_required_actions, (skipped,))
        satisfied = ActionResult(
            "reuse",
            ActionStatus.SKIPPED,
            "reuse.satisfied",
            satisfied_check_ids=("check.model",),
        )
        final_verify = action("final", check_ids=("check.final",))
        ready_plan = InstallationPlan(
            SetupMode.QUICK, "darwin-arm64", True, (skipped, final_verify)
        )
        result = InstallationResult(
            InstallationStatus.SUCCESS,
            ready_plan,
            (
                satisfied,
                ActionResult(
                    "final",
                    ActionStatus.SUCCESS,
                    "verify.done",
                    satisfied_check_ids=("check.final",),
                ),
            ),
            True,
        )
        self.assertIn(satisfied, result.satisfied_actions)
        self.assertEqual(result.unsatisfied_required_actions, ())

    def test_optional_skipped_action_does_not_count_as_unsatisfied_required(self):
        required = action("verify")
        optional = InstallAction(
            "optional", ActionType.INSTALL, required=False, description_key="optional"
        )
        plan = InstallationPlan(
            SetupMode.CUSTOM, "darwin-arm64", True, (required, optional)
        )
        result = InstallationResult(
            InstallationStatus.INCOMPLETE,
            plan,
            (
                ActionResult(
                    "verify",
                    ActionStatus.SUCCESS,
                    "done",
                    satisfied_check_ids=("check.verify",),
                ),
                ActionResult("optional", ActionStatus.SKIPPED, "omitted"),
            ),
            False,
        )
        self.assertEqual(result.unsatisfied_required_actions, ())

    def test_success_rejects_pending_or_running_optional_action_results(self):
        plan = InstallationPlan(
            SetupMode.CUSTOM,
            "darwin-arm64",
            True,
            (
                action("verify"),
                InstallAction(
                    "optional",
                    ActionType.INSTALL,
                    required=False,
                    description_key="optional",
                ),
            ),
        )
        for status in (ActionStatus.PENDING, ActionStatus.RUNNING):
            with (
                self.subTest(status=status),
                self.assertRaisesRegex(ValueError, "pending or running"),
            ):
                InstallationResult(
                    InstallationStatus.SUCCESS,
                    plan,
                    (
                        ActionResult("verify", ActionStatus.SUCCESS, "verified"),
                        ActionResult("optional", status, "optional.in_progress"),
                    ),
                    True,
                )

    def test_success_allows_nonrequired_failure_and_reuse_verification(self):
        verify = InstallAction(
            "reuse", ActionType.REUSE, ("check.existing",), description_key="reuse"
        )
        final = action("final", check_ids=("check.final",))
        optional = InstallAction(
            "optional", ActionType.INSTALL, required=False, description_key="optional"
        )
        result = InstallationResult(
            InstallationStatus.SUCCESS,
            InstallationPlan(
                SetupMode.QUICK, "darwin-arm64", True, (verify, final, optional)
            ),
            (
                ActionResult(
                    "reuse",
                    ActionStatus.SUCCESS,
                    "existing.verified",
                    satisfied_check_ids=("check.existing",),
                ),
                ActionResult(
                    "final",
                    ActionStatus.SUCCESS,
                    "verify.done",
                    satisfied_check_ids=("check.final",),
                ),
                ActionResult("optional", ActionStatus.FAILED, "optional.failed"),
            ),
            True,
        )
        self.assertEqual(result.completed_actions[0].action_id, "reuse")
        self.assertEqual(result.failed_actions[0].action_id, "optional")
        self.assertEqual(result.unsatisfied_required_actions, ())

    def test_progress_known_unknown_and_invalid_values(self):
        known = ProgressEvent(
            "download",
            ActionStatus.RUNNING,
            "download.progress",
            completed=25,
            total=100,
        )
        unknown = ProgressEvent(
            "download", ActionStatus.RUNNING, "download.progress", completed=25
        )
        self.assertEqual(known.percent_complete, 25)
        self.assertIsNone(unknown.percent_complete)
        self.assertIsNone(
            ProgressEvent("x", ActionStatus.RUNNING, "x", total=0).percent_complete
        )
        with self.assertRaisesRegex(ValueError, "non-negative"):
            ProgressEvent("x", ActionStatus.RUNNING, "x", elapsed_seconds=-1)
        with self.assertRaisesRegex(ValueError, "exceed"):
            ProgressEvent("x", ActionStatus.RUNNING, "x", completed=2, total=1)

    def test_progress_rejects_bool_nan_infinity_and_negative_boundaries(self):
        invalid_values = (True, False, float("nan"), float("inf"), float("-inf"), -0.1)
        fields = ("completed", "total", "elapsed_seconds", "speed", "eta_seconds")
        for field_name in fields:
            for value in invalid_values:
                with (
                    self.subTest(field=field_name, value=value),
                    self.assertRaises(ValueError),
                ):
                    ProgressEvent(
                        "download",
                        ActionStatus.RUNNING,
                        "download",
                        **{field_name: value},
                    )

    def test_optional_skip_is_not_incomplete_and_outcomes_are_separate(self):
        required_verify = action("required")
        optional_install = InstallAction(
            "optional", ActionType.SKIP, required=False, description_key="optional"
        )
        plan = InstallationPlan(
            SetupMode.CUSTOM, "darwin-arm64", True, (required_verify, optional_install)
        )
        success = ActionResult(
            "required",
            ActionStatus.SUCCESS,
            "done",
            satisfied_check_ids=("check.required",),
        )
        final = action("final")
        plan = InstallationPlan(
            SetupMode.CUSTOM,
            "darwin-arm64",
            True,
            (required_verify, final, optional_install),
        )
        success = ActionResult(
            "required",
            ActionStatus.SUCCESS,
            "done",
            satisfied_check_ids=("check.required",),
        )
        verified = ActionResult(
            "final", ActionStatus.SUCCESS, "done", satisfied_check_ids=("check.final",)
        )
        skipped = ActionResult("optional", ActionStatus.SKIPPED, "optional.skipped")
        result = InstallationResult(
            InstallationStatus.SUCCESS, plan, (success, verified, skipped), True
        )
        self.assertEqual(result.completed_actions, (success, verified))
        self.assertEqual(result.skipped_actions, (skipped,))
        self.assertEqual(result.incomplete_actions, ())

    def test_planned_optional_skip_is_not_an_incomplete_operation(self):
        plan = InstallationPlan(
            SetupMode.CUSTOM,
            "darwin-arm64",
            True,
            (
                action("required"),
                InstallAction(
                    "omit-optional",
                    ActionType.SKIP,
                    required=False,
                    description_key="optional.omitted",
                ),
            ),
        )
        result = InstallationResult(
            InstallationStatus.INCOMPLETE,
            plan,
            (ActionResult("required", ActionStatus.PENDING, "pending"),),
            False,
        )
        self.assertEqual(
            tuple(item.action_id for item in result.incomplete_actions), ("required",)
        )

    def test_sensitive_display_metadata_is_not_in_repr(self):
        marker = "SYNTHETIC_SECRET_DO_NOT_PRINT"
        item = InstallAction(
            "safe-action",
            ActionType.INSTALL,
            description_key="install",
            description_params={"display": marker},
        )
        result = ActionResult(
            "safe-action",
            ActionStatus.FAILED,
            "install.failed",
            message_params={"display": marker},
        )
        self.assertNotIn(marker, repr(item))
        self.assertNotIn(marker, repr(result))
        plan = InstallationPlan(SetupMode.CUSTOM, "darwin-arm64", True, (item,))
        report = InstallationResult(
            InstallationStatus.FAILED,
            plan,
            (result,),
            False,
            known_limitations=(marker,),
        )
        self.assertNotIn(marker, repr(report))


if __name__ == "__main__":
    unittest.main()
