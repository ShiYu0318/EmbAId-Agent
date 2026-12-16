from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from setup_cli.core.models import CheckResult, Status
from setup_cli.installation.command import InstallCommandResult
from setup_cli.installation.context import ExecutionContext
from setup_cli.installation.macos import (
    MacOSInstallerAdapter,
    _create_npm_config_files,
    _NpmConfigCleanupFailed,
    _NpmConfigCreationCancelled,
)
from setup_cli.installation.models import (
    ActionStatus,
    ActionType,
    CancellationToken,
    CommandFailureReason,
    InstallAction,
)


def _action() -> InstallAction:
    return InstallAction(
        "pnpm.install",
        ActionType.INSTALL,
        ("tool.pnpm",),
        description_key="test.pnpm.install",
        description_params={"required_version": "==10.33.0"},
    )


def _repository(root: Path) -> None:
    (root / "package.json").write_text(
        json.dumps({"engines": {"node": ">=20"}, "packageManager": "pnpm@10.33.0"}),
        encoding="utf-8",
    )
    (root / ".nvmrc").write_text("22\n", encoding="utf-8")
    api = root / "apps" / "api"
    api.mkdir(parents=True)
    (api / "pyproject.toml").write_text(
        '[project]\nname = "fixture-api"\nversion = "0.0.0"\n'
        'requires-python = ">=3.13"\n',
        encoding="utf-8",
    )


class _InspectingRunner:
    def __init__(self, result: InstallCommandResult) -> None:
        self.result = result
        self.calls = []
        self.config_snapshot = None

    def run(self, executable, args, context, *, cwd, **_kwargs):
        self.calls.append((executable, args, cwd))
        userconfig = Path(args[args.index("--userconfig") + 1])
        globalconfig = Path(args[args.index("--globalconfig") + 1])
        self.assert_isolated_config(userconfig, globalconfig)
        self.config_snapshot = (userconfig, globalconfig)
        if self.result.returncode == 0 and self.result.error_code is None:
            runtime = Path(args[args.index("--prefix") + 1])
            executable_path = runtime / "node_modules" / ".bin" / "pnpm"
            executable_path.parent.mkdir(parents=True, exist_ok=True)
            executable_path.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
            executable_path.chmod(0o700)
        return self.result

    @staticmethod
    def assert_isolated_config(userconfig: Path, globalconfig: Path) -> None:
        assert userconfig != globalconfig
        assert userconfig.name == "user.npmrc"
        assert globalconfig.name == "global.npmrc"
        assert userconfig.parent == globalconfig.parent
        assert userconfig.parent.name.startswith("embaid-npm-config-")
        assert stat.S_IMODE(userconfig.parent.lstat().st_mode) == 0o700
        for path in (userconfig, globalconfig):
            info = path.lstat()
            assert stat.S_ISREG(info.st_mode)
            assert info.st_nlink == 1
            assert stat.S_IMODE(info.st_mode) == 0o600
            assert path.read_bytes() == b""
        assert "/dev/null" not in {str(userconfig), str(globalconfig)}


class PnpmNpmConfigIsolationTests(unittest.TestCase):
    def test_missing_posix_nofollow_capability_fails_closed(self):
        with patch("setup_cli.installation.macos.os", new=object()):
            self.assertIsNone(_create_npm_config_files())

    def _run_adapter(self, root: Path, runner: _InspectingRunner):
        node = root / "node"
        node.write_text("controlled node\n", encoding="utf-8")
        node.chmod(0o700)
        npm = root / "npm"
        npm.write_text(
            "#!/usr/bin/env node\n// controlled entrypoint\n", encoding="utf-8"
        )
        npm.chmod(0o700)
        context = ExecutionContext(root, node_path=node)
        with patch(
            "setup_cli.installation.macos._inspect_tool",
            side_effect=(
                CheckResult("tool.pnpm", "pnpm", Status.FAIL, "missing"),
                CheckResult(
                    "tool.pnpm", "pnpm", Status.PASS, "ok", detected_version="10.33.0"
                ),
            ),
        ):
            result = MacOSInstallerAdapter(runner=runner).execute(
                _action(),
                context,
                cancellation=CancellationToken(),
                prior_results=(),
                owned_resources=(),
                register_owned_resource=lambda _handle: None,
            )
        return result, context, node

    @unittest.skipUnless(
        os.name == "posix"
        and hasattr(os, "O_NOFOLLOW")
        and hasattr(os, "geteuid")
        and hasattr(os, "fchmod"),
        "private npm config lease requires POSIX O_NOFOLLOW, geteuid, and fchmod semantics",
    )
    def test_private_configs_are_distinct_empty_and_cleaned_for_command_outcomes(self):
        outcomes = (
            (InstallCommandResult(0), ActionStatus.SUCCESS, None),
            (
                InstallCommandResult(1, stderr="npm error code EACCES\n"),
                ActionStatus.FAILED,
                "installer.command_failed",
            ),
            (
                InstallCommandResult(None, error_code="cancelled"),
                ActionStatus.CANCELLED,
                "installer.cancelled",
            ),
            (
                InstallCommandResult(None, error_code="timeout"),
                ActionStatus.FAILED,
                "installer.command_timeout",
            ),
        )
        for command_result, expected_status, expected_error in outcomes:
            with (
                self.subTest(expected_status=expected_status),
                tempfile.TemporaryDirectory() as temp,
            ):
                root = Path(temp)
                _repository(root)
                home = root / "home"
                home.mkdir()
                (home / ".npmrc").write_text(
                    "registry=https://untrusted.invalid\n", encoding="utf-8"
                )
                runner = _InspectingRunner(command_result)
                with patch.dict(os.environ, {"HOME": str(home)}):
                    result, _context, _node = self._run_adapter(root, runner)
                self.assertEqual(result.status, expected_status)
                self.assertEqual(result.error_code, expected_error)
                self.assertEqual(len(runner.calls), 1)
                args = runner.calls[0][1]
                self.assertIn("--no-save", args)
                self.assertIn("--package-lock=false", args)
                self.assertIn("--ignore-scripts", args)
                self.assertIn("--no-audit", args)
                self.assertIn("--no-fund", args)
                self.assertIn("--registry=https://registry.npmjs.org", args)
                userconfig, globalconfig = runner.config_snapshot
                self.assertFalse(userconfig.exists())
                self.assertFalse(globalconfig.exists())
                self.assertFalse(userconfig.parent.exists())
                if expected_status == ActionStatus.SUCCESS:
                    self.assertEqual(result.context_update.tool, "pnpm")
                else:
                    self.assertIsNone(result.context_update)
                    self.assertEqual(result.satisfied_check_ids, ())

    @unittest.skipUnless(
        os.name == "posix"
        and hasattr(os, "O_NOFOLLOW")
        and hasattr(os, "geteuid")
        and hasattr(os, "fchmod"),
        "private npm config lease requires POSIX O_NOFOLLOW, geteuid, and fchmod semantics",
    )
    def test_config_creation_failure_does_not_run_npm(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            _repository(root)
            node = root / "node"
            node.write_text("node", encoding="utf-8")
            node.chmod(0o700)
            npm = root / "npm"
            npm.write_text("#!/usr/bin/env node\n", encoding="utf-8")
            npm.chmod(0o700)
            runner = _InspectingRunner(InstallCommandResult(0))
            context = ExecutionContext(root, node_path=node)
            with (
                patch(
                    "setup_cli.installation.macos._inspect_tool",
                    return_value=CheckResult(
                        "tool.pnpm", "pnpm", Status.FAIL, "missing"
                    ),
                ),
                patch(
                    "setup_cli.installation.macos._create_npm_config_files",
                    return_value=None,
                ),
            ):
                result = MacOSInstallerAdapter(runner=runner).execute(
                    _action(),
                    context,
                    cancellation=CancellationToken(),
                    prior_results=(),
                    owned_resources=(),
                    register_owned_resource=lambda _handle: None,
                )
            self.assertEqual(result.error_code, "installer.npm_config_unsafe")
            self.assertEqual(runner.calls, [])
            self.assertIsNone(result.context_update)

    @unittest.skipUnless(
        os.name == "posix"
        and hasattr(os, "O_NOFOLLOW")
        and hasattr(os, "geteuid")
        and hasattr(os, "fchmod"),
        "private npm config lease requires POSIX O_NOFOLLOW, geteuid, and fchmod semantics",
    )
    def test_mkdtemp_failure_has_no_owned_resource_to_clean(self):
        with tempfile.TemporaryDirectory() as temp:
            with (
                patch(
                    "setup_cli.installation.macos.tempfile.gettempdir",
                    return_value=temp,
                ),
                patch(
                    "setup_cli.installation.macos.tempfile.mkdtemp",
                    side_effect=OSError("controlled creation failure"),
                ),
            ):
                self.assertIsNone(_create_npm_config_files())
            self.assertEqual(list(Path(temp).iterdir()), [])

    @unittest.skipUnless(
        os.name == "posix"
        and hasattr(os, "O_NOFOLLOW")
        and hasattr(os, "geteuid")
        and hasattr(os, "fchmod"),
        "private npm config lease requires POSIX O_NOFOLLOW, geteuid, and fchmod semantics",
    )
    def test_directory_identity_probe_failure_reports_cleanup_uncertainty(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            _repository(root)
            private_tmp = root / "private-tmp"
            private_tmp.mkdir(mode=0o700)
            runner = _InspectingRunner(InstallCommandResult(0))
            real_mkdtemp = tempfile.mkdtemp
            real_lstat = Path.lstat
            created_directories = []

            def create_directory(*args, **kwargs):
                value = Path(real_mkdtemp(*args, **kwargs))
                created_directories.append(value)
                return value

            def fail_owned_directory_lstat(path):
                if path in created_directories:
                    raise OSError("controlled identity probe failure")
                return real_lstat(path)

            with (
                patch(
                    "setup_cli.installation.macos.tempfile.gettempdir",
                    return_value=str(private_tmp),
                ),
                patch(
                    "setup_cli.installation.macos.tempfile.mkdtemp",
                    side_effect=create_directory,
                ),
                patch.object(Path, "lstat", fail_owned_directory_lstat),
            ):
                result, _context, _node = self._run_adapter(root, runner)

            self.assertEqual(result.status, ActionStatus.FAILED)
            self.assertEqual(result.error_code, "installer.npm_config_cleanup_failed")
            self.assertEqual(runner.calls, [])
            self.assertIsNone(result.context_update)
            self.assertEqual(result.satisfied_check_ids, ())
            self.assertEqual(len(created_directories), 1)
            self.assertTrue(created_directories[0].is_dir())

    @unittest.skipUnless(
        os.name == "posix"
        and hasattr(os, "O_NOFOLLOW")
        and hasattr(os, "geteuid")
        and hasattr(os, "fchmod"),
        "private npm config lease requires POSIX O_NOFOLLOW, geteuid, and fchmod semantics",
    )
    def test_runtime_project_npmrc_is_rejected_before_install(self):
        for kind in ("file", "symlink", "dangling_symlink", "directory", "denied"):
            with self.subTest(kind=kind), tempfile.TemporaryDirectory() as temp:
                root = Path(temp)
                _repository(root)
                runtime = root / ".setup" / "runtimes" / "pnpm"
                runtime.mkdir(parents=True)
                project_config = runtime / ".npmrc"
                external = root / "external.npmrc"
                external.write_text("synthetic user data\n", encoding="utf-8")
                if kind == "file":
                    project_config.write_text(
                        "strict-ssl=false\nregistry=https://synthetic.invalid/\n",
                        encoding="utf-8",
                    )
                elif kind == "symlink":
                    project_config.symlink_to(external)
                elif kind == "dangling_symlink":
                    project_config.symlink_to(root / "missing-target")
                elif kind == "directory":
                    project_config.mkdir()
                    (project_config / "marker").write_text("keep", encoding="utf-8")

                runner = _InspectingRunner(InstallCommandResult(0))
                original_lstat = Path.lstat

                def lstat(
                    path: Path,
                    *,
                    _kind=kind,
                    _project_config=project_config,
                    _original_lstat=original_lstat,
                ):
                    if _kind == "denied" and path == _project_config:
                        raise PermissionError("synthetic permission failure")
                    return _original_lstat(path)

                with patch.object(Path, "lstat", lstat):
                    result, _context, _node = self._run_adapter(root, runner)
                self.assertEqual(result.status, ActionStatus.FAILED)
                self.assertEqual(result.error_code, "installer.npm_config_unsafe")
                self.assertEqual(runner.calls, [])
                self.assertIsNone(result.context_update)
                self.assertEqual(result.satisfied_check_ids, ())
                if kind == "file":
                    self.assertEqual(
                        project_config.read_text(encoding="utf-8"),
                        "strict-ssl=false\nregistry=https://synthetic.invalid/\n",
                    )
                elif kind == "symlink":
                    self.assertEqual(project_config.resolve(), external.resolve())
                    self.assertEqual(
                        external.read_text(encoding="utf-8"), "synthetic user data\n"
                    )
                elif kind == "dangling_symlink":
                    self.assertEqual(
                        os.readlink(project_config), str(root / "missing-target")
                    )
                elif kind == "directory":
                    self.assertEqual(
                        (project_config / "marker").read_text(encoding="utf-8"), "keep"
                    )
                elif kind == "denied":
                    self.assertFalse(project_config.exists())

    @unittest.skipUnless(
        os.name == "posix"
        and hasattr(os, "O_NOFOLLOW")
        and hasattr(os, "geteuid")
        and hasattr(os, "fchmod"),
        "private npm config lease requires POSIX O_NOFOLLOW, geteuid, and fchmod semantics",
    )
    def test_missing_runtime_project_config_allows_isolated_command(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            _repository(root)
            runner = _InspectingRunner(InstallCommandResult(0))
            result, _context, _node = self._run_adapter(root, runner)
            runtime_config = root / ".setup" / "runtimes" / "pnpm" / ".npmrc"
            self.assertEqual(result.status, ActionStatus.SUCCESS)
            self.assertEqual(len(runner.calls), 1)
            self.assertFalse(runtime_config.exists())
            self.assertIsNotNone(result.context_update)

    @unittest.skipUnless(
        os.name == "posix"
        and hasattr(os, "O_NOFOLLOW")
        and hasattr(os, "geteuid")
        and hasattr(os, "fchmod"),
        "private npm config lease requires POSIX O_NOFOLLOW, geteuid, and fchmod semantics",
    )
    def test_repository_npmrc_is_ignored_by_prefix_install_contract(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            _repository(root)
            (root / ".npmrc").write_text(
                "strict-ssl=false\nregistry=https://synthetic.invalid/\n",
                encoding="utf-8",
            )
            runner = _InspectingRunner(InstallCommandResult(1, stderr="failed\n"))
            result, _context, _node = self._run_adapter(root, runner)
            self.assertEqual(result.error_code, "installer.command_failed")
            self.assertEqual(len(runner.calls), 1)

    @unittest.skipUnless(
        os.name == "posix"
        and hasattr(os, "O_NOFOLLOW")
        and hasattr(os, "geteuid")
        and hasattr(os, "fchmod"),
        "private npm config lease requires POSIX O_NOFOLLOW, geteuid, and fchmod semantics",
    )
    def test_partial_config_creation_failure_cleans_created_files(self):
        with tempfile.TemporaryDirectory() as temp:
            real_open = os.open
            created_user_configs = []

            def fail_second_config(path, flags, mode=0o777, *, dir_fd=None):
                if Path(path).name == "global.npmrc":
                    raise OSError("controlled config creation failure")
                descriptor = real_open(path, flags, mode, dir_fd=dir_fd)
                if Path(path).name == "user.npmrc":
                    created_user_configs.append(Path(path))
                return descriptor

            with (
                patch(
                    "setup_cli.installation.macos.tempfile.gettempdir",
                    return_value=temp,
                ),
                patch(
                    "setup_cli.installation.macos.os.open",
                    side_effect=fail_second_config,
                ),
            ):
                lease = _create_npm_config_files()

            self.assertIsNone(lease)
            self.assertEqual(len(created_user_configs), 1)
            self.assertFalse(created_user_configs[0].exists())
            self.assertFalse(created_user_configs[0].parent.exists())

    @unittest.skipUnless(
        os.name == "posix"
        and hasattr(os, "O_NOFOLLOW")
        and hasattr(os, "geteuid")
        and hasattr(os, "fchmod"),
        "private npm config lease requires POSIX O_NOFOLLOW, geteuid, and fchmod semantics",
    )
    def test_keyboard_interrupt_after_first_config_cleans_owned_resources(self):
        with tempfile.TemporaryDirectory() as temp:
            real_open = os.open
            created = []

            def interrupt_second(path, flags, mode=0o777, *, dir_fd=None):
                if Path(path).name == "global.npmrc":
                    raise KeyboardInterrupt
                descriptor = real_open(path, flags, mode, dir_fd=dir_fd)
                created.append(Path(path))
                return descriptor

            with (
                patch(
                    "setup_cli.installation.macos.tempfile.gettempdir",
                    return_value=temp,
                ),
                patch(
                    "setup_cli.installation.macos.os.open",
                    side_effect=interrupt_second,
                ),
                self.assertRaises(_NpmConfigCreationCancelled) as raised,
            ):
                _create_npm_config_files()

            self.assertFalse(raised.exception.cleanup_failed)
            self.assertEqual(len(created), 1)
            self.assertFalse(created[0].exists())
            self.assertEqual(list(Path(temp).iterdir()), [])

    @unittest.skipUnless(
        os.name == "posix"
        and hasattr(os, "O_NOFOLLOW")
        and hasattr(os, "geteuid")
        and hasattr(os, "fchmod"),
        "private npm config lease requires POSIX O_NOFOLLOW, geteuid, and fchmod semantics",
    )
    def test_keyboard_interrupt_during_second_config_never_unlinks_unowned_file(self):
        with tempfile.TemporaryDirectory() as temp:
            real_open = os.open
            unowned = []

            def interrupt_after_second_create(path, flags, mode=0o777, *, dir_fd=None):
                descriptor = real_open(path, flags, mode, dir_fd=dir_fd)
                if Path(path).name == "global.npmrc":
                    unowned.append(Path(path))
                    os.close(descriptor)
                    raise KeyboardInterrupt
                return descriptor

            try:
                with (
                    patch(
                        "setup_cli.installation.macos.tempfile.gettempdir",
                        return_value=temp,
                    ),
                    patch(
                        "setup_cli.installation.macos.os.open",
                        side_effect=interrupt_after_second_create,
                    ),
                    self.assertRaises(_NpmConfigCreationCancelled) as raised,
                ):
                    _create_npm_config_files()
                self.assertTrue(raised.exception.cleanup_failed)
                self.assertEqual(len(unowned), 1)
                self.assertTrue(unowned[0].is_file())
                self.assertEqual(unowned[0].read_bytes(), b"")
            finally:
                # Test-owned TemporaryDirectory cleanup handles this deliberately
                # unregistered file after asserting production code did not unlink it.
                for path in unowned:
                    if path.exists():
                        path.unlink()
                for child in Path(temp).iterdir():
                    if child.is_dir():
                        child.rmdir()

    @unittest.skipUnless(
        os.name == "posix"
        and hasattr(os, "O_NOFOLLOW")
        and hasattr(os, "geteuid")
        and hasattr(os, "fchmod"),
        "private npm config lease requires POSIX O_NOFOLLOW, geteuid, and fchmod semantics",
    )
    def test_creation_cancellation_never_runs_npm_and_preserves_cleanup_priority(self):
        for cleanup_failed, expected_status, expected_error in (
            (False, ActionStatus.CANCELLED, "installer.cancelled"),
            (True, ActionStatus.FAILED, "installer.npm_config_cleanup_failed"),
        ):
            with (
                self.subTest(cleanup_failed=cleanup_failed),
                tempfile.TemporaryDirectory() as temp,
            ):
                root = Path(temp)
                _repository(root)
                node = root / "node"
                node.write_text("node", encoding="utf-8")
                node.chmod(0o700)
                npm = root / "npm"
                npm.write_text("#!/usr/bin/env node\\n", encoding="utf-8")
                npm.chmod(0o700)
                runner = _InspectingRunner(InstallCommandResult(0))
                context = ExecutionContext(root, node_path=node)
                cancellation = CancellationToken()
                with (
                    patch(
                        "setup_cli.installation.macos._inspect_tool",
                        return_value=CheckResult(
                            "tool.pnpm", "pnpm", Status.FAIL, "missing"
                        ),
                    ),
                    patch(
                        "setup_cli.installation.macos._create_npm_config_files",
                        side_effect=_NpmConfigCreationCancelled(
                            cleanup_failed=cleanup_failed
                        ),
                    ),
                ):
                    result = MacOSInstallerAdapter(runner=runner).execute(
                        _action(),
                        context,
                        cancellation=cancellation,
                        prior_results=(),
                        owned_resources=(),
                        register_owned_resource=lambda _handle: None,
                    )
                self.assertTrue(cancellation.is_cancelled)
                self.assertEqual(result.status, expected_status)
                self.assertEqual(result.error_code, expected_error)
                self.assertEqual(runner.calls, [])
                self.assertEqual(result.satisfied_check_ids, ())
                self.assertIsNone(result.context_update)

    @unittest.skipUnless(
        os.name == "posix"
        and hasattr(os, "O_NOFOLLOW")
        and hasattr(os, "geteuid")
        and hasattr(os, "fchmod"),
        "private npm config lease requires POSIX O_NOFOLLOW, geteuid, and fchmod semantics",
    )
    def test_cleanup_refuses_replaced_config_and_preserves_external_target(self):
        with tempfile.TemporaryDirectory() as temp:
            sentinel = Path(temp) / "sentinel"
            sentinel.write_text("keep", encoding="utf-8")
            lease = _create_npm_config_files()
            self.assertIsNotNone(lease)
            assert lease is not None
            lease.userconfig.unlink()
            lease.userconfig.symlink_to(sentinel)
            self.assertFalse(lease.cleanup())
            self.assertEqual(sentinel.read_text(encoding="utf-8"), "keep")
            self.assertTrue(lease.directory.exists())

    @unittest.skipUnless(
        os.name == "posix"
        and hasattr(os, "O_NOFOLLOW")
        and hasattr(os, "geteuid")
        and hasattr(os, "fchmod"),
        "private npm config lease requires POSIX O_NOFOLLOW, geteuid, and fchmod semantics",
    )
    def test_failed_cleanup_prevents_success_and_context_handoff(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            _repository(root)
            node = root / "node"
            node.write_text("node", encoding="utf-8")
            node.chmod(0o700)
            npm = root / "npm"
            npm.write_text("#!/usr/bin/env node\n", encoding="utf-8")
            npm.chmod(0o700)
            real_lease = _create_npm_config_files()
            self.assertIsNotNone(real_lease)
            assert real_lease is not None

            class CleanupFailsOnce:
                userconfig = real_lease.userconfig
                globalconfig = real_lease.globalconfig

                def cleanup(self):
                    return False

            runner = _InspectingRunner(InstallCommandResult(0))
            context = ExecutionContext(root, node_path=node)
            with (
                patch(
                    "setup_cli.installation.macos._inspect_tool",
                    side_effect=(
                        CheckResult("tool.pnpm", "pnpm", Status.FAIL, "missing"),
                        CheckResult(
                            "tool.pnpm",
                            "pnpm",
                            Status.PASS,
                            "ok",
                            detected_version="10.33.0",
                        ),
                    ),
                ),
                patch(
                    "setup_cli.installation.macos._create_npm_config_files",
                    return_value=CleanupFailsOnce(),
                ),
            ):
                result = MacOSInstallerAdapter(runner=runner).execute(
                    _action(),
                    context,
                    cancellation=CancellationToken(),
                    prior_results=(),
                    owned_resources=(),
                    register_owned_resource=lambda _handle: None,
                )
            self.assertEqual(result.error_code, "installer.npm_config_cleanup_failed")
            self.assertIsNone(result.context_update)
            self.assertEqual(result.satisfied_check_ids, ())
            self.assertTrue(real_lease.cleanup())

    @unittest.skipUnless(
        os.name == "posix"
        and hasattr(os, "O_NOFOLLOW")
        and hasattr(os, "geteuid")
        and hasattr(os, "fchmod"),
        "private npm config lease requires POSIX O_NOFOLLOW, geteuid, and fchmod semantics",
    )
    def test_command_failure_and_config_cleanup_failure_preserve_safe_diagnostic(self):
        outcomes = (
            (
                InstallCommandResult(1, stderr="npm error code EACCES\nsecret-token"),
                CommandFailureReason.NONZERO_EXIT,
            ),
            (
                InstallCommandResult(None, error_code="timeout"),
                CommandFailureReason.TIMEOUT,
            ),
            (
                InstallCommandResult(None, error_code="cancelled"),
                CommandFailureReason.CANCELLED,
            ),
        )
        for outcome, expected_reason in outcomes:
            with (
                self.subTest(reason=expected_reason),
                tempfile.TemporaryDirectory() as temp,
            ):
                root = Path(temp)
                _repository(root)
                node = root / "node"
                node.write_text("node", encoding="utf-8")
                node.chmod(0o700)
                npm = root / "npm"
                npm.write_text("#!/usr/bin/env node\\n", encoding="utf-8")
                npm.chmod(0o700)
                real_lease = _create_npm_config_files()
                self.assertIsNotNone(real_lease)
                assert real_lease is not None

                class CleanupFails:
                    userconfig = real_lease.userconfig
                    globalconfig = real_lease.globalconfig

                    def cleanup(self):
                        return False

                runner = _InspectingRunner(outcome)
                with (
                    patch(
                        "setup_cli.installation.macos._inspect_tool",
                        return_value=CheckResult(
                            "tool.pnpm", "pnpm", Status.FAIL, "missing"
                        ),
                    ),
                    patch(
                        "setup_cli.installation.macos._create_npm_config_files",
                        return_value=CleanupFails(),
                    ),
                ):
                    result, _context, _node = self._run_adapter(root, runner)

                self.assertEqual(result.status, ActionStatus.FAILED)
                self.assertEqual(
                    result.error_code, "installer.npm_config_cleanup_failed"
                )
                diagnostic = result.command_failure_diagnostic
                self.assertIsNotNone(diagnostic)
                self.assertEqual(diagnostic.reason, expected_reason)
                self.assertTrue(diagnostic.npm_config_cleanup_failed)
                self.assertEqual(result.satisfied_check_ids, ())
                self.assertIsNone(result.context_update)
                self.assertNotIn("secret-token", repr(result))
                self.assertNotIn(str(root), repr(result))
                self.assertTrue(real_lease.cleanup())

    @unittest.skipUnless(
        os.name == "posix"
        and hasattr(os, "O_NOFOLLOW")
        and hasattr(os, "geteuid")
        and hasattr(os, "fchmod"),
        "private npm config lease requires POSIX O_NOFOLLOW, geteuid, and fchmod semantics",
    )
    def test_runner_exception_is_safely_classified_and_does_not_leak_text(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            _repository(root)
            node = root / "node"
            node.write_text("node", encoding="utf-8")
            node.chmod(0o700)
            npm = root / "npm"
            npm.write_text("#!/usr/bin/env node\\n", encoding="utf-8")
            npm.chmod(0o700)
            lease = _create_npm_config_files()
            self.assertIsNotNone(lease)
            assert lease is not None

            class RaisingRunner:
                def run(self, *_args, **_kwargs):
                    raise RuntimeError("secret-token /private/private-cache")

            context = ExecutionContext(root, node_path=node)
            with (
                patch(
                    "setup_cli.installation.macos._inspect_tool",
                    return_value=CheckResult(
                        "tool.pnpm", "pnpm", Status.FAIL, "missing"
                    ),
                ),
                patch(
                    "setup_cli.installation.macos._create_npm_config_files",
                    return_value=lease,
                ),
            ):
                result = MacOSInstallerAdapter(runner=RaisingRunner()).execute(
                    _action(),
                    context,
                    cancellation=CancellationToken(),
                    prior_results=(),
                    owned_resources=(),
                    register_owned_resource=lambda _handle: None,
                )
            self.assertEqual(result.error_code, "installer.runner_internal_error")
            self.assertEqual(
                result.command_failure_diagnostic.reason,
                CommandFailureReason.RUNNER_ERROR,
            )
            self.assertIsNone(result.context_update)
            self.assertEqual(result.satisfied_check_ids, ())
            self.assertNotIn("secret-token", repr(result))
            self.assertNotIn("/private/private-cache", repr(result))

    @unittest.skipUnless(
        os.name == "posix"
        and hasattr(os, "O_NOFOLLOW")
        and hasattr(os, "geteuid")
        and hasattr(os, "fchmod"),
        "private npm config lease requires POSIX O_NOFOLLOW, geteuid, and fchmod semantics",
    )
    def test_partial_creation_cleanup_failure_is_distinct_and_not_run(self):
        with tempfile.TemporaryDirectory() as temp:
            real_open = os.open
            cleanup_args = []
            real_cleanup = __import__(
                "setup_cli.installation.macos",
                fromlist=["_cleanup_owned_npm_config_files"],
            )._cleanup_owned_npm_config_files

            def fail_second(path, flags, mode=0o777, *, dir_fd=None):
                if Path(path).name == "global.npmrc":
                    raise OSError("controlled failure")
                return real_open(path, flags, mode, dir_fd=dir_fd)

            def fail_cleanup(parent, directory, identity, files):
                cleanup_args.append((parent, directory, identity, files))
                return False

            with (
                patch(
                    "setup_cli.installation.macos.tempfile.gettempdir",
                    return_value=temp,
                ),
                patch("setup_cli.installation.macos.os.open", side_effect=fail_second),
                patch(
                    "setup_cli.installation.macos._cleanup_owned_npm_config_files",
                    side_effect=fail_cleanup,
                ),
                self.assertRaises(_NpmConfigCleanupFailed),
            ):
                _create_npm_config_files()
            self.assertEqual(len(cleanup_args), 1)
            parent, directory, identity, files = cleanup_args[0]
            self.assertTrue(real_cleanup(parent, directory, identity, files))
            self.assertFalse(directory.exists())

    @unittest.skipUnless(
        os.name == "posix"
        and hasattr(os, "O_NOFOLLOW")
        and hasattr(os, "geteuid")
        and hasattr(os, "fchmod"),
        "private npm config lease requires POSIX O_NOFOLLOW, geteuid, and fchmod semantics",
    )
    def test_partial_creation_cleanup_failure_blocks_npm_command(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            _repository(root)
            node = root / "node"
            node.write_text("node", encoding="utf-8")
            node.chmod(0o700)
            npm = root / "npm"
            npm.write_text("#!/usr/bin/env node\\n", encoding="utf-8")
            npm.chmod(0o700)
            runner = _InspectingRunner(InstallCommandResult(0))
            with (
                patch(
                    "setup_cli.installation.macos._inspect_tool",
                    return_value=CheckResult(
                        "tool.pnpm", "pnpm", Status.FAIL, "missing"
                    ),
                ),
                patch(
                    "setup_cli.installation.macos._create_npm_config_files",
                    side_effect=_NpmConfigCleanupFailed,
                ),
            ):
                result, _context, _node = self._run_adapter(root, runner)
            self.assertEqual(result.error_code, "installer.npm_config_cleanup_failed")
            self.assertEqual(runner.calls, [])
            self.assertIsNone(result.context_update)
            self.assertEqual(result.satisfied_check_ids, ())

    @unittest.skipUnless(
        os.name == "posix"
        and hasattr(os, "O_NOFOLLOW")
        and hasattr(os, "geteuid")
        and hasattr(os, "fchmod"),
        "private npm config lease requires POSIX O_NOFOLLOW, geteuid, and fchmod semantics",
    )
    def test_cleanup_refuses_replaced_directory_identity(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            sentinel = root / "sentinel"
            sentinel.write_text("keep", encoding="utf-8")
            lease = _create_npm_config_files()
            self.assertIsNotNone(lease)
            assert lease is not None
            moved = lease.directory.with_name(lease.directory.name + "-owned")
            lease.directory.rename(moved)
            lease.directory.symlink_to(sentinel)
            self.assertFalse(lease.cleanup())
            self.assertEqual(sentinel.read_text(encoding="utf-8"), "keep")
            lease.directory.unlink()
            moved.rename(lease.directory)
            self.assertTrue(lease.cleanup())

    @unittest.skipUnless(
        shutil.which("npm") and shutil.which("node"), "宿主機未提供 npm／Node"
    )
    @unittest.skipUnless(
        os.name == "posix"
        and hasattr(os, "O_NOFOLLOW")
        and hasattr(os, "geteuid")
        and hasattr(os, "fchmod"),
        "private npm config lease requires POSIX O_NOFOLLOW, geteuid, and fchmod semantics",
    )
    def test_host_npm_version_accepts_distinct_configs_without_install_or_network(self):
        npm = shutil.which("npm")
        node = shutil.which("node")
        self.assertIsNotNone(npm)
        self.assertIsNotNone(node)
        lease = _create_npm_config_files()
        self.assertIsNotNone(lease)
        assert lease is not None
        try:
            with tempfile.TemporaryDirectory() as temp:
                home = Path(temp) / "home"
                home.mkdir()
                (home / ".npmrc").write_text(
                    "registry=https://untrusted.invalid\n", encoding="utf-8"
                )
                env = {
                    "HOME": str(home),
                    "PATH": os.pathsep.join(
                        {str(Path(npm).parent), str(Path(node).parent)}
                    ),
                }
                old = subprocess.run(
                    [
                        npm,
                        "--userconfig",
                        os.devnull,
                        "--globalconfig",
                        os.devnull,
                        "--version",
                    ],
                    cwd=temp,
                    env=env,
                    capture_output=True,
                    timeout=15,
                    check=False,
                )
                current = subprocess.run(
                    [
                        npm,
                        "--userconfig",
                        str(lease.userconfig),
                        "--globalconfig",
                        str(lease.globalconfig),
                        "--version",
                    ],
                    cwd=temp,
                    env=env,
                    capture_output=True,
                    timeout=15,
                    check=False,
                )
                self.assertIn(old.returncode, {0, 1})
                self.assertEqual(
                    current.returncode, 0, current.stderr.decode(errors="replace")
                )
                self.assertTrue(current.stdout.strip())
                for key, expected_path in (
                    ("userconfig", lease.userconfig),
                    ("globalconfig", lease.globalconfig),
                ):
                    observed = subprocess.run(
                        [
                            npm,
                            "--userconfig",
                            str(lease.userconfig),
                            "--globalconfig",
                            str(lease.globalconfig),
                            "config",
                            "get",
                            key,
                        ],
                        cwd=temp,
                        env=env,
                        capture_output=True,
                        timeout=15,
                        check=False,
                    )
                    self.assertEqual(
                        observed.returncode,
                        0,
                        observed.stderr.decode(errors="replace"),
                    )
                    self.assertEqual(
                        observed.stdout.decode(errors="replace").strip(),
                        str(expected_path),
                    )
                registry = subprocess.run(
                    [
                        npm,
                        "--userconfig",
                        str(lease.userconfig),
                        "--globalconfig",
                        str(lease.globalconfig),
                        "config",
                        "get",
                        "registry",
                    ],
                    cwd=temp,
                    env=env,
                    capture_output=True,
                    timeout=15,
                    check=False,
                )
                self.assertEqual(
                    registry.returncode,
                    0,
                    registry.stderr.decode(errors="replace"),
                )
                self.assertNotIn(
                    "untrusted.invalid",
                    registry.stdout.decode(errors="replace"),
                )
        finally:
            self.assertTrue(lease.cleanup())

    @unittest.skipUnless(
        shutil.which("npm") and shutil.which("node"), "宿主機未提供 npm／Node"
    )
    @unittest.skipUnless(
        os.name == "posix"
        and hasattr(os, "O_NOFOLLOW")
        and hasattr(os, "geteuid")
        and hasattr(os, "fchmod"),
        "private npm config lease requires POSIX O_NOFOLLOW, geteuid, and fchmod semantics",
    )
    def test_host_npm_project_config_lookup_and_cli_precedence_are_read_only(self):
        npm = shutil.which("npm")
        node = shutil.which("node")
        self.assertIsNotNone(npm)
        self.assertIsNotNone(node)
        lease = _create_npm_config_files()
        self.assertIsNotNone(lease)
        assert lease is not None
        try:
            with tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary) / "repository"
                runtime = root / ".setup" / "runtimes" / "pnpm"
                home = Path(temporary) / "home"
                runtime.mkdir(parents=True)
                home.mkdir()
                root.joinpath("package.json").write_text(
                    json.dumps(
                        {
                            "name": "npm-config-fixture",
                            "private": True,
                            "packageManager": "pnpm@10.33.0",
                            "engines": {"node": ">=20"},
                            "workspaces": ["apps/*"],
                        }
                    ),
                    encoding="utf-8",
                )
                root.joinpath("pnpm-workspace.yaml").write_text(
                    "packages:\n  - 'apps/*'\n", encoding="utf-8"
                )
                widget = root / "apps" / "widget"
                widget.mkdir(parents=True)
                widget.joinpath("package.json").write_text(
                    json.dumps({"name": "@embaid/widget", "version": "0.0.0"}),
                    encoding="utf-8",
                )
                root.joinpath(".npmrc").write_text(
                    "registry=https://repository.invalid/\nstrict-ssl=true\n",
                    encoding="utf-8",
                )
                runtime.joinpath(".npmrc").write_text(
                    "registry=https://runtime.invalid/\nstrict-ssl=false\n"
                    "ignore-scripts=false\naudit=true\nfund=true\npackage-lock=true\n",
                    encoding="utf-8",
                )
                home.joinpath(".npmrc").write_text(
                    "registry=https://home.invalid/\n", encoding="utf-8"
                )
                environment = {
                    "HOME": str(home),
                    "PATH": os.pathsep.join(
                        (
                            str(Path(node).parent),
                            str(Path(npm).parent),
                            "/usr/bin",
                            "/bin",
                        )
                    ),
                }

                npm_entrypoint = Path(node).parent / "npm"
                self.assertTrue(npm_entrypoint.is_file())
                isolated_config_args = [
                    "--userconfig",
                    str(lease.userconfig),
                    "--globalconfig",
                    str(lease.globalconfig),
                ]
                production_options = [
                    "--prefix",
                    str(runtime),
                    "--no-save",
                    "--package-lock=false",
                    "--ignore-scripts",
                    "--no-audit",
                    "--no-fund",
                    *isolated_config_args,
                    "--registry=https://registry.npmjs.org",
                ]

                def read_config(
                    key: str,
                    *options: str,
                    with_prefix: bool = True,
                    production_flags: bool = True,
                ):
                    if not with_prefix:
                        selected_options = isolated_config_args
                    elif production_flags:
                        selected_options = production_options
                    else:
                        selected_options = [
                            "--prefix",
                            str(runtime),
                            "--no-save",
                            "--package-lock=false",
                            "--ignore-scripts",
                            "--no-audit",
                            "--no-fund",
                            *isolated_config_args,
                        ]
                    command = [
                        node,
                        str(npm_entrypoint),
                        *selected_options,
                        *options,
                        "config",
                        "get",
                        key,
                    ]
                    return subprocess.run(
                        command,
                        cwd=root,
                        env=environment,
                        capture_output=True,
                        text=True,
                        timeout=15,
                        check=False,
                    )

                root_value = read_config("registry", with_prefix=False)
                self.assertEqual(root_value.returncode, 0, root_value.stderr)
                self.assertEqual(
                    root_value.stdout.strip(), "https://repository.invalid/"
                )
                runtime_value = read_config("registry", production_flags=False)
                self.assertEqual(runtime_value.returncode, 0, runtime_value.stderr)
                self.assertEqual(
                    runtime_value.stdout.strip(), "https://runtime.invalid/"
                )
                runtime_tls = read_config("strict-ssl")
                self.assertEqual(runtime_tls.returncode, 0, runtime_tls.stderr)
                self.assertEqual(runtime_tls.stdout.strip(), "false")

                runtime_project_config = runtime / ".npmrc"
                held_runtime_config = runtime / ".npmrc.fixture-held"
                runtime_project_config.rename(held_runtime_config)
                try:
                    prefix_without_runtime_config = read_config(
                        "registry", production_flags=False
                    )
                    self.assertEqual(
                        prefix_without_runtime_config.returncode,
                        0,
                        prefix_without_runtime_config.stderr,
                    )
                    self.assertEqual(
                        prefix_without_runtime_config.stdout.strip(),
                        "https://registry.npmjs.org/",
                    )
                finally:
                    held_runtime_config.rename(runtime_project_config)

                for key, expected in (
                    ("registry", "https://registry.npmjs.org/"),
                    ("ignore-scripts", "true"),
                    ("audit", "false"),
                    ("fund", "false"),
                    ("package-lock", "false"),
                ):
                    option = {
                        "registry": "--registry=https://registry.npmjs.org",
                        "ignore-scripts": "--ignore-scripts",
                        "audit": "--no-audit",
                        "fund": "--no-fund",
                        "package-lock": "--package-lock=false",
                    }[key]
                    observed = read_config(key, option)
                    self.assertEqual(observed.returncode, 0, observed.stderr)
                    self.assertEqual(observed.stdout.strip(), expected, key)

                runtime_project_config.rename(held_runtime_config)
                try:
                    strict_ssl_without_project_config = read_config("strict-ssl")
                    self.assertEqual(
                        strict_ssl_without_project_config.returncode,
                        0,
                        strict_ssl_without_project_config.stderr,
                    )
                    self.assertEqual(
                        strict_ssl_without_project_config.stdout.strip(), "true"
                    )
                finally:
                    held_runtime_config.rename(runtime_project_config)

                for key, expected in (
                    ("userconfig", str(lease.userconfig)),
                    ("globalconfig", str(lease.globalconfig)),
                ):
                    observed = read_config(key)
                    self.assertEqual(observed.returncode, 0, observed.stderr)
                    self.assertEqual(observed.stdout.strip(), expected)
        finally:
            self.assertTrue(lease.cleanup())


if __name__ == "__main__":
    unittest.main()
