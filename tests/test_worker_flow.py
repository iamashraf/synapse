"""Task 8a-1: the engine interface, the client's flow methods, the `step` parameter and StepGuardLLM. No model, no
network: the real call-state app in process (tests/session_harness.py) and the scripted model (tests/fake_llm.py)."""
import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from fake_llm import FakeLLM, call, say
from session_harness import BASE, Boom, harness, lost_card_harness

from livekit.agents import llm
from livekit.agents.llm import ChatChunk, ChoiceDelta, CompletionUsage, FunctionToolCall
from synapse.callstate.app import create_app
from synapse.flow import loader
from synapse.flow.graphview import graph_view
from synapse.workers.base import NO_SUCH_AGENT, STEP_REFUSED, STEP_REFUSED_TOOL
from synapse.workers.common import CallStateClient
from synapse.workers.flow_engine import FlowRefused, PositionView, StepGuardLLM, make_engine
from synapse.workers.front_door import FrontDoor
from synapse.workers.lost_card import LostCard

DOC, _ = loader.load_file(Path(__file__).parent.parent / "flows" / "lost_card_line" / "v002.yaml")
V001, _ = loader.load_file(Path(__file__).parent.parent / "flows" / "lost_card_line" / "v001.yaml")
GRAPH, GRAPH1 = graph_view(DOC), graph_view(V001)
FRONT, LOST = DOC.steps["front"], DOC.steps["lost_card"]
VIEW = {"line": "main", "flow": "lost_card_line", "version": "v002", "sha256": "ab" * 32, "step": "front",
        "type": "agent", "deadline_in": 12.5, "turns": 3, "seq": 4, "effects_done": True, "path": []}


def tool_ids(h) -> set[str]:
    return {t.id for t in h.session.current_agent.tools}


# --- the view and the engine factory

def test_view_maps_callstate_dict_to_position_view():
    v = PositionView.from_view(VIEW, GRAPH)
    assert (v.flow, v.version, v.sha256, v.step, v.type) == ("lost_card_line", "v002", "ab" * 32, "front", "agent")
    assert (v.deadline_in, v.turns, v.effects_done, v.seq) == (12.5, 3, True, 4)
    assert (v.agent, v.tools, v.entry_line, v.handoffs) == ("front_door", ("check_verification",), "GREETING", ("lost_card",))
    assert dict(v.on) == FRONT.on and dict(v.lines) == FRONT.lines
    assert PositionView.from_view({**VIEW, "deadline_in": None}, GRAPH).deadline_in is None
    with pytest.raises(Exception):
        v.step = "other"  # frozen


def test_view_reads_the_body_of_both_committed_flows():
    for graph, doc in ((GRAPH, DOC), (GRAPH1, V001)):
        v = PositionView.from_view({**VIEW, "step": "lost_card"}, graph)
        assert v.tools == tuple(doc.steps["lost_card"].tools) and v.agent == "lost_card"


def test_body_comes_from_flow_graph_not_the_position_view():
    lying = {**VIEW, "tools": ["list_cards"], "agent": "lost_card", "entry_line": "X", "on": {"timeout": "bye"}}
    v = PositionView.from_view(lying, GRAPH)
    assert (v.agent, v.tools, v.entry_line) == ("front_door", ("check_verification",), "GREETING")
    assert "timeout" in dict(v.on) and v.handoffs == ("lost_card",)
    assert PositionView.from_view(lying).tools == ()  # no graph: the view's own keys are not read


def test_view_of_an_unknown_step_in_graph_fails_closed():
    v = PositionView.from_view({**VIEW, "step": "nowhere"}, GRAPH)
    assert (v.agent, v.tools, v.on, v.handoffs, v.tool_names) == (None, (), (), (), frozenset())


def test_unknown_flow_engine_name_exits(monkeypatch):
    monkeypatch.setenv("FLOW_ENGINE", "secret-value")
    with pytest.raises(SystemExit) as e:
        make_engine()
    assert "FLOW_ENGINE" in str(e.value) and "secret-value" not in str(e.value)
    with pytest.raises(SystemExit):
        make_engine("nope")


def test_langgraph_name_not_built_yet_raises_clearly():
    with pytest.raises(NotImplementedError, match="langgraph"):
        make_engine("langgraph")


# --- the step parameter

def front_step_harness(tmp_path, **kw):
    return harness(tmp_path, start=lambda **k: FrontDoor(step=FRONT, **k), **kw)


def test_front_step_hides_lost_card_tools(tmp_path):
    h = front_step_harness(tmp_path)
    assert tool_ids(h) == {"check_verification", "transfer", STEP_REFUSED_TOOL}


def test_lost_card_step_tools_are_exactly_its_list(tmp_path):
    h = lost_card_harness(tmp_path, start=lambda **k: LostCard(step=LOST, **k))
    assert tool_ids(h) == {*LOST.tools, "transfer", STEP_REFUSED_TOOL}


def test_transfer_to_target_not_in_step_gives_no_such_agent_without_service_call(tmp_path):
    # LOST has no handoff_lost_card edge (itself) and no handoff to a made-up team; FRONT has no handoff_front_door
    h = harness(tmp_path, start=lambda **k: FrontDoor(step=FRONT, **k), client=Boom())
    agent = h.session.current_agent
    ctx = SimpleNamespace(userdata=h.deps, session=h.session, speech_handle=None)
    for target in ("front_door", "lost_card_typo"):
        assert h.runner.run(agent.transfer(ctx, target)) == NO_SUCH_AGENT  # Boom fails the test on any service call


def test_step_none_path_is_the_old_behaviour(tmp_path):
    seen = []
    for n, start in enumerate((FrontDoor, lambda **k: FrontDoor(step=None, **k))):
        (tmp_path / str(n)).mkdir()
        h = harness(tmp_path / str(n), start=start, responses=[call("hi", "check_verification"), say("unverified", "Please use the keypad.")])
        seen.append((sorted(tool_ids(h)), h.run("hi").events and h.assistant_texts()))
    assert seen[0] == seen[1] and "transfer" in seen[0][0] and STEP_REFUSED_TOOL not in seen[0][0]


# --- the client

def client_for(handler):
    return CallStateClient("c1", "tok", agent="front_door", base_url=BASE, transport=httpx.MockTransport(handler))


def test_client_flow_methods_use_sibling_timeout_and_treat_409_403_as_data():
    seen = []

    def handler(request):
        seen.append((request.method, request.url.path, request.url.query.decode(), json.loads(request.content or "null")))
        status = {"/calls/c1/flow/event": 409, "/calls/c1/flow/entered": 403}.get(request.url.path, 200)
        return httpx.Response(status, json={"detail": "stale position"} if status != 200 else {"step": "front"})

    async def go():
        c = client_for(handler)
        assert c._http.timeout == httpx.Timeout(5.0)
        assert await c.get_flow() == {"step": "front"}
        assert await c.flow_turn() == {"step": "front"}
        assert await c.flow_spoken("front", True, 12) == {"step": "front"}
        assert await c.flow_event("timeout", "front", 4) == {"refused": "stale position", "status": 409}
        assert await c.flow_entered("front") == {"refused": "stale position", "status": 403}
        await c.aclose()
    asyncio.run(go())
    assert seen == [("GET", "/calls/c1/flow", "", None), ("POST", "/calls/c1/flow/turn", "", None),
                    ("POST", "/calls/c1/flow/spoken", "", {"step": "front", "interrupted": True, "chars": 12}),
                    ("POST", "/calls/c1/flow/event", "", {"event": "timeout", "from_step": "front", "seq": 4}),
                    ("POST", "/calls/c1/flow/entered", "", {"step": "front"})]


def test_client_get_flow_graph_reads_the_graph_route():
    c = client_for(lambda r: httpx.Response(200, json={"path": r.url.path}) if r.method == "GET" else httpx.Response(500))
    assert asyncio.run(c.get_flow_graph()) == {"path": "/calls/c1/flow/graph"}


def test_client_flow_methods_raise_on_other_errors():
    c = client_for(lambda r: httpx.Response(500, json={}))
    with pytest.raises(httpx.HTTPStatusError):
        asyncio.run(c.get_flow())


def test_flow_query_off_changes_no_existing_request():
    seen = []

    def handler(request):
        seen.append((request.method, str(request.url), json.loads(request.content or "null")))
        return httpx.Response(200, json={})

    async def go(flow):
        c = client_for(handler)
        kw = {"flow": True} if flow else {}
        await c.mark_joined("lost_card", **kw)
        await c.list_cards(**kw)
        await c.request_freeze("card-1", **kw)
        await c.confirm_freeze("card-1", **kw)
        await c.freeze_card("card-1", **kw)
        await c.aclose()
    asyncio.run(go(False))
    asyncio.run(go(True))
    off, on = seen[:5], seen[5:]
    assert all("?" not in url for _, url, _ in off)
    assert all(url.endswith("?flow=true") for _, url, _ in on)
    assert [(m, u, b) for m, u, b in off] == [(m, u.removesuffix("?flow=true"), b) for m, u, b in on]


# --- StepGuardLLM

def chunk(**kw):
    return ChatChunk(id="x", **kw)


class Scripted(llm.LLM):
    """An inner model that yields the given chunks and records the tools it was offered."""

    def __init__(self, chunks):
        super().__init__()
        self.chunks, self.offered = chunks, []

    @property
    def model(self):
        return "scripted-model"

    @property
    def provider(self):
        return "scripted-provider"

    def chat(self, *, chat_ctx, tools=None, conn_options=None, **kw):
        self.offered.append([t.id for t in tools or []])
        return ScriptedStream(self, chat_ctx=chat_ctx, tools=tools or [], conn_options=conn_options)


class ScriptedStream(llm.LLMStream):
    async def _run(self):
        for c in self._llm.chunks:
            self._event_ch.send_nowait(c)


def position(step="front"):
    return PositionView.from_view({**VIEW, "step": step}, GRAPH)


def tool_set():
    async def check_verification() -> str:
        return "verified"

    async def list_cards() -> str:
        return "cards"

    async def transfer(target: str) -> str:
        return "x"
    return [llm.function_tool(f, name=f.__name__, description="d") for f in (check_verification, list_cards, transfer)]


async def collect(guard, tools):
    out = []
    async with guard.chat(chat_ctx=llm.ChatContext.empty(), tools=tools) as stream:
        async for c in stream:
            out.append(c)
    return out


def test_step_guard_llm_makes_no_service_call():
    inner = Scripted([chunk(delta=ChoiceDelta(role="assistant", content="hello"))])
    guard = StepGuardLLM(inner, lambda: position())
    boom = Boom()  # nothing here holds a client: the guard has none to call
    assert not hasattr(guard, "client") and boom is not None
    out = asyncio.run(collect(guard, tool_set()))
    assert [c.delta.content for c in out] == ["hello"]
    assert inner.offered == [["check_verification", "transfer"]]  # the step's tools, plus transfer for its handoff


def test_step_guard_llm_hides_transfer_without_handoff_and_fails_closed_without_a_view():
    inner = Scripted([])
    no_edge = {**GRAPH, "edges": [e for e in GRAPH["edges"] if not e["event"].startswith("handoff_")]}
    asyncio.run(collect(StepGuardLLM(inner, lambda: PositionView.from_view({**VIEW, "step": "front"}, no_edge)), tool_set()))
    asyncio.run(collect(StepGuardLLM(inner, lambda: None), tool_set()))
    assert inner.offered == [["check_verification"], []]


def test_step_guard_llm_forwards_chunks_unchanged():
    tc = FunctionToolCall(name="check_verification", arguments="{}", call_id="call_1")
    usage = CompletionUsage(completion_tokens=3, prompt_tokens=5, total_tokens=8)
    chunks = [chunk(delta=ChoiceDelta(role="assistant", content="one ")), chunk(delta=ChoiceDelta(tool_calls=[tc])),
              chunk(usage=usage)]
    out = asyncio.run(collect(StepGuardLLM(Scripted(chunks), lambda: position()), tool_set()))
    assert out == chunks


def test_tool_call_outside_step_gets_refusal_result_never_silence(tmp_path):
    # the agent still holds list_cards (its step moved on under it) but the engine's position does not list it:
    # the model asks for it and gets the fixed refusal as the tool's result, and the cards tool never runs
    inner = FakeLLM([call("hello", "list_cards")])
    h = lost_card_harness(tmp_path, llm=StepGuardLLM(inner, lambda: position()), start=lambda **k: LostCard(step=LOST, **k))
    h.run("hello")
    items = [i for r in inner.requests for i in r.items]
    assert [i.name for i in items if i.type == "function_call"] == [STEP_REFUSED_TOOL]
    assert [i.output for i in items if i.type == "function_call_output"] == [STEP_REFUSED]
    assert "list_cards" not in inner.tools[0]  # the model was never offered it


def test_step_guard_label_and_model_come_from_inner():
    inner = Scripted([])
    guard = StepGuardLLM(inner, lambda: None)
    assert (guard.label, guard.model, guard.provider) == (inner.label, "scripted-model", "scripted-provider")
