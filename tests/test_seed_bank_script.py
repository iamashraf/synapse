"""scripts/seed_bank.sh with a podman shim: what each mode runs, offline, with the credential folder mounted, and the refusals."""
import os
import shutil
import subprocess
from pathlib import Path

import pytest

pytestmark = pytest.mark.usefixtures("operator_shell")

ROOT = Path(__file__).resolve().parents[1]
SHIM = """#!/bin/sh
echo "$*" >> "$LOG"
[ "$1" = ps ] && { printf '%s\\n' $PS_NAMES; exit 0; }
[ "$1" = inspect ] && { [ -n "$CS_ENV" ] || exit 125; echo "$CS_ENV"; exit 0; }
exit ${RC:-0}
"""
PG = {"PERSIST_PG": "1", "PS_NAMES": "synapse-callstate-postgres-1", "CS_ENV": "STORE_BACKEND=postgres"}


def run(tmp_path, *args, pepper=True, **env):
    repo = tmp_path / "repo"
    (repo / "scripts").mkdir(parents=True, exist_ok=True)
    (repo / ".secrets/demo").mkdir(parents=True, exist_ok=True)
    for name in ("seed_bank.sh", "demo_store.sh"):
        shutil.copy(ROOT / "scripts" / name, repo / "scripts" / name)
    if pepper:
        (repo / ".secrets/demo/dob_pepper").write_text("p" * 40)
    (repo / ".env").write_text("STORE_BACKEND=sqlite\n")  # no line would mean Postgres, as stack.sh
    if env.pop("PERSIST_PG", None):
        (repo / ".env").write_text("STORE_BACKEND=postgres\n")
        (repo / ".secrets/callstate").mkdir(exist_ok=True)
        (repo / ".secrets/callstate/pg_password").write_text("x")
    shim = tmp_path / "bin/podman"
    shim.parent.mkdir(exist_ok=True)
    shim.write_text(SHIM)
    shim.chmod(0o700)
    log = tmp_path / "log"
    log.write_text("")
    e = {"PATH": f"{shim.parent}:{os.environ['PATH']}", "LOG": str(log), **env}
    r = subprocess.run(["sh", str(repo / "scripts/seed_bank.sh"), *args], env=e, capture_output=True, text=True, timeout=30)
    return r, [x for x in log.read_text().splitlines() if x.startswith("run ")], repo


@pytest.mark.parametrize("mode,cmd,flag", [("bank", "seed-bank", ""), ("callers", "seed-callers", " --add"), ("callers --reset", "seed-callers", " --reset")])
def test_each_mode_runs_one_offline_one_shot_on_the_credential_folder(tmp_path, mode, cmd, flag):
    r, runs, repo = run(tmp_path, *mode.split())
    assert r.returncode == 0, r.stderr
    [one] = runs
    assert "--network none" in one and "--read-only" in one and "--cap-drop all" in one and "SYNAPSE_DEMO_SEED=1" in one
    assert f"{repo}/.secrets/seed/bank:/out" in one and "synapse_callstate_state:/state" in one
    assert f"python -m synapse.callstate {cmd} --db /state/state.db --out /out/bank.env{flag}" in one
    assert (repo / ".secrets/seed/bank").stat().st_mode & 0o777 == 0o700


@pytest.mark.parametrize("args", [(), ("wipe",), ("bank", "--reset"), ("callers", "--all")])
def test_a_wrong_command_runs_nothing(tmp_path, args):
    r, runs, _ = run(tmp_path, *args)
    assert r.returncode == 2 and runs == []


def test_no_pepper_runs_nothing(tmp_path):
    r, runs, _ = run(tmp_path, "bank", pepper=False)
    assert r.returncode == 2 and runs == [] and "DOB pepper" in r.stderr


def test_the_one_shots_exit_code_is_the_scripts(tmp_path):
    r, _, _ = run(tmp_path, "bank", RC="1")
    assert r.returncode == 1


def test_postgres_uses_its_network_and_no_state_volume(tmp_path):
    r, runs, _ = run(tmp_path, "bank", **PG)
    assert r.returncode == 0, r.stderr
    [one] = runs
    assert "--network synapse_csdb" in one and "STORE_BACKEND=postgres" in one and "synapse_callstate_state" not in one


def test_count_runs_the_counter_offline_needing_no_pepper_or_credential_folder(tmp_path):
    r, runs, repo = run(tmp_path, "count", pepper=False)
    assert r.returncode == 0, r.stderr
    [one] = runs
    assert "--network none" in one and "synapse_callstate_state:/state" in one and "/out" not in one and "dob_pepper" not in one
    assert one.endswith("python -m synapse.callstate bank-count --db /state/state.db")
