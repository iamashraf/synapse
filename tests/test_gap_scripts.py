"""scripts/enrol_caller and scripts/smoke_call: the order of the steps, the flags passed on, the exit codes and the refusals. No stack, no browser."""
import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _repo(tmp_path, scripts, seed_rc=None, stack_rc=0):
    """A throwaway repo holding the real scripts, a recording scripts/seed and a scripts/stack.sh that exits stack_rc."""
    (tmp_path / "scripts").mkdir(parents=True)
    for s in scripts:
        shutil.copy(ROOT / "scripts" / s, tmp_path / "scripts" / s)
    log = tmp_path / "seed.log"
    rcs = seed_rc or {}
    cases = "".join(f'  {k}) exit {v} ;;\n' for k, v in rcs.items())
    (tmp_path / "scripts/seed").write_text(f'#!/bin/sh\necho "$*" >> "{log}"\ncase "$1" in\n{cases}  *) exit 0 ;;\nesac\n')
    (tmp_path / "scripts/stack.sh").write_text(f"#!/bin/sh\nexit {stack_rc}\n")
    for f in (tmp_path / "scripts").iterdir():
        f.chmod(0o755)
    return log


def _run(tmp_path, script, *args):
    return subprocess.run([str(tmp_path / "scripts" / script), *args], capture_output=True, text=True, timeout=30)


def _seen(log):
    return log.read_text().splitlines() if log.exists() else []


def test_enrol_caller_makes_the_test_callers_only_by_default(tmp_path):
    log = _repo(tmp_path, ["enrol_caller"])
    assert _run(tmp_path, "enrol_caller").returncode == 0 and _seen(log) == ["callers"]


def test_enrol_caller_voice_runs_callers_wavs_voice_in_order_with_the_flag(tmp_path):
    log = _repo(tmp_path, ["enrol_caller"])
    assert _run(tmp_path, "enrol_caller", "--voice", "--check").returncode == 0
    assert _seen(log) == ["callers --check", "wavs --check", "voice --check"]


def test_enrol_caller_keeps_going_on_drift_but_stops_on_a_failure(tmp_path):
    log = _repo(tmp_path, ["enrol_caller"], seed_rc={"callers": 3})
    assert _run(tmp_path, "enrol_caller", "--voice", "--dry-run").returncode == 3 and len(_seen(log)) == 3
    log.unlink()
    other = _repo(tmp_path / "x", ["enrol_caller"], seed_rc={"wavs": 1})
    assert _run(tmp_path / "x", "enrol_caller", "--voice").returncode == 1 and _seen(other) == ["callers", "wavs"]


def test_enrol_caller_refuses_an_unknown_argument(tmp_path):
    log = _repo(tmp_path, ["enrol_caller"])
    r = _run(tmp_path, "enrol_caller", "--demo")
    assert r.returncode == 2 and "usage" in r.stderr and _seen(log) == []


def test_smoke_call_dry_run_prints_the_steps_and_exits_3(tmp_path):
    _repo(tmp_path, ["smoke_call"])
    r = _run(tmp_path, "smoke_call", "--dry-run")
    assert r.returncode == 3 and "node e2e/smoke-call.mjs" in r.stdout


def test_smoke_call_refuses_bad_arguments(tmp_path):
    _repo(tmp_path, ["smoke_call"])
    assert _run(tmp_path, "smoke_call", "--now").returncode == 2


def test_smoke_call_check_names_the_first_missing_prerequisite(tmp_path):
    _repo(tmp_path, ["smoke_call"])
    r = _run(tmp_path, "smoke_call", "--check")
    assert r.returncode == 2 and "npm ci" in r.stderr
    (tmp_path / "e2e/node_modules/@playwright").mkdir(parents=True)
    _repo(tmp_path / "down", ["smoke_call"], stack_rc=1)
    shutil.copytree(tmp_path / "e2e", tmp_path / "down/e2e")
    r = _run(tmp_path / "down", "smoke_call", "--check")
    assert r.returncode == 2 and "stack.sh up --test" in r.stderr
    ok = _run(tmp_path, "smoke_call", "--check")
    assert ok.returncode == 0 and "ready" in ok.stdout


@pytest.mark.parametrize("module", ["smoke-call.mjs", "line-call.mjs"])
def test_the_call_modules_parse(module):
    if not shutil.which("node"):
        pytest.skip("no node")  # the browser half is not run here; only its syntax
    assert subprocess.run(["node", "--check", str(ROOT / "e2e" / module)], capture_output=True, timeout=30).returncode == 0


def test_smoke_call_fails_a_call_that_started_no_flow():
    # a start-faulted call still plays the greeting; only the call record's line and flow tell it apart
    if not shutil.which("node"):
        pytest.skip("no node")
    js = (f"import {{ flowFault }} from {str(ROOT / 'e2e/lib/console-auth.mjs')!r};"
          "console.log(JSON.stringify([{id: 'a', line: 'main', flow: 'main_line'}, {id: 'b', line: null, flow: null}, {id: 'c', line: 'main'}].map(flowFault)));")
    r = subprocess.run(["node", "--input-type=module", "-e", js], capture_output=True, text=True, timeout=30)
    ok, none, half = json.loads(r.stdout)
    assert ok is None and "call b started no flow" in none and "flow none" in half
    assert "flowFault(await r.json())" in (ROOT / "e2e/smoke-call.mjs").read_text()
