"""Select CI jobs from the paths in the tree GitHub will test."""

import json
import os
import re
import subprocess
import sys
from pathlib import Path

CHECKS = frozenset(
    {"doctor", "api", "web", "e2e", "audit", "api_image", "dashboard_image"}
)
PR_DOCTOR = (
    ("ubuntu-24.04", "3.13"),
    ("ubuntu-24.04", "3.14"),
    ("windows-latest", "3.13"),
)
FULL_DOCTOR = PR_DOCTOR + (
    ("ubuntu-latest", "3.13"),
    ("ubuntu-latest", "3.14"),
    ("windows-latest", "3.14"),
)
# Hosted macOS runners are scarce: queued jobs are often never picked up and GitHub cancels them
# after about 15 minutes, failing the gate for changes that never touch macOS. So a pull request
# or push asks for one macOS job only when platform code changes; the nightly run covers both.
PLATFORM_MACOS = (("macos-latest", "3.14"),)
NIGHTLY_MACOS = PLATFORM_MACOS + (("macos-latest", "3.13"),)
DOCS = frozenset(
    {
        "AGENTS.md",
        "CODE_OF_CONDUCT.md",
        "CONTRIBUTING.md",
        "CONTRIBUTING.zh-TW.md",
        "GLOSSARY.md",
        "LICENSE",
        "MAINTAINERS.md",
        "README.md",
        "README.zh-TW.md",
        "SECURITY.md",
        "e2e/README.md",
        "packages/sdk-python/README.md",
        "tools/evidence_eval/README.md",
        "tools/retrieval_eval/README.md",
        "tools/setup_cli/README.md",
    }
)
API_DOCTOR_INPUTS = frozenset(
    {
        "apps/api/.env.example",
        "apps/api/pyproject.toml",
        "apps/api/src/config.py",
        "apps/api/src/main.py",
        "apps/api/uv.lock",
    }
)
# These paths implement platform discovery, interpreter identity, or OS-specific process behavior.
FULL_DOCTOR_INPUTS = (
    "tools/setup_cli/doctor.py",
    "tools/setup_cli/pyproject.toml",
    "tools/setup_cli/setup.sh",
    "tools/setup_cli/setup_cli/core/commands.py",
    "tools/setup_cli/setup_cli/deployments/local.py",
    "tools/setup_cli/setup_cli/doctor.py",
    "tools/setup_cli/setup_cli/installation/bootstrap.py",
    "tools/setup_cli/setup_cli/installation/command.py",
    "tools/setup_cli/setup_cli/installation/context.py",
    "tools/setup_cli/setup_cli/installation/macos.py",
    "tools/setup_cli/setup_cli/platforms/",
    "tools/setup_cli/uv.lock",
)


def checks_for_path(path):
    checks = _checks_for_component(path)
    # Known vulnerabilities depend on what is locked, not on the code that uses it.
    if checks and path.endswith(("/uv.lock", "/pyproject.toml", "/package.json")):
        checks = checks | {"audit"}
    return checks


def _checks_for_component(path):
    if path in DOCS or path.startswith(".github/assets/"):
        return set()
    if path.startswith("e2e/"):
        return {"web", "e2e"}
    if path.startswith("tools/setup_cli/"):
        return {"doctor"}
    if path.startswith(("tools/embaid_mcp/", "packages/sdk-python/")):
        return {"api"}
    if path.startswith("apps/api/"):
        checks = {"api", "api_image"}
        if path in API_DOCTOR_INPUTS:
            checks.add("doctor")
        if not path.startswith("apps/api/tests/"):
            checks.add("e2e")
        return checks
    if path.startswith("apps/widget/"):
        checks = {"web", "e2e", "api_image", "dashboard_image"}
    elif path.startswith(("apps/dashboard/", "packages/sdk-js/")):
        checks = {"web", "e2e", "dashboard_image"}
    elif path.startswith("apps/landing/"):
        return {"web"}
    elif path == "docker/api.Dockerfile":
        return {"api_image"}
    elif path == "docker/dashboard.Dockerfile":
        return {"dashboard_image"}
    else:
        return CHECKS
    if path.endswith("/package.json"):
        checks.add("doctor")
    return checks


def build_plan(paths):
    # Scheduled/manual runs and unclassifiable changes use every check and matrix entry.
    checks = set(CHECKS) if paths is None else set()
    full_doctor = paths is None
    platform_change = False
    for path in paths or ():
        if any(
            path == item or (item.endswith("/") and path.startswith(item))
            for item in FULL_DOCTOR_INPUTS
        ):
            full_doctor = platform_change = True
        selected = checks_for_path(path)
        checks.update(selected)
        if selected == CHECKS:
            full_doctor = True
    doctor_pairs = ()
    if "doctor" in checks:
        doctor_pairs = FULL_DOCTOR if full_doctor else PR_DOCTOR
        if paths is None:
            doctor_pairs += NIGHTLY_MACOS
        elif platform_change:
            doctor_pairs += PLATFORM_MACOS
    return {
        **{check: check in checks for check in sorted(CHECKS)},
        "doctor_matrix": [
            {"os": os_name, "python-version": version} for os_name, version in doctor_pairs
        ],
    }


def changed_paths(event, before):
    if event == "pull_request":
        # checkout uses the synthetic PR merge commit. Its first parent is the base
        # GitHub actually merged into the tested tree.
        before = "HEAD^1"
    elif event != "push" or not re.fullmatch(r"[0-9a-f]{40}", before) or before == "0" * 40:
        return None
    result = subprocess.run(
        ["git", "diff", "--name-only", "-z", "--no-renames", before, "HEAD", "--"],
        capture_output=True,
        check=False,
    )
    if result.returncode:
        print("Could not determine the changed paths. Running full CI.", file=sys.stderr)
        return None
    return [os.fsdecode(path) for path in result.stdout.split(b"\0") if path]


def failed_jobs(plan, results):
    expected = {
        "doctor": plan["doctor"],
        "api": plan["api"],
        "web": plan["web"],
        "e2e": plan["e2e"],
        "audit": plan["audit"],
        "images": plan["api_image"] or plan["dashboard_image"],
    }
    required_results = {
        "scope": "success",
        **{job: "success" if enabled else "skipped" for job, enabled in expected.items()},
    }
    return [
        f"{name}: expected {required}, got {results.get(name, {}).get('result', 'missing')}"
        for name, required in required_results.items()
        if results.get(name, {}).get("result") != required
    ]


def main():
    if sys.argv[1:] == ["verify"]:
        results = json.loads(os.environ["CI_RESULTS"])
        if results["scope"]["result"] != "success":
            print("CI scope did not succeed.", file=sys.stderr)
            return 1
        failures = failed_jobs(json.loads(results["scope"]["outputs"]["plan"]), results)
        for failure in failures:
            print(failure, file=sys.stderr)
        return int(bool(failures))

    paths = changed_paths(os.environ["GITHUB_EVENT_NAME"], os.environ.get("CI_BEFORE", ""))
    plan = json.dumps(build_plan(paths), separators=(",", ":"))
    print(f"CI plan: {plan}")
    with Path(os.environ["GITHUB_OUTPUT"]).open("a", encoding="utf-8") as output:
        output.write(f"plan={plan}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
