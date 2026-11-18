"""Users data model v1.6a: staff ids, invites, status, migration, hierarchy helpers."""
import sqlite3

import pytest

from synapse.console import authz
from synapse.console.store import init
from synapse.console.users import LastSuperuser, Users

PW = "correct horse battery"
OLD = """CREATE TABLE users(
  id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE, role TEXT NOT NULL CHECK(role IN ('agent','supervisor','admin')),
  pwhash TEXT NOT NULL, disabled INTEGER NOT NULL DEFAULT 0, created_at REAL NOT NULL);"""


@pytest.fixture
def users(tmp_path):
    return Users(init(tmp_path / "d"))


def test_staff_ids_count_per_prefix_and_are_never_reused(users):
    a, b = users.add_user("aaa", PW, "agent"), users.add_user("bbb", PW, "agent")
    s = users.add_user("sss", PW, "supervisor")
    assert (a.staff_id, b.staff_id, s.staff_id) == ("agent-0001", "agent-0002", "sup-0001")
    users.disable("bbb")
    assert users.add_user("ccc", PW, "agent").staff_id == "agent-0003"  # not reused across a disable
    assert users.add_user("root", PW, "superuser").staff_id == "su-0001"
    assert users.add_user("adm", PW, "admin").staff_id == "adm-0001"


def test_create_invited_and_activate(users):
    u = users.create_invited("newbie", "agent")
    assert users.status(u.id) == "invited" and users.verify("newbie", PW) is None
    code, exp = users.invite(u.id, 1000.0)
    assert len(code) == 19 and code.count("-") == 3 and not set(code) & set("01OIL")
    assert exp == 1000.0 + 86400
    assert users.activate("newbie", code.lower(), PW, 1001.0) == "ok"
    assert users.status(u.id) == "active" and users.verify("newbie", PW).id == u.id
    assert users.activate("newbie", code, PW, 1002.0) == "invalid"  # single use


def test_invite_expiry_replacement_and_state_checks(users):
    u = users.create_invited("newbie", "agent")
    old, _ = users.invite(u.id, 0.0)
    new, _ = users.invite(u.id, 10.0)
    assert users.activate("newbie", old, PW, 11.0) == "invalid"
    assert users.activate("newbie", new, PW, 10.0 + 86400 + 1) == "invalid"  # expired
    assert users.activate("ghost", new, PW, 11.0) == "invalid"
    users.disable("newbie")
    assert users.activate("newbie", new, PW, 11.0) == "invalid"
    users.enable("newbie")
    assert users.activate("newbie", new, "short", 11.0) == "weak"  # weak does not burn the code
    assert users.activate("newbie", new, PW, 11.0) == "ok"


def test_last_superuser_cannot_be_disabled(users):
    users.add_user("root", PW, "superuser")
    with pytest.raises(LastSuperuser):
        users.disable("root")
    users.add_user("root2", PW, "superuser")
    assert users.disable("root") and users.count_active("superuser") == 1


def test_set_password_by_id_and_flag(users):
    u = users.add_user("root", PW, "superuser", must_change=True)
    assert users.get(u.id).must_change_password
    assert users.set_password(u.id, PW + "x", must_change=False) and not users.get(u.id).must_change_password


def test_migration_from_an_old_schema_file(tmp_path):
    d = tmp_path / "d"
    d.mkdir(mode=0o700)
    c = sqlite3.connect(d / "console.sqlite3")
    c.execute(OLD)
    c.executemany("INSERT INTO users(name, role, pwhash, created_at) VALUES(?,?,?,?)",
                  [("a1", "agent", "h", 1.0), ("ad", "admin", "h", 2.0), ("a2", "agent", "h", 3.0)])
    c.commit(); c.close()
    for _ in range(2):  # idempotent
        users = Users(init(d))
    rows = users.raw("SELECT name, staff_id, must_change_password FROM users ORDER BY id")
    assert rows == [("a1", "agent-0001", 0), ("ad", "adm-0001", 0), ("a2", "agent-0002", 0)]
    assert users.add_user("root", PW, "superuser").staff_id == "su-0001"  # the CHECK no longer blocks it
    assert users.add_user("a3", PW, "agent").staff_id == "agent-0003"


def test_hierarchy_table():
    R = ("superuser", "admin", "supervisor", "agent")
    creates = {("superuser", "admin"), ("admin", "supervisor"), ("supervisor", "agent")}
    controls = creates | {("admin", "agent")}
    for a in R:
        for t in R:
            assert authz.can_create(a, t) == ((a, t) in creates)
            assert authz.controls(a, t) == ((a, t) in controls)


def test_several_roles_highest_is_the_role_and_the_staff_prefix(users):
    u = users.add_user("both", PW, "agent", roles=("supervisor", "admin"))
    assert u.role == "admin" and u.roles == ("admin", "supervisor") and u.staff_id == "adm-0001"
    got = users.get(u.id)
    assert got == u and got.roles == ("admin", "supervisor")
    assert users.create_invited("inv", "agent", roles=("agent", "supervisor")).staff_id == "sup-0001"
    with pytest.raises(ValueError):
        users.add_user("bad", PW, "agent", roles=("agent", "root"))


def test_set_roles_keeps_the_staff_id(users):
    u = users.add_user("both", PW, "agent", roles=("supervisor", "agent"))
    assert users.set_roles(u.id, ("supervisor",))
    got = users.get(u.id)
    assert got.roles == ("supervisor",) and got.staff_id == "sup-0001"


def test_migration_gives_roles_equal_to_role(tmp_path):
    d = tmp_path / "d"
    d.mkdir(mode=0o700)
    c = sqlite3.connect(d / "console.sqlite3")
    c.execute(OLD)
    c.execute("INSERT INTO users(name, role, pwhash, created_at) VALUES('a1','admin','h',1.0)")
    c.commit(); c.close()
    assert Users(init(d)).raw("SELECT role, roles FROM users") == [("admin", "admin")]


def test_permissions_are_the_union_and_admins_have_no_calls():
    for r in ("admin", "superuser"):
        assert not {"calls.read", "calls.watch"} & set(authz.permissions(r))
    union = set(authz.permissions(["admin", "supervisor"]))
    assert {"calls.read", "calls.watch", "flows.publish"} <= union
    assert [n["id"] for n in authz.nav(["admin"])] == ["audit", "cost", "quality", "answers", "overview", "agents", "flows", "lines", "policies", "tools", "settings", "documents", "simulator", "builder", "users"]
    # admin-only pages must not reach a supervisor through the union
    assert not {"audit", "cost", "policies", "tools", "settings", "builder", "overview"} & {n["id"] for n in authz.nav(["supervisor"])}
    assert "calls" in [n["id"] for n in authz.nav(["admin", "supervisor"])]
    # /agents is gated by the route's own permission (flows.draft): admin and superuser see it, supervisor and agent never
    assert all("agents" in {n["id"] for n in authz.nav(r)} for r in ("admin", "superuser"))
    assert not any("agents" in {n["id"] for n in authz.nav(r)} for r in ("supervisor", "agent", ["agent", "supervisor"]))
