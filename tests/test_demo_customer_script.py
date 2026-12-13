"""scripts/demo_customer.sh with a podman shim: confirm gate, what each mode runs, and the seed file kept on a refusal."""
import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SHIM = """#!/bin/sh
echo "$*" >> "$LOG"
[ "$1" = ps ] && { printf '%s\\n' $PS_NAMES; exit 0; }
[ "$1" = inspect ] && { [ -n "$CS_ENV" ] || exit 125; echo "$CS_ENV"; exit 0; }
for a in "$@"; do case "$a" in *:/out) echo new > "${a%:/out}/seed.env" ;; esac; done
exit ${RC:-0}
"""


def run(tmp_path, *args, **env):
    repo = tmp_path / "repo"
    (repo / "scripts").mkdir(parents=True, exist_ok=True)
    (repo / ".secrets/demo").mkdir(parents=True, exist_ok=True)
    for name in ("demo_customer.sh", "demo_store.sh"):
        shutil.copy(ROOT / "scripts" / name, repo / "scripts" / name)
    (repo / ".env").write_text("STORE_BACKEND=sqlite\n")  # no line would mean Postgres, as stack.sh
    if env.pop("PERSIST_PG", None):
        (repo / ".env").write_text("STORE_BACKEND=postgres\n")
        (repo / ".secrets/callstate").mkdir(exist_ok=True)
        (repo / ".secrets/callstate/pg_password").write_text("x")
        (repo / ".pki/live/callstate-client").mkdir(parents=True, exist_ok=True)
    (repo / ".secrets/demo/seed-callers.env").write_text("old\n")
    shim = tmp_path / "bin/podman"
    shim.parent.mkdir(exist_ok=True)
    shim.write_text(SHIM)
    shim.chmod(0o700)
    log = tmp_path / "log"
    log.write_text("")
    e = {"PATH": f"{shim.parent}:{os.environ['PATH']}", "LOG": str(log), "DEMO_CUSTOMER_CONFIRM": "1", **env}
    r = subprocess.run(["sh", str(repo / "scripts/demo_customer.sh"), *args], env=e, capture_output=True, text=True, timeout=30)
    return r, log.read_text(), (repo / ".secrets/demo/seed-callers.env").read_text()


@pytest.mark.parametrize("args,env", [(("add", "Lena Demo"), {"DEMO_CUSTOMER_CONFIRM": ""}), (("wipe", "x"), {}), (("add",), {})])
def test_refuses_and_runs_nothing(tmp_path, args, env):
    r, log, seed = run(tmp_path, *args, **env)
    assert r.returncode == 2 and log == "" and seed == "old\n"


def test_add_runs_offline(tmp_path):
    r, log, seed = run(tmp_path, "add", "Lena Demo")
    assert r.returncode == 0 and "--network none" in log and "add-customer" in log and "--name Lena Demo" in log and seed == "new\n"


def test_remove_runs_on_the_stack_network_with_the_audit_volume(tmp_path):
    r, log, seed = run(tmp_path, "remove", "C3005")
    assert r.returncode == 0 and "--network synapse_offline" in log and "remove-customer" in log and "--id C3005" in log
    assert "synapse_callstate-audit:/audit" in log and "MEMORY_URL=http://memory:8801" in log and seed == "new\n"


def test_a_refused_run_leaves_the_seed_file(tmp_path):
    r, _, seed = run(tmp_path, "remove", "C2001", RC="1")
    assert r.returncode == 1 and seed == "old\n"


def test_removed_but_unaudited_still_copies_the_seed_file_back(tmp_path):
    r, _, seed = run(tmp_path, "remove", "C3005", RC="3")
    assert r.returncode == 3 and seed == "new\n"


PG = {"PERSIST_PG": "1", "PS_NAMES": "synapse-callstate-postgres-1 synapse-langfuse-tls-1", "CS_ENV": "STORE_BACKEND=postgres"}


@pytest.mark.parametrize("args", [("add", "Lena Demo"), ("remove", "C3005")])
def test_the_persisted_postgres_store_is_used_never_the_old_volume(tmp_path, args):
    r, log, seed = run(tmp_path, *args, **PG)
    assert r.returncode == 0 and seed == "new\n", r.stderr
    [one] = [x for x in log.splitlines() if x.startswith("run ")]
    assert "synapse_callstate_state" not in one and "--network synapse_csdb" in one and "STORE_BACKEND=postgres" in one
    assert "--cap-drop all" in one and one.count(":/run/synapse/tls/client:ro") == 1
    assert ("--network synapse_offline" in one) == (args[0] == "remove") and "--network none" not in one


def test_a_stack_still_on_sqlite_refuses_a_postgres_setting(tmp_path):
    r, log, seed = run(tmp_path, "add", "Lena Demo", **{**PG, "CS_ENV": "STORE_BACKEND=sqlite"})
    assert r.returncode == 1 and "nothing was changed" in r.stderr and "run " not in log and seed == "old\n"
