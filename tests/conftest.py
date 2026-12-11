from __future__ import annotations

import json
import textwrap
from pathlib import Path

import pytest

from warngate.cli import main


def write(root: Path, files: dict[str, str]) -> Path:
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(textwrap.dedent(text).lstrip("\n"), encoding="utf-8")
    return root


#: A small project: a package with deprecated calls and tests that use them.
PROJECT = {
    "pyproject.toml": """
        [tool.pytest.ini_options]
        pythonpath = ["src", ".venv/lib/site-packages"]
        filterwarnings = ["error"]
        addopts = "-p no:cacheprovider"
    """,
    # Stands in for a third-party package that warns about its own internals
    # (stacklevel=1) and one that blames its caller (stacklevel=2).
    ".venv/lib/site-packages/fakelib.py": """
        import warnings

        def internal():
            warnings.warn("fakelib.internal() is deprecated", DeprecationWarning)

        def blame_caller():
            warnings.warn("fakelib.blame_caller() is deprecated", DeprecationWarning, stacklevel=2)
    """,
    "src/demo/__init__.py": """
        import warnings

        import fakelib


        def uses_internal():
            fakelib.internal()


        def uses_blame():
            fakelib.blame_caller()


        def old_api():
            warnings.warn("old_api() is deprecated", DeprecationWarning, stacklevel=2)
            return 1
    """,
    "tests/test_demo.py": """
        import pytest

        import demo


        def test_internal():
            demo.uses_internal()


        def test_blame():
            demo.uses_blame()


        def test_old_api():
            assert demo.old_api() == 1


        def test_expected():
            with pytest.warns(DeprecationWarning):
                demo.old_api()
    """,
}


@pytest.fixture
def project(tmp_path: Path) -> Path:
    return write(tmp_path / "proj", PROJECT)


@pytest.fixture
def run_cli(capsys):
    """Run the warngate CLI; return (exit code, stdout, stderr)."""

    def run(*args: str):
        code = main([str(a) for a in args])
        out, err = capsys.readouterr()
        return code, out, err

    return run


def gate_json(run_cli, project: Path, *extra: str) -> tuple[int, dict]:
    code, out, err = run_cli("run", "--root", project, "--format", "json", *extra)
    assert code in (0, 1), err
    return code, json.loads(out)
