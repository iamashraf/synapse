"""The LangGraph graph's OWN gate: at an action or confirm step its model path offers no tool and refuses one the model
still calls. The fake model here sits behind GraphLLM only: no server, no call-state, no agent tool set. Removing the
graph's filter fails these (the harness tests in test_flow_graph_confirm_gate.py would not: the server refuses there)."""
import asyncio

import pytest

pytest.importorskip("langgraph")

from test_flow_graph_llm import graph_llm
from test_worker_flow import Scripted, chunk, collect

from livekit.agents import llm
from livekit.agents.llm import ChoiceDelta, FunctionToolCall
from synapse.workers.base import STEP_REFUSED_TOOL

FREEZE_TOOLS = ("request_freeze", "freeze_card", "confirm_freeze", "list_cards", "transfer")


def offered_tools():
    def make(name):
        async def f() -> str:
            return "done"
        f.__name__ = name
        return llm.function_tool(f, name=name, description="d")
    return [make(n) for n in FREEZE_TOOLS]


@pytest.mark.parametrize("step", ["freeze", "freeze_confirm"])
@pytest.mark.parametrize("tool", ["freeze_card", "request_freeze", "confirm_freeze"])
def test_the_graph_offers_the_model_no_tool_and_refuses_the_call_at_an_action_or_confirm_step(step, tool):
    tc = FunctionToolCall(name=tool, arguments='{"card": "card-1"}', call_id="c1")
    inner = Scripted([chunk(delta=ChoiceDelta(tool_calls=[tc]))])
    out = asyncio.run(collect(graph_llm(inner, step), offered_tools()))
    assert inner.offered == [[]]  # the graph's filter bound nothing, though the session offered all five
    assert [c.delta.tool_calls[0].name for c in out] == [STEP_REFUSED_TOOL]  # and a call that came anyway never reaches the session
    assert tool not in str(out[0].delta.tool_calls[0].arguments)
