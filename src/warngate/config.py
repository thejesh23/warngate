"""Settings from ``[tool.warngate]`` in pyproject.toml."""

from __future__ import annotations

import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from .report import DEFAULT_SELECT


class ConfigError(ValueError):
    pass


@dataclass
class Config:
    baseline: Path | None = None
    select: list[str] = field(default_factory=lambda: list(DEFAULT_SELECT))
    ignore_messages: list[str] = field(default_factory=list)
    ignore_paths: list[str] = field(default_factory=list)
    project_only: bool = False
    pytest_args: list[str] = field(default_factory=list)
    #: The pyproject.toml the settings came from, if any.
    source: Path | None = None


_LISTS = {"select", "ignore-messages", "ignore-paths", "pytest-args"}
_KNOWN = _LISTS | {"baseline", "project-only"}


def find_pyproject(start: Path) -> Path | None:
    for folder in (start, *start.parents):
        candidate = folder / "pyproject.toml"
        if candidate.is_file():
            return candidate
    return None


def load_config(start: Path) -> Config:
    path = find_pyproject(start.resolve())
    if path is None:
        return Config()
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
        raise ConfigError(f"{path}: {exc}") from exc
    table = data.get("tool", {}).get("warngate")
    if table is None:
        return Config(source=path)
    if not isinstance(table, dict):
        raise ConfigError(f"{path}: [tool.warngate] must be a table")
    unknown = sorted(set(table) - _KNOWN)
    if unknown:
        raise ConfigError(f"{path}: unknown [tool.warngate] setting(s): {', '.join(unknown)}")
    for name in _LISTS & set(table):
        value = table[name]
        if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
            raise ConfigError(f"{path}: [tool.warngate] {name} must be a list of strings")
    if "baseline" in table and not isinstance(table["baseline"], str):
        raise ConfigError(f"{path}: [tool.warngate] baseline must be a string")
    if "project-only" in table and not isinstance(table["project-only"], bool):
        raise ConfigError(f"{path}: [tool.warngate] project-only must be true or false")
    config = Config(source=path)
    if "baseline" in table:
        # Relative to the pyproject.toml, not to wherever warngate runs.
        config.baseline = path.parent / table["baseline"]
    if "select" in table:
        config.select = list(table["select"])
    config.ignore_messages = list(table.get("ignore-messages", []))
    config.ignore_paths = list(table.get("ignore-paths", []))
    config.project_only = table.get("project-only", False)
    config.pytest_args = list(table.get("pytest-args", []))
    return config
