"""python -m synapse.console seed: the demo roster (accounts, teams, invites), idempotence, rotate, forget, posture,
and no password or invite code anywhere it should not be."""
import ast
import json
import logging
import re
import sqlite3
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import synapse.console.users as usersmod
from synapse import seedfile
from synapse.console import __main__ as cli
from synapse.console import seed as seedmod
from synapse.console.app import create_app
from synapse.console.sessions import Sessions
from synapse.console.store import init
from synapse.console.users import Users

ACTIVE = (["demo-admin-1", "demo-admin-2"] + [f"demo-sup-{i}" for i in (1, 2, 3)] + [f"demo-agent-{i}" for i in range(1, 9)]
          + ["demo-admin-sup", "demo-agent-sup"])
INVITED = ["demo-invite-sup", "demo-invite-agent"]
ROLES = {"demo-admin-sup": "admin+supervisor", "demo-agent-sup": "agent+supervisor", "demo-invite-sup": "supervisor", "demo-invite-agent": "agent"}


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
    return cli.main(["seed", *args, "--out", str(out or env / "roster.md")])


def roster(env):
    """name -> {roles, staff_id, team, password, code} read from the roster table."""
    out = {}
    for line in (env / "roster.md").read_text().splitlines():
        c = [x.strip() for x in line.strip("|").split("|")]
        if line.startswith("|") and c[0] != "name" and not set(c[0]) <= set("-"):
            out[c[0]] = dict(zip(("roles", "staff_id", "team", "password", "code"), c[1:]))
    return out


def users(env):
    return Users(init(env / "data"))


def secrets_of(env):
    r = roster(env)
    return [v for x in r.values() for v in (x["password"], x["code"]) if v]


def audit_rows(env):
    f = env / "data" / "audit.jsonl"
    return [json.loads(l) for l in f.read_text().splitlines()] if f.exists() else []


def client(env):
    return TestClient(create_app(data_dir=env / "data", insecure_loopback_cookies=True), base_url="http://localhost:8900",
                      headers={"Origin": "http://localhost:8900"})


def login(c, name, pw):
    return c.post("/api/login", json={"username": name, "password": pw})


def test_creates_the_roster_accounts_and_a_mode_0600_roster(env, capsys):
    assert run(env) == 0
    r, f = roster(env), env / "roster.md"
    assert f.stat().st_mode & 0o777 == 0o600 and "seed-credentials.txt" in f.read_text().splitlines()[0]
    assert sorted(r) == sorted(ACTIVE + INVITED)
    for n in ACTIVE:
        assert len(r[n]["password"]) >= 24 and r[n]["code"] == ""
        assert r[n]["roles"] == ROLES.get(n, "admin" if "admin" in n else "supervisor" if "sup" in n else "agent")
    for n in INVITED:
        assert r[n]["password"] == "" and re.fullmatch(r"[A-Z0-9]{4}(-[A-Z0-9]{4}){3}", r[n]["code"]) and r[n]["roles"] == ROLES[n]
    ids = [r[n]["staff_id"] for n in r]
    assert len(set(ids)) == len(ids) == 17
    assert r["demo-admin-sup"]["staff_id"].startswith("adm-") and r["demo-agent-sup"]["staff_id"].startswith("sup-")
    assert all(r[f"demo-agent-{i}"]["staff_id"].startswith("agent-") for i in range(1, 9))
    u = users(env)
    assert all(u.raw("SELECT demo FROM users WHERE name=?", (n,))[0][0] == 1 for n in r)
    assert u.raw("SELECT roles FROM users WHERE name='demo-admin-sup'")[0][0] == "admin,supervisor"
    out = capsys.readouterr().out
    assert "created 17, existing 0" in out and "invited 2" in out and "demo-agent-1 agent-" in out


def test_every_account_signs_in_without_a_forced_change_and_invites_activate_once(env):
    run(env)
    r = roster(env)
    for n in ACTIVE:
        c = client(env)
        assert login(c, n, r[n]["password"]).status_code == 204, n
        assert c.get("/api/me").json()["must_change_password"] is False
    for n in INVITED:
        assert login(client(env), n, "x" * 20).status_code == 401
        c = client(env)
        body = {"username": n, "invite_code": r[n]["code"], "new_password": "A-new-pass-4711-ok"}
        assert c.post("/api/activate", json=body).status_code == 204
        assert c.post("/api/activate", json=body).status_code == 401
        assert login(client(env), n, "A-new-pass-4711-ok").status_code == 204


def test_teams_three_owned_by_supervisors_and_each_agent_in_exactly_one(env):
    run(env)
    r, u = roster(env), users(env)
    assert [n for _, n in u.teams()] == ["Team Alpha", "Team Bravo", "Team Charlie"]
    assert [r[f"demo-sup-{i}"]["team"] for i in (1, 2, 3)] == ["Team Alpha", "Team Bravo", "Team Charlie"]
    assert [u.raw("SELECT supervisor_user_id FROM teams WHERE id=?", (i,))[0][0] for i, _ in u.teams()] == [u.find(f"demo-sup-{i}") for i in (1, 2, 3)]
    sizes = {}
    for i in range(1, 9):
        t = r[f"demo-agent-{i}"]["team"]
        assert t
        sizes[t] = sizes.get(t, 0) + 1
    assert sorted(sizes.values()) == [2, 3, 3] and r["demo-agent-sup"]["team"] == "Team Alpha"
    assert u.raw("SELECT COUNT(*), COUNT(DISTINCT user_id) FROM team_members")[0][0] == u.raw("SELECT COUNT(DISTINCT user_id) FROM team_members")[0][0]


def test_a_supervisor_sees_only_their_teams_agents(env):
    run(env)
    r, c = roster(env), client(env)
    assert login(c, "demo-sup-2", r["demo-sup-2"]["password"]).status_code == 204
    names = {i["name"] for i in c.get("/api/users").json()["items"]}
    assert names == {"demo-agent-4", "demo-agent-5", "demo-agent-6"}


def test_a_second_run_changes_nothing(env, capsys):
    run(env)
    before = (env / "roster.md").read_bytes(), users(env).raw("SELECT name, pwhash FROM users"), users(env).raw("SELECT * FROM invites"), len(audit_rows(env))
    capsys.readouterr()
    assert run(env) == 0
    assert ((env / "roster.md").read_bytes(), users(env).raw("SELECT name, pwhash FROM users"), users(env).raw("SELECT * FROM invites"),
            len(audit_rows(env))) == before
    assert "created 0, existing 17" in capsys.readouterr().out


def test_rotate_changes_every_secret_ends_sessions_and_reissues_the_invites(env):
    run(env)
    first, u = roster(env), users(env)
    sessions = Sessions(u.path, lambda: 1_700_000_000.0)
    sid, _ = sessions.create(u.find("demo-agent-3"))
    inv = u.raw("SELECT * FROM invites")
    assert run(env, "--rotate") == 0
    second = roster(env)
    assert all(second[n]["password"] != first[n]["password"] for n in ACTIVE)
    assert all(second[n]["code"] != first[n]["code"] for n in INVITED)
    assert all(second[n]["staff_id"] == first[n]["staff_id"] and second[n]["team"] == first[n]["team"] for n in first)
    assert sessions.lookup(sid) is None and u.raw("SELECT * FROM invites") != inv
    for n in ACTIVE:
        assert u.verify(n, second[n]["password"]) and not u.verify(n, first[n]["password"])
    assert run(env, "--reset-passwords") == 0  # the old spelling is an alias


def test_rotate_makes_an_activated_invite_user_invited_again(env):
    run(env)
    r = roster(env)
    client(env).post("/api/activate", json={"username": "demo-invite-agent", "invite_code": r["demo-invite-agent"]["code"], "new_password": "A-new-pass-zzz"})
    run(env, "--rotate")
    assert users(env).status(users(env).find("demo-invite-agent")) == "invited"


def test_seed_audit_rows_are_attempt_then_outcome_by_seed_and_hold_no_secret(env):
    run(env)
    rows = audit_rows(env)
    creates = [r for r in rows if r["action"] == "users.create"]
    assert len(creates) == 2 * 17 and {r["actor"] for r in rows} == {"seed"}
    for a, b in zip(creates[::2], creates[1::2]):
        assert (a["outcome"], b["outcome"], b["reason"]) == ("attempt", "success", "user_created")
    text = json.dumps(rows)
    assert not any(s in text or s[:4] in text for s in secrets_of(env))


def test_nothing_secret_reaches_stdout_stderr_or_logs(env, capsys, caplog):
    caplog.set_level(logging.DEBUG)
    seen = set()
    for args in ((), (), ("--rotate",), ("--rotate",)):
        run(env, *args)
        seen |= set(secrets_of(env))
    capsys.readouterr()  # drain, then capture a fresh pair of runs so the assertion sees all output
    caplog.clear()
    for args in ((), ("--rotate",), ("--forget",)):
        run(env, *args) if args != ("--rotate",) else (run(env, *args), seen.update(secrets_of(env)))
    cap = capsys.readouterr()
    blob = cap.out + cap.err + caplog.text
    assert caplog.text.count("seed_user") >= 17
    for s in seen:
        assert s not in blob and s[:4] not in blob


def test_passwords_differ_between_users_and_between_runs(env):
    run(env)
    first = {n: v["password"] for n, v in roster(env).items() if v["password"]}
    assert len(set(first.values())) == len(first)
    run(env, "--rotate")
    second = {n: v["password"] for n, v in roster(env).items() if v["password"]}
    assert not set(first.values()) & set(second.values())


def test_no_random_import_and_no_password_literal_in_the_sources(env):
    for mod in (seedmod, seedfile, usersmod):
        tree = ast.parse(Path(mod.__file__).read_text())
        names = {a.name.split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
        names |= {n.module.split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) and n.module}
        assert "random" not in names, mod.__name__
    src = Path(seedmod.__file__).read_text()
    run(env)
    assert not any(s in src for s in secrets_of(env))
    for q in [n.value for n in ast.walk(ast.parse(src)) if isinstance(n, ast.Constant) and isinstance(n.value, str) and len(n.value) >= 16 and " " not in n.value]:
        assert not (re.search("[a-z]", q) and re.search("[A-Z]", q) and re.search(r"\d", q)), q


@pytest.mark.parametrize("bad", ["short", "aaaaaaaaaaaaaaaaaaaa", "xx-demo-user-xx-yy-zz-12"])
def test_set_password_enforces_every_rule(env, bad):
    u = users(env)
    u.add_user("demo-user", "Good-pass-12345", "agent")
    with pytest.raises(ValueError):
        u.set_password("demo-user", bad)  # too short / too few distinct characters / contains the username
    assert u.verify("demo-user", "Good-pass-12345") and u.set_password("demo-user", "Another-good-9876")


def test_the_old_8986f83_accounts_are_disabled_once_and_never_re_enabled(env):
    u = users(env)
    for n, role in (("demo-admin", "admin"), ("demo-supervisor", "supervisor"), ("demo-agent-1", "agent"), ("demo-agent-2", "agent"), ("demo-agent-3", "agent")):
        u.add_user(n, "Old-password-123", role)
    sessions = Sessions(u.path, lambda: 1_700_000_000.0)
    sid, _ = sessions.create(u.find("demo-admin"))
    assert run(env) == 0
    assert {n: u.status(u.find(n)) for n in ("demo-admin", "demo-supervisor")} == {"demo-admin": "disabled", "demo-supervisor": "disabled"}
    assert sessions.lookup(sid) is None
    r = roster(env)
    for n in ("demo-agent-1", "demo-agent-2", "demo-agent-3"):  # the roster reuses these names: adopted, new password
        assert u.status(u.find(n)) == "active" and u.verify(n, r[n]["password"]) and not u.verify(n, "Old-password-123")
    dis = [x for x in audit_rows(env) if x["action"] == "users.disable"]
    assert [(x["actor"], x["outcome"], x["reason"]) for x in dis] == [("seed", "attempt", "ok"), ("seed", "success", "user_disabled")] * 2
    n_rows = len(audit_rows(env))
    run(env)
    run(env, "--rotate")
    assert {u.status(u.find(n)) for n in ("demo-admin", "demo-supervisor")} == {"disabled"}
    assert not [x for x in audit_rows(env)[n_rows:] if x["action"] == "users.disable"]


def test_second_run_with_no_roster_file_and_every_user_present_exits_0_and_changes_nothing(env, capsys):
    run(env)
    (env / "roster.md").unlink()  # stack.sh deletes the container copy on exit
    before = (users(env).raw("SELECT name, pwhash FROM users"), users(env).raw("SELECT * FROM invites"), len(audit_rows(env)))
    capsys.readouterr()
    assert run(env) == 0
    cap = capsys.readouterr()
    assert not (env / "roster.md").exists() and "unchanged" in cap.out
    assert (users(env).raw("SELECT name, pwhash FROM users"), users(env).raw("SELECT * FROM invites"), len(audit_rows(env))) == before
    assert len(users(env).raw("SELECT name FROM users")) == len(before[0])
    assert run(env, "--rotate") == 0 and set(roster(env)) == set(ACTIVE + INVITED)  # rotate still writes the roster


def test_a_plain_seed_after_forget_is_not_unchanged_and_enables_nothing(env, capsys):
    run(env)
    run(env, "--forget")
    capsys.readouterr()
    assert run(env) == 3
    cap = capsys.readouterr()
    assert "unchanged" not in cap.out and "--rotate" in cap.err
    assert users(env).demo_enabled_count() == 0 and not (env / "roster.md").exists()


def test_a_plain_seed_with_a_demo_user_missing_its_team_is_not_unchanged(env, capsys):
    run(env)
    (env / "roster.md").unlink()
    u = users(env)
    u.assign_team(u.find("demo-agent-1"), None)
    capsys.readouterr()
    assert run(env) == 3
    assert "unchanged" not in capsys.readouterr().out and not (env / "roster.md").exists()


def test_no_roster_file_and_a_user_that_does_not_exist_exits_3_naming_rotate(env, capsys):
    users(env).add_user("demo-admin-1", "Some-pass-12345", "admin", roles=("admin",), demo=True)
    capsys.readouterr()
    assert run(env) == 3 and "--rotate" in capsys.readouterr().err
    assert not (env / "roster.md").exists() and len(users(env).raw("SELECT name FROM users")) == 1


def test_forget_removes_the_roster_disables_the_demo_accounts_and_rotate_brings_them_back(env, capsys):
    run(env)
    u = users(env)
    r = roster(env)
    sessions = Sessions(u.path, lambda: 1_700_000_000.0)
    sid, _ = sessions.create(u.find("demo-agent-1"))
    capsys.readouterr()
    assert run(env, "--forget") == 0
    assert not (env / "roster.md").exists()
    assert all(u.status(u.find(n)) == "disabled" for n in ACTIVE + INVITED) and sessions.lookup(sid) is None
    assert login(client(env), "demo-agent-1", r["demo-agent-1"]["password"]).status_code == 401
    assert sum(1 for x in audit_rows(env) if x["action"] == "users.disable" and x["outcome"] == "success") == 17
    assert run(env, "--rotate") == 0
    r2 = roster(env)
    assert login(client(env), "demo-agent-1", r2["demo-agent-1"]["password"]).status_code == 204
    assert users(env).status(users(env).find("demo-admin-1")) == "active"


def test_users_list_shows_the_demo_marker(env, capsys):
    run(env)
    capsys.readouterr()
    cli.main(["users", "list"])
    out = capsys.readouterr().out
    assert all(l.endswith("\tdemo") for l in out.splitlines() if l.startswith("demo-"))


def test_a_missing_parent_directory_or_a_failed_write_leaves_no_accounts(env, capsys, monkeypatch):
    assert run(env, out=env / "nope" / "roster.md") == 2
    assert users(env).list() == []
    monkeypatch.setattr(seedmod.seedfile, "write_text_0600", lambda *a: (_ for _ in ()).throw(seedfile.SeedFileError("x")))
    assert run(env) == 2 and users(env).list() == [] and audit_rows(env) == []


def test_refuses_a_roster_file_with_a_loose_mode(env):
    f = env / "roster.md"
    f.write_text("")
    f.chmod(0o644)
    assert run(env) == 2 and users(env).list() == [] and f.read_text() == ""


@pytest.mark.parametrize("drop", ["SYNAPSE_DEMO_SEED", "CONSOLE_INSECURE_LOOPBACK_COOKIES"])
def test_refuses_without_a_marker_and_names_it(env, monkeypatch, capsys, drop):
    monkeypatch.delenv(drop)
    assert run(env) == 2
    assert drop in capsys.readouterr().err and not (env / "roster.md").exists() and users(env).list() == []


@pytest.mark.parametrize("name,value", [("SYNAPSE_REQUIRE_TLS", v) for v in ("1", "true", " 1", "yes")]
                         + [("SYNAPSE_ENV", v) for v in ("prod", "production", "Production", "prd", "staging", "anything")])
def test_refuses_in_a_tls_or_production_posture(env, monkeypatch, capsys, name, value):
    monkeypatch.setenv(name, value)
    assert run(env) == 2 and name in capsys.readouterr().err and users(env).list() == []


@pytest.mark.parametrize("name,value", [("SYNAPSE_REQUIRE_TLS", v) for v in ("", "0")]
                         + [("SYNAPSE_ENV", v) for v in ("", "dev", "demo", "local", "test", " Demo ")])
def test_posture_allows_the_listed_values(env, monkeypatch, name, value):
    monkeypatch.setenv(name, value)
    assert seedmod.posture() is None


def test_a_failing_set_password_leaves_an_adopted_disabled_account_as_it_was(env, monkeypatch, capsys):
    u = users(env)
    u.add_user("demo-agent-1", usersmod.generate_password("demo-agent-1"), "agent", roles=("agent",))
    u.disable("demo-agent-1")
    monkeypatch.setattr(usersmod.Users, "set_password", lambda *a, **k: (_ for _ in ()).throw(sqlite3.OperationalError("x")))
    assert run(env) == 3
    u = users(env)
    assert u.status(u.find("demo-agent-1")) == "disabled" and "demo-agent-1" not in {n for _, n, _ in u.demo_accounts()}


def test_serve_refuses_outside_the_demo_posture_while_a_demo_account_is_enabled(env, monkeypatch, capsys):
    run(env)
    started = []
    monkeypatch.setattr(cli.serving, "serve", lambda *a, **k: started.append(1))
    monkeypatch.setenv("CONSOLE_WEB_DIR", str(env))
    for var, val in (("CONSOLE_INSECURE_LOOPBACK_COOKIES", "0"), ("SYNAPSE_REQUIRE_TLS", "1")):
        monkeypatch.setenv(var, val)
        with pytest.raises(SystemExit) as e:
            cli.run_serve()
        err = capsys.readouterr().err
        assert e.value.code == 2 and "CONSOLE_INSECURE_LOOPBACK_COOKIES" in err and "17" in err and "demo-" not in err and not started
        monkeypatch.setenv("CONSOLE_INSECURE_LOOPBACK_COOKIES", "1")
        monkeypatch.delenv("SYNAPSE_REQUIRE_TLS", raising=False)
    cli.run_serve()  # the demo posture itself is fine
    assert started == [1]
    run(env, "--forget")
    monkeypatch.setenv("CONSOLE_INSECURE_LOOPBACK_COOKIES", "0")
    cli.run_serve()  # every demo account disabled: nothing to refuse
    assert started == [1, 1]


def test_an_old_data_dir_gains_the_demo_and_team_owner_columns_once(tmp_path):
    d = tmp_path / "data"
    d.mkdir(mode=0o700)
    c = sqlite3.connect(d / "console.sqlite3")
    c.executescript("""CREATE TABLE users(id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE, role TEXT NOT NULL, pwhash TEXT NOT NULL,
        disabled INTEGER NOT NULL DEFAULT 0, created_at REAL NOT NULL, must_change_password INTEGER NOT NULL DEFAULT 0, staff_id TEXT UNIQUE,
        roles TEXT NOT NULL DEFAULT '');
        CREATE TABLE teams(id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE);
        INSERT INTO users(name, role, pwhash, created_at, roles) VALUES('x','agent','h',1,'agent');""")
    c.commit()
    c.close()
    init(d)
    init(d)  # idempotent
    cols = lambda t: [r[1] for r in sqlite3.connect(d / "console.sqlite3").execute(f"PRAGMA table_info({t})")]
    assert "demo" in cols("users") and "supervisor_user_id" in cols("teams")
    assert Users(d / "console.sqlite3").raw("SELECT demo FROM users")[0][0] == 0


def test_serve_applies_the_seed_posture_check_including_production(env, monkeypatch, capsys):
    run(env)
    monkeypatch.setattr(cli.serving, "serve", lambda *a, **k: pytest.fail("served outside the demo posture"))
    monkeypatch.setenv("CONSOLE_WEB_DIR", str(env))
    for var, val in (("SYNAPSE_ENV", "prod"), ("SYNAPSE_ENV", "Production"), ("SYNAPSE_DEMO_SEED", "0")):
        monkeypatch.setenv(var, val)
        with pytest.raises(SystemExit) as e:
            cli.run_serve()
        assert e.value.code == 2 and var in capsys.readouterr().err
        monkeypatch.setenv("SYNAPSE_DEMO_SEED", "1")
        monkeypatch.delenv("SYNAPSE_ENV", raising=False)


def test_enable_of_a_demo_account_is_refused_outside_the_demo_posture(env, monkeypatch):
    run(env)
    run(env, "--forget")
    u = users(env)
    owner_pw = usersmod.generate_password("owner")
    owner = u.add_user("owner", owner_pw, "supervisor")  # a supervisor controls the agents of their team
    plain = u.add_user("plain", usersmod.generate_password("plain"), "agent")
    u.disable(plain.id)
    tid = u.create_team("Seed team")
    for x in (owner.id, plain.id, u.find("demo-agent-1")):
        u.assign_team(x, tid)
    c = client(env)
    assert login(c, "owner", owner_pw).status_code == 204
    h = {"X-CSRF-Token": c.get("/api/me").json()["csrf"]}
    demo = u.find("demo-agent-1")
    monkeypatch.setenv("SYNAPSE_ENV", "prod")
    r = c.post(f"/api/users/{demo}/enable", headers=h)
    assert r.status_code == 409 and r.json()["error"]["code"] == "demo_posture" and u.status(demo) == "disabled"
    assert (audit_rows(env)[-1]["outcome"], audit_rows(env)[-1]["reason"]) == ("refused", "demo_posture")
    assert c.post(f"/api/users/{plain.id}/enable", headers=h).status_code == 200  # a non-demo account is not affected
    monkeypatch.delenv("SYNAPSE_ENV")
    assert c.post(f"/api/users/{demo}/enable", headers=h).status_code == 200 and u.status(demo) == "active"


@pytest.mark.parametrize("fail_at", [1, 3])
def test_a_failed_rotate_leaves_the_roster_holding_the_secrets_in_effect(env, monkeypatch, capsys, fail_at):
    run(env)
    before, first = (env / "roster.md").read_text(), roster(env)
    real, calls = usersmod.Users.set_password, []

    def flaky(self, *a, **k):
        calls.append(1)
        if len(calls) == fail_at:
            raise sqlite3.OperationalError("disk I/O error")
        return real(self, *a, **k)
    monkeypatch.setattr(usersmod.Users, "set_password", flaky)
    capsys.readouterr()
    assert run(env, "--rotate") == 3
    err = capsys.readouterr().err
    assert "OperationalError" in err and "disk I/O" not in err and "run the same command again" in err
    after, u = roster(env), users(env)
    if fail_at == 1:
        assert (env / "roster.md").read_text() == before  # nothing changed: the old roster is intact
    for n in ACTIVE:  # every password in the roster is the one in effect
        assert u.verify(n, after[n]["password"]), n
    assert after["demo-admin-1"]["password"] != first["demo-admin-1"]["password"] or fail_at == 1
    rows = audit_rows(env)
    assert [(r["outcome"], r["reason"]) for r in rows if r["outcome"] == "failure"] == [("failure", "change_failed")]
    text = json.dumps(rows)
    assert not any(s in text or s[:4] in text for s in set(secrets_of(env)) | {v["password"] for v in first.values() if v["password"]})
    monkeypatch.setattr(usersmod.Users, "set_password", real)
    assert run(env, "--rotate") == 0


def test_default_roster_dir_not_creatable_refuses_naming_the_path_and_out_and_leaves_no_accounts(env, capsys, monkeypatch):
    ro = env / "ro"
    ro.mkdir(mode=0o500)  # the container's /app: the app user cannot create secrets/ there
    monkeypatch.chdir(ro)
    try:
        assert cli.main(["seed"]) == 2
    finally:
        ro.chmod(0o700)
    err = capsys.readouterr().err
    assert "secrets" in err and "--out" in err and "PermissionError" in err and "seed stopped" not in err
    assert users(env).list() == [] and audit_rows(env) == []
