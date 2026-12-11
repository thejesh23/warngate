"""Accept today's warnings so that only new ones fail.

A baseline lists warnings by file, enclosing function, category, message
and the text of the line that triggers them. Line numbers are left out on
purpose: code added above a known warning moves it without making it new.
Each entry has a count, so a second copy of the same deprecated call in the
same function is still new.
"""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

from .report import Finding, normalize_message

VERSION = 1

#: (path or "<external>", scope, category, normalized message, code or emitter)
Key = tuple[str, str, str, str, str]


class BaselineError(ValueError):
    pass


def key(finding: Finding, root: Path | None = None) -> Key:
    message = normalize_message(finding.message, root)
    if finding.site is None:
        where = finding.emitter.path if finding.emitter else ""
        return ("<external>", "", finding.category, message, where)
    return (finding.site.path, finding.site.scope, finding.category, message, finding.code)


def load_baseline(path: Path) -> Counter[Key]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise BaselineError(f"{path}: baseline file not found (create it with --update-baseline)") from None
    except UnicodeDecodeError:
        raise BaselineError(f"{path}: not a warngate baseline (not UTF-8 text)") from None
    except (OSError, json.JSONDecodeError) as exc:
        raise BaselineError(f"{path}: {exc}") from exc
    if not isinstance(data, dict) or data.get("version") != VERSION or not isinstance(data.get("warnings"), list):
        raise BaselineError(f"{path}: not a warngate baseline (expected version {VERSION})")
    counts: Counter[Key] = Counter()
    try:
        for w in data["warnings"]:
            counts[(w["path"], w.get("scope", ""), w["category"], w["message"], w["code"])] += int(w.get("count", 1))
    except (KeyError, TypeError, ValueError) as exc:
        raise BaselineError(f"{path}: malformed entry ({exc!r})") from exc
    return counts


def write_baseline(path: Path, findings: Iterable[Finding], root: Path | None = None, keep: Counter[Key] | None = None) -> int:
    """Write ``findings`` as the baseline. ``keep`` adds entries this run did
    not see (``--keep-stale``), for a baseline shared by several Pythons."""
    counts: Counter[Key] = Counter(key(f, root) for f in findings)
    for k, n in (keep or {}).items():
        counts[k] = max(counts[k], n)
    data = {
        "version": VERSION,
        "warnings": [
            {"path": p, "scope": scope, "category": c, "message": m, "code": code, "count": n}
            for (p, scope, c, m, code), n in sorted(counts.items())
        ],
    }
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    except OSError as exc:
        raise BaselineError(f"{path}: cannot write the baseline ({exc.strerror or exc})") from exc
    return sum(counts.values())


@dataclass
class Split:
    new: list[Finding]
    baselined: list[Finding]
    #: Baseline entries (with how many copies) that no longer occur.
    stale: list[tuple[Key, int]]


def split(findings: Iterable[Finding], baseline: Counter[Key], root: Path | None = None) -> Split:
    """Sort findings into new and baselined.

    Findings are matched to entries in order, so with an entry of count 2
    the first two matching findings are baselined and a third is new."""
    left = Counter(baseline)
    new: list[Finding] = []
    baselined: list[Finding] = []
    for f in findings:
        k = key(f, root)
        if left[k] > 0:
            left[k] -= 1
            baselined.append(f)
        else:
            new.append(f)
    stale = sorted((k, n) for k, n in left.items() if n > 0)
    return Split(new, baselined, stale)
