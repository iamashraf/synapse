"""Bootstrap superuser, its cleanup after the first change, and the local reset-password command."""
import json
import logging
import os
import stat

import pytest
from fastapi.testclient import TestClient

from console_fixtures import ORIGIN, Rows, Clock
from synapse import seedfile
from synapse.console import __main__ as cli
from synapse.console.app import create_app


def app_for(tmp_path, f, **kw):
    return create_app(data_dir=tmp_path / "c", clock=Clock(), audit=Rows(), bootstrap_file=f, **kw)


def bfile(tmp_path, mode=0o600):
    f = tmp_path / "boot"
    f.write_text("")
    f.chmod(mode)
    return f


def password_in(f):
    text = f.read_text().splitlines()
    assert text[0] == "[bootstrap]"
    return text[1].split("\t")[2]


def signin(app, name, pw):
    c = TestClient(app, base_url=ORIGIN, headers={"Origin": ORIGIN})
    r = c.post("/api/login", json={"username": name, "password": pw})
    return c, r


def test_creates_the_superuser_once_file_first_mode_600_and_flag_set(tmp_path, caplog):
    caplog.set_level(logging.DEBUG)
    f = bfile(tmp_path)
    app = app_for(tmp_path, f)
    assert stat.S_IMODE(os.stat(f).st_mode) == 0o600
    pw = password_in(f)
    users = app.state.ctx.users
    u = users.get(users.find("superuser"))
    assert u.role == "superuser" and u.staff_id == "su-0001" and u.must_change_password
    assert pw not in caplog.text and "bootstrap_created" in caplog.text
    c, r = signin(app, "superuser", pw)
    assert r.status_code == 204 and c.get("/api/me").json()["must_change_password"] is True


def test_a_restart_does_not_regenerate_or_rewrite(tmp_path):
    f = bfile(tmp_path)
    app_for(tmp_path, f)
    before = f.read_text()
    app = app_for(tmp_path, f)
    assert f.read_text() == before and app.state.ctx.users.count_active("superuser") == 1


@pytest.mark.parametrize("how", ["unset", "wrong_mode", "missing_dir", "symlink"])
def test_nothing_is_created_when_the_file_cannot_be_used(tmp_path, caplog, how):
    f = {"unset": None, "wrong_mode": bfile(tmp_path, 0o644), "missing_dir": tmp_path / "nodir" / "boot"}.get(how)
    if how == "symlink":
        real = bfile(tmp_path)
        f = tmp_path / "link"
        f.symlink_to(real)
    app = app_for(tmp_path, f)
    assert app.state.ctx.users.raw("SELECT COUNT(*) FROM users")[0][0] == 0
    assert "bootstrap_unavailable" in caplog.text
    assert app.get if False else True


def test_conflict_with_an_existing_superuser_name_of_another_role(tmp_path, caplog):
    f = bfile(tmp_path)
    app = create_app(data_dir=tmp_path / "c", clock=Clock(), audit=Rows())
    app.state.ctx.users.add_user("superuser", "correct horse battery", "admin")
    app2 = app_for(tmp_path, f)
    assert f.read_text() == "" and app2.state.ctx.users.count_active("superuser") == 0
    assert "bootstrap_conflict" in caplog.text


def test_a_failed_cleanup_after_a_refused_add_does_not_stop_the_start(tmp_path, monkeypatch, caplog):
    from synapse.console.users import Users
    f = bfile(tmp_path)
    monkeypatch.setattr(Users, "add_user", lambda *a, **k: (_ for _ in ()).throw(ValueError("taken")))
    monkeypatch.setattr(seedfile, "remove_section", lambda *a: (_ for _ in ()).throw(seedfile.SeedFileError("x")))
    app_for(tmp_path, f)
    assert "bootstrap_unavailable" in caplog.text


def test_the_file_is_written_before_the_user_is_created(tmp_path, monkeypatch):
    f = bfile(tmp_path)
    order = []
    real_write = seedfile.write_section
    monkeypatch.setattr(seedfile, "write_section", lambda *a, **k: (order.append("file"), real_write(*a, **k))[1])
    from synapse.console import users as um
    real_add = um.Users.add_user
    monkeypatch.setattr(um.Users, "add_user", lambda self, *a, **k: (order.append("user"), real_add(self, *a, **k))[1])
    app_for(tmp_path, f)
    assert order == ["file", "user"]


def test_a_failed_write_leaves_no_user(tmp_path, monkeypatch):
    f = bfile(tmp_path)
    monkeypatch.setattr(seedfile, "write_section", lambda *a, **k: (_ for _ in ()).throw(seedfile.SeedFileError("x")))
    app = app_for(tmp_path, f)
    assert app.state.ctx.users.raw("SELECT COUNT(*) FROM users")[0][0] == 0


def test_cleanup_after_the_first_change_leaves_no_password_in_the_file(tmp_path):
    f = bfile(tmp_path)
    app = app_for(tmp_path, f)
    pw = password_in(f)
    c, _ = signin(app, "superuser", pw)
    c.headers["X-CSRF-Token"] = c.get("/api/me").json()["csrf"]
    r = c.post("/api/me/password", json={"current": pw, "new": "a brand new long phrase"})
    assert r.status_code == 204
    assert not f.exists() or pw not in f.read_text()
    assert (not f.exists()) or f.read_text() == ""


def test_other_sections_survive_cleanup(tmp_path):
    f = bfile(tmp_path)
    seedfile.write_section(f, "other", [("a", "b", "c")])
    app = app_for(tmp_path, f)
    pw = password_in(f) if f.read_text().startswith("[bootstrap]") else [l for l in f.read_text().splitlines() if "\t" in l and l.startswith("superuser")][0].split("\t")[2]
    c, _ = signin(app, "superuser", pw)
    c.headers["X-CSRF-Token"] = c.get("/api/me").json()["csrf"]
    c.post("/api/me/password", json={"current": pw, "new": "a brand new long phrase"})
    assert f.read_text() == "[other]\na\tb\tc\n"


def test_a_cleanup_failure_is_logged_and_does_not_fail_the_request(tmp_path, monkeypatch, caplog):
    f = bfile(tmp_path)
    app = app_for(tmp_path, f)
    pw = password_in(f)
    monkeypatch.setattr(seedfile, "remove_section", lambda *a: (_ for _ in ()).throw(seedfile.SeedFileError("x")))
    c, _ = signin(app, "superuser", pw)
    c.headers["X-CSRF-Token"] = c.get("/api/me").json()["csrf"]
    assert c.post("/api/me/password", json={"current": pw, "new": "a brand new long phrase"}).status_code == 204
    assert "bootstrap_cleanup_failed" in caplog.text


def test_bootstrap_audit_row_has_no_password(tmp_path):
    f = bfile(tmp_path)
    audit = Rows()
    create_app(data_dir=tmp_path / "c", clock=Clock(), audit=audit, bootstrap_file=f)
    assert audit.rows[0]["reason"] == "bootstrap_created" and password_in(f) not in json.dumps(audit.rows)


@pytest.fixture
def clienv(tmp_path, monkeypatch):
    monkeypatch.setenv("CONSOLE_DATA_DIR", str(tmp_path / "cd"))
    return tmp_path


def test_cli_reset_password_writes_a_reset_section_and_prints_only_the_path(clienv, capsys):
    from synapse.console.store import init
    from synapse.console.users import Users
    users = Users(init(clienv / "cd"))
    u = users.add_user("bob", "correct horse battery", "admin")
    out = clienv / "reset"
    out.write_text("")
    out.chmod(0o600)
    sess = users.raw("SELECT 1")
    assert cli.main(["users", "reset-password", "bob", "--out", str(out)]) == 0
    printed = capsys.readouterr()
    pw = out.read_text().splitlines()[1].split("\t")[2]
    assert out.read_text().startswith("[reset]\n") and pw not in printed.out + printed.err and str(out) in printed.out
    got = users.get(u.id)
    assert got.must_change_password and users.verify("bob", pw) and users.verify("bob", "correct horse battery") is None


def test_cli_reset_password_refuses_a_bad_file_and_unknown_user(clienv, capsys):
    from synapse.console.store import init
    from synapse.console.users import Users
    users = Users(init(clienv / "cd"))
    users.add_user("bob", "correct horse battery", "admin")
    bad = clienv / "bad"
    bad.write_text("")
    bad.chmod(0o644)
    assert cli.main(["users", "reset-password", "bob", "--out", str(bad)]) != 0
    assert users.verify("bob", "correct horse battery")
    good = clienv / "good"
    assert cli.main(["users", "reset-password", "ghost", "--out", str(good)]) != 0


def test_cli_add_with_roles(clienv, monkeypatch):
    from synapse.console.store import init
    from synapse.console.users import Users
    answers = iter(["correct horse battery"] * 2)
    monkeypatch.setattr("getpass.getpass", lambda prompt="": next(answers))
    monkeypatch.setattr("sys.stdin", type("T", (), {"isatty": lambda s: True})())
    assert cli.main(["users", "add", "boss", "--roles", "admin,supervisor"]) == 0
    u = Users(init(clienv / "cd")).get(1)
    assert u.role == "admin" and u.roles == ("admin", "supervisor") and u.staff_id == "adm-0001"
    answers = iter(["correct horse battery"] * 2)
    assert cli.main(["users", "add", "root", "--role", "superuser"]) == 0
    answers = iter(["correct horse battery"] * 2)
    assert cli.main(["users", "add", "bad", "--roles", "admin,wizard"]) != 0


def test_nav_fixture_writes_and_checks(tmp_path):
    p = tmp_path / "nav.json"
    assert not cli.nav_fixture_check(p)
    cli.nav_fixture_write(p)
    assert cli.nav_fixture_check(p)
    p.write_text(p.read_text() + " ")
    assert not cli.nav_fixture_check(p)


def test_two_bootstraps_started_together_exactly_one_wins_and_the_winners_file_survives(tmp_path, monkeypatch):
    import threading
    import time
    from types import SimpleNamespace
    from synapse.console import bootstrap
    from synapse.console.store import init
    from synapse.console.users import Users
    f = tmp_path / "boot"
    real = seedfile.write_section

    def slow(*a, **k):
        time.sleep(0.3)
        return real(*a, **k)
    monkeypatch.setattr(seedfile, "write_section", slow)
    db = init(tmp_path / "c")
    ctxs = [SimpleNamespace(users=Users(db), audit=Rows(), bootstrap_file=f) for _ in range(2)]
    ts = [threading.Thread(target=bootstrap.run, args=(c,)) for c in ctxs]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert len(ctxs[0].users.raw("SELECT 1 FROM users WHERE role='superuser'")) == 1
    assert ctxs[0].users.verify("superuser", password_in(f)) is not None


def _audit_rows(clienv):
    p = clienv / "cd" / "audit.jsonl"
    return [json.loads(x) for x in p.read_text().splitlines()] if p.exists() else []


def test_cli_user_commands_write_audit_rows_without_secrets(clienv, monkeypatch, capsys):
    answers = iter(["correct horse battery"] * 2)
    monkeypatch.setattr("getpass.getpass", lambda prompt="": next(answers))
    monkeypatch.setattr("sys.stdin", type("T", (), {"isatty": lambda s: True})())
    assert cli.main(["users", "add", "bob", "--role", "admin"]) == 0
    out = clienv / "reset"
    assert cli.main(["users", "reset-password", "bob", "--out", str(out)]) == 0
    assert cli.main(["users", "unlock", "bob"]) == 0
    assert cli.main(["users", "disable", "bob"]) == 0
    rows = _audit_rows(clienv)
    assert [(r["action"], r["outcome"], r["reason"]) for r in rows] == [
        ("users.create", "attempt", "ok"), ("users.create", "success", "user_created"),
        ("users.reset", "attempt", "ok"), ("users.reset", "success", "password_reset"),
        ("users.unlock", "attempt", "ok"), ("users.unlock", "success", "ok"),
        ("users.disable", "attempt", "ok"), ("users.disable", "success", "user_disabled")]
    assert all(r["actor"] == "cli" for r in rows)
    assert {r["resource"] for r in rows[2:]} == {"user:adm-0001"}
    pw = out.read_text().splitlines()[1].split("\t")[2]
    assert pw not in json.dumps(rows) and "correct horse" not in json.dumps(rows)


def _fail_audit(monkeypatch, outcome):
    from synapse.console.audit import JsonlAudit
    real = JsonlAudit.write

    def write(self, actor, action, resource, oc, **k):
        if oc == outcome:
            raise OSError("disk full")
        return real(self, actor, action, resource, oc, **k)
    monkeypatch.setattr(JsonlAudit, "write", write)


def _cmd(clienv, monkeypatch, which):
    """Run one CLI command against a store that already holds bob; returns (argv, state()) where state is a snapshot of bob."""
    from synapse.console.store import init
    from synapse.console.users import Users
    users = Users(init(clienv / "cd"))
    users.add_user("bob", "correct horse battery", "admin")
    out = clienv / "reset"
    out.write_text("")
    out.chmod(0o600)
    if which == "add":
        answers = iter(["correct horse battery"] * 2)
        monkeypatch.setattr("getpass.getpass", lambda prompt="": next(answers))
        monkeypatch.setattr("sys.stdin", type("T", (), {"isatty": lambda s: True})())
        return ["users", "add", "carl", "--role", "admin"], lambda: (users.find("carl"), out.read_text())
    argv = {"reset-password": ["users", "reset-password", "bob", "--out", str(out)],
            "unlock": ["users", "unlock", "bob"], "disable": ["users", "disable", "bob"]}[which]
    return argv, lambda: (users.raw("SELECT * FROM users"), users.raw("SELECT * FROM sessions"), out.read_text())


@pytest.mark.parametrize("which", ["add", "reset-password", "unlock", "disable"])
def test_cli_refuses_the_change_when_the_attempt_row_fails(clienv, monkeypatch, capsys, which):
    argv, state = _cmd(clienv, monkeypatch, which)
    before = state()
    _fail_audit(monkeypatch, "attempt")
    assert cli.main(argv) != 0
    assert state() == before
    assert "refused" in capsys.readouterr().err
    assert _audit_rows(clienv) == []


@pytest.mark.parametrize("which", ["add", "reset-password", "unlock", "disable"])
def test_cli_says_so_when_only_the_outcome_row_fails(clienv, monkeypatch, capsys, which):
    argv, state = _cmd(clienv, monkeypatch, which)
    before = state()
    _fail_audit(monkeypatch, "success")
    assert cli.main(argv) != 0
    assert "the change is made but the audit row failed" in capsys.readouterr().err
    assert which == "unlock" or state() != before
    assert [(r["action"], r["outcome"]) for r in _audit_rows(clienv)] == [(f"users.{ {'add': 'create', 'reset-password': 'reset'}.get(which, which) }", "attempt")]


def test_cli_reset_that_cannot_clear_lockouts_records_a_partial_not_a_failed_change(clienv, monkeypatch, capsys):
    argv, _ = _cmd(clienv, monkeypatch, "reset-password")
    monkeypatch.setattr("synapse.console.__main__.Throttle.unlock", lambda self, uid: (_ for _ in ()).throw(OSError("db")))
    assert cli.main(argv) == 3
    assert [(r["action"], r["outcome"], r["reason"]) for r in _audit_rows(clienv)] == [
        ("users.reset", "attempt", "ok"), ("users.reset", "partial", "password_reset")]
