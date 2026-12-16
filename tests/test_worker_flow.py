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
from synapse.workers.base import STEP_REFUSED, STEP_REFUSED_TOOL
from synapse.workers.common import CallStateClient
from synapse.workers.flow_engine import FlowRefused, PositionView, StepGuardLLM, make_engine
from seed_agents import FrontDoor
from session_harness import LostCard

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


def test_langgraph_name_builds_the_langgraph_engine():
    pytest.importorskip("langgraph")
    from synapse.workers.flow_langgraph import LangGraphEngine
    assert isinstance(make_engine("langgraph", client=object()), LangGraphEngine)


# --- the step parameter

def front_step_harness(tmp_path, **kw):
    return harness(tmp_path, start=lambda **k: FrontDoor(step=FRONT, **k), **kw)


def test_front_step_hides_lost_card_tools(tmp_path):
    h = front_step_harness(tmp_path)
    assert tool_ids(h) == {"check_verification", "end_call", "transfer", STEP_REFUSED_TOOL}


def test_verify_caller_survives_under_the_bound_main_line_v004_front_step(tmp_path):  # c0 M3: it was stripped under a bound flow
    main, _ = loader.load_file(Path(__file__).parent.parent / "flows" / "main_line" / "v004.yaml")
    h = harness(tmp_path, start=lambda **k: FrontDoor(step=main.steps["front"], **k))
    assert {"check_verification", "verify_caller", "forget_me"} <= tool_ids(h)  # red with verify_caller off the step's list


def test_lost_card_step_tools_are_exactly_its_list(tmp_path):
    h = lost_card_harness(tmp_path, start=lambda **k: LostCard(step=LOST, **k))
    assert tool_ids(h) == {*LOST.tools, "end_call", "transfer", STEP_REFUSED_TOOL}


def test_transfer_to_target_not_in_step_gives_no_such_agent_without_service_call(tmp_path):
    # LOST has no handoff_lost_card edge (itself) and no handoff to a made-up team; FRONT has no handoff_front_door
    h = harness(tmp_path, start=lambda **k: FrontDoor(step=FRONT, **k), client=Boom())
    agent = h.session.current_agent
    ctx = SimpleNamespace(userdata=h.deps, session=h.session, speech_handle=None)
    for target in ("front_door", "lost_card_typo"):
        assert h.runner.run(agent.transfer(ctx, target)) == "No such agent at this step. The teams you can transfer to here: lost_card."  # Boom fails the test on any service call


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
                    ("POST", "/calls/c1/flow/spoken", "", {"step": "front", "interrupted": True, "chars": 12, "offered": False}),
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


def test_tool_call_outside_step_gets_refusal_result_never_silence(tmp_path, monkeypatch):
    # the agent still holds list_cards (its step moved on under it) but the engine's position does not list it:
    # the model asks for it and gets the fixed refusal as the tool's result, and the cards tool never runs
    import synapse.workers.flow_engine as fe
    spans = []
    monkeypatch.setattr(fe, "emit_span", lambda name, attrs, call_id="": spans.append((name, attrs)))
    inner = FakeLLM([call("hello", "list_cards")])
    h = lost_card_harness(tmp_path, llm=StepGuardLLM(inner, lambda: position()), start=lambda **k: LostCard(step=LOST, **k))
    h.run("hello")
    h.runner.run(asyncio.gather(*h.deps.client._reports))  # the refusal report posts in the background: let it land
    items = [i for r in inner.requests for i in r.items]
    assert [i.name for i in items if i.type == "function_call"] == [STEP_REFUSED_TOOL]
    assert [i.output for i in items if i.type == "function_call_output"] == [STEP_REFUSED]
    assert "list_cards" not in inner.tools[0]  # the model was never offered it
    # the refusal is recorded: one call-state row (Refused attempts), and a span naming the tool that was tried
    assert [(r["outcome"], r["reason"]) for r in h.audit() if r.get("action") == "tool_refused"] == [("refused", "tool_not_in_step")]
    assert spans == [("tool.refused", {"synapse.tool.name": "list_cards", "synapse.tool.outcome": "refused", "synapse.tool.reason": "tool_not_in_step"})]


def test_a_refused_tool_name_outside_the_span_shape_is_unknown(monkeypatch):
    import synapse.workers.flow_engine as fe
    spans = []
    monkeypatch.setattr(fe, "emit_span", lambda name, attrs, call_id="": spans.append(attrs["synapse.tool.name"]))
    names = ("4821_pin", "Bad Name", "x" * 41, "pin_4821", "made_up", "list_cards")
    calls = [FunctionToolCall(name=n, arguments="{}", call_id=f"c{i}") for i, n in enumerate(names)]
    asyncio.run(collect(StepGuardLLM(Scripted([chunk(delta=ChoiceDelta(tool_calls=calls))]), lambda: position()), tool_set()))
    assert spans == ["unknown"] * 5 + ["list_cards"]  # only a known tool's name leaves: a model-made name can carry digits


def test_step_guard_label_and_model_come_from_inner():
    inner = Scripted([])
    guard = StepGuardLLM(inner, lambda: None)
    assert (guard.label, guard.model, guard.provider) == (inner.label, "scripted-model", "scripted-provider")


# --- Task 8a-2: the engine on a real call-state (the default line, v002), the scripted model

import shutil  # noqa: E402
import time  # noqa: E402

from synapse.flow import lines as flow_lines, store  # noqa: E402

from fake_llm import calls  # noqa: E402,F401
from session_harness import fake_job_ctx, run_shutdown  # noqa: E402

from synapse.workers import agent as worker_agent  # noqa: E402
from synapse.workers import lines  # noqa: E402
from synapse.workers.flow_steps import LINES  # noqa: E402

READBACK = lines.readback("debit", "1111")


def flows_for(tmp, version="v002"):
    """A temp copy of flows/ with `main` bound to `version`: a test never depends on the committed binding."""
    root = tmp / f"flows_{version}"
    if not root.exists():
        shutil.copytree(store.FLOWS_ROOT, root)
        flow_lines.bind("main", "lost_card_line", version, number=None, label="Main line", exposure="public", approval=None,
                        actor="tester", channel="shell", root=root)  # the committed `main` is main_line
    return root


def flow_now(h) -> dict:
    return h.runner.run(h._real_client.get_flow())


def settle_posts(h) -> None:
    h.settle()  # the background posts (entered, turn, spoken) run on the harness's loop


def events(h) -> list[str]:
    return [t["event"] for t in flow_now(h)["path"] if t["event"] != "spoken"]


def test_default_line_starts_front_door_with_greeting(tmp_path):
    h = harness(tmp_path, engine=True, flows_root=flows_for(tmp_path))
    settle_posts(h)
    agent = h.session.current_agent
    assert isinstance(agent, FrontDoor) and agent._step == FRONT and h.engine.view.step == "front"
    assert h.assistant_texts() == [LINES["GREETING"]]
    assert flow_now(h)["effects_done"] is True  # posted once the greeting had been spoken
    assert {t.id for t in agent.tools} == {"check_verification", "end_call", "transfer", STEP_REFUSED_TOOL}


def test_greeting_text_equals_lines_greeting(tmp_path):
    from synapse.workers.lines import GREETING
    h = harness(tmp_path, engine=True, flows_root=flows_for(tmp_path))
    assert h.assistant_texts()[0] == GREETING == LINES["GREETING"]


def test_handoff_moves_position_and_engine_observes_it(tmp_path):
    h = harness(tmp_path, engine=True, flows_root=flows_for(tmp_path), verified=True,
                responses=[call("x", "transfer", target="lost_card"), say(lines.CONTINUE, "I can help.")])
    h.run("x")
    settle_posts(h)
    agent = h.session.current_agent
    assert agent.label == "lost_card" and agent._step == LOST  # the agent the transfer tool built: no second one
    assert [i for i in h._items() if i.type == "agent_handoff" and i.old_agent_id is not None].__len__() == 1
    pos = flow_now(h)
    assert (pos["step"], h.engine.view.step, h.engine.view.seq) == ("lost_card", "lost_card", pos["seq"])
    assert h.record()["active"] == "lost_card" and h.engine.view.tools == tuple(LOST.tools)
    assert lines.transfer_line("lost_card") in h.assistant_texts() and lines.GREETING not in h.assistant_texts()[1:]


@pytest.mark.parametrize("version", ["v001", "v002"])
def test_flow_true_responses_feed_observed_for_the_freeze(tmp_path, version):
    h = lost_card_harness(tmp_path, engine=True, flows_root=flows_for(tmp_path, version),
                          responses=[call("freeze my debit card", "request_freeze", card="card-1")])
    assert h.engine.view.step == "lost_card"
    h.run("freeze my debit card")
    assert h.engine.view.step == "freeze_confirm" == flow_now(h)["step"]  # request_freeze's answer carried the position
    h.run("Yes please")
    settle_posts(h)
    assert h.card() == "frozen" and h.engine.view.step == "lost_card" == flow_now(h)["step"]
    # v001: the yes returns to lost_card; v002: the yes moves to the freeze action step and its ok moves back
    assert events(h)[-3:] == (["confirm_request_freeze", "yes", "ok"] if version == "v002" else ["handoff_lost_card", "confirm_request_freeze", "yes"])
    assert not {"no", "unclear", "failed"} & set(events(h))  # nothing is posted by the worker after a yes
    assert h.session.current_agent.label == "lost_card"


def test_confirm_no_is_posted_once_and_the_position_goes_back(tmp_path):
    h = lost_card_harness(tmp_path, engine=True, flows_root=flows_for(tmp_path), responses=[call("freeze my debit card", "request_freeze", card="card-1")])
    h.run("freeze my debit card")
    h.run("no")
    settle_posts(h)
    assert flow_now(h)["step"] == "lost_card" == h.engine.view.step and events(h)[-1] == "no"
    assert h.assistant_texts().count(lines.FREEZE_NOT_CONFIRMED) == 1  # said by the existing code, not twice
    assert h.card() == "active"


def test_read_back_posts_entered_for_the_confirm_step(tmp_path):
    h = lost_card_harness(tmp_path, engine=True, flows_root=flows_for(tmp_path), responses=[call("freeze my debit card", "request_freeze", card="card-1")])
    h.run("freeze my debit card")
    settle_posts(h)
    assert READBACK in h.assistant_texts() and flow_now(h)["effects_done"] is True


def test_turn_post_is_off_the_reply_path(tmp_path, clock_bound):
    h = harness(tmp_path, engine=True, flows_root=flows_for(tmp_path), delay={"flow_turn": 3.0}, responses=[say("hello", "Hi there.")])
    started = time.monotonic()
    h.run("hello")
    assert "Hi there." in h.assistant_texts()
    assert not clock_bound or time.monotonic() - started < 2.0  # the slow post did not hold the reply


def test_the_turn_is_counted_in_call_state(tmp_path):
    h = harness(tmp_path, engine=True, flows_root=flows_for(tmp_path), responses=[say("hello", "Hi there.")])
    h.run("hello")
    settle_posts(h)
    assert flow_now(h)["turns"] == 1


def test_assistant_reply_length_is_posted_as_spoken(tmp_path):
    h = harness(tmp_path, engine=True, flows_root=flows_for(tmp_path), responses=[say("hello", "Hi there.")])
    h.run("hello")
    settle_posts(h)
    spoken = [t for t in h.app.state.calls[h.call_id]["flow"]["trace"] if t["event"] == "spoken"]
    assert [t["chars"] for t in spoken] == [len(lines.GREETING), len("Hi there.")]


def test_model_sees_only_the_steps_tools(tmp_path):
    h = harness(tmp_path, engine=True, flows_root=flows_for(tmp_path), responses=[say("hello", "Hi there.")])
    h.run("hello")
    assert h.fake.tools[-1] == ["check_verification", "end_call", "transfer"]


# --- agent.py

def entry_with(monkeypatch, flow, engine=None, **kw):
    ctx = fake_job_ctx(monkeypatch, flow=flow, **kw)
    made, decks = [], []
    orig = worker_agent.build_session
    monkeypatch.setattr(worker_agent, "build_session", lambda vad, deps: (decks.append(deps), orig(vad, deps))[1])
    if engine is not None:
        monkeypatch.setattr(worker_agent, "make_engine", lambda name, **k: (made.append((name, k)), engine)[1])
    return ctx, made, decks


@pytest.mark.parametrize("active", ["front_door", "", None])
def test_a_call_with_no_flow_goes_to_a_person(monkeypatch, active):
    """No flow: no agent is started, whatever the record names; the call waits on hold for a person."""
    from synapse.workers.flow_steps import Holding
    ctx, made, decks = entry_with(monkeypatch, None, active=active)
    monkeypatch.setattr(worker_agent, "make_engine", lambda *a, **k: pytest.fail("an engine was built"))
    monkeypatch.setattr(worker_agent, "reachable", lambda: asyncio.sleep(0, True))
    handed = []
    monkeypatch.setattr(worker_agent, "start_fault_handoff", lambda deps, session, said=False: handed.append(deps.call_id))

    async def go():
        await worker_agent.entrypoint(ctx)
        await run_shutdown(ctx)
    asyncio.run(go())
    assert decks[0].engine is None and isinstance(ctx.start_kwargs["agent"], Holding) and handed == ["c1"]


def test_flow_call_builds_the_engine_binds_the_session_and_starts_with_its_agent(monkeypatch):
    class Eng:
        session, name = None, "direct"
        first_agent = "the-flow-agent"
        started = closed = False
        spoken_items = []

        async def start(self):
            self.started = True

        def spoken(self, item):
            self.spoken_items.append(item)

        async def aclose(self):
            self.closed = True

    eng = Eng()
    monkeypatch.setenv("FLOW_ENGINE", "direct")
    ctx, made, decks = entry_with(monkeypatch, {"step": "front"}, eng)

    async def go():
        await worker_agent.entrypoint(ctx)
        await run_shutdown(ctx)
    asyncio.run(go())
    assert made[0][0] == "direct" and decks[0].engine is eng and eng.session is ctx.session
    assert eng.started and ctx.start_kwargs["agent"] == "the-flow-agent" and eng.closed
    assert ctx.proc.userdata["synapse_flow_engine"] == "direct"  # every later span of the call is labelled


def test_langgraph_engine_name_is_passed_to_make_engine(monkeypatch):
    class Eng:
        session, name = None, "langgraph"
        first_agent = "the-flow-agent"

        async def start(self):
            pass

        def spoken(self, item):
            pass

        async def aclose(self):
            pass

    monkeypatch.setenv("FLOW_ENGINE", "langgraph")
    ctx, made, _ = entry_with(monkeypatch, {"step": "front"}, Eng())

    async def go():
        await worker_agent.entrypoint(ctx)
        await run_shutdown(ctx)
    asyncio.run(go())
    assert made[0][0] == "langgraph"


def test_engine_start_failing_continues_on_the_legacy_path(monkeypatch, caplog):
    class Eng:
        first_agent = "flow-agent"
        closed = False

        async def start(self):
            raise RuntimeError("secret detail")

        async def aclose(self):
            self.closed = True

    eng = Eng()
    ctx, made, decks = entry_with(monkeypatch, {"step": "front"}, eng)

    async def go():
        await worker_agent.entrypoint(ctx)
        await run_shutdown(ctx)
    with caplog.at_level("WARNING"):
        asyncio.run(go())
    assert ctx.session_started and ctx.start_kwargs["agent"] != "flow-agent" and decks[0].engine is None and eng.closed
    assert "synapse_flow_engine" not in ctx.proc.userdata  # an engine that never ran is not named
    msgs = " ".join(r.getMessage() for r in caplog.records)
    assert "RuntimeError" in msgs and "c1" in msgs and "secret detail" not in msgs


def test_a_step_refusal_report_never_holds_the_turn():
    gate, sent = asyncio.Event(), []

    async def slow_callstate(request):
        await gate.wait()  # call-state is slow: the tool must answer first
        sent.append(json.loads(request.content))
        return httpx.Response(204)

    async def go():
        c = CallStateClient("c1", "tok-step-refused-0123456789", agent="lost_card", base_url="http://cs",
                            transport=httpx.MockTransport(slow_callstate))
        c.refused_soon("step_refused")  # returns at once
        assert sent == []
        gate.set()
        await asyncio.sleep(0.05)
        await c.aclose()
    asyncio.run(go())
    assert sent == [{"refused": "step_refused", "turn": 1}]


def test_the_step_guard_forwards_prewarm_to_the_inner_model():
    # livekit's LLM.prewarm is a no-op unless the class overrides _prewarm_impl; FallbackAdapter forwards the same way
    class Inner(llm.LLM):
        calls: list = []

        def prewarm(self, *, loop=None):
            self.calls.append(loop)

        def chat(self, **kw):
            raise NotImplementedError

    inner = Inner()
    StepGuardLLM(inner, lambda: None).prewarm()
    assert inner.calls == [None]
