import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from rich.console import Console
from setup_cli.core.commands import CommandResult, _child_environment, run_command
from setup_cli.core.http import (
    NoRedirectHandler,
    open_without_redirect,
    validate_loopback_http_url,
)
from setup_cli.core.models import CheckResult, DoctorReport, Status
from setup_cli.core.versions import at_least, is_prerelease, parse_version
from setup_cli.deployments.local import (
    LocalDeployment,
    _api_dependencies,
    _api_venv_python,
    _apple_python_shim_state,
    _config_check,
    _find_python,
    _frontend_dependencies,
    _python_tool_check,
    _service,
    _tool,
    read_env,
    run_diagnostics,
)
from setup_cli.doctor import main
from setup_cli.platforms import darwin, get_platform_adapter, linux, windows
from setup_cli.platforms.darwin import DarwinPlatformAdapter
from setup_cli.platforms.linux import LinuxPlatformAdapter
from setup_cli.platforms.unsupported import UnsupportedPlatformAdapter
from setup_cli.platforms.windows import WindowsPlatformAdapter
from setup_cli.providers.ollama import (
    canonical_model_name,
    check_installation,
    check_model,
    check_service,
    fetch_models,
)
from setup_cli.ui.json_output import render_json
from setup_cli.ui.terminal import render_terminal


def _api_venv_layout(root: Path) -> tuple[Path, Path]:
    """Create the host's expected API venv paths for mocked probe tests."""
    venv = root / "apps/api/.venv"
    venv.mkdir(parents=True, exist_ok=True)
    base_executable = Path(getattr(sys, "_base_executable", sys.executable))
    (venv / "pyvenv.cfg").write_text(
        f"home = {base_executable.parent}\n", encoding="utf-8"
    )
    if sys.platform == "win32":
        return venv / "Scripts/python.exe", venv / "Lib/site-packages"
    return (
        venv / "bin/python",
        venv
        / "lib"
        / f"python{sys.version_info.major}.{sys.version_info.minor}"
        / "site-packages",
    )


class VersionTests(unittest.TestCase):
    def test_tool_probe_timeout_uses_platform_default_and_honors_explicit_value(self):
        from setup_cli.deployments import local
        from setup_cli.installation.context import ExecutionContext
        from setup_cli.installation.macos import _inspect_tool

        with patch("setup_cli.deployments.local.os.name", "nt"):
            self.assertEqual(local._default_tool_version_probe_timeout_seconds(), 6.0)
        with patch("setup_cli.deployments.local.os.name", "posix"):
            self.assertEqual(local._default_tool_version_probe_timeout_seconds(), 3.0)

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            context = ExecutionContext(root)
            for default_timeout in (3.0, 6.0):
                with self.subTest(default_timeout=default_timeout):
                    with (
                        patch(
                            "setup_cli.deployments.local._default_tool_version_probe_timeout_seconds",
                            return_value=default_timeout,
                        ),
                        patch(
                            "setup_cli.deployments.local.run_command",
                            return_value=CommandResult(
                                "uv --version", 0, "uv 0.13.13\n"
                            ),
                        ) as run,
                    ):
                        _inspect_tool("tool.uv", "uv", Path(sys.executable), context)
                    self.assertEqual(run.call_args.kwargs["timeout"], default_timeout)

            for timeout in (3.0, 15.0):
                with self.subTest(explicit_timeout=timeout):
                    with (
                        patch(
                            "setup_cli.deployments.local._default_tool_version_probe_timeout_seconds",
                            return_value=6.0,
                        ),
                        patch(
                            "setup_cli.deployments.local.run_command",
                            return_value=CommandResult(
                                "uv --version", 0, "uv 0.13.13\n"
                            ),
                        ) as run,
                    ):
                        _inspect_tool(
                            "tool.uv",
                            "uv",
                            Path(sys.executable),
                            context,
                            timeout=timeout,
                        )
                    self.assertEqual(run.call_args.kwargs["timeout"], timeout)

    @unittest.skipUnless(
        os.name == "posix",
        "simulates macOS /usr/bin and CommandLineTools POSIX path semantics",
    )
    def test_apple_python_shim_requires_read_only_developer_directory_probe(self):
        from setup_cli.core.commands import CommandResult

        original_resolve = Path.resolve
        original_is_file = Path.is_file
        original_is_dir = Path.is_dir

        def resolve(path, strict=False):
            if str(path) == "/usr/bin/python3":
                return Path("/usr/bin/python3")
            return original_resolve(path, strict=strict)

        def is_file(path):
            if str(path) == "/usr/bin/xcode-select":
                return True
            return original_is_file(path)

        def is_dir(path):
            if str(path) == "/Applications/Developer/CommandLineTools":
                return True
            return original_is_dir(path)

        with (
            patch("setup_cli.deployments.local.sys.platform", "darwin"),
            patch.object(Path, "resolve", resolve),
            patch.object(Path, "is_file", is_file),
            patch.object(Path, "is_dir", is_dir),
        ):
            with patch(
                "setup_cli.deployments.local.run_command",
                return_value=CommandResult(
                    "xcode-select", 2, "", "unable to get active developer directory"
                ),
            ) as command:
                self.assertEqual(
                    _apple_python_shim_state("/usr/bin/python3", {"PATH": "/usr/bin"}),
                    "missing",
                )
                self.assertEqual(command.call_count, 1)
                self.assertEqual(command.call_args.args[0][0], "/usr/bin/xcode-select")

            with patch(
                "setup_cli.deployments.local.run_command",
                return_value=CommandResult(
                    "xcode-select", 0, "/Applications/Developer/CommandLineTools\n"
                ),
            ) as command:
                self.assertEqual(
                    _apple_python_shim_state("/usr/bin/python3", {"PATH": "/usr/bin"}),
                    "available",
                )
                command.assert_called_once()

            with patch(
                "setup_cli.deployments.local.run_command",
                return_value=CommandResult("xcode-select", 1, "", "unexpected error"),
            ) as command:
                self.assertEqual(
                    _apple_python_shim_state("/usr/bin/python3", {"PATH": "/usr/bin"}),
                    "unknown",
                )
                command.assert_called_once()

        with tempfile.TemporaryDirectory() as directory:

            def resolve(path, strict=False):
                if str(path) == "/usr/bin/python3":
                    return Path("/usr/bin/python3")
                return original_resolve(path, strict=strict)

            with (
                patch("setup_cli.deployments.local.sys.platform", "darwin"),
                patch(
                    "setup_cli.deployments.local._find_python",
                    return_value="/usr/bin/python3",
                ),
                patch(
                    "setup_cli.deployments.local._api_venv_python", return_value=None
                ),
                patch.object(Path, "resolve", resolve),
                patch.object(Path, "is_file", is_file),
                patch(
                    "setup_cli.deployments.local.run_command",
                    return_value=CommandResult(
                        "xcode-select",
                        2,
                        "",
                        "unable to get active developer directory",
                    ),
                ) as command,
            ):
                check = _python_tool_check(
                    Path(directory), "3.13", {"PATH": "/usr/bin"}
                )
            self.assertEqual(check.status, Status.FAIL)
            command.assert_called_once()
            self.assertEqual(command.call_args.args[0][0], "/usr/bin/xcode-select")

    def test_explicit_apple_python_shim_unavailable_is_not_executed(self):
        with (
            patch(
                "setup_cli.deployments.local._apple_python_shim_state",
                return_value="missing",
            ),
            patch("setup_cli.deployments.local.run_command") as command,
        ):
            check = _python_tool_check(
                Path("/tmp/synthetic-repo"),
                "3.13",
                environment={"PATH": "/usr/bin:/bin"},
                selected_python=Path("/usr/bin/python3"),
            )
        self.assertEqual(check.status, Status.FAIL)
        command.assert_not_called()

    def test_explicit_apple_python_shim_unknown_is_error_without_execution(self):
        with (
            patch(
                "setup_cli.deployments.local._apple_python_shim_state",
                return_value="unknown",
            ),
            patch("setup_cli.deployments.local.run_command") as command,
        ):
            check = _python_tool_check(
                Path("/tmp/synthetic-repo"),
                "3.13",
                environment={"PATH": "/usr/bin:/bin"},
                selected_python=Path("/usr/bin/python3"),
            )
        self.assertEqual(check.status, Status.ERROR)
        command.assert_not_called()

    def test_api_venv_symlink_to_apple_shim_is_checked_before_execution(self):
        from setup_cli.core.commands import CommandResult

        for shim_state, developer_result in (
            (
                "missing",
                CommandResult(
                    "xcode-select", 2, "", "unable to get active developer directory"
                ),
            ),
            ("unknown", CommandResult("xcode-select", 1, "", "probe failed")),
            (
                "available",
                CommandResult(
                    "xcode-select", 0, "/Applications/Developer/CommandLineTools"
                ),
            ),
        ):
            with (
                self.subTest(shim_state=shim_state),
                tempfile.TemporaryDirectory() as d,
            ):
                root = Path(d)
                venv_path = root / "apps/api/.venv"
                python = venv_path / "bin/python"
                python.parent.mkdir(parents=True)
                target = root / "managed-python/bin/python3"
                target.parent.mkdir(parents=True)
                target.write_text("controlled shim target\n", encoding="utf-8")
                target.chmod(0o700)
                python.symlink_to(target)
                (venv_path / "pyvenv.cfg").write_text(
                    f"home = {target.parent}\n", encoding="utf-8"
                )

                real_resolve = Path.resolve
                real_is_file = Path.is_file
                real_is_dir = Path.is_dir

                def resolve(
                    path, strict=False, *, expected=python, resolver=real_resolve
                ):
                    if path == expected:
                        return Path("/usr/bin/python3")
                    return resolver(path, strict=strict)

                def is_file(path, *, original=real_is_file):
                    if path == Path("/usr/bin/xcode-select"):
                        return True
                    return original(path)

                def is_dir(path, *, original=real_is_dir):
                    if path == Path("/Applications/Developer/CommandLineTools"):
                        return True
                    return original(path)

                expected = CheckResult("tool.python", "tool", Status.PASS, "available")
                with (
                    patch("setup_cli.deployments.local.sys.platform", "darwin"),
                    patch.object(Path, "resolve", resolve),
                    patch.object(Path, "is_file", is_file),
                    patch.object(Path, "is_dir", is_dir),
                    patch(
                        "setup_cli.deployments.local.run_command",
                        return_value=developer_result,
                    ) as command,
                    patch(
                        "setup_cli.deployments.local._tool", return_value=expected
                    ) as tool,
                    patch("setup_cli.deployments.local._find_python") as find_python,
                ):
                    check = _python_tool_check(
                        root,
                        "3.13",
                        {"PATH": str(root / "path-bin")},
                        api_venv_path=venv_path,
                    )

                if shim_state == "available":
                    self.assertEqual(check.status, Status.PASS)
                    tool.assert_called_once()
                    self.assertEqual(tool.call_args.args[1][0], str(python))
                else:
                    self.assertEqual(check.status, Status.ERROR)
                    tool.assert_not_called()
                self.assertEqual(command.call_count, 1)
                command.assert_called_once_with(
                    ["/usr/bin/xcode-select", "-p"],
                    timeout=3,
                    env={"PATH": str(root / "path-bin")},
                )
                find_python.assert_not_called()

    def test_normal_api_venv_does_not_require_developer_directory_probe(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            venv_path = root / "apps/api/.venv"
            python, _site = _api_venv_layout(root)
            python.parent.mkdir(parents=True, exist_ok=True)
            python.write_text("controlled API Python\n", encoding="utf-8")
            expected = CheckResult("tool.python", "tool", Status.PASS, "valid")
            with (
                patch("setup_cli.deployments.local.sys.platform", "darwin"),
                patch(
                    "setup_cli.deployments.local._tool", return_value=expected
                ) as tool,
                patch("setup_cli.deployments.local.run_command") as command,
            ):
                check = _python_tool_check(root, "3.13", api_venv_path=venv_path)
            self.assertEqual(check.status, Status.PASS)
            tool.assert_called_once()
            command.assert_not_called()

    def test_version_parse_and_compatibility(self):
        self.assertEqual(parse_version("v22.3.1"), (22, 3, 1))
        self.assertIsNone(parse_version("unknown"))
        self.assertTrue(at_least("22.1", "20"))
        self.assertFalse(at_least("18.9", "20"))
        self.assertFalse(at_least("20.0.0-rc.1", "20"))
        self.assertIsNone(at_least("unknown", "20"))

    def test_tool_versions_and_requirements_keep_consistent_formats(self):
        from setup_cli.core.commands import CommandResult

        with patch(
            "setup_cli.deployments.local.run_command",
            return_value=CommandResult("node", 0, "v22.2.0"),
        ):
            self.assertEqual(
                _tool("tool.node", ["node", "--version"], True, "20").required_version,
                ">=20",
            )

    def test_prerelease_versions_are_preserved_and_not_accepted_as_releases(self):
        cases = (
            ("node", "v20.0.0-rc.1", "20", False),
            ("node", "v20.0.0-nightly.1", "20", False),
            ("python", "Python 3.13.0rc1", "3.13", False),
            ("pnpm", "10.33.0-rc.1", "10.33.0", False),
            ("node", "v20.0.0", "20", True),
            ("python", "Python 3.13.0", "3.13", True),
            ("pnpm", "10.33.0", "10.33.0", True),
            ("node", "v19.9.9", "20", False),
            ("node", "v21.0.0", "20", True),
        )
        for tool, output, required, compatible in cases:
            with self.subTest(tool=tool, output=output):
                with patch(
                    "setup_cli.deployments.local.run_command",
                    return_value=CommandResult(tool, 0, output),
                ):
                    check = _tool(
                        "tool.pnpm" if tool == "pnpm" else f"tool.{tool}",
                        [tool, "--version"],
                        True,
                        required,
                        exact=tool == "pnpm",
                    )
                self.assertEqual(
                    check.detected_version,
                    output.removeprefix("Python ").removeprefix("v"),
                )
                self.assertEqual(
                    check.status, Status.PASS if compatible else Status.FAIL
                )
                prerelease = any(
                    marker in output.lower() for marker in ("-rc", "rc1", "nightly")
                )
                self.assertEqual(
                    is_prerelease(check.detected_version or ""), prerelease
                )
        with patch(
            "setup_cli.deployments.local.run_command",
            return_value=CommandResult("pnpm", None, error="not_found"),
        ):
            self.assertEqual(
                _tool(
                    "tool.pnpm", ["pnpm", "--version"], True, "10.33.0", True
                ).required_version,
                "==10.33.0",
            )


class PlatformTests(unittest.TestCase):
    @patch.object(darwin.platform, "system", return_value="Windows")
    @patch.object(darwin.platform, "machine", return_value="AMD64")
    def test_unsupported_platform_is_boolean_and_required_unverified(self, *_):
        info, check = darwin.identify()
        self.assertIs(info["supported"], False)
        self.assertTrue(check.required)
        self.assertEqual(DoctorReport(info, [check]).exit_code, 3)

    @patch.object(darwin.platform, "system", return_value="Darwin")
    @patch.object(darwin.platform, "machine", return_value="arm64")
    def test_darwin_adapter_reports_supported_apple_silicon(self, *_):
        for identify in (darwin.identify, DarwinPlatformAdapter().identify):
            with self.subTest(entry_point=identify.__qualname__):
                info, check = identify()
                self.assertIs(info["supported"], True)
                self.assertEqual(check.check_id, "platform.support")
                self.assertEqual(check.status, Status.PASS)

    def test_platform_selection_uses_explicit_unsupported_adapter(self):
        adapter = get_platform_adapter("FreeBSD")
        self.assertIsInstance(adapter, UnsupportedPlatformAdapter)
        with patch(
            "setup_cli.platforms.unsupported.platform.system",
            return_value="FreeBSD",
        ):
            info, check = adapter.identify()
        self.assertEqual(info["operating_system"], "FreeBSD")
        self.assertIs(info["supported"], False)
        self.assertEqual(check.status, Status.WARNING)
        self.assertEqual(DoctorReport(info, [check]).exit_code, 3)

    def test_platform_selection_uses_native_adapter(self):
        for platform, adapter in (
            ("Darwin", DarwinPlatformAdapter),
            ("Windows", WindowsPlatformAdapter),
            ("Linux", LinuxPlatformAdapter),
        ):
            with self.subTest(platform=platform):
                self.assertIsInstance(get_platform_adapter(platform), adapter)

    def test_linux_adapter_supports_debian_and_ubuntu_lts_x86_64(self):
        cases = (
            ("ubuntu", "22.04", "Ubuntu 22.04.5 LTS", "x86_64"),
            ("ubuntu", "24.04", "Ubuntu 24.04.5 LTS", "x86_64"),
            ("debian", "12", "Debian GNU/Linux 12 (bookworm)", "x86_64"),
            ("debian", "13", "Debian GNU/Linux 13 (trixie)", "AMD64"),
        )
        for distro_id, distro_version, pretty_name, machine in cases:
            with (
                self.subTest(
                    distro=distro_id, version=distro_version, machine=machine
                ),
                patch.object(linux.platform, "system", return_value="Linux"),
                patch.object(linux.platform, "release", return_value="6.8.0-44-generic"),
                patch.object(linux.platform, "machine", return_value=machine),
                patch.object(
                    linux.platform,
                    "architecture",
                    return_value=("64bit", "ELF"),
                ),
                patch.object(
                    linux,
                    "_read_os_release",
                    return_value={
                        "ID": distro_id,
                        "VERSION_ID": distro_version,
                        "PRETTY_NAME": pretty_name,
                    },
                ),
                patch.object(linux, "_is_wsl", return_value=False),
            ):
                info, check = LinuxPlatformAdapter().identify()
            self.assertIs(info["supported"], True)
            self.assertIs(info["wsl"], False)
            self.assertEqual(info["operating_system"], "Linux")
            self.assertEqual(info["os_release"], "6.8.0-44-generic")
            self.assertEqual(info["distribution"], distro_id)
            self.assertEqual(info["distribution_version"], distro_version)
            self.assertEqual(info["distribution_name"], pretty_name)
            self.assertEqual(info["architecture"], machine.lower())
            self.assertEqual(info["python_architecture"], "64bit")
            self.assertEqual(check.check_id, "platform.support")
            self.assertEqual(check.status, Status.PASS)
            self.assertEqual(check.message_key, "platform.supported.linux")
            self.assertEqual(DoctorReport(info, [check]).exit_code, 0)

    def test_linux_adapter_marks_unsupported_distros_versions_architectures_32bit_and_wsl_as_warning(
        self,
    ):
        cases = (
            ("Linux", "6.8.0-generic", "x86_64", "64bit", {"ID": "ubuntu", "VERSION_ID": "20.04", "PRETTY_NAME": "Ubuntu 20.04 LTS"}, False),
            ("Linux", "6.8.0-generic", "x86_64", "64bit", {"ID": "ubuntu", "VERSION_ID": "24.10", "PRETTY_NAME": "Ubuntu 24.10"}, False),
            ("Linux", "6.8.0-generic", "x86_64", "64bit", {"ID": "debian", "VERSION_ID": "11", "PRETTY_NAME": "Debian 11"}, False),
            ("Linux", "6.8.0-generic", "x86_64", "64bit", {"ID": "debian", "PRETTY_NAME": "Debian testing"}, False),
            ("Linux", "6.8.0-generic", "x86_64", "64bit", {"ID": "fedora", "VERSION_ID": "41", "PRETTY_NAME": "Fedora 41"}, False),
            ("Linux", "6.8.0-generic", "x86_64", "64bit", {"ID": "arch", "PRETTY_NAME": "Arch Linux"}, False),
            ("Linux", "6.8.0-generic", "x86_64", "64bit", {"ID": "alpine", "VERSION_ID": "3.21", "PRETTY_NAME": "Alpine Linux 3.21"}, False),
            ("Linux", "6.8.0-generic", "x86_64", "64bit", {"ID": "linuxmint", "ID_LIKE": "ubuntu", "VERSION_ID": "22"}, False),
            ("Linux", "6.8.0-generic", "x86_64", "64bit", {}, False),
            ("Linux", "6.8.0-generic", "aarch64", "64bit", {"ID": "ubuntu", "VERSION_ID": "24.04", "PRETTY_NAME": "Ubuntu 24.04 LTS"}, False),
            ("Linux", "6.8.0-generic", "i686", "32bit", {"ID": "debian", "VERSION_ID": "12", "PRETTY_NAME": "Debian 12"}, False),
            ("Linux", "6.8.0-generic", "x86_64", "32bit", {"ID": "ubuntu", "VERSION_ID": "24.04", "PRETTY_NAME": "Ubuntu 24.04 LTS"}, False),
            ("Linux", "6.6.87-microsoft-standard-WSL2", "x86_64", "64bit", {"ID": "ubuntu", "VERSION_ID": "24.04", "PRETTY_NAME": "Ubuntu 24.04 LTS"}, True),
            ("Darwin", "24.0.0", "arm64", "64bit", {}, False),
        )
        for system, release, machine, py_arch, os_release, wsl in cases:
            with (
                self.subTest(
                    system=system,
                    release=release,
                    machine=machine,
                    py_arch=py_arch,
                    distro=os_release.get("ID"),
                    version=os_release.get("VERSION_ID"),
                    wsl=wsl,
                ),
                patch.object(linux.platform, "system", return_value=system),
                patch.object(linux.platform, "release", return_value=release),
                patch.object(linux.platform, "machine", return_value=machine),
                patch.object(
                    linux.platform,
                    "architecture",
                    return_value=(py_arch, "ELF"),
                ),
                patch.object(linux, "_read_os_release", return_value=os_release),
                patch.object(linux, "_is_wsl", return_value=wsl),
            ):
                info, check = linux.identify()
            self.assertIs(info["supported"], False)
            self.assertIs(info["wsl"], wsl if system == "Linux" else False)
            self.assertTrue(check.required)
            self.assertEqual(check.status, Status.WARNING)
            self.assertEqual(check.message_key, "platform.unsupported.linux")
            self.assertEqual(DoctorReport(info, [check]).exit_code, 3)

    def test_linux_wsl_detection_checks_kernel_env_and_proc_version(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertTrue(linux._is_wsl("6.6.87-microsoft-standard-WSL2"))
            self.assertTrue(linux._is_wsl("4.4.0-19041-Microsoft"))
            with patch.object(
                Path, "read_text", return_value="Linux version 6.8.0-44-generic"
            ):
                self.assertFalse(linux._is_wsl("6.8.0-44-generic"))
            with patch.object(
                Path,
                "read_text",
                return_value="Linux version 5.15.153.1-microsoft-standard-WSL2",
            ):
                self.assertTrue(linux._is_wsl("5.15.153.1-custom"))
            with patch.object(Path, "read_text", side_effect=OSError("unavailable")):
                self.assertFalse(linux._is_wsl("6.8.0-44-generic"))
        with patch.dict(os.environ, {"WSL_DISTRO_NAME": "Ubuntu-24.04"}, clear=True):
            self.assertTrue(linux._is_wsl("6.8.0-44-generic"))

    def test_windows_adapter_supports_windows_10_and_11_x64(self):
        cases = (
            ("10", "10.0.19045", "AMD64"),
            ("11", "10.0.26200", "AMD64"),
            ("11", "10.0.22631", "x86_64"),
        )
        for release, version, machine in cases:
            with (
                self.subTest(release=release, machine=machine),
                patch.object(windows.platform, "system", return_value="Windows"),
                patch.object(windows.platform, "release", return_value=release),
                patch.object(windows.platform, "version", return_value=version),
                patch.object(windows.platform, "machine", return_value=machine),
                patch.object(
                    windows.platform,
                    "architecture",
                    return_value=("64bit", "WindowsPE"),
                ),
            ):
                info, check = WindowsPlatformAdapter().identify()
            self.assertIs(info["supported"], True)
            self.assertEqual(info["operating_system"], "Windows")
            self.assertEqual(info["os_release"], release)
            self.assertEqual(info["os_version"], version)
            self.assertEqual(info["architecture"], machine.lower())
            self.assertEqual(info["python_architecture"], "64bit")
            self.assertEqual(check.check_id, "platform.support")
            self.assertEqual(check.status, Status.PASS)
            self.assertEqual(check.message_key, "platform.supported.windows")
            self.assertEqual(DoctorReport(info, [check]).exit_code, 0)

    def test_windows_adapter_marks_unsupported_versions_architectures_and_32bit_as_warning(
        self,
    ):
        cases = (
            ("Windows", "8.1", "6.3.9600", "AMD64", "64bit"),
            ("Windows", "2022Server", "10.0.20348", "AMD64", "64bit"),
            ("Windows", "11", "10.0.26200", "ARM64", "64bit"),
            ("Windows", "10", "10.0.19045", "x86", "32bit"),
            ("Windows", "11", "10.0.26200", "AMD64", "32bit"),
            ("Linux", "6.6.87-microsoft-standard-WSL2", "#1", "x86_64", "64bit"),
        )
        for system, release, version, machine, py_arch in cases:
            with (
                self.subTest(
                    system=system, release=release, machine=machine, py_arch=py_arch
                ),
                patch.object(windows.platform, "system", return_value=system),
                patch.object(windows.platform, "release", return_value=release),
                patch.object(windows.platform, "version", return_value=version),
                patch.object(windows.platform, "machine", return_value=machine),
                patch.object(
                    windows.platform,
                    "architecture",
                    return_value=(py_arch, "WindowsPE"),
                ),
            ):
                info, check = windows.identify()
            self.assertIs(info["supported"], False)
            self.assertTrue(check.required)
            self.assertEqual(check.status, Status.WARNING)
            self.assertEqual(check.message_key, "platform.unsupported.windows")
            self.assertEqual(DoctorReport(info, [check]).exit_code, 3)


class PythonRuntimeTests(unittest.TestCase):
    def make_venv_python(self, root: Path, windows: bool = False) -> Path:
        venv = root / "apps/api/.venv"
        venv.mkdir(parents=True, exist_ok=True)
        base_executable = Path(getattr(sys, "_base_executable", sys.executable))
        (venv / "pyvenv.cfg").write_text(
            f"home = {base_executable.parent}\n", encoding="utf-8"
        )
        executable = venv / "Scripts/python.exe" if windows else venv / "bin/python"
        executable.parent.mkdir(parents=True, exist_ok=True)
        executable.touch()
        return executable

    def test_api_python_313_takes_precedence_over_path_python_39(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            api_python = self.make_venv_python(root)
            with (
                patch(
                    "setup_cli.deployments.local.run_command",
                    return_value=CommandResult(str(api_python), 0, "Python 3.13.4"),
                ) as run,
                patch(
                    "setup_cli.deployments.local._find_python",
                    return_value="python3",
                ) as find_python,
            ):
                check = _python_tool_check(root, "3.13")
        self.assertEqual(check.status, Status.PASS)
        self.assertEqual(check.detected_version, "3.13.4")
        self.assertEqual(run.call_args.args[0][0], str(api_python))
        find_python.assert_not_called()
        self.assertEqual(DoctorReport({}, [check]).exit_code, 0)

    def test_incompatible_api_python_is_not_masked_by_compatible_path_python(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            api_python = self.make_venv_python(root)
            with (
                patch(
                    "setup_cli.deployments.local.run_command",
                    return_value=CommandResult(str(api_python), 0, "Python 3.12.8"),
                ) as run,
                patch(
                    "setup_cli.deployments.local._find_python",
                    return_value="python3",
                ) as find_python,
            ):
                check = _python_tool_check(root, "3.13")
        self.assertEqual(check.status, Status.FAIL)
        self.assertEqual(check.detected_version, "3.12.8")
        self.assertEqual(check.required_version, ">=3.13")
        self.assertEqual(run.call_args.args[0][0], str(api_python))
        find_python.assert_not_called()
        self.assertEqual(DoctorReport({}, [check]).exit_code, 1)

    def test_api_python_passes_when_path_has_no_python(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            api_python = self.make_venv_python(root)
            with (
                patch(
                    "setup_cli.deployments.local.run_command",
                    return_value=CommandResult(str(api_python), 0, "Python 3.13.1"),
                ),
                patch(
                    "setup_cli.deployments.local._find_python",
                    side_effect=AssertionError("PATH fallback should not be used"),
                ),
            ):
                check = _python_tool_check(root, "3.13")
        self.assertEqual(check.status, Status.PASS)

    def test_path_python_is_used_when_api_venv_is_absent(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with (
                patch(
                    "setup_cli.deployments.local._find_python",
                    return_value="python3",
                ),
                patch(
                    "setup_cli.deployments.local.run_command",
                    return_value=CommandResult("python3", 0, "Python 3.13.2"),
                ) as run,
            ):
                check = _python_tool_check(root, "3.13")
        self.assertEqual(check.status, Status.PASS)
        self.assertEqual(run.call_args.args[0], ["python3", "--version"])

    def test_old_path_python_fails_when_api_venv_is_absent(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with (
                patch(
                    "setup_cli.deployments.local._find_python",
                    return_value="python3",
                ),
                patch(
                    "setup_cli.deployments.local.run_command",
                    return_value=CommandResult("python3", 0, "Python 3.9.18"),
                ),
            ):
                check = _python_tool_check(root, "3.13")
        self.assertEqual(check.status, Status.FAIL)
        self.assertEqual(check.detected_version, "3.9.18")
        self.assertEqual(DoctorReport({}, [check]).exit_code, 1)

    def test_api_venv_execution_error_does_not_fall_back_to_path(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            api_python = self.make_venv_python(root)
            with (
                patch(
                    "setup_cli.deployments.local.run_command",
                    return_value=CommandResult(
                        str(api_python), None, error="execution_failed"
                    ),
                ) as run,
                patch(
                    "setup_cli.deployments.local._find_python",
                    side_effect=AssertionError("broken venv must not fall back"),
                ),
            ):
                check = _python_tool_check(root, "3.13")
        self.assertEqual(check.status, Status.ERROR)
        self.assertEqual(DoctorReport({}, [check]).exit_code, 2)
        self.assertNotIn(str(api_python), check.message + check.recommendation)
        self.assertEqual(run.call_args.args[0][0], str(api_python))

    def test_all_python_interpreters_missing_is_a_failure(self):
        with (
            tempfile.TemporaryDirectory() as directory,
            patch(
                "setup_cli.deployments.local._find_python",
                return_value="python3",
            ),
            patch(
                "setup_cli.deployments.local.run_command",
                return_value=CommandResult("python3", None, error="not_found"),
            ),
        ):
            check = _python_tool_check(Path(directory), "3.13")
        self.assertEqual(check.status, Status.FAIL)
        self.assertEqual(DoctorReport({}, [check]).exit_code, 1)

    def test_windows_api_venv_python_path_is_recognized(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            api_python = self.make_venv_python(root, windows=True)
            self.assertEqual(_api_venv_python(root), api_python)
            with patch(
                "setup_cli.deployments.local.run_command",
                return_value=CommandResult(str(api_python), 0, "Python 3.13.3"),
            ) as run:
                check = _python_tool_check(root, "3.13")
        self.assertEqual(check.status, Status.PASS)
        self.assertEqual(run.call_args.args[0][0], str(api_python))

    def test_windows_find_python_prefers_native_python_and_skips_store_alias(self):
        store_python = r"C:\Users\alice\AppData\Local\Microsoft\WindowsApps\python.exe"
        native_python = r"C:\Program Files\Python313\python.exe"
        py_launcher = r"C:\Windows\py.exe"

        def which_with_store_and_py(name, path=None):
            if name == "python" and path is None:
                return store_python
            if name == "py":
                return py_launcher
            return None

        with (
            patch(
                "setup_cli.deployments.local.shutil.which",
                side_effect=which_with_store_and_py,
            ),
            patch.dict(
                os.environ,
                {"PATH": r"C:\Users\alice\AppData\Local\Microsoft\WindowsApps"},
                clear=False,
            ),
        ):
            self.assertEqual(_find_python(is_windows=True), py_launcher)

        def which_with_store_before_native(name, path=None):
            if name == "python" and path is None:
                return store_python
            if name == "python" and path is not None:
                return native_python
            return None

        with (
            patch(
                "setup_cli.deployments.local.shutil.which",
                side_effect=which_with_store_before_native,
            ),
            patch.dict(
                os.environ,
                {
                    "PATH": os.pathsep.join(
                        [
                            r"C:\Users\alice\AppData\Local\Microsoft\WindowsApps",
                            r"C:\Program Files\Python313",
                        ]
                    )
                },
                clear=False,
            ),
        ):
            self.assertEqual(_find_python(is_windows=True), native_python)

    def test_windows_store_alias_stub_reports_missing_while_working_store_python_passes(
        self,
    ):
        store_python = r"C:\Users\alice\AppData\Local\Microsoft\WindowsApps\python.exe"
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with (
                patch(
                    "setup_cli.deployments.local._find_python",
                    return_value=store_python,
                ),
                patch(
                    "setup_cli.deployments.local.run_command",
                    return_value=CommandResult(store_python, None, error="execution_failed"),
                ),
            ):
                missing_check = _python_tool_check(root, "3.13")
            with (
                patch(
                    "setup_cli.deployments.local._find_python",
                    return_value=store_python,
                ),
                patch(
                    "setup_cli.deployments.local.run_command",
                    return_value=CommandResult(store_python, 0, "Python 3.13.5"),
                ),
            ):
                working_check = _python_tool_check(root, "3.13")
        self.assertEqual(missing_check.status, Status.FAIL)
        self.assertEqual(missing_check.message_key, "tool.missing")
        self.assertEqual(DoctorReport({}, [missing_check]).exit_code, 1)
        self.assertEqual(working_check.status, Status.PASS)
        self.assertEqual(working_check.detected_version, "3.13.5")

    def test_broken_api_venv_without_interpreter_reports_error_without_path_fallback(
        self,
    ):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "apps/api/.venv").mkdir(parents=True)
            with patch(
                "setup_cli.deployments.local._find_python",
                side_effect=AssertionError("broken venv must not fall back to PATH"),
            ):
                check = _python_tool_check(root, "3.13")
        self.assertEqual(check.status, Status.ERROR)
        self.assertEqual(DoctorReport({}, [check]).exit_code, 2)

    def test_unix_api_venv_python3_is_recognized_when_python_is_absent(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            _api_venv_layout(root)
            api_python3 = root / "apps/api/.venv/bin/python3"
            api_python3.parent.mkdir(parents=True, exist_ok=True)
            api_python3.touch()
            self.assertEqual(_api_venv_python(root), api_python3)
            with patch(
                "setup_cli.deployments.local.run_command",
                return_value=CommandResult(str(api_python3), 0, "Python 3.13.4"),
            ) as run:
                check = _python_tool_check(root, "3.13")
        self.assertEqual(check.status, Status.PASS)
        self.assertEqual(run.call_args.args[0][0], str(api_python3))

    @unittest.skipUnless(os.name == "posix", "tests broken POSIX venv symlink")
    def test_broken_unix_api_venv_symlink_reports_error_without_path_fallback(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            venv_bin = root / "apps/api/.venv/bin"
            venv_bin.mkdir(parents=True)
            (venv_bin / "python").symlink_to(root / "missing-python-target")
            self.assertIsNone(_api_venv_python(root))
            with patch(
                "setup_cli.deployments.local._find_python",
                side_effect=AssertionError("broken symlink must not fall back to PATH"),
            ):
                check = _python_tool_check(root, "3.13")
        self.assertEqual(check.status, Status.ERROR)
        self.assertEqual(DoctorReport({}, [check]).exit_code, 2)


class CommandTests(unittest.TestCase):
    def test_run_command_uses_requested_cwd_without_changing_process_cwd(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory)
            before = Path.cwd()
            with patch(
                "setup_cli.core.commands.shutil.which", return_value=sys.executable
            ):
                result = run_command(
                    [sys.executable, "-c", "import os; print(os.getcwd())"], cwd=target
                )
            self.assertEqual(Path(result.stdout.strip()).resolve(), target.resolve())
            self.assertEqual(Path.cwd(), before)

    def test_relative_path_executable_is_anchored_by_shared_runner(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "target"
            target.mkdir()
            before = Path.cwd()
            original_path = os.environ.get("PATH")
            with (
                patch(
                    "setup_cli.core.commands.shutil.which",
                    return_value="./corepack-shim",
                ),
                patch("setup_cli.core.commands.subprocess.Popen") as popen,
                patch(
                    "setup_cli.core.commands.Path.resolve",
                    side_effect=AssertionError(
                        "the executable shim must not be dereferenced"
                    ),
                ) as resolve,
            ):
                process = popen.return_value
                process.stdout = io.BytesIO(b"")
                process.stderr = io.BytesIO(b"")
                process.wait.return_value = 0
                process.returncode = 0
                result = run_command(["doctor-probe", "--version"], cwd=target)

            invoked_executable = popen.call_args.args[0][0]
            self.assertEqual(invoked_executable, os.path.abspath("./corepack-shim"))
            self.assertTrue(invoked_executable.endswith("corepack-shim"))
            self.assertEqual(popen.call_args.kwargs["cwd"], target)
            self.assertEqual(Path.cwd(), before)
            self.assertEqual(os.environ.get("PATH"), original_path)
            resolve.assert_not_called()
            self.assertEqual(result.returncode, 0)

    @unittest.skipUnless(os.name == "posix", "uses a POSIX shell script and symlink")
    def test_relative_path_executable_is_anchored_before_child_cwd_changes(self):
        with tempfile.TemporaryDirectory() as directory:
            origin = Path(directory) / "origin"
            target = Path(directory) / "target"
            origin.mkdir()
            target.mkdir()
            real_executable = origin / "doctor-probe-real"
            real_executable.write_text(
                "#!/bin/sh\nprintf '%s' \"$0\"\n", encoding="utf-8"
            )
            real_executable.chmod(0o755)
            try:
                (origin / "doctor-probe").symlink_to(real_executable.name)
            except OSError as error:
                self.skipTest(f"symlink creation is unavailable: {error}")
            target_executable = target / "doctor-probe"
            target_executable.write_text(
                "#!/bin/sh\nprintf 'target'\n", encoding="utf-8"
            )
            target_executable.chmod(0o755)

            code = (
                "from pathlib import Path; "
                "from setup_cli.core.commands import run_command; "
                "import sys; "
                "result=run_command(['doctor-probe'], cwd=Path(sys.argv[1])); "
                "print(result.stdout.strip())"
            )
            child_env = dict(os.environ, PATH=".")
            result = subprocess.run(
                [sys.executable, "-B", "-c", code, str(target)],
                cwd=origin,
                env=child_env,
                capture_output=True,
                text=True,
                timeout=5,
                check=True,
            )
        invoked_path = Path(result.stdout.strip())
        self.assertEqual(invoked_path.parent.resolve(), origin.resolve())
        self.assertEqual(invoked_path.name, "doctor-probe")

    def test_missing_command(self):
        with patch("setup_cli.core.commands.shutil.which", return_value=None):
            self.assertEqual(run_command(["missing"]).error, "not_found")

    def test_command_executes_without_shell_and_captures_output(self):
        result = run_command([sys.executable, "-c", "print('safe')"])
        self.assertEqual(result.returncode, 0)
        self.assertEqual(result.stdout.strip(), "safe")

    def test_command_nonzero_exit_is_preserved(self):
        result = run_command([sys.executable, "-c", "raise SystemExit(7)"])
        self.assertEqual(result.returncode, 7)

    def test_timeout_is_reported(self):
        result = run_command(
            [sys.executable, "-c", "import time; time.sleep(2)"], timeout=0.05
        )
        self.assertTrue(result.timed_out)

    def test_child_environment_filters_secrets_and_disables_corepack_network(self):
        with patch.dict(
            os.environ,
            {
                "PATH": "/bin",
                "USERPROFILE": r"C:\Users\alice",
                "APPDATA": r"C:\Users\alice\AppData\Roaming",
                "LOCALAPPDATA": r"C:\Users\alice\AppData\Local",
                "COMSPEC": r"C:\Windows\System32\cmd.exe",
                "PATHEXT": ".COM;.EXE;.BAT;.CMD",
                "OPENAI_API_KEY": "secret",
                "JWT_SECRET": "jwt-secret",
                "PYTHONPATH": "/evil",
            },
            clear=True,
        ):
            env = _child_environment()
        self.assertNotIn("OPENAI_API_KEY", env)
        self.assertNotIn("JWT_SECRET", env)
        self.assertNotIn("PYTHONPATH", env)
        self.assertEqual(env["USERPROFILE"], r"C:\Users\alice")
        self.assertEqual(env["APPDATA"], r"C:\Users\alice\AppData\Roaming")
        self.assertEqual(env["LOCALAPPDATA"], r"C:\Users\alice\AppData\Local")
        self.assertEqual(env["COMSPEC"], r"C:\Windows\System32\cmd.exe")
        self.assertEqual(env["COREPACK_ENABLE_NETWORK"], "0")
        self.assertEqual(env["COREPACK_ENABLE_DOWNLOAD_PROMPT"], "0")

    def test_child_environment_preserves_linux_xdg_and_locale_vars_while_filtering_secrets(
        self,
    ):
        with patch.dict(
            os.environ,
            {
                "PATH": "/usr/local/bin:/usr/bin:/bin",
                "HOME": "/home/alice",
                "XDG_CONFIG_HOME": "/home/alice/.config",
                "XDG_CACHE_HOME": "/home/alice/.cache",
                "XDG_DATA_HOME": "/home/alice/.local/share",
                "XDG_STATE_HOME": "/home/alice/.local/state",
                "XDG_RUNTIME_DIR": "/run/user/1000",
                "LANG": "en_US.UTF-8",
                "LC_ALL": "en_US.UTF-8",
                "LC_CTYPE": "en_US.UTF-8",
                "LD_PRELOAD": "/tmp/evil.so",
                "LD_LIBRARY_PATH": "/tmp/evil",
                "HTTP_PROXY": "http://proxy.local:8080",
                "HTTPS_PROXY": "http://proxy.local:8080",
                "ANTHROPIC_API_KEY": "secret-key",
            },
            clear=True,
        ):
            env = _child_environment()
        for allowed_key in (
            "XDG_CONFIG_HOME",
            "XDG_CACHE_HOME",
            "XDG_DATA_HOME",
            "XDG_STATE_HOME",
            "XDG_RUNTIME_DIR",
            "LANG",
            "LC_ALL",
            "LC_CTYPE",
        ):
            self.assertIn(allowed_key, env)
        for forbidden_key in (
            "LD_PRELOAD",
            "LD_LIBRARY_PATH",
            "HTTP_PROXY",
            "HTTPS_PROXY",
            "ANTHROPIC_API_KEY",
        ):
            self.assertNotIn(forbidden_key, env)

    @unittest.skipUnless(sys.platform == "win32", "tests Windows .cmd wrapper and PATHEXT")
    def test_windows_relative_path_cmd_executable_is_anchored_before_child_cwd_changes(
        self,
    ):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory) / "doctor spaces"
            origin = base / "origin bin"
            target = base / "target 專案"
            origin.mkdir(parents=True)
            target.mkdir(parents=True)
            (origin / "doctor-probe.cmd").write_text(
                f'@echo off\r\n"{sys.executable}" -B -c '
                '"import json, os; print(json.dumps([\'origin\', os.getcwd()]))"\r\n',
                encoding="utf-8",
            )
            (target / "doctor-probe.cmd").write_text(
                "@echo off\r\necho target\r\n", encoding="utf-8"
            )
            code = (
                "from pathlib import Path; "
                "from setup_cli.core.commands import run_command; "
                "import sys; "
                "result=run_command(['doctor-probe'], cwd=Path(sys.argv[1])); "
                "assert result.returncode == 0, result; "
                "print(result.stdout.strip())"
            )
            system32 = str(Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32")
            child_env = dict(
                os.environ,
                PATH=f".{os.pathsep}{system32}",
                PYTHONIOENCODING="utf-8",
            )
            result = subprocess.run(
                [sys.executable, "-B", "-c", code, str(target)],
                cwd=origin,
                env=child_env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=10,
                check=True,
            )
        label, child_cwd = json.loads(result.stdout.strip())
        self.assertEqual(label, "origin")
        self.assertEqual(Path(child_cwd).resolve(), target.resolve())

    @unittest.skipUnless(sys.platform == "win32", "tests Windows PATHEXT .cmd resolution")
    def test_windows_pathext_resolves_cmd_wrapper_over_extensionless_shim(self):
        with tempfile.TemporaryDirectory() as directory:
            shim_dir = Path(directory) / "npm shims"
            shim_dir.mkdir()
            (shim_dir / "toolshim").write_text("#!/bin/sh\necho unix\n", encoding="utf-8")
            (shim_dir / "toolshim.cmd").write_text(
                "@echo off\r\necho 10.33.0\r\n", encoding="utf-8"
            )
            with patch.dict(
                os.environ,
                {"PATH": f"{shim_dir}{os.pathsep}{os.environ.get('PATH', '')}"},
            ):
                result = run_command(["toolshim", "--version"], timeout=5)
        self.assertEqual(result.returncode, 0)
        self.assertEqual(result.stdout.strip(), "10.33.0")

    def test_output_capture_is_bounded(self):
        result = run_command([sys.executable, "-c", "print('x'*10000)"])
        self.assertLessEqual(len(result.stdout.encode()), 1000)

    def test_reader_failure_marks_partial_version_output_as_execution_error(self):
        class FailingStream:
            def __init__(self, first_chunk: bytes, failure: type[Exception]) -> None:
                self.first_chunk = first_chunk
                self.failure = failure
                self.read_count = 0
                self.closed = False

            def read(self, _size: int) -> bytes:
                self.read_count += 1
                if self.read_count == 1:
                    return self.first_chunk
                raise self.failure("synthetic reader failure")

            def close(self) -> None:
                self.closed = True

        from setup_cli.providers.ollama import check_installation_in_context

        for failure in (OSError, ValueError):
            with self.subTest(failure=failure.__name__):
                process = MagicMock()
                process.stdout = FailingStream(b"client version is 0.40.21\n", failure)
                process.stderr = io.BytesIO(b"")
                process.wait.return_value = 0
                process.returncode = 0
                with (
                    patch(
                        "setup_cli.core.commands.shutil.which",
                        return_value="/bin/ollama",
                    ),
                    patch(
                        "setup_cli.core.commands.subprocess.Popen",
                        return_value=process,
                    ),
                ):
                    result = run_command(["ollama", "--version"], env={"PATH": "/bin"})

                self.assertEqual(result.stdout, "client version is 0.40.21\n")
                self.assertEqual(result.returncode, 0)
                self.assertEqual(result.error, "reader_error")
                with patch(
                    "setup_cli.providers.ollama.run_command", return_value=result
                ):
                    check = check_installation_in_context(
                        True, {"PATH": "/bin"}, Path("/bin/ollama")
                    )
                self.assertEqual(check.status, Status.ERROR)
                self.assertIsNone(check.detected_version)

    def test_tool_absence_and_version_mismatch(self):
        from setup_cli.core.commands import CommandResult

        with patch(
            "setup_cli.deployments.local.run_command",
            return_value=CommandResult("brew", None, error="not_found"),
        ):
            self.assertEqual(
                _tool("tool.homebrew", ["brew", "--version"], False).status,
                Status.WARNING,
            )
        with patch(
            "setup_cli.deployments.local.run_command",
            return_value=CommandResult("node", 0, "v18.0.0"),
        ):
            check = _tool("tool.node", ["node", "--version"], True, "20")
            self.assertEqual(check.status, Status.FAIL)
            self.assertEqual(check.required_version, ">=20")
        with patch(
            "setup_cli.deployments.local.run_command",
            return_value=CommandResult("pnpm", 0, "10.32.0"),
        ):
            check = _tool("tool.pnpm", ["pnpm", "--version"], True, "10.33.0", True)
            self.assertEqual(check.status, Status.FAIL)
            self.assertEqual(check.required_version, "==10.33.0")
        with patch(
            "setup_cli.deployments.local.run_command",
            return_value=CommandResult("node", 0, ""),
        ):
            self.assertEqual(
                _tool("tool.node", ["node", "--version"], True, "20").status,
                Status.WARNING,
            )


class ConfigurationTests(unittest.TestCase):
    @staticmethod
    def add_api_settings(path: Path) -> None:
        settings = path.parent / "src/config.py"
        settings.parent.mkdir(parents=True, exist_ok=True)
        settings.write_text(
            "class Settings:\n"
            "    jwt_secret: str = 'test-default'\n"
            "    default_chat_provider: str = 'anthropic'\n"
            "    default_chat_model: str = 'chat-default'\n"
            "    default_embedding_provider: str = 'openai'\n"
            "    default_embedding_model: str = 'embedding-default'\n"
            "    ollama_base_url: str = 'http://localhost:11434'\n",
            encoding="utf-8",
        )

    def test_dotenv_export_quotes_interpolation_comments_and_control_characters(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / ".env"
            self.add_api_settings(path)
            path.write_text(
                (
                    'export EMPTY\nexport BASE="hello world"\nVALUE="${BASE}!"\n'
                    "BRACED=${BASE}\n"
                    "FALLBACK=${UNSET:-fallback}\nEMPTY_VALUE=\n"
                    "EMPTY_FALLBACK=${EMPTY_VALUE:-fallback}\n"
                    "UNQUOTED=$BASE # comment\nCTRL=ok\x1b[31m\n"
                ),
                encoding="utf-8",
            )
            values = read_env(path, {})
        self.assertEqual(values["VALUE"], "hello world!")
        self.assertEqual(values["BRACED"], "hello world")
        self.assertNotIn("EMPTY", values)
        self.assertEqual(values["FALLBACK"], "fallback")
        self.assertEqual(values["EMPTY_FALLBACK"], "")
        self.assertEqual(values["UNQUOTED"], "$BASE")
        self.assertNotIn("\x1b", values["CTRL"])

    def test_hash_values_match_api_validator_default_semantics(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / ".env"
            self.add_api_settings(path)
            path.write_text(
                "DEFAULT_CHAT_MODEL= # inline note\n"
                "DEFAULT_EMBEDDING_MODEL=#literal\n"
                'DEFAULT_CHAT_PROVIDER=" # quoted"\n'
                "CUSTOM_EMPTY=\nCUSTOM_HASH=#literal\nTRAILING=value # note\n"
                "OLLAMA_BASE_URL=http://localhost:11434 # trailing note\n",
                encoding="utf-8",
            )
            env_status, checks, values = _config_check(path, {})
        self.assertEqual(env_status.status, Status.PASS)
        required = next(
            check for check in checks if check.check_id == "config.required"
        )
        self.assertEqual(required.status, Status.PASS)
        self.assertEqual(values["DEFAULT_CHAT_MODEL"], "chat-default")
        self.assertEqual(values["DEFAULT_EMBEDDING_MODEL"], "embedding-default")
        self.assertEqual(values["DEFAULT_CHAT_PROVIDER"], "anthropic")
        self.assertEqual(values["CUSTOM_EMPTY"], "")
        self.assertEqual(values["CUSTOM_HASH"], "#literal")
        self.assertEqual(values["TRAILING"], "value")
        self.assertEqual(values["OLLAMA_BASE_URL"], "http://localhost:11434")

    def test_process_environment_hash_value_overrides_dotenv_then_uses_api_default(
        self,
    ):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / ".env"
            self.add_api_settings(path)
            path.write_text("DEFAULT_CHAT_MODEL=file-model\n", encoding="utf-8")
            _, checks, values = _config_check(
                path, {"DEFAULT_CHAT_MODEL": "# env note"}
            )
        required = next(
            check for check in checks if check.check_id == "config.required"
        )
        self.assertEqual(required.status, Status.PASS)
        self.assertEqual(values["DEFAULT_CHAT_MODEL"], "chat-default")

    def test_environment_overrides_dotenv_case_insensitively(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / ".env"
            self.add_api_settings(path)
            path.write_text("DEFAULT_CHAT_PROVIDER=ollama\n", encoding="utf-8")
            values = read_env(path, {"default_chat_provider": "openai"})
        self.assertEqual(values["DEFAULT_CHAT_PROVIDER"], "openai")

    def test_env_missing_is_warning_and_api_defaults_apply(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / ".env"
            self.add_api_settings(path)
            status, checks, values = _config_check(path, {})
            self.assertFalse(path.exists())
        self.assertEqual(status.status, Status.WARNING)
        self.assertEqual(checks[0].status, Status.PASS)
        self.assertEqual(values["DEFAULT_CHAT_PROVIDER"], "anthropic")
        self.assertEqual(checks[0].configuration_sources, ("api_defaults",))
        public = checks[0].as_dict()
        self.assertNotIn("configuration_sources", public)

    def test_configuration_source_provenance_tracks_mixed_explicit_inputs(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / ".env"
            self.add_api_settings(path)
            path.write_text("DEFAULT_CHAT_MODEL=custom-chat\n", encoding="utf-8")
            _, checks, _ = _config_check(
                path,
                {"DEFAULT_EMBEDDING_MODEL": "custom-embedding"},
            )
        required = next(
            check for check in checks if check.check_id == "config.required"
        )
        self.assertEqual(
            required.configuration_sources,
            ("dotenv", "process_environment"),
        )

    def test_required_empty_fields_and_provider_scope(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / ".env"
            self.add_api_settings(path)
            path.write_text(
                "DEFAULT_CHAT_MODEL=\nDEFAULT_EMBEDDING_MODEL=\nDEFAULT_CHAT_PROVIDER=ollama\nDEFAULT_EMBEDDING_PROVIDER=ollama\n",
                encoding="utf-8",
            )
            _, checks, _ = _config_check(path, {})
        self.assertEqual(checks[0].status, Status.FAIL)
        self.assertEqual(checks[1].status, Status.PASS)

    def test_empty_model_interpolation_fails_even_when_fallback_model_exists(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / ".env"
            self.add_api_settings(path)
            path.write_text(
                "FALLBACK_MODEL=\n"
                "DEFAULT_CHAT_PROVIDER=ollama\n"
                "DEFAULT_EMBEDDING_PROVIDER=ollama\n"
                "DEFAULT_CHAT_MODEL=${FALLBACK_MODEL:-llama3}\n"
                "DEFAULT_EMBEDDING_MODEL=nomic-embed-text\n",
                encoding="utf-8",
            )
            env_check, config_checks, values = _config_check(path, {})

        self.assertEqual(values["DEFAULT_CHAT_MODEL"], "")
        self.assertEqual(config_checks[0].status, Status.FAIL)
        self.assertEqual(config_checks[1].status, Status.PASS)
        fallback_model = check_model(
            "llama3", ["llama3:latest"], "ollama.chat_model", "provider"
        )
        self.assertEqual(fallback_model.status, Status.PASS)
        skipped_configured_model = CheckResult(
            "ollama.chat_model",
            "provider",
            Status.SKIPPED,
            "No configured chat model to check.",
        )
        report = DoctorReport(
            {"supported": True}, [env_check, *config_checks, skipped_configured_model]
        )
        self.assertEqual(report.exit_code, 1)

    def test_secrets_never_appear_in_check_results(self):
        secret = "SYNTHETIC_SECRET_001"
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / ".env"
            path.write_text(f"JWT_SECRET={secret}\n", encoding="utf-8")
            original = path.read_bytes()
            env_check, checks, _ = _config_check(path, {})
            rendered = render_json(DoctorReport({}, [env_check, *checks]))
            self.assertNotIn(secret, rendered)
            self.assertEqual(path.read_bytes(), original)

    def test_dotenv_supports_windows_crlf_and_utf8_bom(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / ".env"
            self.add_api_settings(path)
            path.write_bytes(
                b"\xef\xbb\xbfDEFAULT_CHAT_PROVIDER=ollama\r\n"
                b"DEFAULT_EMBEDDING_PROVIDER=ollama\r\n"
                b"DEFAULT_CHAT_MODEL=llama3\r\n"
                b"DEFAULT_EMBEDDING_MODEL=nomic-embed-text\r\n"
            )
            env_status, checks, values = _config_check(path, {})
        self.assertEqual(env_status.status, Status.PASS)
        self.assertEqual(values["DEFAULT_CHAT_PROVIDER"], "ollama")
        self.assertEqual(values["DEFAULT_EMBEDDING_PROVIDER"], "ollama")
        self.assertEqual(values["DEFAULT_CHAT_MODEL"], "llama3")
        self.assertEqual(values["DEFAULT_EMBEDDING_MODEL"], "nomic-embed-text")
        provider_check = next(check for check in checks if check.check_id == "config.provider")
        self.assertEqual(provider_check.status, Status.PASS)

    def test_unreadable_env_is_error(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / ".env"
            path.touch()
            with patch.object(Path, "read_text", side_effect=PermissionError):
                check, config, values = _config_check(path)
        self.assertEqual(check.status, Status.ERROR)
        self.assertFalse(config)
        self.assertFalse(values)


class HttpTests(unittest.TestCase):
    def test_only_http_loopback_urls_are_accepted(self):
        self.assertEqual(
            validate_loopback_http_url("http://localhost:11434/"),
            ("http://127.0.0.1:11434", None),
        )
        self.assertEqual(
            validate_loopback_http_url("https://[::1]:11434/"),
            ("https://[::1]:11434", None),
        )
        for url in (
            "file:///etc/passwd",
            "ftp://127.0.0.1",
            "http://example.com",
            "http://user:pass@localhost",
            "http://localhost/path\nX: y",
        ):
            with self.subTest(url=url):
                self.assertIsNotNone(validate_loopback_http_url(url)[1])

    def test_proxy_is_disabled_and_redirect_handler_rejects_redirects(self):
        with patch("setup_cli.core.http.urllib.request.build_opener") as build:
            opener = MagicMock()
            build.return_value = opener
            request = MagicMock()
            open_without_redirect(request, 1.0)
            handlers = build.call_args.args
            self.assertEqual(handlers[0].proxies, {})
            self.assertIs(handlers[1], NoRedirectHandler)
        handler = NoRedirectHandler()
        self.assertIsNone(
            handler.redirect_request(None, None, 302, "Found", {}, "http://127.0.0.1/")
        )

    @patch("setup_cli.providers.ollama.open_without_redirect")
    def test_ollama_models_response_and_unreachable_service(self, open_request):
        response = MagicMock()
        response.__enter__.return_value.read.return_value = (
            b'{"models":[{"name":"llama3:latest"}]}'
        )
        open_request.return_value = response
        self.assertEqual(
            fetch_models("http://localhost:11434"), (["llama3:latest"], None)
        )
        self.assertEqual(
            open_request.call_args.args[0].full_url,
            "http://127.0.0.1:11434/api/tags",
        )
        self.assertEqual(open_request.call_args.kwargs["timeout"], 3.0)
        self.assertEqual(check_service("http://localhost:11434")[0].status, Status.PASS)
        open_request.side_effect = TimeoutError()
        self.assertEqual(fetch_models("http://localhost:11434"), (None, "unreachable"))

    def test_stopped_optional_api_and_dashboard_are_warnings(self):
        with patch(
            "setup_cli.deployments.local.open_without_redirect",
            side_effect=OSError("offline"),
        ):
            api = _service("service.api", "http://127.0.0.1:8000/health", False)
            dashboard = _service("service.frontend", "http://127.0.0.1:3000/", False)
        self.assertEqual(api.status, Status.WARNING)
        self.assertEqual(dashboard.status, Status.WARNING)
        self.assertEqual(DoctorReport({}, [api, dashboard]).exit_code, 0)


class OllamaModelTests(unittest.TestCase):
    def test_model_tag_and_namespace_matching(self):
        self.assertEqual(canonical_model_name("llama3"), "llama3:latest")
        self.assertEqual(
            canonical_model_name("registry.example/team/model"),
            "registry.example/team/model:latest",
        )
        self.assertEqual(
            check_model(
                "llama3", ["llama3:latest"], "ollama.chat_model", "provider"
            ).status,
            Status.PASS,
        )
        self.assertEqual(
            check_model(
                "llama3", ["llama3:8b"], "ollama.chat_model", "provider"
            ).status,
            Status.FAIL,
        )
        self.assertEqual(
            check_model(
                "llama3:8b", ["llama3:latest"], "ollama.chat_model", "provider"
            ).status,
            Status.FAIL,
        )
        self.assertEqual(
            check_model(
                "team/model:Q4", ["team/model:Q4"], "ollama.chat_model", "provider"
            ).status,
            Status.PASS,
        )

    def test_ollama_installation_parses_version_from_stderr_when_daemon_stopped(self):
        with patch(
            "setup_cli.providers.ollama.run_command",
            return_value=CommandResult(
                "ollama",
                0,
                stdout="Warning: could not connect to a running Ollama instance\n",
                stderr="Warning: client version is 0.6.5\n",
            ),
        ):
            check = check_installation(required=True)
        self.assertEqual(check.status, Status.PASS)
        self.assertEqual(check.detected_version, "0.6.5")


class DependencyTests(unittest.TestCase):
    def test_local_deployment_accepts_provider_injection(self):
        provider = object()
        self.assertIs(LocalDeployment(provider).provider, provider)

    def test_local_deployment_uses_injected_platform_adapter(self):
        platform_check = CheckResult(
            "platform.support", "platform", Status.PASS, "Injected platform"
        )
        platform_adapter = MagicMock()
        platform_adapter.identify.return_value = (
            {"operating_system": "SyntheticOS", "supported": True},
            platform_check,
        )
        provider = MagicMock()
        ordinary_check = CheckResult("ok", "test", Status.PASS, "ok")
        config_status = CheckResult(
            "config.env", "configuration", Status.WARNING, "missing", required=False
        )
        config_checks = [
            CheckResult("config.required", "configuration", Status.PASS, "ok"),
            CheckResult("config.provider", "configuration", Status.WARNING, "outside"),
        ]

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "package.json").write_text(
                '{"packageManager":"pnpm@10.33.0","engines":{"node":">=20"}}',
                encoding="utf-8",
            )
            (root / "apps/api").mkdir(parents=True)
            (root / "apps/api/pyproject.toml").write_text(
                '[project]\nrequires-python = ">=3.13"\n', encoding="utf-8"
            )
            with (
                patch("setup_cli.deployments.local._tool", return_value=ordinary_check),
                patch(
                    "setup_cli.deployments.local._frontend_dependencies",
                    return_value=ordinary_check,
                ),
                patch(
                    "setup_cli.deployments.local._api_dependencies",
                    return_value=ordinary_check,
                ),
                patch(
                    "setup_cli.deployments.local._config_check",
                    return_value=(config_status, config_checks, {}),
                ),
                patch(
                    "setup_cli.deployments.local._service",
                    return_value=ordinary_check,
                ),
                patch(
                    "setup_cli.platforms.darwin.identify",
                    side_effect=AssertionError("Darwin implementation was called"),
                ),
            ):
                info, checks = LocalDeployment(provider, platform_adapter).diagnose(
                    root
                )

        platform_adapter.identify.assert_called_once_with()
        self.assertEqual(info["operating_system"], "SyntheticOS")
        self.assertIn(platform_check, checks)

    def test_local_deployment_selects_default_platform_adapter(self):
        with patch(
            "setup_cli.deployments.local.get_platform_adapter",
            return_value=object(),
        ) as select_adapter:
            deployment = LocalDeployment()
        select_adapter.assert_called_once_with()
        self.assertIs(deployment.platform_adapter, select_adapter.return_value)

    def test_frontend_dependency_probe_states(self):
        from setup_cli.core.commands import CommandResult

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with patch(
                "setup_cli.deployments.local.run_command",
                return_value=CommandResult("node", 0),
            ):
                self.assertEqual(_frontend_dependencies(root).status, Status.PASS)
            with patch(
                "setup_cli.deployments.local.run_command",
                return_value=CommandResult("node", 1),
            ):
                self.assertEqual(_frontend_dependencies(root).status, Status.FAIL)
            with patch(
                "setup_cli.deployments.local.run_command",
                return_value=CommandResult(
                    "node", None, error="timeout", timed_out=True
                ),
            ):
                self.assertEqual(_frontend_dependencies(root).status, Status.ERROR)

    def test_api_dependency_probe_requires_existing_venv(self):
        from setup_cli.core.commands import CommandResult

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.assertEqual(_api_dependencies(root).status, Status.FAIL)
            python, site_packages = _api_venv_layout(root)
            python.parent.mkdir(parents=True)
            python.touch()
            site_packages.mkdir(parents=True)
            with patch(
                "setup_cli.deployments.local.run_command",
                return_value=CommandResult(
                    str(python), 0, '{"venv_valid":true,"missing":[]}\n'
                ),
            ) as command:
                self.assertEqual(_api_dependencies(root).status, Status.PASS)
                self.assertIn("-B", command.call_args.args[0])
            with patch(
                "setup_cli.deployments.local.run_command",
                return_value=CommandResult(
                    str(python), None, error="timeout", timed_out=True
                ),
            ):
                self.assertEqual(_api_dependencies(root).status, Status.ERROR)

    def test_api_probe_distinguishes_missing_packages_from_execution_errors(self):
        cases = (
            (
                CommandResult("python", 0, '{"venv_valid":true,"missing":[]}\n'),
                Status.PASS,
                0,
            ),
            (
                CommandResult(
                    "python",
                    1,
                    '{"venv_valid":true,"missing":["fastapi","faiss"]}\n',
                ),
                Status.FAIL,
                1,
            ),
            (
                CommandResult("python", 126, "SECRET_STDOUT", "SECRET_STDERR"),
                Status.ERROR,
                2,
            ),
            (CommandResult("python", None, error="not_found"), Status.ERROR, 2),
            (CommandResult("python", 2, "unexpected\n"), Status.ERROR, 2),
            (CommandResult("python", 1, "Traceback: unexpected\n"), Status.ERROR, 2),
            (
                CommandResult(
                    "python",
                    1,
                    '{"venv_valid":true,"missing":["fastapi"]}\n',
                    "unexpected warning",
                ),
                Status.ERROR,
                2,
            ),
            (
                CommandResult("python", 0, '{"venv_valid":true,"missing":["x"]}\n'),
                Status.ERROR,
                2,
            ),
            (
                CommandResult("python", 0, '{"venv_valid":false,"missing":[]}\n'),
                Status.ERROR,
                2,
            ),
        )
        from setup_cli.locales import localize_check

        for result, expected_status, expected_exit in cases:
            with self.subTest(result=result):
                with tempfile.TemporaryDirectory() as directory:
                    root = Path(directory)
                    python, site_packages = _api_venv_layout(root)
                    python.parent.mkdir(parents=True)
                    python.touch()
                    site_packages.mkdir(parents=True)
                    with patch(
                        "setup_cli.deployments.local.run_command", return_value=result
                    ):
                        check = _api_dependencies(root)

                self.assertEqual(check.status, expected_status)
                self.assertEqual(DoctorReport({}, [check]).exit_code, expected_exit)
                if expected_status == Status.ERROR:
                    expected_message_key = (
                        "dependencies.api.missing_interpreter"
                        if result.stdout == '{"venv_valid":false,"missing":[]}\n'
                        else "dependencies.api.execution_error"
                    )
                    self.assertEqual(check.message_key, expected_message_key)
                    self.assertNotIn("SECRET", check.message + check.recommendation)
                    if expected_message_key == "dependencies.api.missing_interpreter":
                        self.assertEqual(
                            localize_check(check, "en").message,
                            "The API environment interpreter is missing.",
                        )
                        self.assertEqual(
                            localize_check(check, "zh-TW").message,
                            "API 虛擬環境的 Python 執行檔不存在。",
                        )
                    else:
                        self.assertEqual(
                            localize_check(check, "en").message,
                            "API dependency probe could not verify package availability.",
                        )
                        self.assertEqual(
                            localize_check(check, "zh-TW").message,
                            "API 依賴探測未能確認套件狀態。",
                        )
                if expected_status == Status.FAIL:
                    self.assertEqual(check.message_key, "dependencies.api.incomplete")

    @unittest.skipUnless(
        os.name == "posix", "tests Unix multi-version site-packages filtering"
    )
    def test_api_probe_does_not_accept_packages_from_other_python_site_packages(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            _api_venv_layout(root)
            venv = root / "apps/api/.venv"
            python = venv / "bin/python"
            python.parent.mkdir(parents=True)
            python.symlink_to(sys.executable)
            current = f"python{sys.version_info.major}.{sys.version_info.minor}"
            stale = "python3.9" if current != "python3.9" else "python3.8"
            stale_site = venv / "lib" / stale / "site-packages"
            stale_site.mkdir(parents=True)
            for name in ("fastapi", "uvicorn", "pydantic", "sqlalchemy", "faiss"):
                (stale_site / name).mkdir()
            check = _api_dependencies(root)
        self.assertEqual(check.status, Status.FAIL)

    @unittest.skipUnless(os.name == "posix", "uses a Unix venv interpreter symlink")
    def test_api_probe_accepts_complete_packages_in_selected_site_packages(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            _api_venv_layout(root)
            venv = root / "apps/api/.venv"
            python = venv / "bin/python"
            python.parent.mkdir(parents=True)
            python.symlink_to(sys.executable)
            version = f"python{sys.version_info.major}.{sys.version_info.minor}"
            site_packages = venv / "lib" / version / "site-packages"
            site_packages.mkdir(parents=True)
            for name in ("fastapi", "uvicorn", "pydantic", "sqlalchemy", "faiss"):
                (site_packages / name).mkdir()

            check = _api_dependencies(root)

        self.assertEqual(check.status, Status.PASS)
        self.assertEqual(DoctorReport({}, [check]).exit_code, 0)

    def test_api_probe_uses_windows_venv_paths_and_site_packages_candidate(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            _api_venv_layout(root)
            python = root / "apps/api/.venv/Scripts/python.exe"
            site_packages = root / "apps/api/.venv/Lib/site-packages"
            python.parent.mkdir(parents=True)
            python.touch()
            site_packages.mkdir(parents=True)

            with patch(
                "setup_cli.deployments.local.run_command",
                return_value=CommandResult(
                    str(python), 0, '{"venv_valid":true,"missing":[]}\n'
                ),
            ) as run:
                check = _api_dependencies(root)

        self.assertEqual(check.status, Status.PASS)
        command = run.call_args.args[0]
        self.assertEqual(command[0], str(python))
        self.assertIn("-I", command)
        self.assertIn("-S", command)
        self.assertIn("-B", command)
        self.assertEqual(json.loads(command[-1]), [str(site_packages)])

    @unittest.skipUnless(
        sys.platform == "win32", "runs real Windows venv python.exe dependency probe"
    )
    def test_windows_api_probe_executes_real_venv_python_with_spaces_and_unicode(self):
        import venv

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "測試 workspace"
            venv_dir = root / "apps/api/.venv"
            venv.create(venv_dir, symlinks=False, with_pip=False)
            site_packages = venv_dir / "Lib/site-packages"
            stale_unix_site = venv_dir / "lib/python3.9/site-packages"
            stale_unix_site.mkdir(parents=True)
            for name in ("fastapi", "uvicorn", "pydantic", "sqlalchemy", "faiss"):
                (stale_unix_site / name).mkdir()

            # Packages only in stale Unix site-packages must NOT satisfy Windows Lib/site-packages.
            missing_check = _api_dependencies(root)
            self.assertEqual(missing_check.status, Status.FAIL)
            self.assertEqual(missing_check.message_key, "dependencies.api.incomplete")

            for name in ("fastapi", "uvicorn", "pydantic", "sqlalchemy", "faiss"):
                (site_packages / name).mkdir()
            complete_check = _api_dependencies(root)
            self.assertEqual(complete_check.status, Status.PASS)
            self.assertEqual(DoctorReport({}, [complete_check]).exit_code, 0)

    def test_windows_local_deployment_skips_homebrew_and_keeps_all_17_check_ids(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "package.json").write_bytes(
                b'\xef\xbb\xbf{"packageManager":"pnpm@10.33.0","engines":{"node":">=20"}}\r\n'
            )
            (root / "apps/api").mkdir(parents=True)
            (root / "apps/api/pyproject.toml").write_bytes(
                b'\xef\xbb\xbf[project]\r\nrequires-python = ">=3.13"\r\n'
            )
            ConfigurationTests.add_api_settings(root / "apps/api/.env")
            (root / "apps/api/.env").write_text(
                "DEFAULT_CHAT_PROVIDER=ollama\r\n"
                "DEFAULT_EMBEDDING_PROVIDER=ollama\r\n"
                "DEFAULT_CHAT_MODEL=llama3\r\n"
                "DEFAULT_EMBEDDING_MODEL=nomic-embed-text\r\n",
                encoding="utf-8",
            )
            called_commands: list[str] = []

            def fake_run(command, timeout=3, cwd=None):
                called_commands.append(command[0])
                if command[0] == "node" and "--version" in command:
                    return CommandResult("node", 0, "v22.12.0")
                if command[0] == "pnpm":
                    return CommandResult("pnpm", 0, "10.33.0")
                if command[0] == "uv":
                    return CommandResult("uv", 0, "uv 0.8.0")
                if command[0] == "python":
                    return CommandResult("python", 0, "Python 3.13.4")
                if command[0] == "node":
                    return CommandResult("node", 0, "")
                return CommandResult(command[0], 1)

            platform_adapter = MagicMock()
            platform_adapter.identify.return_value = (
                {
                    "operating_system": "Windows",
                    "os_release": "11",
                    "os_version": "10.0.26200",
                    "architecture": "amd64",
                    "python_architecture": "64bit",
                    "python_version": "3.13.4",
                    "supported": True,
                },
                CheckResult(
                    "platform.support",
                    "platform",
                    Status.PASS,
                    "Supported: Windows 10/11 (64-bit x64).",
                    required=True,
                    message_key="platform.supported.windows",
                ),
            )
            provider = MagicMock()
            provider.check_installation.return_value = CheckResult(
                "ollama.installed",
                "provider",
                Status.PASS,
                "Ollama CLI is installed.",
                detected_version="0.6.0",
                required=True,
                message_key="ollama.installation.available",
            )
            provider.check_service.return_value = (
                CheckResult(
                    "ollama.service",
                    "service",
                    Status.PASS,
                    "Ollama service is reachable.",
                    message_key="ollama.service.available",
                ),
                ["llama3:latest", "nomic-embed-text:latest"],
            )
            provider.check_model.side_effect = check_model

            with (
                patch("setup_cli.deployments.local.run_command", side_effect=fake_run),
                patch("setup_cli.deployments.local._find_python", return_value="python"),
                # This test simulates Windows while running on the host OS.
                # Keep Darwin's Apple Python shim probe out of the Windows fixture.
                patch(
                    "setup_cli.deployments.local._apple_python_shim_state",
                    return_value="available",
                ),
                patch(
                    "setup_cli.deployments.local._api_dependencies",
                    return_value=CheckResult(
                        "dependencies.api",
                        "dependency",
                        Status.PASS,
                        "ok",
                        required=True,
                        message_key="dependencies.api.available",
                    ),
                ),
                patch(
                    "setup_cli.deployments.local._service",
                    side_effect=lambda check_id, url, required: CheckResult(
                        check_id, "service", Status.WARNING, "stopped", required=required
                    ),
                ),
            ):
                info, checks = run_diagnostics(root, provider, platform_adapter)

        expected_ids = [
            "platform.support",
            "tool.homebrew",
            "tool.node",
            "tool.pnpm",
            "tool.uv",
            "tool.python",
            "dependencies.frontend",
            "dependencies.api",
            "config.env",
            "config.required",
            "config.provider",
            "ollama.installed",
            "ollama.service",
            "ollama.chat_model",
            "ollama.embedding_model",
            "service.api",
            "service.frontend",
        ]
        self.assertEqual([check.check_id for check in checks], expected_ids)
        homebrew = next(check for check in checks if check.check_id == "tool.homebrew")
        self.assertEqual(homebrew.status, Status.SKIPPED)
        self.assertFalse(homebrew.required)
        self.assertEqual(homebrew.message_key, "tool.homebrew.not_applicable")
        self.assertNotIn("brew", called_commands)
        self.assertEqual(DoctorReport(info, checks).exit_code, 0)

    def test_linux_local_deployment_skips_homebrew_and_keeps_all_17_check_ids(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "package.json").write_text(
                '{"packageManager":"pnpm@10.33.0","engines":{"node":">=20"}}\n',
                encoding="utf-8",
            )
            (root / "apps/api").mkdir(parents=True)
            (root / "apps/api/pyproject.toml").write_text(
                '[project]\nrequires-python = ">=3.13"\n',
                encoding="utf-8",
            )
            ConfigurationTests.add_api_settings(root / "apps/api/.env")
            (root / "apps/api/.env").write_text(
                "DEFAULT_CHAT_PROVIDER=ollama\n"
                "DEFAULT_EMBEDDING_PROVIDER=ollama\n"
                "DEFAULT_CHAT_MODEL=llama3\n"
                "DEFAULT_EMBEDDING_MODEL=nomic-embed-text\n",
                encoding="utf-8",
            )
            called_commands: list[str] = []

            def fake_run(command, timeout=3, cwd=None):
                called_commands.append(command[0])
                if command[0] == "node" and "--version" in command:
                    return CommandResult("node", 0, "v22.12.0")
                if command[0] == "pnpm":
                    return CommandResult("pnpm", 0, "10.33.0")
                if command[0] == "uv":
                    return CommandResult("uv", 0, "uv 0.8.0")
                if command[0] == "python3":
                    return CommandResult("python3", 0, "Python 3.13.4")
                if command[0] == "node":
                    return CommandResult("node", 0, "")
                return CommandResult(command[0], 1)

            platform_adapter = MagicMock()
            platform_adapter.identify.return_value = (
                {
                    "operating_system": "Linux",
                    "os_release": "6.8.0-44-generic",
                    "distribution": "ubuntu",
                    "distribution_version": "24.04",
                    "distribution_name": "Ubuntu 24.04.5 LTS",
                    "architecture": "x86_64",
                    "python_architecture": "64bit",
                    "python_version": "3.13.4",
                    "wsl": False,
                    "supported": True,
                },
                CheckResult(
                    "platform.support",
                    "platform",
                    Status.PASS,
                    "Supported: Debian 12/13 or Ubuntu 22.04/24.04 LTS (64-bit x86_64).",
                    required=True,
                    message_key="platform.supported.linux",
                ),
            )
            provider = MagicMock()
            provider.check_installation.return_value = CheckResult(
                "ollama.installed",
                "provider",
                Status.PASS,
                "Ollama CLI is installed.",
                detected_version="0.6.5",
                required=True,
                message_key="ollama.installation.available",
            )
            provider.check_service.return_value = (
                CheckResult(
                    "ollama.service",
                    "service",
                    Status.PASS,
                    "Ollama service is reachable.",
                    message_key="ollama.service.available",
                ),
                ["llama3:latest", "nomic-embed-text:latest"],
            )
            provider.check_model.side_effect = check_model

            with (
                patch("setup_cli.deployments.local.run_command", side_effect=fake_run),
                patch("setup_cli.deployments.local._find_python", return_value="python3"),
                patch(
                    "setup_cli.deployments.local._api_dependencies",
                    return_value=CheckResult(
                        "dependencies.api",
                        "dependency",
                        Status.PASS,
                        "ok",
                        required=True,
                        message_key="dependencies.api.available",
                    ),
                ),
                patch(
                    "setup_cli.deployments.local._service",
                    side_effect=lambda check_id, url, required: CheckResult(
                        check_id, "service", Status.WARNING, "stopped", required=required
                    ),
                ),
            ):
                info, checks = run_diagnostics(root, provider, platform_adapter)

        expected_ids = [
            "platform.support",
            "tool.homebrew",
            "tool.node",
            "tool.pnpm",
            "tool.uv",
            "tool.python",
            "dependencies.frontend",
            "dependencies.api",
            "config.env",
            "config.required",
            "config.provider",
            "ollama.installed",
            "ollama.service",
            "ollama.chat_model",
            "ollama.embedding_model",
            "service.api",
            "service.frontend",
        ]
        self.assertEqual([check.check_id for check in checks], expected_ids)
        homebrew = next(check for check in checks if check.check_id == "tool.homebrew")
        self.assertEqual(homebrew.status, Status.SKIPPED)
        self.assertFalse(homebrew.required)
        self.assertEqual(homebrew.message_key, "tool.homebrew.not_applicable")
        self.assertNotIn("brew", called_commands)
        self.assertEqual(DoctorReport(info, checks).exit_code, 0)

    @unittest.skipUnless(os.name == "posix", "tests Linux lib/lib64 site-packages layouts")
    def test_api_probe_deduplicates_lib64_symlink(self):
        version = f"python{sys.version_info.major}.{sys.version_info.minor}"

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            _api_venv_layout(root)
            venv = root / "apps/api/.venv"
            python = venv / "bin/python"
            python.parent.mkdir(parents=True)
            python.symlink_to(sys.executable)
            site_packages = venv / "lib" / version / "site-packages"
            site_packages.mkdir(parents=True)
            (venv / "lib64").symlink_to("lib")
            with patch(
                "setup_cli.deployments.local.run_command",
                return_value=CommandResult(
                    str(python), 0, '{"venv_valid":true,"missing":[]}\n'
                ),
            ) as run:
                check = _api_dependencies(root)
            self.assertEqual(check.status, Status.PASS)
            passed_paths = json.loads(run.call_args.args[0][-1])
            self.assertEqual(passed_paths, [str(site_packages)])

    @unittest.skipUnless(
        os.name == "posix" and sys.platlibdir == "lib",
        "requires an interpreter that only uses lib for Unix site-packages",
    )
    def test_api_probe_ignores_lib64_when_interpreter_only_searches_lib(self):
        version = f"python{sys.version_info.major}.{sys.version_info.minor}"
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            _api_venv_layout(root)
            venv = root / "apps/api/.venv"
            python = venv / "bin/python"
            python.parent.mkdir(parents=True)
            python.symlink_to(sys.executable)
            lib_site = venv / "lib" / version / "site-packages"
            lib_site.mkdir(parents=True)
            for name in ("fastapi", "uvicorn", "pydantic", "sqlalchemy"):
                (lib_site / name).mkdir()
            matching_lib64 = venv / "lib64" / version / "site-packages"
            matching_lib64.mkdir(parents=True)
            (matching_lib64 / "faiss").mkdir()
            missing = _api_dependencies(root)
            self.assertEqual(missing.status, Status.FAIL)
            self.assertEqual(missing.message_key, "dependencies.api.incomplete")

            (matching_lib64 / "faiss").rename(lib_site / "faiss")
            complete = _api_dependencies(root)
            self.assertEqual(complete.status, Status.PASS)
            self.assertEqual(DoctorReport({}, [complete]).exit_code, 0)

    @unittest.skipUnless(
        sys.platform.startswith("linux"),
        "runs real Linux venv python dependency probe with spaces and Unicode",
    )
    def test_linux_api_probe_executes_real_venv_python_with_spaces_and_unicode(self):
        import venv

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "測試 workspace"
            venv_dir = root / "apps/api/.venv"
            venv.create(venv_dir, symlinks=True, with_pip=False)
            version = f"python{sys.version_info.major}.{sys.version_info.minor}"
            stale = "python3.9" if version != "python3.9" else "python3.8"
            stale_site = venv_dir / "lib" / stale / "site-packages"
            stale_site.mkdir(parents=True)
            for name in ("fastapi", "uvicorn", "pydantic", "sqlalchemy", "faiss"):
                (stale_site / name).mkdir()

            missing_check = _api_dependencies(root)
            self.assertEqual(missing_check.status, Status.FAIL)
            self.assertEqual(missing_check.message_key, "dependencies.api.incomplete")

            site_packages = venv_dir / "lib" / version / "site-packages"
            site_packages.mkdir(parents=True, exist_ok=True)
            for name in ("fastapi", "uvicorn", "pydantic", "sqlalchemy", "faiss"):
                (site_packages / name).mkdir()
            complete_check = _api_dependencies(root)
            self.assertEqual(complete_check.status, Status.PASS)
            self.assertEqual(DoctorReport({}, [complete_check]).exit_code, 0)

    def test_node_and_pnpm_probes_use_target_root_from_external_working_directory(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "target"
            root.mkdir()
            (root / "package.json").write_text(
                '{"packageManager":"pnpm@10.33.0","engines":{"node":">=20"}}',
                encoding="utf-8",
            )
            (root / "apps/api").mkdir(parents=True)
            (root / "apps/api/pyproject.toml").write_text(
                '[project]\nrequires-python = ">=3.13"\n', encoding="utf-8"
            )
            ordinary = CheckResult("dummy", "test", Status.PASS, "ok")
            observed_cwds = []

            def command_result(command, timeout=3, cwd=None):
                observed_cwds.append((command[0], cwd))
                if command[0] == "brew":
                    return CommandResult("brew", None, error="not_found")
                if command[0] == "node" and "--version" in command:
                    version = "v22.0.0" if cwd == root else "v18.0.0"
                    return CommandResult("node", 0, version)
                if command[0] == "pnpm":
                    # A project shim reports the pinned version only at target root.
                    version = "10.33.0" if cwd == root else "10.32.0"
                    return CommandResult("pnpm", 0, version)
                if command[0] == "uv":
                    return CommandResult("uv", 0, "uv 0.8.0")
                if command[0] == "python3":
                    return CommandResult("python3", 0, "Python 3.13.0")
                if command[0] == "node":
                    return CommandResult("node", 0 if cwd == root else 1)
                return CommandResult(command[0], 1)

            with (
                patch(
                    "setup_cli.deployments.local.run_command",
                    side_effect=command_result,
                ),
                patch(
                    "setup_cli.deployments.local._find_python", return_value="python3"
                ),
                patch("setup_cli.deployments.local._service", return_value=ordinary),
            ):
                before = Path.cwd()
                _, checks = run_diagnostics(
                    root,
                    provider=MagicMock(),
                    platform_adapter=MagicMock(
                        identify=MagicMock(return_value=({"supported": True}, ordinary))
                    ),
                )
            pnpm_check = next(
                check for check in checks if check.check_id == "tool.pnpm"
            )
            node_check = next(
                check for check in checks if check.check_id == "tool.node"
            )
            frontend_check = next(
                check for check in checks if check.check_id == "dependencies.frontend"
            )
            self.assertEqual(pnpm_check.status, Status.PASS)
            self.assertEqual(pnpm_check.detected_version, "10.33.0")
            self.assertEqual(node_check.status, Status.PASS)
            self.assertEqual(frontend_check.status, Status.PASS)
            self.assertIn(("pnpm", root), observed_cwds)
            self.assertIn(("node", root), observed_cwds)
            self.assertEqual(Path.cwd(), before)


class OutputAndExitTests(unittest.TestCase):
    def test_exit_code_priority_and_optional_states(self):
        def report(*checks):
            return DoctorReport({}, list(checks)).exit_code

        passed = CheckResult("a", "tool", Status.PASS, "ok", required=True)
        self.assertEqual(report(passed), 0)
        self.assertEqual(
            report(CheckResult("a", "tool", Status.FAIL, "missing", required=True)), 1
        )
        self.assertEqual(
            report(
                CheckResult("a", "tool", Status.ERROR, "error"),
                CheckResult("b", "tool", Status.FAIL, "missing", required=True),
            ),
            2,
        )
        self.assertEqual(
            report(
                CheckResult("a", "tool", Status.FAIL, "missing", required=True),
                CheckResult(
                    "b", "provider", Status.SKIPPED, "unverified", required=True
                ),
            ),
            1,
        )
        self.assertEqual(
            report(
                CheckResult(
                    "a", "provider", Status.SKIPPED, "unverified", required=True
                )
            ),
            3,
        )
        self.assertEqual(
            report(check_model("llama3", [], "ollama.chat_model", "provider")),
            1,
        )
        self.assertEqual(
            report(CheckResult("a", "service", Status.WARNING, "offline")), 0
        )
        self.assertEqual(
            report(
                CheckResult("a", "tool", Status.WARNING, "unverified", required=True)
            ),
            3,
        )

    def test_json_platform_type_model_name_and_null_strategy(self):
        report = DoctorReport(
            {"supported": False},
            [
                CheckResult(
                    "model", "provider", Status.PASS, "ok", model_name="llama3:latest"
                )
            ],
        )
        payload = json.loads(render_json(report))
        self.assertIs(payload["platform"]["supported"], False)
        self.assertEqual(payload["exit_code"], 0)
        self.assertEqual(payload["checks"][0]["model_name"], "llama3:latest")
        self.assertIsNone(payload["checks"][0]["detected_version"])
        self.assertIsNone(payload["checks"][0]["required_version"])
        private = render_json(
            DoctorReport(
                {},
                [
                    CheckResult(
                        "x",
                        "x",
                        Status.WARNING,
                        "/Users/synthetic-user/Library/private.env",
                    )
                ],
            )
        )
        self.assertNotIn("synthetic-user", private)

    def test_model_name_absolute_paths_are_redacted_but_registry_names_are_kept(self):
        model_names = [
            "/opt/local/synthetic-user/models/private",
            r"C:\Users\synthetic-user\models\private",
            "C:/Users/synthetic-user/models/private",
            r"\\fileserver\share\models\private",
            "registry.example:5000/team/model:Q4",
            "namespace/model:latest",
        ]
        report = DoctorReport(
            {},
            [
                CheckResult("model", "provider", Status.PASS, "model", model_name=name)
                for name in model_names
            ],
        )
        payload = json.loads(render_json(report))
        displayed_names = [check["model_name"] for check in payload["checks"]]
        self.assertEqual(displayed_names[:4], ["[local path omitted]"] * 4)
        self.assertEqual(displayed_names[4:], model_names[4:])

    def test_windows_forward_slash_and_unc_paths_in_messages_are_redacted(self):
        report = DoctorReport(
            {},
            [
                CheckResult(
                    "x",
                    "x",
                    Status.WARNING,
                    r"Paths C:/Users/synthetic-user/app and \\corpserver\share\secret.env",
                )
            ],
        )
        rendered_json = render_json(report)
        rendered_terminal = io.StringIO()
        render_terminal(
            report,
            "en",
            Console(file=rendered_terminal, color_system=None, force_terminal=False),
        )
        for rendered in (rendered_json, rendered_terminal.getvalue()):
            self.assertNotIn("synthetic-user", rendered)
            self.assertNotIn("corpserver", rendered)
            self.assertIn("[local path omitted]", rendered)

    def test_windows_localization_uses_windows_recommendations_without_changing_message_keys(
        self,
    ):
        from setup_cli.locales import localize_check

        missing_node = CheckResult(
            "tool.node",
            "tool",
            Status.FAIL,
            "Missing",
            required=True,
            message_key="tool.missing",
            message_params={"tool": "Node.js"},
        )
        win_en = localize_check(missing_node, "en", operating_system="Windows")
        win_zh = localize_check(missing_node, "zh-TW", operating_system="Windows")
        mac_en = localize_check(missing_node, "en", operating_system="Darwin")
        self.assertEqual(win_en.message_key, "tool.missing")
        self.assertIn("Windows", win_en.recommendation)
        self.assertIn("Windows", win_zh.recommendation)
        self.assertNotIn("Windows", mac_en.recommendation)

    def test_linux_localization_uses_linux_recommendations_without_changing_message_keys(
        self,
    ):
        from setup_cli.locales import localize_check

        missing_node = CheckResult(
            "tool.node",
            "tool",
            Status.FAIL,
            "Missing",
            required=True,
            message_key="tool.missing",
            message_params={"tool": "Node.js"},
        )
        ollama_down = CheckResult(
            "ollama.service",
            "service",
            Status.WARNING,
            "Unreachable",
            required=False,
            message_key="ollama.service.unreachable",
        )
        linux_en = localize_check(missing_node, "en", operating_system="Linux")
        linux_zh = localize_check(missing_node, "zh-TW", operating_system="Linux")
        mac_en = localize_check(missing_node, "en", operating_system="Darwin")
        ollama_en = localize_check(ollama_down, "en", operating_system="Linux")
        ollama_zh = localize_check(ollama_down, "zh-TW", operating_system="Linux")

        self.assertEqual(linux_en.message_key, "tool.missing")
        self.assertIn("Linux", linux_en.recommendation)
        self.assertIn("apt", linux_en.recommendation)
        self.assertIn("Linux", linux_zh.recommendation)
        self.assertIn("apt", linux_zh.recommendation)
        self.assertNotIn("Linux", mac_en.recommendation)
        self.assertIn("systemctl", ollama_en.recommendation)
        self.assertIn("systemctl", ollama_zh.recommendation)

    def test_linux_paths_in_messages_are_redacted_without_breaking_loopback_urls(self):
        report = DoctorReport(
            {},
            [
                CheckResult(
                    "x",
                    "x",
                    Status.WARNING,
                    "Paths /home/synthetic-user/app /root/secret.env /opt/ollama/private "
                    "/var/tmp/synthetic-user/tmp /mnt/data/secret /snap/private/bin "
                    "and http://127.0.0.1:8000/health",
                )
            ],
        )
        rendered_json = render_json(report)
        rendered_terminal = io.StringIO()
        render_terminal(
            report,
            "en",
            Console(file=rendered_terminal, color_system=None, force_terminal=False),
        )
        for rendered in (rendered_json, rendered_terminal.getvalue()):
            self.assertNotIn("synthetic-user", rendered)
            self.assertNotIn("/root/secret.env", rendered)
            self.assertNotIn("/opt/ollama/private", rendered)
            self.assertNotIn("/mnt/data/secret", rendered)
            self.assertNotIn("/snap/private/bin", rendered)
            self.assertIn("[local path omitted]", rendered)
            self.assertIn("http://127.0.0.1:8000/health", rendered)

    def test_linux_terminal_header_includes_distribution_name(self):
        output = io.StringIO()
        report = DoctorReport(
            {
                "operating_system": "Linux",
                "distribution_name": "Ubuntu 24.04.5 LTS",
                "architecture": "x86_64",
                "python_version": "3.13.4",
            },
            [CheckResult("platform.support", "platform", Status.PASS, "Supported")],
        )
        render_terminal(report, "en", Console(file=output, force_terminal=False))
        self.assertIn(
            "Linux (Ubuntu 24.04.5 LTS) · x86_64 · Python 3.13.4",
            output.getvalue(),
        )

    @unittest.skipUnless(
        sys.platform.startswith("linux"),
        "verifies Linux non-UTF-8 stdout reconfiguration",
    )
    def test_linux_cli_zh_tw_succeeds_under_ascii_stdout(self):
        env = dict(os.environ, PYTHONIOENCODING="ascii")
        for extra_args in (
            ["--lang", "zh-TW", "--format", "json"],
            ["--lang", "zh-TW"],
        ):
            with self.subTest(args=extra_args):
                result = subprocess.run(
                    [sys.executable, "-B", "-m", "setup_cli.doctor", *extra_args],
                    env=env,
                    capture_output=True,
                    timeout=30,
                    check=False,
                )
                self.assertIn(result.returncode, (0, 1, 2, 3))
                self.assertEqual(result.stderr, b"")
                decoded = result.stdout.decode("utf-8")
                if "--format" in extra_args:
                    payload = json.loads(decoded)
                    self.assertEqual(payload["schema_version"], "1.0")
                    self.assertEqual(payload["platform"]["operating_system"], "Linux")
                else:
                    self.assertIn("EmbAId Agent 環境診斷", decoded)

    @unittest.skipUnless(
        sys.platform == "win32", "verifies Windows non-UTF-8 stdout reconfiguration"
    )
    def test_windows_cli_zh_tw_succeeds_under_cp1252_stdout(self):
        env = dict(os.environ, PYTHONIOENCODING="cp1252")
        for extra_args in (["--lang", "zh-TW", "--format", "json"], ["--lang", "zh-TW"]):
            with self.subTest(args=extra_args):
                result = subprocess.run(
                    [sys.executable, "-B", "-m", "setup_cli.doctor", *extra_args],
                    env=env,
                    capture_output=True,
                    timeout=30,
                    check=False,
                )
                self.assertIn(result.returncode, (0, 1, 2, 3))
                self.assertEqual(result.stderr, b"")
                decoded = result.stdout.decode("utf-8")
                if "--format" in extra_args:
                    payload = json.loads(decoded)
                    self.assertEqual(payload["schema_version"], "1.0")
                    self.assertEqual(payload["platform"]["operating_system"], "Windows")
                else:
                    self.assertIn("EmbAId Agent 環境診斷", decoded)

    def test_missing_model_recommendation_does_not_leak_absolute_path(self):
        model_path = "/opt/local/synthetic-user/models/private"
        check = check_model(model_path, [], "ollama.chat_model", "provider")
        report = DoctorReport({}, [check])
        json_output = render_json(report)
        terminal_output = io.StringIO()
        render_terminal(
            report,
            "en",
            Console(file=terminal_output, color_system=None, force_terminal=False),
        )

        self.assertNotIn(model_path, json_output)
        self.assertNotIn(model_path, terminal_output.getvalue())
        self.assertIn("[local path omitted]", json_output)
        self.assertIn("[local path omitted]", terminal_output.getvalue())

        ordinary_check = check_model(
            "llama3:latest", [], "ollama.chat_model", "provider"
        )
        ordinary_report = DoctorReport({}, [ordinary_check])
        self.assertIn("llama3:latest", render_json(ordinary_report))
        ordinary_terminal = io.StringIO()
        render_terminal(
            ordinary_report,
            "en",
            Console(file=ordinary_terminal, color_system=None, force_terminal=False),
        )
        self.assertIn("llama3:latest", ordinary_terminal.getvalue())

    def test_catalog_messages_format_in_both_languages(self):
        from setup_cli.locales import CATALOG, localize_check

        for key, pair in CATALOG.items():
            check = CheckResult(
                "x",
                "test",
                Status.WARNING,
                "Fallback",
                message_key=key,
                message_params={"tool": "Tool"},
            )
            for language, template in zip(("en", "zh-TW"), pair, strict=True):
                with self.subTest(key=key, language=language):
                    result = localize_check(check, language)
                    self.assertEqual(result.message, template.format(tool="Tool"))

    def test_doctor_cli_leaves_project_and_python_sources_read_only(self):
        source = Path(__file__).parents[1] / "setup_cli"
        with tempfile.TemporaryDirectory(prefix="doctor read only ") as directory:
            sandbox = Path(directory)
            shutil.copytree(
                source, sandbox / "setup_cli", ignore=shutil.ignore_patterns("__pycache__")
            )
            root = sandbox / "repo"
            api = root / "apps/api"
            api.mkdir(parents=True)
            (root / "package.json").write_text(
                '{"packageManager":"pnpm@10.33.0","engines":{"node":">=20"}}',
                encoding="utf-8",
            )
            (api / "pyproject.toml").write_text(
                '[project]\nrequires-python = ">=3.13"\n', encoding="utf-8"
            )
            (api / ".env").write_bytes(
                b"DEFAULT_CHAT_PROVIDER=anthropic\r\nDEFAULT_CHAT_MODEL=chat\r\n"
                b"DEFAULT_EMBEDDING_PROVIDER=openai\r\nDEFAULT_EMBEDDING_MODEL=embed\r\n"
                b"OPENAI_API_KEY=synthetic-test-secret\r\n"
            )
            environment = {
                key: value
                for key, value in os.environ.items()
                if key.upper() in {"SYSTEMROOT", "WINDIR"}
            }
            environment.update(PATH=str(sandbox), PYTHONIOENCODING="utf-8")

            def snapshot():
                return {
                    path.relative_to(sandbox): path.read_bytes() if path.is_file() else None
                    for path in sandbox.rglob("*")
                }

            before = snapshot()
            code = """
import sys
from unittest.mock import patch

sys.path.insert(0, sys.argv[1])
from setup_cli.doctor import main

with patch("setup_cli.deployments.local.open_without_redirect", side_effect=OSError("offline")):
    raise SystemExit(main(sys.argv[2:]))
"""
            result = subprocess.run(
                [
                    sys.executable,
                    "-B",
                    "-c",
                    code,
                    str(sandbox),
                    "--root",
                    str(root),
                    "--format",
                    "json",
                ],
                capture_output=True,
                text=True,
                encoding="utf-8",
                env=environment,
                timeout=5,
                check=False,
            )
            self.assertIn(result.returncode, (0, 1, 3), result.stdout + result.stderr)
            payload = json.loads(result.stdout)
            self.assertEqual(payload["exit_code"], result.returncode)
            checks = {check["check_id"]: check["status"] for check in payload["checks"]}
            self.assertEqual(checks["config.env"], "PASS")
            self.assertNotIn("synthetic-test-secret", result.stdout)
            self.assertNotIn("synthetic-test-secret", result.stderr)
            self.assertEqual(snapshot(), before)

    def test_rich_dynamic_markup_and_control_characters_are_plain_text(self):
        output = io.StringIO()
        report = DoctorReport(
            {},
            [
                CheckResult(
                    "tool.node",
                    "tool",
                    Status.PASS,
                    "[bold red]fake\x1b[2J /Users/synthetic-user/secret.txt",
                    model_name="[link]model",
                ),
                CheckResult(
                    "model.path",
                    "provider",
                    Status.WARNING,
                    "Path-like model name",
                    model_name="/opt/local/synthetic-user/models/private",
                ),
                CheckResult(
                    "model.windows_path",
                    "provider",
                    Status.WARNING,
                    "Windows path-like model name",
                    model_name=r"C:\Users\synthetic-user\models\private",
                ),
                CheckResult(
                    "model.registry",
                    "provider",
                    Status.PASS,
                    "Registry model",
                    model_name="registry.example:5000/team/model:Q4",
                ),
            ],
        )
        render_terminal(
            report,
            "en",
            Console(file=output, force_terminal=True, color_system="truecolor"),
        )
        value = output.getvalue()
        self.assertIn("[bold red]fake", value)
        self.assertIn("[link]model", value)
        self.assertNotIn("\x1b[2J", value)
        self.assertNotIn("tool.node", value)
        self.assertNotIn("synthetic-user", value)
        self.assertIn("[local path omitted]", value)
        self.assertIn("registry.example:5000/team/model:Q4", value)

    def test_localized_headers_and_names(self):
        output = io.StringIO()
        report = DoctorReport(
            {}, [CheckResult("platform.support", "platform", Status.PASS, "Supported")]
        )
        render_terminal(report, "zh-TW", Console(file=output, force_terminal=False))
        value = output.getvalue()
        for label in ("檢查項目", "狀態", "詳細資訊", "平台支援"):
            self.assertIn(label, value)
        self.assertNotIn("platform.support", value)
        english_output = io.StringIO()
        render_terminal(
            report, "en", Console(file=english_output, force_terminal=False)
        )
        for label in ("Check", "Status", "Details", "Platform Support"):
            self.assertIn(label, english_output.getvalue())

    def test_cli_returns_exit_code_for_required_check(self):
        for status, expected in ((Status.SKIPPED, 3), (Status.FAIL, 1), (Status.PASS, 0)):
            report = ({}, [CheckResult("required", "tool", status, "result", required=True)])
            with (
                self.subTest(status=status),
                patch("setup_cli.doctor.LocalDeployment.diagnose", return_value=report),
                patch("builtins.print"),
            ):
                self.assertEqual(main(["--format", "json"]), expected)

    @patch(
        "setup_cli.doctor.LocalDeployment.diagnose",
        side_effect=RuntimeError("sensitive"),
    )
    def test_internal_error_exit_code_and_redaction(self, _diagnose):
        output = io.StringIO()
        with patch("sys.stdout", output):
            self.assertEqual(main(["--format", "json"]), 2)
        self.assertNotIn("sensitive", output.getvalue())

    def test_cli_default_invocation_keeps_repository_root_and_text_output(self):
        doctor_module = sys.modules["setup_cli.doctor"]
        expected_root = Path(doctor_module.__file__).resolve().parents[3]
        with (
            patch(
                "setup_cli.doctor.LocalDeployment.diagnose", return_value=({}, [])
            ) as diagnose,
            patch("setup_cli.ui.terminal.render_terminal") as render,
        ):
            self.assertEqual(main([]), 0)
        diagnose.assert_called_once_with(expected_root)
        render.assert_called_once()


if __name__ == "__main__":
    unittest.main()
