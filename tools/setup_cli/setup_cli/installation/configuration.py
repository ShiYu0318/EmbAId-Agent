"""Conservative, UI-independent configuration inspection and change preparation.

Writes are intentionally exposed only as an action handler to be called by an
InstallerAdapter after the InstallationExecutor has authorized that action.
This module does not prompt, mutate process state, or execute commands.
"""

from __future__ import annotations

import ctypes
import hashlib
import os
import re
import secrets
import stat
import tempfile
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from enum import StrEnum
from pathlib import Path, PurePosixPath, PureWindowsPath

from setup_cli.core.http import validate_loopback_http_url
from setup_cli.deployments.local import parse_env_text
from setup_cli.installation.context import ExecutionContext
from setup_cli.installation.executor import ExecutionAuthorization, planning_fingerprint
from setup_cli.installation.models import (
    ActionResult,
    ActionStatus,
    ActionType,
    InstallAction,
    validate_installation_capabilities,
)
from setup_cli.installation.planner import (
    ConfigurationFacts,
    ConfigurationState,
    DEFAULT_CHAT_MODEL,
    PlanningResult,
)

_CONFIG_KEYS = (
    "JWT_SECRET",
    "DEFAULT_CHAT_PROVIDER",
    "DEFAULT_CHAT_MODEL",
    "DEFAULT_EMBEDDING_PROVIDER",
    "DEFAULT_EMBEDDING_MODEL",
    "EMBEDDING_DIMENSIONS",
    "OLLAMA_BASE_URL",
    "QUEUE_ENABLED",
)
_QUEUE_ENABLED_VALUES = {
    "true": True,
    "1": True,
    "yes": True,
    "on": True,
    "false": False,
    "0": False,
    "no": False,
    "off": False,
}
_CHAT_PROVIDERS = frozenset(
    {
        "anthropic",
        "openai",
        "ollama",
        "openrouter",
        "groq",
        "gemini",
        "deepseek",
        "mistral",
        "azure_openai",
        "bedrock",
        "vertex",
        "openai_compatible",
    }
)
_EMBED_PROVIDERS = frozenset(
    {
        "openai",
        "ollama",
        "gemini",
        "openai_compatible",
        "azure_openai",
        "bedrock",
        "vertex",
    }
)
_SAFE_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/@+-]{0,255}$")
_API_DEFAULTS = {
    "JWT_SECRET": "change-me-in-production",
    "OLLAMA_BASE_URL": "http://localhost:11434",
    "DEFAULT_CHAT_PROVIDER": "anthropic",
    "DEFAULT_CHAT_MODEL": "claude-sonnet-5-5",
    "DEFAULT_EMBEDDING_PROVIDER": "openai",
    "DEFAULT_EMBEDDING_MODEL": "text-embedding-3-small",
    "EMBEDDING_DIMENSIONS": "1536",
}
_WIZARD_DEFAULTS = {
    "DEFAULT_CHAT_PROVIDER": "ollama",
    "DEFAULT_CHAT_MODEL": DEFAULT_CHAT_MODEL,
    "DEFAULT_EMBEDDING_PROVIDER": "ollama",
    "DEFAULT_EMBEDDING_MODEL": "nomic-embed-text",
    "EMBEDDING_DIMENSIONS": "768",
    "OLLAMA_BASE_URL": "http://localhost:11434",
}


class ConfigState(StrEnum):
    MISSING = "missing"
    VALID = "valid"
    INCOMPLETE = "incomplete"
    INVALID = "invalid"
    UNKNOWN = "unknown"
    ERROR = "error"
    UNSAFE = "unsafe"


class ChangeKind(StrEnum):
    PRESERVE = "preserve"
    ADD = "add"
    MODIFY = "modify"
    NOOP = "no_change"
    BLOCKED = "blocked"


class SecretAction(StrEnum):
    PRESERVE = "preserve"
    GENERATE = "generate"
    REPLACE = "replace"


@dataclass(frozen=True)
class ConfigurationRequest:
    """Non-secret desired values. None means preserve or use the local defaults."""

    chat_provider: str = "ollama"
    chat_model: str | None = None
    embedding_provider: str = "ollama"
    embedding_model: str | None = None
    embedding_dimension: int | None = None
    ollama_base_url: str | None = None
    queue_enabled: bool | None = None
    replace_invalid_jwt: bool = False

    def __post_init__(self) -> None:
        if self.chat_provider != "ollama" or self.embedding_provider != "ollama":
            raise ValueError("unsupported provider")
        for model in (self.chat_model, self.embedding_model):
            if model is not None and not _safe_model_name(model):
                raise ValueError("model identifier is not safe")
        if self.embedding_dimension is not None and (
            isinstance(self.embedding_dimension, bool)
            or not isinstance(self.embedding_dimension, int)
            or self.embedding_dimension <= 0
        ):
            raise ValueError("embedding dimension must be a positive integer")
        if self.ollama_base_url is not None:
            _validate_ollama_url(self.ollama_base_url)
        if self.queue_enabled is not None and not isinstance(self.queue_enabled, bool):
            raise TypeError("queue_enabled must be a boolean or None")
        if not isinstance(self.replace_invalid_jwt, bool):
            raise TypeError("replace_invalid_jwt must be a boolean")


@dataclass(frozen=True)
class FieldChange:
    key: str
    kind: ChangeKind
    value: str | None = None

    def __post_init__(self) -> None:
        if self.key not in _CONFIG_KEYS:
            raise ValueError("unsupported configuration field")
        if not isinstance(self.kind, ChangeKind):
            raise TypeError("kind must be a ChangeKind")
        if self.key == "JWT_SECRET" and self.value is not None:
            raise ValueError("secret values are never included in change previews")
        if self.value is not None and ("\n" in self.value or "\r" in self.value):
            raise ValueError("display values must be single-line")
        if self.value is not None:
            if self.key in {
                "DEFAULT_CHAT_MODEL",
                "DEFAULT_EMBEDDING_MODEL",
            } and not _safe_model_name(self.value):
                raise ValueError("model value is not safe to display")
            if (
                self.key == "DEFAULT_CHAT_PROVIDER"
                and self.value not in _CHAT_PROVIDERS
            ):
                raise ValueError("chat provider is unsupported")
            if (
                self.key == "DEFAULT_EMBEDDING_PROVIDER"
                and self.value not in _EMBED_PROVIDERS
            ):
                raise ValueError("embedding provider is unsupported")
            if self.key == "OLLAMA_BASE_URL":
                _validate_ollama_url(self.value)
            if self.key == "EMBEDDING_DIMENSIONS" and (
                not self.value.isdigit() or int(self.value) <= 0
            ):
                raise ValueError("embedding dimension must be a positive integer")
            if self.key == "QUEUE_ENABLED" and self.value not in {"true", "false"}:
                raise ValueError("queue setting must be true or false")


@dataclass(frozen=True)
class ConfigurationInspection:
    state: ConfigState
    facts: ConfigurationFacts
    error_code: str | None = None
    config_exists: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.state, ConfigState):
            raise TypeError("state must be a ConfigState")
        if not isinstance(self.facts, ConfigurationFacts):
            raise TypeError("facts must be ConfigurationFacts")
        if self.error_code is not None and not re.fullmatch(
            r"config\.[a-z0-9_.-]+", self.error_code
        ):
            raise ValueError("error_code must be a stable safe code")
        if not isinstance(self.config_exists, bool):
            raise TypeError("config_exists must be a boolean")


@dataclass(frozen=True)
class _Snapshot:
    path: Path = field(repr=False)
    exists: bool
    digest: str = field(repr=False)
    identity: tuple[int, int, int, int, int] | None = field(repr=False)
    raw: bytes = field(repr=False)
    values: Mapping[str, str] = field(repr=False)


@dataclass(frozen=True)
class ConfigurationPreview:
    changes: tuple[FieldChange, ...]
    secret_action: SecretAction
    blocked: bool
    warning_keys: tuple[str, ...] = ()
    error_code: str | None = None
    snapshot_id: str | None = field(default=None, repr=False)

    def __post_init__(self) -> None:
        if any(not isinstance(change, FieldChange) for change in self.changes):
            raise TypeError("changes must contain FieldChange values")
        if not isinstance(self.secret_action, SecretAction) or not isinstance(
            self.blocked, bool
        ):
            raise TypeError("preview status values are invalid")
        if any(
            not re.fullmatch(r"config\.[a-z0-9_.-]+", key) for key in self.warning_keys
        ):
            raise ValueError("warning keys must be stable safe identifiers")
        if self.error_code is not None and not re.fullmatch(
            r"config\.[a-z0-9_.-]+", self.error_code
        ):
            raise ValueError("error_code must be a stable safe code")
        if self.snapshot_id is not None and not re.fullmatch(
            r"[A-Za-z0-9_-]{32}", self.snapshot_id
        ):
            raise ValueError("snapshot_id must be an opaque identifier")


@dataclass(frozen=True)
class _PreparedChange:
    snapshot: _Snapshot = field(repr=False)
    request: ConfigurationRequest = field(repr=False)
    candidate: bytes = field(repr=False)
    preview: ConfigurationPreview = field(repr=False)
    target_values: Mapping[str, str] = field(repr=False)


@dataclass(frozen=True)
class _BackupReceipt:
    preview_id: str = field(repr=False)
    backup_action_id: str
    configure_action_id: str
    repo_root: Path = field(repr=False)
    source_digest: str = field(repr=False)
    source_identity: tuple[int, int, int, int, int] = field(repr=False)
    path: Path = field(repr=False)
    backup_digest: str = field(repr=False)
    backup_identity: tuple[int, int, int, int, int] = field(repr=False)
    backup_id: str


@dataclass(frozen=True)
class _CompletedPreview:
    preview: ConfigurationPreview = field(repr=False)
    target_values: Mapping[str, str] = field(repr=False)
    secret_must_be_valid: bool


@dataclass(frozen=True)
class ConfigurationWriteResult:
    success: bool
    error_code: str | None = None
    backup_id: str | None = None
    facts: ConfigurationFacts | None = None
    action_id: str | None = None
    action_type: ActionType | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.success, bool):
            raise TypeError("success must be a boolean")
        if self.facts is not None and not isinstance(self.facts, ConfigurationFacts):
            raise TypeError("facts must be ConfigurationFacts or None")
        if (self.action_id is None) != (self.action_type is None):
            raise ValueError("verified action identity must be complete")
        if self.action_id is not None and (
            not isinstance(self.action_id, str)
            or not self.action_id.strip()
            or not isinstance(self.action_type, ActionType)
        ):
            raise TypeError("verified action identity is invalid")
        safe_codes = {
            "config.action_failed",
            "config.authorization_invalid",
            "config.backup_failed",
            "config.backup_required",
            "config.candidate_validation_failed",
            "config.concurrent_modification",
            "config.dotenv_not_safely_editable",
            "config.invalid",
            "config.jwt_secret_invalid",
            "config.other_provider_preserved",
            "config.post_write_validation_failed",
            "config.platform_unsupported",
            "config.process_environment_conflict",
            "config.provider_model_association_unknown",
            "config.preview_blocked",
            "config.preview_expired",
            "config.preview_plan_mismatch",
            "config.interpolation_conflict",
            "config.embedding_dimension_choice_required",
            "config.read_failed",
            "config.replace_failed",
            "config.state_unconfirmed",
            "config.unsafe_endpoint",
            "config.unsafe_path",
            "config.unsupported_action",
            "config.write_failed",
        }
        if self.error_code is not None and self.error_code not in safe_codes:
            raise ValueError("error_code must be a stable safe code")
        if not self.success and self.error_code is None:
            raise ValueError("failed configuration operation requires an error code")
        if self.backup_id is not None and not re.fullmatch(
            r"api-env-[0-9a-f]{32}\.bak", self.backup_id
        ):
            raise ValueError("backup_id must be an opaque safe identifier")

    def to_action_result(self, action: InstallAction) -> ActionResult:
        """Create safe Executor metadata tied to the action actually verified."""
        if not isinstance(action, InstallAction):
            raise TypeError("action must be an InstallAction")
        success = self.success and (
            self.action_id == action.action_id
            and self.action_type == action.action_type
            and (action.action_type != ActionType.CONFIGURE or self.facts is not None)
        )
        error_code = self.error_code
        if self.success and not success:
            error_code = "config.action_failed"
        if action.action_type == ActionType.VERIFY and (
            self.action_id != action.action_id
            or self.action_type != action.action_type
            or not set(action.check_ids)
            <= {"config.env", "config.required", "config.provider"}
        ):
            success = False
            error_code = "config.invalid"
        return ActionResult(
            action_id=action.action_id,
            status=ActionStatus.SUCCESS if success else ActionStatus.FAILED,
            message_key="configuration.action.succeeded"
            if success
            else "configuration.action.failed",
            satisfied_check_ids=action.check_ids
            if success
            and action.action_type
            in {ActionType.CONFIGURE, ActionType.VERIFY, ActionType.REUSE}
            and self.action_id == action.action_id
            and self.action_type == action.action_type
            else (),
            error_code=None if success else (error_code or "config.action_failed"),
        )

    def for_action(self, action: InstallAction) -> ConfigurationWriteResult:
        """Bind a handler result to the action which actually produced it."""
        return ConfigurationWriteResult(
            self.success,
            self.error_code,
            self.backup_id,
            self.facts,
            action.action_id,
            action.action_type,
        )


def _validate_ollama_url(value: str) -> None:
    normalized, error = validate_loopback_http_url(value)
    if normalized is None or error is not None:
        raise ValueError("Ollama URL must be credential-free loopback HTTP(S)")


def _safe_model_name(value: str) -> bool:
    return bool(
        _SAFE_NAME.fullmatch(value)
        and not PurePosixPath(value).is_absolute()
        and not PureWindowsPath(value).is_absolute()
    )


def _secret_valid(value: str | None) -> bool:
    return bool(value and len(value) >= 32 and value != "change-me-in-production")


def _parse_identity(info: os.stat_result) -> tuple[int, int, int, int, int]:
    return (
        info.st_dev,
        info.st_ino,
        info.st_size,
        info.st_mtime_ns,
        stat.S_IMODE(info.st_mode),
    )


def _safe_update_mode(snapshot: _Snapshot) -> int:
    if snapshot.identity is None:
        return 0o600
    return snapshot.identity[4] & 0o600


def _is_reparse_or_symlink(info: os.stat_result) -> bool:
    if stat.S_ISLNK(info.st_mode):
        return True
    if os.name == "nt":
        attrs = getattr(info, "st_file_attributes", 0)
        if attrs & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400):
            return True
    return False


def _decode_env_bytes(raw: bytes) -> str:
    """Decode UTF-8 dotenv bytes, stripping an optional UTF-8 BOM."""
    if raw.startswith(b"\xef\xbb\xbf"):
        return raw[3:].decode("utf-8")
    return raw.decode("utf-8")


def _windows_move_if_absent(source: str, destination: Path) -> None:
    """Atomically move ``source`` to ``destination`` on Windows only if absent."""
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.MoveFileExW.argtypes = [
        ctypes.c_wchar_p,
        ctypes.c_wchar_p,
        ctypes.c_uint32,
    ]
    kernel32.MoveFileExW.restype = ctypes.c_int
    if not kernel32.MoveFileExW(source, os.fspath(destination), 0):
        error = ctypes.get_last_error()
        raise ctypes.WinError(error)


class ConfigurationManager:
    """Manage only ``<context.repo_root>/apps/api/.env`` and its private backup area.

    ``execute_action`` is an integration hook for an InstallerAdapter invoked by
    the existing authorized Executor. Calling it outside that path is unsupported.
    File checks reduce accidental and common symlink/hardlink hazards; they are not
    a sandbox against a malicious process racing filesystem operations.
    """

    def __init__(
        self, context: ExecutionContext, environ: Mapping[str, str] | None = None
    ):
        self.context = context
        self._live_environment = environ is None
        self._environ = dict(os.environ if environ is None else environ)
        self._backed_up: dict[str, _BackupReceipt] = {}
        self._prepared: dict[str, _PreparedChange] = {}
        self._completed: dict[str, _CompletedPreview] = {}
        self._repo_root = context.repo_root
        try:
            self._repo_identity = self._directory_identity(self._repo_root)
        except OSError:
            self._repo_identity = None

    @property
    def config_path(self) -> Path:
        return self._repo_root / "apps" / "api" / ".env"

    def discard_preview(self, preview: ConfigurationPreview) -> None:
        """Expire a canceled preview and its per-preview backup receipt."""
        if preview.snapshot_id is None:
            return
        self._prepared.pop(preview.snapshot_id, None)
        self._completed.pop(preview.snapshot_id, None)
        self._backed_up.pop(preview.snapshot_id, None)

    @staticmethod
    def _directory_identity(path: Path) -> tuple[int, int]:
        info = path.lstat()
        if not stat.S_ISDIR(info.st_mode):
            raise OSError("repository root is not a directory")
        return info.st_dev, info.st_ino

    def _repository_identity_matches(self) -> bool:
        if self._repo_identity is None:
            return False
        try:
            return self._directory_identity(self._repo_root) == self._repo_identity
        except OSError:
            return False

    def _environment_matches(self) -> bool:
        return not self._live_environment or dict(os.environ) == self._environ

    def inspect(self) -> ConfigurationInspection:
        return self._inspect_with_environment(self._environ)

    def inspect_effective_environment(self) -> ConfigurationInspection:
        """Reinspect using this run's injected env, or the current live env snapshot."""
        environment = dict(os.environ) if self._live_environment else self._environ
        return self._inspect_with_environment(environment)

    def _inspect_with_environment(
        self, environment: Mapping[str, str]
    ) -> ConfigurationInspection:
        try:
            snapshot = self._snapshot(environment)
        except ValueError:
            return ConfigurationInspection(
                ConfigState.INVALID, _unknown_facts(), "config.invalid"
            )
        except (OSError, UnicodeError):
            return ConfigurationInspection(
                ConfigState.ERROR, _unknown_facts(), "config.read_failed"
            )
        if snapshot is None:
            return ConfigurationInspection(
                ConfigState.UNSAFE, _unknown_facts(), "config.unsafe_path"
            )
        values = snapshot.values
        state_facts, state = _safe_facts_and_state(
            values,
            snapshot.exists,
            _profile_configuration_sources(snapshot.raw, environment),
        )
        state_facts = replace(
            state_facts,
            jwt_secret_from_environment=any(
                key.upper() == "JWT_SECRET" for key in environment
            ),
        )
        if state == ConfigState.MISSING:
            return ConfigurationInspection(
                ConfigState.MISSING,
                state_facts,
                config_exists=snapshot.exists,
            )
        return ConfigurationInspection(
            state,
            state_facts,
            None
            if state in {ConfigState.VALID, ConfigState.INCOMPLETE}
            else "config.invalid",
            snapshot.exists,
        )

    def preview(
        self, request: ConfigurationRequest = ConfigurationRequest()
    ) -> ConfigurationPreview:
        try:
            snapshot = self._snapshot()
        except ValueError:
            return _blocked_preview("config.invalid", request)
        except (OSError, UnicodeError):
            return _blocked_preview("config.read_failed", request)
        if snapshot is None:
            return _blocked_preview("config.unsafe_path", request)
        raw_queue = snapshot.values.get("QUEUE_ENABLED")
        if raw_queue is not None and _parse_queue_enabled(raw_queue) is None:
            return _blocked_preview("config.invalid", request, snapshot)
        facts, state = _safe_facts_and_state(
            snapshot.values,
            snapshot.exists,
            _profile_configuration_sources(snapshot.raw, self._environ),
        )
        inspection = ConfigurationInspection(
            state,
            facts,
            None
            if state in {ConfigState.VALID, ConfigState.INCOMPLETE, ConfigState.MISSING}
            else "config.invalid",
            snapshot.exists,
        )
        if inspection.state in {
            ConfigState.ERROR,
            ConfigState.UNSAFE,
            ConfigState.UNKNOWN,
            ConfigState.INVALID,
        }:
            return _blocked_preview(
                inspection.error_code or "config.state_unconfirmed", request, snapshot
            )
        values = dict(snapshot.values)
        changes: list[FieldChange] = []
        warnings: list[str] = []
        current_chat_provider = values.get("DEFAULT_CHAT_PROVIDER")
        current_embedding_provider = values.get("DEFAULT_EMBEDDING_PROVIDER")
        effective_chat_provider = current_chat_provider or "anthropic"
        effective_embedding_provider = current_embedding_provider or "openai"
        if inspection.facts.state == ConfigurationState.VALID_OTHER and (
            request.chat_provider != effective_chat_provider
            or request.embedding_provider != effective_embedding_provider
        ):
            return _blocked_preview(
                "config.other_provider_preserved", request, snapshot
            )
        if inspection.state != ConfigState.MISSING and (
            (current_chat_provider and current_chat_provider != request.chat_provider)
            or (
                current_embedding_provider
                and current_embedding_provider != request.embedding_provider
            )
        ):
            return _blocked_preview(
                "config.other_provider_preserved", request, snapshot
            )
        if (
            values.get("DEFAULT_CHAT_MODEL")
            and not current_chat_provider
            and request.chat_provider != "anthropic"
        ) or (
            values.get("DEFAULT_EMBEDDING_MODEL")
            and not current_embedding_provider
            and request.embedding_provider != "openai"
        ):
            return _blocked_preview(
                "config.provider_model_association_unknown", request, snapshot
            )

        defaults = {
            "DEFAULT_CHAT_PROVIDER": request.chat_provider,
            "DEFAULT_CHAT_MODEL": request.chat_model
            or values.get("DEFAULT_CHAT_MODEL")
            or _WIZARD_DEFAULTS["DEFAULT_CHAT_MODEL"],
            "DEFAULT_EMBEDDING_PROVIDER": request.embedding_provider,
            "DEFAULT_EMBEDDING_MODEL": request.embedding_model
            or values.get("DEFAULT_EMBEDDING_MODEL")
            or _WIZARD_DEFAULTS["DEFAULT_EMBEDDING_MODEL"],
            "OLLAMA_BASE_URL": request.ollama_base_url
            or values.get("OLLAMA_BASE_URL")
            or _WIZARD_DEFAULTS["OLLAMA_BASE_URL"],
        }
        if request.chat_provider != "ollama" and request.embedding_provider != "ollama":
            defaults.pop("OLLAMA_BASE_URL")
        else:
            try:
                _validate_ollama_url(defaults["OLLAMA_BASE_URL"])
            except ValueError:
                return _blocked_preview("config.unsafe_endpoint", request, snapshot)
        current_dim = values.get("EMBEDDING_DIMENSIONS")
        target_dim = request.embedding_dimension
        if target_dim is None:
            if (
                request.embedding_model is not None
                and request.embedding_model != values.get("DEFAULT_EMBEDDING_MODEL")
            ):
                return _blocked_preview(
                    "config.embedding_dimension_choice_required", request, snapshot
                )
            if (
                current_dim
                and values.get("DEFAULT_EMBEDDING_MODEL") is None
                and request.embedding_model is None
            ):
                return _blocked_preview(
                    "config.embedding_dimension_choice_required", request, snapshot
                )
            if current_dim and current_dim.isdigit():
                target_dim = int(current_dim)
            elif (
                defaults["DEFAULT_EMBEDDING_MODEL"]
                == _WIZARD_DEFAULTS["DEFAULT_EMBEDDING_MODEL"]
            ):
                target_dim = int(_WIZARD_DEFAULTS["EMBEDDING_DIMENSIONS"])
            else:
                return _blocked_preview(
                    "config.embedding_dimension_choice_required", request, snapshot
                )
        if target_dim is not None:
            defaults["EMBEDDING_DIMENSIONS"] = str(target_dim)
        for key, desired in defaults.items():
            current = values.get(key)
            if key == "OLLAMA_BASE_URL" and current is None:
                # This matches the API field default; persisting it is unnecessary.
                current = _API_DEFAULTS["OLLAMA_BASE_URL"]
            if current == desired:
                changes.append(FieldChange(key, ChangeKind.PRESERVE, desired))
            elif (
                current
                and inspection.state == ConfigState.VALID
                and key
                in {
                    "DEFAULT_CHAT_MODEL",
                    "DEFAULT_EMBEDDING_MODEL",
                    "EMBEDDING_DIMENSIONS",
                    "OLLAMA_BASE_URL",
                }
                and getattr(
                    request,
                    {
                        "DEFAULT_CHAT_MODEL": "chat_model",
                        "DEFAULT_EMBEDDING_MODEL": "embedding_model",
                        "EMBEDDING_DIMENSIONS": "embedding_dimension",
                        "OLLAMA_BASE_URL": "ollama_base_url",
                    }[key],
                )
                is None
            ):
                changes.append(FieldChange(key, ChangeKind.PRESERVE, current))
            else:
                kind = ChangeKind.ADD if not current else ChangeKind.MODIFY
                changes.append(FieldChange(key, kind, desired))
                if key == "DEFAULT_EMBEDDING_MODEL" and current and current != desired:
                    warnings.append(
                        "config.embedding_model_change_may_invalidate_index"
                    )
                if key == "EMBEDDING_DIMENSIONS" and current and current != desired:
                    warnings.append(
                        "config.embedding_dimension_change_requires_verification"
                    )

        queue_target = request.queue_enabled
        if (
            queue_target is None
            and "QUEUE_ENABLED" not in values
            and inspection.facts.state
            in {ConfigurationState.MISSING, ConfigurationState.INCOMPLETE}
        ):
            # A newly configured local profile must explicitly opt into the
            # inline processing mode supported by this Launcher.
            queue_target = False
        if queue_target is not None:
            queue_value = "true" if queue_target else "false"
            current_queue = values.get("QUEUE_ENABLED")
            if _parse_queue_enabled(current_queue) is queue_target:
                changes.append(
                    FieldChange("QUEUE_ENABLED", ChangeKind.PRESERVE, queue_value)
                )
            else:
                changes.append(
                    FieldChange(
                        "QUEUE_ENABLED",
                        ChangeKind.ADD if current_queue is None else ChangeKind.MODIFY,
                        queue_value,
                    )
                )

        secret = values.get("JWT_SECRET")
        process_secret = next(
            (
                value
                for key, value in self._environ.items()
                if key.upper() == "JWT_SECRET"
            ),
            None,
        )
        if process_secret is not None and not _secret_valid(process_secret):
            return _blocked_preview(
                "config.process_environment_conflict", request, snapshot
            )
        if _secret_valid(secret):
            secret_action = SecretAction.PRESERVE
            changes.append(FieldChange("JWT_SECRET", ChangeKind.PRESERVE))
        elif secret is None or not secret.strip():
            secret_action = SecretAction.GENERATE
            changes.append(FieldChange("JWT_SECRET", ChangeKind.ADD))
        elif request.replace_invalid_jwt:
            secret_action = SecretAction.REPLACE
            changes.append(FieldChange("JWT_SECRET", ChangeKind.MODIFY))
            warnings.append(
                "config.jwt_secret_replacement_requires_individual_confirmation"
            )
        else:
            return _blocked_preview("config.jwt_secret_invalid", request, snapshot)

        # Never persist values shadowed by process environment; otherwise the
        # written file would not be the effective configuration being verified.
        for change in changes:
            env_value = next(
                (v for k, v in self._environ.items() if k.upper() == change.key), None
            )
            if (
                change.value is not None
                and env_value is not None
                and env_value != change.value
            ):
                if change.key == "QUEUE_ENABLED":
                    env_queue = _parse_queue_enabled(env_value)
                    expected_queue = _parse_queue_enabled(change.value)
                    if env_queue is not None and env_queue is expected_queue:
                        continue
                return _blocked_preview(
                    "config.process_environment_conflict", request, snapshot
                )

        try:
            updates = {
                c.key: c.value
                for c in changes
                if c.value is not None
                and c.key != "JWT_SECRET"
                and c.kind in {ChangeKind.ADD, ChangeKind.MODIFY}
            }
            candidate = (
                _apply_known_fields(snapshot.raw, updates) if updates else snapshot.raw
            )
            if updates and not _unmanaged_values_unchanged(
                snapshot.raw, candidate, self._environ
            ):
                return _blocked_preview(
                    "config.interpolation_conflict", request, snapshot
                )
        except (UnicodeError, ValueError):
            return _blocked_preview(
                "config.dotenv_not_safely_editable", request, snapshot
            )
        snapshot_id = secrets.token_urlsafe(24)
        preview = ConfigurationPreview(
            tuple(changes),
            secret_action,
            False,
            tuple(warnings),
            None,
            snapshot_id,
        )
        target_values = {
            change.key: change.value
            for change in preview.changes
            if change.value is not None
        }
        self._prepared[snapshot_id] = _PreparedChange(
            snapshot, request, candidate, preview, target_values
        )
        return preview

    def preview_matches_plan(
        self, planning_result: PlanningResult, preview: ConfigurationPreview
    ) -> bool:
        """Validate one live preview against every configuration action in a plan.

        This is a read-only preflight used before the Executor can start any
        mutation. The Executor and ``execute_action`` still repeat their own
        authorization and snapshot checks at execution time.
        """
        if (
            not planning_result.is_executable
            or planning_result.blocking_issues
            or planning_result.repo_root not in {None, self.context.repo_root}
            or preview.blocked
            or preview.snapshot_id is None
            or not self._repository_identity_matches()
            or not self._environment_matches()
        ):
            return False
        prepared = self._prepared.get(preview.snapshot_id)
        if (
            prepared is None
            or prepared.preview != preview
            or prepared.snapshot.path != self.config_path
            or not self._matches(prepared.snapshot)
        ):
            return False

        actions = tuple(
            action
            for action in planning_result.plan.actions
            if action.action_id.startswith("config.")
        )
        if not actions:
            return False
        for action in actions:
            if not _valid_configuration_action_contract(
                action, planning_result, prepared
            ):
                return False
            target_action = action
            if action.action_type == ActionType.BACKUP:
                target_action = _paired_configure(action, planning_result)
            elif action.action_type == ActionType.VERIFY:
                target_action = _configuration_source(action, planning_result)
            if target_action is None or not _preview_matches_action(
                preview, target_action, prepared.target_values
            ):
                return False
        return True

    def execute_action(
        self,
        action: InstallAction,
        preview: ConfigurationPreview,
        planning_result: PlanningResult,
        authorization: ExecutionAuthorization,
    ) -> ConfigurationWriteResult:
        """Handle CONFIGURE/BACKUP/VERIFY after Executor authorization.

        Configuration actions must have already passed plan and individual
        confirmation checks in InstallationExecutor. This handler deliberately
        accepts no raw file path and no secret-bearing display parameters.
        """
        if preview.blocked or preview.snapshot_id is None:
            return ConfigurationWriteResult(
                False, preview.error_code or "config.preview_blocked"
            )
        prepared = self._prepared.get(preview.snapshot_id)
        completed = self._completed.get(preview.snapshot_id)
        canonical = (
            prepared.preview
            if prepared is not None
            else completed.preview
            if completed
            else None
        )
        if canonical is None or preview != canonical:
            return ConfigurationWriteResult(False, "config.preview_expired")
        planned = next(
            (
                item
                for item in planning_result.plan.actions
                if item.action_id == action.action_id
            ),
            None,
        )
        final_gate = next(
            (
                item
                for item in planning_result.plan.actions
                if item.action_id == "installation.verify"
            ),
            None,
        )
        if (
            not planning_result.is_executable
            or final_gate is None
            or validate_installation_capabilities(
                planning_result.plan, final_gate.check_ids if final_gate else ()
            )
        ):
            return ConfigurationWriteResult(False, "config.preview_plan_mismatch")
        if (
            planned != action
            or (
                planning_result.repo_root is not None
                and planning_result.repo_root != self.context.repo_root
            )
            or (prepared is not None and prepared.snapshot.path != self.config_path)
            or not authorization.plan_confirmed
            or authorization.plan_fingerprint
            != planning_fingerprint(planning_result, self.context)
            or (
                action.action_type in {ActionType.BACKUP, ActionType.CONFIGURE}
                and action.confirmation_type.value != "individual"
            )
            or (
                action.confirmation_type.value == "individual"
                and action.action_id
                not in authorization.individually_confirmed_action_ids
            )
            or (action.action_id, preview.snapshot_id)
            not in authorization.configuration_preview_bindings
            or not self._repository_identity_matches()
            or not self._environment_matches()
        ):
            return ConfigurationWriteResult(False, "config.authorization_invalid")
        if not _valid_configuration_action_contract(action, planning_result, prepared):
            return ConfigurationWriteResult(False, "config.preview_plan_mismatch")
        if action.action_type in {
            ActionType.BACKUP,
            ActionType.CONFIGURE,
            ActionType.REUSE,
            ActionType.VERIFY,
        }:
            configure_action = (
                action
                if action.action_type == ActionType.CONFIGURE
                else action
                if action.action_type == ActionType.REUSE
                else _configuration_source(action, planning_result)
                if action.action_type == ActionType.VERIFY
                else next(
                    (
                        item
                        for item in planning_result.plan.actions
                        if item.action_type == ActionType.CONFIGURE
                    ),
                    None,
                )
            )
            target_values = (
                prepared.target_values
                if prepared is not None
                else completed.target_values
                if completed is not None
                else None
            )
            if (
                configure_action is None
                or target_values is None
                or not _preview_matches_action(preview, configure_action, target_values)
                or (
                    action.action_type == ActionType.REUSE
                    and any(
                        change.kind in {ChangeKind.ADD, ChangeKind.MODIFY}
                        for change in preview.changes
                    )
                )
            ):
                return ConfigurationWriteResult(False, "config.preview_plan_mismatch")
        if action.action_type == ActionType.VERIFY:
            inspection = self.inspect()
            target = (
                prepared.target_values
                if prepared is not None
                else completed.target_values
            )
            secret_required = True
            matches = _inspection_matches_target(inspection, target, secret_required)
            return ConfigurationWriteResult(
                matches,
                None if matches else (inspection.error_code or "config.invalid"),
                facts=inspection.facts,
                action_id=action.action_id,
                action_type=action.action_type,
            )
        if action.action_type == ActionType.REUSE:
            inspection = self.inspect()
            assert prepared is not None
            matches = _inspection_matches_target(
                inspection, prepared.target_values, True
            )
            return ConfigurationWriteResult(
                matches,
                None if matches else (inspection.error_code or "config.invalid"),
                facts=inspection.facts,
                action_id=action.action_id,
                action_type=action.action_type,
            )
        if action.action_type == ActionType.BACKUP:
            assert prepared is not None
            return self._backup(action, preview, prepared, planning_result).for_action(
                action
            )
        if action.action_type != ActionType.CONFIGURE:
            return ConfigurationWriteResult(False, "config.unsupported_action")
        assert prepared is not None
        try:
            result = self._configure(
                action, preview, prepared, planning_result
            ).for_action(action)
            if result.success:
                self._completed[preview.snapshot_id] = _CompletedPreview(
                    preview,
                    prepared.target_values,
                    preview.secret_action != SecretAction.PRESERVE
                    or prepared.request.replace_invalid_jwt,
                )
            return result
        finally:
            self._prepared.pop(preview.snapshot_id, None)

    def _backup(
        self,
        action: InstallAction,
        preview: ConfigurationPreview,
        prepared: _PreparedChange,
        planning_result: PlanningResult,
    ) -> ConfigurationWriteResult:
        snapshot = prepared.snapshot
        if not any(
            change.kind in {ChangeKind.ADD, ChangeKind.MODIFY}
            for change in preview.changes
        ):
            return ConfigurationWriteResult(True)
        if not snapshot.exists:
            return ConfigurationWriteResult(True, backup_id=None)
        if not self._matches(snapshot):
            return ConfigurationWriteResult(False, "config.concurrent_modification")
        backup_dir = self._repo_root / ".setup" / "backups"
        try:
            self._secure_directory(backup_dir)
            backup_name = f"api-env-{secrets.token_hex(16)}.bak"
            target = backup_dir / backup_name
            flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
            if hasattr(os, "O_NOFOLLOW"):
                flags |= os.O_NOFOLLOW
            fd = os.open(target, flags, 0o600)
            try:
                opened = os.fstat(fd)
                if (
                    not stat.S_ISREG(opened.st_mode)
                    or opened.st_nlink != 1
                    or (os.name == "posix" and stat.S_IMODE(opened.st_mode) != 0o600)
                ):
                    raise OSError("unsafe backup file")
                with os.fdopen(fd, "wb") as stream:
                    fd = -1
                    stream.write(snapshot.raw)
                    stream.flush()
                    os.fsync(stream.fileno())
            except Exception:
                target.unlink(missing_ok=True)
                raise
            finally:
                if fd >= 0:
                    os.close(fd)
            if not self._matches(snapshot) or not self._environment_matches():
                target.unlink(missing_ok=True)
                return ConfigurationWriteResult(False, "config.concurrent_modification")
            info = target.lstat()
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                target.unlink(missing_ok=True)
                return ConfigurationWriteResult(False, "config.backup_failed")
            configure = _paired_configure(action, planning_result)
            if configure is None:
                target.unlink(missing_ok=True)
                return ConfigurationWriteResult(False, "config.preview_plan_mismatch")
            self._backed_up[preview.snapshot_id or ""] = _BackupReceipt(
                preview.snapshot_id,
                action.action_id,
                configure.action_id if configure else "",
                self._repo_root,
                snapshot.digest,
                snapshot.identity or (0, 0, 0, 0, 0),
                target,
                hashlib.sha256(snapshot.raw).hexdigest(),
                _parse_identity(info),
                backup_name,
            )
            return ConfigurationWriteResult(True, backup_id=backup_name)
        # Convert unexpected storage failures to a stable safe result; never
        # serialize exception text, and allow process-level interrupts through.
        except Exception:  # noqa: BLE001
            return ConfigurationWriteResult(False, "config.backup_failed")

    def _configure(
        self,
        action: InstallAction,
        preview: ConfigurationPreview,
        prepared: _PreparedChange,
        planning_result: PlanningResult,
    ) -> ConfigurationWriteResult:
        snapshot = prepared.snapshot
        if not self._matches(snapshot) or not self._environment_matches():
            return ConfigurationWriteResult(False, "config.concurrent_modification")
        if not any(
            change.kind in {ChangeKind.ADD, ChangeKind.MODIFY}
            for change in preview.changes
        ):
            inspection = self.inspect()
            matches = _inspection_matches_target(
                inspection, prepared.target_values, True
            )
            return ConfigurationWriteResult(
                matches,
                None if matches else (inspection.error_code or "config.invalid"),
                facts=inspection.facts,
            )
        if snapshot.exists:
            backup_action = _paired_backup(action, planning_result)
            receipt = self._backed_up.get(preview.snapshot_id or "")
            if (
                backup_action is None
                or receipt is None
                or not self._receipt_matches(
                    receipt, preview, action, backup_action, snapshot
                )
            ):
                return ConfigurationWriteResult(False, "config.backup_required")
        temp_name: str | None = None
        fd: int | None = None
        try:
            candidate = prepared.candidate
            secret_action = prepared.preview.secret_action
            if secret_action in {SecretAction.GENERATE, SecretAction.REPLACE}:
                secret = secrets.token_hex(32)
                candidate = _apply_known_fields(candidate, {"JWT_SECRET": secret})
            if not _unmanaged_values_unchanged(snapshot.raw, candidate, self._environ):
                return ConfigurationWriteResult(False, "config.interpolation_conflict")
            parent = snapshot.path.parent
            fd, temp_name = tempfile.mkstemp(prefix=".env.setup-", dir=parent)
            if os.name == "posix":
                if not hasattr(os, "fchmod"):
                    return ConfigurationWriteResult(False, "config.platform_unsupported")
                mode = 0o600 if not snapshot.exists else _safe_update_mode(snapshot)
                os.fchmod(fd, mode)
            elif os.name != "nt":
                return ConfigurationWriteResult(False, "config.platform_unsupported")
            with os.fdopen(fd, "wb") as stream:
                fd = None
                stream.write(candidate)
                stream.flush()
                os.fsync(stream.fileno())
            try:
                candidate_values = _parse_and_validate(
                    _decode_env_bytes(candidate), self._environ
                )
            except (UnicodeError, ValueError):
                return ConfigurationWriteResult(
                    False, "config.candidate_validation_failed"
                )
            if not _values_match_target(candidate_values, prepared.target_values):
                return ConfigurationWriteResult(
                    False, "config.candidate_validation_failed"
                )
            if not self._matches(snapshot) or not self._environment_matches():
                return ConfigurationWriteResult(False, "config.concurrent_modification")
            try:
                if snapshot.exists:
                    os.replace(temp_name, snapshot.path)
                    temp_name = None
                elif os.name == "nt":
                    _windows_move_if_absent(temp_name, snapshot.path)
                    temp_name = None
                else:
                    # link() is an atomic create-if-absent operation on the same
                    # filesystem; unlike replace(), it cannot overwrite a file
                    # created after the snapshot was taken.
                    os.link(temp_name, snapshot.path, follow_symlinks=False)
                    try:
                        os.unlink(temp_name)
                        temp_name = None
                    except OSError:
                        pass
            except OSError:
                return ConfigurationWriteResult(False, "config.replace_failed")
            try:
                written_snapshot = self._snapshot()
                if not self._environment_matches():
                    raise OSError("configuration environment changed")
                if written_snapshot is None or not written_snapshot.exists:
                    raise OSError("written configuration is not a safe file")
                values = _api_effective_values(
                    parse_env_text(
                        _decode_env_bytes(written_snapshot.raw), self._environ
                    )
                )
                facts, state = _safe_facts_and_state(values, True)
            except (OSError, UnicodeError, ValueError):
                return ConfigurationWriteResult(
                    False, "config.post_write_validation_failed"
                )
            if state != ConfigState.VALID or not _values_match_target(
                values, prepared.target_values
            ):
                return ConfigurationWriteResult(
                    False, "config.post_write_validation_failed", facts=facts
                )
            return ConfigurationWriteResult(True, facts=facts)
        # Secret generation and filesystem failures share a safe public code.
        except Exception:  # noqa: BLE001
            return ConfigurationWriteResult(False, "config.write_failed")
        finally:
            if fd is not None:
                try:
                    os.close(fd)
                except OSError:
                    pass
            if temp_name is not None:
                try:
                    os.unlink(temp_name)
                except OSError:
                    pass

    def _snapshot(
        self, environment: Mapping[str, str] | None = None
    ) -> _Snapshot | None:
        environment = self._environ if environment is None else environment
        path = self.config_path
        api_dir = path.parent
        try:
            if not self._repository_identity_matches():
                return None
            api_dir_info = api_dir.lstat()
            apps_dir_info = api_dir.parent.lstat()
            if (
                any(item.is_symlink() for item in (api_dir, api_dir.parent))
                or _is_reparse_or_symlink(api_dir_info)
                or _is_reparse_or_symlink(apps_dir_info)
                or not stat.S_ISDIR(api_dir_info.st_mode)
                or not stat.S_ISDIR(apps_dir_info.st_mode)
                or (
                    hasattr(os, "geteuid")
                    and api_dir_info.st_uid != os.geteuid()
                )
            ):
                return None
            if path.is_symlink():
                return None
            info = path.lstat()
        except FileNotFoundError:
            parsed = _api_effective_values(parse_env_text("", environment))
            values = {key: parsed[key] for key in _CONFIG_KEYS if key in parsed}
            return _Snapshot(
                path, False, hashlib.sha256(b"").hexdigest(), None, b"", values
            )
        if (
            not stat.S_ISREG(info.st_mode)
            or _is_reparse_or_symlink(info)
            or info.st_nlink != 1
            or (hasattr(os, "geteuid") and info.st_uid != os.geteuid())
        ):
            return None
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
        fd = os.open(path, flags)
        try:
            opened = os.fstat(fd)
            if (
                not stat.S_ISREG(opened.st_mode)
                or opened.st_nlink != 1
                or (hasattr(os, "geteuid") and opened.st_uid != os.geteuid())
                or _parse_identity(info) != _parse_identity(opened)
            ):
                raise OSError("configuration changed while being inspected")
            with os.fdopen(fd, "rb") as stream:
                fd = -1
                raw = stream.read()
        finally:
            if fd >= 0:
                os.close(fd)
        after = path.lstat()
        if after.st_nlink != 1 or _parse_identity(info) != _parse_identity(after):
            raise OSError("configuration changed while being inspected")
        text = _decode_env_bytes(raw)
        records = _dotenv_records(text)
        if any(record[0] in _CONFIG_KEYS and "${" in record[3] for record in records):
            raise ValueError("managed setting interpolation is not safe to expose")
        parsed = _api_effective_values(parse_env_text(text, environment))
        values = {key: parsed[key] for key in _CONFIG_KEYS if key in parsed}
        return _Snapshot(
            path,
            True,
            hashlib.sha256(raw).hexdigest(),
            _parse_identity(after),
            raw,
            values,
        )

    def _matches(self, snapshot: _Snapshot) -> bool:
        try:
            current = self._snapshot()
        except (OSError, UnicodeError, ValueError):
            return False
        return (
            current is not None
            and current.exists == snapshot.exists
            and current.digest == snapshot.digest
            and current.identity == snapshot.identity
        )

    def _secure_directory(self, path: Path) -> None:
        setup_dir = self._repo_root / ".setup"
        for directory in (setup_dir, path):
            try:
                info = directory.lstat()
            except FileNotFoundError:
                directory.mkdir(mode=0o700)
                info = directory.lstat()
            if (
                not stat.S_ISDIR(info.st_mode)
                or _is_reparse_or_symlink(info)
                or (os.name == "posix" and stat.S_IMODE(info.st_mode) != 0o700)
                or (hasattr(os, "geteuid") and info.st_uid != os.geteuid())
            ):
                raise OSError("unsafe backup directory")

    def _receipt_matches(
        self,
        receipt: _BackupReceipt,
        preview: ConfigurationPreview,
        configure: InstallAction,
        backup: InstallAction,
        snapshot: _Snapshot,
    ) -> bool:
        if (
            receipt.preview_id != preview.snapshot_id
            or receipt.backup_action_id != backup.action_id
            or receipt.configure_action_id != configure.action_id
            or receipt.repo_root != self._repo_root
            or receipt.source_digest != snapshot.digest
            or receipt.source_identity != snapshot.identity
            or not self._repository_identity_matches()
        ):
            return False
        try:
            for directory in (self._repo_root / ".setup", receipt.path.parent):
                directory_info = directory.lstat()
                if (
                    not stat.S_ISDIR(directory_info.st_mode)
                    or directory.is_symlink()
                    or _is_reparse_or_symlink(directory_info)
                    or (
                        os.name == "posix"
                        and stat.S_IMODE(directory_info.st_mode) != 0o700
                    )
                ):
                    return False
            info = receipt.path.lstat()
            if (
                not stat.S_ISREG(info.st_mode)
                or _is_reparse_or_symlink(info)
                or info.st_nlink != 1
                or (os.name == "posix" and stat.S_IMODE(info.st_mode) != 0o600)
                or _parse_identity(info) != receipt.backup_identity
            ):
                return False
            fd = os.open(receipt.path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
            try:
                stream = os.fdopen(fd, "rb")
                fd = -1
                with stream:
                    opened = os.fstat(stream.fileno())
                    if (
                        not stat.S_ISREG(opened.st_mode)
                        or opened.st_nlink != 1
                        or _parse_identity(opened) != receipt.backup_identity
                    ):
                        return False
                    contents = stream.read()
            finally:
                if fd >= 0:
                    os.close(fd)
            return (
                hashlib.sha256(contents).hexdigest() == receipt.backup_digest
                and contents == snapshot.raw
            )
        except OSError:
            return False


def _unknown_facts() -> ConfigurationFacts:
    return ConfigurationFacts(state=ConfigurationState.UNKNOWN)


def _profile_configuration_sources(
    raw: bytes, environment: Mapping[str, str]
) -> tuple[str, ...]:
    """Return safe provenance labels for explicitly supplied profile fields."""
    profile_keys = {
        "DEFAULT_CHAT_PROVIDER",
        "DEFAULT_CHAT_MODEL",
        "DEFAULT_EMBEDDING_PROVIDER",
        "DEFAULT_EMBEDDING_MODEL",
        "EMBEDDING_DIMENSIONS",
        "OLLAMA_BASE_URL",
    }
    try:
        file_values = parse_env_text(_decode_env_bytes(raw), {})
    except (UnicodeError, ValueError):
        return ("unknown",)
    environment_keys = {key.upper() for key in environment}
    sources = set()
    if profile_keys & environment_keys:
        sources.add("process_environment")
    if profile_keys & file_values.keys():
        sources.add("dotenv")
    return tuple(sorted(sources)) if sources else ("missing",)


def _facts_and_state(
    values: Mapping[str, str],
    exists: bool,
    configuration_sources: tuple[str, ...] = ("unknown",),
) -> tuple[ConfigurationFacts, ConfigState]:
    chat_provider = values.get("DEFAULT_CHAT_PROVIDER") or None
    embedding_provider = values.get("DEFAULT_EMBEDDING_PROVIDER") or None
    chat_model = values.get("DEFAULT_CHAT_MODEL") or None
    embedding_model = values.get("DEFAULT_EMBEDDING_MODEL") or None
    dimension_raw = values.get("EMBEDDING_DIMENSIONS") or None
    url = values.get("OLLAMA_BASE_URL") or None
    queue_raw = values.get("QUEUE_ENABLED")
    queue_enabled = _parse_queue_enabled(queue_raw)
    queue_valid = None if queue_raw is None else queue_enabled is not None
    jwt_ok = _secret_valid(values.get("JWT_SECRET"))
    jwt_value = values.get("JWT_SECRET")
    jwt_present = "JWT_SECRET" in values
    facts_common = {
        "jwt_secret_validated": jwt_ok if jwt_present else None,
        "jwt_secret_present": jwt_present,
        "jwt_secret_empty": jwt_present and not (jwt_value or "").strip(),
        "config_file_exists": exists,
        "configuration_sources": configuration_sources,
        "queue_enabled": queue_enabled,
        "queue_enabled_valid": queue_valid,
        "queue_enabled_present": queue_raw is not None,
    }
    if queue_valid is False:
        return ConfigurationFacts(
            state=ConfigurationState.INVALID, **facts_common
        ), ConfigState.INVALID
    declared_profile = any(
        key in values
        for key in (
            "DEFAULT_CHAT_PROVIDER",
            "DEFAULT_CHAT_MODEL",
            "DEFAULT_EMBEDDING_PROVIDER",
            "DEFAULT_EMBEDDING_MODEL",
            "EMBEDDING_DIMENSIONS",
        )
    )
    if not declared_profile:
        return ConfigurationFacts(
            state=ConfigurationState.MISSING,
            ollama_base_url=url,
            **facts_common,
        ), ConfigState.MISSING
    if (chat_provider is not None and chat_provider not in _CHAT_PROVIDERS) or (
        embedding_provider is not None and embedding_provider not in _EMBED_PROVIDERS
    ):
        return ConfigurationFacts(
            state=ConfigurationState.INVALID,
            **facts_common,
        ), ConfigState.INVALID
    if dimension_raw is not None and (
        not dimension_raw.isdigit() or int(dimension_raw) <= 0
    ):
        return ConfigurationFacts(
            state=ConfigurationState.INVALID,
            **facts_common,
        ), ConfigState.INVALID
    if (
        chat_model is not None
        and not _safe_model_name(chat_model)
        or embedding_model is not None
        and not _safe_model_name(embedding_model)
    ):
        return ConfigurationFacts(
            state=ConfigurationState.INVALID,
            **facts_common,
        ), ConfigState.INVALID
    if chat_provider == "ollama" or embedding_provider == "ollama":
        url = url or _API_DEFAULTS["OLLAMA_BASE_URL"]
        try:
            _validate_ollama_url(url)
        except ValueError:
            return ConfigurationFacts(
                state=ConfigurationState.INVALID,
                **facts_common,
            ), ConfigState.INVALID
    complete = (
        all(
            (
                chat_provider,
                embedding_provider,
                chat_model,
                embedding_model,
                dimension_raw,
            )
        )
        and jwt_ok
    )
    local = chat_provider == embedding_provider == "ollama"
    has_non_ollama_provider = any(
        provider is not None and provider != "ollama"
        for provider in (chat_provider, embedding_provider)
    )
    fact_state = (
        ConfigurationState.VALID_OLLAMA
        if local and complete
        else ConfigurationState.VALID_OTHER
        if has_non_ollama_provider
        else ConfigurationState.INCOMPLETE
    )
    state = ConfigState.VALID if complete else ConfigState.INCOMPLETE
    return ConfigurationFacts(
        state=fact_state,
        chat_model=chat_model,
        embedding_model=embedding_model,
        embedding_dimension=int(dimension_raw) if dimension_raw else None,
        ollama_base_url=url,
        chat_provider=chat_provider,
        embedding_provider=embedding_provider,
        **facts_common,
    ), state


def _safe_facts_and_state(
    values: Mapping[str, str],
    exists: bool,
    configuration_sources: tuple[str, ...] = ("unknown",),
) -> tuple[ConfigurationFacts, ConfigState]:
    try:
        return _facts_and_state(values, exists, configuration_sources)
    except (TypeError, ValueError, OverflowError):
        return ConfigurationFacts(state=ConfigurationState.INVALID), ConfigState.INVALID


def _facts(state: ConfigurationState, values: Mapping[str, str]) -> ConfigurationFacts:
    facts, _ = _facts_and_state(values, False)
    return facts


def _api_effective_values(values: Mapping[str, str]) -> dict[str, str]:
    """Mirror config.py's string validator fallback for known fields only."""
    effective = dict(values)
    for key, value in tuple(effective.items()):
        if key in _API_DEFAULTS and value.startswith("#"):
            effective[key] = _API_DEFAULTS[key]
    return effective


def _blocked_preview(
    code: str, request: ConfigurationRequest, snapshot: _Snapshot | None = None
) -> ConfigurationPreview:
    return ConfigurationPreview(
        (FieldChange("JWT_SECRET", ChangeKind.BLOCKED),),
        SecretAction.PRESERVE,
        True,
        (),
        code,
        None,
    )


def _parse_and_validate(text: str, environ: Mapping[str, str]) -> dict[str, str]:
    values = _api_effective_values(parse_env_text(text, environ))
    _, state = _safe_facts_and_state(values, True)
    if state != ConfigState.VALID:
        raise ValueError("configuration validation failed")
    return values


def _dotenv_records(text: str) -> list[tuple[str, int, int, str, bool]]:
    """Parse the deliberately small dotenv edit subset without re-reading continuation lines."""
    lines = text.splitlines(keepends=True)
    assignment = re.compile(
        r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*?)(?:\r?\n)?$"
    )
    bare_export = re.compile(r"^\s*export\s+[A-Za-z_][A-Za-z0-9_]*\s*(?:\r?\n)?$")
    records: list[tuple[str, int, int, str, bool]] = []
    managed_seen: set[str] = set()
    index = 0
    while index < len(lines):
        line = lines[index]
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or bare_export.fullmatch(line):
            index += 1
            continue
        match = assignment.fullmatch(line)
        if match is None:
            raise ValueError("dotenv syntax is outside the safe edit subset")
        key = match.group(1).upper()
        raw_value = match.group(2).strip()
        start = index
        end = index
        multiline = False
        value = raw_value
        if raw_value.startswith(("'", '"')):
            quote = raw_value[0]
            payload = raw_value[1:]
            close = _find_closing_quote(payload, quote)
            while close is None:
                end += 1
                if end >= len(lines):
                    raise ValueError("unterminated dotenv quote")
                payload += "\n" + lines[end].rstrip("\r\n")
                close = _find_closing_quote(payload, quote)
            tail = payload[close + 1 :]
            if tail.strip() and not tail.lstrip().startswith("#"):
                raise ValueError("unsupported trailing dotenv syntax")
            value = payload[:close]
            multiline = end != start
        elif raw_value.endswith("\\"):
            raise ValueError("dotenv continuation is outside the safe edit subset")
        if key in _CONFIG_KEYS:
            if key in managed_seen:
                raise ValueError("duplicate managed dotenv key")
            managed_seen.add(key)
        records.append((key, start, end, value, multiline))
        index = end + 1
    return records


def _find_closing_quote(value: str, quote: str) -> int | None:
    for index, character in enumerate(value):
        if character != quote:
            continue
        backslashes = 0
        cursor = index - 1
        while cursor >= 0 and value[cursor] == "\\":
            backslashes += 1
            cursor -= 1
        if backslashes % 2 == 0:
            return index
    return None


def _apply_known_fields(raw: bytes, updates: Mapping[str, str]) -> bytes:
    has_bom = raw.startswith(b"\xef\xbb\xbf")
    text = _decode_env_bytes(raw) if raw else ""
    newline = "\r\n" if "\r\n" in text else "\n"
    lines = text.splitlines(keepends=True)
    records = _dotenv_records(text)
    pattern = re.compile(
        r"^(\s*(?:export\s+)?)([A-Za-z_][A-Za-z0-9_]*)(\s*=\s*)(.*?)(\r?\n)?$"
    )
    seen: set[str] = set()
    for key, start, _end, _value, multiline in records:
        if key not in updates:
            continue
        if multiline:
            raise ValueError("multiline managed settings cannot be edited")
        match = pattern.fullmatch(lines[start])
        if match is None:
            raise ValueError("managed setting cannot be safely edited")
        comment = _inline_comment(match.group(4))
        lines[start] = (
            f"{match.group(1)}{match.group(2)}{match.group(3)}"
            f"{_quote(updates[key])}{comment}{match.group(5) or ''}"
        )
        seen.add(key)
    for key, value in updates.items():
        if key not in seen:
            if lines and not lines[-1].endswith(("\n", "\r")):
                lines[-1] += newline
            lines.append(f"{key}={_quote(value)}{newline}")
    encoded = "".join(lines).encode("utf-8")
    return (b"\xef\xbb\xbf" + encoded) if has_bom else encoded


def _unmanaged_values_unchanged(
    original: bytes, candidate: bytes, environ: Mapping[str, str]
) -> bool:
    try:
        before = parse_env_text(_decode_env_bytes(original), environ)
        after = parse_env_text(_decode_env_bytes(candidate), environ)
    except (UnicodeError, ValueError):
        return False
    keys = (before.keys() | after.keys()) - set(_CONFIG_KEYS)
    return all(before.get(key) == after.get(key) for key in keys)


def _quote(value: str) -> str:
    if not value:
        return "''"
    if re.fullmatch(r"[A-Za-z0-9._:/@+-]+", value):
        return value
    return "'" + value.replace("'", "\\'") + "'"


def _preview_matches_action(
    preview: ConfigurationPreview,
    action: InstallAction,
    target_values: Mapping[str, str],
) -> bool:
    if action.action_type not in {ActionType.CONFIGURE, ActionType.REUSE}:
        return False
    params = action.description_params
    fields = {
        "chat_provider": "DEFAULT_CHAT_PROVIDER",
        "chat_model": "DEFAULT_CHAT_MODEL",
        "embedding_provider": "DEFAULT_EMBEDDING_PROVIDER",
        "embedding_model": "DEFAULT_EMBEDDING_MODEL",
        "embedding_dimension": "EMBEDDING_DIMENSIONS",
        "ollama_base_url": "OLLAMA_BASE_URL",
        "queue_enabled": "QUEUE_ENABLED",
    }
    required_params = set(fields) - {"queue_enabled"} | {"jwt_action"}
    if frozenset(params) not in {
        frozenset(required_params),
        frozenset(set(fields) | {"jwt_action"}),
    }:
        return False
    if params.get("jwt_action") != preview.secret_action.value:
        return False
    if (
        target_values.get("DEFAULT_CHAT_PROVIDER") != "ollama"
        or target_values.get("DEFAULT_EMBEDDING_PROVIDER") != "ollama"
    ):
        return False
    return all(
        target_values.get(fields[key]) == params[key] for key in params if key in fields
    )


def _configuration_source(
    action: InstallAction, planning_result: PlanningResult
) -> InstallAction | None:
    by_id = {item.action_id: item for item in planning_result.plan.actions}
    ancestors: set[str] = set()
    pending = list(action.depends_on)
    while pending:
        current = pending.pop()
        if current in ancestors or current not in by_id:
            continue
        ancestors.add(current)
        pending.extend(by_id[current].depends_on)
    sources = [
        by_id[item]
        for item in ancestors
        if by_id[item].action_type in {ActionType.CONFIGURE, ActionType.REUSE}
        and by_id[item].action_id
        in {
            "config.configure",
            "config.models.configure",
            "embedding.dimension.configure",
            "config.reuse",
        }
    ]
    return sources[0] if len(sources) == 1 else None


def _paired_configure(
    backup: InstallAction, planning_result: PlanningResult
) -> InstallAction | None:
    candidates = [
        action
        for action in planning_result.plan.actions
        if action.action_type == ActionType.CONFIGURE
        and backup.action_id in action.depends_on
    ]
    return candidates[0] if len(candidates) == 1 else None


def _paired_backup(
    configure: InstallAction, planning_result: PlanningResult
) -> InstallAction | None:
    candidates = [
        action
        for action in planning_result.plan.actions
        if action.action_type == ActionType.BACKUP
        and action.action_id in configure.depends_on
    ]
    return candidates[0] if len(candidates) == 1 else None


def _has_ancestor(
    action: InstallAction, target_id: str, by_id: Mapping[str, InstallAction]
) -> bool:
    pending = list(action.depends_on)
    seen: set[str] = set()
    while pending:
        current = pending.pop()
        if current == target_id:
            return True
        if current in seen or current not in by_id:
            continue
        seen.add(current)
        pending.extend(by_id[current].depends_on)
    return False


def _valid_configuration_action_contract(
    action: InstallAction,
    planning_result: PlanningResult,
    prepared: _PreparedChange | None,
) -> bool:
    actions = planning_result.plan.actions
    by_id = {item.action_id: item for item in actions}
    config_ids = {
        "config.reuse",
        "config.configure",
        "config.models.configure",
        "embedding.dimension.configure",
    }
    verify_ids = {"config.verify", "config.configure.verify", "config.models.verify"}
    backup_ids = {
        "config.backup",
        "config.configure.backup",
        "config.models.backup",
        "embedding.backup",
    }
    if action.action_type == ActionType.BACKUP:
        if action.action_id not in backup_ids:
            return False
        if _paired_configure(action, planning_result) is None:
            return False
        return prepared is not None
    if action.action_type == ActionType.CONFIGURE:
        if action.action_id not in config_ids or prepared is None:
            return False
        backups = [item for item in actions if item.action_type == ActionType.BACKUP]
        requires_backup = prepared.snapshot.exists and any(
            change.kind in {ChangeKind.ADD, ChangeKind.MODIFY}
            for change in prepared.preview.changes
        )
        if requires_backup and not any(
            item.action_id in action.depends_on for item in backups
        ):
            return False
        return any(
            candidate.action_type == ActionType.VERIFY
            and candidate.action_id in verify_ids
            and set(candidate.check_ids)
            == {"config.env", "config.required", "config.provider"}
            and _has_ancestor(candidate, action.action_id, by_id)
            for candidate in actions
        )
    if action.action_type == ActionType.VERIFY:
        if action.action_id not in verify_ids or not action.check_ids:
            return False
        expected = {
            "config.env",
            "config.required",
            "config.provider",
        }
        if not set(action.check_ids) <= expected:
            return False
        # Verification must be downstream of exactly one configuration mutation
        # or an explicit reuse action, never a free-standing proof.
        ancestors: set[str] = set()
        pending = list(action.depends_on)
        while pending:
            current = pending.pop()
            if current in ancestors or current not in by_id:
                continue
            ancestors.add(current)
            pending.extend(by_id[current].depends_on)
        sources = [
            by_id[item]
            for item in ancestors
            if item in by_id
            and by_id[item].action_type in {ActionType.CONFIGURE, ActionType.REUSE}
            and by_id[item].action_id in config_ids
        ]
        return len(sources) == 1
    if action.action_type == ActionType.REUSE:
        return action.action_id == "config.reuse" and prepared is not None
    return False


def _inspection_matches_target(
    inspection: ConfigurationInspection,
    target_values: Mapping[str, str],
    require_valid_secret: bool,
) -> bool:
    if (
        inspection.state != ConfigState.VALID
        or inspection.facts.state != ConfigurationState.VALID_OLLAMA
    ):
        return False
    actual = {
        "DEFAULT_CHAT_PROVIDER": "ollama",
        "DEFAULT_CHAT_MODEL": inspection.facts.chat_model,
        "DEFAULT_EMBEDDING_PROVIDER": "ollama",
        "DEFAULT_EMBEDDING_MODEL": inspection.facts.embedding_model,
        "EMBEDDING_DIMENSIONS": (
            str(inspection.facts.embedding_dimension)
            if inspection.facts.embedding_dimension is not None
            else None
        ),
        "OLLAMA_BASE_URL": inspection.facts.ollama_base_url,
        "QUEUE_ENABLED": (
            None
            if inspection.facts.queue_enabled is None
            else "true"
            if inspection.facts.queue_enabled
            else "false"
        ),
    }
    for key, expected in target_values.items():
        if key == "JWT_SECRET":
            continue
        if actual.get(key) != expected:
            return False
    return not require_valid_secret or inspection.facts.jwt_secret_validated is True


def _values_match_target(
    values: Mapping[str, str], target_values: Mapping[str, str]
) -> bool:
    for key, expected in target_values.items():
        if key == "JWT_SECRET":
            continue
        actual = values.get(key, _API_DEFAULTS.get(key))
        if key == "QUEUE_ENABLED":
            actual_queue = _parse_queue_enabled(actual)
            expected_queue = _parse_queue_enabled(expected)
            if actual_queue is None or actual_queue is not expected_queue:
                return False
        elif actual != expected:
            return False
    return True


def _parse_queue_enabled(value: str | None) -> bool | None:
    if value is None:
        return None
    return _QUEUE_ENABLED_VALUES.get(value.casefold())


def _inline_comment(value: str) -> str:
    quote: str | None = None
    escaped = False
    for index, char in enumerate(value):
        if escaped:
            escaped = False
            continue
        if char == "\\" and quote != "'":
            escaped = True
            continue
        if quote:
            if char == quote:
                quote = None
        elif char in "'\"":
            quote = char
        elif char == "#" and (index == 0 or value[index - 1].isspace()):
            return value[index - 1 :] if index else value
    return ""


def _has_quote_close(value: str) -> bool:
    quote = value.lstrip()[:1]
    if quote not in {"'", '"'}:
        return True
    escaped = False
    for char in value.lstrip()[1:]:
        if escaped:
            escaped = False
        elif char == "\\":
            escaped = True
        elif char == quote:
            return True
    return False
