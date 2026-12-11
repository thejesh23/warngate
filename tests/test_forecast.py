from __future__ import annotations

from pathlib import Path

import pytest

from warngate.forecast import forecast, removal_version, version_tuple
from warngate.report import Finding, Frame, Run, Failure


def finding(path, line, message="x is deprecated", nodeids=("t.py::a",), kind="stdlib", category="DeprecationWarning"):
    return Finding(
        category=category,
        classes=(category, "Warning"),
        message=message,
        site=Frame(path, line) if path else None,
        emitter=Frame("mod.py", 1),
        emitter_kind=kind,
        frames=[Frame(path, line)] if path else [],
        count=1,
        nodeids=list(nodeids),
        when=["call"],
    )


def error(nodeid, frames, type="AttributeError", message="module has no attribute 'x'"):
    return Failure(nodeid, "call", type, message, [Frame(p, n) for p, n in frames])


def run(python, findings=(), errors=()):
    return Run(Path("."), python, 1 if errors else 0, list(findings), list(errors))


def test_exact_site_is_a_break():
    w = finding("src/a.py", 4)
    e = error("t.py::a", [("src/a.py", 4), ("t.py", 9)])
    fc = forecast(run("3.15.2", [w]), run("3.16.0a2", errors=[e]), [w], [])
    [b] = fc.breaks
    assert b.warning is w and b.errors == [e]
    assert fc.unwarned == [] and fc.broken


def test_outer_frame_needs_a_shared_test():
    w = finding("src/a.py", 4, nodeids=["t.py::a"])
    inner = [("src/helper.py", 2), ("src/a.py", 4)]
    shared = error("t.py::a", inner)
    other = error("t.py::b", inner)
    fc = forecast(run("3.15", [w]), run("3.16", errors=[shared, other]), [w], [])
    assert fc.breaks[0].errors == [shared]
    [u] = fc.unwarned
    assert u.errors == [other] and str(u.site) == "src/helper.py:2"


def test_tests_failing_today_are_not_breaks():
    w = finding("src/a.py", 4)
    e = error("t.py::a", [("src/a.py", 4)])
    fc = forecast(run("3.15", [w], errors=[e]), run("3.16", errors=[e]), [w], [])
    assert fc.breaks == [] and fc.unwarned == [] and not fc.broken


def test_unwarned_errors_are_grouped():
    errors = [error(f"t.py::{n}", [("src/b.py", 7)], "TypeError", "bad arg") for n in "abc"]
    fc = forecast(run("3.15"), run("3.16", errors=errors), [], [])
    [u] = fc.unwarned
    assert len(u.errors) == 3 and u.type == "TypeError"


def test_due_and_new_and_still():
    due = finding("src/a.py", 1, "'x' is deprecated and slated for removal in Python 3.16")
    later = finding("src/a.py", 2, "'y' is deprecated and slated for removal in Python 3.18")
    both = finding("src/a.py", 3, "z is deprecated")
    fresh = finding("src/a.py", 9, "w is deprecated", category="PendingDeprecationWarning")
    fc = forecast(run("3.15", [due, later, both]), run("3.16.0a2", [both, fresh]), [due, later, both], [both, fresh])
    assert fc.due == [due]
    assert fc.new == [fresh]
    assert fc.still == 1


@pytest.mark.parametrize(
    ("message", "kind", "expected"),
    [
        ("'asyncio.iscoroutinefunction' is deprecated and slated for removal in Python 3.16; use inspect", "stdlib", (3, 16)),
        ("is deprecated since Python 3.13 and will be removed in Python 3.15", "package", (3, 15)),
        ("module 'sre_compile' is deprecated", "stdlib", None),
        ("scheduled for removal in a future version", "stdlib", None),
        ("will be removed in 3.17", "stdlib", (3, 17)),
        # A library's own version is not a Python version.
        ("will be removed in 3.0", "package", None),
        ("Removed in pandas 3.0", "package", None),
    ],
)
def test_removal_version(message, kind, expected):
    assert removal_version(finding("a.py", 1, message, kind=kind)) == expected


def test_version_tuple():
    assert version_tuple("3.16.0a2+dev") == (3, 16)
    assert version_tuple("3.13.1, 3.14.0") == (3, 13)
    with pytest.raises(ValueError):
        version_tuple("pypy")
