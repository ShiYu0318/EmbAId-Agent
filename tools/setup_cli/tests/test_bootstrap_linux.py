from __future__ import annotations

import hashlib
import io
import json
import os
import shlex
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path

POSIX_LINUX_BOOTSTRAP_AVAILABLE = (
    sys.platform == "linux" and Path("/bin/bash").is_file()
)
REPOSITORY_ROOT = Path(__file__).resolve().parents[3]
SCRIPT = REPOSITORY_ROOT / "tools" / "setup_cli" / "setup.sh"
BOOTSTRAP_SCRIPT = REPOSITORY_ROOT / "tools" / "setup_cli" / "bootstrap.sh"


def _make_repo(root: Path) -> None:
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
    # Bootstrap rejects symlinked target package directories; use a real fixture.
    src_pkg = REPOSITORY_ROOT / "tools/setup_cli/setup_cli"
    dst_pkg = root / "tools/setup_cli/setup_cli"
    shutil.copytree(src_pkg, dst_pkg)
    (root / "tools/setup_cli/setup.sh").write_text(
        SCRIPT.read_text(encoding="utf-8"), encoding="utf-8"
    )
    (root / "tools/setup_cli/bootstrap.sh").write_text(
        BOOTSTRAP_SCRIPT.read_text(encoding="utf-8"), encoding="utf-8"
    )


def _patch_linux_host(
    root: Path,
    *,
    os_name: str = "Linux",
    arch: str = "x86_64",
    kernel: str = "6.8.0-generic",
    os_release: str = 'ID=ubuntu\nVERSION_ID="24.04"\n',
    proc_version: str = "Linux version 6.8.0-generic (gcc)\n",
    isolate_path_dir: Path | None = None,
) -> Path:
    meta_dir = root.parent / "host-meta"
    meta_dir.mkdir(exist_ok=True)
    fake_uname = meta_dir / "uname"
    fake_uname.write_text(
        "#!/bin/sh\n"
        'case "$1" in\n'
        f'  -s) printf "%s\\n" {shlex.quote(os_name)} ;;\n'
        f'  -m) printf "%s\\n" {shlex.quote(arch)} ;;\n'
        f'  -r) printf "%s\\n" {shlex.quote(kernel)} ;;\n'
        "  *) exit 2 ;;\n"
        "esac\n",
        encoding="utf-8",
    )
    fake_uname.chmod(0o755)
    os_release_file = meta_dir / "os-release"
    os_release_file.write_text(os_release, encoding="utf-8")
    proc_version_file = meta_dir / "proc-version"
    proc_version_file.write_text(proc_version, encoding="utf-8")

    script = root / "tools/setup_cli/bootstrap.sh"
    source = script.read_text(encoding="utf-8")
    substitutions = (
        ("/usr/bin/uname", shlex.quote(str(fake_uname))),
        (
            'LINUX_OS_RELEASE_PATH="/etc/os-release"',
            f"LINUX_OS_RELEASE_PATH={shlex.quote(str(os_release_file))}",
        ),
        (
            'LINUX_PROC_VERSION_PATH="/proc/version"',
            f"LINUX_PROC_VERSION_PATH={shlex.quote(str(proc_version_file))}",
        ),
    )
    for original, replacement in substitutions:
        if original not in source:
            raise AssertionError(
                f"Linux bootstrap fixture substitution missed: {original}"
            )
        source = source.replace(original, replacement)
    if isolate_path_dir is not None:
        original = "for path_entry in /usr/local/bin /usr/bin /bin /usr/sbin /sbin; do"
        if original not in source:
            raise AssertionError("Linux PATH fixture substitution missed")
        source = source.replace(
            original, f"for path_entry in {shlex.quote(str(isolate_path_dir))}; do"
        )
    script.write_text(source, encoding="utf-8")
    return root / "tools/setup_cli/setup.sh"


@unittest.skipUnless(POSIX_LINUX_BOOTSTRAP_AVAILABLE, "Requires native Linux bash")
class LinuxBootstrapScriptTests(unittest.TestCase):
    def test_help_mentions_supported_linux_and_no_sudo(self) -> None:
        proc = subprocess.run(
            ["/bin/bash", str(SCRIPT), "--help"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )
        self.assertEqual(proc.returncode, 0)
        self.assertIn("Debian 12/13", proc.stdout)
        self.assertIn("Ubuntu 22.04/24.04 LTS", proc.stdout)
        self.assertIn("sudo", proc.stdout)

    def test_linux_launcher_is_rejected_without_mutation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            root = base / "repo"
            _make_repo(root)
            _patch_linux_host(root)
            bootstrap = root / "tools/setup_cli/bootstrap.sh"
            proc = subprocess.run(
                ["/bin/bash", str(bootstrap), "launcher", "--lang", "en"],
                cwd=base,
                env={"PATH": "/usr/bin:/bin", "HOME": str(base)},
                capture_output=True,
                text=True,
                encoding="utf-8",
                check=False,
            )
            self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
            self.assertIn(
                "Interactive Launcher supports macOS Apple Silicon only", proc.stderr
            )
            self.assertFalse((root / ".setup").exists())
            self.assertNotIn("Downloading pinned uv", proc.stdout)

    def test_supported_linux_distros_pass_dry_run_preflight(self) -> None:
        for distro_id, version_id in (
            ("debian", "12"),
            ("debian", "13"),
            ("ubuntu", "22.04"),
            ("ubuntu", "24.04"),
        ):
            with self.subTest(distro=distro_id, version=version_id):
                with tempfile.TemporaryDirectory() as tmp:
                    base = Path(tmp)
                    root = base / "repo"
                    empty_bin = base / "empty-bin"
                    empty_bin.mkdir()
                    _make_repo(root)
                    script = _patch_linux_host(
                        root,
                        os_release=f'ID={distro_id}\nVERSION_ID="{version_id}"\n',
                        isolate_path_dir=empty_bin,
                    )
                    env = {
                        "PATH": str(empty_bin),
                        "HOME": str(base),
                    }
                    proc = subprocess.run(
                        ["/bin/bash", str(script), "--lang", "en", "--dry-run"],
                        cwd=base,
                        env=env,
                        capture_output=True,
                        text=True,
                        encoding="utf-8",
                        check=False,
                    )
                    self.assertEqual(proc.returncode, 2, proc.stderr)
                    self.assertIn(
                        f"Bootstrap preflight (Linux ({distro_id} {version_id}, x86_64))",
                        proc.stdout,
                    )
                    self.assertIn("Astral Linux x86_64 release", proc.stdout)
                    self.assertIn("no sudo is used", proc.stdout)
                    self.assertNotIn("Homebrew", proc.stdout)
                    self.assertFalse((root / ".setup").exists())

    def test_unsupported_linux_distros_wsl_and_arch_fail_closed(self) -> None:
        cases = [
            ("fedora", {"os_release": 'ID=fedora\nVERSION_ID="41"\n'}),
            ("ubuntu_non_lts", {"os_release": 'ID=ubuntu\nVERSION_ID="23.10"\n'}),
            ("debian_old", {"os_release": 'ID=debian\nVERSION_ID="11"\n'}),
            ("arm64", {"arch": "aarch64"}),
            ("wsl_kernel", {"kernel": "5.15.153.1-microsoft-standard-WSL2"}),
            (
                "wsl_proc",
                {"proc_version": "Linux version 5.15.0 (Microsoft@Microsoft.com)\n"},
            ),
        ]
        for label, kwargs in cases:
            with self.subTest(case=label):
                with tempfile.TemporaryDirectory() as tmp:
                    base = Path(tmp)
                    root = base / "repo"
                    _make_repo(root)
                    script = _patch_linux_host(root, **kwargs)
                    proc = subprocess.run(
                        ["/bin/bash", str(script), "--lang", "en", "--dry-run"],
                        cwd=base,
                        env={"PATH": "/usr/bin:/bin", "HOME": str(base)},
                        capture_output=True,
                        text=True,
                        encoding="utf-8",
                        check=False,
                    )
                    self.assertEqual(proc.returncode, 2)
                    self.assertIn("Unsupported platform", proc.stderr)
                    self.assertFalse((root / ".setup").exists())

    def test_wsl_env_variable_rejects_linux_bootstrap(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            root = base / "repo"
            _make_repo(root)
            script = _patch_linux_host(root)
            proc = subprocess.run(
                ["/bin/bash", str(script), "--lang", "zh-TW", "--dry-run"],
                cwd=base,
                env={
                    "PATH": "/usr/bin:/bin",
                    "HOME": str(base),
                    "WSL_DISTRO_NAME": "Ubuntu-24.04",
                },
                capture_output=True,
                text=True,
                encoding="utf-8",
                check=False,
            )
            self.assertEqual(proc.returncode, 2)
            self.assertIn("平台不支援", proc.stderr)
            self.assertFalse((root / ".setup").exists())

    def test_old_system_python_is_classified_incompatible_without_apple_shim(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            root = base / "repo"
            fake_bin = base / "bin"
            fake_bin.mkdir()
            _make_repo(root)
            # Synthetic system python3 reporting 3.12.3 on Linux x86_64
            fake_py = fake_bin / "python3"
            fake_py.write_text(
                "#!/bin/sh\n"
                "echo '3.12.3'\n"
                f"echo {shlex.quote(str(fake_py.resolve()))}\n"
                "echo '/usr'\n"
                "echo '/usr'\n"
                "echo 'x86_64/64bit'\n"
                "echo '__EMBAID_PYTHON_PROBE_END__'\n",
                encoding="utf-8",
            )
            fake_py.chmod(0o755)
            script = _patch_linux_host(root, isolate_path_dir=fake_bin)
            proc = subprocess.run(
                ["/bin/bash", str(script), "--lang", "en", "--dry-run"],
                cwd=base,
                env={"PATH": str(fake_bin), "HOME": str(base)},
                capture_output=True,
                text=True,
                encoding="utf-8",
                check=False,
            )
            self.assertEqual(proc.returncode, 2)
            self.assertIn("CLI Python (>=3.13): Incompatible", proc.stdout)
            self.assertIn("Download CPython 3.13 with uv into .setup/python/", proc.stdout)

    def test_linux_non_tty_refuses_mutation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            root = base / "repo"
            empty_bin = base / "empty-bin"
            empty_bin.mkdir()
            _make_repo(root)
            script = _patch_linux_host(root, isolate_path_dir=empty_bin)
            proc = subprocess.run(
                ["/bin/bash", str(script), "--lang", "en", "--mode", "quick"],
                cwd=base,
                env={"PATH": str(empty_bin), "HOME": str(base)},
                capture_output=True,
                text=True,
                encoding="utf-8",
                check=False,
            )
            self.assertEqual(proc.returncode, 2)
            self.assertIn("interactive terminal", proc.stderr)
            self.assertFalse((root / ".setup").exists())

    def test_linux_bootstrap_downloads_verified_uv_and_hands_off_identity(self) -> None:
        import pty

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            root = base / "repo"
            fake_bin = base / "bin"
            fake_bin.mkdir()
            _make_repo(root)

            handoff_log = base / "handoff.json"
            cli_venv = root / "tools/setup_cli/.venv"
            managed_py_dir = root / ".setup/python/cpython-3.13.2/bin"

            # Build a real Linux uv tarball with fake uv executable
            archive = base / "uv-x86_64-unknown-linux-gnu.tar.gz"
            uv_script = (
                "#!/bin/sh\n"
                'case "$*" in\n'
                "  --version) echo 'uv 0.13.13' ;;\n"
                "  'sync --help') echo '--locked --no-python-downloads --no-config --python' ;;\n"
                "  'python find --help') echo '--managed-python --no-python-downloads --no-config' ;;\n"
                "  'python install --help') echo '--no-config' ;;\n"
                "  'python install 3.13 --no-config')\n"
                f"    mkdir -p {shlex.quote(str(managed_py_dir))}\n"
                f"    ln -sf {shlex.quote(sys.executable)} {shlex.quote(str(managed_py_dir / 'python3.13'))}\n"
                f"    cp {shlex.quote(sys.executable)} {shlex.quote(str(managed_py_dir / 'python3.13.real'))} 2>/dev/null || true\n"
                "    ;;\n"
                "  'python find --managed-python --no-project 3.13 --no-python-downloads --no-config')\n"
                f"    if [ -x {shlex.quote(str(managed_py_dir / 'python3.13'))} ]; then\n"
                f"      echo {shlex.quote(str(managed_py_dir / 'python3.13'))}\n"
                "    else\n"
                "      echo 'No interpreter found for Python 3.13' >&2; exit 1\n"
                "    fi\n"
                "    ;;\n"
                "  sync*)\n"
                f"    {shlex.quote(sys.executable)} -m venv --copies {shlex.quote(str(cli_venv))}\n"
                "    ;;\n"
                "  *) exit 90 ;;\n"
                "esac\n"
            ).encode("utf-8")

            # Use a cleaner managed python wrapper that doesn't copy huge binaries:
            # Put a real symlink to current host python? No, Python's realpath must be
            # inside .setup/python AND sys.prefix == sys.base_prefix!
            # So instead use a real host python on PATH for this integration test
            # and verify uv download + checksum + tar + locked sync + handoff!
            base_py = Path(getattr(sys, "_base_executable", sys.executable)).resolve()
            uv_script = (
                "#!/bin/sh\n"
                'case "$*" in\n'
                "  --version) echo 'uv 0.13.13' ;;\n"
                "  'sync --help') echo '--locked --no-python-downloads --no-config --python' ;;\n"
                "  'python find --help') echo '--managed-python --no-python-downloads --no-config' ;;\n"
                "  'python install --help') echo '--no-config' ;;\n"
                "  sync*)\n"
                f"    /bin/mkdir -p {shlex.quote(str(cli_venv / 'bin'))} {shlex.quote(str(cli_venv / 'lib/python3.13/site-packages'))}\n"
                f"    printf 'home = %s\\n' {shlex.quote(str(base_py.parent))} > {shlex.quote(str(cli_venv / 'pyvenv.cfg'))}\n"
                f"    /bin/cat > {shlex.quote(str(cli_venv / 'bin/python'))} <<'PYEOF'\n"
                "#!/bin/sh\n"
                'case "$*" in\n'
                "  *sysconfig*)\n"
                f"    echo {shlex.quote(str(cli_venv / 'lib/python3.13/site-packages'))}\n"
                "    ;;\n"
                "  *wrong_prefix*)\n"
                "    echo 'valid'\n"
                "    ;;\n"
                "  *cli_bootstrap_ready*)\n"
                "    echo 'ready'\n"
                "    ;;\n"
                "  *setup_cli.wizard*)\n"
                f"    printf '%s|%s|%s\\n' \"$EMBAID_SETUP_API_BASE_PYTHON\" \"$EMBAID_SETUP_API_BASE_PYTHON_IDENTITY\" \"$PATH\" > {shlex.quote(str(handoff_log))}\n"
                "    exit 0\n"
                "    ;;\n"
                "  *) exit 0 ;;\n"
                "esac\n"
                "PYEOF\n"
                f"    /bin/chmod 755 {shlex.quote(str(cli_venv / 'bin/python'))}\n"
                "    ;;\n"
                "  *) exit 90 ;;\n"
                "esac\n"
            ).encode("utf-8")
            with tarfile.open(archive, "w:gz") as tf:
                di = tarfile.TarInfo("uv-x86_64-unknown-linux-gnu")
                di.type = tarfile.DIRTYPE
                di.mode = 0o755
                tf.addfile(di)
                fi = tarfile.TarInfo("uv-x86_64-unknown-linux-gnu/uv")
                fi.size = len(uv_script)
                fi.mode = 0o755
                tf.addfile(fi, io.BytesIO(uv_script))
            checksum = hashlib.sha256(archive.read_bytes()).hexdigest()

            fake_curl = base / "curl"
            fake_curl.write_text(
                "#!/bin/sh\n"
                'output=""\n'
                'while [ "$#" -gt 0 ]; do\n'
                '  if [ "$1" = "--output" ]; then output=$2; shift 2; else shift; fi\n'
                "done\n"
                f'/bin/cp {shlex.quote(str(archive))} "$output"\n',
                encoding="utf-8",
            )
            fake_curl.chmod(0o755)

            # Expose current host >=3.13 base python in fake_bin
            (fake_bin / "python3.13").symlink_to(base_py)
            script = _patch_linux_host(root, isolate_path_dir=fake_bin)
            implementation = root / "tools/setup_cli/bootstrap.sh"
            source = implementation.read_text(encoding="utf-8")
            original_checksum = 'LINUX_UV_BOOTSTRAP_SHA256="f5721ccf97321af0b405ca7d615a830a332848e3dfb293bcd93e95c829ab37a9"'
            if original_checksum not in source or "/usr/bin/curl" not in source:
                raise AssertionError(
                    "Linux checksum/download fixture substitution missed"
                )
            source = source.replace(
                original_checksum, f'LINUX_UV_BOOTSTRAP_SHA256="{checksum}"'
            )
            source = source.replace("/usr/bin/curl", shlex.quote(str(fake_curl)))
            implementation.write_text(source, encoding="utf-8")

            master, slave = pty.openpty()
            try:
                proc = subprocess.Popen(
                    ["/bin/bash", str(script), "--lang", "en", "--mode", "quick"],
                    cwd=base,
                    env={"PATH": str(fake_bin), "HOME": str(base)},
                    stdin=slave,
                    stdout=slave,
                    stderr=slave,
                    close_fds=True,
                )
                os.close(slave)
                # Approve plan, uv download, and CLI sync
                os.write(master, b"y\ny\ny\n")
                output = bytearray()
                while True:
                    try:
                        chunk = os.read(master, 4096)
                        if not chunk:
                            break
                        output.extend(chunk)
                    except OSError:
                        break
                code = proc.wait(timeout=20)
            finally:
                os.close(master)

            self.assertEqual(code, 0, output.decode("utf-8", errors="replace"))
            self.assertTrue((root / ".setup/bootstrap-uv/uv").is_file())
            # Staging temp directory must be removed before handoff
            self.assertEqual(
                list((root / ".setup").glob(".bootstrap-uv-download.*")), []
            )
            self.assertTrue(handoff_log.is_file())
            handoff_text = handoff_log.read_text(encoding="utf-8")
            self.assertIn(str(base_py), handoff_text)
            self.assertIn(str(root / ".setup/bootstrap-uv"), handoff_text)
            # Verify the GNU stat identity handed off by setup.sh passes Doctor's _base_python_check!
            parts = handoff_text.strip().split("|")
            self.assertEqual(len(parts), 3)
            handed_python, handed_identity = Path(parts[0]), parts[1]
            from setup_cli.core.models import Status
            from setup_cli.deployments.local import _base_python_check

            check = _base_python_check(
                root, "3.13", {"PATH": str(fake_bin)}, handed_python, handed_identity
            )
            self.assertEqual(check.status, Status.PASS)

    def test_linux_bootstrap_checksum_mismatch_cleans_tmp_and_does_not_publish(self) -> None:
        import pty

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            root = base / "repo"
            fake_bin = base / "bin"
            fake_bin.mkdir()
            _make_repo(root)

            bad_archive = base / "bad.tar.gz"
            bad_archive.write_bytes(b"corrupted-payload")
            fake_curl = base / "curl"
            fake_curl.write_text(
                "#!/bin/sh\n"
                'output=""\n'
                'while [ "$#" -gt 0 ]; do\n'
                '  if [ "$1" = "--output" ]; then output=$2; shift 2; else shift; fi\n'
                "done\n"
                f'/bin/cp {shlex.quote(str(bad_archive))} "$output"\n',
                encoding="utf-8",
            )
            fake_curl.chmod(0o755)
            base_py = Path(getattr(sys, "_base_executable", sys.executable)).resolve()
            (fake_bin / "python3.13").symlink_to(base_py)
            script = _patch_linux_host(root, isolate_path_dir=fake_bin)
            implementation = root / "tools/setup_cli/bootstrap.sh"
            source = implementation.read_text(encoding="utf-8")
            if "/usr/bin/curl" not in source:
                raise AssertionError("Linux fake download substitution missed")
            source = source.replace("/usr/bin/curl", shlex.quote(str(fake_curl)))
            implementation.write_text(source, encoding="utf-8")

            master, slave = pty.openpty()
            try:
                proc = subprocess.Popen(
                    ["/bin/bash", str(script), "--lang", "en", "--mode", "quick"],
                    cwd=base,
                    env={"PATH": str(fake_bin), "HOME": str(base)},
                    stdin=slave,
                    stdout=slave,
                    stderr=slave,
                    close_fds=True,
                )
                os.close(slave)
                os.write(master, b"y\ny\ny\n")
                output = bytearray()
                while True:
                    try:
                        chunk = os.read(master, 4096)
                        if not chunk:
                            break
                        output.extend(chunk)
                    except OSError:
                        break
                code = proc.wait(timeout=20)
            finally:
                os.close(master)

            self.assertEqual(code, 1)
            self.assertIn("checksum did not match", output.decode("utf-8", errors="replace"))
            self.assertFalse((root / ".setup/bootstrap-uv").exists())
            self.assertEqual(list((root / ".setup").glob(".bootstrap-uv-download.*")), [])

    def test_linux_bootstrap_declined_plan_exits_130_without_mutation(self) -> None:
        import pty

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            root = base / "repo"
            empty_bin = base / "empty-bin"
            empty_bin.mkdir()
            _make_repo(root)
            script = _patch_linux_host(root, isolate_path_dir=empty_bin)

            master, slave = pty.openpty()
            try:
                proc = subprocess.Popen(
                    ["/bin/bash", str(script), "--lang", "en", "--mode", "quick"],
                    cwd=base,
                    env={"PATH": str(empty_bin), "HOME": str(base)},
                    stdin=slave,
                    stdout=slave,
                    stderr=slave,
                    close_fds=True,
                )
                os.close(slave)
                os.write(master, b"n\n")
                output = bytearray()
                while True:
                    try:
                        chunk = os.read(master, 4096)
                        if not chunk:
                            break
                        output.extend(chunk)
                    except OSError:
                        break
                code = proc.wait(timeout=20)
            finally:
                os.close(master)

            self.assertEqual(code, 130)
            self.assertFalse((root / ".setup").exists())


if __name__ == "__main__":
    unittest.main()
