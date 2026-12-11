"""The GitHub Action's inline script, run the way action.yml runs it."""

from __future__ import annotations

import os
import re
import shlex
import subprocess
import sys
from pathlib import Path
from textwrap import dedent

import pytest

ACTION = Path(__file__).resolve().parent.parent / "action.yml"


def _step():
    text = ACTION.read_text(encoding="utf-8")
    found = re.search(r'\n( +)"\$PYTHON" ([^\n]*?) <<\'EOF\'\n(.*?)\n\1EOF\n', text, re.S)
    assert found, "run step not found in action.yml"
    return shlex.split(found[2]), dedent(found[3])


def run_action(cwd, **inputs):
    """Run the step in ``cwd``, which is also the workspace, as in a workflow."""
    flags, script = _step()
    env = {**os.environ, "COMMAND": "run", "BASELINE": "", "PYTEST_ARGS": "", "ARGS": "", "NEXT_PYTHON": ""}
    env.update({k.upper(): v for k, v in inputs.items()})
    src = str(Path(__file__).resolve().parent.parent / "src")
    env["PYTHONPATH"] = os.pathsep.join(p for p in (src, env.get("PYTHONPATH")) if p)
    env["GITHUB_WORKSPACE"] = str(cwd)
    env.pop("GITHUB_STEP_SUMMARY", None)
    return subprocess.run([sys.executable, *flags], input=script, cwd=cwd, env=env, capture_output=True, text=True)


def test_new_warnings_fail_with_annotations(project):
    result = run_action(project, pytest_args="tests -k 'internal or blame'")
    assert result.returncode == 1, result.stderr
    errors = [line for line in result.stdout.splitlines() if line.startswith("::error ")]
    assert len(errors) == 2
    assert errors[0].startswith("::error file=src/demo/__init__.py,line=7,")


def test_baseline_input(project):
    baseline = project / "b.json"
    subprocess.run(
        [sys.executable, "-m", "warngate", "run", "--baseline", baseline, "--update-baseline"],
        cwd=project,
        capture_output=True,
        check=True,
    )
    result = run_action(project, baseline="b.json")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "0 new, 3 in the baseline" in result.stdout


def test_forecast(project):
    result = run_action(project, command="forecast", next_python=sys.executable, args="--strict")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "warngate forecast" in result.stdout


@pytest.mark.parametrize(
    ("inputs", "message"),
    [
        ({"args": "--select 'x"}, "cannot split args or pytest-args"),
        ({"command": "forecast"}, "command: forecast needs next-python-version"),
        ({"command": "check"}, "unknown command 'check'"),
    ],
)
def test_usage_errors(tmp_path, inputs, message):
    result = run_action(tmp_path, **inputs)
    assert result.returncode == 2
    assert result.stdout.startswith(f"::error::warngate: {message}")
