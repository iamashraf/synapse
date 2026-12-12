"""GET /api/people: staff ids to names, only for users the viewer may see (`sees`), ids only, capped."""
from synapse.console.names import MAX_IDS, visible
from test_console_users_api import W

import pytest


@pytest.fixture
def w(tmp_path):
    return W(tmp_path)


def sid(w, role):
    return w.users.get_any(w.t[role]).staff_id


def people(w, role, ids):
    r = w.c[role].get("/api/people", params={"ids": ",".join(ids)})
    assert r.status_code == 200, r.text
    return r.json()["names"]


def test_a_supervisor_gets_the_names_of_their_team_and_themself_only(w):
    me = w.users.get_any(w.id["supervisor"]).staff_id
    got = people(w, "supervisor", [sid(w, "agent"), me, sid(w, "admin"), sid(w, "superuser")])
    assert got == {sid(w, "agent"): "tgtagent", me: "actsupervisor"}


def test_an_admin_sees_supervisors_and_gets_the_id_back_for_agents_by_omission(w):
    got = people(w, "admin", [sid(w, "supervisor"), sid(w, "agent")])
    assert got == {sid(w, "supervisor"): "tgtsupervisor"}


def test_an_agent_sees_only_themself(w):
    me = w.users.get_any(w.id["agent"]).staff_id
    assert people(w, "agent", [me, sid(w, "agent"), sid(w, "supervisor")]) == {me: "actagent"}


def test_unknown_and_malformed_ids_are_left_out_alike(w):
    got = people(w, "superuser", [sid(w, "agent"), "agent-9999", "tgtagent", "1", "AGENT-0001", "x" * 50])
    assert got == {sid(w, "agent"): "tgtagent"}


def test_the_list_is_capped(w):
    ids = [sid(w, "agent")] * MAX_IDS + [sid(w, "admin")]
    assert people(w, "superuser", ids) == {sid(w, "agent"): "tgtagent"}  # the 51st id is not read


def test_signed_out_is_refused_and_a_masked_name_stays_masked(w):
    assert w.client().get("/api/people").status_code == 401
    assert visible(w.app.state.ctx, w.users.get_any(w.id["superuser"]), [sid(w, "agent"), 7, None]) == {sid(w, "agent"): "tgtagent"}


def test_explain_names_a_person_line_and_a_graph_decider_for_the_viewer(w):
    from synapse.console.explain_api import name_people
    ctx, su = w.app.state.ctx, w.users.get_any(w.id["superuser"])
    ag = sid(w, "agent")
    out = {"turns": [{"people": [{"seq": 1, "by": ag}, {"seq": 2, "by": "adm-9999"}]}], "graph": [{"by": {"kind": "staff", "who": ag}}, {"by": {"kind": "clock", "who": None}}, {"by": None}]}
    got = name_people(ctx, su, out)
    assert [p["by"] for p in got["turns"][0]["people"]] == ["tgtagent", "adm-9999"]
    assert [g["by"] and g["by"]["who"] for g in got["graph"]] == ["tgtagent", None, None]
    assert name_people(ctx, su, {"turns": [], "graph": None})["graph"] is None
