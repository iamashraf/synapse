"""Live check of call-state's Postgres under the mTLS posture, in ONE throwaway container. Opt in, never part of a plain run:
  CALLSTATE_PG_IT_PYTHON=<a python with psycopg 3> .venv/bin/python -m pytest tests/test_callstate_pg_live.py
The container (synapse-pg-infra-test), its volume and its fixture folder are made here and removed at the end, pass or fail. It is
built from the committed compose service, overlay, settings, pg_hba and bootstrap, on a random 127.0.0.1 port, with a test PKI and
test passwords (made here, never printed). No other container, volume or network is touched."""
import json
import os
import secrets
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
CLIENT_PY = os.environ.get("CALLSTATE_PG_IT_PYTHON", "")
pytestmark = pytest.mark.skipif(not CLIENT_PY, reason="opt in: set CALLSTATE_PG_IT_PYTHON to a python with psycopg 3")
NAME, VOL = "synapse-pg-infra-test", "synapse-pg-infra-test-data"
FIX = ROOT / "results" / "pg-infra-it"  # under the repo: the Podman VM mounts it (the scratch folders are not mounted)

# one connection attempt from the host; prints a JSON line, never the password
CLIENT = r"""
import json, os, sys
import psycopg
a = json.loads(sys.argv[1])
pw = open(a.pop("pwfile")).read().strip() if a.get("pwfile") else None
a.pop("pwfile", None)
try:
    with psycopg.connect(**a, password=pw, connect_timeout=5) as c:
        row = c.execute("SELECT current_user, current_database(), (SELECT version FROM pg_stat_ssl WHERE pid = pg_backend_pid()),"
                        " current_setting('max_connections'), current_setting('lock_timeout'),"
                        " current_setting('idle_in_transaction_session_timeout'), current_setting('default_transaction_isolation')").fetchone()
        print(json.dumps({"ok": True, "row": list(row)}))
except Exception as e:
    print(json.dumps({"ok": False, "error": type(e).__name__, "msg": str(e).splitlines()[0][:200]}))
"""
SQL_CLIENT = r"""
import json, sys
import psycopg
a = json.loads(sys.argv[1]); sql = a.pop("sql"); pw = open(a.pop("pwfile")).read().strip()
with psycopg.connect(**a, password=pw, connect_timeout=5, autocommit=True) as c:
    out = None
    for q in sql:
        cur = c.execute(q)
        out = cur.fetchall() if cur.description else out
print(json.dumps(out))
"""


def sh(*argv, check=True, **kw):
    return subprocess.run(argv, capture_output=True, text=True, check=check, **kw)


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(scope="module")
def pg():
    from tests.tlsutil import NOW, make_pki
    assert sh("podman", "container", "exists", NAME, check=False).returncode != 0, f"{NAME} already exists: remove it by hand first"
    assert sh("podman", "volume", "exists", VOL, check=False).returncode != 0, f"{VOL} already exists: remove it by hand first"
    shutil.rmtree(FIX, ignore_errors=True)
    FIX.mkdir(parents=True)
    make_pki(FIX / "pki", NOW)
    sec = FIX / "secrets"
    sec.mkdir(mode=0o700)
    for n in ("callstate_pg_password", "callstate_pg_admin_password"):
        (sec / n).write_text(secrets.token_hex(24))  # as stack.sh writes them: no trailing newline
        (sec / n).chmod(0o644)  # the container's uid must read a bind-mounted file; compose secrets are bind mounts too
    base = yaml.safe_load((ROOT / "deploy/compose.yaml").read_text())["services"]["callstate-postgres"]
    over = yaml.safe_load((ROOT / "deploy/compose.mtls.yaml").read_text())["services"]["callstate-postgres"]
    port = free_port()
    mounts = []
    for v in base["volumes"][1:] + over["volumes"]:  # [0] is the named data volume, replaced by the throwaway one
        src, dst, _ = v.rsplit(":", 2)
        src = src.replace("${SYNAPSE_PKI_DIR:-../.pki}", str(FIX / "pki")).replace("./", str(ROOT / "deploy") + "/", 1)
        mounts += ["-v", f"{src}:{dst}:ro"]
    for n in ("callstate_pg_password", "callstate_pg_admin_password"):
        mounts += ["-v", f"{sec / n}:/run/secrets/{n}:ro"]
    env = [x for k, val in base["environment"].items() for x in ("-e", f"{k}={val}")]
    sh("podman", "volume", "create", VOL)
    try:
        sh("podman", "run", "-d", "--name", NAME, "--read-only", "--tmpfs", "/tmp", "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
           "--user", base["user"], "--memory", base["mem_limit"], "-p", f"127.0.0.1:{port}:5432", "-v", f"{VOL}:/var/lib/postgresql",
           *mounts, *env, base["image"], *over["command"])
        for _ in range(60):
            if sh("podman", "exec", NAME, *base["healthcheck"]["test"][1:], check=False).returncode == 0:
                break
            time.sleep(1)
        else:
            pytest.fail("never healthy: " + sh("podman", "logs", "--tail", "20", NAME, check=False).stderr[-800:])
        time.sleep(2)  # the entrypoint restarts the server after its init pass; let the final one settle
        yield {"port": port, "pki": FIX / "pki" / "live", "sec": sec}
    finally:
        sh("podman", "rm", "-f", NAME, check=False)
        sh("podman", "volume", "rm", VOL, check=False)
        shutil.rmtree(FIX, ignore_errors=True)


def connect(pg, *, host="db.callstate", cert="callstate-client", sslmode="verify-full", user="callstate", dbname="callstate", pwfile=None, **extra):
    a = {"host": host, "hostaddr": "127.0.0.1", "port": pg["port"], "user": user, "dbname": dbname, "sslmode": sslmode,
         "pwfile": str(pwfile or pg["sec"] / "callstate_pg_password"), **extra}
    if sslmode != "disable":
        a["sslrootcert"] = str(pg["pki"] / "callstate-client" / "ca.crt")
    if cert:
        a["sslcert"], a["sslkey"] = str(pg["pki"] / cert / "tls.crt"), str(pg["pki"] / cert / "tls.key")
    return json.loads(sh(CLIENT_PY, "-I", "-c", CLIENT, json.dumps(a)).stdout)


def run_sql(pg, sql, dbname="callstate"):
    a = {"host": "db.callstate", "hostaddr": "127.0.0.1", "port": pg["port"], "user": "callstate", "dbname": dbname, "sslmode": "verify-full",
         "sslrootcert": str(pg["pki"] / "callstate-client/ca.crt"), "sslcert": str(pg["pki"] / "callstate-client/tls.crt"),
         "sslkey": str(pg["pki"] / "callstate-client/tls.key"), "pwfile": str(pg["sec"] / "callstate_pg_password"), "sql": sql}
    return json.loads(sh(CLIENT_PY, "-I", "-c", SQL_CLIENT, json.dumps(a)).stdout)


def sock_sql(db, q):  # as postgres over the container's socket: pg_hba lets callstate reach only its own database over TCP
    return sh("podman", "exec", NAME, "psql", "-X", "-At", "-h", "/tmp", "-U", "postgres", "-d", db, "-c", q).stdout.strip()


def ops(*args, check=False):
    return sh("sh", str(ROOT / "scripts/callstate_pg.sh"), *args, check=check, env={**os.environ, "CALLSTATE_PG_CONTAINER": NAME})


def test_first_start_ran_the_bootstrap_and_the_settings_are_live(pg):
    r = connect(pg)
    assert r["ok"], r
    assert r["row"] == ["callstate", "callstate", "TLSv1.3", "40", "5s", "15s", "read committed"]


@pytest.mark.parametrize("case,kw", [
    ("server name not in its certificate", {"host": "wrong.callstate"}),
    ("no client certificate", {"cert": None}),
    ("client certificate from another CA", {"cert": "agent-otherca-client"}),
    ("plain TCP", {"sslmode": "disable", "cert": None}),
    ("the superuser over TCP", {"user": "postgres", "pwfile": "admin"}),
    ("another database", {"dbname": "postgres"}),
    ("a wrong password", {"pwfile": "wrong"}),
])
def test_everything_else_is_refused(pg, case, kw):
    if kw.get("pwfile") == "admin":
        kw["pwfile"] = pg["sec"] / "callstate_pg_admin_password"
    elif kw.get("pwfile") == "wrong":
        bad = FIX / "wrong"
        bad.write_text(secrets.token_hex(24))
        kw["pwfile"] = bad
    r = connect(pg, **kw)
    assert not r["ok"], case


def test_bootstrap_is_idempotent_and_re_applies_a_changed_password(pg):
    assert ops("bootstrap").returncode == 0 and ops("bootstrap").returncode == 0
    pw = pg["sec"] / "callstate_pg_password"
    old = FIX / "old_pw"
    shutil.copy(pw, old)
    pw.write_text(secrets.token_hex(24))
    assert not connect(pg)["ok"]  # the file changed, the database still holds the old one
    assert ops("bootstrap").returncode == 0
    assert connect(pg)["ok"] and not connect(pg, pwfile=old)["ok"]


def test_no_password_reaches_the_server_log(pg):
    logs = sh("podman", "logs", NAME, check=False)
    text = logs.stdout + logs.stderr
    for n in ("callstate_pg_password", "callstate_pg_admin_password"):
        assert (pg["sec"] / n).read_text().strip() not in text, n


def test_dump_and_restore_round_trip_into_a_new_database_only(pg):
    run_sql(pg, ["CREATE TABLE IF NOT EXISTS it_probe (x int)", "DELETE FROM it_probe", "INSERT INTO it_probe VALUES (7)"])
    r = ops("dump", str(FIX / "backups"))
    assert r.returncode == 0, r.stderr
    dump = Path(r.stdout.strip())
    assert dump.stat().st_mode & 0o777 == 0o600 and dump.read_bytes()[:5] == b"PGDMP"
    assert ops("restore", str(dump), "callstate").returncode == 2  # the live database is refused before anything runs
    r = ops("restore", str(dump), "callstate_restore_it")
    assert r.returncode == 0, r.stderr
    assert sock_sql("callstate_restore_it", "SELECT x, pg_get_userbyid(c.relowner) FROM it_probe, pg_class c WHERE c.relname = 'it_probe'") == "7|callstate"
    assert not connect(pg, dbname="callstate_restore_it")["ok"]  # a restored copy is not reachable over TCP until it is swapped in
    assert ops("restore", str(dump), "callstate_restore_it").returncode != 0  # createdb refuses an existing database
    assert sock_sql("callstate_restore_it", "SELECT count(*) FROM it_probe") == "1"  # and the failed run left it as it was
    assert run_sql(pg, ["SELECT x FROM it_probe"]) == [[7]]


def test_a_certificate_reload_signal_keeps_the_server_up(pg):
    sh("podman", "kill", "--signal", "HUP", NAME)
    time.sleep(1)
    assert sh("podman", "inspect", "--format", "{{.State.Running}}", NAME).stdout.strip() == "true"
    assert connect(pg)["ok"]
