import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from ci_plan import CHECKS, build_plan, changed_paths, failed_jobs


class CIPlanTests(unittest.TestCase):
    def test_representative_change_routes(self):
        cases = {
            "README.md": set(),
            "AGENTS.md": set(),
            "e2e/tests/visitor-journey.spec.ts": {"web", "e2e"},
            "tools/embaid_mcp/uv.lock": {"api", "audit"},
            "tools/embaid_mcp/server.py": {"api"},
            "packages/sdk-python/README.md": set(),
            "packages/sdk-python/src/embaid/_client.py": {"api"},
            "packages/sdk-python/uv.lock": {"api", "audit"},
            "apps/api/src/rag/rewrite.py": {"api", "api_image", "e2e"},
            "apps/api/tests/test_chat.py": {"api", "api_image"},
            "apps/api/src/config.py": {"api", "api_image", "doctor", "e2e"},
            "apps/api/uv.lock": {"api", "api_image", "doctor", "e2e", "audit"},
            "apps/dashboard/src/app/page.tsx": {"web", "dashboard_image", "e2e"},
            "apps/widget/src/widget.ts": {"web", "api_image", "dashboard_image", "e2e"},
            "apps/widget/package.json": {
                "web", "api_image", "dashboard_image", "doctor", "e2e", "audit",
            },
            "apps/landing/index.html": {"web"},
            "packages/sdk-js/src/index.ts": {"web", "dashboard_image", "e2e"},
            "docker/api.Dockerfile": {"api_image"},
            "docker/dashboard.Dockerfile": {"dashboard_image"},
            "tools/setup_cli/tests/test_doctor.py": {"doctor"},
        }
        for path, expected in cases.items():
            with self.subTest(path=path):
                plan = build_plan([path])
                self.assertEqual({check for check in CHECKS if plan[check]}, expected)

    def test_paths_accumulate_checks(self):
        plan = build_plan(["apps/api/src/rag/rewrite.py", "docker/dashboard.Dockerfile"])
        self.assertTrue(plan["api"])
        self.assertTrue(plan["api_image"])
        self.assertTrue(plan["dashboard_image"])
        self.assertFalse(plan["web"])

    def test_broad_and_unknown_changes_use_full_plan(self):
        full = build_plan(None)
        for path in (
            "pnpm-lock.yaml",
            "package.json",
            ".dockerignore",
            "docker/docker-compose.yml",
            ".github/workflows/ci.yml",
            "new-component/file.py",
        ):
            with self.subTest(path=path):
                plan = build_plan(["tools/setup_cli/tests/test_doctor.py", path])
                self.assertTrue(all(plan[check] for check in CHECKS))
                self.assertEqual(len(plan["doctor_matrix"]), 6)
                self.assertNotIn("macos-latest", {item["os"] for item in plan["doctor_matrix"]})
        self.assertTrue(all(full[check] for check in CHECKS))
        self.assertEqual(len(full["doctor_matrix"]), 8)

    def test_compatibility_changes_use_only_full_doctor_matrix(self):
        smallest = build_plan(["tools/setup_cli/tests/test_doctor.py"])
        full_doctor = build_plan(["tools/setup_cli/setup_cli/deployments/local.py"])
        self.assertEqual(
            {(item["os"], item["python-version"]) for item in smallest["doctor_matrix"]},
            {
                ("ubuntu-24.04", "3.13"),
                ("ubuntu-24.04", "3.14"),
                ("windows-latest", "3.13"),
            },
        )
        # Platform code gets one macOS job on top of the Linux and Windows matrix; nightly gets both.
        self.assertEqual(
            [(item["os"], item["python-version"]) for item in full_doctor["doctor_matrix"]
             if item["os"] == "macos-latest"],
            [("macos-latest", "3.14")],
        )
        self.assertEqual(len(full_doctor["doctor_matrix"]), 7)
        self.assertEqual({check for check in CHECKS if full_doctor[check]}, {"doctor"})

    def test_git_diff_reports_both_sides_of_rename_and_uses_merge_parent(self):
        with tempfile.TemporaryDirectory() as directory:
            repository = Path(directory)

            def git(*args):
                return subprocess.check_output(["git", *args], cwd=repository, text=True).strip()

            git("init", "-q", "-b", "base")
            git("config", "user.email", "ci@example.invalid")
            git("config", "user.name", "CI plan fixture")
            original = repository / "apps/widget/original.py"
            original.parent.mkdir(parents=True)
            original.write_text("pass\n", encoding="utf-8")
            git("add", ".")
            git("commit", "-qm", "base")
            base = git("rev-parse", "HEAD")
            git("switch", "-qc", "contribution")
            moved = repository / "apps/api/moved.py"
            moved.parent.mkdir(parents=True)
            original.rename(moved)
            git("add", "-A")
            git("commit", "-qm", "move the source")
            git("switch", "-q", "base")
            git("merge", "-q", "--no-ff", "contribution", "-m", "merge fixture")

            call_git = subprocess.run
            with patch(
                "ci_plan.subprocess.run",
                side_effect=lambda command, **kwargs: call_git(command, cwd=repository, **kwargs),
            ):
                expected = ["apps/api/moved.py", "apps/widget/original.py"]
                self.assertCountEqual(changed_paths("pull_request", ""), expected)
                self.assertCountEqual(changed_paths("push", base), expected)
                self.assertIsNone(changed_paths("push", "f" * 40))

    def test_schedule_manual_dispatch_and_first_push_use_full_plan(self):
        for event, before in (("schedule", ""), ("workflow_dispatch", ""), ("push", "0" * 40)):
            with self.subTest(event=event):
                self.assertEqual(build_plan(changed_paths(event, before)), build_plan(None))

    def test_gate_only_accepts_success_or_intentionally_skipped_jobs(self):
        plan = build_plan(["apps/api/src/rag/rewrite.py"])
        statuses = {
            "scope": {"result": "success"},
            "api": {"result": "success"},
            "images": {"result": "success"},
            "e2e": {"result": "success"},
            "audit": {"result": "skipped"},
            "web": {"result": "skipped"},
            "doctor": {"result": "skipped"},
        }
        self.assertEqual(failed_jobs(plan, statuses), [])
        for result in ("failure", "cancelled", "skipped"):
            with self.subTest(result=result):
                statuses["api"] = {"result": result}
                self.assertEqual(failed_jobs(plan, statuses), [f"api: expected success, got {result}"])
        del statuses["images"]
        self.assertIn("images: expected success, got missing", failed_jobs(plan, statuses))


if __name__ == "__main__":
    unittest.main()
