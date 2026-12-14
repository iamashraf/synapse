"""The empty-scan canary: run every test that lists a repo folder with those listings emptied. A scan test that still
passes checks nothing when its folder moves, so it must fail here. Part of every pre-merge gate (full tier)."""
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

from scan_roots import ROOT
from scripts import run_tests as rt

TESTS = ROOT / "tests"
SHARD_TIMEOUT = 900
LISTS = re.compile(r"\.(glob|rglob|iterdir|walk)\(|os\.listdir|glob\.i?glob")
# test_setup_e2e fingerprints the owner's optional .pki, .secrets and .env: absent on a clean checkout, so empty is a valid world
ALLOWED = {"test_setup_e2e.py"}


def canary_rows(repo: Path, files: list[str], marks: str, tmp: Path, jobs: int = 1) -> list[dict]:
    """One row per test (id, outcome, the listings it made) from the files run in `jobs` parallel processes with every repo listing emptied."""
    procs = []
    for i, group in enumerate(rt.shards(files, jobs)):  # balanced by recorded time: a stride gave one process a third of the work
        out = tmp / f"canary{i}.jsonl"
        env = os.environ | {"SCANEMPTY_REPO": str(repo), "SCANEMPTY_OUT": str(out), "PYTHONPATH": str(TESTS), "PYTHONDONTWRITEBYTECODE": "1"}
        cmd = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-p", "scanempty", "-o", "empty_parameter_set_mark=skip", "--continue-on-collection-errors", "-m", marks,
               *group]
        procs.append((out, subprocess.Popen(cmd, cwd=repo, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)))
    rows = []
    try:
        for out, proc in procs:
            log, _ = proc.communicate(timeout=SHARD_TIMEOUT)  # the shard timeout of scripts/run_tests.py
            assert proc.returncode in (0, 1, 5), log[-1500:]  # 1: tests failed (the point); 2, 3, 4: pytest itself broke, so files were not canaried
            assert out.exists(), log[-1500:]  # the plugin opens it at start: missing means pytest never started
            got = [json.loads(line) for line in out.read_text().splitlines()]
            # a file that fails to collect also exits 1 and runs no test, so it was not canaried
            assert not [r["id"] for r in got if r["outcome"] == "collect error"], log[-1500:]
            rows += got
    finally:  # a timeout or a failed check: no shard keeps running after this test
        for _, proc in procs:
            if proc.poll() is None:
                proc.kill()
                proc.wait()
    return rows


def vacuous_passes(repo: Path, files: list[str], marks: str, tmp: Path, jobs: int = 1) -> list[str]:
    """Ids of tests that listed a folder under `repo`, got nothing, and passed."""
    rows = canary_rows(repo, files, marks, tmp, jobs)
    return sorted(r["id"] for r in rows if r["hits"] and r["outcome"] == "passed" and r["id"].split("::")[0].rpartition("/")[2] not in ALLOWED)


def test_the_canary_flags_a_scan_that_passes_with_nothing_to_scan(tmp_path):
    repo = (tmp_path / "repo").resolve()
    (repo / "tests").mkdir(parents=True)
    (repo / "pkg").mkdir()
    (repo / "pkg" / "a.py").write_text("x = 1\n")
    (repo / "tests" / "test_scan.py").write_text(
        "from pathlib import Path\nROOT = Path(__file__).resolve().parent.parent\n\n"
        "def test_vacuous():\n    assert [p for p in (ROOT / 'pkg').rglob('*.py') if 'bad' in p.read_text()] == []\n\n"
        "def test_with_a_floor():\n    assert len(list((ROOT / 'pkg').rglob('*.py'))) >= 1\n\n"
        "def test_no_listing():\n    assert True\n")
    assert vacuous_passes(repo, ["tests/test_scan.py"], "not claude", tmp_path) == ["tests/test_scan.py::test_vacuous"]


def scratch_repo(tmp_path, **tests) -> Path:
    repo = (tmp_path / "repo").resolve()
    (repo / "tests").mkdir(parents=True)
    for name, source in tests.items():
        (repo / "tests" / f"{name}.py").write_text(source)
    return repo


def test_a_file_that_fails_to_collect_fails_the_canary(tmp_path):
    """pytest exits 1 for a collection error as for a failed test: the canary must not take that file as canaried."""
    repo = scratch_repo(tmp_path, test_broken="import no_such_module\n\ndef test_a():\n    pass\n",
                        test_empty="import pytest\nfrom pathlib import Path\nFILES = sorted(Path(__file__).parent.glob('*.py'))\n\n"
                                   "@pytest.mark.parametrize('f', FILES)\ndef test_each(f):\n    pass\n\n"
                                   "def test_second():\n    assert all(p for p in Path(__file__).parent.glob('*.py') if not p)\n")
    (repo / "pytest.ini").write_text("[pytest]\nempty_parameter_set_mark = fail_at_collect\n")
    with pytest.raises(AssertionError, match="test_broken"):
        canary_rows(repo, ["tests/test_broken.py"], "not claude", tmp_path)
    (second := tmp_path / "second").mkdir()  # a log of its own: the shard logs append
    # the override lets the file collect: the emptied parametrize skips and its other tests run, so a vacuous one is flagged
    assert vacuous_passes(repo, ["tests/test_empty.py"], "not claude", second) == ["tests/test_empty.py::test_second"]


def test_a_shard_past_the_timeout_stops_every_shard(tmp_path, monkeypatch):
    repo = scratch_repo(tmp_path, **{f"test_{n}": "import time\n\ndef test_hang():\n    time.sleep(120)\n" for n in "ab"})
    monkeypatch.setitem(globals(), "SHARD_TIMEOUT", 3)
    started, real = [], subprocess.Popen
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **k: started.append(real(*a, **k)) or started[-1])
    try:
        with pytest.raises(subprocess.TimeoutExpired):
            canary_rows(repo, ["tests/test_a.py", "tests/test_b.py"], "not claude", tmp_path, jobs=2)
        assert len(started) == 2 and [p.poll() is not None for p in started] == [True, True]
    finally:
        for p in started:
            p.kill()
            p.wait()


LISTINGS = {
    "glob": "list((ROOT / 'pkg').glob('*.py'))",
    "rglob": "list((ROOT / 'pkg').rglob('*.py'))",
    "iterdir": "list((ROOT / 'pkg').iterdir())",
    "walk": "list((ROOT / 'pkg').walk())",
    "os.walk": "list(os.walk(ROOT / 'pkg'))",
    "os.listdir": "os.listdir(ROOT / 'pkg')",
    "glob.glob": "glob.glob(str(ROOT / 'pkg' / '*.py'))",
    "glob.iglob": "list(glob.iglob(str(ROOT / 'pkg' / '*.py')))",
}


def test_each_listing_call_is_emptied_and_named(tmp_path):
    """A test that makes one listing call, and nothing else, is flagged under that call's own name: an unwrapped one cannot hide behind another."""
    repo = (tmp_path / "repo").resolve()
    (repo / "tests").mkdir(parents=True)
    (repo / "pkg").mkdir()
    (repo / "pkg" / "a.py").write_text("x = 1\n")
    ids = {name: f"test_{name.replace('.', '_')}" for name in LISTINGS}
    (repo / "tests" / "test_each.py").write_text(
        "import glob\nimport os\nfrom pathlib import Path\nROOT = Path(__file__).resolve().parent.parent\n\n"
        + "".join(f"def {ids[n]}():\n    {call}\n\n" for n, call in LISTINGS.items()))
    rows = {r["id"].split("::")[1]: r for r in canary_rows(repo, ["tests/test_each.py"], "not claude", tmp_path)}
    for name, test in ids.items():
        assert [h.split(" ", 1)[1] for h in rows[test]["hits"]] == [name], (name, rows[test])


@pytest.mark.slow
def test_no_scan_test_passes_with_its_listings_emptied(tmp_path):
    files = sorted(f"tests/{p.name}" for p in TESTS.glob("test_*.py") if p.name != Path(__file__).name and LISTS.search(p.read_text()))
    assert len(files) >= 60, "the canary found too few scan tests to be a canary"
    marks = rt.default_marks() + " and not load_sensitive and not slow"  # a slow test is not a scan; the full run is already long
    assert vacuous_passes(ROOT, files, marks, tmp_path, jobs=min(os.cpu_count() or 1, 16)) == []
