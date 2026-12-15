import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from setup_cli.installation.context import ExecutionContext
from setup_cli.installation.models import WizardExitCode
from setup_cli.runtime import (
    InstallationReadiness,
    SetupAuthorization,
    SetupIntegrationStatus,
    enter_setup_wizard,
)
from setup_cli.runtime.readiness import (
    REQUIRED_REQUIREMENT_IDS,
    InstallationReadinessReport,
    RequirementResult,
    RequirementState,
)
from setup_cli.wizard_orchestrator import WizardOutcome

ROOT = Path(__file__).resolve().parents[3]


def _report(state, context):
    item_state = {
        InstallationReadiness.READY: RequirementState.SATISFIED,
        InstallationReadiness.NOT_READY: RequirementState.MISSING,
        InstallationReadiness.UNVERIFIED: RequirementState.UNVERIFIED,
        InstallationReadiness.ERROR: RequirementState.ERROR,
    }[state]
    return InstallationReadinessReport(
        state,
        tuple(
            RequirementResult(item, item_state, "readiness.fixture")
            for item in sorted(REQUIRED_REQUIREMENT_IDS)
        ),
        execution_context=context,
    )


class RuntimeSetupIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.context = ExecutionContext(ROOT)

    def run_setup(self, readiness, authorization, outcome=None, revalidated=None):
        wizard = Mock(return_value=outcome or WizardOutcome(WizardExitCode.SUCCESS))
        fresh = revalidated or _report(InstallationReadiness.READY, self.context)
        revalidate = Mock(return_value=fresh)
        result = enter_setup_wizard(
            _report(readiness, self.context),
            authorization,
            context=self.context,
            wizard_runner=wizard,
            revalidate=revalidate,
            context_factory=lambda _root: self.context,
        )
        return result, wizard, revalidate

    def test_ready_requires_matching_context_before_returning(self):
        ready, wizard, _ = self.run_setup(
            InstallationReadiness.READY, SetupAuthorization.AUTHORIZED
        )
        self.assertEqual(ready.status, SetupIntegrationStatus.ALREADY_READY)
        wizard.assert_not_called()
        other = ExecutionContext(ROOT, node_path=Path("different-node"))
        result = enter_setup_wizard(
            _report(InstallationReadiness.READY, other),
            SetupAuthorization.AUTHORIZED,
            context=self.context,
            wizard_runner=wizard,
        )
        self.assertEqual(result.status, SetupIntegrationStatus.CONTEXT_INVALID)
        wizard.assert_not_called()

    def test_missing_context_and_contextless_assessment_are_rejected(self):
        assessment = _report(InstallationReadiness.NOT_READY, self.context)
        result = enter_setup_wizard(
            assessment,
            SetupAuthorization.AUTHORIZED,
            context=None,
            wizard_runner=Mock(),
        )
        self.assertEqual(result.status, SetupIntegrationStatus.CONTEXT_INVALID)
        self.assertEqual(
            enter_setup_wizard(
                _report(InstallationReadiness.NOT_READY, None),
                SetupAuthorization.AUTHORIZED,
                context=self.context,
                wizard_runner=Mock(),
            ).status,
            SetupIntegrationStatus.CONTEXT_INVALID,
        )

    def test_not_ready_authorization_boundary_and_user_decline_or_cancel(self):
        blocked, wizard, _ = self.run_setup(
            InstallationReadiness.NOT_READY, SetupAuthorization.NOT_AUTHORIZED
        )
        declined, _wizard, _ = self.run_setup(
            InstallationReadiness.NOT_READY, SetupAuthorization.DECLINED
        )
        cancelled, _wizard, _ = self.run_setup(
            InstallationReadiness.NOT_READY, SetupAuthorization.CANCELLED
        )
        self.assertEqual(blocked.status, SetupIntegrationStatus.AUTHORIZATION_REQUIRED)
        self.assertEqual(declined.status, SetupIntegrationStatus.DECLINED)
        self.assertEqual(cancelled.status, SetupIntegrationStatus.CANCELLED)
        wizard.assert_not_called()

    def test_unverified_and_error_need_explicit_manual_request(self):
        for state in (InstallationReadiness.UNVERIFIED, InstallationReadiness.ERROR):
            blocked, wizard, _ = self.run_setup(state, SetupAuthorization.AUTHORIZED)
            self.assertEqual(
                blocked.status, SetupIntegrationStatus.AUTHORIZATION_REQUIRED
            )
            wizard.assert_not_called()
            completed, wizard, _ = self.run_setup(
                state, SetupAuthorization.MANUAL_REQUEST
            )
            self.assertEqual(
                completed.status, SetupIntegrationStatus.WIZARD_SUCCESS_READY
            )
            wizard.assert_called_once()

    def test_success_uses_effective_context_and_revalidates_once(self):
        effective = ExecutionContext(ROOT, api_base_python_path=Path("python"))
        outcome = WizardOutcome(WizardExitCode.SUCCESS, effective_context=effective)
        fresh = _report(InstallationReadiness.NOT_READY, effective)
        result, wizard, revalidate = self.run_setup(
            InstallationReadiness.NOT_READY,
            SetupAuthorization.AUTHORIZED,
            outcome,
            fresh,
        )
        self.assertEqual(result.status, SetupIntegrationStatus.WIZARD_SUCCESS_NOT_READY)
        self.assertEqual(revalidate.call_count, 1)
        self.assertIs(revalidate.call_args.args[0], effective)
        wizard.assert_called_once_with(self.context)

    def test_revalidation_rejects_identical_pre_setup_assessment(self):
        assessment = _report(InstallationReadiness.NOT_READY, self.context)
        wizard = Mock(
            return_value=WizardOutcome(
                WizardExitCode.SUCCESS, effective_context=self.context
            )
        )
        revalidate = Mock(return_value=assessment)
        result = enter_setup_wizard(
            assessment,
            SetupAuthorization.AUTHORIZED,
            context=self.context,
            wizard_runner=wizard,
            revalidate=revalidate,
        )
        self.assertEqual(result.status, SetupIntegrationStatus.REVALIDATION_FAILED)
        self.assertIs(result.readiness, assessment)
        wizard.assert_called_once_with(self.context)
        revalidate.assert_called_once_with(self.context)

    def test_success_report_mismatch_and_revalidation_failures_are_distinct(self):
        successful = WizardOutcome(WizardExitCode.SUCCESS)
        foreign_context = ExecutionContext(Path(tempfile.gettempdir()))
        mismatch = _report(InstallationReadiness.READY, foreign_context)
        result, _wizard, _ = self.run_setup(
            InstallationReadiness.NOT_READY,
            SetupAuthorization.AUTHORIZED,
            successful,
            mismatch,
        )
        self.assertEqual(result.status, SetupIntegrationStatus.CONTEXT_INVALID)
        failed = enter_setup_wizard(
            _report(InstallationReadiness.NOT_READY, self.context),
            SetupAuthorization.AUTHORIZED,
            context=self.context,
            wizard_runner=Mock(return_value=successful),
            revalidate=Mock(side_effect=RuntimeError("secret")),
        )
        self.assertEqual(failed.status, SetupIntegrationStatus.REVALIDATION_FAILED)

    def test_context_factory_invalid_and_foreign_effective_context_are_rejected(self):
        result = enter_setup_wizard(
            _report(InstallationReadiness.NOT_READY, self.context),
            SetupAuthorization.AUTHORIZED,
            context=self.context,
            wizard_runner=Mock(return_value=WizardOutcome(WizardExitCode.SUCCESS)),
            context_factory=lambda _root: None,
        )
        self.assertEqual(result.status, SetupIntegrationStatus.CONTEXT_INVALID)
        foreign = ExecutionContext(Path(tempfile.gettempdir()))
        result = enter_setup_wizard(
            _report(InstallationReadiness.NOT_READY, self.context),
            SetupAuthorization.AUTHORIZED,
            context=self.context,
            wizard_runner=Mock(
                return_value=WizardOutcome(
                    WizardExitCode.SUCCESS, effective_context=foreign
                )
            ),
        )
        self.assertEqual(result.status, SetupIntegrationStatus.CONTEXT_INVALID)

    def test_wizard_failure_states_do_not_revalidate_or_retry(self):
        expectations = (
            (WizardExitCode.INCOMPLETE, SetupIntegrationStatus.WIZARD_INCOMPLETE),
            (WizardExitCode.FAILED, SetupIntegrationStatus.WIZARD_FAILED),
            (WizardExitCode.CANCELLED, SetupIntegrationStatus.WIZARD_CANCELLED),
        )
        for exit_code, expected in expectations:
            result, _wizard, revalidate = self.run_setup(
                InstallationReadiness.NOT_READY,
                SetupAuthorization.AUTHORIZED,
                WizardOutcome(exit_code),
            )
            self.assertEqual(result.status, expected)
            revalidate.assert_not_called()

    def test_post_setup_error_and_wizard_exception_are_structured(self):
        error, _wizard, revalidate = self.run_setup(
            InstallationReadiness.NOT_READY,
            SetupAuthorization.AUTHORIZED,
            WizardOutcome(WizardExitCode.SUCCESS),
            _report(InstallationReadiness.ERROR, self.context),
        )
        self.assertEqual(error.status, SetupIntegrationStatus.WIZARD_SUCCESS_ERROR)
        self.assertEqual(revalidate.call_count, 1)
        failed = enter_setup_wizard(
            _report(InstallationReadiness.NOT_READY, self.context),
            SetupAuthorization.AUTHORIZED,
            context=self.context,
            wizard_runner=Mock(side_effect=RuntimeError("secret marker")),
        )
        self.assertEqual(failed.status, SetupIntegrationStatus.WIZARD_FAILED)
        self.assertNotIn("secret marker", repr(failed))


if __name__ == "__main__":
    unittest.main()
