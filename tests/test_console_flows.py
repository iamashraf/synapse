"""Flow routes: reads, validate, drafts, layout, publish, reject, audit, hostile input."""
import copy
import json
import stat

import pytest

from console_fixtures import PW, Env, draft, example_graph
from flow_fixtures import EXAMPLE
from flow_registry_fixtures import EXAMPLE_V2, add, publish as publish_flow
from synapse.console.throttle import RateLimit
from synapse.flow import lines, loader, store

NAME = "lost_card_line"
POS = {"front": {"x": 10, "y": 20}, "bye": {"x": 5.5, "y": -3}}


def base_of(env, v="v001"):
    return {"version": v, "sha256": env.admin.get(f"/api/flows/{NAME}/versions/{v}").json()["sha256"]}


def codes(r):
    return r.json()["error"]["code"]


# ---- the guard on every route --------------------------------------------------------------------------------------
G = {"graph": {}, "base": None}
ROUTES = [  # method, path, body, roles allowed (admin always)
    ("GET", "/api/catalogue", None, ("sup",)),
    ("GET", "/api/flows", None, ("sup",)),
    ("GET", f"/api/flows/{NAME}/versions/v001", None, ("sup",)),
    ("POST", "/api/flows/validate", {"graph": {}}, ()),
    ("POST", f"/api/flows/{NAME}/drafts", G, ()),
    ("POST", f"/api/flows/{NAME}/versions/v001/publish", {"sha256": "0" * 64}, ()),
    ("POST", f"/api/flows/{NAME}/versions/v001/reject", {"reason": "no"}, ()),
]


@pytest.mark.parametrize("method,path,body,roles", ROUTES)
def test_no_session_401_wrong_role_403_csrf_on_writes(tmp_path, method, path, body, roles):
    env = Env(tmp_path, "one")
    anon = env.session("alice")
    anon.cookies.clear()
    assert anon.request(method, path, json=body).status_code == 401
    before = env.tree()
    for who in ("agent", "sup"):
        c = getattr(env, who)
        r = c.request(method, path, json=body, headers=c.h)
        if who in roles:
            assert r.status_code != 403
        else:
            assert r.status_code == 403 and codes(r) == "forbidden"
    if method != "GET":
        r = env.admin.request(method, path, json=body)  # no X-CSRF-Token
        assert r.status_code == 403 and codes(r) == "csrf_invalid"
        assert env.admin.request(method, path, json=body, headers={"X-CSRF-Token": "wrong"}).status_code == 403
    assert env.tree() == before


# ---- reads ---------------------------------------------------------------------------------------------------------
def test_flow_list_shape_and_can_per_role(tmp_path):
    env = Env(tmp_path, "two")
    r = env.admin.get("/api/flows")
    item = r.json()["items"][0]
    assert r.json()["next"] is None and set(item) == {"name", "description", "active", "versions", "bindings", "can"}
    assert item["name"] == NAME and item["active"] == "v002" and item["description"].endswith("(v2).")
    assert [v["version"] for v in item["versions"]] == ["v001", "v002"]
    assert set(item["versions"][0]) == {"version", "state", "sha256", "created_at", "by"}
    assert item["versions"][0]["state"] == "retired" and item["versions"][0]["created_at"].endswith("Z")
    assert item["can"] == ["flows.draft", "flows.publish"]
    assert env.sup.get("/api/flows").json()["items"][0]["can"] == []


def test_flow_list_names_the_lines_bound_to_each_flow(tmp_path):
    env = Env(tmp_path, "two")
    other = EXAMPLE.replace("flow: lost_card_line", "flow: other_line")
    store.add_candidate("other_line", other, fmt="yaml", actor="tester", channel="shell", root=env.root, prompts_root=env.prompts)
    store.publish("other_line", "v001", actor="tester", channel="shell", approval=None, reason="ready", root=env.root,
                  prompts_root=env.prompts)
    for line, version, exposure in (("main", "v002", "public"), ("test", "v001", "test_only")):
        lines.bind(line, NAME, version, number=None, label=line, exposure=exposure, actor="tester", channel="shell",
                   approval=None, root=env.root)
    items = {i["name"]: i for i in env.sup.get("/api/flows").json()["items"]}
    assert items[NAME]["bindings"] == [{"line": "main", "version": "v002", "test_only": False},
                                       {"line": "test", "version": "v001", "test_only": True}]
    assert items["other_line"]["bindings"] == []


def test_a_damaged_lines_registry_leaves_bindings_out_and_the_list_up(tmp_path, caplog):
    env = Env(tmp_path, "two")
    (env.root / "entrypoints.json").write_text("{ not json")
    r = env.sup.get("/api/flows")
    assert r.status_code == 200 and r.json()["items"][0]["name"] == NAME
    assert "bindings" not in r.json()["items"][0]  # unknown, not "none": the page says it cannot list them
    assert "flow_lines_unreadable" in caplog.text and "not json" not in caplog.text


def test_empty_registry_lists_nothing(tmp_path):
    assert Env(tmp_path).sup.get("/api/flows").json() == {"items": [], "next": None}


def test_version_detail_has_the_graph_and_null_layout(tmp_path):
    env = Env(tmp_path, "candidate")
    r = env.admin.get(f"/api/flows/{NAME}/versions/v001")
    d = r.json()
    assert set(d) == {"name", "version", "state", "sha256", "graph", "layout", "can"} and d["layout"] is None
    assert d["state"] == "candidate" and d["graph"] == example_graph() and d["can"] == ["flows.draft", "flows.publish"]
    assert env.sup.get(f"/api/flows/{NAME}/versions/v001").json()["can"] == []


@pytest.mark.parametrize("path", [
    "/api/flows/nope/versions/v001", f"/api/flows/{NAME}/versions/v009", f"/api/flows/{NAME}/versions/x",
    "/api/flows/..%2f..%2fetc/versions/v001", f"/api/flows/{NAME}/versions/..%2fregistry", "/api/flows/%2e%2e/versions/v001",
    f"/api/flows/{NAME}/versions/v001%00", "/api/flows/Lost_Card/versions/v001", f"/api/flows/{NAME}/versions/v1"])
def test_unknown_and_hostile_names_are_404_never_a_path(tmp_path, path):
    env = Env(tmp_path, "one")
    r = env.admin.get(path)
    assert r.status_code in (404, 400) and r.json()["error"]["ref"]


def test_a_damaged_version_file_is_503_not_500(tmp_path):
    env = Env(tmp_path, "one")
    (env.root / NAME / "v001.yaml").write_text(EXAMPLE_V2)
    r = env.admin.get(f"/api/flows/{NAME}/versions/v001")
    assert r.status_code == 503 and codes(r) == "dependency_down"
    assert env.admin.get("/api/flows").status_code == 503


# ---- validate ------------------------------------------------------------------------------------------------------
def test_validate_ok_and_coverage_and_never_stores(tmp_path):
    env = Env(tmp_path)
    r = env.admin.post("/api/flows/validate", json={"graph": example_graph()}, headers=env.admin.h)
    assert r.status_code == 200
    d = r.json()
    assert d["ok"] is True and d["issues"] == [] and d["coverage"]["edges"] == d["coverage"]["covered"] > 0
    assert env.tree() == {}


def test_validate_reports_issues_with_severity(tmp_path):
    env = Env(tmp_path)
    g = example_graph()
    g["edges"] = [e for e in g["edges"] if e["event"] != "timeout"]
    d = env.admin.post("/api/flows/validate", json={"graph": g}, headers=env.admin.h).json()
    assert d["ok"] is False and d["issues"]
    for i in d["issues"]:
        assert i["severity"] in ("error", "warning") and i["code"] and i["message"]
    bad = env.admin.post("/api/flows/validate", json={"graph": {"nodes": []}}, headers=env.admin.h).json()
    assert bad["ok"] is False and bad["issues"][0]["code"] == "graph_view" and bad["coverage"] == {"edges": 0, "covered": 0}
    assert env.tree() == {}


# ---- drafts --------------------------------------------------------------------------------------------------------
def test_first_draft_then_second_draft_on_the_latest(tmp_path):
    env = Env(tmp_path)
    r = draft(env.admin, example_graph(), None)
    assert r.status_code == 201
    d = r.json()
    assert d["version"] == "v001" and d["state"] == "candidate" and len(d["sha256"]) == 64
    assert d["sha256"] == loader.sha256(loader.load_text(EXAMPLE, fmt="yaml"))
    g2 = example_graph(description="second")
    r = draft(env.admin, g2, {"version": "v001", "sha256": d["sha256"]})
    assert r.status_code == 201 and r.json()["version"] == "v002"
    store.verify_audit(env.root)
    assert json.loads(store._audit_lines(env.root)[0])["actor"] == f"u{env.admin.id}"
    assert json.loads(store._audit_lines(env.root)[0])["channel"] == "console"


def test_invalid_graph_is_400_with_issues_and_nothing_is_stored(tmp_path):
    env = Env(tmp_path, "one")
    before = env.tree()
    g = example_graph()
    g["edges"] = [e for e in g["edges"] if e["event"] != "timeout"]
    r = draft(env.admin, g, base_of(env))
    assert r.status_code == 400 and codes(r) == "invalid_flow" and r.json()["error"]["details"]["issues"]
    assert env.tree() == before


def test_the_graph_must_be_for_the_flow_in_the_path(tmp_path):
    env = Env(tmp_path)
    r = draft(env.admin, example_graph(flow="other_flow"), None)
    assert r.status_code == 400 and r.json()["error"]["details"]["issues"][0]["code"] == "flow_name_mismatch"
    assert env.tree() == {}
    assert draft(env.admin, example_graph(), None, name="Bad..Name").status_code in (400, 404)


def test_stale_base_cases(tmp_path):
    env = Env(tmp_path, "two")
    before = env.tree()
    old = base_of(env, "v001")
    for base in (old, None, {"version": "v002", "sha256": "0" * 64}, {"version": "v009", "sha256": "0" * 64}):
        r = draft(env.admin, example_graph(description="x"), base)
        assert r.status_code == 409 and codes(r) == "stale_base", base
    assert draft(env.admin, example_graph(), base_of(env, "v002")).status_code == 201
    assert draft(env.admin, example_graph(), {"version": "v001", "sha256": "0" * 64}, name="brand_new").status_code == 409
    assert env.tree() != before and not any(k.startswith("brand_new") for k in env.tree())


def test_two_sessions_the_second_save_loses(tmp_path):
    env = Env(tmp_path, "one")
    other = env.session("alice")
    base = base_of(env)
    assert draft(env.admin, example_graph(description="mine"), base).status_code == 201
    r = draft(other, example_graph(description="theirs"), base)
    assert r.status_code == 409 and codes(r) == "stale_base"
    assert sorted(p.name for p in (env.root / NAME).glob("v*.json")) == ["v002.json"]


# ---- layout --------------------------------------------------------------------------------------------------------
def test_layout_is_stored_beside_the_version_and_returned(tmp_path):
    env = Env(tmp_path)
    assert draft(env.admin, example_graph(), None, layout=POS).status_code == 201
    p = env.root / NAME / "v001.layout.json"
    assert stat.S_IMODE(p.stat().st_mode) == 0o600 and json.loads(p.read_text()) == POS
    d = env.admin.get(f"/api/flows/{NAME}/versions/v001").json()
    assert d["layout"] == POS and d["graph"] == example_graph()
    assert not list(env.root.rglob(".*.tmp"))


def test_layout_never_changes_the_hash_or_the_document(tmp_path):
    a, b = Env(tmp_path / "a"), Env(tmp_path / "b")
    ra = draft(a.admin, example_graph(), None, layout=POS).json()
    rb = draft(b.admin, example_graph(), None, layout={"front": {"x": 999, "y": 1}}).json()
    assert ra["sha256"] == rb["sha256"]
    assert (a.root / NAME / "v001.json").read_bytes() == (b.root / NAME / "v001.json").read_bytes()
    assert b"999" not in (b.root / NAME / "v001.json").read_bytes()
    reg = json.loads((a.root / "registry.json").read_text())
    assert "layout" not in json.dumps(reg)


@pytest.mark.parametrize("layout", [
    {"ghost": {"x": 1, "y": 2}}, {"front": {"x": 1}}, {"front": {"x": 1, "y": 2, "z": 3}}, {"front": {"x": "1", "y": 2}},
    {"front": {"x": True, "y": 2}}, {"front": {"x": 1e999, "y": 2}}, {"front": {"x": 10**9, "y": 2}}, {"front": 5},
    {"front": None}, [], "x"])
def test_bad_layout_is_400_and_nothing_is_stored(tmp_path, layout):
    env = Env(tmp_path)
    r = env.admin.post(f"/api/flows/{NAME}/drafts", headers=env.admin.h,
                       content=json.dumps({"graph": example_graph(), "base": None, "layout": layout}))
    assert r.status_code in (400, 422) and r.status_code != 500
    assert env.tree() == {}


def test_nan_layout_is_refused(tmp_path):
    env = Env(tmp_path)
    raw = '{"graph": %s, "base": null, "layout": {"front": {"x": NaN, "y": 1}}}' % json.dumps(example_graph())
    r = env.admin.post(f"/api/flows/{NAME}/drafts", headers={**env.admin.h, "content-type": "application/json"}, content=raw)
    assert r.status_code in (400, 422) and env.tree() == {}


def test_a_damaged_layout_file_reads_as_null(tmp_path):
    env = Env(tmp_path)
    draft(env.admin, example_graph(), None, layout=POS)
    (env.root / NAME / "v001.layout.json").write_text("{not json")
    assert env.admin.get(f"/api/flows/{NAME}/versions/v001").json()["layout"] is None


# ---- publish and reject --------------------------------------------------------------------------------------------
def url(v="v001", act="publish"):
    return f"/api/flows/{NAME}/versions/{v}/{act}"


def test_publish_gates_activates_audits_and_emits(tmp_path):
    env = Env(tmp_path, "candidate")
    sha = base_of(env)["sha256"]
    r = env.admin.post(url(), json={"sha256": sha}, headers=env.admin.h)
    assert r.status_code == 200
    d = r.json()
    assert d["state"] == "active" and d["gate"]["ok"] is True
    assert {c["name"] for c in d["gate"]["checks"]} == {"validation", "prompts_active", "walk"}
    assert all(c["ok"] and isinstance(c["detail"], str) for c in d["gate"]["checks"])
    assert env.admin.get(f"/api/flows/{NAME}/versions/v001").json()["state"] == "active"
    assert env.events == [("flow.published", {"flow": NAME, "version": "v001", "sha256": sha})]
    assert [(x["action"], x["outcome"], x["reason"], x["resource"], x["actor"]) for x in env.audit.rows if x["action"] == "flows.publish"] == [
        ("flows.publish", "attempt", "ok", f"{NAME}@v001", env.admin.id), ("flows.publish", "success", "ok", f"{NAME}@v001", env.admin.id)]
    last = json.loads(store._audit_lines(env.root)[-1])
    assert (last["action"], last["actor"], last["channel"]) == ("publish", f"u{env.admin.id}", "console")
    # the stored actor stays u<id>; the list shows the console user's name to a viewer who may see that user
    assert env.admin.get("/api/flows").json()["items"][0]["versions"][0]["by"] == "alice"


def test_version_by_is_a_name_only_for_a_console_actor(tmp_path):
    env = Env(tmp_path)
    store.add_candidate(NAME, EXAMPLE, fmt="yaml", actor=f"u{env.admin.id}", channel="shell", root=env.root,
                        prompts_root=env.prompts)  # a shell user who happens to be called u<n>
    assert env.admin.get("/api/flows").json()["items"][0]["versions"][0]["by"] == f"u{env.admin.id}"
    draft(env.admin, example_graph(), base_of(env))
    assert env.admin.get("/api/flows").json()["items"][0]["versions"][1]["by"] == "alice"
    gone = Env(tmp_path / "other")  # an id this console does not have falls back to the stored actor
    store.add_candidate(NAME, EXAMPLE, fmt="yaml", actor="u999", channel="console", root=gone.root, prompts_root=gone.prompts)
    assert gone.admin.get("/api/flows").json()["items"][0]["versions"][0]["by"] == "u999"


def test_a_name_that_reads_like_an_actor_id_keeps_the_id_beside_it(tmp_path):
    env = Env(tmp_path)
    env.app.state.ctx.users.add_user("u7", PW, "admin")
    fake = env.session("u7")
    store.add_candidate(NAME, EXAMPLE, fmt="yaml", actor=f"u{fake.id}", channel="console", root=env.root, prompts_root=env.prompts)
    assert fake.get("/api/flows").json()["items"][0]["versions"][0]["by"] == f"u7 (u{fake.id})"


def test_a_version_by_name_runs_through_the_masker(tmp_path):
    env = Env(tmp_path)
    env.app.state.ctx.users.add_user("abc12345", PW, "admin")
    me = env.session("abc12345")
    store.add_candidate(NAME, EXAMPLE, fmt="yaml", actor=f"u{me.id}", channel="console", root=env.root, prompts_root=env.prompts)
    by = me.get("/api/flows").json()["items"][0]["versions"][0]["by"]
    assert by and "12345" not in by

def test_version_by_names_only_users_the_viewer_may_see(tmp_path):  # mutant: every user named (no visibility filter)
    env = Env(tmp_path)
    env.app.state.ctx.users.add_user("zed", PW, "superuser")
    zed = env.session("zed")
    for who in (env.admin, zed):
        store.add_candidate(NAME, EXAMPLE, fmt="yaml", actor=f"u{who.id}", channel="console", root=env.root,
                            prompts_root=env.prompts)

    def by(c):
        return [v["by"] for v in c.get("/api/flows").json()["items"][0]["versions"]]
    assert by(env.admin) == ["alice", f"u{zed.id}"]  # an admin sees themself, not a superuser (as in Users)
    assert by(env.sup) == [f"u{env.admin.id}", f"u{zed.id}"]  # a supervisor sees neither
    assert by(zed) == ["alice", "zed"]



def test_publish_sha_mismatch_is_409_and_changes_nothing(tmp_path):
    env = Env(tmp_path, "candidate")
    before = env.tree()
    r = env.admin.post(url(), json={"sha256": "f" * 64}, headers=env.admin.h)
    assert r.status_code == 409 and codes(r) == "sha_mismatch"
    assert env.tree() == before and env.events == []
    assert env.audit.rows[-1]["reason"] == "sha_mismatch" and env.audit.rows[-1]["outcome"] == "refused"


def test_publish_refusal_reasons_pass_through_by_name(tmp_path):
    env = Env(tmp_path, "one")
    sha = base_of(env)["sha256"]
    r = env.admin.post(url(), json={"sha256": sha}, headers=env.admin.h)  # already active
    assert r.status_code == 409 and codes(r) == "publish_refused"
    assert r.json()["error"]["details"] == {"reasons": ["not_a_candidate"]}
    add(env.root, env.prompts, EXAMPLE_V2)
    (env.root / NAME / "v002.yaml").write_text(EXAMPLE)  # edited after it was recorded
    sha2 = json.loads((env.root / "registry.json").read_text())["flows"][NAME]["versions"]["v002"]["sha256"]
    r = env.admin.post(url("v002"), json={"sha256": sha2}, headers=env.admin.h)
    assert r.status_code == 409 and r.json()["error"]["details"] == {"reasons": ["file_changed"]}
    assert env.events == [] and env.audit.rows[-1]["reason"] == "publish_refused"
    assert env.admin.post(url("v009"), json={"sha256": sha}, headers=env.admin.h).status_code == 404


def test_publish_failing_gate_by_prompt_names_the_reason(tmp_path):
    env = Env(tmp_path, "candidate")
    reg = json.loads((env.prompts / "registry.json").read_text())
    reg["agents"].pop("lost_card")
    (env.prompts / "registry.json").write_text(json.dumps(reg))
    r = env.admin.post(url(), json={"sha256": base_of(env)["sha256"]}, headers=env.admin.h)
    assert r.status_code == 409 and codes(r) == "publish_refused"
    assert "prompt_not_active" in r.json()["error"]["details"]["reasons"] or "validation_failed" in r.json()["error"]["details"]["reasons"]
    assert env.events == []


def test_a_publish_answers_state_and_gate_only(tmp_path):
    env = Env(tmp_path, "candidate")
    r = env.admin.post(url(), json={"sha256": base_of(env)["sha256"]}, headers=env.admin.h)
    assert r.status_code == 200 and set(r.json()) == {"state", "gate"} and r.json()["state"] == "active"


def test_a_failing_event_sink_never_undoes_a_publish(tmp_path):
    env = Env(tmp_path, "candidate")
    env.cfg.publish_event = lambda k, p: 1 / 0
    r = env.admin.post(url(), json={"sha256": base_of(env)["sha256"]}, headers=env.admin.h)
    assert r.status_code == 200


def test_reject_and_its_audit_has_no_reason_text(tmp_path):
    env = Env(tmp_path, "candidate")
    r = env.admin.post(url(act="reject"), json={"reason": "SECRET-WORDS not good enough"}, headers=env.admin.h)
    assert r.status_code == 200 and r.json() == {"state": "rejected"}
    assert env.admin.get(f"/api/flows/{NAME}/versions/v001").json()["state"] == "rejected"
    assert "SECRET-WORDS" in store._audit_lines(env.root)[-1].decode()  # the flow trail keeps it
    assert "SECRET-WORDS" not in json.dumps(env.audit.rows)  # the console audit has codes only
    assert env.events == []
    again = env.admin.post(url(act="reject"), json={"reason": "again"}, headers=env.admin.h)
    assert again.status_code == 409 and again.json()["error"]["details"] == {"reasons": ["not_a_candidate"]}


@pytest.mark.parametrize("reason", ["", "x" * 201, "a\nb", " "])
def test_reject_reason_is_bounded(tmp_path, reason):
    env = Env(tmp_path, "candidate")
    r = env.admin.post(url(act="reject"), json={"reason": reason}, headers=env.admin.h)
    assert r.status_code in (400, 422) and env.admin.get(f"/api/flows/{NAME}/versions/v001").json()["state"] == "candidate"


# ---- audit ---------------------------------------------------------------------------------------------------------
def test_audit_rows_for_draft_denied_and_refused_hold_no_graph_content(tmp_path):
    env = Env(tmp_path)
    g = example_graph(description="DISTINCTIVE-TEXT")
    draft(env.admin, g, None, layout=POS)
    draft(env.admin, g, None)  # stale
    draft(env.sup, g, None)  # denied
    draft(env.admin, {**g, "start": "nowhere"}, base_of(env))  # invalid
    rows = env.audit.rows
    flows = [(r["actor"], r["action"], r["outcome"], r["reason"]) for r in rows if r["action"] == "flows.draft"]
    assert (env.admin.id, "flows.draft", "success", "ok") in flows
    assert (env.admin.id, "flows.draft", "refused", "stale_base") in flows
    assert (env.admin.id, "flows.draft", "refused", "invalid_flow") in flows
    assert (env.sup.id, "flows.draft", "denied", "denied") in flows
    blob = json.dumps(rows)
    assert "DISTINCTIVE" not in blob and "front_door" not in blob and "lost_card_line@v001" in blob


def test_audit_down_means_503_and_nothing_stored(tmp_path):
    env = Env(tmp_path, "candidate")
    sha = base_of(env)["sha256"]
    before = env.tree()
    env.audit.fail = True
    r = draft(env.admin, example_graph(description="z"), base_of(env))
    assert r.status_code == 503 and codes(r) == "audit_unavailable"
    r = env.admin.post(url(), json={"sha256": sha}, headers=env.admin.h)
    assert r.status_code == 503 and codes(r) == "audit_unavailable"
    r = env.admin.post(url(act="reject"), json={"reason": "no"}, headers=env.admin.h)
    assert r.status_code == 503
    env.audit.fail = False
    assert env.tree() == before and env.events == []


# ---- hostile input -------------------------------------------------------------------------------------------------
def hostile(env, raw, path="drafts"):
    url = f"/api/flows/{NAME}/drafts" if path == "drafts" else "/api/flows/validate"
    return env.admin.post(url, headers={**env.admin.h, "content-type": "application/json"}, content=raw)


def test_hostile_graphs_never_500_and_store_nothing(tmp_path):
    env = Env(tmp_path)
    g = example_graph()
    deep = "[" * 100000 + "]" * 100000
    cases = {
        "deep_body": '{"graph": %s, "base": null}' % deep,
        "deep_graph": '{"graph": {"schema": 1, "flow": "lost_card_line", "description": "", "start": "a", "nodes": %s, "edges": []}, "base": null}' % deep,
        "deep_value": json.dumps({"graph": {**g, "nodes": [{"id": "front", "type": "end", "x": json.loads("[" * 50 + "]" * 50)}]}, "base": None}),
        "not_json": "{{{{",
        "wrong_top": "[1,2]",
        "graph_is_list": '{"graph": [], "base": null}',
        "unknown_field": json.dumps({"graph": g, "base": None, "evil": 1}),
        "unknown_node_field": json.dumps({"graph": {**g, "nodes": [{**n, "evil": 1} for n in g["nodes"]]}, "base": None}),
        "wrong_types": json.dumps({"graph": {**g, "nodes": "x", "edges": 5}, "base": None}),
        "node_not_dict": json.dumps({"graph": {**g, "nodes": [1, None, "a"]}, "base": None}),
        "huge_nodes": json.dumps({"graph": {**g, "nodes": [{"id": f"n{i}", "type": "end"} for i in range(5000)]}, "base": None}),
        "huge_string": json.dumps({"graph": {**g, "description": "x" * 500000}, "base": None}),
        "control_chars": json.dumps({"graph": {**g, "description": "a\u0000b\nc"}, "base": None}),
        "non_ascii_ids": json.dumps({"graph": {**g, "start": "fr\u00f6nt"}, "base": None}),
        "base_wrong": json.dumps({"graph": g, "base": 5}),
    }
    for name, raw in cases.items():
        for path in ("drafts", "validate"):
            r = hostile(env, raw, path)
            assert r.status_code in (200, 400, 413, 422), (name, path, r.status_code)
            if r.status_code != 200:
                assert r.json()["error"]["ref"], name
            if path == "drafts":
                assert r.status_code != 200 and r.status_code != 201, name
    assert env.tree() == {}


def test_a_deep_graph_to_validate_is_a_400(tmp_path):
    env = Env(tmp_path)
    deep = "[" * 200000 + "]" * 200000
    raw = '{"graph": {"schema": 1, "flow": "lost_card_line", "description": "", "start": "a", "nodes": %s, "edges": []}}' % deep
    r = hostile(env, raw, "validate")
    assert r.status_code == 400 and codes(r) == "bad_request"  # the body parser refuses it before our code runs


def test_oversize_body_is_413(tmp_path):
    env = Env(tmp_path)
    r = hostile(env, "x" * (2 * 1024 * 1024))
    assert r.status_code == 413 and codes(r) == "body_too_large"


# ---- rate limit ----------------------------------------------------------------------------------------------------
def test_writes_are_limited_to_30_a_minute_per_session(tmp_path):
    env = Env(tmp_path)
    seen = [env.admin.post("/api/flows/validate", json={"graph": {}}, headers=env.admin.h).status_code for _ in range(31)]
    assert seen[:30] == [200] * 30 and seen[30] == 429
    r = env.admin.post("/api/flows/validate", json={"graph": {}}, headers=env.admin.h)
    assert codes(r) == "rate_limited" and r.headers["retry-after"] == "60"
    assert env.admin.get("/api/flows").status_code == 200  # reads are not counted
    assert env.audit.rows[-1]["reason"] == "rate_limit" and env.audit.rows[-1]["actor"] == env.admin.id
    other = env.session("alice")  # a new session has its own count
    assert other.post("/api/flows/validate", json={"graph": {}}, headers=other.h).status_code == 200


def test_rate_limit_memory_is_bounded():
    t = [0.0]
    rl = RateLimit(lambda: t[0], limit=2, window=60, cap=100)
    for i in range(1000):
        assert rl.allow(f"s{i}")
    assert len(rl._hits) <= 100
    assert rl.allow("s999") and not rl.allow("s999")  # limit 2: the earlier hit plus this one
    t[0] = 61
    assert rl.allow("s999")


# ---- a busy flows lock is a 409, never a 500 -------------------------------------------------------------------------
@pytest.mark.parametrize("route", ["draft", "publish", "reject"])
def test_a_flows_lock_timeout_is_409_with_a_fixed_reason(tmp_path, monkeypatch, route):
    from synapse.flow.lock import LockTimeout

    def busy(*a, **k):
        raise LockTimeout("flows lock not free after 30s /secret/path/.lock")
    env = Env(tmp_path, "candidate") if route != "draft" else Env(tmp_path)
    monkeypatch.setattr(store, {"draft": "add_candidate", "publish": "publish", "reject": "reject"}[route], busy)
    if route == "draft":
        r = draft(env.admin, example_graph(), None)
    elif route == "publish":
        r = env.admin.post(url(), json={"sha256": base_of(env)["sha256"]}, headers=env.admin.h)
    else:
        r = env.admin.post(url(act="reject"), json={"reason": "no"}, headers=env.admin.h)
    assert r.status_code == 409 and codes(r) == "flows_busy"
    assert r.json()["error"]["message"] == "The flows are being changed by someone else. Try again in a moment."
    assert "secret" not in r.text and "30s" not in r.text and "Retry-After" not in r.headers
    assert [(x["outcome"], x["reason"]) for x in env.audit.rows[-2:]] == [("attempt", "ok"), ("refused", "flows_busy")]
    assert "secret" not in json.dumps(env.audit.rows)


# ---- every "attempt" audit row ends in exactly one terminal row ------------------------------------------------------
def _call(env, route):
    if route == "draft":
        return draft(env.admin, example_graph(), None)
    if route == "publish":
        return env.admin.post(url(), json={"sha256": base_of(env)["sha256"]}, headers=env.admin.h)
    return env.admin.post(url(act="reject"), json={"reason": "no"}, headers=env.admin.h)


def _env_for(tmp_path, route):
    return Env(tmp_path) if route == "draft" else Env(tmp_path, "candidate")


FN = {"draft": "add_candidate", "publish": "publish", "reject": "reject"}


@pytest.mark.parametrize("exc", [store.FlowRegistryError, OSError])
@pytest.mark.parametrize("route", ["draft", "publish", "reject"])
def test_a_store_failure_after_the_attempt_closes_it_once_with_a_fixed_reason(tmp_path, monkeypatch, route, exc):
    env = _env_for(tmp_path, route)

    def boom(*a, **k):
        raise exc("/secret/path detail")
    monkeypatch.setattr(store, FN[route], boom)
    r = _call(env, route)
    assert r.status_code == 503 and codes(r) == "dependency_down" and "secret" not in r.text
    rows = env.audit.rows
    assert [(x["outcome"], x["reason"]) for x in rows[-2:]] == [("attempt", "ok"), ("error", "upstream_down")]
    assert sum(1 for x in rows if x["outcome"] != "attempt" and x["action"] == rows[-1]["action"]) == 1
    assert "secret" not in json.dumps(rows)


@pytest.mark.parametrize("route", ["draft", "publish", "reject"])
def test_an_audit_failure_while_closing_fails_closed_with_503(tmp_path, monkeypatch, route):
    from synapse.flow.lock import LockTimeout
    env = _env_for(tmp_path, route)

    def busy(*a, **k):
        raise LockTimeout("x")
    monkeypatch.setattr(store, FN[route], busy)
    real = env.audit.write

    def write(actor, action, resource, outcome, call_id=None, reason=None):
        if outcome == "refused":
            raise OSError("disk full")
        real(actor, action, resource, outcome, call_id, reason)
    monkeypatch.setattr(env.audit, "write", write)
    r = _call(env, route)
    assert r.status_code == 503 and codes(r) == "audit_unavailable"


def test_a_refused_publish_still_writes_exactly_one_terminal_row(tmp_path):
    env = Env(tmp_path, "one")
    r = env.admin.post(url(), json={"sha256": base_of(env)["sha256"]}, headers=env.admin.h)  # already active
    assert r.status_code == 409 and codes(r) == "publish_refused"
    assert [(x["outcome"], x["reason"]) for x in env.audit.rows[-2:]] == [("attempt", "ok"), ("refused", "publish_refused")]


def _terminals(env, action):
    return [(x["outcome"], x["reason"]) for x in env.audit.rows if x["action"] == action]


def test_a_failure_serialising_the_draft_closes_the_attempt_with_exactly_one_row(tmp_path, monkeypatch):
    from synapse.console import flows_api

    class Shim:
        @staticmethod
        def dumps(*a, **k):
            if k.get("indent") == 2:  # the document serialisation
                raise RuntimeError("/secret/path detail")
            return json.dumps(*a, **k)
    env = Env(tmp_path)
    monkeypatch.setattr(flows_api, "json", Shim)
    r = draft(env.admin, example_graph(), None)
    assert r.status_code == 500 and "secret" not in r.text
    assert _terminals(env, "flows.draft") == [("attempt", "ok"), ("error", "upstream_down")]
    assert "secret" not in json.dumps(env.audit.rows)


def test_a_registry_fault_after_the_publish_commits_is_still_a_200_with_one_success_row(tmp_path, monkeypatch):
    from synapse.console import flows_api
    env = Env(tmp_path, "candidate")
    real_publish, real_registry, state = store.publish, flows_api._registry, {"done": False}

    def publish_then_mark(*a, **k):
        out = real_publish(*a, **k)
        state["done"] = True
        return out

    def registry(cfg):
        if state["done"]:
            raise store.FlowRegistryError("/secret/path detail")
        return real_registry(cfg)
    monkeypatch.setattr(store, "publish", publish_then_mark)
    monkeypatch.setattr(flows_api, "_registry", registry)
    r = env.admin.post(url(), json={"sha256": base_of(env)["sha256"]}, headers=env.admin.h)
    assert r.status_code == 200 and r.json()["state"] == "active" and "secret" not in r.text
    assert _terminals(env, "flows.publish") == [("attempt", "ok"), ("success", "ok")]
    assert [k for k, _ in env.events] == ["flow.published"]
    state["done"] = False  # the fault is over: the version really is active
    assert env.admin.get(f"/api/flows/{NAME}/versions/v001").json()["state"] == "active"


def test_a_malformed_stored_gate_after_the_publish_is_a_200_with_no_checks(tmp_path, monkeypatch):
    from types import SimpleNamespace as NS
    from synapse.console import flows_api
    env = Env(tmp_path, "candidate")
    real_publish, real_registry, state = store.publish, flows_api._registry, {"done": False}

    def publish_then_mark(*a, **k):
        out = real_publish(*a, **k)
        state["done"] = True
        return out

    def registry(cfg):
        if state["done"]:
            return NS(flows={NAME: NS(versions={"v001": NS(gate={"agents": [{"agent": "a"}], "walk": {}})})})
        return real_registry(cfg)
    monkeypatch.setattr(store, "publish", publish_then_mark)
    monkeypatch.setattr(flows_api, "_registry", registry)
    r = env.admin.post(url(), json={"sha256": base_of(env)["sha256"]}, headers=env.admin.h)
    assert r.status_code == 200 and r.json()["gate"] == {"ok": True, "checks": []}
    assert _terminals(env, "flows.publish") == [("attempt", "ok"), ("success", "ok")]
    assert [k for k, _ in env.events] == ["flow.published"]


def test_a_draft_hash_failure_closes_the_attempt_and_writes_no_success_row(tmp_path, monkeypatch):
    from synapse.console import flows_api

    class Loader:
        def __getattr__(self, n):
            return getattr(loader, n)

        @staticmethod
        def sha256(doc):
            raise RuntimeError("/secret/path detail")
    env = Env(tmp_path)
    monkeypatch.setattr(flows_api, "loader", Loader())
    r = draft(env.admin, example_graph(), None)
    assert r.status_code == 500 and "secret" not in r.text
    assert _terminals(env, "flows.draft") == [("attempt", "ok"), ("error", "upstream_down")]
    assert store._read_registry(env.root, missing_ok=True).flows == {}  # nothing was stored
    assert "secret" not in json.dumps(env.audit.rows)
