from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

import warngate
from conftest import gate_json, write
from warngate.plugin import FORMAT


def test_gate_and_baseline(run_cli, project):
    baseline = project / "wg.json"
    code, out, err = run_cli("run", "--root", project)
    assert code == 1
    assert "[new]" in out and "3 new" in out
    code, _, err = run_cli("run", "--root", project, "--baseline", baseline, "--update-baseline")
    assert code == 0 and "wrote 3 entries" in err
    code, out, _ = run_cli("run", "--root", project, "--baseline", baseline)
    assert code == 0
    assert "0 new, 3 in the baseline" in out
    # Shift every line down and add one more deprecated call.
    init = project / "src/demo/__init__.py"
    init.write_text(
        "import fakelib\n\n\ndef added():\n    fakelib.internal()\n\n\n" + init.read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    test = project / "tests/test_demo.py"
    test.write_text(test.read_text(encoding="utf-8") + "\n\ndef test_added():\n    demo.added()\n", encoding="utf-8")
    code, data = gate_json(run_cli, project, "--baseline", baseline)
    assert code == 1
    [new] = data["new"]
    assert (new["path"], new["line"]) == ("src/demo/__init__.py", 5)
    assert len(data["baselined"]) == 3


def test_config(run_cli, project):
    pyproject = project / "pyproject.toml"
    pyproject.write_text(
        pyproject.read_text(encoding="utf-8")
        + '\n[tool.warngate]\nbaseline = "ci/wg.json"\nignore-messages = ["^old_api"]\nproject-only = true\n',
        encoding="utf-8",
    )
    code, _, err = run_cli("run", "--root", project, "--update-baseline")
    assert code == 0, err
    entries = json.loads((project / "ci/wg.json").read_text(encoding="utf-8"))["warnings"]
    assert {e["message"] for e in entries} == {"fakelib.internal() is deprecated", "fakelib.blame_caller() is deprecated"}
    assert run_cli("run", "--root", project)[0] == 0


def test_select_and_ignore_path(run_cli, project):
    code, data = gate_json(run_cli, project, "--select", "FutureWarning")
    assert code == 0 and data["new"] == []
    code, data = gate_json(run_cli, project, "--ignore-path", "fakelib.py")
    assert [w["message"] for w in data["new"]] == ["old_api() is deprecated"]


def test_github_format(run_cli, project, monkeypatch, tmp_path):
    summary = tmp_path / "summary.md"
    monkeypatch.setenv("GITHUB_WORKSPACE", str(project.parent))
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    code, out, _ = run_cli("run", "--root", project, "--format", "github")
    assert code == 1
    lines = out.splitlines()
    assert lines[0].startswith("::error file=proj/src/demo/__init__.py,line=7,title=warngate%3A new DeprecationWarning::")
    assert "%0Aemitted by fakelib.py:4 (package)%0Aseen in tests/test_demo.py::test_internal" in lines[0]
    assert lines[-1].startswith("warngate: 3 deprecation warnings")
    text = summary.read_text(encoding="utf-8")
    assert "| `src/demo/__init__.py:7` |" in text


def test_check_reads_records(run_cli, project, tmp_path):
    record = tmp_path / "rec"
    run_cli("run", "--root", project, "--record-dir", record)
    assert list(record.glob("part-*.json"))
    code, out, _ = run_cli("check", record, "--root", project)
    assert code == 1 and "3 new" in out


def test_record_dir_is_cleared(run_cli, project, tmp_path):
    record = tmp_path / "rec"
    record.mkdir()
    (record / "part-1-main.json").write_text("stale", encoding="utf-8")
    code, _, err = run_cli("run", "--root", project, "--record-dir", record)
    assert code == 1, err


@pytest.mark.parametrize(
    ("args", "message"),
    [
        (["check", "nowhere"], "no such file"),
        (["run", "--update-baseline"], "needs --baseline"),
        (["run", "--keep-stale"], "only goes with"),
        (["run", "--baseline", "missing.json"], "baseline file not found"),
        (["run", "--ignore-message", "("], "bad ignore-messages pattern"),
        (["forecast"], "needs --next-python"),
    ],
)
def test_input_errors(run_cli, project, args, message):
    code, _, err = run_cli(*args, "--root", project)
    assert code == 2
    assert message in err


def test_empty_record_dir(run_cli, tmp_path):
    code, _, err = run_cli("check", tmp_path)
    assert code == 2 and "no warngate records" in err


def test_no_tests(run_cli, tmp_path):
    root = write(tmp_path / "empty", {"pyproject.toml": "[tool.pytest.ini_options]\naddopts = '-p no:cacheprovider'\n"})
    code, _, err = run_cli("run", "--root", root)
    assert code == 2 and "collected no tests" in err


def test_python_without_pytest(run_cli, project, tmp_path):
    code, _, err = run_cli("run", "--root", project, "--python", tmp_path / "no-python")
    assert code == 2 and "cannot run" in err


def test_bad_config(run_cli, project):
    (project / "pyproject.toml").write_text("[tool.warngate]\nselct = []\n", encoding="utf-8")
    code, _, err = run_cli("run", "--root", project)
    assert code == 2 and "unknown [tool.warngate] setting(s): selct" in err


def test_check_rejects_pytest_args(run_cli, tmp_path):
    with pytest.raises(SystemExit):
        run_cli("check", tmp_path, "--", "-x")


def test_internal_error_is_exit_3(run_cli, monkeypatch, tmp_path):
    def boom(*a, **k):
        raise RuntimeError("bug")

    monkeypatch.setattr("warngate.cli.load_run", boom)
    code, _, err = run_cli("check", tmp_path)
    assert code == 3 and "internal error" in err


def part(warnings=(), errors=(), python="3.15.2"):
    return {
        "format": FORMAT,
        "python": python,
        "implementation": "cpython",
        "root": "/x",
        "worker": None,
        "controller": False,
        "exitstatus": 1 if errors else 0,
        "warnings": list(warnings),
        "errors": list(errors),
    }


def test_forecast_from_records(run_cli, tmp_path):
    root = write(tmp_path / "p", {"src/a.py": "import asyncio\nasyncio.iscoroutinefunction(f)\n"})
    warning = {
        "category": "DeprecationWarning",
        "module": "builtins",
        "mro": ["DeprecationWarning", "Warning"],
        "message": "'asyncio.iscoroutinefunction' is deprecated and slated for removal in Python 3.16",
        "filename": "src/a.py",
        "lineno": 2,
        "site": ["src/a.py", 2],
        "emitter": ["asyncio/coroutines.py", 23, "stdlib"],
        "frames": [["src/a.py", 2]],
        "count": 1,
        "nodeids": ["t.py::a"],
        "when": ["call"],
    }
    err = {"nodeid": "t.py::a", "when": "call", "type": "AttributeError", "message": "no iscoroutinefunction", "frames": [["src/a.py", 2]]}
    cur, nxt = tmp_path / "cur", tmp_path / "next"
    cur.mkdir()
    nxt.mkdir()
    (cur / "part-1-main.json").write_text(json.dumps(part([warning])), encoding="utf-8")
    (nxt / "part-2-main.json").write_text(json.dumps(part(errors=[err], python="3.16.0a2")), encoding="utf-8")
    code, out, _ = run_cli("forecast", "--root", root, "--current", cur, "--next", nxt)
    assert code == 0
    assert "Warnings today that are errors on Python 3.16.0a2:" in out
    assert "becomes AttributeError: no iscoroutinefunction" in out
    code, out, _ = run_cli("forecast", "--root", root, "--current", cur, "--next", nxt, "--strict", "--format", "json")
    assert code == 1
    data = json.loads(out)
    assert data["breaks"][0]["code"] == "asyncio.iscoroutinefunction(f)"
    assert data["breaks"][0]["errors"][0]["type"] == "AttributeError"
    code, out, _ = run_cli("forecast", "--root", root, "--current", cur, "--next", nxt, "--format", "github")
    assert out.startswith("::error file=")
    assert "title=warngate%3A breaks on Python 3.16.0a2::" in out


def test_forecast_end_to_end_same_python(run_cli, project):
    # The same Python twice: nothing breaks, nothing new.
    code, out, err = run_cli("forecast", "--root", project, "--next-python", sys.executable)
    assert code == 0, err
    assert "0 warnings become errors, 0 errors with no warning" in out


def test_version_matches_pyproject():
    text = (Path(__file__).parents[1] / "pyproject.toml").read_text(encoding="utf-8")
    assert f'version = "{warngate.__version__}"' in text
