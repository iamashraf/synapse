"""Console user store: hashing, verify path, modes, CLI password handling."""
import os
import stat

import pytest

from synapse.console import __main__ as cli
from synapse.console.users import PASSWORD_MAX, PASSWORD_MIN, Users
from synapse.console.store import init

PW = "correct horse battery"
LONG = "abcdefghijklmnopqrstuvwxyz0123456789" * 8


@pytest.fixture
def users(tmp_path):
    return Users(init(tmp_path / "data"))


def mode(p):
    return stat.S_IMODE(os.stat(p).st_mode)


def test_file_and_dir_modes(tmp_path):
    path = init(tmp_path / "d")
    assert mode(path) == 0o600 and mode(path.parent) == 0o700


def test_add_verify_and_case_fold(users):
    u = users.add_user("Alice", PW, "admin")
    got = users.verify("  ALICE", PW)
    assert got == u and got.name == "alice" and got.role == "admin"
    assert users.get(u.id) == u
    with pytest.raises(ValueError):
        users.add_user("alice", PW, "agent")


@pytest.mark.real_scrypt
def test_per_user_salt_and_cost_inside_the_hash_string(users):
    users.add_user("u01", PW, "agent")
    users.add_user("u02", PW, "agent")
    rows = [r[0].split("$") for r in users.raw("SELECT pwhash FROM users ORDER BY id")]
    assert all(r[:4] == ["scrypt", "15", "8", "1"] and len(r) == 6 for r in rows)
    assert rows[0][4] != rows[1][4] and rows[0][5] != rows[1][5]
    assert len(bytes.fromhex(rows[0][4])) == 16


@pytest.mark.real_scrypt
def test_cost_is_read_from_the_stored_string(users):
    users.add_user("u01", PW, "agent")
    (h,) = users.raw("SELECT pwhash FROM users")[0]
    cheap = h.replace("scrypt$15$", "scrypt$12$")
    users.raw("UPDATE users SET pwhash=?", (cheap,))
    assert users.verify("u01", PW) is None


def test_password_must_not_contain_the_name_and_needs_distinct_characters(users):
    for name, bad in (("carol", "my-CAROL-password"), ("u01", "abababababababab"), ("u01", "aaaaaaaaaaaa1234")):
        with pytest.raises(ValueError):
            users.add_user(name, bad, "agent")
    users.add_user("u01", "abcdefgh1234", "agent")


def test_password_rules(users):
    for bad in (LONG[:PASSWORD_MIN - 1], LONG[:PASSWORD_MAX] + "x"):
        with pytest.raises(ValueError):
            users.add_user("u01", bad, "agent")
    users.add_user("ok", LONG[:PASSWORD_MIN], "agent")
    users.add_user("ok2", LONG[:PASSWORD_MAX], "agent")
    with pytest.raises(ValueError):
        users.add_user("u03", PW, "root")


def test_unknown_user_still_runs_one_compare(users):
    users.add_user("u01", PW, "agent")
    before = users.compares
    assert users.verify("nobody", PW) is None
    assert users.compares == before + 1
    assert users.verify("u01", "wrong password!!") is None
    assert users.compares == before + 2
    assert users.verify("u01", LONG[:PASSWORD_MAX] + "x") is None
    assert users.compares == before + 3


def test_disabled_user_cannot_verify(users):
    users.add_user("u01", PW, "agent")
    assert users.disable("u01") and users.verify("u01", PW) is None
    assert users.get(1) is None
    assert not users.disable("ghost")


def test_list_has_names_and_roles_only(users):
    users.add_user("u01", PW, "agent")
    assert users.list() == [("u01", "agent", False)]


@pytest.fixture
def clienv(tmp_path, monkeypatch):
    monkeypatch.setenv("CONSOLE_DATA_DIR", str(tmp_path / "cd"))
    monkeypatch.setattr("sys.stdin", type("T", (), {"isatty": lambda s: True, "readline": lambda s: ""})())
    return tmp_path / "cd"


def test_cli_add_list_disable(clienv, monkeypatch, capsys):
    answers = iter([PW, PW])
    monkeypatch.setattr("getpass.getpass", lambda prompt="": next(answers))
    assert cli.main(["users", "add", "Bob", "--role", "supervisor"]) == 0
    assert cli.main(["users", "list"]) == 0
    out = capsys.readouterr().out
    assert "bob" in out and "supervisor" in out and PW not in out
    assert cli.main(["users", "disable", "bob"]) == 0


def test_cli_unlock_clears_the_users_buckets(clienv, monkeypatch, capsys):
    answers = iter([PW, PW])
    monkeypatch.setattr("getpass.getpass", lambda prompt="": next(answers))
    cli.main(["users", "add", "bob", "--role", "agent"])
    from synapse.console.store import init
    from synapse.console.throttle import Throttle
    t = Throttle(init(clienv), lambda: 1000.0)
    for _ in range(5):
        t.fail("1", "anon")
    assert t.retry_after("1", "anon") > 0
    assert cli.main(["users", "unlock", "bob"]) == 0
    assert t.retry_after("1", "anon") == 0
    assert cli.main(["users", "unlock", "ghost"]) == 1


def test_cli_password_mismatch_and_short(clienv, monkeypatch):
    answers = iter([PW, PW + "x"])
    monkeypatch.setattr("getpass.getpass", lambda prompt="": next(answers))
    assert cli.main(["users", "add", "u01", "--role", "agent"]) == 1
    answers = iter(["short", "short"])
    assert cli.main(["users", "add", "u01", "--role", "agent"]) == 1


def test_cli_refuses_without_tty(clienv, monkeypatch):
    monkeypatch.setattr("sys.stdin", type("T", (), {"isatty": lambda s: False})())
    monkeypatch.setattr("getpass.getpass", lambda prompt="": pytest.fail("must not prompt"))
    assert cli.main(["users", "add", "u01", "--role", "agent"]) == 1


def test_cli_never_takes_password_from_argv_or_env(clienv, monkeypatch):
    monkeypatch.setenv("CONSOLE_PASSWORD", PW)
    with pytest.raises(SystemExit):
        cli.main(["users", "add", "u01", "--role", "agent", "--password", PW])
    asked = []
    monkeypatch.setattr("getpass.getpass", lambda prompt="": asked.append(prompt) or "env-is-ignored-1")
    assert cli.main(["users", "add", "u01", "--role", "agent"]) == 0
    assert len(asked) == 2


def test_cli_disable_of_the_last_superuser_exits_cleanly_with_a_message(clienv, monkeypatch, capsys):
    import json
    answers = iter([PW, PW])
    monkeypatch.setattr("getpass.getpass", lambda prompt="": next(answers))
    assert cli.main(["users", "add", "root", "--role", "superuser"]) == 0
    capsys.readouterr()
    assert cli.main(["users", "disable", "root"]) == 1
    cap = capsys.readouterr()
    assert "last active superuser" in cap.err and "Traceback" not in cap.err and "disabled" not in cap.out
    rows = [json.loads(l) for l in (clienv / "audit.jsonl").read_text().splitlines()]
    assert [(r["action"], r["outcome"], r["reason"]) for r in rows if r["action"] == "users.disable"] == [
        ("users.disable", "attempt", "ok"), ("users.disable", "refused", "last_superuser")]
    from synapse.console.store import init
    from synapse.console.users import Users
    assert Users(init(clienv)).count_active("superuser") == 1


def _rows(clienv):
    import json
    return [json.loads(l) for l in (clienv / "audit.jsonl").read_text().splitlines()]


def test_cli_a_failed_change_writes_a_failure_row_without_its_message(clienv, monkeypatch, capsys):
    answers = iter([PW, PW])
    monkeypatch.setattr("getpass.getpass", lambda prompt="": next(answers))
    assert cli.main(["users", "add", "bob", "--role", "agent"]) == 0
    monkeypatch.setattr(Users, "disable", lambda *a: (_ for _ in ()).throw(RuntimeError("secret detail")))
    assert cli.main(["users", "disable", "bob"]) == 3
    err = capsys.readouterr().err
    assert "RuntimeError" in err and "secret detail" not in err and "Traceback" not in err
    assert [(r["outcome"], r["reason"]) for r in _rows(clienv) if r["action"] == "users.disable"] == [("attempt", "ok"), ("failure", "change_failed")]
    assert "secret detail" not in (clienv / "audit.jsonl").read_text()


def test_cli_reset_password_failure_leaves_no_one_time_password_on_file(clienv, monkeypatch, capsys, tmp_path):
    from synapse import seedfile
    answers = iter([PW, PW])
    monkeypatch.setattr("getpass.getpass", lambda prompt="": next(answers))
    assert cli.main(["users", "add", "bob", "--role", "agent"]) == 0
    monkeypatch.setattr(Users, "set_password", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("x")))
    out = tmp_path / "reset.md"
    assert cli.main(["users", "reset-password", "bob", "--out", str(out)]) == 3
    assert "reset" not in seedfile.read_section_names(out) and "RuntimeError" in capsys.readouterr().err
    assert [(r["outcome"], r["reason"]) for r in _rows(clienv) if r["action"] == "users.reset"] == [("attempt", "ok"), ("failure", "change_failed")]
    assert Users(init(clienv)).verify("bob", PW)


def test_cli_reset_password_unlock_failure_is_audited_and_says_the_password_was_changed(clienv, monkeypatch, capsys, tmp_path):
    from synapse.console.throttle import Throttle
    answers = iter([PW, PW])
    monkeypatch.setattr("getpass.getpass", lambda prompt="": next(answers))
    assert cli.main(["users", "add", "bob", "--role", "agent"]) == 0
    monkeypatch.setattr(Throttle, "unlock", lambda *a: (_ for _ in ()).throw(RuntimeError("secret detail")))
    capsys.readouterr()
    assert cli.main(["users", "reset-password", "bob", "--out", str(tmp_path / "reset.md")]) == 3
    err = capsys.readouterr().err
    assert "RuntimeError" in err and "WAS changed" in err and "secret detail" not in err and "Traceback" not in err
    assert [(r["outcome"], r["reason"]) for r in _rows(clienv) if r["action"] == "users.reset"] == [("attempt", "ok"), ("partial", "password_reset")]
    assert not Users(init(clienv)).verify("bob", PW)


def test_cli_a_failed_unlock_or_create_exits_3_with_the_type_only(clienv, monkeypatch, capsys):
    from synapse.console.throttle import Throttle
    answers = iter([PW, PW, PW, PW])
    monkeypatch.setattr("getpass.getpass", lambda prompt="": next(answers))
    assert cli.main(["users", "add", "bob", "--role", "agent"]) == 0
    monkeypatch.setattr(Throttle, "unlock", lambda *a: (_ for _ in ()).throw(RuntimeError("secret detail")))
    monkeypatch.setattr(Users, "add_user", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("secret detail")))
    capsys.readouterr()
    assert cli.main(["users", "unlock", "bob"]) == 3
    assert cli.main(["users", "add", "carol", "--role", "agent"]) == 3
    err = capsys.readouterr().err
    assert err.count("RuntimeError") == 2 and "secret detail" not in err and "Traceback" not in err


def test_throttle_reads_do_not_queue_behind_a_writer(clienv, clock_bound):
    """A lockout check is a read: it must not wait for the one SQLite write lock that every write holds."""
    import time
    from synapse.console.store import init, tx
    from synapse.console.throttle import Throttle
    path = init(clienv)
    t = Throttle(path, lambda: 1000.0)
    t.fail("1", "anon")
    with tx(path):  # another request's write, mid-transaction
        t0 = time.monotonic()
        assert t.retry_after("1", "anon") == 0 and t.device_bucket(1, "") == "anon" and t.device_bucket(1, "tok") == "anon"
        assert not clock_bound or time.monotonic() - t0 < 1
