"""Command line: ``warngate run``, ``warngate check`` and ``warngate forecast``.

Exit codes: 0 nothing new, 1 new warnings (or, for ``forecast --strict``,
something breaks on the next Python), 2 bad input or pytest could not run,
3 a warngate bug.
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
import traceback
from collections.abc import Sequence
from pathlib import Path

from . import __version__, output
from .baseline import BaselineError, load_baseline, split, write_baseline
from .config import Config, ConfigError, load_config
from .forecast import forecast
from .report import ReportError, Run, Selection, load_run
from .runner import RunError, run_pytest

EXIT_OK, EXIT_NEW, EXIT_ERROR, EXIT_CRASH = 0, 1, 2, 3

_DESCRIPTION = """\
Fail CI only on new deprecation warnings, annotated on the line that
triggers each one, and forecast which warnings break on the next Python.

  warngate run [options] [-- PYTEST-ARGS]       run pytest, then gate
  warngate check DIR [options]                  gate what pytest --warngate-dir DIR recorded
  warngate forecast --next-python PY [-- ARGS]  run on two Pythons, report what breaks
"""


def _gate_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--baseline", type=Path, help="JSON file of accepted warnings (default: [tool.warngate] baseline)")
    parser.add_argument("--update-baseline", action="store_true", help="write this run's warnings to the baseline and exit 0")
    parser.add_argument(
        "--keep-stale",
        action="store_true",
        help="with --update-baseline: keep entries this run did not see (a baseline shared by several Pythons)",
    )
    parser.add_argument("--show-baselined", action="store_true", help="also list warnings that are in the baseline")
    _common_options(parser)


def _common_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--format", choices=("text", "json", "github"), default="text")
    parser.add_argument(
        "--select",
        metavar="CATEGORIES",
        help="comma-separated warning classes to report, subclasses included "
        "(default: DeprecationWarning,PendingDeprecationWarning,FutureWarning)",
    )
    parser.add_argument("--ignore-message", action="append", default=[], metavar="REGEX", help="skip warnings whose message matches")
    parser.add_argument("--ignore-path", action="append", default=[], metavar="GLOB", help="skip warnings at or emitted from matching paths")
    parser.add_argument("--project-only", action="store_true", help="skip warnings with no project code on the stack")
    parser.add_argument("--root", type=Path, help="the project folder (default: the current folder)")


def _run_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--python", default=sys.executable, help="the Python whose environment has pytest and the project (default: this one)")
    parser.add_argument("--keep-filters", action="store_true", help="keep the project's warning filters instead of recording every deprecation")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="warngate",
        description=_DESCRIPTION,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--version", action="version", version=f"warngate {__version__}")
    sub = parser.add_subparsers(dest="command", metavar="COMMAND")

    run = sub.add_parser("run", help="run the tests with pytest, then gate the warnings")
    _run_options(run)
    run.add_argument("--record-dir", type=Path, help="keep pytest's records here (default: a temporary folder)")
    _gate_options(run)

    check = sub.add_parser("check", help="gate warnings recorded by pytest --warngate-dir")
    check.add_argument("paths", nargs="+", type=Path, metavar="DIR", help="folders (or part files) written by --warngate-dir")
    _gate_options(check)

    fc = sub.add_parser("forecast", help="run on today's Python and the next one, and report what breaks")
    _run_options(fc)
    fc.add_argument("--next-python", help="the next Python (an alpha, beta or release candidate) with pytest and the project")
    fc.add_argument("--current", type=Path, help="use records from this folder instead of running today's Python")
    fc.add_argument("--next", type=Path, help="use records from this folder instead of running the next Python")
    fc.add_argument("--strict", action="store_true", help="exit 1 when anything breaks on the next Python")
    _common_options(fc)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    try:
        return _main(list(sys.argv[1:] if argv is None else argv))
    except KeyboardInterrupt:
        return 130
    except Exception:  # noqa: BLE001
        traceback.print_exc()
        print("warngate: internal error; please report it at https://github.com/thejesh23/warngate/issues", file=sys.stderr)
        return EXIT_CRASH


def _error(message: str) -> int:
    print(f"warngate: error: {message}", file=sys.stderr)
    return EXIT_ERROR


def _main(argv: list[str]) -> int:
    pytest_args: list[str] = []
    if "--" in argv:
        at = argv.index("--")
        argv, pytest_args = argv[:at], argv[at + 1 :]
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command is None:
        parser.print_help()
        return EXIT_ERROR
    if pytest_args and args.command == "check":
        parser.error("check reads records; pytest arguments go to `warngate run`")
    _utf8_stdout()
    root = (args.root or Path.cwd()).resolve()
    try:
        config = load_config(root)
        selection = Selection(
            select=_split(args.select) if args.select else config.select,
            ignore_messages=[*config.ignore_messages, *args.ignore_message],
            ignore_paths=[*config.ignore_paths, *args.ignore_path],
            project_only=args.project_only or config.project_only,
        )
        pytest_args = [*config.pytest_args, *pytest_args]
        if args.command == "forecast":
            return _forecast(args, root, selection, pytest_args)
        return _gate(args, root, config, selection, pytest_args)
    except (ConfigError, ReportError, BaselineError, RunError) as exc:
        return _error(str(exc))


def _split(text: str) -> list[str]:
    return [part.strip() for part in text.split(",") if part.strip()]


def _record(args, root: Path, python: str, pytest_args: list[str], record_dir: Path | None = None) -> Run:
    outcome = run_pytest(python, root, pytest_args, outdir=record_dir, keep_filters=args.keep_filters)
    try:
        return load_run([outcome.outdir], root)
    finally:
        if record_dir is None:
            shutil.rmtree(outcome.outdir, ignore_errors=True)


def _gate(args, root: Path, config: Config, selection: Selection, pytest_args: list[str]) -> int:
    baseline_path = args.baseline or config.baseline
    if args.update_baseline and baseline_path is None:
        return _error("--update-baseline needs --baseline FILE or [tool.warngate] baseline")
    if args.keep_stale and not args.update_baseline:
        return _error("--keep-stale only goes with --update-baseline")
    # Read the baseline before running the tests, so a bad file fails fast.
    baseline = None
    if baseline_path is not None and not args.update_baseline:
        baseline = load_baseline(baseline_path)
    if args.command == "run":
        run = _record(args, root, args.python, pytest_args, args.record_dir)
    else:
        run = load_run(args.paths, args.root.resolve() if args.root else None)
    findings = selection.apply(run.findings)

    if args.update_baseline:
        keep = None
        if args.keep_stale and baseline_path.exists():
            keep = load_baseline(baseline_path)
        n = write_baseline(baseline_path, findings, run.root, keep)
        print(f"warngate: wrote {n} {'entry' if n == 1 else 'entries'} to {baseline_path}", file=sys.stderr)
        return EXIT_OK

    result = split(findings, baseline or {}, run.root)
    if args.format == "json":
        print(json.dumps(output.gate_json(run, result), indent=2, ensure_ascii=False))
    elif args.format == "github":
        text = output.github_gate(run, result, args.show_baselined)
        if text:
            print(text)
        print(output.gate_summary(run, result))
        output.write_step_summary(output.summary_gate(run, result))
    else:
        print(output.text_gate(run, result, args.show_baselined))
    return EXIT_NEW if result.new else EXIT_OK


def _forecast(args, root: Path, selection: Selection, pytest_args: list[str]) -> int:
    if args.next is None and not args.next_python:
        return _error("forecast needs --next-python PY (or --next DIR with records)")
    # A module that imports a removed module fails to collect; the rest of
    # the suite should still run on the next Python.
    if "--continue-on-collection-errors" not in pytest_args:
        pytest_args = ["--continue-on-collection-errors", *pytest_args]
    if args.current is not None:
        current = load_run([args.current], root)
    else:
        print(f"warngate: running the tests on {args.python}", file=sys.stderr)
        current = _record(args, root, args.python, pytest_args)
    if args.next is not None:
        nxt = load_run([args.next], root)
    else:
        print(f"warngate: running the tests on {args.next_python}", file=sys.stderr)
        nxt = _record(args, root, args.next_python, pytest_args)
    result = forecast(current, nxt, selection.apply(current.findings), selection.apply(nxt.findings))
    if args.format == "json":
        print(json.dumps(output.forecast_json(result), indent=2, ensure_ascii=False))
    elif args.format == "github":
        text = output.github_forecast(result)
        if text:
            print(text)
        print(output.forecast_summary(result))
        output.write_step_summary(output.summary_forecast(result))
    else:
        print(output.text_forecast(result))
    return EXIT_NEW if args.strict and result.broken else EXIT_OK


def _utf8_stdout() -> None:
    """Messages quote code, which may not fit a Windows console's code page."""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="backslashreplace")  # type: ignore[attr-defined]
        except (AttributeError, ValueError):
            pass
