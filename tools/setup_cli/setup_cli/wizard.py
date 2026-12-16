"""Interactive installation Wizard CLI entry point.

Run with ``python -B -m setup_cli.wizard`` from the prepared setup_cli runtime.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from setup_cli.installation.models import SetupMode, WizardExitCode
from setup_cli.locales import wizard_messages
from setup_cli.wizard_orchestrator import (
    WizardOrchestrator,
    repository_root,
)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Interactive, authorization-gated local setup for EmbAId Agent."
    )
    parser.add_argument("--lang", choices=("en", "zh-TW"), help="Interface language.")
    parser.add_argument(
        "--mode",
        choices=(SetupMode.QUICK.value, SetupMode.CUSTOM.value),
        help="Setup mode.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Inspect and preview without execution authorization.",
    )
    parser.add_argument(
        "--verbose", action="store_true", help="Show safe operation error codes."
    )
    parser.add_argument(
        "--root",
        type=Path,
        default=None,
        help="Repository root (defaults to the repository containing this module).",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    language = args.lang
    try:
        root = repository_root(args.root)
    except (OSError, ValueError):
        language = language or "en"
        _print_safe(wizard_messages(language)["wizard.diagnostic_error"])
        return int(WizardExitCode.FAILED)

    try:
        from rich.console import Console

        console = Console()
    except Exception:  # noqa: BLE001 - do not leak import details
        _print_safe(wizard_messages(language or "en")["wizard.bootstrap_missing"])
        return int(WizardExitCode.INCOMPLETE)

    interactive = bool(sys.stdin.isatty() and sys.stdout.isatty())
    if not interactive and not args.dry_run:
        _print_safe(wizard_messages(language or "en")["wizard.non_tty"])
        return int(WizardExitCode.INCOMPLETE)
    if not interactive and args.dry_run:
        # Non-interactive dry-runs are inspection only, with conservative defaults.
        language = language or "en"
        mode = SetupMode(args.mode) if args.mode else SetupMode.QUICK
        if mode == SetupMode.CUSTOM:
            _print_safe(wizard_messages(language)["wizard.custom_dryrun_non_tty"])
            return int(WizardExitCode.INCOMPLETE)
    else:
        mode = SetupMode(args.mode) if args.mode else None

    from setup_cli.ui.wizard_terminal import RichWizardInteraction

    interaction = RichWizardInteraction(console, verbose=args.verbose)
    try:
        outcome = WizardOrchestrator(root=root, interaction=interaction).run(
            language=language,
            mode=mode,
            dry_run=args.dry_run,
            verbose=args.verbose,
        )
        return int(outcome.exit_code)
    except KeyboardInterrupt:
        _print_safe(wizard_messages(language or "en")["wizard.interrupted"])
        return int(WizardExitCode.CANCELLED)
    except Exception:  # noqa: BLE001 - CLI boundary never prints exception text
        _print_safe(wizard_messages(language or "en")["wizard.diagnostic_error"])
        return int(WizardExitCode.FAILED)


def _print_safe(message: str) -> None:
    # Avoid depending on Rich while reporting a missing/incomplete CLI runtime.
    print(message)


if __name__ == "__main__":
    raise SystemExit(main())
