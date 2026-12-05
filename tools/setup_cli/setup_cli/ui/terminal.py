import re

from rich.console import Console
from rich.table import Table
from rich.text import Text

from setup_cli.core.models import DoctorReport, Status, sanitize_model_name
from setup_cli.locales import check_name, messages, status_label

STYLE = {
    Status.PASS: "green",
    Status.WARNING: "yellow",
    Status.FAIL: "red",
    Status.SKIPPED: "dim",
    Status.ERROR: "bold red",
}


def _safe_text(value: object) -> Text:
    # Rich Text bypasses markup parsing; control sequences are stripped before rendering.
    cleaned = re.sub(r"[\x00-\x1f\x7f-\x9f]", " ", str(value))
    cleaned = re.sub(
        r"(?:/(?:Users|home|private|tmp|opt/homebrew|Applications|Library|Volumes|usr/local|var/folders)/[^\s]+|[A-Za-z]:\\(?:Users\\)?[^\s]+)",
        "[local path omitted]",
        cleaned,
    )
    return Text(cleaned)


def render_terminal(
    report: DoctorReport, language: str, console: Console | None = None
) -> None:
    console = console or Console()
    msg = messages(language)
    console.print(Text(msg["title"], style="bold"))
    system = " · ".join(
        str(report.platform.get(key, "unknown"))
        for key in ("operating_system", "architecture")
    )
    console.print(
        _safe_text(
            f"{system} · Python {report.platform.get('python_version', 'unknown')}"
        )
    )
    table = Table(show_header=True, header_style="bold")
    table.add_column(msg["check"], overflow="fold")
    table.add_column(msg["status"])
    table.add_column(msg["details"], overflow="fold")
    for check in report.checks:
        detail_lines = [check.message]
        if check.detected_version:
            detail_lines.append(f"{msg['detected_version']}: {check.detected_version}")
        if check.required_version:
            detail_lines.append(f"{msg['required_version']}: {check.required_version}")
        if check.required:
            detail_lines.append(f"{msg['required']}: {msg['yes']}")
        else:
            detail_lines.append(f"{msg['required']}: {msg['no']}")
        if check.model_name is not None:
            detail_lines.append(
                f"{msg['model']}: {sanitize_model_name(check.model_name)}"
            )
        if check.recommendation:
            detail_lines.append(f"{msg['recommendation']}: {check.recommendation}")
        table.add_row(
            _safe_text(check_name(check.check_id, language)),
            Text(status_label(language, check.status.value), style=STYLE[check.status]),
            _safe_text("\n".join(detail_lines)),
        )
    console.print(table)
    counts = report.as_dict()["summary"]
    summary = " · ".join(
        f"{status_label(language, status.value)} {counts[status.value.lower()]}"
        for status in Status
    )
    console.print(Text(f"{msg['summary']}: {summary}", style="bold"))
