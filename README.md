# warngate

Teams usually learn about a deprecation when a new Python release removes the
API and their tests break. warngate brings that moment forward:

- **Gate.** It runs your tests, records every `DeprecationWarning`,
  `PendingDeprecationWarning` and `FutureWarning`, and fails CI only on
  warnings that are **not in a baseline**. Old warnings don't block anyone;
  new ones can't slip in.
- **Annotate.** Each new warning is reported on **your line that triggers it**,
  not on the library line that called `warnings.warn`. On GitHub it shows up as
  an annotation on the pull request.
- **Forecast.** It runs your tests on the next CPython pre-release too, and
  tells you which of today's warnings **become errors there**, matched by the
  line that fails.

```console
$ warngate forecast --next-python .venv-3.16/bin/python
Warnings today that are errors on Python 3.16.0a2:
  src/demo/__init__.py:7: DeprecationWarning: 'asyncio.get_event_loop_policy' is deprecated and slated for removal in Python 3.16
      emitted by asyncio/events.py:808 (stdlib)
      seen in tests/test_demo.py::test_legacy
      becomes AttributeError: module 'asyncio' has no attribute 'get_event_loop_policy'
      in tests/test_demo.py::test_legacy
  src/demo/__init__.py:15: DeprecationWarning: 'asyncio.iscoroutinefunction' is deprecated and slated for removal in Python 3.16; use inspect.iscoroutinefunction() instead
      emitted by asyncio/coroutines.py:23 (stdlib)
      seen in tests/test_demo.py::test_is_async
      becomes AttributeError: module 'asyncio' has no attribute 'iscoroutinefunction'
      in tests/test_demo.py::test_is_async
  src/demo/regex.py:1: DeprecationWarning: module 'sre_compile' is deprecated
      emitted by sre_compile.py:2 (stdlib)
      seen in test collection (an import)
      becomes ModuleNotFoundError: No module named 'sre_compile'
      in tests/test_regex.py
warngate forecast, Python 3.14.9 -> 3.16.0a2: 3 warnings become errors, 0 errors with no warning, 0 due for removal, 0 new on 3.16.0a2
```

## Install

```bash
pip install warngate
```

warngate has no dependencies. Install it in the environment that runs your
tests: it drives pytest there.

## Gate on new warnings

```bash
warngate run                                  # run pytest, list every warning, exit 1 if any
warngate run --baseline warngate.json --update-baseline   # accept today's warnings
warngate run --baseline warngate.json         # exit 1 only on new ones
warngate run --baseline warngate.json -- tests -x -n auto # arguments after -- go to pytest
```

The baseline lists each warning by file, enclosing function, message and the
text of the line, **not by line number**, so code moving up or down does not
make an old warning new. A second copy of a deprecated call in the same
function is new.

Already running pytest in CI? Record during that run instead of running the
tests twice:

```bash
pytest --warngate-dir .warngate               # the plugin loads automatically
warngate check .warngate --baseline warngate.json
```

## Forecast the next Python

```bash
python3.16 -m venv .venv-next
.venv-next/bin/pip install -e . pytest
warngate forecast --next-python .venv-next/bin/python
```

The report has four parts:

| Section | Meaning |
|---|---|
| Warnings today that are errors on Python X | A warning today and a test error on X at the same project line. Fix these first. |
| Errors on Python X with no warning today | Tests that pass today and fail on X with no warning first: a removal nobody announced, or a regression to report upstream. |
| Due for removal by Python X | The message names X or earlier as the removal version, but no test failed: an untested path, or a postponed removal. |
| New deprecation warnings on Python X | The next round of removals. |

`--strict` makes the forecast exit 1 when anything breaks.

## GitHub Actions

```yaml
- uses: actions/setup-python@v7
  with:
    python-version: "3.15"
- run: pip install -e . pytest
- uses: thejesh23/warngate@v0.1.0
  with:
    baseline: warngate.json
```

A scheduled job can forecast the next Python:

```yaml
- uses: thejesh23/warngate@v0.1.0
  with:
    command: forecast
    next-python-version: "3.16"   # installed with pre-releases allowed
    install: "-e .[test]"         # pip install into a fresh 3.16 environment
```

Inputs: `command` (`run` or `forecast`), `python`, `baseline`, `pytest-args`,
`args`, `next-python-version`, `next-python`, `install`, `working-directory`.

## Configuration

```toml
[tool.warngate]
baseline = "warngate.json"
select = ["DeprecationWarning", "PendingDeprecationWarning", "FutureWarning"]
ignore-messages = ["^pkg_resources is deprecated"]   # regular expressions
ignore-paths = ["vendor/*"]                          # site or emitter path
project-only = false     # true: skip warnings with no project code on the stack
pytest-args = ["tests"]
```

See [docs/reference.md](docs/reference.md) for every option, the exit codes,
and how a warning is matched to a line.

## License

MIT
