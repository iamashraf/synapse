"""pytest plugin for the empty-scan canary (tests/test_scan_canary.py): every directory listing of a path under
SCANEMPTY_REPO made from a tests/ frame returns nothing. A test that listed such a path and still passed checks nothing
once its folder moves. One JSON line per test goes to SCANEMPTY_OUT: its id, outcome and the listings it made (where, and which call)."""
import glob as _glob
import json
import os
import pathlib
import sys

REPO = os.environ["SCANEMPTY_REPO"]
TESTS = os.path.join(REPO, "tests") + os.sep
OUT = os.environ["SCANEMPTY_OUT"]
hits = []
_fd = os.open(OUT, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o644)  # opened now: a test that guards open() would refuse it later
_write = os.write


def _from_tests():
    f = sys._getframe(2)
    while f:
        fn = f.f_code.co_filename
        if fn.startswith(TESTS) and not fn.endswith("conftest.py"):
            return f"{os.path.basename(fn)}:{f.f_lineno}"
        if fn.startswith(REPO + "/synapse") or fn.startswith(REPO + "/scripts"):
            return None  # product code listing: not the test's own scan
        f = f.f_back
    return None


def _repo_path(p):
    try:
        s = os.path.abspath(os.fspath(p) if not isinstance(p, int) else "")
    except TypeError:
        return False
    return s.startswith(REPO + os.sep) and "/.venv/" not in s


def _wrap(name, real, empty, path_of):
    def w(*a, **k):
        if a or k:
            p = path_of(a, k)
            if p is not None and _repo_path(p):
                where = _from_tests()
                if where:
                    hits.append(f"{where} {name}")
                    return empty()
        return real(*a, **k)
    return w


pathlib.Path.glob = _wrap("glob", pathlib.Path.glob, lambda: iter(()), lambda a, k: a[0])
pathlib.Path.rglob = _wrap("rglob", pathlib.Path.rglob, lambda: iter(()), lambda a, k: a[0])
pathlib.Path.iterdir = _wrap("iterdir", pathlib.Path.iterdir, lambda: iter(()), lambda a, k: a[0])
pathlib.Path.walk = _wrap("walk", pathlib.Path.walk, lambda: iter(()), lambda a, k: a[0])
os.walk = _wrap("os.walk", os.walk, lambda: iter(()), lambda a, k: a[0] if a else k.get("top"))
os.listdir = _wrap("os.listdir", os.listdir, lambda: [], lambda a, k: a[0] if a else ".")
_glob.glob = _wrap("glob.glob", _glob.glob, lambda: [], lambda a, k: os.path.dirname(a[0]) or ".")
_glob.iglob = _wrap("glob.iglob", _glob.iglob, lambda: iter(()), lambda a, k: os.path.dirname(a[0]) or ".")


def pytest_runtest_setup(item):
    hits.clear()


def pytest_runtest_logreport(report):
    if report.when == "call" or (report.when == "setup" and report.outcome != "passed"):
        _write(_fd, (json.dumps({"id": report.nodeid, "outcome": report.outcome, "hits": sorted(set(hits))}) + "\n").encode())


def pytest_collectreport(report):
    if report.failed:  # the file's tests never ran with their listings emptied
        row = {"id": report.nodeid, "outcome": "collect error", "hits": []}
        _write(_fd, (json.dumps(row) + "\n").encode())
