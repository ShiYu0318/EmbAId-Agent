"""Read-only readiness checks for the declared setup CLI runtime."""

from __future__ import annotations

import io
import os
import stat
import sys
from collections.abc import Callable
from pathlib import Path

from setup_cli.installation.context import ExecutionContext


def cli_bootstrap_ready(
    context: ExecutionContext,
    *,
    prefix: Path | None = None,
    python_version: tuple[int, ...] | None = None,
    console_factory: Callable | None = None,
) -> bool:
    """Return whether this process can run the declared Rich-based CLI.

    This validates the CLI venv identity and instantiates Rich's Console against
    an in-memory stream. It performs no package installation or filesystem writes.
    Optional arguments are injection seams for deterministic tests.
    """
    try:
        expected_candidate = context.repo_root / "tools" / "setup_cli" / ".venv"
        actual_candidate = Path(
            os.path.abspath(os.fspath(prefix if prefix is not None else sys.prefix))
        )
        # Resolve only parent components (such as macOS /var -> /private/var).
        # Keeping the final component intact lets lstat reject a venv symlink.
        expected_prefix = (
            expected_candidate.parent.resolve(strict=True) / expected_candidate.name
        )
        actual_prefix = (
            actual_candidate.parent.resolve(strict=True) / actual_candidate.name
        )
        expected_identity = expected_prefix.lstat()
        is_reparse = os.name == "nt" and bool(
            getattr(expected_identity, "st_file_attributes", 0)
            & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
        )
        version = python_version or sys.version_info[:3]
        if (
            not stat.S_ISDIR(expected_identity.st_mode)
            or is_reparse
            or actual_prefix != expected_prefix
            or version < (3, 13)
        ):
            return False
        if console_factory is None:
            from rich.console import Console

            console_factory = Console
        console_factory(file=io.StringIO(), width=40)
        return True
    except Exception:  # noqa: BLE001 - broken CLI runtime must fail closed
        return False


__all__ = ["cli_bootstrap_ready"]
