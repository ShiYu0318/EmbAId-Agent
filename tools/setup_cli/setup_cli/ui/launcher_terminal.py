"""Bilingual, foreground Rich interaction for the Launcher."""

from __future__ import annotations

import codecs
import os
import re
import select
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum

from rich.console import Console
from rich.table import Table
from rich.text import Text

from setup_cli.installation.context import ExecutionContext
from setup_cli.locales import launcher_messages
from setup_cli.runtime.models import (
    RuntimeProgressEvent,
    RuntimeProgressKind,
    RuntimeResult,
    ServiceOwnership,
    ServiceResult,
    ServiceState,
)
from setup_cli.runtime.readiness import InstallationReadinessReport
from setup_cli.ui.wizard_terminal import RichWizardInteraction
from setup_cli.wizard_orchestrator import WizardCancelled

_CODE = re.compile(r"[a-z][a-z0-9_.-]*\Z")
_SERVICE_LABELS = {
    "ollama": ("Ollama", "Ollama"),
    "backend_api": ("Backend API", "後端 API"),
    "dashboard": ("Dashboard", "Dashboard"),
}


class InputPollStatus(StrEnum):
    LINE = "line"
    DATA = "data"
    TIMEOUT = "timeout"
    EOF = "eof"
    PARTIAL_EOF = "partial_eof"
    CANCELLED = "cancelled"
    ERROR = "error"


@dataclass(frozen=True)
class InputPollResult:
    status: InputPollStatus
    line: str | None = None
    data: bytes | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.status, InputPollStatus):
            raise TypeError("status must be an InputPollStatus")
        if self.status == InputPollStatus.LINE:
            if not isinstance(self.line, str) or self.data is not None:
                raise ValueError("line result requires text and no byte data")
        elif self.status == InputPollStatus.DATA:
            if (
                not isinstance(self.data, bytes)
                or not self.data
                or self.line is not None
            ):
                raise ValueError("data result requires non-empty bytes and no line")
        elif self.line is not None or self.data is not None:
            raise ValueError("non-data input result cannot carry payload")


class LauncherTerminal:
    """Safe screen rendering and cancellable line input without terminal mode changes."""

    def __init__(
        self,
        *,
        language: str,
        console: Console | None = None,
        cancelled: Callable[[], bool] = lambda: False,
        input_stream=None,
        input_poller: Callable[[float], InputPollResult] | None = None,
        poll_interval: float = 0.2,
    ) -> None:
        self.language = language
        self.messages = launcher_messages(language)
        self.console = console or Console()
        self._cancelled = cancelled
        self._input = input_stream if input_stream is not None else sys.stdin
        self._input_poller = input_poller
        self._poll_interval = poll_interval
        self._buffer = ""
        self._decoder = codecs.getincrementaldecoder("utf-8")("replace")
        self._eof = False

    def say(self, key: str, **values: object) -> None:
        template = self.messages.get(key, self.messages["error"])
        try:
            rendered = template.format(**values)
        except (KeyError, ValueError):
            rendered = self.messages["error"]
        self.console.print(Text(rendered))

    def show_readiness(self, report: InstallationReadinessReport | None) -> None:
        if report is None:
            return
        readiness_key = f"readiness.{report.readiness.value}"
        self.say("readiness", state=self.messages.get(readiness_key, "Unknown"))
        if report.missing_requirements:
            self.say("missing", items=", ".join(report.missing_requirements))
        if report.unverified_requirements:
            self.say("unverified")
        for requirement_id in report.error_requirements:
            self.console.print(Text(f"• {requirement_id}"))

    def confirm_setup(self, _report: InstallationReadinessReport) -> bool:
        self.say("setup_prompt")
        return self._yes_no(default=False)

    def confirm_restart(self, on_timeout: Callable[[], None] | None = None) -> bool:
        self.say("restart_warning")
        self.say("restart_confirm")
        return self._yes_no(default=False, on_timeout=on_timeout)

    def confirm_cleanup_retry(self) -> bool:
        self.say("cleanup_retry")
        return self._yes_no(default=False)

    def show_browser_failure(self, endpoint: str) -> None:
        self.say("browser_unavailable")
        self.console.print(Text(endpoint))

    def show_progress(self, event: RuntimeProgressEvent) -> None:
        service = (
            _SERVICE_LABELS[event.service_id.value][
                1 if self.language == "zh-TW" else 0
            ]
            if event.service_id is not None
            else ""
        )
        key_by_kind = {
            RuntimeProgressKind.INSTALLATION_READINESS: "readiness",
            RuntimeProgressKind.PREFLIGHT: "progress_preflight",
            RuntimeProgressKind.SERVICE_START: "progress_starting",
            RuntimeProgressKind.HEALTH_CHECK: "progress_checking",
            RuntimeProgressKind.RUNTIME_READY: "progress_ready",
            RuntimeProgressKind.SERVICE_STOP: "progress_stopping",
            RuntimeProgressKind.RESTART: "progress_restarting",
            RuntimeProgressKind.CLEANUP: "progress_cleanup",
            RuntimeProgressKind.FAILURE: "error",
        }
        key = key_by_kind[event.kind]
        if event.kind == RuntimeProgressKind.FAILURE and event.error_code:
            self.show_failure(event.error_code)
        elif key == "readiness":
            state = (
                self.messages.get(f"readiness.{event.readiness.value}", "Unknown")
                if event.readiness is not None
                else "Unknown"
            )
            self.say(key, state=state)
        elif "{service}" in self.messages.get(key, ""):
            self.say(key, service=service or "service")
        else:
            self.say(key)

    def show_failure(self, code: str | None, *, verbose: bool = False) -> None:
        key = {
            "launcher.platform_unsupported": "unsupported",
            "runtime.setup_incomplete": "exit_incomplete",
            "runtime.startup_cancelled": "cancelled",
            "runtime.readiness_error": "readiness_error",
            "runtime.readiness_evaluation_failed": "readiness_error",
            "runtime.readiness_context_mismatch": "readiness_error",
            "runtime.executable_selection_failed": "readiness_error",
            "runtime.startup_failed": "runtime_not_ready",
            "runtime.startup_timeout": "startup_timeout",
            "runtime.preflight_blocked": "preflight_blocked",
            "runtime.preflight_required": "preflight_blocked",
            "runtime.installation_not_ready": "preflight_blocked",
            "runtime.installation_unverified": "preflight_blocked",
            "runtime.endpoint_conflict": "port_conflict",
            "runtime.port_conflict": "port_conflict",
            "runtime.ollama_reuse_required": "port_conflict",
            "runtime.launch_baseline_changed": "baseline_changed",
            "runtime.configuration_changed": "baseline_changed",
            "runtime.ollama_required_model_missing": "models_missing",
            "runtime.ollama_requirement_missing": "models_missing",
            "runtime.ollama_dimension_mismatch": "models_missing",
            "runtime.health_check_failed": "health_failure",
            "runtime.verification_failed": "health_failure",
            "runtime.process_exited": "health_failure",
            "runtime.cleanup_failed": "cleanup_incomplete",
            "runtime.cleanup_unconfirmed": "cleanup_incomplete",
            "runtime.cleanup_interrupted": "cleanup_incomplete",
            "runtime.setup_failed": "setup_failed",
            "runtime.setup_cleanup_unconfirmed": "cleanup_incomplete",
            "preflight.queue_unsupported": "queue_unsupported",
        }.get(code, "runtime_not_ready")
        self.say(key)
        if verbose and code and _CODE.fullmatch(code):
            self.console.print(Text(f"[{code}]", style="dim"))

    def render_result(
        self,
        result: RuntimeResult,
        *,
        context: ExecutionContext,
        endpoints: tuple[str, str] | None = None,
        verbose: bool = False,
    ) -> None:
        ready = result.runtime_ready
        self.console.print(
            Text(
                self.messages["runtime_ready" if ready else "runtime_degraded"],
                style="bold green" if ready else "bold yellow",
            )
        )
        table = Table(show_header=True, header_style="bold")
        table.add_column(self.messages["service"])
        table.add_column(self.messages["state"])
        table.add_column(self.messages["ownership"])
        table.add_column(self.messages["endpoint"])
        endpoint_map = {}
        if endpoints:
            endpoint_map = {"backend_api": endpoints[0], "dashboard": endpoints[1]}
        if result.services:
            for service in result.services:
                table.add_row(
                    _service_label(service, self.language),
                    _state_label(service.state, self.language),
                    _ownership_label(service.ownership, self.language),
                    endpoint_map.get(service.service_id.value, "—"),
                )
        else:
            self.console.print(Text(self.messages["runtime_not_ready"]))
        self.console.print(table)
        if result.error_code:
            self.show_failure(result.error_code, verbose=verbose)

    def show_menu(self, *, ready: bool) -> None:
        self.console.print(Text(self.messages["menu_title"], style="bold"))
        options = (
            self.messages["menu_open"]
            + ("" if ready else f" ({self.messages['unavailable']})"),
            self.messages["menu_status"],
            self.messages["menu_restart"],
            self.messages["menu_stop"],
        )
        for index, label in enumerate(options, 1):
            self.console.print(f"{index}. {label}")
        self.console.print("› ", end="")

    def poll_action(self, timeout: float) -> InputPollResult:
        """Return a typed line, timeout, EOF, cancellation, or input failure."""
        if self._cancelled():
            return InputPollResult(InputPollStatus.CANCELLED)
        line = self._take_line()
        if line is not None:
            return InputPollResult(InputPollStatus.LINE, line=line)
        if self._eof:
            return InputPollResult(InputPollStatus.EOF)

        deadline = time.monotonic() + max(0.0, timeout)
        while True:
            if self._cancelled():
                return InputPollResult(InputPollStatus.CANCELLED)
            remaining = max(0.0, deadline - time.monotonic())
            event = self._poll_event(remaining)
            if event.status == InputPollStatus.DATA:
                self._buffer += self._decoder.decode(event.data, final=False)
                line = self._take_line()
                if line is not None:
                    return InputPollResult(InputPollStatus.LINE, line=line)
                if time.monotonic() >= deadline:
                    return InputPollResult(InputPollStatus.TIMEOUT)
                continue
            if event.status == InputPollStatus.EOF:
                self._eof = True
                pending_bytes = bool(self._decoder.getstate()[0])
                had_partial_line = bool(self._buffer) or pending_bytes
                self._buffer = ""
                self._decoder.decode(b"", final=True)
                return InputPollResult(
                    InputPollStatus.PARTIAL_EOF
                    if had_partial_line
                    else InputPollStatus.EOF
                )
            return event

    def _poll_event(self, timeout: float) -> InputPollResult:
        if self._input_poller is not None:
            try:
                result = self._input_poller(timeout)
            except Exception:  # noqa: BLE001 - keep input errors structured
                return InputPollResult(InputPollStatus.ERROR)
            if not isinstance(result, InputPollResult):
                return InputPollResult(InputPollStatus.ERROR)
            return result
        try:
            fd = self._input.fileno()
            ready, _, _ = select.select([fd], [], [], timeout)
        except (OSError, ValueError, AttributeError, TypeError):
            return InputPollResult(InputPollStatus.ERROR)
        if not ready:
            return InputPollResult(InputPollStatus.TIMEOUT)
        try:
            chunk = os.read(fd, 4096)
        except OSError:
            return InputPollResult(InputPollStatus.ERROR)
        if not chunk:
            return InputPollResult(InputPollStatus.EOF)
        return InputPollResult(InputPollStatus.DATA, data=chunk)

    def prompt_line(self, prompt: str) -> str:
        self.console.print(prompt, end="")
        while not self._cancelled():
            event = self.poll_action(self._poll_interval)
            if event.status == InputPollStatus.LINE:
                return event.line or ""
            if event.status == InputPollStatus.TIMEOUT:
                continue
            if event.status == InputPollStatus.CANCELLED:
                raise WizardCancelled
            if event.status == InputPollStatus.EOF:
                raise EOFError
            if event.status == InputPollStatus.PARTIAL_EOF:
                raise EOFError
            if event.status == InputPollStatus.ERROR:
                raise OSError("launcher input unavailable")
        raise WizardCancelled

    def _yes_no(
        self,
        *,
        default: bool,
        on_timeout: Callable[[], None] | None = None,
    ) -> bool:
        prompt = "[y/N]: " if not default else "[Y/n]: "
        self.console.print(prompt, end="")
        while not self._cancelled():
            event = self.poll_action(self._poll_interval)
            if event.status == InputPollStatus.TIMEOUT:
                if on_timeout is not None and on_timeout():
                    self.console.print(prompt, end="")
                continue
            if event.status != InputPollStatus.LINE:
                return False
            answer = event.line or ""
            normalized = answer.strip().lower()
            if not normalized:
                return default
            if normalized in {"y", "yes"}:
                return True
            if normalized in {"n", "no"}:
                return False
            self.say("menu_invalid")
        return False

    def _take_line(self, *, final: bool = False) -> str | None:
        if "\n" not in self._buffer:
            return None
        line, self._buffer = self._buffer.split("\n", 1)
        return line.rstrip("\r")


class CancellableWizardInteraction(RichWizardInteraction):
    """Reuse Wizard UI while making every Wizard prompt observe Launcher signals."""

    def __init__(self, terminal: LauncherTerminal, *, verbose: bool = False) -> None:
        super().__init__(terminal.console, verbose=verbose)
        self._launcher_terminal = terminal

    def _input(self, prompt) -> str:
        try:
            return self._launcher_terminal.prompt_line(str(prompt))
        except (EOFError, KeyboardInterrupt, WizardCancelled) as error:
            raise WizardCancelled from error


def _service_label(item: ServiceResult, language: str) -> str:
    pair = _SERVICE_LABELS[item.service_id.value]
    return pair[1 if language == "zh-TW" else 0]


def _state_label(state: ServiceState, language: str) -> str:
    labels = {
        ServiceState.UNKNOWN: ("Unknown", "未知"),
        ServiceState.STOPPED: ("Stopped", "已停止"),
        ServiceState.STARTING: ("Starting", "啟動中"),
        ServiceState.HEALTHY: ("Healthy", "健康"),
        ServiceState.UNHEALTHY: ("Unhealthy", "不健康"),
        ServiceState.STOPPING: ("Stopping", "停止中"),
        ServiceState.FAILED: ("Failed", "失敗"),
    }
    return labels[state][1 if language == "zh-TW" else 0]


def _ownership_label(ownership: ServiceOwnership, language: str) -> str:
    labels = {
        ServiceOwnership.OWNED: ("Launcher owned", "Launcher 管理"),
        ServiceOwnership.EXTERNAL: ("External", "外部服務"),
        ServiceOwnership.UNKNOWN: ("Unknown", "未知"),
    }
    return labels[ownership][1 if language == "zh-TW" else 0]
