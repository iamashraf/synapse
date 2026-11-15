"""Two layers. (1) The graph's own gate: the parametrised unit test below, and tests/test_flow_graph_own_gate.py. (2) The
server-side defence, which holds on any engine: the two harness tests (`test_server_side_...`) pass on the direct engine
too and prove the agent tool set and call-state's confirm stop a freeze, not the graph's filter."""
import asyncio

import pytest
from fake_llm import call
from session_harness import lost_card_harness
from test_confirm import bank_actions, in_task
from test_flow_graph_llm import graph_llm
from test_worker_flow import Scripted, chunk, collect, flows_for, tool_set

from livekit.agents.llm import ChoiceDelta, FunctionToolCall
from synapse.workers.base import STEP_REFUSED_TOOL


@pytest.mark.parametrize("step", ["freeze", "freeze_confirm"])
@pytest.mark.parametrize("tool", ["request_freeze", "freeze_card", "confirm_freeze"])
def test_model_tool_call_on_an_action_or_confirm_step_is_refused_and_no_tool_is_offered(step, tool):
    tc = FunctionToolCall(name=tool, arguments='{"card": "card-1"}', call_id="c1")
    inner = Scripted([chunk(delta=ChoiceDelta(tool_calls=[tc]))])
    out = asyncio.run(collect(graph_llm(inner, step), tool_set()))
    assert inner.offered == [[]]  # (mutant offers_tools_on_confirm)
    assert [c.delta.tool_calls[0].name for c in out] == [STEP_REFUSED_TOOL]  # (mutant forwards_unlisted_tool)


def harness(tmp_path, monkeypatch, responses):
    monkeypatch.setenv("FLOW_ENGINE", "langgraph")
    return lost_card_harness(tmp_path, engine=True, flows_root=flows_for(tmp_path, "v002"), responses=responses)


def test_server_side_model_cannot_freeze_without_the_confirm_step(tmp_path, monkeypatch):
    h = harness(tmp_path, monkeypatch, [call("freeze my debit card", "freeze_card", card="card-1")])
    h.run("freeze my debit card")
    assert h.card() != "frozen" and "freeze_card" not in bank_actions(h) and not in_task(h)


def test_server_side_model_proposal_only_opens_the_confirm_and_a_no_freezes_nothing(tmp_path, monkeypatch):
    h = harness(tmp_path, monkeypatch, [call("freeze my debit card", "request_freeze", card="card-1")])
    h.run("freeze my debit card")
    assert in_task(h) and h.card() != "frozen"  # asked, not done
    h.run("no")
    assert h.card() != "frozen" and "freeze_card" not in bank_actions(h)
