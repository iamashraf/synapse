"""Console user store: hashing, verify path, modes, CLI password handling."""
import os
import stat

import pytest

from synapse.console import __main__ as cli
from synapse.console.users import PASSWORD_MAX, PASSWORD_MIN, Users
from synapse.console.store import init

PW = "correct horse battery"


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
        users.add_user("alice", PW, "agent")  # duplicate after folding


def test_per_user_salt_and_stored_params(users):
    users.add_user("a", PW, "agent")
    users.add_user("b", PW, "agent")
    rows = users.raw("SELECT salt, hash, n, r, p FROM users ORDER BY id")
    assert rows[0][0] != rows[1][0] and rows[0][1] != rows[1][1]
    assert all(len(r[0]) == 16 and (r[2], r[3], r[4]) == (2**14, 8, 1) for r in rows)


def test_password_rules(users):
    for bad in ("x" * (PASSWORD_MIN - 1), "x" * (PASSWORD_MAX + 1)):
        with pytest.raises(ValueError):
            users.add_user("a", bad, "agent")
    users.add_user("ok", "x" * PASSWORD_MIN, "agent")
    users.add_user("ok2", "x" * PASSWORD_MAX, "agent")
    with pytest.raises(ValueError):
        users.add_user("r", PW, "root")


def test_unknown_user_still_runs_one_compare(users):
    users.add_user("a", PW, "agent")
    before = users.compares
    assert users.verify("nobody", PW) is None
    assert users.compares == before + 1
    assert users.verify("a", "wrong password!!") is None
    assert users.compares == before + 2
    assert users.verify("a", "x" * (PASSWORD_MAX + 1)) is None  # over-long: no crash, still one compare
    assert users.compares == before + 3


def test_disabled_user_cannot_verify(users):
    users.add_user("a", PW, "agent")
    assert users.disable("a") and users.verify("a", PW) is None
    assert users.get(1) is None
    assert not users.disable("ghost")


def test_list_has_names_and_roles_only(users):
    users.add_user("a", PW, "agent")
    assert users.list() == [("a", "agent", False)]


# CLI ---------------------------------------------------------------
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


def test_cli_password_mismatch_and_short(clienv, monkeypatch):
    answers = iter([PW, PW + "x"])
    monkeypatch.setattr("getpass.getpass", lambda prompt="": next(answers))
    assert cli.main(["users", "add", "a", "--role", "agent"]) == 1
    answers = iter(["short", "short"])
    assert cli.main(["users", "add", "a", "--role", "agent"]) == 1


def test_cli_refuses_without_tty(clienv, monkeypatch):
    monkeypatch.setattr("sys.stdin", type("T", (), {"isatty": lambda s: False})())
    monkeypatch.setattr("getpass.getpass", lambda prompt="": pytest.fail("must not prompt"))
    assert cli.main(["users", "add", "a", "--role", "agent"]) == 1


def test_cli_never_takes_password_from_argv_or_env(clienv, monkeypatch):
    monkeypatch.setenv("CONSOLE_PASSWORD", PW)
    with pytest.raises(SystemExit):
        cli.main(["users", "add", "a", "--role", "agent", "--password", PW])
    asked = []
    monkeypatch.setattr("getpass.getpass", lambda prompt="": asked.append(prompt) or "env-is-ignored-1")
    assert cli.main(["users", "add", "a", "--role", "agent"]) == 0
    assert len(asked) == 2
