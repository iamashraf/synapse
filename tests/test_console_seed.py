"""python -m synapse.console seed: demo users, idempotence, reset, posture, and no password anywhere it should not be."""
import json
import logging
import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from synapse.console import __main__ as cli
from synapse.console import seed as seedmod
from synapse.console.app import create_app
from synapse.console.sessions import Sessions
from synapse.console.store import init
from synapse.console.users import Users

NAMES = ["demo-admin", "demo-supervisor", "demo-agent-1", "demo-agent-2", "demo-agent-3"]
ROLES = ["admin", "supervisor", "agent", "agent", "agent"]


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("CONSOLE_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("SYNAPSE_DEMO_SEED", "1")
    monkeypatch.setenv("CONSOLE_INSECURE_LOOPBACK_COOKIES", "1")
    for k in ("SYNAPSE_REQUIRE_TLS", "SYNAPSE_ENV"):
        monkeypatch.delenv(k, raising=False)
    (tmp_path / "data").mkdir()
    return tmp_path


def run(env, *args, out=None):
    out = out or env / "creds.txt"
    return cli.main(["seed", *args, "--out", str(out)])


def passwords(path):
    rows = [l.split("\t") for l in Path(path).read_text().splitlines() if "\t" in l]
    return {r[1]: r[2] for r in rows}


def users(env):
    return Users(init(env / "data"))


def test_creates_the_five_users_and_a_mode_0600_file(env, capsys):
    assert run(env) == 0
    pw = passwords(env / "creds.txt")
    assert sorted(pw) == sorted(NAMES) and (env / "creds.txt").stat().st_mode & 0o777 == 0o600
    assert all(len(v) >= 24 for v in pw.values()) and len(set(pw.values())) == 5
    assert [(n, r) for n, r, d in users(env).list()] == list(zip(NAMES, ROLES))
    shown = capsys.readouterr()
    for n, r in zip(NAMES, ROLES):
        assert n in shown.out and r in shown.out


def test_a_seeded_password_logs_in_through_the_real_app_and_a_wrong_one_does_not(env):
    run(env)
    pw = passwords(env / "creds.txt")
    app = create_app(data_dir=env / "data", insecure_loopback_cookies=True)
    c = TestClient(app, base_url="http://localhost:8900", headers={"Origin": "http://localhost:8900"})
    assert c.post("/api/login", json={"username": "demo-admin", "password": pw["demo-admin"]}).status_code == 204
    me = c.get("/api/me").json()
    assert me["user"]["role"] == "admin" and me["user"]["roles"] == ["admin", "supervisor"]  # v1.6b: one login for flows and the wall
    assert "calls" in [n["id"] for n in me["nav"]] and me["home"] == "/overview"
    c2 = TestClient(app, base_url="http://localhost:8900", headers={"Origin": "http://localhost:8900"})
    assert c2.post("/api/login", json={"username": "demo-admin", "password": pw["demo-agent-1"]}).status_code == 401


def test_a_second_run_changes_nothing(env, capsys, caplog):
    run(env)
    file_before, hashes = (env / "creds.txt").read_bytes(), users(env).raw("SELECT name, pwhash FROM users")
    capsys.readouterr()
    assert run(env) == 0
    assert (env / "creds.txt").read_bytes() == file_before and users(env).raw("SELECT name, pwhash FROM users") == hashes
    out = capsys.readouterr().out
    assert all(f"exists: {n}" in out for n in NAMES)


def test_reset_passwords_changes_hashes_ends_sessions_and_rewrites_the_file(env):
    run(env)
    first = passwords(env / "creds.txt")
    u = users(env)
    hashes = dict(u.raw("SELECT name, pwhash FROM users"))
    sessions = Sessions(u.path, lambda: 1_700_000_000.0)
    sid, _ = sessions.create(u.find("demo-admin"))
    assert run(env, "--reset-passwords") == 0
    second = passwords(env / "creds.txt")
    assert sorted(second) == sorted(NAMES) and all(second[n] != first[n] for n in NAMES)
    assert all(dict(u.raw("SELECT name, pwhash FROM users"))[n] != hashes[n] for n in NAMES)
    assert sessions.lookup(sid) is None
    assert u.verify("demo-admin", second["demo-admin"]) and not u.verify("demo-admin", first["demo-admin"])


def test_reset_creates_a_missing_user(env):
    run(env)
    u = users(env)
    u.raw("SELECT 1")
    from contextlib import closing
    from synapse.console.store import connect
    with closing(connect(u.path)) as c:
        c.execute("DELETE FROM users WHERE name='demo-agent-3'")
        c.commit()
    assert run(env, "--reset-passwords") == 0 and "demo-agent-3" in passwords(env / "creds.txt")


def test_audit_rows_exist_per_created_user_and_hold_no_secret(env):
    run(env)
    pw = passwords(env / "creds.txt")
    rows = [json.loads(l) for l in (env / "data" / "audit.jsonl").read_text().splitlines()]
    assert sorted(r["resource"] for r in rows if r["action"] == "users.create") == sorted(NAMES)
    assert all(r["actor"] == "seed" and r["reason"] == "ok" and r["outcome"] == "success" for r in rows)
    text = json.dumps(rows)
    assert not any(p in text or p[:8] in text for p in pw.values())


def test_nothing_secret_reaches_stdout_stderr_or_logs(env, capsys, caplog):
    caplog.set_level(logging.DEBUG)
    seen = []
    for args in ((), (), ("--reset-passwords",)):
        run(env, *args)
        seen.append(passwords(env / "creds.txt"))
    assert run(env, "--forget") == 0
    cap = capsys.readouterr()
    blob = cap.out + cap.err + caplog.text
    for pw in seen:
        for p in pw.values():
            assert p not in blob and p[:8] not in blob
    assert caplog.text.count("seed_user") >= 5


def test_forget_leaves_no_secret(env, capsys):
    run(env)
    capsys.readouterr()
    assert run(env, "--forget") == 0
    f = env / "creds.txt"
    assert not f.exists() or f.stat().st_size == 0
    assert capsys.readouterr().out.strip().split()[-1] in ("removed", "truncated")


@pytest.mark.parametrize("drop", ["SYNAPSE_DEMO_SEED", "CONSOLE_INSECURE_LOOPBACK_COOKIES"])
def test_refuses_without_a_marker_and_names_it(env, monkeypatch, capsys, drop):
    monkeypatch.delenv(drop)
    assert run(env) == 2
    assert drop in capsys.readouterr().err and not (env / "creds.txt").exists() and users(env).list() == []


@pytest.mark.parametrize("name,value", [("SYNAPSE_REQUIRE_TLS", "1"), ("SYNAPSE_ENV", "prod"), ("SYNAPSE_ENV", "production"), ("SYNAPSE_ENV", "Production")])
def test_refuses_in_a_tls_or_production_posture(env, monkeypatch, capsys, name, value):
    monkeypatch.setenv(name, value)
    assert run(env) == 2 and name in capsys.readouterr().err and users(env).list() == []


def test_refuses_an_out_file_with_a_loose_mode(env, capsys):
    f = env / "creds.txt"
    f.write_text("")
    f.chmod(0o644)
    assert run(env) == 2 and users(env).list() == []  # refused before any user is made
    assert f.read_text() == ""


def test_no_password_literal_in_the_source_and_none_of_the_passwords_either(env):
    src = Path(seedmod.__file__).read_text()
    run(env)
    assert not any(p in src for p in passwords(env / "creds.txt").values())
    for q in re.findall(r'"([^"\n]{16,})"', src):
        assert not (re.search("[a-z]", q) and re.search("[A-Z]", q) and re.search(r"\d", q)), q
