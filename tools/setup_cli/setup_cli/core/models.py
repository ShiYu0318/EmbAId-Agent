import re
from dataclasses import asdict, dataclass, field
from enum import StrEnum
from pathlib import PurePosixPath, PureWindowsPath
from typing import Any


class Status(StrEnum):
    PASS = "PASS"
    WARNING = "WARNING"
    FAIL = "FAIL"
    SKIPPED = "SKIPPED"
    ERROR = "ERROR"


LOCAL_PATH_PATTERN = re.compile(
    r"(?:(?<![A-Za-z0-9_.:/-])/(?:Users|home|root|private|tmp|opt|Applications|Library|Volumes|usr/local|var/folders|var/tmp|mnt|media|srv|snap)/[^\s]+|(?:(?<![A-Za-z0-9_])[A-Za-z]:[\\/]|\\\\)[^\s]+)"
)

class ProbeFailureReason(StrEnum):
    """Bounded internal reason for a failed executable version probe."""

    EXECUTABLE_NOT_FOUND = "executable_not_found"
    TIMEOUT = "timeout"
    NONZERO_EXIT = "nonzero_exit"
    EXECUTION_ERROR = "execution_error"
    VERSION_PARSE_FAILURE = "version_parse_failure"
    VERSION_MISMATCH = "version_mismatch"
    PREFERENCE_MISMATCH = "preference_mismatch"


def sanitize_model_name(value: str) -> str:
    """Redact absolute filesystem paths while preserving valid registry/model names."""
    if PurePosixPath(value).is_absolute() or PureWindowsPath(value).is_absolute():
        return "[local path omitted]"
    return value


def redact_text(value: str) -> str:
    """Strip terminal control characters and redact local Unix/Windows paths."""
    cleaned = re.sub(r"[\x00-\x1f\x7f-\x9f]", " ", value)
    return LOCAL_PATH_PATTERN.sub("[local path omitted]", cleaned)


@dataclass(frozen=True)
class CheckResult:
    check_id: str
    category: str
    status: Status
    message: str
    recommendation: str = ""
    required: bool = False
    detected_version: str | None = None
    required_version: str | None = None
    model_name: str | None = None
    message_key: str | None = None
    message_params: dict[str, str] = field(default_factory=dict)
    configuration_sources: tuple[str, ...] = field(
        default=(), repr=False, compare=False
    )
    probe_failure_reason: ProbeFailureReason | None = field(
        default=None, repr=False, compare=False
    )

    def __post_init__(self) -> None:
        if self.probe_failure_reason is not None and not isinstance(
            self.probe_failure_reason, ProbeFailureReason
        ):
            raise TypeError("probe_failure_reason must be a ProbeFailureReason")
        if self.message_key is None:
            object.__setattr__(
                self,
                "message_key",
                f"{self.check_id}.{self.status.value.lower()}",
            )

    def as_dict(self) -> dict[str, Any]:
        result = asdict(self)
        # Internal provenance informs Planner reconciliation but is not part of
        # the stable Doctor JSON 1.0 response.
        result.pop("configuration_sources", None)
        # Probe details are private execution diagnostics, not Doctor schema data.
        result.pop("probe_failure_reason", None)
        result["status"] = self.status.value
        for key in ("message", "recommendation", "detected_version", "model_name"):
            value = result.get(key)
            if isinstance(value, str):
                if key == "model_name":
                    value = sanitize_model_name(value)
                result[key] = redact_text(value)
        return result


@dataclass
class DoctorReport:
    platform: dict[str, str | bool]
    checks: list[CheckResult]

    def as_dict(self) -> dict[str, Any]:
        return {
            "schema_version": "1.0",
            "platform": self.platform,
            "checks": [check.as_dict() for check in self.checks],
            "exit_code": self.exit_code,
            "summary": {
                status.value.lower(): sum(
                    check.status == status for check in self.checks
                )
                for status in Status
            },
        }

    @property
    def has_required_failures(self) -> bool:
        return any(
            check.required and check.status == Status.FAIL for check in self.checks
        )

    @property
    def has_errors(self) -> bool:
        return any(check.status == Status.ERROR for check in self.checks)

    @property
    def has_unverified_required_checks(self) -> bool:
        return any(
            check.required and check.status != Status.PASS for check in self.checks
        )

    @property
    def exit_code(self) -> int:
        if self.has_errors:
            return 2
        if self.has_required_failures:
            return 1
        if self.has_unverified_required_checks:
            return 3
        return 0
