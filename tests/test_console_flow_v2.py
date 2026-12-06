"""Console flow routes with a schema-2 document: validate and draft return compile errors and the graph picture, and
publish refuses a graph-only document while the graph engine is off (FLOW_EXEC is not `graph`)."""
import pytest

pytest.importorskip("langgraph")

from console_fixtures import Env, draft, example_graph
from flow_fixtures import EXAMPLE
from synapse.console import flows_api
from synapse.flow import loader, store
from synapse.flow.graphview import graph_view
from synapse.flow.validate import Issue
from test_flowdoc_v2 import doc, with_call

NAME = "card_kind_line"


def v2_graph(change=None):
    return graph_view(doc(change))


def validate(env, graph):
    return env.admin.post("/api/flows/validate", json={"graph": graph}, headers=env.admin.h).json()


def test_validate_v2_returns_ok_and_the_picture(tmp_path):
    env = Env(tmp_path)
    d = validate(env, v2_graph())
    assert d["ok"] is True and d["issues"] == [], d["issues"]
    assert d["picture"].startswith("graph TD") and "timeout if asked_twice" in d["picture"]
    assert env.tree() == {}


def test_validate_v1_keeps_its_answer_and_adds_the_picture(tmp_path):
    env = Env(tmp_path)
    d = validate(env, example_graph())
    assert d["ok"] is True and d["issues"] == [] and d["picture"].startswith("graph TD")
    assert set(d) == {"ok", "issues", "coverage", "picture"}


def test_validate_reports_typed_errors_with_their_path(tmp_path):
    env = Env(tmp_path)
    d = validate(env, v2_graph(lambda x: x["steps"]["front"]["set"]["handoff_lost_card"].update(nope=1)))
    assert d["ok"] is False
    found = [i for i in d["issues"] if i["code"] == "state_key_undeclared"]
    assert found and found[0]["path"] == "steps.front.set.handoff_lost_card.nope" and found[0]["step"] == "front"


def test_validate_checks_call_targets_against_active_flows(tmp_path):
    env = Env(tmp_path, "one")
    d = validate(env, v2_graph(with_call(target="ghost_line", carry=())))
    assert [i["code"] for i in d["issues"]] == ["call_unknown_flow"]
    d = validate(env, v2_graph(with_call(target="lost_card_line", carry=())))
    assert d["ok"] is True, d["issues"]


def test_a_compile_failure_is_an_issue(tmp_path, monkeypatch):
    from synapse.workers import flow_graph
    env = Env(tmp_path)
    monkeypatch.setattr(flow_graph, "compile_check", lambda d: flow_graph.CompileResult(
        [Issue("compile_failed", None, "the graph could not be built: boom")], ""))
    d = validate(env, v2_graph())
    assert d["ok"] is False and [i["code"] for i in d["issues"]] == ["compile_failed"] and d["picture"] == ""


def test_draft_v2_stores_it_and_returns_the_picture(tmp_path):
    env = Env(tmp_path)
    r = draft(env.admin, v2_graph(), None, name=NAME)
    assert r.status_code == 201, r.json()
    assert r.json()["sha256"] == loader.sha256(doc()) and "timeout if asked_twice" in r.json()["picture"]
    assert store.read(NAME, "v001", env.root) == doc()


def publish(env, version="v001"):
    sha = env.admin.get(f"/api/flows/{NAME}/versions/{version}").json()["sha256"]
    return env.admin.post(f"/api/flows/{NAME}/versions/{version}/publish", json={"sha256": sha}, headers=env.admin.h)


def test_publish_refuses_a_graph_only_flow_while_the_graph_engine_is_off(tmp_path, monkeypatch):
    monkeypatch.delenv("FLOW_EXEC", raising=False)
    env = Env(tmp_path)
    assert draft(env.admin, v2_graph(), None, name=NAME).status_code == 201
    r = publish(env)
    assert r.status_code == 409 and r.json()["error"]["details"] == {"reasons": ["graph_engine_off"]}
    assert "graph engine" in r.json()["error"]["message"] and "FLOW_EXEC" in r.json()["error"]["message"]
    assert env.admin.get(f"/api/flows/{NAME}/versions/v001").json()["state"] == "candidate" and env.events == []


def test_publish_takes_a_graph_only_flow_when_the_graph_engine_is_on(tmp_path, monkeypatch):
    env = Env(tmp_path)
    assert draft(env.admin, v2_graph(), None, name=NAME).status_code == 201
    monkeypatch.setenv("FLOW_EXEC", "graph")
    r = publish(env)
    assert r.status_code == 200, r.json()


def test_v1_publish_is_unchanged_with_the_graph_engine_off(tmp_path, monkeypatch):
    monkeypatch.delenv("FLOW_EXEC", raising=False)
    env = Env(tmp_path, "candidate")
    sha = env.admin.get("/api/flows/lost_card_line/versions/v001").json()["sha256"]
    r = env.admin.post("/api/flows/lost_card_line/versions/v001/publish", json={"sha256": sha}, headers=env.admin.h)
    assert r.status_code == 200 and set(r.json()) == {"state", "gate"}


def test_gate_refuses_a_call_to_a_flow_that_is_no_longer_active(tmp_path, monkeypatch):
    monkeypatch.setenv("FLOW_EXEC", "graph")
    env = Env(tmp_path, "one")
    assert draft(env.admin, v2_graph(with_call(target="lost_card_line", carry=())), None, name=NAME).status_code == 201
    reg = store._read_registry(env.root)
    reg.flows["lost_card_line"].versions["v001"].state = "retired"
    (env.root / "registry.json").write_bytes(store._dump(reg))
    r = publish(env)
    assert r.status_code == 409 and "validation_failed" in r.json()["error"]["details"]["reasons"]


def test_publish_blames_a_damaged_call_target_not_the_version_published(tmp_path, monkeypatch):
    monkeypatch.setenv("FLOW_EXEC", "graph")
    env = Env(tmp_path, "one")
    assert draft(env.admin, v2_graph(with_call(target="lost_card_line", carry=())), None, name=NAME).status_code == 201
    (env.root / "lost_card_line" / "v001.yaml").write_text("schema: 1\n")
    r = publish(env)
    assert r.status_code == 409 and r.json()["error"]["details"] == {"reasons": ["call_target_damaged"]}
    with pytest.raises(store.PublishRefused) as e:
        store.publish(NAME, "v001", actor="ops", channel="cli", approval=None, reason="r", root=env.root,
                      prompts_root=env.cfg.prompts_root)
    assert e.value.reasons == ("call_target_damaged",) and "lost_card_line/v001" in str(e.value)


def test_check_graph_keeps_its_three_part_answer_for_studio():
    from synapse.flow.catalogue import DEFAULT
    out = flows_api.check_graph(v2_graph(), DEFAULT)
    assert len(out) == 3 and out[0] == doc() and out[1] == []



def _studio_issues(d):
    from synapse.studio import activeset as A
    from synapse.studio.service import _flow
    return [i.code for i in _flow(d.model_dump(mode="json"), A.builtin_activeset())]


def test_studio_refuses_a_graph_only_flow_while_the_graph_engine_is_off(monkeypatch):
    monkeypatch.delenv("FLOW_EXEC", raising=False)
    assert _studio_issues(doc()) == ["graph_engine_off"]
    monkeypatch.setenv("FLOW_EXEC", "graph")
    assert _studio_issues(doc()) == []


def test_studio_v1_flow_check_is_unchanged(monkeypatch):
    monkeypatch.delenv("FLOW_EXEC", raising=False)
    assert _studio_issues(loader.load_text(EXAMPLE, fmt="yaml")) == []


def test_a_damaged_call_target_is_a_503_not_a_500(tmp_path):
    env = Env(tmp_path, "one")
    (env.root / "lost_card_line" / "v001.yaml").write_text("schema: 1\n")
    r = env.admin.post("/api/flows/validate", json={"graph": v2_graph(with_call(target="lost_card_line", carry=()))},
                       headers=env.admin.h)
    assert r.status_code == 503 and r.json()["error"]["code"] == "dependency_down"
