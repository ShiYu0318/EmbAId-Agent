import argparse
import sys
from pathlib import Path

from setup_cli.core.models import CheckResult, DoctorReport, Status
from setup_cli.deployments.local import LocalDeployment
from setup_cli.locales import localize_check, messages
from setup_cli.ui.json_output import render_json


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Read-only EmbAId Agent environment diagnostics. Exit codes: "
            "0 all required checks passed; 1 a required check failed; "
            "2 diagnostic error; 3 required checks remain unverified."
        ),
    )
    parser.add_argument(
        "--lang", choices=("en", "zh-TW"), default="en", help="Output language."
    )
    parser.add_argument(
        "--format", choices=("text", "json"), default="text", help="Output format."
    )
    parser.add_argument("--root", type=Path, default=None, help=argparse.SUPPRESS)
    return parser


def _ensure_safe_stdout() -> None:
    """Use UTF-8 on Windows redirected streams so zh-TW text/JSON never raises UnicodeEncodeError."""
    if sys.platform != "win32":
        return
    reconfigure = getattr(sys.stdout, "reconfigure", None)
    if callable(reconfigure):
        encoding = (getattr(sys.stdout, "encoding", "") or "").lower().replace("_", "-")
        if encoding != "utf-8":
            try:
                reconfigure(encoding="utf-8", errors="replace")
            except (OSError, ValueError):
                pass


def main(argv: list[str] | None = None) -> int:
    _ensure_safe_stdout()
    args = build_parser().parse_args(argv)
    root = args.root.resolve() if args.root else Path(__file__).resolve().parents[3]
    try:
        platform_info, checks = LocalDeployment().diagnose(root)
        operating_system = str(platform_info.get("operating_system") or "") or None
        checks = [
            localize_check(check, args.lang, operating_system=operating_system)
            for check in checks
        ]
        report = DoctorReport(platform=platform_info, checks=checks)
        if args.format == "json":
            print(render_json(report))
        else:
            from setup_cli.ui.terminal import render_terminal

            render_terminal(report, args.lang)
        return report.exit_code
    except Exception:  # noqa: BLE001 - keep exception contents out of user-facing diagnostics
        # Never echo exception text: subprocess/network/parser errors can contain secrets.
        report = DoctorReport(
            platform={},
            checks=[
                CheckResult(
                    "doctor.internal",
                    "doctor",
                    Status.ERROR,
                    "Doctor could not complete diagnostics.",
                    "Check the doctor installation and repository configuration.",
                    message_key="doctor.internal.error",
                )
            ],
        )
        report.checks = [localize_check(report.checks[0], args.lang)]
        if args.format == "json":
            sys.stdout.write(render_json(report) + "\n")
        else:
            msg = messages(args.lang)
            print(f"{msg['error_label']}: {report.checks[0].message}")
            print(f"{msg['recommendation']}: {report.checks[0].recommendation}")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
