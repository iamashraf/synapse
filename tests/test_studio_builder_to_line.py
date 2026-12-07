"""A flow the builder chat (typed or spoken: the same tools) makes reaches a caller: the model's draft.propose, the admin's
accept, then the studio's one publish gate (publish, gate, test, second approval, live), a studio binding that puts it on a
number, the signed bundle, and call-state's verified copy serving that exact version on that number. The document is the
typed schema-2 graph the graph engine compiles; call-state runs it on the graph engine with feat/tr-graphwire and Postgres.
No model call: the test plays the model's tool calls."""
import json
import os

import pytest

pytest.importorskip("langgraph")

from synapse.callstate import graphhost
from synapse.flow.model import graph_only
from synapse.studio.assistant import tools
from synapse.studio.assistant.staging import Staging
from synapse.studio.assistant.store import AssistantStore
from synapse.studio.assistant.tools import call_tool
from synapse.studio.service import make_draft_checks
from synapse.workers import flow_graph
from test_flowdoc_v2 import data
from test_studio_assistant_staging import ALICE
from test_studio_wiring import Wired, binding, pinned, start
from synapse.studio.api import staff
from synapse.flow import loader
from registry_fixture import _tightened_risk_table  # noqa: F401 (autouse fixture)

NAME, LINE, NUMBER = "built_line", "built_by_chat", "+15550000777"


@pytest.fixture
def w(tmp_path, monkeypatch):
    monkeypatch.setattr(staff, "TEST_ENABLED", True)
    monkeypatch.setenv("FLOW_EXEC", "graph")  # the studio gate refuses a graph-only flow while the graph engine is off
    wired = Wired(tmp_path)
    yield wired
    wired.env.store.close()


def by_chat(w, kind: str, name: str, body: dict) -> dict:
    """The model proposes a new block; the admin accepts every change. Returns the saved draft body."""
    assistant = AssistantStore(w.env.store)
    stager = Staging(w.env.s, assistant, w.env.chain, roles={"alice": "admin"}.get, checks=make_draft_checks(w.env.store))
    ctx = tools.ToolContext(assistant.create_session("alice", "admin"), ALICE, w.env.s, assistant, w.env.chain, stager=stager)
    out = call_tool(ctx, "draft.propose", {"kind": kind, "name": name, "base_rev": None, "body": body})
    assert out.ok and out.data["status"] == "staged", out.data
    d = stager.accept(ALICE, out.data["id"], [c["id"] for c in out.data["diff"]["changes"]], if_match_rev=0)
    assert d.body == body
    return d.body


def built_by_chat(w) -> dict:
    body = data()
    body["flow"] = NAME
    return by_chat(w, "flow", NAME, body)


def released(w, kind, name) -> str:
    """The studio's publish gate on the saved draft: publish, gate, test, second approval, live."""
    v = w.env.publish(kind, name).json()["version"]
    for r in (w.env.gate(v, kind, name), w.env.promote(v, "test", kind, name)):
        assert r.status_code == 200, r.text
    w.env.second_approval(v, kind, name)
    r = w.env.promote(v, "live", kind, name)
    assert r.status_code == 200, r.text
    return v


def chat_line(w) -> tuple[dict, str]:
    """Flow and line both made by chat and released through the gate. Returns the flow body and its version."""
    body = built_by_chat(w)
    v = released(w, "flow", NAME)
    by_chat(w, "binding", LINE, binding(flow=NAME, version=v, exposure="public", line=LINE, number=NUMBER))
    released(w, "binding", LINE)
    return body, v


def test_a_flow_built_by_chat_is_published_bound_and_loaded_by_call_state(w):
    body, v = chat_line(w)
    snap = w.snapshot()  # call-state's verified copy of the signed bundle
    assert snap.line_for_number(NUMBER) == LINE
    r = snap.resolve(LINE, False)
    assert (r.line, r.flow, r.version, r.source, r.binding_version) == (LINE, NAME, v, "studio", "v001")
    assert r.doc == loader.load_text(json.dumps(body), fmt="json")  # the version the chat built, whole
    assert graph_only(r.doc) and graphhost.engine_for(r.doc, "graph") == "graph"
    built = flow_graph.compile_check(r.doc)
    assert built.errors == [] and built.picture
    kind, (version, sha, doc, pin) = snap.call_target(NAME)  # a call step's target resolves to the same studio version
    assert (kind, version, sha, doc) == ("studio", v, r.sha256, r.doc) and pin["version_sha"] == r.version_sha
    assert snap.call_target("no_such_flow") is None  # not a studio flow: call-state then asks flows/


def test_call_state_starts_the_chat_flow_on_the_graph_engine(w):
    """Runs where call-state has the graph engine (feat/tr-graphwire) and Postgres; skipped elsewhere."""
    pytest.importorskip("synapse.callstate.graphexec")
    if os.environ.get("STORE_BACKEND") != "postgres":
        pytest.skip("the graph engine runs on Postgres only")
    _, v = chat_line(w)
    c = w.callstate()  # FLOW_EXEC=graph is still set: call-state pins the graph engine
    r = start(c, to_number=NUMBER)
    assert r.status_code == 200, r.text
    f = pinned(w, r)
    assert (f["line"], f["name"], f["version"], f["exec"]) == (LINE, NAME, v, "graph")


def test_the_gate_refuses_the_chat_flow_while_the_graph_engine_is_off(w, monkeypatch):
    built_by_chat(w)
    monkeypatch.delenv("FLOW_EXEC")
    r = w.env.publish("flow", NAME)
    assert r.status_code == 400 and "graph_engine_off" in r.text, r.text

