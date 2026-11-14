"""Task 11 opus-review fixes (M1, S1 to S5, N1 to N3): each test was written before its fix."""
import asyncio

from test_flow_engine_langgraph import P, Real, at, clock, d, lg  # noqa: F401 (clock is a fixture)

from synapse.callstate import flowstate


# --- M1

def test_unconfirm_restart_resyncs_without_a_hold(clock, tmp_path):
    """A call-state restart takes the position back from the action step to its confirm step with no move."""
    async def go():
        w = Real(tmp_path)
        await w.to_action_step()
        flowstate.unconfirm(w.app.state.calls[w.id]["flow"], w.clk())
        await w.engine.observed(await w.engine.client.get_flow())
        assert w.engine.view.step == "freeze_confirm" and w.engine.holds == 0 and w.engine.session.said == []
        assert await at(w.engine) == ("freeze_confirm__wait",)
        await w.engine.aclose()
    asyncio.run(go())


# --- S1: a model for the action and confirm steps, with no tools

import pytest  # noqa: E402
from fake_llm import call, say  # noqa: E402
from session_harness import lost_card_harness  # noqa: E402
from test_flow_graph_llm import graph_llm  # noqa: E402
from test_worker_flow import Scripted, chunk, collect, flow_now, flows_for, settle_posts, tool_set  # noqa: E402

from livekit.agents.llm import ChoiceDelta  # noqa: E402
from synapse.workers import lines  # noqa: E402


@pytest.mark.parametrize("step", ["freeze", "freeze_confirm"])
def test_graph_llm_answers_on_action_and_confirm_steps_with_no_tools(step):
    inner = Scripted([chunk(delta=ChoiceDelta(role="assistant", content="hi"))])
    out = asyncio.run(collect(graph_llm(inner, step), tool_set()))
    assert [c.delta.content for c in out] == ["hi"] and inner.offered == [[]]


def test_graph_llm_still_refuses_say_collect_and_end_steps():
    from synapse.flow import loader
    from synapse.flow.graphview import graph_view
    from test_flow_graph_llm import NoGraph
    from test_worker_flow import VIEW
    from test_worker_flow_steps import fixture
    from synapse.workers.flow_engine import PositionView
    from synapse.workers.flow_langgraph import GraphLLM
    g = graph_view(fixture())
    for step in ("greet", "pick", "done"):  # say, collect, end
        node = next(n for n in g["nodes"] if n["id"] == step)
        view = PositionView.from_view({**VIEW, "step": step, "type": node["type"]}, g)
        inner = Scripted([chunk(delta=ChoiceDelta(role="assistant", content="never"))])
        with pytest.raises(Exception):
            asyncio.run(collect(GraphLLM(inner, lambda: view), tool_set()))
        assert inner.offered == []


def test_caller_turns_in_the_action_window_get_a_reply_not_model_trouble(tmp_path, monkeypatch):
    """v002: freeze_card raises after a yes. Call-state stays on the action step until its expiry; the caller talks."""
    monkeypatch.setenv("FLOW_ENGINE", "langgraph")
    h = lost_card_harness(tmp_path, engine=True, flows_root=flows_for(tmp_path, "v002"), responses=[
        call("freeze my debit card", "request_freeze", card="card-1"), say("hello", "Still here."), say("anyone", "Yes.")])
    async def boom(card, **kw):
        raise ConnectionError("lost")
    h.deps.client.freeze_card = boom
    h.deps.client.list_cards = boom  # the status read fails too: nothing tells call-state the outcome
    h.run("freeze my debit card")
    h.run("yes")
    settle_posts(h)
    assert flow_now(h)["step"] == "freeze" == h.engine.view.step  # stuck on the action step, as in the review
    h.run("hello")
    h.run("anyone")
    texts = " ".join(h.assistant_texts())
    assert "Still here." in texts and lines.MODEL_TROUBLE not in texts and lines.MODEL_CLOSING not in texts
    assert h.engine.holds == 0
