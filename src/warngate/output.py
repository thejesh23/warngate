"""Text, JSON and GitHub Actions output."""

from __future__ import annotations

import os
from pathlib import Path

from .baseline import Split
from .forecast import Forecast
from .report import Finding, Frame, Run, Failure


def _plural(n: int, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


def _tests(f: Finding) -> str:
    if f.nodeids:
        shown = ", ".join(f.nodeids)
    elif "collect" in f.when:
        shown = "test collection (an import)"
    elif "config" in f.when:
        shown = "pytest startup"
    else:
        shown = "(no test id)"
    extra = f.count - 1
    return f"seen {_plural(f.count, 'time')} in {shown}" if extra > 0 else f"seen in {shown}"


def _emitted(f: Finding) -> str:
    if f.emitter is None:
        return ""
    if f.site is not None and f.emitter.path == f.site.path and f.emitter.line == f.site.line:
        return ""
    return f"emitted by {f.emitter} ({f.emitter_kind})"


# -- text -------------------------------------------------------------------


def text_finding(f: Finding, label: str = "") -> str:
    head = f"{f.where()}: {f.category}: {f.message}"
    if label:
        head += f" [{label}]"
    details = [d for d in (_emitted(f), _tests(f)) if d]
    return head + "".join(f"\n    {d}" for d in details)


def text_gate(run: Run, split: Split, show_baselined: bool = False) -> str:
    out = [text_finding(f, "new") for f in split.new]
    if show_baselined:
        out.extend(text_finding(f, "baseline") for f in split.baselined)
    out.append(gate_summary(run, split))
    return "\n".join(out)


def gate_summary(run: Run, split: Split) -> str:
    total = len(split.new) + len(split.baselined)
    parts = [f"warngate: {_plural(total, 'deprecation warning')} on Python {run.python}"]
    detail = [f"{len(split.new)} new"]
    if split.baselined:
        detail.append(f"{len(split.baselined)} in the baseline")
    stale = sum(n for _, n in split.stale)
    if stale:
        detail.append(f"{stale} baseline {'entry' if stale == 1 else 'entries'} no longer seen")
    if run.exitstatus == 1:
        detail.append("some tests failed")
    return parts[0] + " (" + ", ".join(detail) + ")"


def text_forecast(fc: Forecast) -> str:
    out: list[str] = []
    nxt = fc.next.python
    if fc.breaks:
        out.append(f"Warnings today that are errors on Python {nxt}:")
        for b in fc.breaks:
            out.append("  " + text_finding(b.warning).replace("\n", "\n  "))
            out.append(f"      becomes {b.error.type}: {_short(b.error.message)}")
            out.append(f"      in {_failing(b.errors)}")
    if fc.unwarned:
        out.append(f"Errors on Python {nxt} with no warning today:")
        for u in fc.unwarned:
            out.append(f"  {u.site or '<outside the project>'}: {u.type}: {_short(u.message)}")
            out.append(f"      in {_failing(u.errors)}")
    if fc.due:
        out.append(f"Due for removal by Python {nxt}, but no test failed there:")
        out.extend("  " + text_finding(f).replace("\n", "\n  ") for f in fc.due)
    if fc.new:
        out.append(f"New deprecation warnings on Python {nxt} (errors in a later release):")
        out.extend("  " + text_finding(f).replace("\n", "\n  ") for f in fc.new)
    out.append(forecast_summary(fc))
    return "\n".join(out)


def forecast_summary(fc: Forecast) -> str:
    return (
        f"warngate forecast, Python {fc.current.python} -> {fc.next.python}: "
        f"{_plural(len(fc.breaks), 'warning')} become errors, "
        f"{_plural(len(fc.unwarned), 'error')} with no warning, "
        f"{len(fc.due)} due for removal, {len(fc.new)} new on {fc.next.python}"
    )


def _short(message: str, limit: int = 200) -> str:
    message = " ".join(message.split())
    return message if len(message) <= limit else message[: limit - 1] + "…"


def _failing(errors: list[Failure]) -> str:
    ids = sorted({e.nodeid for e in errors})
    shown = ", ".join(ids[:3])
    return shown + (f" and {len(ids) - 3} more" if len(ids) > 3 else "")


# -- JSON -------------------------------------------------------------------


def frame_json(frame: Frame | None):
    return None if frame is None else {"path": frame.path, "line": frame.line}


def finding_json(f: Finding) -> dict:
    return {
        "path": f.site.path if f.site else None,
        "line": f.site.line if f.site else None,
        "scope": f.site.scope if f.site else None,
        "category": f.category,
        "message": f.message,
        "code": f.code,
        "emitter": frame_json(f.emitter),
        "emitter_kind": f.emitter_kind,
        "count": f.count,
        "tests": f.nodeids,
    }


def error_json(e: Failure) -> dict:
    return {"test": e.nodeid, "when": e.when, "type": e.type, "message": e.message, "frames": [frame_json(fr) for fr in e.frames]}


def gate_json(run: Run, split: Split) -> dict:
    return {
        "python": run.python,
        "pytest_exitstatus": run.exitstatus,
        "new": [finding_json(f) for f in split.new],
        "baselined": [finding_json(f) for f in split.baselined],
        "stale": [
            {"path": p, "scope": scope, "category": c, "message": m, "code": code, "count": n}
            for (p, scope, c, m, code), n in split.stale
        ],
    }


def forecast_json(fc: Forecast) -> dict:
    return {
        "current": fc.current.python,
        "next": fc.next.python,
        "breaks": [{**finding_json(b.warning), "errors": [error_json(e) for e in b.errors]} for b in fc.breaks],
        "unwarned": [
            {"site": frame_json(u.site), "type": u.type, "message": u.message, "errors": [error_json(e) for e in u.errors]}
            for u in fc.unwarned
        ],
        "due": [finding_json(f) for f in fc.due],
        "new": [finding_json(f) for f in fc.new],
        "still": fc.still,
    }


# -- GitHub Actions -----------------------------------------------------------


def _escape_data(text: str) -> str:
    return text.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")


def _escape_property(text: str) -> str:
    return _escape_data(text).replace(":", "%3A").replace(",", "%2C")


def annotation_path(root: Path, path: str) -> str:
    """Annotations need paths relative to the repository root, which is not
    where warngate runs when the package lives in a subfolder."""
    full = (root / path).resolve()
    workspace = os.environ.get("GITHUB_WORKSPACE")
    if workspace:
        try:
            return full.relative_to(Path(workspace).resolve()).as_posix()
        except ValueError:
            pass
    try:
        return full.relative_to(Path.cwd().resolve()).as_posix()
    except ValueError:
        return path


def annotation(level: str, title: str, message: str, root: Path | None = None, site: Frame | None = None) -> str:
    props = []
    if site is not None and root is not None:
        props.append(f"file={_escape_property(annotation_path(root, site.path))}")
        props.append(f"line={site.line}")
    props.append(f"title={_escape_property(title)}")
    return f"::{level} {','.join(props)}::{_escape_data(message)}"


def _detail(f: Finding) -> str:
    lines = [f"{f.category}: {f.message}"]
    lines.extend(d for d in (_emitted(f), _tests(f)) if d)
    return "\n".join(lines)


def github_gate(run: Run, split: Split, show_baselined: bool = False) -> str:
    out = [annotation("error", f"warngate: new {f.category}", _detail(f), run.root, f.site) for f in split.new]
    if show_baselined:
        out.extend(annotation("notice", f"warngate: {f.category} (baseline)", _detail(f), run.root, f.site) for f in split.baselined)
    return "\n".join(out)


def github_forecast(fc: Forecast) -> str:
    nxt = fc.next.python
    root = fc.current.root
    out = []
    for b in fc.breaks:
        msg = f"{_detail(b.warning)}\nOn Python {nxt}: {b.error.type}: {_short(b.error.message)}\nin {_failing(b.errors)}"
        out.append(annotation("error", f"warngate: breaks on Python {nxt}", msg, root, b.warning.site))
    for u in fc.unwarned:
        msg = f"On Python {nxt}: {u.type}: {_short(u.message)} (no warning here on {fc.current.python})\nin {_failing(u.errors)}"
        out.append(annotation("error", f"warngate: breaks on Python {nxt}", msg, root, u.site))
    for f in fc.due:
        out.append(annotation("warning", f"warngate: due for removal by Python {nxt}", _detail(f), root, f.site))
    for f in fc.new:
        out.append(annotation("warning", f"warngate: new on Python {nxt}", _detail(f), root, f.site))
    return "\n".join(out)


def _md(text: str) -> str:
    return _short(text, 300).replace("|", "\\|")


def summary_gate(run: Run, split: Split) -> str:
    lines = [f"### warngate\n\n{gate_summary(run, split)}\n"]
    if split.new:
        lines.append("| Where | Warning | Tests |\n|---|---|---|")
        for f in split.new:
            lines.append(f"| `{f.where()}` | {f.category}: {_md(f.message)} | {_md(', '.join(f.nodeids))} |")
    return "\n".join(lines) + "\n"


def summary_forecast(fc: Forecast) -> str:
    lines = [f"### warngate forecast\n\n{forecast_summary(fc)}\n"]
    if fc.breaks or fc.unwarned:
        lines.append(f"| Where | Today ({fc.current.python}) | On {fc.next.python} |\n|---|---|---|")
        for b in fc.breaks:
            lines.append(f"| `{b.warning.where()}` | {b.warning.category}: {_md(b.warning.message)} | {b.error.type}: {_md(b.error.message)} |")
        for u in fc.unwarned:
            lines.append(f"| `{u.site or '-'}` | (no warning) | {u.type}: {_md(u.message)} |")
    return "\n".join(lines) + "\n"


def write_step_summary(text: str) -> None:
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if not path:
        return
    try:
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(text)
    except OSError:
        pass
