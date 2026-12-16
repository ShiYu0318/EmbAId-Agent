"""Rich presentation and conservative terminal prompts for the setup Wizard."""

from __future__ import annotations

import time
from collections.abc import Callable

from rich.console import Console
from rich.progress import (
    BarColumn,
    Progress,
    ProgressColumn,
    SpinnerColumn,
    Task,
    TaskProgressColumn,
    TextColumn,
)
from rich.table import Table
from rich.text import Text

from setup_cli.core.models import DoctorReport, Status
from setup_cli.installation.models import (
    ActionStatus,
    ActionType,
    CommandFailureDiagnostic,
    InstallationStatus,
    PostInstallDiagnostic,
    ProgressEvent,
    SetupMode,
)
from setup_cli.installation.planner import (
    DEFAULT_CHAT_MODEL,
    DEFAULT_EMBEDDING_DIMENSION,
    DEFAULT_EMBEDDING_MODEL,
    ConfigurationFacts,
    ConfigurationState,
    PlannerOptions,
    PlanningResult,
)
from setup_cli.locales import CATALOG, check_name, localize_check, wizard_messages
from setup_cli.ui.terminal import render_terminal
from setup_cli.wizard_orchestrator import WizardCancelled

_MAX_CONFIGURABLE_EMBEDDING_DIMENSION = 1_000_000

_ACTION_MESSAGE_KEYS = {
    action_type: f"wizard.action.{action_type.value}" for action_type in ActionType
}

# Canonical Planner actions are presentation names only; these labels never enter
# the plan, its fingerprint, or authorization.
_ACTION_NAME_KEYS = {
    action_id: f"wizard.action_name.{action_id}"
    for action_id in (
        "platform.verify",
        "bootstrap.verify",
        "homebrew.reuse",
        "homebrew.install",
        "homebrew.skip",
        *(
            f"{tool}.{suffix}"
            for tool in ("node", "pnpm", "uv", "api_python")
            for suffix in ("reuse", "install", "verify")
        ),
        "frontend.reuse",
        "frontend.sync",
        "frontend.verify",
        "api.reuse",
        "api.sync",
        "api.verify",
        "widget.build",
        "widget.verify",
        *(
            f"service.{service}.{suffix}"
            for service in ("api", "frontend")
            for suffix in ("reuse", "skip", "verify")
        ),
        "config.reuse",
        "config.verify",
        "config.configure.backup",
        "config.configure",
        "config.configure.verify",
        "config.models.backup",
        "config.models.configure",
        "config.models.verify",
        "ollama.verify",
        "ollama.reuse",
        "ollama.install",
        "ollama.service.verify",
        "ollama.service.start_temp",
        "ollama.service.stop_temp",
        "model.chat.verify",
        "model.chat.download",
        "model.chat.final_verify",
        "model.embedding.verify",
        "model.embedding.download",
        "model.embedding.final_verify",
        "embedding.dimension.verify",
        "installation.verify",
    )
}


def _action_label(action_id: str, language: str, *, verbose: bool = False) -> str:
    messages = wizard_messages(language)
    key = _ACTION_NAME_KEYS.get(action_id)
    label = (
        messages.get(key, messages["wizard.action_name.other"])
        if key
        else messages["wizard.action_name.other"]
    )
    if key is None:
        return f"{label} ({action_id})"
    return f"{label} ({action_id})" if verbose else label


def _plan_target_values(planning: PlanningResult) -> dict[str, tuple[str, ...]]:
    """Collect unique target values even when a blocking plan has no final gate."""
    values: dict[str, list[str]] = {
        "chat_provider": [],
        "chat_model": [],
        "embedding_provider": [],
        "embedding_model": [],
        "embedding_dimension": [],
        "ollama_base_url": [],
    }
    for action in planning.plan.actions:
        for key, items in values.items():
            value = action.description_params.get(key)
            if value:
                items.append(value)
        if action.model_name:
            if action.action_id.startswith("model.chat."):
                values["chat_model"].append(action.model_name)
            elif (
                action.action_id.startswith("model.embedding.")
                or action.action_id == "embedding.dimension.verify"
            ):
                values["embedding_model"].append(action.model_name)
        if action.service_endpoint:
            values["ollama_base_url"].append(action.service_endpoint)
    return {key: tuple(dict.fromkeys(items)) for key, items in values.items() if items}


class _ActionElapsedColumn(ProgressColumn):
    """Keep one action's elapsed clock stable when its task is replaced."""

    def __init__(
        self, started_at: dict[str, float], clock: Callable[[], float]
    ) -> None:
        super().__init__()
        self._started_at = started_at
        self._clock = clock

    def render(self, task: Task) -> Text:
        action_id = task.fields.get("wizard_action_id")
        start = self._started_at.get(action_id)
        if start is None:
            return Text("00:00")
        return Text(_format_elapsed(start, self._clock()))


def _format_elapsed(started_at: float, now: float) -> str:
    elapsed = max(0, int(now - started_at))
    return f"{elapsed // 60:02}:{elapsed % 60:02}"


class RichWizardInteraction:
    """Terminal interaction using Rich output and standard input prompts.

    Questionary is intentionally not required: the checked-in CLI dependency set
    declares Rich only, so prompts use Rich's safe ``Console.input`` primitive.
    """

    def __init__(
        self, console: Console | None = None, *, verbose: bool = False
    ) -> None:
        self.console = console or Console()
        self._verbose = verbose
        self._language = "en"
        self._progress: Progress | None = None
        self._progress_tasks: dict[str, object] = {}
        self._progress_modes: dict[str, bool] = {}
        self._progress_started_at: dict[str, float] = {}
        self._progress_terminal: set[str] = set()
        self._monotonic = time.monotonic

    def choose_language(self) -> str:
        self.console.print("EmbAId Agent Setup Wizard")
        self.console.print("1) English\n2) 繁體中文")
        answer = self._read_choice("Language [1/2, default 1]: ", {"1", "2"})
        self._language = "en" if answer == "1" else "zh-TW"
        return self._language

    def choose_mode(self, language: str) -> SetupMode:
        self._language = language
        msg = wizard_messages(language)
        self.console.print(
            f"{msg['wizard.mode']}: 1) {msg['wizard.quick']}  2) {msg['wizard.custom']}"
        )
        answer = self._read_choice("[1/2, default 1]: ", {"1", "2"})
        return SetupMode.QUICK if answer == "1" else SetupMode.CUSTOM

    def collect_options(
        self,
        mode: SetupMode,
        report: DoctorReport,
        facts: ConfigurationFacts,
        widget_bundle_present: bool,
        bootstrap_ready: bool,
        language: str,
    ) -> PlannerOptions:
        self._language = language
        msg = wizard_messages(language)
        options = {
            "mode": mode,
            "configuration": facts,
            "widget_bundle_present": widget_bundle_present,
            "bootstrap_ready": bootstrap_ready,
        }
        if mode == SetupMode.QUICK:
            checks = {check.check_id: check for check in report.checks}
            options["prepare_temporary_ollama"] = _quick_temporary_service_choice(
                facts, checks.get("ollama.service")
            )
            return _planner_options(**options)

        checks = {check.check_id: check for check in report.checks}
        configuration_supported = facts.state in {
            ConfigurationState.MISSING,
            ConfigurationState.INCOMPLETE,
            ConfigurationState.VALID_OLLAMA,
        }
        selected: set[str] = set()
        for tool, check_id in (
            ("node", "tool.node"),
            ("pnpm", "tool.pnpm"),
            ("uv", "tool.uv"),
            ("api_python", "tool.python"),
            ("ollama", "ollama.installed"),
        ):
            check = checks.get(check_id)
            repairable_version_mismatch = (
                check is not None
                and check.status == Status.WARNING
                and check.message_key == "tool.version_mismatch"
            )
            if (
                configuration_supported
                and check is not None
                and (check.status == Status.FAIL or repairable_version_mismatch)
                and self._confirm(
                    msg["wizard.custom_tools"].format(tool=msg[f"wizard.tool.{tool}"])
                )
            ):
                selected.add(tool)
        options["selected_installations"] = frozenset(selected)

        queue_repair_needed = (
            facts.state == ConfigurationState.VALID_OLLAMA
            and facts.queue_enabled is None
            and facts.queue_enabled_present is False
        )
        configure = (
            facts.state
            in {
                ConfigurationState.MISSING,
                ConfigurationState.INCOMPLETE,
            }
            or queue_repair_needed
        ) and self._confirm(msg["wizard.configure"])
        options["configure_missing_settings"] = configure
        service_check = checks.get("ollama.service")
        options["prepare_temporary_ollama"] = bool(
            _quick_temporary_service_choice(facts, service_check)
            and self._confirm(msg["wizard.temporary_service"])
        )

        change_models = configuration_supported and self._confirm(
            msg["wizard.change_models"]
        )
        selected_embedding = None
        if change_models:
            chat = self._read_model(
                f"{msg['wizard.chat_model']} [{facts.chat_model or DEFAULT_CHAT_MODEL}]: ",
                field="chat_model",
            )
            selected_embedding = self._read_model(
                f"{msg['wizard.embedding_model']} "
                f"[{facts.embedding_model or DEFAULT_EMBEDDING_MODEL}]: ",
                field="embedding_model",
            )
            if chat is not None:
                options["selected_chat_model"] = chat
            if selected_embedding is not None:
                options["selected_embedding_model"] = selected_embedding
            options["configure_model_selection"] = True

        target_embedding = (
            selected_embedding or facts.embedding_model or DEFAULT_EMBEDDING_MODEL
        )
        embedding_changed = (
            selected_embedding is not None
            and selected_embedding != facts.embedding_model
        )
        dimension_required = embedding_changed or (
            facts.embedding_dimension is None
            and target_embedding != DEFAULT_EMBEDDING_MODEL
            and facts.state
            in {ConfigurationState.MISSING, ConfigurationState.INCOMPLETE}
        )
        choose_dimension = configuration_supported and (
            dimension_required or self._confirm(msg["wizard.change_dimension"])
        )
        if choose_dimension:
            default_dimension = (
                DEFAULT_EMBEDDING_DIMENSION
                if target_embedding == DEFAULT_EMBEDDING_MODEL
                and facts.embedding_dimension is None
                else facts.embedding_dimension
                if not embedding_changed
                else None
            )
            dimension_prompt = msg["wizard.embedding_dimension"]
            if embedding_changed and facts.embedding_dimension is not None:
                self.console.print(
                    msg["wizard.current_dimension_context"].format(
                        dimension=facts.embedding_dimension
                    )
                )
            suffix = f" [{default_dimension}]" if default_dimension else ""
            dimension = self._read_dimension(
                f"{dimension_prompt}{suffix}: ",
                required=dimension_required,
            )
            if dimension is not None:
                options["selected_embedding_dimension"] = dimension
                options["configure_model_selection"] = True
                changed = (
                    facts.embedding_dimension is not None
                    and dimension != facts.embedding_dimension
                )
                if (
                    changed
                    or embedding_changed
                    or (
                        facts.embedding_dimension is None
                        and facts.embedding_model is not None
                    )
                ):
                    if not self._confirm(msg["wizard.confirm_embedding_change"]):
                        raise WizardCancelled
                    options["embedding_change_confirmed"] = True

        if (
            facts.jwt_secret_present is True
            and facts.jwt_secret_validated is False
            and facts.jwt_secret_from_environment is not True
        ):
            options["replace_invalid_jwt"] = self._confirm(msg["wizard.replace_jwt"])
        return _planner_options(**options)

    def _read_model(self, prompt: str, *, field: str) -> str | None:
        messages = wizard_messages(self._language)
        while True:
            value = self._input(prompt).strip()
            if not value:
                return None
            try:
                ConfigurationFacts(**{field: value})
            except (TypeError, ValueError):
                self.console.print(messages["wizard.invalid_input"])
                continue
            return value

    def _read_dimension(self, prompt: str, *, required: bool) -> int | None:
        messages = wizard_messages(self._language)
        while True:
            raw = self._input(prompt).strip()
            if not raw:
                if not required:
                    return None
                self.console.print(messages["wizard.embedding_dimension_required"])
                continue
            if (
                len(raw) > len(str(_MAX_CONFIGURABLE_EMBEDDING_DIMENSION))
                or not raw.isascii()
                or not raw.isdecimal()
            ):
                self.console.print(messages["wizard.invalid_input"])
                continue
            try:
                dimension = int(raw)
            except ValueError:
                self.console.print(messages["wizard.invalid_input"])
                continue
            if dimension <= 0 or dimension > _MAX_CONFIGURABLE_EMBEDDING_DIMENSION:
                self.console.print(messages["wizard.invalid_input"])
                continue
            return dimension

    def show_diagnostics(self, report: DoctorReport, language: str) -> None:
        title = wizard_messages(language)["wizard.doctor"]
        self.console.print(Text(title, style="bold"))
        render_terminal(
            DoctorReport(
                report.platform,
                [localize_check(check, language) for check in report.checks],
            ),
            language,
            self.console,
        )

    def show_plan(
        self,
        planning: PlanningResult,
        language: str,
        preview,
    ) -> None:
        self._language = language
        msg = wizard_messages(language)
        self.console.print(Text(msg["wizard.plan"], style="bold"))
        self.console.print(
            f"{msg['wizard.mode']}: "
            f"{msg['wizard.quick'] if planning.plan.mode == SetupMode.QUICK else msg['wizard.custom']}"
        )
        self.console.print(
            f"{msg['wizard.platform_target']}: {planning.plan.target_platform} · "
            f"{msg['wizard.supported']}: "
            f"{msg['wizard.yes'] if planning.plan.platform_supported else msg['wizard.no']}"
        )
        table = Table(show_header=True, header_style="bold")
        table.add_column(msg["wizard.operation"], overflow="fold")
        table.add_column(msg["wizard.action_details"], overflow="fold")
        table.add_column(msg["wizard.execution"], overflow="fold")
        for action in planning.plan.actions:
            dependencies = (
                ", ".join(action.depends_on)
                if self._verbose
                else (
                    msg["wizard.dependencies_count"].format(
                        count=len(action.depends_on)
                    )
                    if action.depends_on
                    else msg["wizard.none"]
                )
            )
            condition = msg[f"wizard.condition.{action.condition.value}"]
            if (
                action.condition.value == "if_checks_fail"
                and action.action_type == ActionType.DOWNLOAD
            ):
                condition = msg["wizard.condition.missing_model_only"]
            elif action.condition.value == "if_action_started":
                condition = msg["wizard.condition.owned_service_only"]
            details = " · ".join(
                (
                    msg[_ACTION_MESSAGE_KEYS[action.action_type]],
                    msg["wizard.action_required"]
                    if action.required
                    else msg["wizard.action_optional"],
                    msg[
                        {
                            "none": "wizard.confirmation_none",
                            "plan": "wizard.confirmation_plan",
                            "individual": "wizard.confirmation_individual",
                        }[action.confirmation_type.value]
                    ],
                )
            )
            execution = msg["wizard.dependencies_summary"].format(value=dependencies)
            if action.condition.value != "always":
                execution += f" · {condition}"
            if self._verbose:
                if action.condition_check_ids:
                    execution += " · " + msg["wizard.condition_checks"].format(
                        value=", ".join(action.condition_check_ids)
                    )
                if action.condition_action_id:
                    execution += " · " + msg["wizard.condition_action"].format(
                        value=action.condition_action_id
                    )
                if action.condition_source_action_ids:
                    execution += " · " + msg["wizard.condition_sources"].format(
                        value=", ".join(action.condition_source_action_ids)
                    )
            table.add_row(
                Text(_action_label(action.action_id, language, verbose=self._verbose)),
                Text(details),
                Text(execution),
            )
        self.console.print(table)
        target_parts = []
        target_values = _plan_target_values(planning)
        for key, label_key in (
            ("chat_provider", "wizard.chat_provider"),
            ("chat_model", "wizard.chat_target"),
            ("embedding_provider", "wizard.embedding_provider"),
            ("embedding_model", "wizard.embedding_target"),
            ("embedding_dimension", "wizard.dimension"),
            ("ollama_base_url", "wizard.endpoint"),
        ):
            target_values_for_key = target_values.get(key, ())
            if target_values_for_key:
                target_parts.append(
                    f"{msg[label_key]}: {' / '.join(target_values_for_key)}"
                )
        if target_parts:
            self.console.print(
                Text(f"{msg['wizard.plan_target']}: " + " · ".join(target_parts))
            )
        issue_groups: dict[tuple[bool, str, str], list] = {}
        for issue in planning.issues:
            issue_groups.setdefault(
                (issue.blocking, issue.message_key, issue.code), []
            ).append(issue)
        for (blocking, message_key, _code), grouped_issues in issue_groups.items():
            pair = CATALOG.get(message_key)
            description = (
                pair[1 if language == "zh-TW" else 0]
                if pair
                else msg["wizard.untranslated_issue"]
            )
            checks = tuple(
                dict.fromkeys(
                    check_name(issue.check_id, language)
                    for issue in grouped_issues
                    if issue.check_id is not None
                )
            )
            if len(checks) > 1:
                description = f"{description} ({', '.join(checks)})"
            self.console.print(
                Text(
                    f"{msg['wizard.blocking' if blocking else 'wizard.warning']}: "
                    f"{description}"
                )
            )
        if any(
            action.action_id
            in {"node.install", "uv.install", "api_python.install", "ollama.install"}
            for action in planning.plan.actions
        ):
            target_platform = planning.plan.target_platform.casefold()
            if target_platform.startswith("darwin/"):
                self.console.print(Text(msg["wizard.homebrew_warning"]))
            elif target_platform.startswith("linux/"):
                self.console.print(Text(msg["wizard.linux_runtime_note"]))
            elif target_platform.startswith("windows/"):
                self.console.print(Text(msg["wizard.windows_runtime_note"]))
        if any(
            key
            in {
                "config.embedding_model_change_may_invalidate_index",
                "config.embedding_dimension_change_requires_verification",
            }
            for key in (preview.warning_keys if preview is not None else ())
        ):
            self.console.print(Text(msg["wizard.index_warning"]))

        if preview is not None:
            self.console.print(Text(msg["wizard.preview"], style="bold"))
            secret_key = {
                "preserve": "wizard.secret_preserve",
                "generate": "wizard.secret_generate",
                "replace": "wizard.secret_replace",
            }[preview.secret_action.value]
            self.console.print(Text(msg[secret_key]))
            if not preview.changes:
                self.console.print(msg["wizard.no_changes"])
            reusing_config = any(
                action.action_id == "config.reuse" for action in planning.plan.actions
            )
            if reusing_config:
                self.console.print(Text(msg["wizard.configuration_reused_no_write"]))
            else:
                for change in preview.changes:
                    kind_key = f"wizard.change_kind.{change.kind.value}"
                    kind = msg.get(kind_key, msg["wizard.change"])
                    if change.kind.value in {"add", "modify"}:
                        value = f" → {change.value}" if change.value is not None else ""
                    elif change.kind.value == "preserve" and change.value is not None:
                        value = " · " + msg["wizard.change_current_value"].format(
                            value=change.value
                        )
                    else:
                        value = ""
                    self.console.print(Text(f"{kind}: {change.key}{value}"))

    def confirm_plan(self, language: str) -> bool:
        self._language = language
        return self._confirm(wizard_messages(language)["wizard.confirm_plan"])

    def confirm_action(self, action, language: str) -> bool:
        self._language = language
        msg = wizard_messages(language)
        detail = Text(_action_label(action.action_id, language, verbose=self._verbose))
        detail.append(f": {msg['wizard.confirm_action']}")
        if action.model_name:
            detail.append(f" {msg['wizard.model']}: {action.model_name}.")
        if action.service_endpoint:
            detail.append(f" {msg['wizard.endpoint']}: {action.service_endpoint}.")
        if action.action_type == ActionType.DOWNLOAD:
            detail.append(f" {msg['wizard.conditional_download_consent']}")
        return self._confirm(detail)

    def begin_progress(self, language: str) -> None:
        self._progress_started_at.clear()
        self._progress = Progress(
            SpinnerColumn(),
            TextColumn("{task.description}"),
            BarColumn(),
            TaskProgressColumn(),
            _ActionElapsedColumn(self._progress_started_at, self._monotonic),
            console=self.console,
            transient=False,
        )
        self._progress.start()
        self._progress_tasks = {}
        self._progress_modes = {}
        self._progress_terminal = set()

    def progress(self, event: ProgressEvent, language: str) -> None:
        label = _action_label(event.action_id, language, verbose=self._verbose)
        msg = wizard_messages(language)
        status = msg[f"wizard.status.{event.status.value.lower()}"]
        if event.status == ActionStatus.RUNNING:
            if event.action_id in self._progress_terminal:
                return
            determinate = (
                event.completed is not None
                and event.total is not None
                and event.total > 0
                and event.unit not in {"layer", "layers"}
            )
            if event.action_id not in self._progress_started_at:
                self._progress_started_at[event.action_id] = self._monotonic()
            task = self._progress_tasks.get(event.action_id)
            if (
                task is not None
                and self._progress_modes.get(event.action_id) != determinate
                and self._progress is not None
            ):
                self._progress.remove_task(task)
                self._progress_tasks.pop(event.action_id, None)
                self._progress_modes.pop(event.action_id, None)
            if (
                event.action_id not in self._progress_tasks
                and self._progress is not None
            ):
                self._progress_tasks[event.action_id] = self._progress.add_task(
                    Text(label),
                    total=event.total if determinate else None,
                    completed=event.completed if determinate else 0,
                    wizard_action_id=event.action_id,
                )
                self._progress_modes[event.action_id] = determinate
            task = self._progress_tasks.get(event.action_id)
            if task is not None and self._progress is not None:
                description = label
                if determinate and event.unit:
                    description = f"{label} · {event.unit}"
                self._progress.update(
                    task,
                    description=Text(description),
                    total=event.total if determinate else None,
                    completed=event.completed if determinate else 0,
                )
            return
        self._progress_terminal.add(event.action_id)
        task = self._progress_tasks.pop(event.action_id, None)
        self._progress_modes.pop(event.action_id, None)
        started_at = self._progress_started_at.pop(event.action_id, None)
        if task is not None and self._progress is not None:
            self._progress.remove_task(task)
        terminal = Text(f"{label}: {status}")
        if started_at is not None:
            msg = wizard_messages(language)
            terminal.append(
                f" · {msg['wizard.elapsed']}: "
                f"{_format_elapsed(started_at, self._monotonic())}"
            )
        self.console.print(terminal)

    def end_progress(self) -> None:
        progress = self._progress
        self._progress = None
        self._progress_tasks.clear()
        self._progress_modes.clear()
        self._progress_started_at.clear()
        self._progress_terminal.clear()
        if progress is not None:
            progress.stop()

    def show_result(self, result, language: str, verbose: bool = False) -> None:
        msg = wizard_messages(language)
        self.console.print(Text(msg["wizard.result"], style="bold"))
        self.console.print(
            f"{msg['wizard.status']}: {msg[f'wizard.status.{result.status.value.lower()}']}"
        )
        self.console.print(
            Text(
                f"{msg['wizard.ready']}: "
                f"{msg['wizard.yes'] if result.installation_ready else msg['wizard.no']}"
            )
        )
        self.console.print(Text(f"{msg['wizard.exit_code']}: {int(result.exit_code)}"))
        counts = {
            ActionStatus.SUCCESS: 0,
            ActionStatus.FAILED: 0,
            ActionStatus.CANCELLED: 0,
            ActionStatus.SKIPPED: 0,
            ActionStatus.BLOCKED: 0,
        }
        for item in result.action_results:
            if item.status in counts:
                counts[item.status] += 1
        for status, key in (
            (ActionStatus.SUCCESS, "wizard.completed"),
            (ActionStatus.FAILED, "wizard.failed"),
            (ActionStatus.CANCELLED, "wizard.cancelled"),
            (ActionStatus.SKIPPED, "wizard.skipped"),
            (ActionStatus.BLOCKED, "wizard.blocked_actions"),
        ):
            self.console.print(f"{msg[key]}: {counts[status]}")
        for item in result.action_results:
            action_status = msg[f"wizard.status.{item.status.value.lower()}"]
            suffix = f" · {item.error_code}" if item.error_code else ""
            self.console.print(
                Text(
                    f"{_action_label(item.action_id, language, verbose=verbose)}: "
                    f"{action_status}{suffix}"
                )
            )
            diagnostic = getattr(item, "post_install_diagnostic", None)
            if type(diagnostic) is PostInstallDiagnostic:
                tool = msg[f"wizard.tool.{diagnostic.tool.value}"]
                reason = msg[
                    f"wizard.post_install.reason.{diagnostic.failure_reason.value}"
                ]
                self.console.print(
                    Text(
                        msg["wizard.post_install.failed"].format(
                            tool=tool, reason=reason
                        )
                    )
                )
                if verbose:
                    self.console.print(
                        Text(
                            msg["wizard.post_install.details"].format(
                                stage=msg[
                                    f"wizard.post_install.stage.{diagnostic.stage.value}"
                                ],
                                status=msg[
                                    "wizard.post_install.check_status."
                                    f"{diagnostic.check_status.value.lower()}"
                                ],
                                message_key=diagnostic.message_key,
                                version=diagnostic.detected_version
                                or msg["wizard.none"],
                                requirement=diagnostic.required_version
                                or msg["wizard.none"],
                                preferred=diagnostic.preferred_major
                                or msg["wizard.none"],
                                discovery=msg[
                                    f"wizard.post_install.discovery.{diagnostic.executable_discovery.value}"
                                ],
                                path_class=msg[
                                    f"wizard.post_install.path_class.{diagnostic.executable_path_class.value}"
                                ],
                            )
                        )
                    )
            command_diagnostic = getattr(item, "command_failure_diagnostic", None)
            if type(command_diagnostic) is CommandFailureDiagnostic:
                tool = msg[
                    f"wizard.command_failure.tool.{command_diagnostic.tool.value}"
                ]
                reason = msg[
                    f"wizard.command_failure.reason.{command_diagnostic.reason.value}"
                ]
                self.console.print(
                    Text(
                        msg["wizard.command_failure.failed"].format(
                            tool=tool, reason=reason
                        )
                    )
                )
                if verbose:
                    self.console.print(
                        Text(
                            msg["wizard.command_failure.details"].format(
                                stage=msg[
                                    f"wizard.command_failure.stage.{command_diagnostic.stage.value}"
                                ],
                                reason=reason,
                                returncode=(
                                    str(command_diagnostic.returncode)
                                    if command_diagnostic.returncode is not None
                                    else msg["wizard.none"]
                                ),
                                npm_code=(
                                    command_diagnostic.npm_error_code.value
                                    if command_diagnostic.npm_error_code is not None
                                    else msg["wizard.none"]
                                ),
                                stdout_complete=msg[
                                    "wizard.command_failure.boolean."
                                    f"{str(command_diagnostic.stdout_complete).lower()}"
                                ],
                                stderr_complete=msg[
                                    "wizard.command_failure.boolean."
                                    f"{str(command_diagnostic.stderr_complete).lower()}"
                                ],
                                stdout_truncated=msg[
                                    "wizard.command_failure.boolean."
                                    f"{str(command_diagnostic.stdout_truncated).lower()}"
                                ],
                                stderr_truncated=msg[
                                    "wizard.command_failure.boolean."
                                    f"{str(command_diagnostic.stderr_truncated).lower()}"
                                ],
                            )
                        )
                    )
        stop = next(
            (
                item
                for item in result.action_results
                if item.action_id == "ollama.service.stop_temp"
            ),
            None,
        )
        start = next(
            (
                item
                for item in result.action_results
                if item.action_id == "ollama.service.start_temp"
            ),
            None,
        )
        if stop is None or (start is not None and start.owned_service_started is False):
            cleanup = msg["wizard.not_required"]
        else:
            cleanup = msg[f"wizard.status.{stop.status.value.lower()}"]
        self.console.print(f"{msg['wizard.cleanup']}: {cleanup}")
        self.console.print(msg["wizard.runtime_not_ready"])
        for limitation in result.known_limitations:
            self.console.print(Text(f"{msg['wizard.limitation']}: {limitation}"))
        if result.status != InstallationStatus.SUCCESS:
            self.console.print(Text(msg["wizard.next_steps"]))

    def show_message(self, key: str, language: str) -> None:
        messages = wizard_messages(language)
        self.console.print(Text(messages.get(key, messages["wizard.diagnostic_error"])))

    def show_required_action_refusals(
        self, action_ids: tuple[str, ...], language: str
    ) -> None:
        messages = wizard_messages(language)
        self.console.print(Text(messages["wizard.required_consent_missing"]))
        self.console.print(Text(messages["wizard.refused_actions"]))
        for action_id in action_ids:
            self.console.print(
                Text(f"• {_action_label(action_id, language, verbose=self._verbose)}")
            )

    def choose_rediagnosis(self, language: str) -> bool:
        self._language = language
        return self._confirm(wizard_messages(language)["wizard.rediagnose"])

    def _input(self, prompt: str | Text) -> str:
        try:
            return self.console.input(prompt)
        except (EOFError, KeyboardInterrupt) as error:
            raise WizardCancelled from error

    def _read_choice(self, prompt: str, choices: set[str]) -> str:
        while True:
            answer = self._input(prompt).strip() or "1"
            if answer in choices:
                return answer
            self.console.print(wizard_messages(self._language)["wizard.invalid_input"])

    def _confirm(self, prompt: str | Text) -> bool:
        messages = wizard_messages(self._language)
        while True:
            prompt_text = Text()
            if isinstance(prompt, Text):
                prompt_text.append_text(prompt)
            else:
                prompt_text.append(prompt)
            prompt_text.append(
                f" {messages['wizard.confirm_yes']} ({messages['wizard.confirm_no']}): "
            )
            answer = self._input(prompt_text).strip().casefold()
            if answer in {"y", "yes", "是"}:
                return True
            if answer in {"", "n", "no", "否"}:
                return False
            self.console.print(messages["wizard.invalid_input"])


def _planner_options(**kwargs) -> PlannerOptions:
    return PlannerOptions(**kwargs)


def _quick_temporary_service_choice(facts, service_check) -> bool:
    """Recommend the planner's guarded temporary-service path when safe."""
    if service_check is None:
        return False
    if facts.state not in {
        ConfigurationState.MISSING,
        ConfigurationState.INCOMPLETE,
        ConfigurationState.VALID_OLLAMA,
    }:
        return False
    if any(
        provider not in {None, "ollama"}
        for provider in (facts.chat_provider, facts.embedding_provider)
    ):
        return False
    if facts.state == ConfigurationState.INCOMPLETE and any(
        model is not None and provider != "ollama"
        for model, provider in (
            (facts.chat_model, facts.chat_provider),
            (facts.embedding_model, facts.embedding_provider),
        )
    ):
        return False
    if (
        service_check.status == Status.WARNING
        and service_check.message_key == "ollama.service.unreachable"
    ):
        return True
    return (
        facts.state in {ConfigurationState.MISSING, ConfigurationState.INCOMPLETE}
        and service_check.status == Status.SKIPPED
        and service_check.message_key == "ollama.service.not_selected"
    )


__all__ = ["RichWizardInteraction"]
