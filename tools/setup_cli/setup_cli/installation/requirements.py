"""Read the repository's deliberately narrow tool-version declarations."""

from __future__ import annotations

import json
import re
import tomllib
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class RepositoryRequirements:
    node: str
    pnpm: str
    python: str
    preferred_node: str | None


def read_repository_requirements(root: Path) -> RepositoryRequirements:
    """Parse the supported package.json, .nvmrc, and PEP 621 declarations."""
    package = json.loads((root / "package.json").read_text(encoding="utf-8"))
    if not isinstance(package, dict):
        raise TypeError("package.json must contain an object")
    engines = package.get("engines")
    node = engines.get("node") if isinstance(engines, dict) else None
    manager = package.get("packageManager")
    pyproject = tomllib.loads(
        (root / "apps/api/pyproject.toml").read_text(encoding="utf-8")
    )
    project = pyproject.get("project")
    python = project.get("requires-python") if isinstance(project, dict) else None
    node_match = (
        re.fullmatch(r">=\s*((?:[1-9]\d*)(?:\.\d+){0,2})", node)
        if isinstance(node, str)
        else None
    )
    pnpm_match = (
        re.fullmatch(r"pnpm@([1-9]\d*\.\d+\.\d+)(?:\+[A-Za-z0-9.-]+)?", manager)
        if isinstance(manager, str)
        else None
    )
    python_match = (
        re.fullmatch(r">=([1-9]\d*\.\d+(?:\.\d+)?)", python)
        if isinstance(python, str)
        else None
    )
    if node_match is None or pnpm_match is None or python_match is None:
        raise ValueError("repository tool requirements are unsupported")
    nvmrc_path = root / ".nvmrc"
    preferred = (
        nvmrc_path.read_text(encoding="utf-8").strip() if nvmrc_path.is_file() else None
    )
    if preferred is not None and not re.fullmatch(
        r"v?[1-9]\d*(?:\.\d+){0,2}", preferred
    ):
        raise ValueError(".nvmrc uses an unsupported or invalid version format")
    return RepositoryRequirements(
        node=f">={node_match.group(1)}",
        pnpm=pnpm_match.group(1),
        python=python_match.group(1),
        preferred_node=preferred.removeprefix("v") if preferred else None,
    )
