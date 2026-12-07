"""Per-run paths and child process environment for setup operations."""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path


def _anchor(path: Path, root: Path) -> Path:
    candidate = path if path.is_absolute() else root / path
    # Keep executable shims and symlinks intact; Path.resolve() would dereference them.
    return Path(os.path.abspath(os.fspath(candidate)))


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
    api_python_path: Path | None = field(default=None, repr=False)
    ollama_path: Path | None = field(default=None, repr=False)
    path_entries: tuple[Path, ...] = field(default=(), repr=False)
    api_venv_path: Path | None = field(default=None, repr=False)

    def __post_init__(self) -> None:
        root = Path(os.path.abspath(os.fspath(self.repo_root)))
        object.__setattr__(self, "repo_root", root)
        for name in (
            "node_path",
            "pnpm_path",
            "uv_path",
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
