"""Tool lifecycle through the real routes: owner-registered connectors, the state machine, the ground-check."""
import json

import httpx
import pytest

from console_fixtures import PW, Env
from synapse.console.tools_api import ToolsConfig, load_connectors


# a connector that passes the tool checklist (synapse.tools.spec.publish_problems), so tools on it can be published
CRM = {"id": "crm", "host": "crm.example.com", "port": 443, "path": "/customers/{customer}", "description": "A customer's CRM record summary, by the customer's id."}


@pytest.fixture
def env(tmp_path):
    f = tmp_path / "connectors.json"
    f.write_text(json.dumps({"connectors": [CRM]}))
    return Env(tmp_path, tools=ToolsConfig(load_connectors(f)))


def rows(env, action=None):
    return [r for r in env.audit.rows if r["action"].startswith(action or "tools.")]


def mk(c, name="lookup_crm", connector="crm"):
    return c.post("/api/tools", json={"name": name, "title": "CRM lookup", "connector": connector}, headers=c.h)


def seat(env, name="bea", role="admin", roles=None):
    """Another signed-in user."""
    env.app.state.ctx.users.add_user(name, PW, role, roles=roles)
    return env.session(name)


def test_registry_loaded_from_owner_file_and_listed(env):
    items = env.admin.get("/api/connectors").json()["items"]
    assert items == [{"id": "crm", "host": "crm.example.com", "port": 443}]


def test_bad_owner_file_stops_load(tmp_path):
    f = tmp_path / "c.json"
    f.write_text(json.dumps({"connectors": [{"id": "x", "host": "127.0.0.1", "port": 80, "path": "/x/{customer}"}]}))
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
    assert env.admin.get("/api/tools").json()["items"][-1]["builtin"] is True
    assert rows(env)[-1]["reason"] == "egress_refused"
    assert env.admin.post("/api/tools", json={"name": "t", "title": "t", "host": "evil.com"}, headers=env.admin.h).status_code in (400, 422)


def test_roles_only_admin(env):
    for c in (env.sup, env.agent):
        assert mk(c).status_code == 403
        assert c.get("/api/tools").status_code == 403
        assert c.post("/api/ground-check", json={"kind": "tool", "name": "a"}, headers=c.h).status_code == 403
    assert mk(env.admin).status_code == 201
    for c in (env.sup, env.agent):
        assert c.post("/api/tools/lookup_crm/approve", headers=c.h).status_code == 403


def test_state_machine_one_audited_step_at_a_time(env):
    mk(seat(env))
    a = env.admin
    for verb in ("canary", "activate"):
        assert a.post(f"/api/tools/lookup_crm/{verb}", headers=a.h).status_code == 409
    state = lambda: next(t for t in a.get("/api/tools").json()["items"] if t["name"] == "lookup_crm")["state"]
    assert state() == "draft"
    for verb, to in (("approve", "approved"), ("canary", "canary"), ("activate", "active")):
        assert a.post(f"/api/tools/lookup_crm/{verb}", headers=a.h).json()["state"] == to
        assert state() == to
    assert a.post("/api/tools/lookup_crm/approve", headers=a.h).status_code == 409
    assert a.post("/api/tools/lookup_crm/activate", headers=a.h).status_code == 409
    acts = [(x["action"], x["outcome"]) for x in rows(env) if x["action"] != "tools.create"]
    assert ("tools.activate", "success") in acts and ("tools.canary", "refused") in acts
    assert a.post("/api/tools/nope/approve", headers=a.h).status_code == 404


def test_ground_check_reasons_and_never_activates(env):
    mk(env.admin)
    a = env.admin
    g = lambda **k: a.post("/api/ground-check", json={"kind": "tool", "name": "lookup_crm", **k}, headers=a.h).json()
    assert g() == {"ok": True, "reasons": []}
    assert a.post("/api/ground-check", json={"kind": "tool", "name": "lookup_crm", "policy_text": "deny connector crm"}, headers=a.h).status_code == 422
    ag = a.post("/api/ground-check", json={"kind": "agent", "name": "ag", "tools": ["lookup_crm"]}, headers=a.h).json()
    assert ag["ok"] is True
    unknown = a.post("/api/ground-check", json={"kind": "tool", "name": "x", "connector": "evil"}, headers=a.h).json()
    assert unknown["reasons"][0]["code"] == "connector_unregistered"
    assert next(t for t in a.get("/api/tools").json()["items"] if t["name"] == "lookup_crm")["state"] == "draft"
    assert [x["reason"] for x in rows(env, "tools.ground")][:3] == ["ground_pass", "ground_pass", "ground_fail"]


def test_builtin_tools_unchanged_and_listed_active(env):
    items = env.admin.get("/api/tools").json()["items"]
    assert {"name": "list_cards", "title": "List the caller's cards", "connector": None, "state": "active", "builtin": True,
            "kind": "lookup", "side_effect": "read", "breaker": None} in items
    assert mk(env.admin, name="list_cards").status_code == 422 == mk(env.admin, name="forget_me").status_code


def test_ui_contract_canary_body_and_audit_fields(tmp_path):
    """The console page sends exactly {share: int, calls: [str]} and reads exactly these audit fields; openapi.json (the vitest schema source) says the same."""
    import time
    from pathlib import Path
    from synapse.console.audit import JsonlAudit
    spec = json.loads((Path(__file__).parent.parent / "synapse/console/web/src/api/openapi.json").read_text())["components"]["schemas"]["CanaryIn"]
    assert set(spec["properties"]) == {"share", "calls"} and spec["required"] == ["share"] and spec["additionalProperties"] is False
    f = tmp_path / "connectors.json"
    f.write_text(json.dumps({"connectors": [CRM]}))
    e = Env(tmp_path, tools=ToolsConfig(load_connectors(f), audit_files=(tmp_path / "audit.jsonl",)), audit=JsonlAudit(tmp_path / "audit.jsonl", time.time))
    mk(seat(e)) 
    e.admin.post("/api/tools/lookup_crm/approve", headers=e.admin.h)
    body = {"share": 25, "calls": ["c-9", "c-10"]}
    r = e.admin.put("/api/tools/lookup_crm/canary", json=body, headers=e.admin.h)
    assert r.status_code == 200 and r.json() == {"share": 25, "calls": ["c-10", "c-9"]}
    assert e.admin.get("/api/tools/lookup_crm/canary").json() == r.json()
    items = e.admin.get("/api/tools/lookup_crm/audit").json()["items"]
    assert any(i["action"] == "tools.canary_set" and i["actor"] == e.app.state.ctx.users.get_any(e.admin.id).staff_id and i["reason"] == "ok" and i["ts"].endswith("Z") for i in items)
    assert all(set(i) == {"ts", "actor", "action", "outcome", "reason", "call_id"} for i in items)


def state_of(c, name="lookup_crm"):
    return next(t for t in c.get("/api/tools").json()["items"] if t["name"] == name)["state"]


@pytest.mark.parametrize("verb,before", [("approve", ()), ("canary", ("approve",)), ("activate", ("approve", "canary"))])
def test_the_author_may_approve_canary_and_activate_their_own_tool(env, verb, before):
    """No four-eyes. The author takes each step; each writes its audit rows; the canary stage is the control."""
    author = env.admin
    assert mk(author).status_code == 201
    for v in before:
        assert author.post(f"/api/tools/lookup_crm/{v}", headers=author.h).status_code == 200
    assert author.post(f"/api/tools/lookup_crm/{verb}", headers=author.h).status_code == 200
    assert state_of(author) == {"approve": "approved", "canary": "canary", "activate": "active"}[verb]
    assert [(x["outcome"], x["reason"]) for x in rows(env, f"tools.{verb}")][-2:] == [("attempt", "ok"), ("success", "ok")]


def test_the_author_still_cannot_jump_a_step_and_the_superuser_has_no_tools_permission(env):
    both = seat(env, "dana", "admin", roles=("admin", "supervisor"))
    assert mk(both).status_code == 201
    r = both.post("/api/tools/lookup_crm/activate", headers=both.h)
    assert r.status_code == 409 and r.json()["error"]["code"] == "illegal_transition"
    assert [(x["outcome"], x["reason"]) for x in rows(env, "tools.activate")][-2:] == [("attempt", "ok"), ("refused", "transition_refused")]
    su = seat(env, "root", "superuser")
    assert su.post("/api/tools/lookup_crm/approve", headers=su.h).json()["error"]["code"] == "forbidden"
    assert both.post("/api/tools/lookup_crm/approve", headers=both.h).status_code == 200


def test_an_unknown_tool_is_a_404(env):
    assert env.admin.post("/api/tools/nope/approve", headers=env.admin.h).status_code == 404


def test_the_author_may_set_the_canary_share_and_list_of_their_own_tool(env):
    author = env.admin
    mk(author)
    body = {"share": 100, "calls": ["c-1"]}
    draft = author.put("/api/tools/lookup_crm/canary", json=body, headers=author.h)
    assert draft.status_code == 409 and draft.json()["error"]["code"] == "illegal_transition"  # console-3 L13: a draft takes no canary share
    assert author.get("/api/tools/lookup_crm/canary").json() == {"share": 0, "calls": []}
    author.post("/api/tools/lookup_crm/approve", headers=author.h)
    assert author.put("/api/tools/lookup_crm/canary", json=body, headers=author.h).status_code == 200
    assert author.get("/api/tools/lookup_crm/canary").json() == {"share": 100, "calls": ["c-1"]}
    assert [(x["outcome"], x["reason"]) for x in rows(env, "tools.canary_set")][-2:] == [("attempt", "ok"), ("success", "ok")]
    assert author.put("/api/tools/nope/canary", json=body, headers=author.h).status_code == 404


def test_the_tools_list_carries_exactly_these_fields_never_the_author(env):
    mk(env.admin)
    keys = {"name", "title", "connector", "state", "builtin", "kind", "side_effect", "breaker"}
    items = seat(env).get("/api/tools").json()["items"]
    assert items and all(set(t) == keys for t in items)
    assert not any(k in json.dumps(items) for k in ('"by"', "created_by", '"author"'))
    from pathlib import Path
    spec = json.loads((Path(__file__).parent.parent / "synapse/console/web/src/api/openapi.json").read_text())["components"]["schemas"]
    assert set(spec["ToolItem"]["properties"]) == keys


def test_create_refuses_reserved_and_non_flow_names(env):
    from synapse.flow.catalogue import RESERVED
    from synapse.workers import base
    assert RESERVED >= {base.STEP_REFUSED_TOOL}
    for bad in ("transfer", "step_refused", "crm2", "a" * 33, "Lookup", "weather"):
        r = mk(env.admin, name=bad)
        assert r.status_code == 422 and r.json()["error"]["code"] == "invalid_name", bad
    assert mk(env.admin).status_code == 201


class Breakers:
    def __init__(self, answer):
        self.answer = answer

    async def breakers(self):
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


def with_callstate(tmp_path, client):
    from synapse.console.calls_api import CallsConfig
    f = tmp_path / "connectors.json"
    f.write_text(json.dumps({"connectors": [CRM, {"id": "maps", "host": "maps.example.com", "port": 443, "data_class": "public", "min_tier": "unverified",
                                                   "description": "A place's address and opening hours, by its name."}]}))
    env = Env(tmp_path, tools=ToolsConfig(load_connectors(f)), calls=CallsConfig(client=client))
    mk(env.admin)
    mk(env.admin, name="find_place", connector="maps")
    return {i["name"]: i for i in env.admin.get("/api/tools").json()["items"]}


def test_a_connector_row_shows_kind_side_effect_and_its_connectors_breaker(tmp_path):
    items = with_callstate(tmp_path, Breakers({"breakers": {"connector:crm": "open"}}))
    assert {k: items["lookup_crm"][k] for k in ("kind", "side_effect", "breaker")} == {"kind": "connector", "side_effect": "read", "breaker": "open"}
    assert items["find_place"]["breaker"] == "closed"
    assert items["list_cards"]["kind"] == "lookup" and items["list_cards"]["breaker"] is None
    assert items["request_freeze"]["side_effect"] == "write"


def test_breaker_is_unknown_when_call_state_cannot_answer(tmp_path):
    from synapse.console.callstate_client import CallStateDown
    for client in (Breakers(CallStateDown("ConnectError")), Breakers({"nope": 1}), None):
        (tmp_path / str(id(client))).mkdir()
        items = with_callstate(tmp_path / str(id(client)), client)
        assert items["lookup_crm"]["breaker"] == "unknown"


def test_the_tools_list_reads_sqlite_off_the_event_loop(env, monkeypatch):
    """BEGIN IMMEDIATE waits up to 5 s for the write lock: on the event loop it would stall every console request."""
    import asyncio

    from synapse.console import tools_api
    real, on_loop = tools_api.store.tx, []

    def tx(path):
        try:
            asyncio.get_running_loop()
            on_loop.append(True)
        except RuntimeError:
            pass
        return real(path)
    mk(env.admin)
    monkeypatch.setattr(tools_api.store, "tx", tx)
    assert env.admin.get("/api/tools").status_code == 200 and on_loop == []


def mcp_env(tmp_path, handler):
    return Env(tmp_path, tools=ToolsConfig(mcp=httpx.AsyncClient(base_url="http://mcp", transport=httpx.MockTransport(handler))))


def test_mcp_servers_off_when_no_gateway(env):
    assert env.admin.get("/api/mcp/servers").json() == {"status": "off", "items": []}
    assert env.agent.get("/api/mcp/servers").status_code == 403


def test_mcp_servers_listed_from_the_gateway(tmp_path):
    item = {"name": "sample", "host": "mcp-sample:8823", "reachable": True, "tools": [{"name": "rate", "description": "Rate."}]}
    e = mcp_env(tmp_path, lambda r: httpx.Response(200, json={"items": [{**item, "extra": "x"}]}))
    assert e.admin.get("/api/mcp/servers").json() == {"status": "ok", "items": [item]}


def _boom(r):
    raise httpx.ConnectError("secret-host")


@pytest.mark.parametrize("handler", [lambda r: httpx.Response(500, text="boom"), lambda r: httpx.Response(200, text="not json"), _boom])
def test_mcp_servers_unreachable_gateway_is_a_status_not_an_error(tmp_path, handler):
    got = mcp_env(tmp_path, handler).admin.get("/api/mcp/servers")
    assert got.status_code == 200 and got.json() == {"status": "unreachable", "items": []}


def test_concurrent_exports_use_their_own_temp_file_and_leave_none_behind(tmp_path):
    import json
    import threading
    from synapse.console import tools_export
    from synapse.console.store import init
    db = init(tmp_path / "c")
    out = tmp_path / "export" / "tools.json"
    out.parent.mkdir()
    errs = []

    def go():
        try:
            for _ in range(10):
                tools_export.write(db, out)
        except Exception as e:
            errs.append(e)
    ts = [threading.Thread(target=go) for _ in range(6)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert not errs and json.loads(out.read_text())["tools"] == [] and [p.name for p in out.parent.iterdir()] == ["tools.json"]
