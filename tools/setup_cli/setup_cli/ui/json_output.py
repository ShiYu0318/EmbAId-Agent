import json

from setup_cli.core.models import DoctorReport


def render_json(report: DoctorReport) -> str:
    return json.dumps(report.as_dict(), ensure_ascii=False, indent=2, sort_keys=True)
