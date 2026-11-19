"""Teams (contract v1.6e): storage, admin-only create and assign, `team` on user items, a supervisor's team scope."""
import json
import sqlite3

import pytest

from console_fixtures import PW
from synapse.console import store
from test_console_users_api import W, err


@pytest.fixture
def w(tmp_path):
    return W(tmp_path, teams=False)


def team(w, name):
    r = w.post("admin", "/api/teams", {"name": name})
    assert r.status_code == 201, r.text
    return r.json()["team"]["id"]


def put(w, uid, tid):
    return w.post("admin", f"/api/users/{uid}/team", {"team_id": tid})


def listed(w, role):
    return {i["name"]: i for i in w.c[role].get("/api/users").json()["items"]}


# ---- storage -------------------------------------------------------------------------------------------------
def test_init_is_idempotent_and_adds_the_tables_to_an_existing_file(tmp_path):
    p = store.init(tmp_path / "d")
    c = sqlite3.connect(p)
    c.executescript("DROP TABLE teams; DROP TABLE team_members;")
    c.close()
    store.init(tmp_path / "d")
    store.init(tmp_path / "d")
    names = {r[0] for r in sqlite3.connect(p).execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"teams", "team_members"} <= names


# ---- routes --------------------------------------------------------------------------------------------------
def test_only_an_admin_creates_lists_and_assigns(w):
    tid = team(w, "Team Alpha")
    assert tid.isdigit()
    assert [t["name"] for t in w.c["admin"].get("/api/teams").json()["items"]][-1] == "Team Alpha"
    for role in ("superuser", "supervisor", "agent"):
        assert w.post(role, "/api/teams", {"name": "Nope"}).status_code == 403  # only an admin creates teams
    for role in ("superuser", "agent"):
        assert w.c[role].get("/api/teams").status_code == 403
        assert w.post(role, f"/api/users/{w.t['agent']}/team", {"team_id": tid}).status_code == 403
    assert w.client().post("/api/teams", json={"name": "x"}).status_code == 401


def test_team_names_are_checked(w):
    team(w, "Team Alpha")
    assert err(w.post("admin", "/api/teams", {"name": "team alpha"})) == "name_taken"  # case-folded
    for bad in ("", "  ", "x" * 65, "a\nb", "<b>"):
        assert err(w.post("admin", "/api/teams", {"name": bad})) == "invalid_name", bad
    assert w.post("admin", "/api/teams", {"name": "ok", "extra": 1}).status_code == 422
    assert w.post("admin", "/api/teams", {"name": 5}).status_code == 422


def test_assign_and_unassign_show_on_the_user_item(w):
    tid = team(w, "Team Alpha")
    r = put(w, w.t["supervisor"], tid)  # an admin assigns supervisors only
    assert r.status_code == 200 and r.json()["user"]["team"] == {"id": tid, "name": "Team Alpha"}
    assert listed(w, "admin")["tgtsupervisor"]["team"] == {"id": tid, "name": "Team Alpha"}
    tid2 = team(w, "Team Bravo")
    assert put(w, w.t["supervisor"], tid2).json()["user"]["team"]["id"] == tid2  # one team per user: it moves
    assert put(w, w.t["supervisor"], None).json()["user"]["team"] is None
    assert put(w, w.t["agent"], tid).status_code == 404  # an admin does not see agents


def test_assign_refusals(w):
    tid = team(w, "Team Alpha")
    assert put(w, w.t["supervisor"], "99999").status_code == 404
    assert put(w, w.t["supervisor"], 5).status_code == 422
    assert put(w, "99999", tid).status_code == 404
    assert put(w, w.t["admin"], tid).status_code == 404  # a peer admin is not visible
    assert put(w, w.id["admin"], tid).status_code == 403  # oneself: visible, not controlled


def test_changes_are_audited_without_names(w):
    tid = team(w, "Team Alpha")
    put(w, w.t["supervisor"], tid)
    rows = [r for r in w.audit.rows if r["reason"] in ("team_created", "team_assigned")]
    assert [r["reason"] for r in rows] == ["team_created", "team_assigned"]
    dump = json.dumps(w.audit.rows)
    assert "Team Alpha" not in dump and "tgtsupervisor" not in dump


# ---- scoping -------------------------------------------------------------------------------------------------
def setup_two_teams(w):
    a, b = team(w, "Team Alpha"), team(w, "Team Bravo")
    w.users.add_user("agentb", PW, "agent")
    w.users.assign_team(w.users.find("agentb"), int(b))  # an admin no longer assigns agents: set up directly
    w.users.assign_team(w.users.find("tgtagent"), int(a))
    put(w, w.id["supervisor"], a)
    return a, b


def test_a_supervisor_sees_only_their_teams_agents(w):
    setup_two_teams(w)
    w.users.add_user("loose", PW, "agent")  # no team
    assert set(listed(w, "supervisor")) == {"tgtagent"}  # not team B, not unassigned, not admins or supervisors
    assert set(listed(w, "admin")) == {"actsupervisor", "tgtsupervisor"}  # supervisors only


def test_a_supervisor_without_a_team_sees_nothing(w):
    assert w.c["supervisor"].get("/api/users").json()["items"] == []


def test_another_teams_agent_is_the_same_404_as_an_unknown_id(w):
    setup_two_teams(w)
    other = w.users.find("agentb")
    unknown = w.post("supervisor", "/api/users/99999/disable")
    for act in ("disable", "enable", "reset-password"):
        r = w.post("supervisor", f"/api/users/{other}/{act}")
        assert r.status_code == 404
        a, b = r.json(), unknown.json()
        a["error"].pop("ref"); b["error"].pop("ref")
        assert a == b
    assert w.users.status(other) == "active"
    assert w.post("supervisor", f"/api/users/{w.users.find('tgtagent')}/disable").status_code == 200


def test_a_combined_agent_supervisor_sees_their_teams_agents_only(w):
    a, b = setup_two_teams(w)
    both = w.users.add_user("both", PW, "supervisor", roles=("supervisor", "agent")).id
    w.users.assign_team(both, int(a))
    c = w.session("both")
    got = {i["name"] for i in c.get("/api/users").json()["items"]}
    assert got == {"tgtagent"}


def test_an_agent_created_by_a_supervisor_joins_their_team(w):
    a, _ = setup_two_teams(w)
    r = w.post("supervisor", "/api/users", {"name": "newbie", "role": "agent"})
    assert r.json()["user"]["team"]["id"] == a
    assert "newbie" in listed(w, "supervisor")


def test_supervisor_assigns_only_agents_of_their_own_team_scope(w):
    a, b = setup_two_teams(w)
    own, other = w.t["agent"], w.users.find("agentb")
    def sup(uid, tid): return w.post("supervisor", f"/api/users/{uid}/team", {"team_id": tid})
    assert sup(own, a).status_code == 200
    assert sup(own, b).status_code == 404  # not their team
    assert sup(own, None).status_code == 404  # unassigning would orphan the agent
    assert w.users.team_of(own)[0] == int(a)
    assert sup(other, a).status_code == 404 and w.users.team_of(other)[0] == int(b)  # another team's agent: same 404 as unknown
    assert sup(other, a).json()["error"]["code"] == "not_found"
    w.users.assign_team(own, int(a))
    for uid in (w.t["supervisor"], w.t["admin"], w.t["superuser"]):
        assert sup(uid, a).status_code == 404  # non-agents are not visible
    assert sup(w.id["supervisor"], a).status_code == 403  # oneself
    assert w.c["supervisor"].post("/api/teams", json={"name": "mine"}, headers=w.c["supervisor"].h).status_code == 403  # no team CRUD
    assert [t["name"] for t in w.c["supervisor"].get("/api/teams").json()["items"]] == ["Team Alpha"]


def test_admin_cannot_assign_agents_but_assigns_supervisors(w):
    tid = team(w, "Team Alpha")
    assert put(w, w.t["agent"], tid).status_code == 404
    assert put(w, w.t["supervisor"], tid).status_code == 200
    assert w.c["agent"].get("/api/teams").status_code == 403


def test_a_supervisor_without_a_team_cannot_create_an_agent(w):
    r = w.post("supervisor", "/api/users", {"name": "orphan", "role": "agent"})
    assert r.status_code == 409 and err(r) == "no_team" and w.users.find("orphan") is None
    assert w.post("admin", "/api/users", {"name": "supnew", "role": "supervisor"}).status_code == 201  # admin unchanged
