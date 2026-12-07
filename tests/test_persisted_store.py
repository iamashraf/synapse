"""The store backend and flow engine are one persisted choice (.env): stack.sh layers it on every compose call, the compose
file passes it to the services, and remask_pg.sh runs beside the server. Fake podman only: nothing reaches a container."""
import os
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]


def repo(tmp_path, env_text) -> Path:
    r = tmp_path / "repo"
    (r / "scripts").mkdir(parents=True)
    (r / "deploy").mkdir()
    for f in ("stack.sh", "demo_store.sh", "remask_pg.sh", "remask_stored.py"):
        shutil.copy(ROOT / "scripts" / f, r / "scripts" / f)
    shutil.copy(ROOT / "deploy" / "compose.yaml", r / "deploy" / "compose.yaml")
    (r / ".venv" / "bin").mkdir(parents=True)
    (r / ".venv" / "bin" / "python").write_text("#!/bin/sh\nexit 0\n")  # the audit and bundle key makers
    (r / ".venv" / "bin" / "python").chmod(0o755)
    (r / ".env").write_text("LIVEKIT_API_KEY=x\n" + env_text)
    return r


def run(r, tmp_path, script, *args, ps="", **env):
    b = tmp_path / "bin"
    b.mkdir(exist_ok=True)
    p = b / "podman"
    p.write_text(f'#!/bin/sh\necho "$* [STORE=$STORE_BACKEND FLOW=$FLOW_EXEC]" >> "{tmp_path}/log"\n'
                 '[ "$1" = ps ] && { printf "%s\\n" $PS_NAMES; exit 0; }\n[ "$1" = inspect ] && exit 125\nexit 0\n')
    p.chmod(0o755)
    base = {k: v for k, v in os.environ.items() if k not in ("STORE_BACKEND", "FLOW_EXEC") and not k.startswith("STACK_")}
    out = subprocess.run(["sh", str(r / "scripts" / script), *args], capture_output=True, text=True, timeout=60,
                         env={**base, "PATH": f"{b}:{os.environ['PATH']}", "PS_NAMES": ps, **env})
    log = tmp_path / "log"
    return out, log.read_text() if log.exists() else ""


@pytest.mark.parametrize("text,pg", [("", False), ("STORE_BACKEND=postgres\nFLOW_EXEC=graph\n", True)])
def test_every_stack_sh_compose_call_follows_env(tmp_path, text, pg):
    out, log = run(repo(tmp_path, text), tmp_path, "stack.sh", "logs")
    [call] = [x for x in log.splitlines() if x.startswith("compose ")]
    assert ("compose.callstate-pg.yaml --profile callstate-pg" in call) == pg, out.stderr
    assert call.endswith("[STORE=postgres FLOW=graph]" if pg else "[STORE=sqlite FLOW=]")


@pytest.mark.parametrize("text,env", [("STORE_BACKEND=postgres\n", {"STORE_BACKEND": "sqlite"}), ("", {"STORE_BACKEND": "postgres"}),
                                      ("", {"FLOW_EXEC": "graph"}), ("FLOW_EXEC=graph\n", {}), ("STORE_BACKEND=pg\n", {})])
def test_a_choice_that_would_not_last_is_refused(tmp_path, text, env):
    out, log = run(repo(tmp_path, text), tmp_path, "stack.sh", "logs", **env)
    assert out.returncode == 1 and "nothing started" in out.stderr and log == ""


def test_the_base_file_passes_the_choice_and_defaults_to_sqlite_and_the_machine():
    s = yaml.safe_load((ROOT / "deploy" / "compose.yaml").read_text())["services"]
    assert s["callstate"]["environment"]["STORE_BACKEND"] == "${STORE_BACKEND:-sqlite}"
    for name in ("callstate", "console", "studio"):
        assert s[name]["environment"]["FLOW_EXEC"] == "${FLOW_EXEC:-}"


def pg_repo(tmp_path):
    r = repo(tmp_path, "STORE_BACKEND=postgres\n")
    (r / ".secrets" / "callstate").mkdir(parents=True)
    (r / ".secrets" / "callstate" / "pg_password").write_text("x")
    (r / "results" / "stack" / "memory").mkdir(parents=True)
    (r / "results" / "stack" / "memory" / "memory.db").write_text("m")
    (r / "scripts" / "callstate_pg.sh").write_text(f'echo "pg $*" >> "{tmp_path}/log"\n')
    return r


@pytest.mark.parametrize("apply", [False, True])
def test_remask_pg_dumps_before_it_applies(tmp_path, apply):
    out, log = run(pg_repo(tmp_path), tmp_path, "remask_pg.sh", *(["--apply"] if apply else []), ps="synapse-callstate-postgres-1")
    assert out.returncode == 0, out.stderr
    lines = log.splitlines()
    [one] = [x for x in lines if x.startswith("run ")]
    assert "--network synapse_csdb" in one and "--state-db postgres --memory-db /data/memory.db" in one
    assert ("--apply --backup-dir /backup/memory" in one) == apply
    assert any(x.startswith("pg dump ") for x in lines) == apply
    if apply:
        assert lines.index(next(x for x in lines if x.startswith("pg dump "))) < lines.index(one)


@pytest.mark.parametrize("ps", ["synapse-callstate-1 synapse-callstate-postgres-1", "synapse-memory-1 synapse-callstate-postgres-1", ""])
def test_remask_pg_refuses_a_running_writer_or_a_missing_server(tmp_path, ps):
    out, log = run(pg_repo(tmp_path), tmp_path, "remask_pg.sh", "--apply", ps=ps)
    assert out.returncode == 1 and "run " not in log and "pg dump" not in log
