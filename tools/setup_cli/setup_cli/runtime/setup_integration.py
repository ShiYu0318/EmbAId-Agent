"""Structured, explicitly authorized bridge to the existing Setup Wizard."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path

from setup_cli.installation.context import ExecutionContext
from setup_cli.installation.models import WizardExitCode
from setup_cli.runtime.models import InstallationReadiness
from setup_cli.runtime.readiness import (
    InstallationReadinessReport,
    evaluate_installation_readiness,
)
from setup_cli.wizard_orchestrator import WizardOutcome, repository_root


class SetupAuthorization(StrEnum):
    NOT_AUTHORIZED = "not_authorized"
    AUTHORIZED = "authorized"
    MANUAL_REQUEST = "manual_request"
    DECLINED = "declined"
    CANCELLED = "cancelled"


class SetupIntegrationStatus(StrEnum):
    ALREADY_READY = "already_ready"
    AUTHORIZATION_REQUIRED = "authorization_required"
    DECLINED = "declined"
    CANCELLED = "cancelled"
    WIZARD_SUCCESS_READY = "wizard_success_ready"
    WIZARD_SUCCESS_NOT_READY = "wizard_success_not_ready"
    WIZARD_SUCCESS_UNVERIFIED = "wizard_success_unverified"
    WIZARD_SUCCESS_ERROR = "wizard_success_error"
    WIZARD_INCOMPLETE = "wizard_incomplete"
    WIZARD_FAILED = "wizard_failed"
    WIZARD_CANCELLED = "wizard_cancelled"
    CONTEXT_INVALID = "context_invalid"
    REVALIDATION_FAILED = "revalidation_failed"


@dataclass(frozen=True)
class SetupIntegrationResult:
    status: SetupIntegrationStatus
    readiness: InstallationReadinessReport
    wizard_outcome: WizardOutcome | None = field(default=None, repr=False)


def enter_setup_wizard(
    assessment: InstallationReadinessReport,
    authorization: SetupAuthorization,
    *,
    context: ExecutionContext | None,
    wizard_runner: Callable[[ExecutionContext], WizardOutcome],
    revalidate: Callable[
        [ExecutionContext], InstallationReadinessReport
    ] = evaluate_installation_readiness,
    context_factory: Callable[[Path], ExecutionContext] = ExecutionContext,
) -> SetupIntegrationResult:
    """Enter Wizard only after caller authorization, then recheck current state once.

    Wizard consent authorizes entering its existing flow; the Wizard continues to
    request plan and action authorization according to its own contract.
    """
    if not isinstance(assessment, InstallationReadinessReport):
        raise TypeError("assessment must be an InstallationReadinessReport")
    if not isinstance(authorization, SetupAuthorization):
        raise TypeError("authorization must be a SetupAuthorization")
    if (
        not isinstance(context, ExecutionContext)
        or assessment.execution_context is None
        or assessment.execution_context is not context
    ):
        return SetupIntegrationResult(
            SetupIntegrationStatus.CONTEXT_INVALID, assessment
        )
    try:
        root = repository_root(context.repo_root)
        if root != context.repo_root:
            raise ValueError
    except Exception:  # noqa: BLE001 - do not expose paths or parser errors
        return SetupIntegrationResult(
            SetupIntegrationStatus.CONTEXT_INVALID, assessment
        )
    if assessment.readiness == InstallationReadiness.READY:
        return SetupIntegrationResult(SetupIntegrationStatus.ALREADY_READY, assessment)
    if authorization == SetupAuthorization.CANCELLED:
        return SetupIntegrationResult(SetupIntegrationStatus.CANCELLED, assessment)
    if authorization == SetupAuthorization.DECLINED:
        return SetupIntegrationResult(SetupIntegrationStatus.DECLINED, assessment)
    if authorization == SetupAuthorization.NOT_AUTHORIZED:
        return SetupIntegrationResult(
            SetupIntegrationStatus.AUTHORIZATION_REQUIRED, assessment
        )
    if (
        assessment.readiness
        in {InstallationReadiness.UNVERIFIED, InstallationReadiness.ERROR}
        and authorization != SetupAuthorization.MANUAL_REQUEST
    ):
        return SetupIntegrationResult(
            SetupIntegrationStatus.AUTHORIZATION_REQUIRED, assessment
        )
    if (
        assessment.readiness == InstallationReadiness.NOT_READY
        and authorization
        not in {SetupAuthorization.AUTHORIZED, SetupAuthorization.MANUAL_REQUEST}
    ):
        return SetupIntegrationResult(
            SetupIntegrationStatus.AUTHORIZATION_REQUIRED, assessment
        )
    try:
        outcome = wizard_runner(context)
    except Exception:  # noqa: BLE001 - Wizard errors remain structured
        return SetupIntegrationResult(SetupIntegrationStatus.WIZARD_FAILED, assessment)
    if not isinstance(outcome, WizardOutcome) or not isinstance(
        outcome.exit_code, WizardExitCode
    ):
        return SetupIntegrationResult(SetupIntegrationStatus.WIZARD_FAILED, assessment)
    if outcome.exit_code == WizardExitCode.CANCELLED:
        return SetupIntegrationResult(
            SetupIntegrationStatus.WIZARD_CANCELLED, assessment, outcome
        )
    if outcome.exit_code == WizardExitCode.INCOMPLETE:
        return SetupIntegrationResult(
            SetupIntegrationStatus.WIZARD_INCOMPLETE, assessment, outcome
        )
    if outcome.exit_code == WizardExitCode.FAILED:
        return SetupIntegrationResult(
            SetupIntegrationStatus.WIZARD_FAILED, assessment, outcome
        )
    if outcome.exit_code != WizardExitCode.SUCCESS:
        return SetupIntegrationResult(
            SetupIntegrationStatus.WIZARD_FAILED, assessment, outcome
        )

    effective = outcome.effective_context
    try:
        next_context = effective if effective is not None else context_factory(root)
        if not isinstance(next_context, ExecutionContext):
            raise TypeError
        if repository_root(next_context.repo_root) != root:
            raise ValueError
    except Exception:  # noqa: BLE001
        return SetupIntegrationResult(
            SetupIntegrationStatus.CONTEXT_INVALID, assessment, outcome
        )
    try:
        fresh = revalidate(next_context)
    except Exception:  # noqa: BLE001
        return SetupIntegrationResult(
            SetupIntegrationStatus.REVALIDATION_FAILED, assessment, outcome
        )
    if not isinstance(fresh, InstallationReadinessReport):
        return SetupIntegrationResult(
            SetupIntegrationStatus.REVALIDATION_FAILED, assessment, outcome
        )
    if fresh is assessment:
        return SetupIntegrationResult(
            SetupIntegrationStatus.REVALIDATION_FAILED, assessment, outcome
        )
    if fresh.execution_context is not next_context:
        return SetupIntegrationResult(
            SetupIntegrationStatus.CONTEXT_INVALID, assessment, outcome
        )
    status = {
        InstallationReadiness.READY: SetupIntegrationStatus.WIZARD_SUCCESS_READY,
        InstallationReadiness.NOT_READY: SetupIntegrationStatus.WIZARD_SUCCESS_NOT_READY,
        InstallationReadiness.UNVERIFIED: SetupIntegrationStatus.WIZARD_SUCCESS_UNVERIFIED,
        InstallationReadiness.ERROR: SetupIntegrationStatus.WIZARD_SUCCESS_ERROR,
    }[fresh.readiness]
    return SetupIntegrationResult(status, fresh, outcome)
