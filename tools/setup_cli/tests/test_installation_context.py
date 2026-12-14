import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
import venv
from io import BytesIO
from pathlib import Path
from unittest.mock import patch

from setup_cli.core.commands import CommandResult, _child_environment, run_command
from setup_cli.core.models import CheckResult, Status
from setup_cli.deployments.local import (
    _BASE_PYTHON_IDENTITY_CODE,
    _API_VENV_FRAMEWORK_HOME_CODE,
    _API_VENV_IDENTITY_CODE,
    _api_dependencies,
    _api_venv_python,
    _find_python,
    _frontend_dependencies,
    _provider_installation_check,
    _python_tool_check,
    run_diagnostics,
)
from setup_cli.installation.context import ExecutionContext
from setup_cli.installation.models import ExecutionContextUpdate
from setup_cli.providers.ollama import check_installation_in_context


def _base_python_executable() -> Path:
    """Return the interpreter underlying a test venv, not its venv launcher."""
    return Path(getattr(sys, "_base_executable", sys.executable)).resolve()


def prepare_venv_structure(venv_path: Path) -> None:
    venv_path.mkdir(parents=True, exist_ok=True)
    base_executable = Path(getattr(os.sys, "_base_executable", os.sys.executable))
    (venv_path / "pyvenv.cfg").write_text(
        f"home = {base_executable.parent}\n", encoding="utf-8"
    )


class RecordingOllamaProvider:
    name = "ollama"

    def __init__(self):
        self.environment = None
        self.executable = None

    def check_installation(self, required=False, environment=None):
        self.environment = environment
        return CheckResult("ollama.installed", "provider", Status.PASS, "ok")

    def check_installation_in_context(self, required, environment, executable):
        self.environment = environment
        self.executable = executable
        return CheckResult("ollama.installed", "provider", Status.PASS, "ok")

    def check_service(self, base_url):
        return CheckResult("ollama.service", "service", Status.PASS, "ok"), [
            "chat:latest"
        ]

    def check_model(self, model, installed, check_id, category):
        return CheckResult(check_id, category, Status.PASS, "ok")


class ExecutionContextTests(unittest.TestCase):
    @staticmethod
    def _write_repository_requirements(root: Path) -> None:
        (root / "package.json").write_text(
            json.dumps(
                {
                    "name": "embaid-agent",
                    "engines": {"node": ">=20"},
                    "packageManager": "pnpm@10.33.0",
                }
            ),
            encoding="utf-8",
        )
        (root / "apps/api").mkdir(parents=True, exist_ok=True)
        (root / "apps/api/pyproject.toml").write_text(
            '[project]\nname="embaid-api"\nrequires-python=">=3.13"\n',
            encoding="utf-8",
        )

    def test_bootstrap_managed_uv_is_discovered_without_mutation(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            uv = root / ".setup/bootstrap-uv/uv"
            uv.parent.mkdir(parents=True)
            uv.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
            uv.chmod(0o700)
            context = ExecutionContext(root)
            self.assertEqual(context.uv_path, uv)
            self.assertEqual(
                context.subprocess_environment({"PATH": "/usr/bin"})["PATH"].split(
                    os.pathsep
                )[0],
                str(uv.parent),
            )
            self.assertEqual(sorted(path.name for path in uv.parent.iterdir()), ["uv"])

    def test_bootstrap_python_handoff_is_explicit_and_child_local(self):
        from setup_cli.installation.context import (
            BOOTSTRAP_API_BASE_PYTHON_ENV,
            BOOTSTRAP_API_BASE_PYTHON_IDENTITY_ENV,
        )

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            executable = _base_python_executable()
            info = executable.stat()
            identity = (
                f"{executable}\n{info.st_dev}:{info.st_ino}:"
                f"{format(stat.S_IMODE(info.st_mode), 'o')}:{info.st_size}:"
                f"{int(info.st_mtime)}"
            )
            with patch.dict(
                os.environ,
                {
                    BOOTSTRAP_API_BASE_PYTHON_ENV: str(executable),
                    BOOTSTRAP_API_BASE_PYTHON_IDENTITY_ENV: identity,
                },
            ):
                context = ExecutionContext(root)
                self.assertEqual(context.api_base_python_path, executable)
                self.assertEqual(context.api_base_python_identity, identity)
                self.assertIsNone(context.api_python_path)
                child_path = root / "child-path"
                child_path.mkdir()
                child = context.subprocess_environment({"PATH": str(child_path)})
                self.assertNotIn(BOOTSTRAP_API_BASE_PYTHON_ENV, child)
                self.assertNotIn(BOOTSTRAP_API_BASE_PYTHON_IDENTITY_ENV, child)
                self.assertEqual(child["PATH"], os.path.abspath(child_path))

    def test_handed_off_base_python_is_revalidated_and_matches_adapter_probe(self):
        from setup_cli.installation.macos import _inspect_tool

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            self._write_repository_requirements(root)
            executable = _base_python_executable()
            info = executable.stat()
            identity = (
                f"{executable}\n{info.st_dev}:{info.st_ino}:"
                f"{format(stat.S_IMODE(info.st_mode), 'o')}:{info.st_size}:"
                f"{int(info.st_mtime)}"
            )
            self._write_repository_requirements(root)
            (root / ".nvmrc").write_text("v20.11.0\n", encoding="utf-8")
            from setup_cli.installation.context import (
                BOOTSTRAP_API_BASE_PYTHON_ENV,
                BOOTSTRAP_API_BASE_PYTHON_IDENTITY_ENV,
            )

            with patch.dict(
                os.environ,
                {
                    BOOTSTRAP_API_BASE_PYTHON_ENV: str(executable),
                    BOOTSTRAP_API_BASE_PYTHON_IDENTITY_ENV: identity,
                },
            ):
                context = ExecutionContext(root)
                base_environment = dict(os.environ)
                path_key = next(
                    (key for key in base_environment if key.casefold() == "path"),
                    "PATH",
                )
                base_environment[path_key] = base_environment.get(
                    path_key, os.defpath
                )
                environment = context.subprocess_environment(base_environment)
                doctor = _python_tool_check(
                    root,
                    "3.13",
                    environment,
                    selected_base_python=context.api_base_python_path,
                    selected_base_python_identity=context.api_base_python_identity,
                )
                adapter = _inspect_tool(
                    "tool.python", "api_python", executable, context
                )
            self.assertEqual(doctor.status, Status.PASS, doctor)
            self.assertEqual(adapter.status, doctor.status, adapter)
            self.assertEqual(adapter.detected_version, doctor.detected_version)

            changed_identity = identity.replace(str(info.st_ino), "0", 1)
            invalid = _python_tool_check(
                root,
                "3.13",
                environment,
                selected_base_python=executable,
                selected_base_python_identity=changed_identity,
            )
            self.assertEqual(invalid.status, Status.ERROR)

    def test_base_python_identity_handles_paths_without_common_drive(self):
        executable = _base_python_executable()
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            # Inject the simulated cross-drive condition only after all strict
            # Path.resolve calls.  On Windows, resolve itself may use
            # os.path.commonpath internally and must not be affected.
            probe = _BASE_PYTHON_IDENTITY_CODE.replace(
                "cli_venv = pathlib.Path(sys.argv[3])",
                "cli_venv = pathlib.Path(sys.argv[3])\n"
                "os.path.commonpath = lambda _paths: "
                "(_ for _ in ()).throw(ValueError())",
                1,
            )
            result = subprocess.run(
                [
                    str(executable),
                    "-I",
                    "-S",
                    "-B",
                    "-c",
                    probe,
                    str(executable),
                    str(root / "apps/api/.venv"),
                    str(root / "tools/setup_cli/.venv"),
                ],
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_api_venv_has_priority_and_corruption_never_falls_back_to_base(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            api_venv = root / "apps/api/.venv"
            venv.EnvBuilder(with_pip=False).create(api_venv)
            self._write_repository_requirements(root)
            (root / ".nvmrc").write_text("v20.11.0\n", encoding="utf-8")
            base = _base_python_executable()
            selected_api_python = _api_venv_python(root)
            self.assertIsNotNone(selected_api_python)
            self.assertTrue(selected_api_python.is_relative_to(api_venv))
            preferred = _python_tool_check(
                root,
                "3.13",
                {"PATH": os.environ.get("PATH", "/usr/bin:/bin")},
                selected_base_python=base,
                selected_base_python_identity="",
            )
            self.assertEqual(preferred.status, Status.PASS)
            self.assertEqual(
                preferred.detected_version,
                f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}",
            )
            base_check = _python_tool_check(
                root,
                "3.13",
                {"PATH": os.environ.get("PATH", "/usr/bin:/bin")},
                selected_base_python=base,
                selected_base_python_identity="",
            )
            self.assertEqual(base_check.status, Status.PASS)

            shutil.rmtree(api_venv)
            api_venv.mkdir(parents=True)
            with patch("setup_cli.deployments.local.run_command") as run:
                damaged = _python_tool_check(
                    root,
                    "3.13",
                    {"PATH": os.environ.get("PATH", "/usr/bin:/bin")},
                    selected_base_python=base,
                )
            self.assertEqual(damaged.status, Status.ERROR)
            run.assert_not_called()

    def test_bootstrap_managed_uv_symlink_is_rejected(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "repo"
            outside = Path(temp) / "outside"
            outside.mkdir()
            runtime = root / ".setup/bootstrap-uv"
            runtime.mkdir(parents=True)
            runtime.rmdir()
            runtime.symlink_to(outside, target_is_directory=True)
            self.assertIsNone(ExecutionContext(root).uv_path)

    def test_real_temporary_venv_probe_validates_identity_and_package_search(self):
        package_names = ("fastapi", "uvicorn", "pydantic", "sqlalchemy", "faiss")
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "complete"
            venv_path = root / "apps/api/.venv"
            venv.EnvBuilder(with_pip=False).create(venv_path)
            python = _api_venv_python(root)
            self.assertIsNotNone(python)
            if os.name == "nt":
                correct_site = venv_path / "Lib/site-packages"
            else:
                correct_site = (
                    venv_path
                    / "lib"
                    / f"python{os.sys.version_info.major}.{os.sys.version_info.minor}"
                    / "site-packages"
                )
            correct_site.mkdir(parents=True, exist_ok=True)
            for name in package_names:
                (correct_site / name).mkdir()
            complete = _api_dependencies(root)
            self.assertEqual(complete.status, Status.PASS)
            required_python = f"{os.sys.version_info.major}.{os.sys.version_info.minor}"
            self.assertEqual(
                _python_tool_check(root, required_python).status, Status.PASS
            )

            wrong_home = Path(temp) / "unrelated-python-home"
            wrong_home.mkdir()
            (venv_path / "pyvenv.cfg").write_text(
                f"home = {wrong_home}\n", encoding="utf-8"
            )
            self.assertEqual(_api_dependencies(root).status, Status.ERROR)
            self.assertEqual(
                _python_tool_check(root, required_python).status, Status.ERROR
            )

            mismatch_root = Path(temp) / "wrong-minor"
            mismatch_venv = mismatch_root / "apps/api/.venv"
            venv.EnvBuilder(with_pip=False).create(mismatch_venv)
            if os.name == "nt":
                wrong_site = mismatch_venv / "Lib/site-packages"
            else:
                other_minor = os.sys.version_info.minor + 1
                wrong_site = (
                    mismatch_venv
                    / "lib"
                    / f"python{os.sys.version_info.major}.{other_minor}"
                    / "site-packages"
                )
            if os.name == "posix":
                wrong_site.mkdir(parents=True)
                for name in package_names:
                    (wrong_site / name).mkdir()
                mismatch = _api_dependencies(mismatch_root)
                self.assertEqual(mismatch.status, Status.FAIL)

    def test_framework_venv_identity_requires_verified_home_executable_link(self):
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            framework_bin = base / "Frameworks/Python.framework/Versions/3.14/bin"
            framework_bin.mkdir(parents=True)
            executable = framework_bin / "python3.14"
            executable.write_text("synthetic executable", encoding="utf-8")
            home = base / "opt/python@3.14/bin"
            home.mkdir(parents=True)
            (home / executable.name).symlink_to(executable)
            other = base / "other/python3.14"
            other.parent.mkdir()
            other.write_text("different executable", encoding="utf-8")
            wrong_home = base / "wrong-home"
            wrong_home.mkdir()
            (wrong_home / executable.name).symlink_to(other)
            home_symlink = base / "home-symlink"
            home_symlink.symlink_to(home, target_is_directory=True)

            def verify(home_path: Path, base_path: Path, version: str) -> bool:
                source = (
                    "import os, pathlib\n"
                    + _API_VENV_FRAMEWORK_HOME_CODE
                    + "\nprint(verified_framework_home_link("
                    + f"pathlib.Path({str(home_path)!r}), "
                    + f"pathlib.Path({str(base_path)!r}), "
                    + f"{executable.name!r}, {version!r}))"
                )
                result = subprocess.run(
                    [sys.executable, "-I", "-c", source],
                    capture_output=True,
                    text=True,
                    timeout=5,
                    check=False,
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                return result.stdout.strip() == "True"

            self.assertTrue(verify(home, executable, "3.14"))
            self.assertFalse(verify(wrong_home, executable, "3.14"))
            self.assertFalse(verify(home_symlink, executable, "3.14"))
            self.assertFalse(verify(home, executable, "3.13"))
            self.assertFalse(verify(base / "missing", executable, "3.14"))

            nested = framework_bin / "nested/python3.14"
            nested.parent.mkdir()
            nested.write_text("nested executable", encoding="utf-8")
            nested_home = base / "nested-home"
            nested_home.mkdir()
            (nested_home / nested.name).symlink_to(nested)
            self.assertFalse(verify(nested_home, nested, "3.14"))

    def test_full_api_venv_identity_probe_requires_selected_entry_path(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            api_venv = root / "apps/api/.venv"
            venv.EnvBuilder(with_pip=False).create(api_venv)
            selected = _api_venv_python(root, None, api_venv)
            self.assertIsNotNone(selected)
            alternate = root / "alternate-python-entry"
            alternate.symlink_to(selected)
            probe = (
                _API_VENV_IDENTITY_CODE
                + "\nprint('IDENTITY_VALID=' + str(identity_valid))\n"
            )

            def run(expected: Path) -> bool:
                result = subprocess.run(
                    [
                        str(selected),
                        "-I",
                        "-S",
                        "-B",
                        "-c",
                        probe,
                        str(api_venv),
                        str(expected),
                    ],
                    capture_output=True,
                    text=True,
                    timeout=10,
                    check=False,
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                return "IDENTITY_VALID=True" in result.stdout

            self.assertTrue(run(selected))
            # Both paths identify the same executable inode, but the alternate
            # entry was not the interpreter selected for this API venv.
            self.assertTrue(os.path.samefile(alternate, selected))
            self.assertFalse(run(alternate))

    def test_full_api_venv_identity_probe_rejects_cross_venv_entry(self):
        if os.name != "posix":
            self.skipTest("uses POSIX venv interpreter symlink semantics")
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            api_venv = root / "apps/api/.venv"
            other_venv = root / "other/.venv"
            venv.EnvBuilder(with_pip=False).create(api_venv)
            venv.EnvBuilder(with_pip=False).create(other_venv)
            api_python = _api_venv_python(root, None, api_venv)
            other_python = _api_venv_python(root, None, other_venv)
            probe = _API_VENV_IDENTITY_CODE + "\nprint(identity_valid)\n"
            result = subprocess.run(
                [
                    str(other_python),
                    "-I",
                    "-S",
                    "-B",
                    "-c",
                    probe,
                    str(api_venv),
                    str(api_python),
                ],
                capture_output=True,
                text=True,
                timeout=10,
                check=False,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout.strip(), "False")

    def test_full_api_venv_identity_probe_validates_framework_layout_and_home_link(
        self,
    ):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            version = f"{sys.version_info.major}.{sys.version_info.minor}"
            venv_path = root / "apps/api/.venv"
            venv_path.mkdir(parents=True)
            (venv_path / "bin").mkdir()
            reported = venv_path / "bin/python"
            reported.symlink_to(sys.executable)
            framework_bin = (
                root
                / "opt/python/Frameworks/Python.framework/Versions"
                / version
                / "bin"
            )
            framework_bin.mkdir(parents=True)
            framework_python = framework_bin / "python3"
            shutil.copy2(sys.executable, framework_python)
            home = root / "opt/python/bin"
            home.mkdir(parents=True)
            (home / framework_python.name).symlink_to(framework_python)
            config = venv_path / "pyvenv.cfg"
            config.write_text(f"home = {home}\n", encoding="utf-8")

            def probe(
                base_executable: Path,
                home_value: Path,
                reported_path: Path,
                runtime_prefix: Path = venv_path,
                isolated_no_site: bool = True,
            ):
                config.write_text(f"home = {home_value}\n", encoding="utf-8")
                prelude = (
                    "import sys\n"
                    f"sys.executable = {str(reported_path)!r}\n"
                    f"sys._base_executable = {str(base_executable)!r}\n"
                    f"sys.prefix = {str(runtime_prefix)!r}\n"
                )
                source = prelude + _API_VENV_IDENTITY_CODE + "\nprint(identity_valid)\n"
                command = [sys.executable, "-I"]
                if isolated_no_site:
                    command.append("-S")
                command.extend(["-B", "-c", source, str(venv_path), str(reported_path)])
                result = subprocess.run(
                    command,
                    capture_output=True,
                    text=True,
                    timeout=5,
                    check=False,
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                return result.stdout.strip() == "True"

            self.assertTrue(probe(framework_python, home, reported))
            self.assertFalse(
                probe(
                    framework_python,
                    home,
                    reported,
                    runtime_prefix=root,
                    isolated_no_site=False,
                )
            )
            nested_bin = framework_bin / "nested"
            nested_bin.mkdir()
            nested_python = nested_bin / framework_python.name
            shutil.copy2(framework_python, nested_python)
            nested_home = root / "nested-home"
            nested_home.mkdir()
            (nested_home / nested_python.name).symlink_to(nested_python)
            self.assertFalse(probe(nested_python, nested_home, reported))
            wrong_version_bin = root / "wrong/Python.framework/Versions/99.0/bin"
            wrong_version_bin.mkdir(parents=True)
            wrong_version_python = wrong_version_bin / "python3"
            shutil.copy2(sys.executable, wrong_version_python)
            wrong_version_home = root / "wrong-version-home"
            wrong_version_home.mkdir()
            (wrong_version_home / wrong_version_python.name).symlink_to(
                wrong_version_python
            )
            self.assertFalse(probe(wrong_version_python, wrong_version_home, reported))
            wrong_home = root / "wrong-home"
            wrong_home.mkdir()
            unrelated = root / "unrelated-python"
            shutil.copy2(sys.executable, unrelated)
            (wrong_home / framework_python.name).symlink_to(unrelated)
            self.assertFalse(probe(framework_python, wrong_home, reported))

    def test_real_homebrew_python_314_venv_identity_matches_doctor_and_adapter(self):
        if sys.platform != "darwin":
            self.skipTest("requires the host's native Homebrew Framework interpreter")
        base_python = Path("/opt/homebrew/opt/python@3.14/bin/python3.14")
        if not base_python.is_file() or not os.access(base_python, os.X_OK):
            self.skipTest("requires an already installed Homebrew Python 3.14")
        version = subprocess.run(
            [str(base_python), "--version"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        if version.returncode != 0 or version.stdout.strip() != "Python 3.14.4":
            self.skipTest("requires the existing Homebrew Python 3.14.4 runtime")
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            api_venv = root / "apps/api/.venv"
            subprocess.run(
                [str(base_python), "-m", "venv", "--without-pip", str(api_venv)],
                capture_output=True,
                text=True,
                timeout=30,
                check=True,
            )
            self._write_repository_requirements(root)
            selected = _api_venv_python(root, None, api_venv)
            self.assertIsNotNone(selected)
            doctor = _python_tool_check(
                root,
                "3.13",
                {"PATH": "/usr/bin:/bin"},
            )
            context = ExecutionContext(root, api_python_path=selected)
            from setup_cli.installation.macos import _inspect_tool

            adapter = _inspect_tool("tool.python", "api_python", selected, context)
            dependencies = _api_dependencies(root, api_python_path=selected)
            self.assertEqual(doctor.status, Status.PASS, doctor)
            self.assertEqual(adapter.status, doctor.status)
            self.assertEqual(adapter.detected_version, doctor.detected_version)
            # The empty fixture intentionally lacks API packages; identity must
            # still validate so this is a dependency FAIL, never an identity ERROR.
            self.assertEqual(dependencies.status, Status.FAIL, dependencies)

    def test_real_venv_interpreter_from_another_environment_is_rejected(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            expected_venv = root / "apps/api/.venv"
            other_venv = root / "other-venv"
            venv.EnvBuilder(with_pip=False).create(expected_venv)
            venv.EnvBuilder(with_pip=False).create(other_venv)
            wrong_python = _api_venv_python(root, other_venv / "bin/python", other_venv)
            if os.name == "nt":
                wrong_python = other_venv / "Scripts/python.exe"
            self.assertEqual(
                _api_dependencies(
                    root,
                    api_python_path=wrong_python,
                    api_venv_path=expected_venv,
                ).status,
                Status.ERROR,
            )

    def test_find_python_does_not_search_parent_path_for_injected_missing_or_empty_path(
        self,
    ):
        original = dict(os.environ)
        for environment in ({}, {"PATH": ""}, {"PATH": os.pathsep}):
            with (
                self.subTest(environment=environment),
                patch("setup_cli.deployments.local.shutil.which") as which,
            ):
                self.assertIsNone(_find_python(environment))
                which.assert_not_called()
        self.assertEqual(dict(os.environ), original)

    def test_find_python_preserves_default_lookup_and_anchors_injected_relative_path(
        self,
    ):
        with patch(
            "setup_cli.deployments.local.shutil.which",
            side_effect=("python3", None),
        ) as which:
            self.assertEqual(_find_python(is_windows=False), os.path.abspath("python3"))
        which.assert_called_once_with("python3", path=None)

        relative_path = "synthetic-tools"
        with patch(
            "setup_cli.deployments.local.shutil.which",
            side_effect=("synthetic-tools/python3", None),
        ) as which:
            selected = _find_python({"PATH": relative_path}, is_windows=False)
        self.assertEqual(selected, os.path.abspath("synthetic-tools/python3"))
        which.assert_called_once_with("python3", path=os.path.abspath(relative_path))

    def test_paths_are_anchored_under_repo_root_without_creating_state(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "repo space-測試"
            root.mkdir()
            context = ExecutionContext(
                repo_root=root,
                node_path=Path(".setup/bin/node"),
                api_python_path=Path(".venv/bin/python"),
                api_venv_path=Path(".venv"),
                path_entries=(Path("local tools"),),
            )
            self.assertEqual(context.node_path, root / ".setup/bin/node")
            self.assertEqual(context.api_venv_path, root / ".venv")
            self.assertFalse((root / ".setup").exists())

    def test_selected_tools_precede_explicit_and_inherited_path_deduplicated(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            selected = root / "private tools/node"
            tools = selected.parent
            extra = root / "extra"
            inherited = root / "system"
            context = ExecutionContext(
                repo_root=root,
                node_path=selected,
                path_entries=(extra, tools),
            )
            supplied = {
                "PATH": os.pathsep.join((str(inherited), str(extra))),
                "TOKEN": "secret",
            }
            before = dict(supplied)
            original_env = dict(os.environ)
            cwd = Path.cwd()
            child = context.subprocess_environment(supplied)
            entries = child["PATH"].split(os.pathsep)
            self.assertEqual(entries, [str(tools), str(extra), str(inherited)])
            self.assertEqual(supplied, before)
            self.assertEqual(dict(os.environ), original_env)
            self.assertEqual(Path.cwd(), cwd)
            self.assertEqual(child["TOKEN"], "secret")

    def test_unselected_tools_are_none_and_absolute_path_is_preserved(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            shim = root / "shim with space"
            context = ExecutionContext(repo_root=root, pnpm_path=shim)
            self.assertIsNone(context.node_path)
            self.assertEqual(context.pnpm_path, shim)

    def test_relative_path_uses_repo_anchor_and_does_not_dereference_symlink(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            target = root / "real-node"
            target.touch()
            shim = root / "node-shim"
            try:
                shim.symlink_to(target)
            except (OSError, NotImplementedError):
                self.skipTest("host does not permit symlink creation")
            context = ExecutionContext(repo_root=root, node_path=Path("node-shim"))
            self.assertEqual(context.node_path, shim)
            self.assertNotEqual(context.node_path, target)

    def test_frontend_probe_uses_selected_node_and_target_root(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "repo space"
            root.mkdir()
            node = root / ".setup/bin/node"
            environment = {"PATH": "/system/bin"}
            with patch(
                "setup_cli.deployments.local.run_command",
                return_value=CommandResult("node", 0),
            ) as command:
                self.assertEqual(
                    _frontend_dependencies(root, environment, node).status,
                    Status.PASS,
                )
            argv = command.call_args.args[0]
            self.assertEqual(argv[0], str(node))
            self.assertEqual(command.call_args.kwargs["cwd"], root)
            self.assertIs(command.call_args.kwargs["env"], environment)

    def test_api_dependency_probe_uses_context_python_and_venv(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            venv = root / ".setup/api-python"
            prepare_venv_structure(venv)
            if os.name == "nt":
                python = venv / "Scripts/python.exe"
                site = venv / "Lib/site-packages"
            else:
                python = venv / "bin/python"
                site = (
                    venv
                    / "lib"
                    / f"python{sys.version_info.major}.{sys.version_info.minor}"
                    / "site-packages"
                )
            python.parent.mkdir(parents=True)
            site.mkdir(parents=True)
            python.touch()
            with patch(
                "setup_cli.deployments.local.run_command",
                return_value=CommandResult(
                    str(python), 0, '{"venv_valid":true,"missing":[]}\n'
                ),
            ) as command:
                result = _api_dependencies(
                    root,
                    environment={"PATH": "/isolated/bin"},
                    api_python_path=python,
                    api_venv_path=venv,
                )
            self.assertEqual(result.status, Status.PASS)
            argv = command.call_args.args[0]
            self.assertEqual(argv[0], str(python))
            self.assertIn(str(site), json.loads(argv[-1]))
            self.assertEqual(command.call_args.kwargs["env"], {"PATH": "/isolated/bin"})

    def test_doctor_consumes_injected_context_without_global_environment_changes(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "package.json").write_text(
                '{"engines":{"node":">=20"},"packageManager":"pnpm@10.33.0"}',
                encoding="utf-8",
            )
            (root / "apps/api").mkdir(parents=True)
            (root / "apps/api/pyproject.toml").write_text(
                'requires-python = ">=3.13"\n', encoding="utf-8"
            )
            (root / "api-python").touch()
            selected = {
                name: root / "isolated tools" / name
                for name in ("node", "pnpm", "uv", "ollama")
            }
            selected["pnpm"] = (
                root / ".setup" / "runtimes" / "pnpm" / "node_modules" / ".bin" / "pnpm"
            )
            selected["pnpm"].parent.mkdir(parents=True)
            selected["pnpm"].write_text("#!/usr/bin/env node\n", encoding="utf-8")
            selected["pnpm"].chmod(0o700)
            selected["api_python"] = root / "api-python"
            context = ExecutionContext(
                repo_root=root,
                node_path=selected["node"],
                pnpm_path=None,
                uv_path=selected["uv"],
                api_python_path=selected["api_python"],
                ollama_path=selected["ollama"],
            )
            environment_before = dict(os.environ)
            expected = {
                "node": "v20.1.0",
                "pnpm": "10.33.0",
                "uv": "uv 0.8.0",
                "api-python": "Python 3.13.1",
                "brew": "Homebrew 4.0.0",
            }

            def command_result(command, **kwargs):
                if len(command) > 2 and command[1] == str(selected["pnpm"]):
                    return CommandResult(command[0], 0, expected["pnpm"])
                return CommandResult(command[0], 0, expected[Path(command[0]).name])

            with (
                patch(
                    "setup_cli.deployments.local.run_command",
                    side_effect=command_result,
                ) as run,
                patch("setup_cli.deployments.local._frontend_dependencies"),
                patch("setup_cli.deployments.local._api_dependencies"),
                patch(
                    "setup_cli.deployments.local._config_check",
                    return_value=(
                        CheckResult("config.env", "configuration", Status.PASS, "ok"),
                        [
                            CheckResult(
                                "config.required", "configuration", Status.PASS, "ok"
                            ),
                            CheckResult(
                                "config.provider", "configuration", Status.PASS, "ok"
                            ),
                        ],
                        {
                            "DEFAULT_CHAT_PROVIDER": "ollama",
                            "DEFAULT_EMBEDDING_PROVIDER": "openai",
                            "DEFAULT_CHAT_MODEL": "chat:latest",
                        },
                    ),
                ),
                patch("setup_cli.deployments.local._service"),
            ):
                provider = RecordingOllamaProvider()
                _, checks = run_diagnostics(
                    root,
                    provider=provider,
                    platform_adapter=type(
                        "Platform",
                        (),
                        {
                            "identify": lambda self: (
                                {"supported": True},
                                CheckResult(
                                    "platform.support",
                                    "platform",
                                    Status.PASS,
                                    "ok",
                                    required=True,
                                ),
                            )
                        },
                    )(),
                    execution_context=context,
                )
            commands = [
                argument for call in run.call_args_list for argument in call.args[0]
            ]
            for tool in ("node", "pnpm", "uv", "api_python"):
                self.assertIn(str(selected[tool]), commands)
            pnpm_result = next(item for item in checks if item.check_id == "tool.pnpm")
            self.assertEqual(pnpm_result.status, Status.PASS)
            self.assertEqual(pnpm_result.detected_version, "10.33.0")
            pnpm_call = next(
                call
                for call in run.call_args_list
                if len(call.args[0]) > 2 and call.args[0][1] == str(selected["pnpm"])
            )
            self.assertEqual(pnpm_call.args[0][0], str(selected["node"]))
            for call in run.call_args_list:
                self.assertIn(
                    str((root / "isolated tools").absolute()),
                    call.kwargs["env"]["PATH"],
                )
            self.assertIn(str(selected["ollama"].parent), provider.environment["PATH"])
            self.assertEqual(provider.executable, selected["ollama"])
            self.assertEqual(dict(os.environ), environment_before)
            self.assertEqual(len(checks), 17)

    def test_ollama_probe_uses_explicit_executable_despite_path_precedence(self):
        selected = Path("/selected/ollama/ollama")
        environment = {"PATH": "/other/ollama:/selected/ollama"}
        with patch(
            "setup_cli.providers.ollama.run_command",
            return_value=CommandResult(str(selected), 0, "ollama version is 0.5.1"),
        ) as command:
            result = check_installation_in_context(True, environment, selected)
        self.assertEqual(result.status, Status.PASS)
        self.assertEqual(command.call_args.args[0], [str(selected), "--version"])
        self.assertIs(command.call_args.kwargs["env"], environment)

    def test_ollama_explicit_missing_path_does_not_fall_back(self):
        selected = Path("/selected/ollama/ollama")
        with patch(
            "setup_cli.providers.ollama.run_command",
            return_value=CommandResult(str(selected), None, error="not_found"),
        ) as command:
            result = check_installation_in_context(
                True, {"PATH": "/other/bin"}, selected
            )
        self.assertEqual(result.status, Status.FAIL)
        self.assertEqual(command.call_args.args[0][0], str(selected))

    def test_legacy_provider_is_compatible_without_context_but_rejected_with_it(self):
        class LegacyProvider:
            def __init__(self):
                self.calls = []

            def check_installation(self, required=False):
                self.calls.append(required)
                return CheckResult("ollama.installed", "provider", Status.PASS, "ok")

        provider = LegacyProvider()
        ordinary = _provider_installation_check(provider, None, None)
        self.assertEqual(ordinary.status, Status.PASS)
        self.assertEqual(provider.calls, [True])

        injected = _provider_installation_check(provider, {"PATH": "/selected"}, None)
        self.assertEqual(injected.status, Status.ERROR)
        self.assertEqual(provider.calls, [True])

    def test_context_provider_internal_type_error_is_not_swallowed(self):
        class BrokenContextProvider:
            def check_installation(self, required=False):
                return CheckResult("ollama.installed", "provider", Status.PASS, "old")

            def check_installation_in_context(self, **kwargs):
                raise TypeError("provider internal failure")

        with self.assertRaisesRegex(TypeError, "internal failure"):
            _provider_installation_check(
                BrokenContextProvider(), {"PATH": "/selected"}, None
            )

    def test_diagnostic_rejects_mismatched_repository_before_probe(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "project-a"
            other = Path(temp) / "project-b"
            root.mkdir()
            other.mkdir()
            context = ExecutionContext(repo_root=other)
            platform = type(
                "Platform",
                (),
                {"identify": lambda self: self.fail("platform probe must not run")},
            )()
            with (
                patch("setup_cli.deployments.local.run_command") as command,
                self.assertRaisesRegex(ValueError, "root must match"),
            ):
                run_diagnostics(
                    root, platform_adapter=platform, execution_context=context
                )
            command.assert_not_called()

    def test_repository_root_aliases_match_without_resolving_tool_shims(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "project"
            root.mkdir()
            (root / "subdir").mkdir()
            alias = root / "subdir" / ".."
            context = ExecutionContext(
                repo_root=root, pnpm_path=Path(".setup/bin/pnpm-shim")
            )
            package = root / "package.json"
            package.write_text(
                '{"engines":{"node":">=20"},"packageManager":"pnpm@10.33.0"}',
                encoding="utf-8",
            )
            (root / "apps/api").mkdir(parents=True)
            (root / "apps/api/pyproject.toml").write_text(
                'requires-python = ">=3.13"\n', encoding="utf-8"
            )
            with (
                patch("setup_cli.deployments.local._tool") as tool,
                patch("setup_cli.deployments.local._python_tool_check"),
                patch("setup_cli.deployments.local._frontend_dependencies"),
                patch("setup_cli.deployments.local._api_dependencies"),
                patch(
                    "setup_cli.deployments.local._config_check",
                    return_value=(
                        CheckResult("config.env", "configuration", Status.PASS, "ok"),
                        [
                            CheckResult(
                                "config.required", "configuration", Status.PASS, "ok"
                            ),
                            CheckResult(
                                "config.provider", "configuration", Status.PASS, "ok"
                            ),
                        ],
                        {
                            "DEFAULT_CHAT_PROVIDER": "anthropic",
                            "DEFAULT_EMBEDDING_PROVIDER": "openai",
                        },
                    ),
                ),
                patch("setup_cli.deployments.local._service"),
            ):
                run_diagnostics(
                    alias,
                    platform_adapter=type(
                        "Platform",
                        (),
                        {
                            "identify": lambda self: (
                                {},
                                CheckResult(
                                    "platform.support", "platform", Status.PASS, "ok"
                                ),
                            )
                        },
                    )(),
                    execution_context=context,
                )
            self.assertTrue(tool.called)
            self.assertEqual(context.pnpm_path, root / ".setup/bin/pnpm-shim")

    def test_explicit_api_python_must_belong_to_the_existing_api_venv(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            venv = root / "apps/api/.venv"
            prepare_venv_structure(venv)
            selected = venv / "bin/python"
            selected.parent.mkdir(parents=True)
            selected.touch()
            outside = root / "global/python"
            outside.parent.mkdir()
            outside.touch()
            misplaced = venv / "tools/python"
            misplaced.parent.mkdir()
            misplaced.touch()
            site = (
                venv
                / f"lib/python{os.sys.version_info.major}.{os.sys.version_info.minor}/site-packages"
            )
            site.mkdir(parents=True)
            check = _api_venv_python(root, selected, venv)
            self.assertEqual(check, selected)
            self.assertIsNone(_api_venv_python(root, outside, venv))
            self.assertIsNone(_api_venv_python(root, misplaced, venv))
            self.assertEqual(
                _python_tool_check(root, "3.13", selected_python=outside).status,
                Status.ERROR,
            )
            self.assertEqual(
                _api_dependencies(root, api_python_path=outside).status,
                Status.ERROR,
            )

    def test_api_python_version_and_dependency_probe_use_same_venv_interpreter(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            venv = root / "apps/api/.venv"
            prepare_venv_structure(venv)
            python = venv / "bin/python"
            python.parent.mkdir(parents=True)
            python.touch()
            (
                venv
                / f"lib/python{os.sys.version_info.major}.{os.sys.version_info.minor}/site-packages"
            ).mkdir(parents=True)
            responses = iter(
                (
                    CommandResult(str(python), 0, "Python 3.13.2"),
                    CommandResult(str(python), 0, '{"venv_valid":true,"missing":[]}\n'),
                )
            )
            with patch(
                "setup_cli.deployments.local.run_command", side_effect=responses
            ) as command:
                version = _python_tool_check(
                    root,
                    "3.13",
                    selected_python=python,
                    api_venv_path=venv,
                )
                dependencies = _api_dependencies(
                    root,
                    api_python_path=python,
                    api_venv_path=venv,
                )
            self.assertEqual(version.status, Status.PASS)
            self.assertEqual(dependencies.status, Status.PASS)
            self.assertEqual(command.call_args_list[0].args[0][0], str(python))
            self.assertEqual(command.call_args_list[1].args[0][0], str(python))

    def test_missing_and_corrupt_api_venv_keep_missing_vs_error_semantics(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            absent = root / "apps/api/.venv"
            global_python = root / "global/python"
            global_python.parent.mkdir()
            global_python.touch()
            with patch(
                "setup_cli.deployments.local.run_command",
                return_value=CommandResult(str(global_python), 0, "Python 3.13.2"),
            ):
                self.assertEqual(
                    _python_tool_check(
                        root, "3.13", selected_python=global_python
                    ).status,
                    Status.PASS,
                )
            self.assertEqual(
                _api_dependencies(root, api_python_path=global_python).status,
                Status.FAIL,
            )

            absent.mkdir(parents=True)
            self.assertEqual(_python_tool_check(root, "3.13").status, Status.ERROR)
            self.assertEqual(_api_dependencies(root).status, Status.ERROR)

            config = absent / "pyvenv.cfg"
            config.write_text("home = /synthetic/python\n", encoding="utf-8")
            self.assertEqual(_python_tool_check(root, "3.13").status, Status.ERROR)
            self.assertEqual(_api_dependencies(root).status, Status.ERROR)

            file_root = root / "file-root"
            file_root.mkdir()
            invalid_venv = file_root / "apps/api/.venv"
            invalid_venv.parent.mkdir(parents=True)
            invalid_venv.write_text("not a venv", encoding="utf-8")
            self.assertEqual(_python_tool_check(file_root, "3.13").status, Status.ERROR)
            self.assertEqual(_api_dependencies(file_root).status, Status.ERROR)

            dangling_root = root / "dangling-root"
            dangling_root.mkdir()
            dangling = dangling_root / "apps/api/.venv"
            dangling.parent.mkdir(parents=True)
            with patch.object(
                Path,
                "is_symlink",
                autospec=True,
                side_effect=lambda candidate: candidate == dangling,
            ):
                self.assertEqual(
                    _python_tool_check(dangling_root, "3.13").status, Status.ERROR
                )
                self.assertEqual(_api_dependencies(dangling_root).status, Status.ERROR)

    def test_api_sync_context_update_is_bound_to_repository_venv_identity(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            expected_venv = root / "apps" / "api" / ".venv"
            prepare_venv_structure(expected_venv)
            python = expected_venv / "bin" / "python"
            python.parent.mkdir(parents=True)
            python.write_text("synthetic interpreter", encoding="utf-8")
            python.chmod(0o700)
            context = ExecutionContext(root)
            updated = context.with_update(
                ExecutionContextUpdate("api.sync", "api_python", python, expected_venv)
            )
            self.assertEqual(updated.api_venv_path, expected_venv)
            self.assertEqual(updated.api_python_path, python)

            other_venv = root / "other" / ".venv"
            prepare_venv_structure(other_venv)
            other_python = other_venv / "bin" / "python"
            other_python.parent.mkdir(parents=True)
            other_python.write_text("foreign interpreter", encoding="utf-8")
            other_python.chmod(0o700)
            with self.assertRaises(ValueError):
                context.with_update(
                    ExecutionContextUpdate(
                        "api.sync", "api_python", other_python, other_venv
                    )
                )
            with self.assertRaises(ValueError):
                context.with_update(
                    ExecutionContextUpdate(
                        "api.sync", "api_python", Path(sys.executable), expected_venv
                    )
                )


class InjectedCommandEnvironmentTests(unittest.TestCase):
    def test_missing_injected_path_does_not_fall_back_to_parent_path(self):
        with (
            patch.dict(os.environ, {"PATH": "/parent/path"}, clear=True),
            patch("setup_cli.core.commands.shutil.which") as which,
            patch("setup_cli.core.commands.subprocess.Popen") as popen,
        ):
            result = run_command(["parent-only-tool"], env={})
        self.assertEqual(result.error, "invalid_environment")
        which.assert_not_called()
        popen.assert_not_called()

    def test_absolute_executable_is_rejected_without_injected_path(self):
        executable = os.path.abspath(os.sys.executable)
        with (
            patch("setup_cli.core.commands.shutil.which") as which,
            patch("setup_cli.core.commands.subprocess.Popen") as popen,
        ):
            result = run_command([executable, "--version"], env={})
        self.assertEqual(result.error, "invalid_environment")
        which.assert_not_called()
        popen.assert_not_called()

    def test_empty_injected_path_is_rejected_for_absolute_executable(self):
        executable = os.path.abspath(os.sys.executable)
        for path_value in ("", os.pathsep):
            with (
                self.subTest(path_value=path_value),
                patch("setup_cli.core.commands.shutil.which") as which,
                patch("setup_cli.core.commands.subprocess.Popen") as popen,
            ):
                result = run_command(
                    [executable, "--version"], env={"PATH": path_value}
                )
                self.assertEqual(result.error, "invalid_environment")
                which.assert_not_called()
                popen.assert_not_called()

    def test_injected_environment_keeps_allowlist_and_forces_corepack_off(self):
        with tempfile.TemporaryDirectory() as temporary:
            selected_bin = Path(temporary) / "selected" / "bin"
            selected_bin.mkdir(parents=True)
            child = _child_environment(
                {
                    "PATH": str(selected_bin),
                    "HOME": "/synthetic/home",
                    "API_KEY": "SYNTHETIC_SECRET",
                    "COREPACK_ENABLE_NETWORK": "1",
                    "COREPACK_ENABLE_DOWNLOAD_PROMPT": "1",
                }
            )
        self.assertEqual(child["PATH"], os.path.abspath(selected_bin))
        self.assertEqual(child["HOME"], "/synthetic/home")
        self.assertNotIn("API_KEY", child)
        self.assertEqual(child["COREPACK_ENABLE_NETWORK"], "0")
        self.assertEqual(child["COREPACK_ENABLE_DOWNLOAD_PROMPT"], "0")

    def test_lookup_anchoring_and_popen_path_use_same_injected_environment(self):
        stdout = BytesIO(b"")
        stderr = BytesIO(b"")
        with tempfile.TemporaryDirectory() as temp:
            target = Path(temp) / "child cwd"
            target.mkdir()
            before = Path.cwd()
            environment = {"PATH": "selected-relative-bin", "HOME": "/synthetic"}
            environment_before = dict(environment)
            with (
                patch("setup_cli.core.commands.subprocess.Popen") as process,
                patch(
                    "setup_cli.core.commands.shutil.which",
                    return_value="selected-relative-bin/tool-shim",
                ) as which,
            ):
                process.return_value.stdout = stdout
                process.return_value.stderr = stderr
                process.return_value.returncode = 0
                result = run_command(
                    ["tool-shim", "--version"], cwd=target, env=environment
                )
        self.assertEqual(result.returncode, 0)
        anchored_path = os.path.abspath("selected-relative-bin")
        self.assertEqual(which.call_args.kwargs["path"], anchored_path)
        popen_kwargs = process.call_args.kwargs
        self.assertEqual(
            process.call_args.args[0][0],
            os.path.abspath("selected-relative-bin/tool-shim"),
        )
        self.assertEqual(popen_kwargs["cwd"], target)
        self.assertEqual(popen_kwargs["env"]["PATH"], anchored_path)
        self.assertEqual(environment, environment_before)
        self.assertEqual(Path.cwd(), before)

    def test_uninjected_lookup_keeps_existing_default_behavior(self):
        with (
            patch("setup_cli.core.commands.shutil.which", return_value=None) as which,
            patch.dict(os.environ, {"PATH": "/parent/path"}),
        ):
            result = run_command(["parent-tool"])
        self.assertEqual(result.error, "not_found")
        which.assert_called_once_with("parent-tool")


if __name__ == "__main__":
    unittest.main()
