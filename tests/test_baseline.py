from __future__ import annotations

import json
from collections import Counter
from pathlib import Path

import pytest

from warngate.baseline import BaselineError, key, load_baseline, split, write_baseline
from warngate.report import Finding, Frame, normalize_message


def finding(path="src/a.py", line=3, message="x is deprecated", code="x()", category="DeprecationWarning", emitter=None):
    return Finding(
        category=category,
        classes=(category, "Warning"),
        message=message,
        site=Frame(path, line) if path else None,
        emitter=emitter,
        emitter_kind="stdlib",
        frames=[],
        count=1,
        nodeids=["t::x"],
        when=["call"],
        code=code,
    )


def test_line_numbers_do_not_matter():
    assert key(finding(line=3)) == key(finding(line=40))


def test_scope_matters():
    a, b = finding(), finding()
    a.site.scope, b.site.scope = "f", "g"
    assert key(a) != key(b)


def test_code_and_message_do_matter():
    assert key(finding(code="x()")) != key(finding(code="y = x()"))
    assert key(finding(message="a")) != key(finding(message="b"))


def test_external_key_uses_emitter_path():
    f = finding(path=None, emitter=Frame("lib/mod.py", 7))
    assert key(f) == ("<external>", "", "DeprecationWarning", "x is deprecated", "lib/mod.py")


def test_normalize_message(tmp_path):
    root = tmp_path / "checkout"
    text = f"<obj at 0x7f00ab12> in {root}/a.py under /tmp/pytest-of-me/pytest-12/x"
    assert normalize_message(text, root) == "<obj at 0x…> in <root>/a.py under /tmp/pytest-of-…/pytest-…/x"


def test_round_trip_and_counts(tmp_path):
    path = tmp_path / "sub" / "baseline.json"
    twice = [finding(line=3), finding(line=9)]
    assert write_baseline(path, twice) == 2
    loaded = load_baseline(path)
    assert loaded == Counter({key(twice[0]): 2})
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["warnings"][0]["count"] == 2
    # A third copy of the same call is new; the first two are accepted.
    result = split([*twice, finding(line=20)], loaded)
    assert [f.site.line for f in result.baselined] == [3, 9]
    assert [f.site.line for f in result.new] == [20]
    assert result.stale == []


def test_stale_entries():
    baseline = Counter({key(finding()): 2, key(finding(code="gone()")): 1})
    result = split([finding()], baseline)
    assert result.new == []
    assert result.stale == [(key(finding(code="gone()")), 1), (key(finding()), 1)]


def test_keep_merges_with_max(tmp_path):
    path = tmp_path / "b.json"
    keep = Counter({key(finding(code="old()")): 1, key(finding()): 5})
    write_baseline(path, [finding()], keep=keep)
    assert load_baseline(path) == Counter({key(finding(code="old()")): 1, key(finding()): 5})


def test_non_ascii_survives(tmp_path):
    path = tmp_path / "b.json"
    f = finding(message="größe() ist veraltet", code="größe()")
    write_baseline(path, [f])
    assert split([f], load_baseline(path)).new == []


@pytest.mark.parametrize(
    ("content", "match"),
    [
        (None, "not found"),
        (b"\xff\xfe", "not UTF-8"),
        (b"{nope", "Expecting"),
        (b'{"version": 9, "warnings": []}', "expected version 1"),
        (b'{"version": 1, "warnings": [{"path": "a"}]}', "malformed"),
    ],
)
def test_load_errors(tmp_path, content, match):
    path = tmp_path / "b.json"
    if content is not None:
        path.write_bytes(content)
    with pytest.raises(BaselineError, match=match):
        load_baseline(path)


def test_write_error(tmp_path):
    blocker = tmp_path / "file"
    blocker.write_text("x")
    with pytest.raises(BaselineError, match="cannot write"):
        write_baseline(blocker / "b.json", [finding()])


def test_baseline_file_is_stable(tmp_path):
    a, b = tmp_path / "a.json", tmp_path / "b.json"
    items = [finding(code="b()"), finding(code="a()"), finding(path="z.py")]
    write_baseline(a, items)
    write_baseline(b, list(reversed(items)))
    assert a.read_bytes() == b.read_bytes()
    assert Path(a).read_text(encoding="utf-8").endswith("}\n")
