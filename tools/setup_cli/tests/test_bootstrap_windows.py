from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

REPOSITORY_ROOT = Path(__file__).resolve().parents[3]
SCRIPT = REPOSITORY_ROOT / "tools" / "setup_cli" / "setup.ps1"
POWERSHELL = shutil.which("powershell.exe") or shutil.which("pwsh")
WINDOWS_BOOTSTRAP_AVAILABLE = sys.platform == "win32" and POWERSHELL is not None


def _make_repo(root: Path, *, copy_setup_cli: bool = True) -> None:
    for rel in ("apps/api", "apps/widget", "tools/setup_cli"):
        (root / rel).mkdir(parents=True, exist_ok=True)
    (root / "package.json").write_text(
        json.dumps(
            {
                "name": "embaid-agent",
                "packageManager": "pnpm@10.33.0",
                "engines": {"node": ">=20"},
            }
        ),
        encoding="utf-8",
    )
    (root / ".nvmrc").write_text("22\n", encoding="utf-8")
    (root / "apps/api/pyproject.toml").write_text(
        '[project]\nname = "embaid-api"\nrequires-python = ">=3.13"\n',
        encoding="utf-8",
    )
    (root / "tools/setup_cli/pyproject.toml").write_text(
        '[project]\nname = "embaid-environment-doctor"\nrequires-python = ">=3.13"\n',
        encoding="utf-8",
    )
    (root / "tools/setup_cli/uv.lock").write_text(
        "version = 1\npackage = []\n", encoding="utf-8"
    )
    if copy_setup_cli:
        shutil.copytree(
            REPOSITORY_ROOT / "tools/setup_cli/setup_cli",
            root / "tools/setup_cli/setup_cli",
            ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
        )
    (root / "tools/setup_cli/setup.ps1").write_bytes(SCRIPT.read_bytes())


def _patch_script(
    root: Path,
    *,
    override_os: str = "",
    override_major: str = "",
    override_build: str = "",
    override_product_type: str = "",
    override_arch: str = "",
    override_is64: str = "",
    override_curl: str = "",
    override_fallbacks: list[str] | None = None,
    override_interactive: str = "",
    uv_sha256: str | None = None,
) -> Path:
    script = root / "tools/setup_cli/setup.ps1"
    raw = SCRIPT.read_bytes()
    has_bom = raw.startswith(b"\xef\xbb\xbf")
    text = raw[3:].decode("utf-8") if has_bom else raw.decode("utf-8")

    replacements = {
        "$HOST_OVERRIDE_OS = ''": f"$HOST_OVERRIDE_OS = '{override_os}'",
        "$HOST_OVERRIDE_MAJOR = ''": f"$HOST_OVERRIDE_MAJOR = '{override_major}'",
        "$HOST_OVERRIDE_BUILD = ''": f"$HOST_OVERRIDE_BUILD = '{override_build}'",
        "$HOST_OVERRIDE_PRODUCT_TYPE = ''": f"$HOST_OVERRIDE_PRODUCT_TYPE = '{override_product_type}'",
        "$HOST_OVERRIDE_ARCH = ''": f"$HOST_OVERRIDE_ARCH = '{override_arch}'",
        "$HOST_OVERRIDE_IS64 = ''": f"$HOST_OVERRIDE_IS64 = '{override_is64}'",
        "$HOST_OVERRIDE_CURL_PATH = ''": f"$HOST_OVERRIDE_CURL_PATH = '{override_curl}'",
        "$HOST_OVERRIDE_INTERACTIVE = ''": f"$HOST_OVERRIDE_INTERACTIVE = '{override_interactive}'",
    }
    if override_fallbacks is not None:
        ps_array = "@(" + ", ".join(f"'{p}'" for p in override_fallbacks) + ")"
        replacements["$HOST_OVERRIDE_SYSTEM_FALLBACKS = $null"] = (
            f"$HOST_OVERRIDE_SYSTEM_FALLBACKS = {ps_array}"
        )
    if uv_sha256 is not None:
        replacements[
            "$UV_BOOTSTRAP_SHA256 = 'b656d0fee47bfac6d2656743c74131b248aaadcfa7359fa0b0c05b07d8ed576a'"
        ] = f"$UV_BOOTSTRAP_SHA256 = '{uv_sha256}'"

    for target, replacement in replacements.items():
        assert target in text, f"Missing target hook in setup.ps1: {target}"
        text = text.replace(target, replacement, 1)

    encoded = text.encode("utf-8")
    script.write_bytes((b"\xef\xbb\xbf" + encoded) if has_bom else encoded)
    return script


def _run_ps1(
    script: Path,
    args: list[str],
    *,
    env: dict[str, str] | None = None,
    stdin_text: str | None = None,
    cwd: Path | None = None,
) -> subprocess.CompletedProcess[str]:
    assert POWERSHELL is not None
    run_env = dict(os.environ)
    run_env.pop("WSL_DISTRO_NAME", None)
    run_env.pop("WSL_INTEROP", None)
    if env is not None:
        run_env.update(env)
    return subprocess.run(
        [
            POWERSHELL,
            "-NoProfile",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(script),
            *args,
        ],
        cwd=str(cwd or script.parent.parent.parent),
        env=run_env,
        input=stdin_text,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
        check=False,
    )


@unittest.skipUnless(WINDOWS_BOOTSTRAP_AVAILABLE, "Requires native Windows PowerShell")
class WindowsBootstrapScriptTests(unittest.TestCase):
    def test_help_mentions_windows_10_11_x64_and_no_elevation(self) -> None:
        proc = _run_ps1(SCRIPT, ["--help"])
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("Windows 10 and Windows 11 (64-bit x64)", proc.stdout)
        self.assertIn("Execution Policy", proc.stdout)
        self.assertIn("原生 Windows 10 與 Windows 11", proc.stdout)

    def test_invalid_and_duplicate_options_exit_2(self) -> None:
        for bad_args in (
            ["--unknown"],
            ["--lang", "fr"],
            ["--lang", "en", "--lang", "zh-TW"],
            ["--mode", "invalid"],
            ["--dry-run", "--dry-run"],
        ):
            proc = _run_ps1(SCRIPT, bad_args)
            self.assertEqual(proc.returncode, 2, (bad_args, proc.stdout, proc.stderr))

    def test_supported_windows_10_and_11_clean_dry_run_en_and_zh_tw(self) -> None:
        for build, expected_label in (("19045", "Windows 10"), ("26200", "Windows 11")):
            with (
                self.subTest(build=build),
                tempfile.TemporaryDirectory() as tmp,
            ):
                root = Path(tmp) / "repo"
                empty_bin = Path(tmp) / "empty-bin"
                empty_bin.mkdir()
                _make_repo(root, copy_setup_cli=False)
                script = _patch_script(
                    root,
                    override_os="Win32NT",
                    override_major="10",
                    override_build=build,
                    override_product_type="WinNT",
                    override_arch="AMD64",
                    override_is64="true",
                    override_fallbacks=[str(empty_bin)],
                )
                proc_en = _run_ps1(
                    script,
                    ["--lang", "en", "--mode", "quick", "--dry-run"],
                    env={"PATH": str(empty_bin)},
                )
                self.assertEqual(proc_en.returncode, 2, proc_en.stderr)
                self.assertIn(expected_label, proc_en.stdout)
                self.assertIn("uv: Missing", proc_en.stdout)
                self.assertIn("CLI Python (>=3.13): Missing", proc_en.stdout)
                self.assertFalse((root / ".setup").exists())
                self.assertFalse((root / "tools/setup_cli/.venv").exists())

                proc_zh = _run_ps1(
                    script,
                    ["--lang", "zh-TW", "--mode", "quick", "--dry-run"],
                    env={"PATH": str(empty_bin)},
                )
                self.assertEqual(proc_zh.returncode, 2, proc_zh.stderr)
                self.assertIn("唯讀預演", proc_zh.stderr)
                self.assertIn(expected_label, proc_zh.stdout)

    def test_unsupported_windows_hosts_and_wsl_fail_closed(self) -> None:
        cases = (
            ("windows_8_1", {"override_major": "6", "override_build": "9600"}, {}),
            ("windows_server", {"override_product_type": "ServerNT"}, {}),
            ("windows_arm64", {"override_arch": "ARM64"}, {}),
            ("windows_32bit", {"override_is64": "false", "override_arch": "x86"}, {}),
            ("wsl_env", {}, {"WSL_DISTRO_NAME": "Ubuntu-24.04"}),
        )
        for label, overrides, extra_env in cases:
            with (
                self.subTest(case=label),
                tempfile.TemporaryDirectory() as tmp,
            ):
                root = Path(tmp) / "repo"
                empty_bin = Path(tmp) / "empty-bin"
                empty_bin.mkdir()
                _make_repo(root, copy_setup_cli=False)
                script = _patch_script(
                    root,
                    override_os="Win32NT",
                    override_major=overrides.get("override_major", "10"),
                    override_build=overrides.get("override_build", "26200"),
                    override_product_type=overrides.get("override_product_type", "WinNT"),
                    override_arch=overrides.get("override_arch", "AMD64"),
                    override_is64=overrides.get("override_is64", "true"),
                    override_fallbacks=[str(empty_bin)],
                )
                proc = _run_ps1(
                    script,
                    ["--dry-run"],
                    env={"PATH": str(empty_bin), **extra_env},
                )
                self.assertEqual(proc.returncode, 2, (label, proc.stdout, proc.stderr))
                self.assertIn("Unsupported platform", proc.stderr)
                self.assertFalse((root / ".setup").exists())

    def test_microsoft_store_python_alias_is_skipped_and_classified_missing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "repo"
            store_dir = Path(tmp) / "Local" / "Microsoft" / "WindowsApps"
            store_dir.mkdir(parents=True)
            # Create a dummy python.exe stub inside Microsoft\WindowsApps that would fail if executed
            (store_dir / "python.exe").write_bytes(b"NOT-A-VALID-PE")
            (store_dir / "python3.exe").write_bytes(b"NOT-A-VALID-PE")
            _make_repo(root, copy_setup_cli=False)
            script = _patch_script(
                root,
                override_os="Win32NT",
                override_major="10",
                override_build="26200",
                override_product_type="WinNT",
                override_arch="AMD64",
                override_is64="true",
                override_fallbacks=[str(store_dir)],
            )
            proc = _run_ps1(
                script,
                ["--lang", "en", "--dry-run"],
                env={"PATH": str(store_dir)},
            )
            self.assertEqual(proc.returncode, 2, proc.stderr)
            self.assertIn("CLI Python (>=3.13): Missing", proc.stdout)
            self.assertNotIn("could not be verified", proc.stderr)

    def test_non_interactive_refuses_mutation_and_declined_consent_exits_130(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "repo"
            empty_bin = Path(tmp) / "empty-bin"
            empty_bin.mkdir()
            _make_repo(root, copy_setup_cli=False)

            # Non-interactive refusal -> exit 2
            script = _patch_script(
                root,
                override_os="Win32NT",
                override_major="10",
                override_build="26200",
                override_product_type="WinNT",
                override_arch="AMD64",
                override_is64="true",
                override_fallbacks=[str(empty_bin)],
            )
            proc = _run_ps1(script, ["--lang", "en"], env={"PATH": str(empty_bin)})
            self.assertEqual(proc.returncode, 2, proc.stderr)
            self.assertIn("interactive terminal", proc.stderr)
            self.assertFalse((root / ".setup").exists())

            # Interactive with declined plan -> exit 130
            script_declined = _patch_script(
                root,
                override_os="Win32NT",
                override_major="10",
                override_build="26200",
                override_product_type="WinNT",
                override_arch="AMD64",
                override_is64="true",
                override_fallbacks=[str(empty_bin)],
                override_interactive="true",
            )
            proc2 = _run_ps1(
                script_declined,
                ["--lang", "en"],
                env={"PATH": str(empty_bin)},
                stdin_text="n\n",
            )
            self.assertEqual(proc2.returncode, 130, proc2.stderr)
            self.assertIn("Bootstrap plan was declined", proc2.stderr)
            self.assertFalse((root / ".setup").exists())

    def test_unicode_and_spaces_repo_path_works_with_real_base_python(self) -> None:
        base_python = Path(getattr(sys, "_base_executable", sys.executable)).resolve()
        if not base_python.is_file():
            self.skipTest("Base Python executable unavailable")
        with tempfile.TemporaryDirectory(prefix="EmbAId 測試 路徑 ") as tmp:
            root = Path(tmp) / "my repo 目錄"
            _make_repo(root, copy_setup_cli=True)
            script = _patch_script(
                root,
                override_os="Win32NT",
                override_major="10",
                override_build="26200",
                override_product_type="WinNT",
                override_arch="AMD64",
                override_is64="true",
                override_fallbacks=[str(base_python.parent)],
            )
            proc = _run_ps1(
                script,
                ["--lang", "en", "--mode", "quick", "--dry-run"],
                env={"PATH": str(base_python.parent)},
            )
            self.assertEqual(proc.returncode, 2, proc.stderr)
            self.assertIn("Repository: Validated", proc.stdout)
            self.assertIn("CLI Python (>=3.13): Available", proc.stdout)
            self.assertFalse((root / ".setup").exists())

    def test_checksum_mismatch_cleans_temp_dir_and_does_not_publish_uv(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "repo"
            empty_bin = Path(tmp) / "empty-bin"
            empty_bin.mkdir()
            _make_repo(root, copy_setup_cli=False)

            # Fake curl.exe wrapper via a tiny compiled/python-backed script?
            # Use current Python as a fake curl by creating a tiny cmd or ps1? No, ProcessStartInfo runs executables directly,
            # so use cmd.exe / or build a tiny .bat? Actually ProcessStartInfo with UseShellExecute=false runs .exe or .cmd!
            fake_curl = Path(tmp) / "fake-curl.cmd"
            bad_zip = Path(tmp) / "bad-uv.zip"
            with zipfile.ZipFile(bad_zip, "w") as zf:
                zf.writestr("uv.exe", b"tampered-bytes")
            # Copy bad_zip to the path passed after --output
            fake_curl.write_text(
                "@echo off\r\n"
                "setlocal enabledelayedexpansion\r\n"
                ":loop\r\n"
                "if \"%~1\"==\"\" goto done\r\n"
                "if \"%~1\"==\"--output\" (\r\n"
                f"  copy /Y \"{bad_zip}\" \"%~2\" >nul\r\n"
                "  exit /b 0\r\n"
                ")\r\n"
                "shift\r\n"
                "goto loop\r\n"
                ":done\r\n"
                "exit /b 1\r\n",
                encoding="ascii",
            )
            script = _patch_script(
                root,
                override_os="Win32NT",
                override_major="10",
                override_build="26200",
                override_product_type="WinNT",
                override_arch="AMD64",
                override_is64="true",
                override_curl=str(fake_curl),
                override_fallbacks=[str(empty_bin)],
                override_interactive="true",
            )
            proc = _run_ps1(
                script,
                ["--lang", "en"],
                env={"PATH": str(empty_bin)},
                stdin_text="y\ny\ny\ny\n",
            )
            self.assertEqual(proc.returncode, 1, (proc.stdout, proc.stderr))
            self.assertIn("checksum did not match", proc.stderr)
            self.assertFalse((root / ".setup/bootstrap-uv/uv.exe").exists())
            self.assertFalse((root / ".setup").exists())

    def test_mixed_posix_and_windows_cli_venv_is_rejected_without_deletion(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "repo"
            empty_bin = Path(tmp) / "empty-bin"
            empty_bin.mkdir()
            _make_repo(root, copy_setup_cli=False)
            cli_venv = root / "tools/setup_cli/.venv"
            (cli_venv / "Scripts").mkdir(parents=True)
            (cli_venv / "bin").mkdir(parents=True)
            (cli_venv / "Scripts/python.exe").write_bytes(b"MZ")
            (cli_venv / "bin/python").write_text("#!/bin/sh\n", encoding="utf-8")
            script = _patch_script(
                root,
                override_os="Win32NT",
                override_major="10",
                override_build="26200",
                override_product_type="WinNT",
                override_arch="AMD64",
                override_is64="true",
                override_fallbacks=[str(empty_bin)],
            )
            proc = _run_ps1(
                script,
                ["--lang", "en", "--dry-run"],
                env={"PATH": str(empty_bin)},
            )
            self.assertEqual(proc.returncode, 1, (proc.stdout, proc.stderr))
            self.assertIn("mixes POSIX and Windows layouts", proc.stderr)
            # Must not delete the existing venv
            self.assertTrue((cli_venv / "bin/python").is_file())

    def test_py_launcher_discovers_real_python_when_python_not_on_path(self) -> None:
        base_python = Path(getattr(sys, "_base_executable", sys.executable)).resolve()
        if not base_python.is_file():
            self.skipTest("Base Python executable unavailable")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "repo"
            launcher_dir = Path(tmp) / "launcher-bin"
            launcher_dir.mkdir()
            # Provide a fake py.exe? PowerShell's Find-ExecutableInSafePath looks for py.exe.
            # Copy real py.exe if available on Windows, otherwise skip.
            real_py = shutil.which("py.exe")
            if not real_py:
                self.skipTest("Windows Python Launcher py.exe not installed")
            shutil.copyfile(real_py, launcher_dir / "py.exe")
            _make_repo(root, copy_setup_cli=True)
            script = _patch_script(
                root,
                override_os="Win32NT",
                override_major="10",
                override_build="26200",
                override_product_type="WinNT",
                override_arch="AMD64",
                override_is64="true",
                override_fallbacks=[str(launcher_dir)],
            )
            proc = _run_ps1(
                script,
                ["--lang", "en", "--dry-run"],
                env={"PATH": str(launcher_dir)},
            )
            self.assertEqual(proc.returncode, 2, (proc.stdout, proc.stderr))
            self.assertIn("CLI Python (>=3.13): Available", proc.stdout)
            self.assertIn("Repository: Validated", proc.stdout)


if __name__ == "__main__":
    unittest.main()
