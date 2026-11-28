"""Tool lifecycle through the real routes: owner-registered connectors, the state machine, the ground-check."""
import json

import pytest

from console_fixtures import PW, Env
from synapse.console.tools_api import ToolsConfig, load_connectors


@pytest.fixture
def env(tmp_path):
    f = tmp_path / "connectors.json"
    f.write_text(json.dumps({"connectors": [{"id": "crm", "host": "crm.example.com", "port": 443}]}))
    return Env(tmp_path, tools=ToolsConfig(load_connectors(f)))


def rows(env, action=None):
    return [r for r in env.audit.rows if r["action"].startswith(action or "tools.")]


def mk(c, name="lookup_crm", connector="crm"):
    return c.post("/api/tools", json={"name": name, "title": "CRM lookup", "connector": connector}, headers=c.h)


def seat(env, name="bea", role="admin", roles=None):
    """Another signed-in user: a tool's author cannot move it, so the tests that move a tool create it with this seat."""
    env.app.state.ctx.users.add_user(name, PW, role, roles=roles)
    return env.session(name)


def test_registry_loaded_from_owner_file_and_listed(env):
    items = env.admin.get("/api/connectors").json()["items"]
    assert items == [{"id": "crm", "host": "crm.example.com", "port": 443}]


def test_bad_owner_file_stops_load(tmp_path):
    f = tmp_path / "c.json"
    f.write_text(json.dumps({"connectors": [{"id": "x", "host": "127.0.0.1", "port": 80}]}))
    with pytest.raises(ValueError):
        load_connectors(f)


def test_admin_cannot_add_an_egress_host_and_it_is_audited(env):
    r = env.admin.post("/api/connectors", json={"id": "evil", "host": "evil.example.com", "port": 443}, headers=env.admin.h)
    assert r.status_code == 403 and r.json()["error"]["code"] == "egress_owner_only"
    assert env.admin.get("/api/connectors").json()["items"][0]["id"] == "crm" and len(env.admin.get("/api/connectors").json()["items"]) == 1
    assert [(x["action"], x["outcome"], x["reason"]) for x in rows(env, "connectors.")] == [("connectors.add", "refused", "egress_refused")]


def test_tool_with_unregistered_connector_refused_and_audited(env):
    r = mk(env.admin, connector="evil")
    assert r.status_code == 403
    assert env.admin.get("/api/tools").json()["items"][-1]["builtin"] is True  # nothing stored
    assert rows(env)[-1]["reason"] == "egress_refused"
    assert env.admin.post("/api/tools", json={"name": "t", "title": "t", "host": "evil.com"}, headers=env.admin.h).status_code in (400, 422)


def test_roles_only_admin(env):
    for c in (env.sup, env.agent):
        assert mk(c).status_code == 403
        assert c.get("/api/tools").status_code == 403
        assert c.post("/api/ground-check", json={"kind": "tool", "name": "a", "policy_text": ""}, headers=c.h).status_code == 403
    assert mk(env.admin).status_code == 201
    for c in (env.sup, env.agent):
        assert c.post("/api/tools/lookup_crm/approve", headers=c.h).status_code == 403


def test_state_machine_one_audited_step_at_a_time(env):
    mk(seat(env))
    a = env.admin
    for verb in ("canary", "activate"):  # jumps from draft
        assert a.post(f"/api/tools/lookup_crm/{verb}", headers=a.h).status_code == 409
    state = lambda: next(t for t in a.get("/api/tools").json()["items"] if t["name"] == "lookup_crm")["state"]
    assert state() == "draft"
    for verb, to in (("approve", "approved"), ("canary", "canary"), ("activate", "active")):
        assert a.post(f"/api/tools/lookup_crm/{verb}", headers=a.h).json()["state"] == to
        assert state() == to
    assert a.post("/api/tools/lookup_crm/approve", headers=a.h).status_code == 409  # no going back
    assert a.post("/api/tools/lookup_crm/activate", headers=a.h).status_code == 409
    acts = [(x["action"], x["outcome"]) for x in rows(env) if x["action"] != "tools.create"]
    assert ("tools.activate", "success") in acts and ("tools.canary", "refused") in acts
    assert a.post("/api/tools/nope/approve", headers=a.h).status_code == 404


def test_ground_check_reasons_and_never_activates(env):
    mk(env.admin)
    a = env.admin
    g = lambda **k: a.post("/api/ground-check", json={"kind": "tool", "name": "lookup_crm", **k}, headers=a.h).json()
    assert g(policy_text="deny connector crm") == {"ok": False, "reasons": [
        {"code": "denied_connector", "subject": "lookup_crm", "line": "deny connector crm"}]}
    assert g(policy_text="deny tool other\nsomething else")["ok"] is True
    ag = a.post("/api/ground-check", json={"kind": "agent", "name": "ag", "tools": ["lookup_crm"], "policy_text": "deny tool lookup_crm"}, headers=a.h).json()
    assert ag["ok"] is False
    unknown = a.post("/api/ground-check", json={"kind": "tool", "name": "x", "connector": "evil", "policy_text": ""}, headers=a.h).json()
    assert unknown["reasons"][0]["code"] == "connector_unregistered"
    assert next(t for t in a.get("/api/tools").json()["items"] if t["name"] == "lookup_crm")["state"] == "draft"
    assert [x["reason"] for x in rows(env, "tools.ground")][:2] == ["ground_fail", "ground_pass"]


def test_builtin_tools_unchanged_and_listed_active(env):
    items = env.admin.get("/api/tools").json()["items"]
    assert {"name": "list_cards", "title": "List the caller's cards", "connector": None, "state": "active", "builtin": True, "yours": False} in items
    assert mk(env.admin, name="list_cards").status_code == 422  # cannot shadow a built-in


def test_ui_contract_canary_body_and_audit_fields(tmp_path):
    """The console page sends exactly {share: int, calls: [str]} and reads exactly these audit fields; openapi.json (the vitest schema source) says the same."""
    import time
    from pathlib import Path
    from synapse.console.audit import JsonlAudit
    spec = json.loads((Path(__file__).parent.parent / "synapse/console/web/src/api/openapi.json").read_text())["components"]["schemas"]["CanaryIn"]
    assert set(spec["properties"]) == {"share", "calls"} and spec["required"] == ["share"] and spec["additionalProperties"] is False
    f = tmp_path / "connectors.json"
    f.write_text(json.dumps({"connectors": [{"id": "crm", "host": "crm.example.com", "port": 443}]}))
    e = Env(tmp_path, tools=ToolsConfig(load_connectors(f), audit_files=(tmp_path / "audit.jsonl",)), audit=JsonlAudit(tmp_path / "audit.jsonl", time.time))
    mk(seat(e))  # another admin's tool: the author cannot set its canary (ADR 0140)
    body = {"share": 25, "calls": ["c-9", "c-10"]}
    r = e.admin.put("/api/tools/lookup_crm/canary", json=body, headers=e.admin.h)
    assert r.status_code == 200 and r.json() == {"share": 25, "calls": ["c-10", "c-9"]}  # the route stores the ids sorted and unique
    assert e.admin.get("/api/tools/lookup_crm/canary").json() == r.json()
    items = e.admin.get("/api/tools/lookup_crm/audit").json()["items"]
    assert any(i["action"] == "tools.canary_set" and isinstance(i["actor"], int) and i["reason"] == "ok" and i["ts"].endswith("Z") for i in items)
    assert all(set(i) == {"ts", "actor", "action", "outcome", "reason", "call_id"} for i in items)


def state_of(c, name="lookup_crm"):
    return next(t for t in c.get("/api/tools").json()["items"] if t["name"] == name)["state"]


@pytest.mark.parametrize("verb,before", [("approve", ()), ("canary", ("approve",)), ("activate", ("approve", "canary"))])
def test_the_author_cannot_approve_canary_or_activate_their_own_tool(env, verb, before):
    """Separation of duties (ADR 0140): every lifecycle step, one refusal, one audit row; another admin may take the step."""
    author, other = env.admin, seat(env)
    assert mk(author).status_code == 201
    for v in before:
        assert other.post(f"/api/tools/lookup_crm/{v}", headers=other.h).status_code == 200
    was = state_of(author)
    r = author.post(f"/api/tools/lookup_crm/{verb}", headers=author.h)
    assert r.status_code == 403 and r.json()["error"]["code"] == "separation_of_duties"
    assert state_of(author) == was
    assert [(x["outcome"], x["reason"]) for x in rows(env, f"tools.{verb}")][-2:] == [("attempt", "ok"), ("refused", "own_tool_move")]
    assert other.post(f"/api/tools/lookup_crm/{verb}", headers=other.h).status_code == 200


def test_the_rule_follows_the_person_whatever_their_roles(env):
    """A multi-role author (admin and supervisor) is the same person; the superuser holds no tools permission at all."""
    both = seat(env, "dana", "admin", roles=("admin", "supervisor"))
    assert mk(both).status_code == 201
    assert both.post("/api/tools/lookup_crm/approve", headers=both.h).json()["error"]["code"] == "separation_of_duties"
    su = seat(env, "root", "superuser")
    assert su.post("/api/tools/lookup_crm/approve", headers=su.h).json()["error"]["code"] == "forbidden"
    assert env.admin.post("/api/tools/lookup_crm/approve", headers=env.admin.h).status_code == 200


def test_an_unknown_tool_is_a_404_and_an_authors_jump_is_an_author_refusal(env):
    assert env.admin.post("/api/tools/nope/approve", headers=env.admin.h).status_code == 404
    mk(env.admin)
    r = env.admin.post("/api/tools/lookup_crm/activate", headers=env.admin.h)  # the author's own jump: still the author refusal, no state hint
    assert r.status_code == 403 and r.json()["error"]["code"] == "separation_of_duties"


def test_the_list_says_which_tools_are_yours_and_nothing_else_about_the_author(env):
    mk(env.admin)
    mine = next(t for t in env.admin.get("/api/tools").json()["items"] if t["name"] == "lookup_crm")
    theirs = next(t for t in seat(env).get("/api/tools").json()["items"] if t["name"] == "lookup_crm")
    assert mine["yours"] is True and theirs["yours"] is False and "created_by" not in mine
    assert all(t["yours"] is False for t in env.admin.get("/api/tools").json()["items"] if t["builtin"])


def test_the_author_cannot_set_the_canary_share_or_list_of_their_own_tool(env):
    """Else an author could set 100 percent on their own draft, and another admin's Start canary would open it to every call."""
    author, other = env.admin, seat(env)
    mk(author)
    body = {"share": 100, "calls": ["c-1"]}
    r = author.put("/api/tools/lookup_crm/canary", json=body, headers=author.h)
    assert r.status_code == 403 and r.json()["error"]["code"] == "separation_of_duties"
    assert author.get("/api/tools/lookup_crm/canary").json() == {"share": 0, "calls": []}
    assert [(x["outcome"], x["reason"]) for x in rows(env, "tools.canary_set")][-2:] == [("attempt", "ok"), ("refused", "own_tool_move")]
    assert other.put("/api/tools/lookup_crm/canary", json=body, headers=other.h).status_code == 200
    assert author.put("/api/tools/nope/canary", json=body, headers=author.h).status_code == 404


def test_the_tools_list_carries_exactly_these_fields_never_the_author(env):
    mk(env.admin)
    keys = {"name", "title", "connector", "state", "builtin", "yours"}
    items = seat(env).get("/api/tools").json()["items"]
    assert items and all(set(t) == keys for t in items)
    assert not any(k in json.dumps(items) for k in ('"by"', "created_by", '"author"'))
    from pathlib import Path  # the response model is the guard: openapi.json (the web's schema source) says the same
    spec = json.loads((Path(__file__).parent.parent / "synapse/console/web/src/api/openapi.json").read_text())["components"]["schemas"]
    assert set(spec["ToolItem"]["properties"]) == keys
