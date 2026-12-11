"""The plugin, run for real: pytest in a subprocess on a small project."""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

from conftest import gate_json, write
from warngate.plugin import Paths
from warngate.report import load_run
from warngate.runner import run_pytest


def by_message(data: dict) -> dict[str, dict]:
    return {w["message"]: w for w in data["new"]}


def test_sites(run_cli, project):
    code, data = gate_json(run_cli, project)
    assert code == 1
    found = by_message(data)
    assert set(found) == {
        "fakelib.internal() is deprecated",
        "fakelib.blame_caller() is deprecated",
        "old_api() is deprecated",
    }
    # Warned inside a package about itself: blame the project line that called it.
    internal = found["fakelib.internal() is deprecated"]
    assert (internal["path"], internal["line"]) == ("src/demo/__init__.py", 7)
    assert internal["code"] == "fakelib.internal()"
    assert internal["scope"] == "uses_internal"
    assert internal["emitter"] == {"path": "fakelib.py", "line": 4}
    assert internal["emitter_kind"] == "package"
    assert internal["tests"] == ["tests/test_demo.py::test_internal"]
    # stacklevel=2 already points at the project.
    blame = found["fakelib.blame_caller() is deprecated"]
    assert (blame["path"], blame["line"]) == ("src/demo/__init__.py", 11)
    # The project's own deprecation, blamed on the test that calls it.
    own = found["old_api() is deprecated"]
    assert (own["path"], own["line"]) == ("tests/test_demo.py", 15)
    assert own["emitter_kind"] == "project"
    assert own["scope"] == "test_old_api"


def test_pytest_warns_is_not_counted(run_cli, project):
    _, data = gate_json(run_cli, project)
    own = by_message(data)["old_api() is deprecated"]
    # test_expected also calls old_api(), inside pytest.warns.
    assert own["tests"] == ["tests/test_demo.py::test_old_api"]
    assert own["count"] == 1


def test_project_filters_are_overridden(run_cli, project):
    # filterwarnings = ["error"] would fail three tests; warngate records instead.
    _, data = gate_json(run_cli, project)
    assert data["pytest_exitstatus"] == 0


def test_keep_filters(run_cli, project):
    code, data = gate_json(run_cli, project, "--keep-filters")
    assert data["pytest_exitstatus"] == 1
    assert data["new"] == []


@pytest.mark.skipif(sys.version_info < (3, 12), reason="utcnow() warns from 3.12")
def test_warning_from_c_code(run_cli, tmp_path):
    root = write(
        tmp_path / "c",
        {
            "pyproject.toml": "[tool.pytest.ini_options]\naddopts = '-p no:cacheprovider'\n",
            "test_c.py": """
                import datetime


                def test_now():
                    assert datetime.datetime.utcnow()
            """,
        },
    )
    _, data = gate_json(run_cli, root)
    [w] = data["new"]
    assert (w["path"], w["line"], w["code"]) == ("test_c.py", 5, "assert datetime.datetime.utcnow()")


def test_import_time_warning_and_collection_error(tmp_path):
    root = write(
        tmp_path / "imp",
        {
            "pyproject.toml": "[tool.pytest.ini_options]\naddopts = '-p no:cacheprovider'\npythonpath = ['.']\n",
            "oldmod.py": """
                import warnings

                warnings.warn("oldmod is deprecated", DeprecationWarning, stacklevel=2)
            """,
            "mine.py": "import oldmod\n",
            "test_mine.py": "import mine\n\n\ndef test_ok():\n    pass\n",
            "test_broken.py": "import mine\nimport not_there_at_all\n",
        },
    )
    outcome_dir = tmp_path / "rec"
    with pytest.raises(Exception, match="code 2"):
        # A collection error interrupts pytest, so `run` refuses the result...
        run_pytest(sys.executable, root, [], outdir=outcome_dir, stdout=-3)
    # ...but the records are there, as forecast relies on.
    run = load_run([outcome_dir], root)
    [warning] = [f for f in run.findings if f.message == "oldmod is deprecated"]
    assert str(warning.site) == "mine.py:1"
    assert "collect" in warning.when
    [error] = run.errors
    assert error.type == "ModuleNotFoundError"
    assert [str(f) for f in error.frames] == ["test_broken.py:2"]


def test_failure_frames_innermost_first(tmp_path):
    root = write(
        tmp_path / "fail",
        {
            "pyproject.toml": "[tool.pytest.ini_options]\naddopts = '-p no:cacheprovider'\npythonpath = ['.']\n",
            "lib.py": "def boom():\n    raise AttributeError('gone')\n",
            "test_fail.py": "import lib\n\n\ndef test_it():\n    lib.boom()\n",
        },
    )
    outcome = run_pytest(sys.executable, root, [], stdout=-3)
    run = load_run([outcome.outdir], root)
    [error] = run.errors
    assert (error.nodeid, error.type, error.message) == ("test_fail.py::test_it", "AttributeError", "gone")
    assert [str(f) for f in error.frames] == ["lib.py:2", "test_fail.py:5"]


def test_paths_map_installed_copy_to_checkout(tmp_path):
    root = write(tmp_path / "root", {"src/pkg/mod.py": "", "README": ""})
    lib = tmp_path / "env" / "site-packages"
    write(lib, {"pkg/mod.py": "", "other/mod.py": ""})
    stdlib = tmp_path / "stdlib"
    write(stdlib, {"pkg/mod.py": ""})
    paths = Paths(str(root))
    # Paths compares normcased paths (lower case on Windows), as __init__ stores them.
    paths.libs = [(os.path.normcase(str(d.resolve())), installed) for d, installed in ((lib, True), (stdlib, False))]
    assert paths.classify(str(lib / "pkg/mod.py")) == ("src/pkg/mod.py", "project")
    assert paths.classify(str(lib / "other/mod.py")) == ("other/mod.py", "package")
    # Only installed packages are mapped back, never the stdlib.
    assert paths.classify(str(stdlib / "pkg/mod.py")) == ("pkg/mod.py", "stdlib")
    assert paths.classify(str(root / "src/pkg/mod.py")) == ("src/pkg/mod.py", "project")
    assert paths.classify("<frozen importlib._bootstrap>") == ("<frozen importlib._bootstrap>", "other")
    assert paths.classify(str(tmp_path / "elsewhere.py"))[1] == "other"


def test_paths_skip_vendored_envs(tmp_path):
    root = write(tmp_path / "root", {".tox/py/lib/x.py": "", "node_modules/a/b.py": "", "pkg/a.py": ""})
    paths = Paths(str(root))
    assert paths.classify(str(root / ".tox/py/lib/x.py"))[1] == "package"
    assert paths.classify(str(root / "node_modules/a/b.py"))[1] == "package"
    assert paths.classify(str(root / "pkg/a.py")) == ("pkg/a.py", "project")


def test_xdist_workers_write_their_own_parts(run_cli, project):
    pytest.importorskip("xdist")
    code, data = gate_json(run_cli, project, "--", "-n", "2")
    assert code == 1
    assert len(data["new"]) == 3
    assert all(len(w["tests"]) == 1 for w in data["new"])


def test_plugin_idle_without_dir(tmp_path):
    # The entry point loads the plugin in every pytest run; it must do nothing.
    import subprocess

    root = write(tmp_path / "idle", {"test_x.py": "def test_x():\n    pass\n"})
    proc = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider"],
        cwd=root,
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert not list(Path(root).rglob("part-*.json"))
