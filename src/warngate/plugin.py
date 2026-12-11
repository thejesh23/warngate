"""The pytest plugin that records warnings with the line that triggered them.

pytest loads it through the ``pytest11`` entry point, but it stays idle until
``--warngate-dir DIR`` is given. Then it:

* wraps ``warnings._showwarnmsg``, which both ``warnings.warn`` and C code
  (``PyErr_WarnEx``) call while the warning's stack is still live, and stamps
  each warning with the frames that led to it;
* keeps only the warnings pytest itself records for a test (so a warning
  caught by ``pytest.warns`` or ``catch_warnings`` is not counted);
* records test and collection errors, for ``warngate forecast``;
* writes one JSON part file per process to DIR (so pytest-xdist workers each
  write their own), which ``warngate check`` merges.

This file must run on any Python the tests run on, without warngate itself
installed: ``warngate run --python`` copies it next to the tests. So it uses
only the standard library and pytest, and Python 3.9 syntax.
"""

from __future__ import annotations

import json
import os
import sys
import sysconfig
import warnings

FORMAT = 1
PROJECT = "project"
#: Filters added unless --warngate-keep-filters, so that a deprecation is
#: recorded every time it happens instead of raising or being hidden.
FILTERS = (
    "always::DeprecationWarning",
    "always::PendingDeprecationWarning",
    "always::FutureWarning",
)
#: Project frames kept per warning or error, innermost first.
MAX_FRAMES = 12
#: Test ids kept per warning.
MAX_NODEIDS = 5
_STAMP = "_warngate_stamp"
_HERE = os.path.normcase(os.path.realpath(__file__)).rsplit(".", 1)[0]
_LIBRARY_PARTS = ("site-packages", "dist-packages")
#: Folders inside a project that hold other people's code.
_SKIP_DIRS = {".venv", "venv", ".tox", ".nox", "node_modules", ".eggs", "__pypackages__"}


def pytest_addoption(parser):
    group = parser.getgroup("warngate", "record deprecation warnings for warngate")
    group.addoption(
        "--warngate-dir",
        default=None,
        metavar="DIR",
        help="Record warnings and errors as JSON files in DIR (turns the plugin on).",
    )
    group.addoption(
        "--warngate-root",
        default=None,
        metavar="PATH",
        help="The project folder: frames under it are project code (default: pytest's rootdir).",
    )
    group.addoption(
        "--warngate-keep-filters",
        action="store_true",
        default=False,
        help="Keep the project's warning filters instead of recording every deprecation.",
    )


def pytest_configure(config):
    outdir = config.getoption("warngate_dir", None)
    if not outdir:
        return
    if not config.getoption("warngate_keep_filters", False):
        # ini filters added last take precedence over the project's own ini
        # filters (an explicit -W on the command line still wins).
        for line in FILTERS:
            config.addinivalue_line("filterwarnings", line)
    root = config.getoption("warngate_root", None) or str(config.rootpath)
    recorder = Recorder(root, outdir, config)
    config.pluginmanager.register(recorder, "warngate-recorder")
    recorder.install()


class Paths:
    """Decide which files are the project's, and name them relative to it."""

    def __init__(self, root: str) -> None:
        self.root = os.path.normcase(os.path.realpath(root))
        #: folder -> True for installed packages, False for the stdlib.
        libs: dict[str, bool] = {}
        try:
            found = sysconfig.get_paths()
        except Exception:  # noqa: BLE001 - odd installs
            found = {}
        for name in ("stdlib", "platstdlib", "purelib", "platlib"):
            if found.get(name):
                libs[os.path.normcase(os.path.realpath(found[name]))] = name in ("purelib", "platlib")
        for path in sys.path:
            parts = set(os.path.normcase(path).replace("\\", "/").split("/"))
            if parts & set(_LIBRARY_PARTS):
                libs[os.path.normcase(os.path.realpath(path))] = True
        # Longest first, so a venv's site-packages wins over its parent.
        self.libs = sorted(libs.items(), key=lambda item: len(item[0]), reverse=True)
        self._cache: dict[str, tuple[str, str]] = {}

    def classify(self, filename: str) -> tuple[str, str]:
        """Return (name, kind). kind is "project", "stdlib", "package" (an
        installed distribution) or "other". A project name is relative to the
        root with ``/``; stdlib and package names are relative to their
        folder, so they stay the same across machines."""
        try:
            return self._cache[filename]
        except KeyError:
            pass
        result = self._classify(filename)
        self._cache[filename] = result
        return result

    def _classify(self, filename: str) -> tuple[str, str]:
        if not filename or filename.startswith("<"):
            return filename or "<unknown>", "other"
        real = os.path.normcase(os.path.realpath(filename))
        if real.rsplit(".", 1)[0] == _HERE:
            return "<warngate>", "other"
        lib = next(((d, installed) for d, installed in self.libs if _inside(real, d)), None)
        if lib is not None:
            rel = os.path.relpath(real, lib[0]).replace("\\", "/")
            if lib[1]:
                # The project installed without -e: map it back to the checkout.
                for prefix in ("", "src/"):
                    if os.path.isfile(os.path.join(self.root, prefix + rel)):
                        return prefix + rel, PROJECT
            return rel, "package" if lib[1] else "stdlib"
        if _inside(real, self.root):
            rel = os.path.relpath(real, self.root).replace("\\", "/")
            parts = rel.split("/")
            if not (set(parts[:-1]) & (_SKIP_DIRS | set(_LIBRARY_PARTS))):
                return rel, PROJECT
            return rel, "package"
        return filename.replace("\\", "/"), "other"


def _inside(path: str, folder: str) -> bool:
    return path == folder or path.startswith(folder.rstrip(os.sep) + os.sep)


class Recorder:
    def __init__(self, root: str, outdir: str, config) -> None:
        self.paths = Paths(root)
        self.outdir = outdir
        self.config = config
        self.warnings: dict[tuple, dict] = {}
        self.errors: list[dict] = []
        self.exitstatus = None
        self._orig = None
        self._written = False

    @property
    def controller(self) -> bool:
        """Under pytest-xdist the controller gets copies of the workers'
        warnings without our stamp; the workers write their own files.
        (xdist registers "dsession" after our pytest_configure, so ask late.)"""
        return self.config.pluginmanager.hasplugin("dsession")

    # -- capture --------------------------------------------------------

    def install(self) -> None:
        orig = warnings._showwarnmsg  # type: ignore[attr-defined]
        self._orig = orig
        paths = self.paths

        def _showwarnmsg(msg):
            try:
                setattr(msg, _STAMP, _stamp(paths, sys._getframe(1)))
            except Exception:  # noqa: BLE001 - never break the warning itself
                pass
            return orig(msg)

        _showwarnmsg._warngate = True  # type: ignore[attr-defined]
        warnings._showwarnmsg = _showwarnmsg  # type: ignore[attr-defined]

    def uninstall(self) -> None:
        if self._orig is not None and getattr(warnings._showwarnmsg, "_warngate", False):  # type: ignore[attr-defined]
            warnings._showwarnmsg = self._orig  # type: ignore[attr-defined]
        self._orig = None

    def pytest_warning_recorded(self, warning_message, when, nodeid, location):
        stamp = getattr(warning_message, _STAMP, None)
        if stamp is None:
            if self.controller:
                return
            stamp = (None, [])
        emitter, frames = stamp
        category = warning_message.category
        filename, kind = self.paths.classify(warning_message.filename or "")
        lineno = warning_message.lineno or 0
        if kind == PROJECT:
            scope = next((f[2] for f in frames if f[0] == filename and f[1] == lineno), "")
            site = [filename, lineno, scope]
        elif frames:
            site = list(frames[0])
        else:
            site = None
        message = str(warning_message.message)
        key = (
            category.__module__,
            category.__qualname__,
            message,
            filename,
            lineno,
            tuple(site) if site else None,
        )
        entry = self.warnings.get(key)
        if entry is None:
            entry = self.warnings[key] = {
                "category": category.__qualname__,
                "module": category.__module__,
                "mro": [c.__qualname__ for c in category.__mro__ if issubclass(c, Warning)],
                "message": message,
                "filename": filename,
                "lineno": lineno,
                "site": site,
                "emitter": emitter,
                "frames": [list(f) for f in frames],
                "count": 0,
                "nodeids": [],
                "when": [],
            }
        entry["count"] += 1
        if nodeid and nodeid not in entry["nodeids"] and len(entry["nodeids"]) < MAX_NODEIDS:
            entry["nodeids"].append(nodeid)
        if when not in entry["when"]:
            entry["when"].append(when)

    def pytest_exception_interact(self, node, call, report):
        excinfo = call.excinfo
        if excinfo is None:
            return
        exc = excinfo.value
        frames = self._project_frames(excinfo.tb)
        # pytest reports a module that fails to import as its own
        # CollectError, raised from the real ImportError: use the cause.
        seen = {id(exc)}
        while not frames:
            cause = exc.__cause__ or exc.__context__
            if cause is None or id(cause) in seen:
                break
            seen.add(id(cause))
            cause_frames = self._project_frames(cause.__traceback__)
            if cause_frames:
                exc, frames = cause, cause_frames
            else:
                exc = cause
        if not frames:
            exc = excinfo.value
        try:
            message = str(exc)
        except Exception:  # noqa: BLE001
            message = "<unprintable>"
        self.errors.append(
            {
                "nodeid": getattr(report, "nodeid", "") or getattr(node, "nodeid", ""),
                "when": getattr(report, "when", None) or "collect",
                "type": type(exc).__qualname__,
                "message": message[:2000],
                "frames": frames[:MAX_FRAMES],
            }
        )

    def _project_frames(self, tb) -> list:
        """Project frames of a traceback, innermost first."""
        frames = []
        while tb is not None:
            name, kind = self.paths.classify(tb.tb_frame.f_code.co_filename)
            if kind == PROJECT:
                frames.append([name, tb.tb_lineno])
            tb = tb.tb_next
        frames.reverse()
        return frames

    # -- output ---------------------------------------------------------

    def pytest_sessionfinish(self, session, exitstatus):
        self.exitstatus = int(exitstatus)
        self.write()

    def pytest_unconfigure(self, config):
        self.uninstall()
        self.write()

    def write(self) -> None:
        if self._written:
            return
        self._written = True
        workerinput = getattr(self.config, "workerinput", None)
        data = {
            "format": FORMAT,
            "python": sys.version.split()[0],
            "implementation": sys.implementation.name,
            "root": self.paths.root,
            "worker": workerinput.get("workerid") if workerinput else None,
            "controller": self.controller,
            "exitstatus": self.exitstatus,
            "warnings": list(self.warnings.values()),
            "errors": self.errors,
        }
        os.makedirs(self.outdir, exist_ok=True)
        name = "part-{}-{}.json".format(os.getpid(), data["worker"] or "main")
        tmp = os.path.join(self.outdir, name + ".tmp")
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=1)
        os.replace(tmp, os.path.join(self.outdir, name))


def _stamp(paths: Paths, frame) -> tuple:
    """(emitter, project frames) for a warning being shown from ``frame``.

    The emitter is the innermost frame outside the warnings machinery: the
    code that called ``warnings.warn``, or Python code that called the C
    function that warned. Project frames are innermost first."""
    emitter = None
    frames = []
    while frame is not None:
        code = frame.f_code
        name, kind = paths.classify(code.co_filename)
        if emitter is None:
            base = os.path.basename(code.co_filename)
            if base not in ("warnings.py", "_py_warnings.py") and name != "<warngate>":
                emitter = [name, frame.f_lineno, kind]
        if emitter is not None and kind == PROJECT:
            # The enclosing function tells two identical lines in one file
            # apart, in a way that survives code moving up or down.
            frames.append((name, frame.f_lineno, getattr(code, "co_qualname", code.co_name)))
            if len(frames) >= MAX_FRAMES:
                break
        frame = frame.f_back
    return emitter, frames
