"""Which of today's warnings turn into errors on the next Python?

``warngate forecast`` runs the suite twice: on today's Python and on the next
one (a CPython alpha, beta or release candidate). It then links each error
on the next Python to the warning that announced it, by the project line
both point at.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass, field

from .report import Finding, Frame, Run, TestError

# "slated for removal in Python 3.16", "will be removed in Python 3.15",
# "scheduled for removal in 3.16" (the last one only from the stdlib).
_PYTHON_REMOVAL = re.compile(r"remov\w*\b[^.;]*?\bPython\s+(\d+)\.(\d+)", re.IGNORECASE)
_BARE_REMOVAL = re.compile(r"remov\w*\s+in\s+(?:version\s+)?(\d+)\.(\d+)\b", re.IGNORECASE)


def removal_version(f: Finding) -> tuple[int, int] | None:
    """The Python version the message says the API goes away in, if any."""
    match = _PYTHON_REMOVAL.search(f.message)
    if match is None and f.emitter_kind == "stdlib":
        match = _BARE_REMOVAL.search(f.message)
    if match is None:
        return None
    return int(match.group(1)), int(match.group(2))


def version_tuple(version: str) -> tuple[int, int]:
    match = re.match(r"(\d+)\.(\d+)", version)
    if not match:
        raise ValueError(f"not a Python version: {version!r}")
    return int(match.group(1)), int(match.group(2))


@dataclass
class Break:
    """A warning today that is an error on the next Python."""

    warning: Finding
    errors: list[TestError]

    @property
    def error(self) -> TestError:
        return self.errors[0]


@dataclass
class Unwarned:
    """Tests that pass today and fail on the next Python, with no warning
    today at the line that fails."""

    site: Frame | None
    type: str
    message: str
    errors: list[TestError]


@dataclass
class Forecast:
    current: Run
    next: Run
    breaks: list[Break] = field(default_factory=list)
    unwarned: list[Unwarned] = field(default_factory=list)
    #: Warnings whose message says they are removed in the next Python (or
    #: earlier) although no test failed there: untested paths, or the
    #: removal was postponed.
    due: list[Finding] = field(default_factory=list)
    #: Warnings that only the next Python gives: the next round of removals.
    new: list[Finding] = field(default_factory=list)
    #: How many of today's warnings the next Python still gives.
    still: int = 0

    @property
    def broken(self) -> bool:
        return bool(self.breaks or self.unwarned)


def _innermost(error: TestError) -> Frame | None:
    return error.frames[0] if error.frames else None


def _same(a: Frame | None, b: Frame | None) -> bool:
    return a is not None and b is not None and a.path == b.path and a.line == b.line


def forecast(current: Run, next_run: Run, current_findings: Iterable[Finding], next_findings: Iterable[Finding]) -> Forecast:
    current_findings = list(current_findings)
    next_findings = list(next_findings)
    result = Forecast(current, next_run)
    failed_today = current.failed_nodeids()
    # Errors that are new on the next Python: the test passed (or was not
    # collected with an error) today.
    errors = [e for e in next_run.errors if e.nodeid not in failed_today]
    claimed: set[int] = set()

    for f in current_findings:
        if f.site is None:
            continue
        hits = [e for e in errors if _same(_innermost(e), f.site)]
        if not hits:
            # The failing line can be further out, for example when the
            # removed name is looked up inside a helper the test calls from
            # the warned line. Only trust that with a shared test.
            hits = [
                e for e in errors
                if any(_same(fr, f.site) for fr in e.frames) and e.nodeid in f.nodeids
            ]
        if hits:
            result.breaks.append(Break(f, hits))
            claimed.update(id(e) for e in hits)

    groups: dict[tuple, Unwarned] = {}
    for e in errors:
        if id(e) in claimed:
            continue
        site = _innermost(e)
        k = (str(site), e.type, e.message)
        group = groups.get(k)
        if group is None:
            groups[k] = Unwarned(site, e.type, e.message, [e])
        else:
            group.errors.append(e)
    result.unwarned = list(groups.values())

    target = version_tuple(next_run.python)
    broken_ids = {id(b.warning) for b in result.breaks}
    next_sites = {(str(f.site), f.category) for f in next_findings}
    for f in current_findings:
        if id(f) in broken_ids:
            continue
        version = removal_version(f)
        if version is not None and version <= target:
            result.due.append(f)
        if (str(f.site), f.category) in next_sites:
            result.still += 1

    today_sites = {(str(f.site), f.category) for f in current_findings}
    result.new = [f for f in next_findings if (str(f.site), f.category) not in today_sites]
    return result
