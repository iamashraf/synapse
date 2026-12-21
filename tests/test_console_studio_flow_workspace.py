"""The console routes under the combined builder and editor workspace: a studio flow draft as a graph, the studio's own
flow catalogue and check, and a flow's active version as a graph. They run against the real studio behind the console."""
import copy
import json
from dataclasses import replace

import httpx
import pytest
from flow_fixtures import doc_from, example_data

from console_fixtures import PW
from synapse.console import flows_api
from synapse.flow.graphview import body_of, graph_view
from synapse.prompts.registry import PROMPTS_ROOT
from synapse.studio import activeset as A
from synapse.studio.blocks.common import sha256_of
from synapse.studio.blocks.tool import ToolConfig, ToolDef
from test_console_studio_lifecycle import err, real_studio
from seeded import CATALOGUE, activeset as seeded_activeset

DOC = doc_from(example_data() | {"flow": "lost_card_line"})
def canon(g):
    """The studio stores a body with sorted keys, so its steps come back sorted: node and edge order is not meaning."""
    return g and {**g, "nodes": sorted(g["nodes"], key=lambda n: n["id"]), "edges": sorted(g["edges"], key=lambda e: (e["from"], e["event"]))}


GRAPH = graph_view(DOC)
D = "/api/studio/drafts/flow/lost_card_line"
CREATE = {"If-None-Match": "*"}


def with_card_peek():
    b = seeded_activeset()
    td = ToolDef(name="card_peek", impl="list_cards", title="Peek", config=ToolConfig(min_tier="voice_verified", max_calls=3))
    return replace(b, tools={**b.tools, "card_peek": (A.Locked("card_peek", "v001", sha256_of(td)), td)})


@pytest.fixture
def ws(tmp_path):
    env, store, _, _ = real_studio(tmp_path, with_card_peek)
    for name, role in (("sam", "supervisor"), ("sue", "superuser"), ("dee", "flow_designer")):
        env.app.state.ctx.users.add_user(name, PW, role)
    yield env, store, env.login("alice")
    store.close()


def put(env, c, graph=GRAPH, headers=CREATE, path=D):
    return env.send(c, "PUT", path, {"graph": graph}, headers=headers)


def test_a_graph_saved_by_hand_comes_back_as_the_same_graph_and_the_doc_body(ws):
    env, store, a = ws
    r = put(env, a)
    assert r.status_code == 201 and r.headers["etag"] == '"1"' and r.json()["rev"] == 1, r.text
    assert store.get_draft("flow", "lost_card_line").body == body_of(DOC)
    got = a.get(D).json()
    assert got["rev"] == 1 and canon(got["graph"]) == canon(GRAPH) and got["body"] == body_of(DOC)


def test_a_second_save_needs_the_current_rev(ws):
    env, _, a = ws
    put(env, a)
    assert put(env, a, headers={"If-Match": '"1"'}).json()["rev"] == 2
    e = err(put(env, a, headers={"If-Match": '"1"'}), 412, "stale")
    assert e["details"]["current_rev"] == 2


def test_no_precondition_is_428_and_create_on_an_existing_draft_is_412(ws):
    env, _, a = ws
    err(put(env, a, headers={}), 428, "precondition_required")
    put(env, a)
    err(put(env, a), 412, "stale")


def _with(fn):
    d = copy.deepcopy(body_of(DOC))
    fn(d)
    return d


def test_the_graph_keeps_numbers_in_a_description_and_in_step_ids_the_body_display_is_masked(ws):
    _, store, a = ws
    text = "Refund up to 2500 dollars, card 4111111111111111 " + "x" * 120

    start = DOC.start
    body = json.loads(json.dumps(body_of(DOC)).replace(f'"{start}"', '"s1234"'))
    body["description"] = text
    store.create_draft("flow", "lost_card_line", body, actor="alice")
    got = a.get(D).json()
    assert got["graph"] is not None and got["graph"]["description"] == text
    assert "s1234" in {n["id"] for n in got["graph"]["nodes"]}
    assert text not in str(got["body"])


def test_a_draft_whose_body_does_not_load_has_a_null_graph(ws):
    _, store, a = ws
    store.create_draft("flow", "broken", {"nope": 1}, actor="alice")
    assert a.get("/api/studio/drafts/flow/broken").json()["graph"] is None


@pytest.mark.parametrize("graph", [{}, {**GRAPH, "extra": 1}, {**GRAPH, "flow": "other_flow"},
                                   {**GRAPH, "edges": [{"from": "nope", "event": "x", "to": "bye"}]}, "x"])
def test_a_graph_the_loader_refuses_or_for_another_flow_is_422_and_saves_nothing(ws, graph):
    env, store, a = ws
    err(put(env, a, graph), 422, "invalid_request")
    assert store.get_draft("flow", "lost_card_line") is None


def test_a_bad_name_is_404_and_a_body_without_a_graph_is_422(ws):
    env, _, a = ws
    err(put(env, a, path="/api/studio/drafts/flow/Bad-Name"), 404, "not_found")
    err(env.send(a, "PUT", D, {"other": 1}, headers=CREATE), 422, "invalid_request")


@pytest.mark.parametrize("user, status", [("alice", 201), ("dee", 201), ("sam", 403), ("sue", 403)])
def test_saving_needs_studio_build(ws, user, status):
    env, _, _ = ws
    assert put(env, env.login(user)).status_code == status


def test_saving_needs_the_csrf_token(ws):
    _, _, a = ws
    assert a.put(D, json={"graph": GRAPH}, headers=CREATE).status_code == 403


def test_the_studio_catalogue_lists_an_active_studio_tool_the_static_one_lacks(ws):
    _, _, a = ws
    static = flows_api.catalogue(PROMPTS_ROOT, CATALOGUE)
    r = a.get("/api/studio/flow-catalogue")
    assert r.status_code == 200, r.text
    cat = r.json()
    assert set(cat) == {"step_types", "agents", "tools", "lines", "limits"}
    assert "card_peek" in {t["name"] for t in cat["tools"]} and "card_peek" not in {t["name"] for t in static["tools"]}
    assert cat["step_types"] == static["step_types"]


def test_the_check_runs_the_graph_against_the_studio_catalogue(ws):
    env, _, a = ws
    r = env.send(a, "POST", "/api/studio/flow-check", {"graph": GRAPH})
    assert r.status_code == 200 and set(r.json()) == {"ok", "issues", "coverage"}, r.text
    broken = copy.deepcopy(GRAPH)
    next(n for n in broken["nodes"] if n["id"] == "front")["tools"] = ["nothing_here"]
    codes = {i["code"] for i in env.send(a, "POST", "/api/studio/flow-check", {"graph": broken}).json()["issues"]}
    assert "unknown_tool" in codes
    bad = env.send(a, "POST", "/api/studio/flow-check", {"graph": {}})
    assert bad.status_code == 200 and bad.json()["ok"] is False and bad.json()["issues"]


def test_catalogue_and_check_follow_their_roles(ws):
    env, _, _ = ws
    sam, sue = env.login("sam"), env.login("sue")
    assert sam.get("/api/studio/flow-catalogue").status_code == 200
    assert sue.get("/api/studio/flow-catalogue").status_code == 200
    assert env.send(sue, "POST", "/api/studio/flow-check", {"graph": GRAPH}).status_code == 403  # reads, never builds
    assert env.send(sam, "POST", "/api/studio/flow-check", {"graph": GRAPH}).status_code == 403


def test_an_active_flow_version_comes_back_with_its_graph(ws):
    env, _, a = ws
    put(env, a)
    pub = env.send(a, "POST", "/api/studio/blocks/flow/lost_card_line/publish", headers={"If-Match": '"1"'})
    assert pub.status_code == 201, pub.text
    v = a.get("/api/studio/blocks/flow/lost_card_line/versions/v001").json()
    assert canon(v["graph"]) == canon(GRAPH) and v["body"] == body_of(DOC)
    assert "graph" not in a.get("/api/studio/blocks/flow/lost_card_line").json()


def test_a_live_version_graph_keeps_a_description_number(ws):
    env, _, a = ws
    text = "Replace up to 2500 cards"  # a count: a money amount stays readable in the body too
    g = {**GRAPH, "description": text}
    put(env, a, g)
    assert env.send(a, "POST", "/api/studio/blocks/flow/lost_card_line/publish", headers={"If-Match": '"1"'}).status_code == 201
    v = a.get("/api/studio/blocks/flow/lost_card_line/versions/v001").json()
    assert v["graph"]["description"] == text and text not in str(v["body"])


def test_a_check_is_quiet_reads_the_catalogue_once_and_has_its_own_rate_bucket(ws, monkeypatch):
    env, _, a = ws
    seen = []
    real = httpx.AsyncClient.request

    async def spy(self, method, url, **kw):
        seen.append(str(url))
        return await real(self, method, url, **kw)
    monkeypatch.setattr(httpx.AsyncClient, "request", spy)
    rows = len(env.audit.rows)
    for _ in range(45):
        assert env.send(a, "POST", "/api/studio/flow-check", {"graph": GRAPH}).status_code == 200
    assert len(env.audit.rows) == rows
    assert len([u for u in seen if u.endswith("/flow-catalogue")]) == 1
    assert put(env, a).status_code == 201
    env.clock.t += 60
    env.send(a, "POST", "/api/studio/flow-check", {"graph": GRAPH})
    assert len([u for u in seen if u.endswith("/flow-catalogue")]) == 2


def test_the_quiet_catalogue_is_cached_per_staff_member_not_shared(ws, monkeypatch):
    env, _, a = ws
    other = env.login("dee")
    seen = []
    real = httpx.AsyncClient.request

    async def spy(self, method, url, **kw):
        seen.append(str(url))
        return await real(self, method, url, **kw)
    monkeypatch.setattr(httpx.AsyncClient, "request", spy)
    for who in (a, other, a, other):
        env.send(who, "POST", "/api/studio/flow-check", {"graph": GRAPH})
    assert len([u for u in seen if u.endswith("/flow-catalogue")]) == 2


def test_a_hand_save_round_trips_a_description_with_markup_and_never_gains_an_untrusted_wrapper(ws):
    env, store, a = ws
    text = "Say <b>hello</b> & ask which card"
    store.create_draft("flow", "lost_card_line", {**body_of(DOC), "description": text}, actor="alice")
    got = a.get(D).json()
    assert got["graph"]["description"] == text and "<untrusted" not in json.dumps(got)
    assert env.send(a, "PUT", D, {"graph": got["graph"]}, headers={"If-Match": '"1"'}).status_code == 200
    assert store.get_draft("flow", "lost_card_line").body["description"] == text


def test_the_check_resolves_call_targets_in_the_studio_and_flows_registry(ws):
    pytest.importorskip("langgraph")
    from test_flowdoc_v2 import data, doc, with_call
    env, store, a = ws
    check = lambda change: {i["code"] for i in env.send(a, "POST", "/api/studio/flow-check", {"graph": graph_view(doc(change))}).json()["issues"]}  # noqa: E731
    assert check(with_call(target="ghost_line", carry=())) == {"call_unknown_flow"}
    target = data() | {"flow": "kind_target"}
    v = store.add_version("flow", "kind_target", target, parent=None, locks=None, compiled_sha256=None, actor="carol", editors=("carol",))
    store.set_state("flow", "kind_target", v.version, "active", None)
    env.clock.t += 120  # past the quiet check's catalogue cache
    assert check(with_call(target="kind_target")) == set()


def test_the_console_flows_check_reads_the_studio_catalogue_as_the_staff_member(tmp_path):
    """The flows/ routes check a graph against the studio's live agents, read from the studio as the signed-in staff member.
    A flow designer and a superuser (flows.draft and studio.read) both get the check."""
    import httpx

    from console_fixtures import example_graph
    from flow_registry_fixtures import roots
    from synapse.console.app import create_app
    from synapse.console.flows_api import FlowsConfig
    from test_studio_api_foundation import Peer
    env, store, studio_app, clock = real_studio(tmp_path, seeded_activeset)
    client = httpx.AsyncClient(base_url="http://studio:8804", transport=httpx.ASGITransport(app=Peer(studio_app)),
                               headers={"x-peer": "staff-gateway"})
    root, prompts = roots(tmp_path / "f")
    env.app = create_app(data_dir=tmp_path / "console3", clock=clock, audit=env.audit, studio=client,
                         flows=FlowsConfig(root=root, prompts_root=prompts))
    for name, role in (("sue", "superuser"), ("dee", "flow_designer")):
        env.app.state.ctx.users.add_user(name, PW, role)
    try:
        for who in ("dee", "sue"):
            r = env.send(env.login(who), "POST", "/api/flows/validate", {"graph": example_graph()})
            assert r.status_code == 200 and r.json()["ok"] is True, r.text
    finally:
        store.close()
