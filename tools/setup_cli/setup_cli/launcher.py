"""Foreground Interactive Launcher CLI; product work starts only after parsing."""

from __future__ import annotations

import argparse
import locale
import math
import os
import signal
import sys
import time
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path

from rich.console import Console

from setup_cli.installation.context import ExecutionContext
from setup_cli.installation.models import CancellationToken
from setup_cli.locales import launcher_messages
from setup_cli.runtime.models import (
    RuntimeExitCode,
    RuntimeResult,
    ServiceOwnership,
    ServiceResultStatus,
    ServiceState,
)
from setup_cli.runtime.session import RuntimeSessionController, SessionPhase
from setup_cli.ui.launcher_terminal import (
    CancellableWizardInteraction,
    InputPollStatus,
    LauncherTerminal,
)
from setup_cli.wizard_orchestrator import WizardOrchestrator, repository_root


def build_parser(language: str = "en") -> argparse.ArgumentParser:
    msg = launcher_messages(language)
    parser = argparse.ArgumentParser(
        prog="launch.sh",
        description=msg["description"],
    )
    parser.add_argument("--lang", choices=("en", "zh-TW"), help=msg["lang"])
    parser.add_argument("--no-browser", action="store_true", help=msg["no_browser"])
    parser.add_argument("--verbose", action="store_true", help=msg["verbose"])
    parser.add_argument("--root", type=Path, default=None, help=argparse.SUPPRESS)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    arguments = list(sys.argv[1:] if argv is None else argv)
    language = _language_hint(arguments)
    parser = build_parser(language)
    try:
        args = parser.parse_args(arguments)
    except SystemExit as error:
        return int(error.code)
    if args.lang is not None:
        language = args.lang
    try:
        root = repository_root(args.root)
    except Exception:  # noqa: BLE001 - do not display raw path errors
        Console().print(launcher_messages(language)["error"])
        return int(RuntimeExitCode.FAILED)
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        Console().print(launcher_messages(language)["non_tty"])
        return int(RuntimeExitCode.INCOMPLETE)
    context = ExecutionContext(root)
    cancellation = CancellationToken()
    with _foreground_signals(cancellation):
        return _run_interactive(
            context,
            language=language,
            no_browser=args.no_browser,
            verbose=args.verbose,
            cancellation=cancellation,
        )


def _run_interactive(
    context: ExecutionContext,
    *,
    language: str,
    no_browser: bool,
    verbose: bool,
    cancellation: CancellationToken,
    console: Console | None = None,
    orchestrator_factory=None,
    input_stream=None,
    readiness_evaluator=None,
    adapter_factory=None,
    controller_factory=None,
    input_poller=None,
    clock=time.monotonic,
    health_interval: float = 5.0,
    input_poll_interval: float = 0.5,
) -> int:
    terminal = LauncherTerminal(
        language=language,
        console=console or Console(),
        cancelled=lambda: cancellation.is_cancelled,
        input_stream=input_stream,
        input_poller=input_poller,
        poll_interval=min(input_poll_interval, 0.2),
    )

    def wizard_runner(current: ExecutionContext, selected_language: str, token):
        wizard_interaction = CancellableWizardInteraction(terminal, verbose=verbose)
        return WizardOrchestrator(
            root=current.repo_root,
            interaction=wizard_interaction,
        ).run(
            language=selected_language,
            verbose=verbose,
            cancellation=token,
        )

    kwargs = {
        "context": context,
        "wizard_runner": wizard_runner,
        "progress_observer": terminal.show_progress,
    }
    if readiness_evaluator is not None:
        kwargs["readiness_evaluator"] = readiness_evaluator
    if adapter_factory is not None:
        kwargs["adapter_factory"] = adapter_factory
    if controller_factory is not None:
        kwargs["controller_factory"] = controller_factory
    controller = None
    desired_exit = int(RuntimeExitCode.FAILED)
    diagnostic_key = None
    classified_startup_result = False
    try:
        terminal.console.print(terminal.messages["title"], style="bold")
        terminal.say("platform")
        terminal.say("starting")
        orchestrator = (orchestrator_factory or _default_orchestrator)(**kwargs)
        run = orchestrator.start(
            language=language,
            approve_setup=terminal.confirm_setup,
            cancellation=cancellation,
            readiness_observer=terminal.show_readiness,
        )
        controller = run.controller
        result = run.result
        if not result.runtime_ready:
            desired_exit = _exit_code(result)
            classified_startup_result = True
            terminal.show_failure(result.error_code, verbose=verbose)
        else:
            terminal.render_result(
                result,
                context=controller.context,
                endpoints=_approved_endpoints(controller),
                verbose=verbose,
            )
            if cancellation.is_cancelled:
                desired_exit = int(RuntimeExitCode.CANCELLED)
            else:
                endpoint = _dashboard_endpoint(controller)
                if not no_browser and endpoint is not None:
                    if cancellation.is_cancelled:
                        desired_exit = int(RuntimeExitCode.CANCELLED)
                    elif not _open_dashboard(controller, endpoint):
                        terminal.show_browser_failure(endpoint)
                elif no_browser:
                    terminal.say("browser_skipped")
                desired_exit = _foreground_menu(
                    controller,
                    terminal,
                    cancellation=cancellation,
                    verbose=verbose,
                    clock=clock,
                    health_interval=health_interval,
                    input_poll_interval=input_poll_interval,
                )
    except KeyboardInterrupt:
        cancellation.cancel()
        desired_exit = int(RuntimeExitCode.CANCELLED)
    except Exception:  # noqa: BLE001 - never expose exception or subprocess data
        if not classified_startup_result:
            desired_exit = int(RuntimeExitCode.FAILED)
        diagnostic_key = "error"
    finally:
        desired_exit = _cleanup_on_exit(
            controller, terminal, desired_exit, cancellation=cancellation
        )

    if diagnostic_key is not None:
        _best_effort_say(terminal, diagnostic_key)
    elif cancellation.is_cancelled and desired_exit == int(RuntimeExitCode.CANCELLED):
        _best_effort_say(terminal, "cancelled")
    return desired_exit


def _default_orchestrator(**kwargs):
    from setup_cli.launcher_orchestrator import LauncherOrchestrator

    return LauncherOrchestrator(**kwargs)


def _foreground_menu(
    controller: RuntimeSessionController,
    terminal: LauncherTerminal,
    *,
    cancellation: CancellationToken,
    verbose: bool,
    clock=time.monotonic,
    health_interval: float = 5.0,
    input_poll_interval: float = 0.5,
) -> int:
    if (
        not math.isfinite(health_interval)
        or health_interval <= 0
        or not math.isfinite(input_poll_interval)
        or input_poll_interval <= 0
    ):
        raise ValueError("foreground intervals must be finite and positive")
    latest = controller.snapshot.result
    pending_exit: int | None = None
    next_health = clock() + health_interval
    display_menu = True

    def inspect_if_due(*, force: bool = False) -> bool:
        nonlocal latest, next_health, pending_exit
        if cancellation.is_cancelled:
            return False
        now = clock()
        if not force and now < next_health:
            return False
        previous = _result_signature(latest)
        latest = controller.inspect(cancelled=lambda: cancellation.is_cancelled)
        next_health = clock() + health_interval
        if latest.runtime_ready:
            pending_exit = None
        elif pending_exit is None:
            pending_exit = _exit_code(latest)
        if _result_signature(latest) != previous:
            terminal.render_result(
                latest,
                context=controller.context,
                endpoints=_approved_endpoints(controller),
                verbose=verbose,
            )
            return True
        return False

    def scheduled_inspection() -> bool:
        return inspect_if_due()

    while True:
        if cancellation.is_cancelled:
            return int(RuntimeExitCode.CANCELLED)
        if inspect_if_due():
            display_menu = True
        if cancellation.is_cancelled:
            return int(RuntimeExitCode.CANCELLED)
        if display_menu:
            terminal.show_menu(ready=bool(latest and latest.runtime_ready))
            display_menu = False
        wait = min(input_poll_interval, max(0.0, next_health - clock()))
        event = terminal.poll_action(wait)
        if cancellation.is_cancelled:
            return int(RuntimeExitCode.CANCELLED)
        if event.status == InputPollStatus.TIMEOUT:
            if inspect_if_due():
                display_menu = True
            continue
        if event.status == InputPollStatus.CANCELLED:
            return int(RuntimeExitCode.CANCELLED)
        if event.status == InputPollStatus.EOF:
            return pending_exit or int(RuntimeExitCode.COMPLETED)
        if event.status == InputPollStatus.PARTIAL_EOF:
            return pending_exit or int(RuntimeExitCode.COMPLETED)
        if event.status == InputPollStatus.ERROR:
            return int(RuntimeExitCode.FAILED)
        if event.status != InputPollStatus.LINE:
            return int(RuntimeExitCode.FAILED)
        if inspect_if_due():
            display_menu = True
        if cancellation.is_cancelled:
            return int(RuntimeExitCode.CANCELLED)
        action = event.line or ""
        if action == "":
            terminal.say("menu_invalid")
            display_menu = True
            continue
        action = action.strip()
        if action == "1":
            if cancellation.is_cancelled:
                return int(RuntimeExitCode.CANCELLED)
            latest = controller.inspect(cancelled=lambda: cancellation.is_cancelled)
            if cancellation.is_cancelled:
                return int(RuntimeExitCode.CANCELLED)
            if latest.runtime_ready:
                pending_exit = None
            elif pending_exit is None:
                pending_exit = _exit_code(latest)
            endpoint = _dashboard_endpoint(controller)
            if not latest.runtime_ready or endpoint is None:
                terminal.say("runtime_not_ready")
            elif cancellation.is_cancelled:
                return int(RuntimeExitCode.CANCELLED)
            elif not _open_dashboard(controller, endpoint):
                terminal.show_browser_failure(endpoint)
            terminal.render_result(
                latest,
                context=controller.context,
                endpoints=_approved_endpoints(controller),
                verbose=verbose,
            )
        elif action == "2":
            terminal.say("inspection")
            latest = controller.inspect(cancelled=lambda: cancellation.is_cancelled)
            if cancellation.is_cancelled:
                return int(RuntimeExitCode.CANCELLED)
            if latest.runtime_ready:
                pending_exit = None
            elif pending_exit is None:
                pending_exit = _exit_code(latest)
            terminal.render_result(
                latest,
                context=controller.context,
                endpoints=_approved_endpoints(controller),
                verbose=verbose,
            )
        elif action == "3":
            if terminal.confirm_restart(on_timeout=scheduled_inspection):
                if cancellation.is_cancelled:
                    return int(RuntimeExitCode.CANCELLED)
                latest = controller.restart(cancelled=lambda: cancellation.is_cancelled)
                next_health = clock() + health_interval
                pending_exit = None if latest.runtime_ready else _exit_code(latest)
                terminal.render_result(
                    latest,
                    context=controller.context,
                    endpoints=_approved_endpoints(controller),
                    verbose=verbose,
                )
        elif action == "4":
            return pending_exit or int(RuntimeExitCode.COMPLETED)
        else:
            terminal.say("menu_invalid")
        display_menu = True


def _cleanup_on_exit(
    controller: RuntimeSessionController | None,
    terminal: LauncherTerminal,
    desired_exit: int,
    cancellation: CancellationToken | None = None,
) -> int:
    if controller is None:
        return desired_exit
    attempted = False
    while True:
        try:
            snapshot = controller.snapshot
            owned_not_confirmed_stopped = bool(
                snapshot.result
                and any(
                    item.ownership == ServiceOwnership.OWNED
                    and not (
                        item.status == ServiceResultStatus.STOPPED
                        and item.state == ServiceState.STOPPED
                    )
                    for item in snapshot.result.services
                )
            )
            needs_stop = (
                bool(snapshot.cleanup_obligations)
                or owned_not_confirmed_stopped
                or bool(snapshot.result and snapshot.result.cleanup_failed)
                or snapshot.phase
                in {
                    SessionPhase.ACTIVE,
                    SessionPhase.DEGRADED,
                    SessionPhase.STARTING,
                    SessionPhase.STOPPING,
                }
            )
            if not needs_stop:
                return desired_exit
            attempted = True
            result = controller.stop()
            obligations = controller.snapshot.cleanup_obligations
            complete = _cleanup_completed(controller.snapshot, result, obligations)
            if complete:
                _best_effort_say(terminal, "stopped")
                if (
                    cancellation is not None
                    and cancellation.is_cancelled
                    and desired_exit == int(RuntimeExitCode.COMPLETED)
                ):
                    return int(RuntimeExitCode.CANCELLED)
                return desired_exit
            _best_effort_say(terminal, "cleanup_failed")
            if not obligations or not _confirm_retry_safely(terminal):
                return int(RuntimeExitCode.FAILED)
        except KeyboardInterrupt:
            # Signal handling normally defers this; retain failure if cleanup itself is interrupted.
            return int(RuntimeExitCode.FAILED)
        except Exception:  # noqa: BLE001 - output or cleanup failures fail closed
            _best_effort_say(terminal, "cleanup_failed")
            try:
                obligations = controller.snapshot.cleanup_obligations
            except Exception:  # noqa: BLE001 - cannot prove a safe retry boundary
                return int(RuntimeExitCode.FAILED)
            if not obligations or not _confirm_retry_safely(terminal):
                return int(RuntimeExitCode.FAILED)
        if attempted and desired_exit == int(RuntimeExitCode.CANCELLED):
            # Cleanup retry still requires an explicit affirmative response.
            continue


def _confirm_retry_safely(terminal: LauncherTerminal) -> bool:
    try:
        return terminal.confirm_cleanup_retry()
    except Exception:  # noqa: BLE001 - terminal failure cannot prevent final failure
        return False


def _cleanup_completed(snapshot, result: RuntimeResult, obligations) -> bool:
    """Judge cleanup independently from the preserved operation outcome."""
    if obligations or result.cleanup_failed:
        return False
    integration = getattr(snapshot, "integration", None)
    if integration is not None and integration.cleanup_failures:
        return False
    return all(
        item.ownership != ServiceOwnership.OWNED
        or (
            item.status == ServiceResultStatus.STOPPED
            and item.state == ServiceState.STOPPED
        )
        for item in result.services
    )


def _best_effort_say(terminal: LauncherTerminal, key: str) -> None:
    try:
        terminal.say(key)
    except Exception:  # noqa: BLE001 - diagnostics must never gate cleanup
        return


def _open_dashboard(controller: RuntimeSessionController, endpoint: str) -> bool:
    approved = _dashboard_endpoint(controller)
    if approved is None or endpoint != approved:
        return False
    try:
        return bool(controller.adapter.open_browser(approved))
    except Exception:  # noqa: BLE001 - browser errors do not affect Runtime
        return False


def _exit_code(result: RuntimeResult) -> int:
    code = result.exit_code
    return int(RuntimeExitCode.FAILED if code is None else code)


def _result_signature(result: RuntimeResult | None) -> tuple | None:
    if result is None:
        return None
    return (
        result.runtime_ready,
        result.session_status,
        result.cleanup_failed,
        result.error_code,
        tuple(
            (item.service_id, item.status, item.state, item.ownership, item.error_code)
            for item in result.services
        ),
    )


def _approved_endpoints(
    controller: RuntimeSessionController,
) -> tuple[str, str] | None:
    baseline = controller.snapshot.approved_baseline
    plan = baseline.service_plan if baseline is not None else None
    if plan is None:
        return None
    return plan.api_endpoint, plan.dashboard_endpoint


def _dashboard_endpoint(controller: RuntimeSessionController) -> str | None:
    endpoints = _approved_endpoints(controller)
    return endpoints[1] if endpoints is not None else None


def _language_hint(arguments: Sequence[str]) -> str:
    for index, argument in enumerate(arguments[:-1]):
        if argument == "--lang" and arguments[index + 1] in {"en", "zh-TW"}:
            return arguments[index + 1]
    raw = (
        os.environ.get("LC_ALL")
        or os.environ.get("LC_MESSAGES")
        or os.environ.get("LANG", "")
    )
    if raw.casefold().startswith(("zh_tw", "zh-tw")):
        return "zh-TW"
    try:
        detected = locale.getlocale()[0] or ""
    except (ValueError, TypeError):
        detected = ""
    return "zh-TW" if detected.casefold().startswith("zh_tw") else "en"


@contextmanager
def _foreground_signals(token: CancellationToken) -> Iterator[None]:
    """Defer SIGINT/SIGTERM to safe foreground boundaries and restore handlers."""
    if threading_current_is_main_thread():
        previous = {}

        def request_cancel(_signum, _frame):
            token.cancel_from_signal()

        try:
            for signum in (signal.SIGINT, signal.SIGTERM):
                previous[signum] = signal.getsignal(signum)
                signal.signal(signum, request_cancel)
            yield
        finally:
            for signum, handler in previous.items():
                signal.signal(signum, handler)
    else:
        yield


def threading_current_is_main_thread() -> bool:
    import threading

    return threading.current_thread() is threading.main_thread()


if __name__ == "__main__":
    raise SystemExit(main())
