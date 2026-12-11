"""Read what the pytest plugin recorded and turn it into findings."""

from __future__ import annotations

import fnmatch
import json
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from .plugin import FORMAT, MAX_NODEIDS, PROJECT

DEFAULT_SELECT = ("DeprecationWarning", "PendingDeprecationWarning", "FutureWarning")


class ReportError(ValueError):
    """The recorded data is missing or unreadable."""


@dataclass
class Frame:
    path: str
    line: int
    #: The enclosing function's qualified name ("<module>" at top level), when known.
    scope: str = ""

    def __str__(self) -> str:
        return f"{self.path}:{self.line}"


@dataclass
class Finding:
    """One warning at one place, with every test that triggered it."""

    category: str
    classes: tuple[str, ...]
    message: str
    #: Where to annotate: the warning's own location when it is project code,
    #: else the innermost project frame. None when no project code was on the
    #: stack (a library warning about its own internals, at import time).
    site: Frame | None
    #: The code that called warnings.warn (or the C function that warned).
    emitter: Frame | None
    emitter_kind: str
    #: Project frames, innermost first.
    frames: list[Frame]
    count: int
    nodeids: list[str]
    when: list[str]
    #: The source line at ``site``, stripped ("" when unknown).
    code: str = ""

    @property
    def external(self) -> bool:
        return self.site is None

    def where(self) -> str:
        if self.site is not None:
            return str(self.site)
        return f"<{self.emitter_kind}> {self.emitter}" if self.emitter else "<unknown>"


@dataclass
class Failure:
    nodeid: str
    when: str
    type: str
    message: str
    frames: list[Frame]


@dataclass
class Run:
    """Everything one pytest run recorded, merged across processes."""

    root: Path
    python: str
    exitstatus: int | None
    findings: list[Finding]
    errors: list[Failure] = field(default_factory=list)
    parts: int = 0

    def failed_nodeids(self) -> set[str]:
        return {e.nodeid for e in self.errors}


def _frame(value) -> Frame | None:
    if not value:
        return None
    return Frame(str(value[0]), int(value[1]), str(value[2]) if len(value) > 2 else "")


def part_files(paths: Iterable[Path]) -> list[Path]:
    files: list[Path] = []
    for path in paths:
        if path.is_dir():
            files.extend(sorted(path.glob("part-*.json")))
        elif path.is_file():
            files.append(path)
        else:
            raise ReportError(f"{path}: no such file or folder")
    if not files:
        shown = ", ".join(str(p) for p in paths) or "(none)"
        raise ReportError(
            f"no warngate records in {shown}; run pytest with --warngate-dir, or use `warngate run`"
        )
    return files


def load_run(paths: Sequence[Path], root: Path | None = None) -> Run:
    """Merge the part files under ``paths`` (folders or files) into one run."""
    merged: dict[tuple, Finding] = {}
    errors: list[Failure] = []
    pythons: list[str] = []
    roots: list[str] = []
    exitstatus = None
    files = part_files(paths)
    for file in files:
        try:
            data = json.loads(file.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ReportError(f"{file}: cannot read ({exc})") from exc
        if not isinstance(data, dict) or data.get("format") != FORMAT:
            raise ReportError(f"{file}: not a warngate record (expected format {FORMAT})")
        try:
            if data["python"] not in pythons:
                pythons.append(data["python"])
            roots.append(data["root"])
            if data.get("exitstatus") is not None and not data.get("worker"):
                exitstatus = data["exitstatus"]
            for w in data["warnings"]:
                site = _frame(w["site"])
                emitter = _frame(w["emitter"])
                key = (w["category"], w["message"], w["filename"], w["lineno"], str(site), str(emitter))
                found = merged.get(key)
                if found is None:
                    merged[key] = Finding(
                        category=w["category"],
                        classes=tuple(w["mro"]),
                        message=w["message"],
                        site=site,
                        emitter=emitter,
                        emitter_kind=w["emitter"][2] if w["emitter"] else "other",
                        frames=[Frame(*fr) for fr in w["frames"]],
                        count=w["count"],
                        nodeids=list(w["nodeids"]),
                        when=list(w["when"]),
                    )
                    continue
                found.count += w["count"]
                for nodeid in w["nodeids"]:
                    if nodeid not in found.nodeids and len(found.nodeids) < MAX_NODEIDS:
                        found.nodeids.append(nodeid)
                found.when.extend(x for x in w["when"] if x not in found.when)
            for e in data["errors"]:
                errors.append(Failure(e["nodeid"], e["when"], e["type"], e["message"], [Frame(p, n) for p, n in e["frames"]]))
        except (KeyError, TypeError, ValueError, IndexError) as exc:
            raise ReportError(f"{file}: malformed record ({exc!r})") from exc
    if root is None:
        root = Path(roots[0]) if roots else Path.cwd()
    findings = sorted(merged.values(), key=_sort_key)
    lines = _SourceLines(root)
    for f in findings:
        if f.site is not None:
            f.code = lines.get(f.site)
    return Run(root, ", ".join(pythons), exitstatus, findings, errors, len(files))


def _sort_key(f: Finding) -> tuple:
    site = f.site or Frame("~", 0)
    return (f.external, site.path, site.line, f.category, f.message)


class _SourceLines:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.files: dict[str, list[str]] = {}

    def get(self, frame: Frame) -> str:
        lines = self.files.get(frame.path)
        if lines is None:
            try:
                text = (self.root / frame.path).read_text(encoding="utf-8", errors="replace")
            except OSError:
                text = ""
            lines = self.files[frame.path] = text.splitlines()
        if 1 <= frame.line <= len(lines):
            return lines[frame.line - 1].strip()
        return ""


@dataclass
class Selection:
    """Which recorded warnings count."""

    select: Sequence[str] = DEFAULT_SELECT
    ignore_messages: Sequence[str] = ()
    ignore_paths: Sequence[str] = ()
    project_only: bool = False

    def __post_init__(self) -> None:
        try:
            self._messages = [re.compile(p) for p in self.ignore_messages]
        except re.error as exc:
            raise ReportError(f"bad ignore-messages pattern {exc.pattern!r}: {exc}") from None

    def wants(self, f: Finding) -> bool:
        if not set(self.select) & set(f.classes) and f.category not in self.select:
            return False
        if self.project_only and f.external:
            return False
        if any(p.search(f.message) for p in self._messages):
            return False
        places = [f.site.path] if f.site else []
        if f.emitter:
            places.append(f.emitter.path)
        return not any(fnmatch.fnmatchcase(place, pat) for place in places for pat in self.ignore_paths)

    def apply(self, findings: Iterable[Finding]) -> list[Finding]:
        return [f for f in findings if self.wants(f)]


_HEX = re.compile(r"\b0x[0-9a-fA-F]+\b")
_PYTEST_TMP = re.compile(r"pytest-of-[^/\\\s]+[/\\]pytest-\d+")


def normalize_message(message: str, root: Path | None = None) -> str:
    """Drop what changes from run to run: object addresses, temp folders and
    the checkout's location."""
    text = message
    if root is not None:
        text = text.replace(str(root), "<root>")
    text = _HEX.sub("0x…", text)
    return _PYTEST_TMP.sub("pytest-of-…/pytest-…", text)


__all__ = [
    "DEFAULT_SELECT",
    "PROJECT",
    "Finding",
    "Frame",
    "ReportError",
    "Run",
    "Selection",
    "Failure",
    "load_run",
    "normalize_message",
]
