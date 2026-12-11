"""Run a test suite under pytest with the recording plugin loaded."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from . import plugin

#: The module name the plugin gets when copied next to the tests, so a copy
#: of warngate installed in the test environment cannot clash with it.
PLUGIN_MODULE = "_warngate_plugin"


class RunError(RuntimeError):
    """pytest could not be started, or stopped before running the tests."""


#: pytest exit codes: 0 passed, 1 some tests failed, 5 no tests collected.
#: Anything else (interrupted, internal error, usage error) means the
#: recorded warnings are not the whole story.
PYTEST_OK = {0, 1}


@dataclass
class Outcome:
    returncode: int
    outdir: Path


def pytest_command(python: str, outdir: Path, root: Path, pytest_args: Sequence[str], keep_filters: bool = False) -> list[str]:
    cmd = [
        python,
        "-m",
        "pytest",
        # Block the installed entry point (if warngate is installed there too)
        # and load the copy instead.
        "-p",
        "no:warngate",
        "-p",
        PLUGIN_MODULE,
        "--warngate-dir",
        str(outdir),
        "--warngate-root",
        str(root),
    ]
    if keep_filters:
        cmd.append("--warngate-keep-filters")
    return cmd + list(pytest_args)


def run_pytest(
    python: str,
    root: Path,
    pytest_args: Sequence[str],
    outdir: Path | None = None,
    keep_filters: bool = False,
    stdout=None,
) -> Outcome:
    """Run pytest in ``root`` with ``python`` and return where the records are.

    pytest's own output goes to ``stdout`` (default: this process's stderr,
    so that warngate's report on stdout stays machine-readable)."""
    if outdir is None:
        outdir = Path(tempfile.mkdtemp(prefix="warngate-"))
    else:
        # Old parts would be merged into this run.
        for old in outdir.glob("part-*.json"):
            old.unlink()
    plugin_dir = Path(tempfile.mkdtemp(prefix="warngate-plugin-"))
    try:
        shutil.copyfile(plugin.__file__, plugin_dir / f"{PLUGIN_MODULE}.py")
        env = dict(os.environ)
        env["PYTHONPATH"] = os.pathsep.join(filter(None, [str(plugin_dir), env.get("PYTHONPATH")]))
        cmd = pytest_command(python, outdir.resolve(), root.resolve(), pytest_args, keep_filters)
        if stdout is None:
            stdout = _stderr_fd()
        try:
            proc = subprocess.run(cmd, cwd=root, env=env, stdout=stdout, check=False)
        except OSError as exc:
            raise RunError(f"cannot run {python}: {exc.strerror or exc}") from exc
    finally:
        shutil.rmtree(plugin_dir, ignore_errors=True)
    if proc.returncode == 5:
        raise RunError("pytest collected no tests")
    if proc.returncode not in PYTEST_OK:
        if not any(outdir.glob("part-*.json")):
            raise RunError(
                f"pytest exited with code {proc.returncode} before recording anything "
                f"(is pytest installed for {python}?)"
            )
        raise RunError(f"pytest exited with code {proc.returncode} (interrupted, internal or usage error)")
    return Outcome(proc.returncode, outdir)


def _stderr_fd():
    try:
        sys.stderr.flush()
        return sys.stderr.fileno()
    except (AttributeError, OSError, ValueError):
        return None
