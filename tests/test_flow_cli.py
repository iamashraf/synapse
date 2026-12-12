import getpass
import json

import pytest

from flow_fixtures import EXAMPLE
from flow_registry_fixtures import EXAMPLE_V2, roots
from synapse.flow import __main__ as cli
from synapse.flow import store
from seeded import CATALOGUE, without


@pytest.fixture
def env(tmp_path):
    root, prompts = roots(tmp_path)
    src, src2 = tmp_path / "flow.yaml", tmp_path / "flow2.yaml"
    src.write_text(EXAMPLE)
    src2.write_text(EXAMPLE_V2)
    return root, prompts, src, src2


def run(env, *argv):
    return cli.main(list(argv), root=env[0], cat=CATALOGUE)


def released(env):
    run(env, "add", "lost_card_line", str(env[2]))
    run(env, "publish", "lost_card_line", "v001", "--reason", "go")


def entry_points(env):
    return json.loads((env[0] / "entrypoints.json").read_text())["lines"]


def test_cli_validate_exit_codes(env, tmp_path, capsys):
    assert run(env, "validate", str(env[2])) == 0
    bad = tmp_path / "bad.yaml"
    bad.write_text(EXAMPLE.replace("timeout: bye, max_turns: bye", "max_turns: bye"))
    assert run(env, "validate", str(bad)) == 1
    assert "event_missing" in capsys.readouterr().out
    bad.write_text("schema: 1\nflow: [")
    assert run(env, "validate", str(bad)) == 1
    assert run(env, "validate", str(tmp_path / "missing.yaml")) == 1


def test_cli_publish_records_os_user_and_channel(env, monkeypatch):
    monkeypatch.setattr(getpass, "getuser", lambda: "someone")
    assert run(env, "add", "lost_card_line", str(env[2])) == 0
    assert run(env, "publish", "lost_card_line", "v001", "--reason", "first release") == 0
    rows = [json.loads(x) for x in store._audit_lines(env[0])]
    assert [(r["action"], r["actor"], r["channel"]) for r in rows] == [("add_candidate", "someone", "shell"),
                                                                       ("publish", "someone", "shell")]
    assert store.read("lost_card_line", "v001", env[0]).start == "front"


def test_cli_publish_refusal_exits_one_with_the_reason(env, capsys):
    run(env, "add", "lost_card_line", str(env[2]))
    assert cli.main(["publish", "lost_card_line", "v001", "--reason", "go"], root=env[0], cat=without("lost_card")) == 1
    assert "agent_not_active" in capsys.readouterr().err


def test_cli_without_a_studio_store_refuses(env, monkeypatch, capsys):
    monkeypatch.delenv("STUDIO_DB", raising=False)
    assert cli.main(["add", "lost_card_line", str(env[2])], root=env[0]) == 1
    assert "STUDIO_DB" in capsys.readouterr().err


def test_cli_bind_parses_name_at_version(env):
    released(env)
    assert run(env, "bind", "main", "lost_card_line@v001", "--label", "Main line", "--number", "+441234567") == 0
    assert run(env, "bind", "lab", "lost_card_line@v001", "--test-only") == 0
    got = entry_points(env)
    assert (got["main"]["flow"], got["main"]["version"], got["main"]["exposure"]) == ("lost_card_line", "v001", "public")
    assert got["main"]["number"] == "+441234567" and got["main"]["label"] == "Main line"
    assert got["lab"]["exposure"] == "test_only"


def test_cli_bind_rejects_a_spec_without_at(env):
    with pytest.raises(SystemExit) as e:
        run(env, "bind", "main", "lost_card_line")
    assert e.value.code == 2


def test_cli_unbind(env):
    released(env)
    run(env, "bind", "main", "lost_card_line@v001")
    assert run(env, "unbind", "main") == 0
    assert entry_points(env) == {}
    assert run(env, "unbind", "main") == 1


def test_cli_reason_with_newline_refused(env):
    run(env, "add", "lost_card_line", str(env[2]))
    assert run(env, "publish", "lost_card_line", "v001", "--reason", "one\ntwo") == 1
    assert json.loads(store._audit_lines(env[0])[-1])["action"] == "add_candidate"


def test_cli_reject_status_and_audit(env, capsys):
    run(env, "add", "lost_card_line", str(env[2]))
    assert run(env, "reject", "lost_card_line", "v001", "--reason", "no") == 0
    capsys.readouterr()
    assert run(env, "status") == 0
    assert "lost_card_line" in capsys.readouterr().out
    assert run(env, "audit") == 0
    out = capsys.readouterr().out
    assert "add_candidate" in out and "reject" in out


def test_cli_audit_exits_one_on_a_broken_chain(env):
    run(env, "add", "lost_card_line", str(env[2]))
    (env[0] / "audit.jsonl").write_bytes(b"junk\n")
    assert run(env, "audit") == 1


def test_rollback_through_cli_rebinds(env):
    released(env)
    run(env, "add", "lost_card_line", str(env[3]))
    run(env, "publish", "lost_card_line", "v002", "--reason", "go")
    run(env, "bind", "main", "lost_card_line@v002")
    assert run(env, "rollback", "lost_card_line", "--reason", "regression") == 0
    assert entry_points(env)["main"]["version"] == "v001"
    assert run(env, "rollback", "lost_card_line", "--reason", "again") == 1


def test_the_shell_never_migrates_the_live_studio_database(tmp_path):
    """A checkout newer than the running studio must not upgrade the studio's schema by validating a flow."""
    import sqlite3

    from synapse.flow.__main__ import studio_catalogue
    from synapse.studio.store import MIGRATIONS, Store
    db = tmp_path / "studio.db"
    Store(db).close()
    con = sqlite3.connect(db)
    con.execute("UPDATE meta SET value=? WHERE key='schema_version'", (str(len(MIGRATIONS) - 1),))
    con.commit()
    con.close()
    with pytest.raises(ValueError, match="schema"):
        studio_catalogue({"STUDIO_DB": str(db)})
    con = sqlite3.connect(db)
    assert con.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0] == str(len(MIGRATIONS) - 1)


def test_cli_add_with_a_version_and_the_published_body_again_mint_nothing(env, capsys):
    assert run(env, "add", "lost_card_line", str(env[2]), "--version", "v001") == 0
    run(env, "publish", "lost_card_line", "v001", "--reason", "go")
    assert run(env, "add", "lost_card_line", str(env[2]), "--version", "v001") == 0  # same content, same version
    assert run(env, "add", "lost_card_line", str(env[2])) == 0  # the active body, no version named
    assert "already added" in capsys.readouterr().out
    assert [v["version"] for v in store.list_flows(env[0])[0]["versions"]] == ["v001"] and len(store._audit_lines(env[0])) == 2
    assert run(env, "add", "lost_card_line", str(env[3])) == 0 and [v["version"] for v in store.list_flows(env[0])[0]["versions"]] == ["v001", "v002"]
