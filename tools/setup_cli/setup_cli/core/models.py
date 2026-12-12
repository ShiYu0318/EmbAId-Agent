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
    r"(?:/(?:Users|home|private|tmp|opt/homebrew|Applications|Library|Volumes|usr/local|var/folders)/[^\s]+|(?:[A-Za-z]:[\\/]|\\\\)[^\s]+)"
)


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

    def __post_init__(self) -> None:
        if self.message_key is None:
            object.__setattr__(
                self,
                "message_key",
                f"{self.check_id}.{self.status.value.lower()}",
            )

    def as_dict(self) -> dict[str, Any]:
        result = asdict(self)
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
