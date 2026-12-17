"""Per-run paths and child process environment for setup operations."""

from __future__ import annotations

import os
import stat
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path

from setup_cli.installation.models import ExecutionContextUpdate

BOOTSTRAP_API_BASE_PYTHON_ENV = "EMBAID_SETUP_API_BASE_PYTHON"
BOOTSTRAP_API_BASE_PYTHON_IDENTITY_ENV = "EMBAID_SETUP_API_BASE_PYTHON_IDENTITY"


def _anchor(path: Path, root: Path) -> Path:
    candidate = path if path.is_absolute() else root / path
    # Keep executable shims and symlinks intact; Path.resolve() would dereference them.
    return Path(os.path.abspath(os.fspath(candidate)))


def _is_reparse_or_symlink(info: os.stat_result) -> bool:
    if stat.S_ISLNK(info.st_mode):
        return True
    if os.name == "nt":
        attrs = getattr(info, "st_file_attributes", 0)
        if attrs & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400):
            return True
    return False


def is_pnpm_javascript_entrypoint(executable: Path | None) -> bool:
    """Accept only pnpm entrypoints that can run under the selected Node.js."""
    if executable is None or not executable.is_file():
        return False
    try:
        target = executable.resolve(strict=True)
        with target.open("rb") as source:
            first_line = source.readline(512).decode("utf-8", errors="ignore")
        return target.suffix.casefold() in {".js", ".cjs", ".mjs"} or (
            first_line.startswith("#!") and "node" in first_line.casefold()
        )
    except OSError:
        return False


def discover_repository_uv(repo_root: Path) -> Path | None:
    """Discover a verified repository-local uv executable, without mutation."""
    root = Path(os.path.abspath(os.fspath(repo_root)))
    setup = root / ".setup"
    try:
        setup_info = setup.lstat()
    except FileNotFoundError:
        return None
    if not stat.S_ISDIR(setup_info.st_mode) or _is_reparse_or_symlink(setup_info):
        return None
    binary_names = ("uv.exe", "uv") if os.name == "nt" else ("uv",)
    candidates: list[tuple[tuple[Path, ...], Path]] = []
    for name in binary_names:
        candidates.append(((setup / "bootstrap-uv",), setup / "bootstrap-uv" / name))
        candidates.append(
            (
                (setup / "runtimes", setup / "runtimes" / "uv"),
                setup / "runtimes" / "uv" / name,
            )
        )
    for directories, executable in candidates:
        runtime = directories[-1]
        valid = True
        for directory in directories:
            try:
                info = directory.lstat()
            except FileNotFoundError:
                valid = False
                break
            if not stat.S_ISDIR(info.st_mode) or _is_reparse_or_symlink(info):
                valid = False
                break
        if not valid:
            continue
        try:
            info = executable.lstat()
        except FileNotFoundError:
            continue
        if (
            not stat.S_ISREG(info.st_mode)
            or _is_reparse_or_symlink(info)
            or not os.access(executable, os.X_OK)
        ):
            continue
        try:
            executable.resolve(strict=True).relative_to(runtime.resolve(strict=True))
        except (OSError, ValueError):
            continue
        return executable
    return None


def _discover_repository_runtime_binary(
    repo_root: Path,
    runtime_name: str,
    relative_candidates: tuple[tuple[str, ...], ...],
) -> Path | None:
    """Find a verified repository-local `<repo>/.setup/runtimes/<name>/...` binary."""
    root = Path(os.path.abspath(os.fspath(repo_root)))
    runtime = root / ".setup" / "runtimes" / runtime_name
    base_directories = (
        root / ".setup",
        root / ".setup" / "runtimes",
        runtime,
    )
    for directory in base_directories:
        try:
            info = directory.lstat()
        except FileNotFoundError:
            return None
        if not stat.S_ISDIR(info.st_mode) or _is_reparse_or_symlink(info):
            raise ValueError(
                f"repository-local {runtime_name} runtime directory is unsafe"
            )
    for relative_parts in relative_candidates:
        current = runtime
        subdir_missing = False
        for part in relative_parts[:-1]:
            current = current / part
            try:
                info = current.lstat()
            except FileNotFoundError:
                subdir_missing = True
                break
            if not stat.S_ISDIR(info.st_mode) or _is_reparse_or_symlink(info):
                raise ValueError(
                    f"repository-local {runtime_name} runtime directory is unsafe"
                )
        if subdir_missing:
            continue
        executable = current / relative_parts[-1]
        try:
            info = executable.lstat()
        except FileNotFoundError:
            continue
        if not (stat.S_ISREG(info.st_mode) or stat.S_ISLNK(info.st_mode)):
            raise ValueError(
                f"repository-local {runtime_name} executable has an invalid file type"
            )
        if os.name == "nt" and _is_reparse_or_symlink(info):
            raise ValueError(
                f"repository-local {runtime_name} executable is unsafe"
            )
        try:
            target = executable.resolve(strict=True)
            target.relative_to(runtime.resolve(strict=True))
            target_info = target.stat()
        except (OSError, ValueError) as error:
            raise ValueError(
                f"repository-local {runtime_name} executable is unsafe"
            ) from error
        if not stat.S_ISREG(target_info.st_mode):
            raise ValueError(
                f"repository-local {runtime_name} executable is not a regular file"
            )
        if not os.access(executable, os.X_OK):
            raise ValueError(
                f"repository-local {runtime_name} executable is not executable"
            )
        return Path(os.path.abspath(os.fspath(executable)))
    return None


def discover_repository_node(repo_root: Path) -> Path | None:
    """Find a safe Wizard-local Node.js executable without changing the repository."""
    candidates: tuple[tuple[str, ...], ...] = (
        (("node.exe",), ("bin", "node.exe"), ("bin", "node"))
        if os.name == "nt"
        else (("bin", "node"),)
    )
    return _discover_repository_runtime_binary(repo_root, "node", candidates)


def discover_repository_ollama(repo_root: Path) -> Path | None:
    """Find a safe Wizard-local Ollama executable without changing the repository."""
    candidates: tuple[tuple[str, ...], ...] = (
        (("ollama.exe",), ("bin", "ollama.exe"), ("bin", "ollama"))
        if os.name == "nt"
        else (("bin", "ollama"),)
    )
    return _discover_repository_runtime_binary(repo_root, "ollama", candidates)


def discover_repository_pnpm(repo_root: Path) -> Path | None:
    """Find a safe Wizard-local pnpm executable without changing the repository."""
    root = Path(os.path.abspath(os.fspath(repo_root)))
    runtime = root / ".setup" / "runtimes" / "pnpm"
    base_directories = (
        root / ".setup",
        root / ".setup" / "runtimes",
        runtime,
        runtime / "node_modules",
    )
    for directory in base_directories:
        try:
            info = directory.lstat()
        except FileNotFoundError:
            return None
        if not stat.S_ISDIR(info.st_mode) or _is_reparse_or_symlink(info):
            raise ValueError("repository-local pnpm runtime directory is unsafe")

    candidate_specs: tuple[tuple[tuple[Path, ...], Path], ...] = (
        (
            (
                (runtime / "node_modules" / "pnpm", runtime / "node_modules" / "pnpm" / "bin"),
                runtime / "node_modules" / "pnpm" / "bin" / "pnpm.cjs",
            ),
            (
                (runtime / "node_modules" / ".bin",),
                runtime / "node_modules" / ".bin" / "pnpm",
            ),
        )
        if os.name == "nt"
        else (
            (
                (runtime / "node_modules" / ".bin",),
                runtime / "node_modules" / ".bin" / "pnpm",
            ),
        )
    )
    for subdirs, executable in candidate_specs:
        missing = False
        for directory in subdirs:
            try:
                info = directory.lstat()
            except FileNotFoundError:
                missing = True
                break
            if not stat.S_ISDIR(info.st_mode) or _is_reparse_or_symlink(info):
                raise ValueError("repository-local pnpm runtime directory is unsafe")
        if missing:
            continue
        try:
            info = executable.lstat()
        except FileNotFoundError:
            continue
        if not (stat.S_ISREG(info.st_mode) or stat.S_ISLNK(info.st_mode)):
            raise ValueError("repository-local pnpm executable has an invalid file type")
        try:
            target = executable.resolve(strict=True)
            target.relative_to(runtime.resolve(strict=True))
            target_info = target.stat()
        except (OSError, ValueError) as error:
            raise ValueError("repository-local pnpm executable is unsafe") from error
        if not stat.S_ISREG(target_info.st_mode):
            raise ValueError("repository-local pnpm executable is not a regular file")
        if os.name == "posix" and not os.access(executable, os.X_OK):
            raise ValueError("repository-local pnpm executable is not executable")
        if not is_pnpm_javascript_entrypoint(executable):
            raise ValueError(
                "repository-local pnpm entrypoint is not a recognized Node.js script"
            )
        # Preserve the entrypoint/shim path instead of returning its resolved target.
        return Path(os.path.abspath(os.fspath(executable)))
    return None


@dataclass(frozen=True)
class ExecutionContext:
    """Resolved tool selection without mutating process environment or CWD.

    Relative paths are interpreted relative to ``repo_root``. Selected tool
    directories precede explicit ``path_entries``; inherited PATH entries are
    retained last. API virtual environment identity is explicit so Doctor can
    inspect that environment rather than guessing from whichever Python is on PATH.

    An explicitly selected executable controls direct invocations. PATH ordering
    is only a best-effort environment for subprocesses launched by that tool;
    it cannot guarantee which transitive executable a tool will select when
    multiple tool versions or embedded paths are present. Runtime isolation and
    cross-tool conflict management are deferred to a later setup phase.
    """

    repo_root: Path = field(repr=False)
    node_path: Path | None = field(default=None, repr=False)
    pnpm_path: Path | None = field(default=None, repr=False)
    uv_path: Path | None = field(default=None, repr=False)
    api_base_python_path: Path | None = field(default=None, repr=False)
    api_base_python_identity: str | None = field(default=None, repr=False)
    api_python_path: Path | None = field(default=None, repr=False)
    ollama_path: Path | None = field(default=None, repr=False)
    path_entries: tuple[Path, ...] = field(default=(), repr=False)
    api_venv_path: Path | None = field(default=None, repr=False)

    def __post_init__(self) -> None:
        root = Path(os.path.abspath(os.fspath(self.repo_root)))
        object.__setattr__(self, "repo_root", root)
        if self.api_base_python_path is None:
            handoff = os.environ.get(BOOTSTRAP_API_BASE_PYTHON_ENV)
            if handoff:
                object.__setattr__(self, "api_base_python_path", Path(handoff))
                object.__setattr__(
                    self,
                    "api_base_python_identity",
                    os.environ.get(BOOTSTRAP_API_BASE_PYTHON_IDENTITY_ENV, ""),
                )
        if self.uv_path is None:
            local_uv = discover_repository_uv(root)
            if local_uv is not None:
                object.__setattr__(self, "uv_path", local_uv)
        for name in (
            "node_path",
            "pnpm_path",
            "uv_path",
            "api_base_python_path",
            "api_python_path",
            "ollama_path",
            "api_venv_path",
        ):
            value = getattr(self, name)
            if value is not None:
                object.__setattr__(self, name, _anchor(Path(value), root))
        object.__setattr__(
            self,
            "path_entries",
            tuple(_anchor(Path(item), root) for item in self.path_entries),
        )

    def subprocess_environment(
        self, base_environment: Mapping[str, str] | None = None
    ) -> dict[str, str]:
        """Return a fresh child mapping; never alter the caller or ``os.environ``."""
        source = os.environ if base_environment is None else base_environment
        result = dict(source)
        result.pop(BOOTSTRAP_API_BASE_PYTHON_ENV, None)
        result.pop(BOOTSTRAP_API_BASE_PYTHON_IDENTITY_ENV, None)
        path_key = next((key for key in result if key.lower() == "path"), "PATH")
        inherited = result.get(path_key, "")
        selected = (
            self.node_path,
            self.pnpm_path,
            self.uv_path,
            self.api_python_path,
            self.ollama_path,
        )
        candidates = [path.parent for path in selected if path is not None]
        candidates.extend(self.path_entries)
        candidates.extend(Path(item) for item in inherited.split(os.pathsep) if item)

        unique: list[str] = []
        seen: set[str] = set()
        for item in candidates:
            value = os.path.abspath(os.fspath(item))
            key = os.path.normcase(os.path.normpath(value))
            if key not in seen:
                seen.add(key)
                unique.append(value)
        result[path_key] = os.pathsep.join(unique)
        return result

    def with_update(self, update: ExecutionContextUpdate) -> ExecutionContext:
        """Return a new context after checking an action-scoped executable handoff."""
        if not isinstance(update, ExecutionContextUpdate):
            raise TypeError("update must be an ExecutionContextUpdate")
        executable = update.executable
        if not executable.is_file() or not os.access(executable, os.X_OK):
            raise ValueError("updated executable is unavailable")
        field_name = {
            "node": "node_path",
            "pnpm": "pnpm_path",
            "uv": "uv_path",
            "api_python": "api_python_path",
            "ollama": "ollama_path",
        }[update.tool]
        changes = {field_name: executable}
        if update.api_venv_path is not None:
            expected_venv = self.repo_root / "apps" / "api" / ".venv"
            venv = _anchor(update.api_venv_path, self.repo_root)
            if venv != expected_venv or not venv.is_dir():
                raise ValueError("updated API venv is not the target repository venv")
            # Keep the Doctor's recognized Unix/Windows layout and venv identity
            # checks as the single selection contract.
            from setup_cli.deployments.local import _api_venv_python

            if _api_venv_python(self.repo_root, executable, venv) != executable:
                raise ValueError("updated interpreter is not the target API venv")
            changes["api_venv_path"] = venv
        return replace(self, **changes)
