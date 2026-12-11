# warngate reference

## Commands

| Command | What it does |
|---|---|
| `warngate run [OPTIONS] [-- PYTEST-ARGS]` | Run pytest with the recording plugin, then gate. |
| `warngate check DIR... [OPTIONS]` | Gate what `pytest --warngate-dir DIR` recorded. |
| `warngate forecast --next-python PY [OPTIONS] [-- PYTEST-ARGS]` | Run on two Pythons and report what breaks on the second. |

### Gate options (`run`, `check`)

| Option | Meaning |
|---|---|
| `--baseline FILE` | Accepted warnings. Default: `[tool.warngate] baseline`. |
| `--update-baseline` | Write this run's warnings to the baseline and exit 0. |
| `--keep-stale` | With `--update-baseline`: keep entries this run did not see, for one baseline shared by several Pythons. |
| `--show-baselined` | Also list warnings in the baseline (GitHub: as notices). |

### Options for every command

| Option | Meaning |
|---|---|
| `--format text\|json\|github` | `github` prints workflow annotations and writes a job summary. |
| `--select A,B` | Warning classes to report, subclasses included. |
| `--ignore-message REGEX` | Skip warnings whose message matches (repeatable). |
| `--ignore-path GLOB` | Skip warnings whose site or emitter path matches (repeatable). |
| `--project-only` | Skip warnings with no project code on the stack. |
| `--root DIR` | The project folder. Default: the current folder. |

### Run options (`run`, `forecast`)

| Option | Meaning |
|---|---|
| `--python PY` | The Python whose environment has pytest and the project. Default: the one running warngate. |
| `--keep-filters` | Keep the project's warning filters (see below). |
| `--record-dir DIR` | `run` only: keep the raw records here. |

### Forecast options

| Option | Meaning |
|---|---|
| `--next-python PY` | The next Python, with pytest and the project installed. |
| `--current DIR`, `--next DIR` | Use records made earlier (with `--warngate-dir`) instead of running. |
| `--strict` | Exit 1 when a warning becomes an error, or a test breaks with no warning. |

Forecast adds `--continue-on-collection-errors` to pytest, so a test module
that imports a removed module does not stop the rest of the suite.

## Exit codes

| Code | Meaning |
|---|---|
| 0 | No new warnings (forecast: always, unless `--strict`). |
| 1 | New warnings, or `forecast --strict` found breakage. |
| 2 | Bad input, or pytest could not run (no tests collected, interrupted, usage error). |
| 3 | A warngate bug; please report it. |

Failing tests do not change the exit code; your normal test job reports those.

## How a warning is matched to a line

The plugin wraps `warnings._showwarnmsg`. Python calls it for every warning
that is shown, whether it came from `warnings.warn` or from C code, while the
stack that caused the warning is still live. The plugin keeps:

- the **site**: the warning's own location if that is project code (the
  library passed a correct `stacklevel`), otherwise the innermost project
  frame on the stack. This is the line annotated;
- the **emitter**: the code that called `warnings.warn`, labelled
  `project`, `stdlib`, `package` or `other`;
- up to 12 project frames, which forecast matches against tracebacks.

Project code is anything under the root except installed packages
(site-packages, `.venv`, `.tox`, `.nox`, `node_modules`). A file installed in
site-packages that also exists in the checkout (at the same path, or under
`src/`) counts as project code, so a non-editable install still points at your
source.

Only warnings that pytest itself records are kept. A warning that a test
expects with `pytest.warns` or `warnings.catch_warnings(record=True)` is not
counted.

### Warning filters

To see every deprecation, the plugin adds `always::DeprecationWarning`,
`always::PendingDeprecationWarning` and `always::FutureWarning` after the
project's own `filterwarnings`. So a project with `filterwarnings = ["error"]`
records its warnings instead of failing. `-W` on the pytest command line still
wins. `--keep-filters` (plugin: `--warngate-keep-filters`) leaves the
project's filters alone.

### pytest-xdist

Each worker writes its own record file; `warngate check` and `warngate run`
merge them.

## Baseline file

```json
{
  "version": 1,
  "warnings": [
    {
      "path": "src/demo/__init__.py",
      "scope": "is_async",
      "category": "DeprecationWarning",
      "message": "'asyncio.iscoroutinefunction' is deprecated and slated for removal in Python 3.16; use inspect.iscoroutinefunction() instead",
      "code": "return asyncio.iscoroutinefunction(fn)",
      "count": 1
    }
  ]
}
```

Object addresses (`0x7f…`), pytest temporary folders and the checkout's own
path are normalized in messages. A warning with no project frame is stored
with `"path": "<external>"` and the emitter's path as `code`.

Messages differ between Python versions, so gate on one Python (usually the
newest), or build a shared baseline with `--update-baseline --keep-stale` on
each.

## Forecast matching

A warning on today's Python **becomes an error** on the next one when a test
that passes today fails there and either:

- the innermost project frame of the failure is the warning's site, or
- the warning's site is anywhere in the failure's project frames and the same
  test triggered the warning.

For a test module that fails to import, the plugin reads the real
`ImportError` behind pytest's `CollectError`.

**Due for removal** reads the message: "removed in Python 3.16", "slated for
removal in Python 3.16"; or "removed in 3.16" when the standard library emits
it (a bare version from a third-party package is its own version, not
Python's).

## pytest plugin options

The plugin is registered as `warngate` and is idle unless `--warngate-dir` is given.

| Option | Meaning |
|---|---|
| `--warngate-dir DIR` | Record to JSON files in DIR (one per process). |
| `--warngate-root PATH` | The project folder. Default: pytest's rootdir. |
| `--warngate-keep-filters` | Leave the project's warning filters alone. |

`warngate run --python` copies the plugin next to the tests, so it runs on
Pythons where warngate itself is not installed (Python 3.9 or newer).
