"""The builder chat (typed or spoken) on a schema-2 flow: it stages, checks and keeps typed state, set, when and call steps
with the same draft check as the canvas (loader, validator, LangGraph compile check). Only submit refuses a graph-only flow
while the graph engine is off. No model call: the tests play the model's tool calls."""
import copy
import json

import pytest

pytest.importorskip("langgraph")

from synapse.studio import service
from synapse.studio.assistant import tools
from synapse.studio.assistant.staging import Staging
from synapse.studio.assistant.tools import call_tool
from synapse.studio.ops import Studio
from seeded import activeset as seeded_activeset  # the built-in tools and the seed agents
from synapse.studio.audit import StudioAudit
from synapse.studio.assistant.store import AssistantStore
from synapse.studio.store import Store
from test_flowdoc_v2 import data, with_call
from test_studio_assistant_staging import ALICE, NOW, Chain, Clock
from registry_fixture import _tightened_risk_table  # noqa: F401 (autouse fixture)

NAME = "card_kind_line"


class Env:
    def __init__(self, tmp_path):
        self.clock = Clock()
        self.store, self.chain = Store(tmp_path / "s.db", clock=self.clock), Chain()
        self.assistant = AssistantStore(self.store, clock=self.clock)
        self.studio = Studio(self.store, StudioAudit(self.chain), service.make_validators(self.store), lambda: frozenset(),
                             seeded_activeset, owner_os_user="user", clock=lambda: NOW)
        self.staging = Staging(self.studio, self.assistant, self.chain, roles={"alice": "admin"}.get,
                               checks=service.make_draft_checks(self.store))

    def ctx(self):
        s = self.assistant.create_session("alice", "admin")
        return tools.ToolContext(s, ALICE, self.studio, self.assistant, self.chain, stager=self.staging)


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.delenv("FLOW_EXEC", raising=False)  # the graph engine is off, as compose runs the studio today
    e = Env(tmp_path)
    yield e
    e.store.close()


def v2_body():
    d = data()
    with_call(carry=())(d)  # dispute_line is active in flows/ and declares no card_kind
    d["flow"] = NAME
    return d


def test_chat_stages_a_schema2_flow_while_the_engine_is_off(env):
    p = env.staging.propose(env.ctx(), "flow", NAME, None, v2_body())
    assert p.status == "staged" and p.issues == (), p.issues


def test_submit_still_refuses_a_graph_only_flow_while_the_engine_is_off():
    assert [i.code for i in service._flow(v2_body(), seeded_activeset())] == ["graph_engine_off"]


def test_a_proposal_is_compile_checked_as_the_canvas_is(env, monkeypatch):
    from synapse.flow.validate import Issue
    from synapse.workers import flow_graph
    monkeypatch.setattr(flow_graph, "compile_check",
                        lambda d: flow_graph.CompileResult([Issue("compile_failed", None, "no")], ""))
    p = env.staging.propose(env.ctx(), "flow", NAME, None, v2_body())
    assert p.status == "invalid" and [i.code for i in p.issues] == ["compile_failed"]


def test_an_edit_by_chat_keeps_state_set_when_and_the_call_step(env):
    """The model reads the flow, changes one field, and proposes what it read: nothing typed is dropped."""
    saved = env.store.create_draft("flow", NAME, v2_body(), actor="alice")
    ctx = env.ctx()
    read = call_tool(ctx, "flows.read", {"name": NAME})
    assert read.ok and read.data["issues"] == [] and read.data["draft_rev"] == saved.rev
    body = copy.deepcopy(read.data["body"])
    assert body == saved.body
    body["steps"]["lost_card"]["max_turns"] = 50
    out = call_tool(ctx, "draft.propose", {"kind": "flow", "name": NAME, "base_rev": read.data["draft_rev"], "body": body})
    assert out.ok and out.data["status"] == "staged", out.data
    changes = out.data["diff"]["changes"]
    assert [c["path"] for c in changes] == [["steps", "lost_card", "max_turns"]]
    d = env.staging.accept(ALICE, out.data["id"], [c["id"] for c in changes], if_match_rev=saved.rev)
    want = copy.deepcopy(saved.body)
    want["steps"]["lost_card"]["max_turns"] = 50
    assert d.body == want and d.body["state"] and d.body["steps"]["handover"]["type"] == "call"


def test_flows_read_names_each_issue_with_its_path(env):
    bad = v2_body()
    bad["steps"]["front"]["set"]["handoff_lost_card"]["nope"] = 1
    env.store.create_draft("flow", NAME, bad, actor="alice")
    issues = call_tool(env.ctx(), "flows.read", {"name": NAME}).data["issues"]
    found = [i for i in issues if i["code"] == "state_key_undeclared"]
    assert found and found[0]["path"] == "steps.front.set.handoff_lost_card.nope" and found[0]["message"]


def test_the_catalogue_shows_a_schema2_example_that_passes_the_draft_check(env):
    flow = call_tool(env.ctx(), "catalogue.read", {}).data["flow"]
    ex = flow["example_v2"]
    assert ex["schema"] == 2 and ex["state"] and any(s.get("set") or s.get("when") for s in ex["steps"].values())
    assert service.make_draft_checks(env.store)["flow"](json.loads(json.dumps(ex)), seeded_activeset()) == []
    p = env.staging.propose(env.ctx(), "flow", ex["flow"], None, ex)
    assert p.status == "staged" and p.diff["walk"]["issues"] == [] and p.diff["walk"]["edges"] == p.diff["walk"]["edges_covered"]


def test_flows_read_refuses_a_body_it_cannot_show_whole(env):
    """The tool result is cut at 12 KiB; a cut body proposed back would drop its tail, so the read is refused instead."""
    steps = {f"s{i}": {"type": "agent", "agent": "general_help", "tools": [], "max_turns": 200, "timeout_s": 1800,
                       "goal": "help the caller with the one card question they ask about today " * 2,
                       "on": {"timeout": "bye", "max_turns": f"s{i + 1}", "handoff_human": "person"}} for i in range(37)}
    steps |= {"s37": {"type": "escalate", "queue": "general"}, "person": {"type": "escalate", "queue": "general"}, "bye": {"type": "end"}}
    env.store.create_draft("flow", "big_line", {"schema": 1, "flow": "big_line", "start": "s0", "steps": steps}, actor="alice")
    assert call_tool(env.ctx(), "flows.read", {"name": "big_line"}).code == "limit"


def codes(issues):
    return [i.code for i in issues]


def test_a_call_target_is_checked_against_the_studio_and_flows_registry(env):
    """Call steps resolve as call-state resolves a line: the studio's active flows, then flows/ (what publish uses)."""
    stage = lambda body: env.staging.propose(env.ctx(), "flow", NAME, None, body)  # noqa: E731
    ghost = data()
    with_call(target="ghost_line", carry=())(ghost)
    assert codes(stage(ghost).issues) == ["call_unknown_flow"]
    carried = data()
    with_call(target="dispute_line")(carried)  # flows/ dispute_line declares no card_kind
    assert codes(stage(carried).issues) == ["call_carry_wrong"]
    target = data()
    target["flow"] = "kind_target"
    v = env.store.add_version("flow", "kind_target", target, parent=None, locks=None, compiled_sha256=None, actor="carol", editors=("carol",))
    env.store.set_state("flow", "kind_target", v.version, "active", None)
    ok = data()
    with_call(target="kind_target")(ok)  # a studio flow declaring card_kind the same way
    assert stage(ok).status == "staged"


def test_submit_and_flows_read_use_the_same_resolver(env):
    ghost = data()
    with_call(target="ghost_line", carry=())(ghost)
    assert "call_unknown_flow" in codes(env.studio.validators["flow"](ghost, seeded_activeset()))
    env.store.create_draft("flow", NAME, ghost, actor="alice")
    assert [i["code"] for i in call_tool(env.ctx(), "flows.read", {"name": NAME}).data["issues"]] == ["call_unknown_flow"]


def test_a_studio_call_target_that_does_not_load_is_one_issue(env):
    from synapse.studio.blocks import flow as flow_block
    class Broken:
        def active_version(self, kind, name):
            return type("V", (), {"body": {"schema": 1, "bogus": True}})()
    d = data()
    with_call(target="kind_target", carry=())(d)
    assert codes(flow_block.check(d, seeded_activeset(), flow_block.targets(Broken()))[1]) == ["call_target_damaged"]
