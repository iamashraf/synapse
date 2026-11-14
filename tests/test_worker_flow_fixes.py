"""Fix round F: the review's surviving mutations (M4, M6, M15, M16), the langgraph start-up refusal and the two 403 reasons."""
import asyncio
import logging
from types import SimpleNamespace

import pytest
from fake_llm import FakeLLM
from session_harness import Boom, harness
from test_worker_flow import GRAPH, LOST, VIEW, Scripted, chunk, position, tool_set  # noqa: F401
from test_worker_flow_engine import CALL, clock, d, engine  # noqa: F401 (clock is a fixture)

from livekit.agents.llm import ChoiceDelta, FunctionToolCall
from synapse.workers import agent as worker_agent
from synapse.workers.base import NO_SUCH_AGENT
from synapse.workers.flow_engine import FlowRefused, PositionView, StepGuardLLM
from synapse.workers.front_door import FrontDoor


# --- SF3

def test_main_refuses_the_langgraph_engine_until_it_is_built(monkeypatch):
    monkeypatch.setenv("FLOW_ENGINE", "langgraph")
    monkeypatch.setattr(worker_agent, "load_prompts", lambda: pytest.fail("start-up went on"))
    with pytest.raises(SystemExit) as e:
        worker_agent.main()
    assert "langgraph" in str(e.value) and "not built" in str(e.value)


# --- M4: the step's own edge decides, not only the registry

def test_transfer_to_a_known_team_the_step_has_no_edge_to_is_refused_without_a_service_call(tmp_path):
    h = harness(tmp_path, start=lambda **k: FrontDoor(step=LOST, **k), client=Boom())  # LOST has no handoff_lost_card edge
    ctx = SimpleNamespace(userdata=h.deps, session=h.session, speech_handle=None)
    assert h.runner.run(h.session.current_agent.transfer(ctx, "lost_card")) == NO_SUCH_AGENT  # Boom fails on any service call


# --- M15: the step body is the graph's, never the view's own `body`

def test_a_body_field_in_the_view_is_never_read():
    lying = {**VIEW, "body": {"tools": ["list_cards"], "agent": "lost_card", "entry_line": "X", "on": {"timeout": "bye"}}}
    v = PositionView.from_view(lying, GRAPH)
    assert (v.agent, v.tools, v.entry_line) == ("front_door", ("check_verification",), "GREETING")
    gone = PositionView.from_view({**lying, "step": "nowhere"}, GRAPH)  # the graph lacks the step: no body, no tools
    assert (gone.agent, gone.tools, gone.on, gone.tool_names) == (None, (), (), frozenset())
    assert PositionView.from_view(lying).tools == ()


# --- M6: a refused or malformed /flow/graph fails the start (the worker then takes the legacy path)

class GraphClient:
    call_id = CALL

    def __init__(self, graph):
        self.graph = graph

    async def get_flow_graph(self):
        return self.graph

    async def get_flow(self):
        return d()


@pytest.mark.parametrize("graph", [
    {"refused": "bad token", "status": 403},
    {"refused": "no flow", "status": 409},
    {"position": d(), "graph": None},
    {"position": d()},
    {"position": d(), "graph": {"nodes": "x", "edges": []}},
    {"position": d(), "graph": {"nodes": [{"id": "front", "type": "agent"}], "edges": [{"from": "front"}]}},
])
def test_start_with_a_refused_or_malformed_graph_raises_flow_refused(graph):
    from synapse.workers.flow_direct import DirectEngine
    e = DirectEngine(GraphClient(graph), SimpleNamespace(on=lambda *a: None))
    with pytest.raises(FlowRefused):
        asyncio.run(e.start())


# --- M16: the refused-tool log line holds a bounded name only

def refused_log(name, args, caplog):
    call_ = FunctionToolCall(name=name, arguments=args, call_id="c")

    async def go():
        stream = StepGuardLLM(FakeLLM(), lambda: position()).chat(chat_ctx=None, tools=[])
        stream._checked(chunk(delta=ChoiceDelta(role="assistant", tool_calls=[call_])))
    with caplog.at_level(logging.WARNING):
        asyncio.run(go())
    return " ".join(r.getMessage() for r in caplog.records)


def test_refused_tool_log_has_no_arguments(caplog):
    msg = refused_log("freeze_everything", '{"pin": "4821"}', caplog)
    assert "freeze_everything" in msg and "4821" not in msg and "pin" not in msg


@pytest.mark.parametrize("name", ["4821 my pin is", "x" * 41, "Tool-Name", "a b", "é"])
def test_refused_tool_log_bounds_the_model_chosen_name(caplog, name):
    msg = refused_log(name, "{}", caplog)
    assert name not in msg.replace("unknown", "")
    assert "unknown" in msg


# --- the two 403 reasons

def test_403_not_a_worker_event_is_a_refused_event_not_a_stale_worker(clock, caplog):
    async def go():
        e, c = engine(events=[{"refused": "not a worker event", "status": 403}, d("bye", seq=1)])
        await e.start()
        with caplog.at_level(logging.INFO):
            await e.deliver("ok")
            assert (e.view.step, e.view.seq) == ("front", 0) and e.session.said == [] and e.session.shut == []
            assert not e._stopped and e._timer is not None
            await e.deliver("timeout")  # the engine still works
        assert e.view.step == "bye"
        msgs = [r.getMessage() for r in caplog.records if "not a worker event" in r.getMessage()]
        assert len(msgs) == 1 and CALL in msgs[0]
        await e.aclose()
    asyncio.run(go())


def test_403_bad_token_is_a_stale_worker_and_stops_silently(clock):
    async def go():
        e, c = engine(events=[{"refused": "bad token", "status": 403}])
        await e.start()
        await e.deliver("timeout")
        await e.deliver("timeout")
        assert e._stopped and e.session.said == [] and len([x for x in c.calls if x[0] == "event"]) == 1
        await e.aclose()
    asyncio.run(go())
