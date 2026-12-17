"""The step realiser and the direct engine. The real call-state app in process (tests/session_harness.py),
the scripted model (tests/fake_llm.py); no network, no model."""
import asyncio
import dataclasses
import re
from pathlib import Path
from types import SimpleNamespace

import pytest
from session_harness import harness, lost_card_harness

from livekit.agents import AgentTask
from synapse.flow import loader
from synapse.flow.catalogue import DEFAULT
from synapse.flow.graphview import graph_view
from synapse.workers import lines
from synapse.workers.human import StaffOnCall
from synapse.workers.flow_engine import PositionView
from synapse.workers.flow_steps import LINES, StepRealiser
from seed_agents import FrontDoor
from session_harness import LostCard

ROOT = Path(__file__).parent.parent / "flows" / "lost_card_line"
DOCS = {v: loader.load_file(ROOT / f"{v}.yaml")[0] for v in ("v001", "v002")}
DOC = DOCS["v002"]
GRAPH = graph_view(DOC)
VIEW = {"line": "main", "flow": "lost_card_line", "version": "v002", "sha256": "ab" * 32, "step": "front",
        "type": "agent", "deadline_in": 12.5, "turns": 0, "seq": 0, "effects_done": False, "path": []}


def pv(step="front", graph=GRAPH, **kw):
    node = next(n for n in graph["nodes"] if n["id"] == step)
    return PositionView.from_view({**VIEW, "step": step, "type": node["type"], **kw}, graph)


class StubEngine:
    """What the realiser asks of its engine: the step of a node, from the cached graph."""
    def __init__(self, doc=DOC):
        self.doc = doc

    def agent_step(self, step_id):
        return self.doc.steps[step_id]


def realiser(client=None):
    r = StepRealiser(client or Posts())
    r.engine = StubEngine()
    return r


class Posts:
    def __init__(self):
        self.entered = []

    async def flow_entered(self, step):
        self.entered.append(step)
        return {}


def settle(h, n=20):
    async def go():
        for _ in range(n):
            await asyncio.sleep(0.01)
    h.runner.run(go())


def enter(h, r, view, **kw):
    h.runner.run(r.enter(view, h.session, **kw))
    settle(h)



def test_lines_table_matches_existing_texts():
    assert set(LINES) == set(DEFAULT.line_ids)
    for line_id, text in LINES.items():
        assert text == getattr(lines, line_id) and text
    ids = {i for doc in DOCS.values() for s in doc.steps.values() for i in
           [getattr(s, "entry_line", None), getattr(s, "line", None), *s.lines.values()] if i}
    assert ids <= set(LINES) | {b.id for b in DEFAULT.built}
    assert LINES["GREETING"] == lines.GREETING



def test_same_agent_other_step_keeps_the_live_agent_and_follows_its_tools(tmp_path):
    h = lost_card_harness(tmp_path, start=lambda **k: LostCard(step=DOC.steps["lost_card"], **k))
    live = h.session.current_agent
    r = realiser(h.deps.client)
    other = DOC.model_copy(deep=True)
    other.steps["lost_card"].tools = ["list_cards"]
    r.engine = StubEngine(other)
    enter(h, r, pv("lost_card", effects_done=True, seq=3))
    assert h.session.current_agent is live
    assert {t.id for t in live.tools} == {"end_call", "list_cards", "transfer", "step_refused"}


def test_position_on_another_agent_builds_that_agent_once_with_its_step(tmp_path):
    h = harness(tmp_path, start=lambda **k: FrontDoor(step=DOC.steps["front"], **k))
    r = realiser()
    enter(h, r, pv("lost_card", effects_done=True, seq=2))
    agent = h.session.current_agent
    assert agent.label == "lost_card" and agent._step == DOC.steps["lost_card"]
    assert {t.id for t in agent.tools} == {"end_call", "list_cards", "request_freeze", "recall_memory", "transfer", "step_refused"}


def test_first_step_builds_the_session_start_agent(tmp_path):
    h = harness(tmp_path)
    r = realiser()
    h.runner.run(r.enter(pv("lost_card", seq=2), h.session, first=True))
    assert r.first_agent.label == "lost_card" and r.first_agent._step == DOC.steps["lost_card"]


def test_running_confirmation_is_not_replaced(tmp_path):
    h = lost_card_harness(tmp_path, start=lambda **k: LostCard(step=DOC.steps["lost_card"], **k))
    task = AgentTask.__new__(AgentTask)
    h.session.__class__ = type("S", (h.session.__class__,), {"current_agent": property(lambda s: task)})
    r = realiser()
    updated = []
    h.session.update_agent = updated.append
    enter(h, r, pv("lost_card", seq=5))
    assert updated == []


def test_a_position_on_another_agent_taken_during_a_task_is_realised_when_the_task_ends(tmp_path):
    """Call 892746ef: the freeze read-back had the session when its run moved the call to another agent's step. Once the
    read-back ends, the agent under it is replaced by that step's agent: it never stays on with its old step."""
    h = lost_card_harness(tmp_path, start=lambda **k: LostCard(step=DOC.steps["lost_card"], **k))
    live, task = h.session.current_agent, AgentTask.__new__(AgentTask)
    now = {"agent": task}
    h.session.__class__ = type("S", (h.session.__class__,), {"current_agent": property(lambda s: now["agent"])})
    r = realiser()
    updated = []
    h.session.update_agent = updated.append
    view = pv("front", seq=7, effects_done=True, path=[{"step": "to_general", "event": "ok"}, {"step": "front", "event": "handoff"}])
    r.engine.view = view
    enter(h, r, view)
    assert updated == []
    now["agent"] = live
    settle(h, 30)
    assert len(updated) == 1 and isinstance(updated[0], FrontDoor) and updated[0]._step == DOC.steps["front"]


@pytest.mark.parametrize("humans", [True, False])
def test_agents_the_realiser_builds_hold_request_human_when_the_flag_is_on(tmp_path, humans):
    """main_line v004 has no handoff_human edge: with ESCALATION_HUMANS on, a caller can still ask for a person."""
    v004 = loader.load_file(Path(__file__).parent.parent / "flows" / "main_line" / "v004.yaml")[0]
    graph = graph_view(v004)
    assert all("handoff_human" not in s.on for s in v004.steps.values() if s.type == "agent")
    h = harness(tmp_path, start=lambda **k: FrontDoor(step=v004.steps["front"], **k))
    r = StepRealiser(Posts(), humans=humans)
    r.engine = StubEngine(v004)
    h.runner.run(r.enter(pv("front", graph, flow="main_line", version="v004", seq=0), h.session, first=True))
    enter(h, r, pv("general_help", graph, flow="main_line", version="v004", seq=2, effects_done=True))
    for agent in (r.first_agent, h.session.current_agent):
        assert ("request_human" in {t.id for t in agent.tools}) is humans



def test_entry_line_is_said_once_at_the_start_and_entered_is_posted_after_it(tmp_path):
    h = harness(tmp_path, start=lambda **k: FrontDoor(step=DOC.steps["front"], **k))
    n = len(h.says)
    posts = Posts()
    r = realiser(posts)
    h.runner.run(r.entry(pv("front"), h.session))
    settle(h)
    assert [s.text for s in h.says[n:]] == [lines.GREETING] and posts.entered == ["front"]


def test_a_start_agent_step_without_an_entry_line_still_greets(tmp_path):
    """A console-built flow (the builder drafts no entry_line) started in silence: the caller heard nothing."""
    h = harness(tmp_path, start=lambda **k: FrontDoor(step=DOC.steps["front"], **k))
    n = len(h.says)
    posts = Posts()
    h.runner.run(realiser(posts).entry(dataclasses.replace(pv("front"), entry_line=None), h.session))
    settle(h)
    assert [s.text for s in h.says[n:]] == [lines.GREETING] and posts.entered == ["front"]


def test_a_chat_shows_no_greeting_but_the_model_has_it(tmp_path):
    """The caller's message opens a chat: a shown greeting would land below it."""
    h = harness(tmp_path, start=lambda **k: FrontDoor(step=DOC.steps["front"], **k))
    h.deps.channel = "chat"
    n = len(h.says)
    greetings = lambda: [m.text_content for m in h.session.current_agent.chat_ctx.items if m.type == "message"].count(lines.GREETING)
    had = greetings()
    posts = Posts()
    h.runner.run(realiser(posts).entry(pv("front"), h.session))
    settle(h)
    assert h.says[n:] == [] and posts.entered == ["front"]
    assert greetings() == had + 1


def test_a_later_agent_step_without_an_entry_line_says_nothing(tmp_path):
    h = harness(tmp_path, start=lambda **k: FrontDoor(step=DOC.steps["front"], **k))
    n = len(h.says)
    posts = Posts()
    h.runner.run(realiser(posts).entry(dataclasses.replace(pv("front", seq=3), entry_line=None), h.session))
    settle(h)
    assert len(h.says) == n and posts.entered == ["front"]


def test_redispatch_with_effects_done_does_not_repeat_greeting(tmp_path):
    h = harness(tmp_path, start=lambda **k: FrontDoor(step=DOC.steps["front"], **k))
    n = len(h.says)
    posts = Posts()
    h.runner.run(realiser(posts).entry(pv("front", effects_done=True), h.session))
    settle(h)
    assert len(h.says) == n and posts.entered == []


def test_hand_back_to_front_does_not_greet(tmp_path):
    h = harness(tmp_path, start=lambda **k: FrontDoor(step=DOC.steps["front"], **k))
    n = len(h.says)
    posts = Posts()
    h.runner.run(realiser(posts).entry(pv("front", seq=2), h.session))
    settle(h)
    assert len(h.says) == n and posts.entered == ["front"]



def test_end_step_speaks_line_then_shuts_down(tmp_path):
    graph = {**GRAPH, "nodes": [*GRAPH["nodes"], {"id": "farewell", "type": "end", "line": "MODEL_CLOSING"}]}
    h = harness(tmp_path, start=lambda **k: FrontDoor(step=DOC.steps["front"], **k))
    order = []
    say, shutdown = h.session.say, h.session.shutdown
    h.session.say = lambda t, **kw: (order.append(("say", t)), say(t, **kw))[1]
    h.session.shutdown = lambda **kw: order.append(("shutdown", kw))
    h.runner.run(realiser().enter(pv("farewell", graph, effects_done=True), h.session))
    assert order == [("say", lines.MODEL_CLOSING), ("shutdown", {"drain": True})]


def test_end_step_without_line_just_shuts_down(tmp_path):
    h = harness(tmp_path, start=lambda **k: FrontDoor(step=DOC.steps["front"], **k))
    calls = []
    h.session.shutdown = lambda **kw: calls.append(kw)
    h.runner.run(realiser().enter(pv("bye"), h.session))
    assert calls == [{"drain": True}]



import logging  # noqa: E402

import httpx  # noqa: E402
from opentelemetry.sdk.trace import TracerProvider  # noqa: E402
from opentelemetry.sdk.trace.export import SimpleSpanProcessor  # noqa: E402
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter  # noqa: E402

from synapse.workers import flow_direct  # noqa: E402
from synapse.workers.flow_direct import DirectEngine  # noqa: E402
from synapse.workers.flow_engine import FlowRefused, StepGuardLLM  # noqa: E402

CALL = "0123456789abcdef0123456789abcdef"


def d(step="front", seq=0, effects_done=True, deadline_in=30.0, **kw):
    """A call-state flow view (the shape GET /flow answers)."""
    node = next(n for n in GRAPH["nodes"] if n["id"] == step)
    return {**VIEW, "step": step, "type": node["type"], "seq": seq, "effects_done": effects_done,
            "deadline_in": None if node["type"] == "end" else deadline_in, **kw}


class FakeClient:
    """Call-state's flow routes, scripted: `events` is what flow_event answers in turn, `flow` what GET /flow answers."""
    def __init__(self, flow=None, events=(), turn=lambda: d()):
        self.call_id = CALL
        self.flow, self.events, self.turn = flow or d(), list(events), turn
        self.calls, self.graph_reads = [], 0
        self.turn_delays = []

    async def get_flow_graph(self):
        self.graph_reads += 1
        return {"position": self.flow, "graph": GRAPH}

    async def get_flow(self):
        self.calls.append(("get_flow",))
        return self.flow

    async def flow_event(self, event, from_step, seq):
        self.calls.append(("event", event, from_step, seq))
        r = self.events.pop(0)
        if isinstance(r, Exception):
            raise r
        return r

    async def flow_turn(self):
        self.calls.append(("turn_start",))
        if self.turn_delays:
            await asyncio.sleep(self.turn_delays.pop(0))
        self.calls.append(("turn_done",))
        return self.turn()

    async def flow_entered(self, step):
        self.calls.append(("entered", step))
        return {}

    async def flow_spoken(self, step, interrupted, chars, offered=False):
        self.calls.append(("spoken", step, interrupted, chars, offered))
        return {}


class Escalates:
    """call-state's escalate route for a fault handoff: the caller is queued for a person."""
    def __init__(self):
        self.calls = []

    async def escalate(self, trigger, reason, attachment=None):
        self.calls.append((trigger, reason))
        return {"eid": "e1", "mode": "waiting", "directives": [{"seq": 1, "key": "queued"}]}


class FakeSession:
    def __init__(self, agent=None):
        self.said, self.shut, self.agent, self.handlers = [], [], agent, {}
        self.userdata = SimpleNamespace(call_id="c1", mode="active", staff=StaffOnCall(), end_reason="", end_hint="",
                                        lines=lines, fault=None, pump=None, client=Escalates())

    @property
    def current_agent(self):
        return self.agent

    def say(self, text, **kw):
        self.said.append(text)
        f = asyncio.get_running_loop().create_future()
        f.set_result(None)
        return f

    def shutdown(self, **kw):
        self.shut.append(kw)

    def update_agent(self, agent):
        self.agent = agent

    def on(self, name, fn):
        self.handlers.setdefault(name, []).append(fn)

    def off(self, name, fn):
        self.handlers[name].remove(fn)


async def tick(n=5):
    for _ in range(n):
        await asyncio.sleep(0)


def engine(client=None, **kw):
    c = client or FakeClient(**kw)
    e = DirectEngine(c, FakeSession(FrontDoor(step=DOC.steps["front"])), None)
    return e, c


@pytest.fixture
def clock(monkeypatch):
    """The engine's timer on a fake clock: each sleep is recorded and parks until released."""
    class Clock:
        delays: list[float] = []
        release: asyncio.Event | None = None
        loop = None

        async def sleep(self, delay):
            self.delays.append(delay)
            if self.loop is not asyncio.get_running_loop():  # a test may run several asyncio.run loops: an Event binds to one
                self.loop, self.release = asyncio.get_running_loop(), asyncio.Event()
            await self.release.wait()
    c = Clock()
    c.delays = []
    monkeypatch.setattr(flow_direct, "sleep", c.sleep)
    return c


def test_start_reads_the_graph_once_and_realises_the_step(clock):
    async def go():
        e, c = engine(flow=d(seq=0, effects_done=False))
        v = await e.start()
        assert v.step == "front" and v.tools == ("check_verification",) and c.graph_reads == 1
        assert isinstance(e.first_agent, FrontDoor) and e.first_agent._step == DOC.steps["front"]
        await tick()
        assert clock.delays == [30.0]
        await e.aclose()
    asyncio.run(go())


def test_deliver_writes_ahead_then_realises_and_rearms(clock):
    async def go():
        e, c = engine(events=[d("bye", seq=1)])
        await e.start()
        await tick()
        v = await e.deliver("timeout")
        assert c.calls[-1] == ("event", "timeout", "front", 0) and v.step == "bye"
        await tick()
        assert e.session.shut == [{"drain": True}] and clock.delays == [30.0]
        await e.aclose()
    asyncio.run(go())


def test_deliver_speaks_an_edge_line_for_an_event_it_delivered():
    async def go():
        graph = {**GRAPH, "edges": [{**x, "line": "FREEZE_UNKNOWN"} if (x["from"], x["event"]) == ("front", "timeout") else x
                                    for x in GRAPH["edges"]]}
        e, c = engine(events=[d("bye", seq=1)])
        c.get_flow_graph = lambda: asyncio.sleep(0, {"position": c.flow, "graph": graph})
        await e.start()
        await e.deliver("timeout")
        assert e.session.said == [lines.FREEZE_UNKNOWN]
        await e.aclose()
    asyncio.run(go())


def test_engine_deliver_refused_holds_position(clock):
    async def go():
        for answer in (httpx.ConnectError("down"), httpx.HTTPStatusError("x", request=None, response=httpx.Response(500))):
            e, c = engine(events=[answer])
            await e.start()
            before = e.view
            with pytest.raises(FlowRefused) as r:
                await e.deliver("timeout")
            assert e.view is before and r.value.reason and e.session.said == []
            await e.aclose()
    asyncio.run(go())


def test_409_rereads_and_rearms_without_speech(clock):
    async def go():
        e, c = engine(events=[{"refused": "not_due", "status": 409}])
        c.flow = d(deadline_in=7.0)
        await e.start()
        await tick()
        c.flow = d(deadline_in=4.0)
        v = await e.deliver("timeout")
        await tick()
        assert v.step == "front" and c.calls[-1] == ("get_flow",)
        assert e.session.said == [] and clock.delays == [7.0, 4.0]
        await e.aclose()
    asyncio.run(go())


def test_409_that_shows_a_move_adopts_it_silently(clock):
    async def go():
        e, c = engine(events=[{"refused": "stale position", "status": 409}])
        await e.start()
        c.flow = d("lost_card", seq=2)
        v = await e.deliver("timeout")
        assert v.step == "lost_card" and e.session.said == [] and isinstance(e.session.agent, FrontDoor) is False
        await e.aclose()
    asyncio.run(go())


def test_403_bad_token_stops_engine_silently(clock, caplog):
    async def go():
        e, c = engine(events=[{"refused": "bad token", "status": 403}])
        await e.start()
        with caplog.at_level(logging.INFO):
            await e.deliver("timeout")
            await e.deliver("timeout")
            await e.observed(d("bye", seq=5))
        assert [x for x in c.calls if x[0] == "event"] == [("event", "timeout", "front", 0)]
        assert e.session.said == [] and e.session.shut == [] and e._timer is None
        assert sum(CALL in r.getMessage() for r in caplog.records if "stale" in r.getMessage()) == 1
    asyncio.run(go())


def test_other_403_goes_to_a_person_not_a_silent_stop(clock):
    async def go():
        e, c = engine(events=[{"refused": "forbidden", "status": 403}])
        await e.start()
        await e.deliver("timeout")
        assert not e._stopped and e.holds == 1 and e.session.said == [lines.MODEL_TROUBLE]
        await e.aclose()
    asyncio.run(go())


def test_other_403_on_a_turn_post_holds_and_the_second_goes_to_a_person(clock):
    async def go():
        e, c = engine(turn=lambda: {"refused": "forbidden", "status": 403})
        await e.start()
        await e._post_turn()
        assert not e._stopped and e.holds == 1 and e.session.said == [lines.MODEL_TROUBLE]
        await e._post_turn()
        await tick()
        assert e.holds == 2 and e.session.userdata.fault is not None
        await e.aclose()
    asyncio.run(go())


def test_bad_token_403_on_a_turn_post_stops_the_engine(clock):
    async def go():
        e, c = engine(turn=lambda: {"refused": "bad token", "status": 403})
        await e.start()
        await e._post_turn()
        assert e._stopped and e.holds == 0 and e.session.said == []
        await e.aclose()
    asyncio.run(go())


def test_observed_rearms_timer_to_new_step_deadline(clock):
    async def go():
        e, c = engine()
        await e.start()
        await tick()
        first = e._timer
        await e.observed(d("lost_card", seq=2, deadline_in=90.0))
        await tick()
        assert clock.delays == [30.0, 90.0] and first.cancelled() or first.done()
        assert e.view.step == "lost_card" and e.view.deadline_in == 90.0
        await e.aclose()
    asyncio.run(go())


def test_observed_never_moves_the_position_back_or_repeats_it(clock):
    async def go():
        e, c = engine()
        await e.start()
        await tick()
        await e.observed(d("lost_card", seq=4))
        await tick()
        await e.observed(d("front", seq=3))
        await e.observed(d("lost_card", seq=4))
        await tick()
        assert e.view.step == "lost_card" and clock.delays == [30.0, 30.0]
        await e.aclose()
    asyncio.run(go())


def test_timer_firing_delivers_timeout_and_a_not_due_answer_is_harmless(clock):
    async def go():
        e, c = engine(events=[{"refused": "not_due", "status": 409}, d("bye", seq=1)])
        await e.start()
        await tick()
        clock.release.set()
        await tick(20)
        assert [x for x in c.calls if x[0] == "event"] == [("event", "timeout", "front", 0)] * 2
        assert clock.delays[1] >= flow_direct.RETRY_FLOOR and e.view.step == "bye" and e.session.said == [lines.LAPSE]
        await e.aclose()
    asyncio.run(go())


def test_a_lost_deadline_post_is_retried_once_then_goes_to_a_person(clock):
    async def go():
        e, c = engine(events=[OSError("down"), OSError("down")])
        await e.start()
        await tick()
        clock.release.set()
        await tick(20)
        assert [x for x in c.calls if x[0] == "event"] == [("event", "timeout", "front", 0)] * 2
        assert clock.delays[1] == flow_direct.RETRY_FLOOR and e.session.userdata.fault is not None
        await e.aclose()
    asyncio.run(go())


def test_a_lost_deadline_post_that_works_on_the_retry_moves_on(clock):
    async def go():
        e, c = engine(events=[OSError("down"), d("bye", seq=1)])
        await e.start()
        await tick()
        clock.release.set()
        await tick(20)
        assert e.view.step == "bye" and e.session.userdata.fault is None
        await e.aclose()
    asyncio.run(go())


def test_timer_stops_after_repeated_firings_that_move_nothing(clock):
    async def go():
        e, c = engine(events=[{"refused": "not_due", "status": 409}] * 10)
        await e.start()
        await tick()
        clock.release.set()
        await tick(100)
        assert len([x for x in c.calls if x[0] == "event"]) == flow_direct.NO_PROGRESS_LIMIT and e._timer.done()
        await e.aclose()
    asyncio.run(go())


def test_step_without_deadline_has_no_timer(clock):
    async def go():
        e, c = engine(flow=d(deadline_in=None))
        await e.start()
        assert clock.delays == [] and e._timer is None
    asyncio.run(go())


def test_turn_posts_are_ordered_and_never_awaited(clock):
    async def go():
        e, c = engine()
        c.turn_delays = [0.05, 0.0, 0.0]
        await e.start()
        for _ in range(3):
            e.turn_completed()
        assert c.calls.count(("turn_done",)) == 0
        for _ in range(50):
            await asyncio.sleep(0.01)
        assert [x[0] for x in c.calls if x[0].startswith("turn")] == ["turn_start", "turn_done"] * 3
        await e.aclose()
    asyncio.run(go())


def test_a_failed_turn_post_is_logged_and_later_posts_go_on(clock):
    async def go():
        e, c = engine()
        calls = iter([httpx.ConnectError("down"), d()])

        async def flaky():
            r = next(calls)
            if isinstance(r, Exception):
                raise r
            c.calls.append(("turn_done",))
            return r
        c.flow_turn = flaky
        await e.start()
        e.turn_completed()
        e.turn_completed()
        for _ in range(10):
            await asyncio.sleep(0.01)
        assert c.calls.count(("turn_done",)) == 1
        await e.aclose()
    asyncio.run(go())


def test_max_turns_move_in_the_turn_response_goes_through_observed(clock):
    async def go():
        e, c = engine(turn=lambda: d("bye", seq=1))
        await e.start()
        e.turn_completed()
        for _ in range(10):
            await asyncio.sleep(0.01)
        assert e.view.step == "bye" and e.session.shut == [{"drain": True}]
        await e.aclose()
    asyncio.run(go())


def test_second_hold_hands_the_call_to_a_person_and_never_ends_it(clock, caplog):
    """A flow fault never ends the call. The second hold says the fault line and queues the caller for a person."""
    async def go():
        e, c = engine()
        await e.start()
        e.session.userdata.engine = e
        with caplog.at_level(logging.WARNING):
            await e.hold("graph_mismatch")
            assert e.session.said == [lines.MODEL_TROUBLE] and e.session.shut == []
            await e.hold("graph_mismatch")
        await asyncio.wait([e.session.userdata.fault.retry])
        assert e.session.said == [lines.MODEL_TROUBLE, lines.FAULT_HANDOFF, lines.escalation_line("queued")] and e.session.shut == []
        assert e.session.userdata.client.calls == [("ai_flag", "cannot_help")] and e._stopped and e.session.userdata.end_reason == ""
        assert any("graph_mismatch" in r.getMessage() and CALL in r.getMessage() for r in caplog.records)
        await e.aclose()
    asyncio.run(go())


def test_confirm_over_posts_only_while_the_confirmation_waits(clock):
    async def go():
        e, c = engine(flow=d("freeze_confirm", seq=2, deadline_in=100.0), events=[d("lost_card", seq=3)])
        await e.start()
        await e.confirm_over("no")
        assert ("event", "no", "freeze_confirm", 2) in c.calls and e.view.step == "lost_card"
        assert e.session.said == []
        e2, c2 = engine(flow=d("freeze", seq=3, deadline_in=30.0))
        await e2.start()
        await e2.confirm_over("failed")
        assert [x for x in c2.calls if x[0] == "event"] == []
        await e.aclose()
        await e2.aclose()
    asyncio.run(go())


def test_readback_entered_is_posted_once_it_was_spoken(clock):
    async def go():
        e, c = engine(flow=d("freeze_confirm", seq=2, deadline_in=100.0))
        await e.start()
        e.entered_after("read back")
        item = lambda interrupted: SimpleNamespace(item=SimpleNamespace(
            type="message", role="assistant", text_content="read back", interrupted=interrupted))
        for h in list(e.session.handlers["conversation_item_added"]):
            h(item(False))
        for _ in range(5):
            await asyncio.sleep(0)
        assert ("entered", "freeze_confirm") in c.calls and e.session.handlers["conversation_item_added"] == []
        await e.aclose()
    asyncio.run(go())


def test_llm_wraps_the_inner_model_with_the_cached_position(clock):
    e, _ = engine()
    inner = SimpleNamespace()
    assert isinstance(e.llm.__func__(e, __import__("fake_llm").FakeLLM()), StepGuardLLM)


def test_engine_transitions_log_call_id_flow_step_event(clock, caplog, monkeypatch):
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    monkeypatch.setattr(flow_direct, "tracer", provider.get_tracer("test"))

    async def go():
        e, c = engine(events=[d("lost_card", seq=1)])
        with caplog.at_level(logging.INFO):
            await e.start()
            await e.deliver("timeout")
            await e.observed(d("freeze_confirm", seq=2, deadline_in=100.0))
            await e.hold("graph_mismatch")
        await e.aclose()
    asyncio.run(go())
    spans = [s for s in exporter.get_finished_spans() if s.name == "flow.transition"]
    assert [s.attributes["synapse.flow.via"] for s in spans] == ["start", "deliver", "observed", "hold"]
    for s in spans:
        assert s.attributes["langfuse.session.id"] == CALL and s.attributes["synapse.flow"] == "lost_card_line@v002"
    assert [(s.attributes["synapse.flow.step"], s.attributes["synapse.flow.event"]) for s in spans] == [
        ("front", "start"), ("lost_card", "timeout"), ("freeze_confirm", "observed"), ("freeze_confirm", "graph_mismatch")]
    logged = [r.getMessage() for r in caplog.records if " flow " in r.getMessage() and "event" in r.getMessage()]
    assert len(logged) == 4 and all(f"call {CALL}:" in m and "lost_card_line@v002" in m for m in logged)
    assert "step lost_card event timeout via deliver" in logged[1]


def test_the_engines_model_path_makes_no_call_to_call_state(clock):
    from fake_llm import FakeLLM
    from livekit.agents import llm as lk

    async def go():
        e, c = engine()
        await e.start()
        await tick()
        before = list(c.calls)
        ctx = lk.ChatContext.empty()
        ctx.add_message(role="user", content="hi")
        async with e.llm(FakeLLM()).chat(chat_ctx=ctx, tools=[]) as stream:
            async for _ in stream:
                pass
        await tick(20)
        assert c.calls == before
        await e.aclose()
    asyncio.run(go())


def gated(c):
    """flow_event parks until the returned event is set: two posts are in flight at once."""
    gate, post = asyncio.Event(), c.flow_event

    async def parked(event, from_step, seq, **kw):
        await gate.wait()
        return await post(event, from_step, seq)
    c.flow_event = parked
    return gate


def test_a_response_at_a_position_already_taken_is_not_realised_again(clock):
    """The timer's timeout and a second post of it (an away close, a turn's answer) both come back at the same end step:
    call-state answers the repeat with the position the first made. LAPSE once, one end."""
    async def go():
        e, c = engine(events=[d("bye", seq=1), d("bye", seq=1)])
        await e.start()
        gate = gated(c)
        both = asyncio.gather(e.deliver("timeout"), e.deliver("timeout"))
        await tick()
        gate.set()
        await both
        await tick()
        assert e.session.said == [lines.LAPSE] and e.session.shut == [{"drain": True}]
        await e.aclose()
    asyncio.run(go())


def test_a_response_that_lands_after_a_fault_handoff_is_adopted_never_realised(clock):
    """Errors go to a person: an end step answered after halt() neither speaks, notes an end nor shuts the session."""
    async def go():
        e, c = engine(events=[d("bye", seq=1)])
        await e.start()
        gate = gated(c)
        t = asyncio.create_task(e.deliver("timeout"))
        await tick()
        e.halt()
        gate.set()
        await t
        await tick()
        assert e.session.said == [] and e.session.shut == [] and e.session.userdata.end_reason == ""
        assert e.view.step == "bye" and e._timer is None
        await e.aclose()
    asyncio.run(go())


def test_a_transition_limit_answer_after_a_fault_handoff_says_no_trouble_line(clock):
    async def go():
        e, c = engine(events=[{"refused": "too_many_transitions", "status": 409}])
        await e.start()
        gate = gated(c)
        t = asyncio.create_task(e.deliver("timeout"))
        await tick()
        e.halt()
        gate.set()
        await t
        assert e.session.said == [] and e.holds == 0
        await e.aclose()
    asyncio.run(go())


def test_an_event_waiting_on_a_reply_report_is_not_posted_after_a_fault_handoff(clock):
    async def go():
        e, c = engine(events=[d("bye", seq=1)])
        await e.start()
        e._outstanding = asyncio.Event()
        t = asyncio.create_task(e.deliver("timeout"))
        await tick()
        e.halt()
        e._outstanding.set()
        await t
        assert [x for x in c.calls if x[0] == "event"] == [] and e.session.said == [] and e.session.shut == []
        await e.aclose()
    asyncio.run(go())


def test_a_second_hold_cancelled_while_its_report_waits_still_hands_the_call_to_a_person(clock):
    """The hold runs on the timer's task; a move re-arms the timer (cancelling that task) while hold_limit is reported."""
    async def go():
        e, c = engine()
        await e.start()
        e.session.userdata.engine = e
        gate = asyncio.Event()

        async def flow_hold(reason):
            await gate.wait()
        c.flow_hold = flow_hold
        e.holds = 1
        e._timer = t = asyncio.create_task(e.hold("graph_mismatch"))
        await tick()
        e._arm(e.view)
        await asyncio.wait([t])
        assert t.cancelled() and e.session.userdata.fault is not None and e._stopped
        gate.set()
        await e.aclose()
    asyncio.run(go())


def test_a_hand_back_resumes_the_flow_from_call_states_position(clock):
    """A person handed the faulted call back: call-state's position now (the person may have moved it) is realised, the
    timer re-armed to its deadline and the step guard reads it; events are posted again."""
    async def go():
        e, c = engine(events=[d("bye", seq=4)])
        await e.start()
        e.session.userdata.engine = e
        await tick()
        e.halt()
        c.flow = d("lost_card", seq=3, deadline_in=90.0)
        await e.resume()
        await tick()
        assert not e._stopped and (e.view.step, e.view.seq) == ("lost_card", 3) and clock.delays[-1] == 90.0
        assert e.session.agent.label == "lost_card"
        await e.deliver("timeout")
        assert ("event", "timeout", "lost_card", 3) in c.calls
        await e.aclose()
    asyncio.run(go())


def test_after_a_hand_back_a_flow_that_faults_again_goes_straight_to_a_person(clock):
    """The hold count is kept across a hand-back: a flow that faulted by hold_limit hands the call over again at its next
    hold, with no second trouble line. The call is never ended for it."""
    async def go():
        e, c = engine()
        await e.start()
        deps = e.session.userdata
        deps.engine = e
        await e.hold("graph_mismatch")
        await e.hold("graph_mismatch")
        await asyncio.wait([deps.fault.retry])
        deps.fault = None
        await e.resume()
        n = len(e.session.said)
        await e.hold("graph_mismatch")
        assert lines.MODEL_TROUBLE not in e.session.said[n:] and lines.FAULT_HANDOFF in e.session.said[n:]
        assert deps.fault is not None and e._stopped and e.session.shut == []
        await e.aclose()
    asyncio.run(go())


def test_resume_never_wakes_a_stale_or_closed_engine_and_a_failed_read_goes_to_a_person(clock):
    async def go():
        e, c = engine(events=[{"refused": "bad token", "status": 403}])
        await e.start()
        await e.deliver("timeout")
        reads = len(c.calls)
        await e.resume()
        assert e._stopped and len(c.calls) == reads
        await e.aclose()
        e2, c2 = engine()
        await e2.start()
        e2.session.userdata.engine = e2
        e2.halt()

        async def down():
            raise httpx.ConnectError("down")
        c2.get_flow = down
        await e2.resume()
        assert e2._stopped and e2.session.userdata.fault is not None and e2.session.said == [lines.FAULT_HANDOFF]
        await e2.aclose()
    asyncio.run(go())


def test_a_halted_engines_realiser_realises_nothing(tmp_path):
    """A LangGraph run queued before halt() reaches the realiser after it: an end step is not realised."""
    h = harness(tmp_path, start=lambda **k: FrontDoor(step=DOC.steps["front"], **k))
    calls = []
    h.session.shutdown = lambda **kw: calls.append(kw)
    r = realiser()
    r.engine._stopped = True
    h.runner.run(r.enter(pv("bye"), h.session))
    assert calls == []


def test_a_hold_count_starts_again_on_a_new_step_and_a_flapping_call_still_reaches_a_person(clock):
    async def go():
        e, c = engine(flow=d(seq=0, effects_done=False))
        await e.start()
        await e.hold("event_refused")
        await e._take(pv("lost_card", seq=1))
        assert e.holds == 0 and e.total_holds == 1
        await e.hold("event_refused")
        assert e.session.said.count(lines.MODEL_TROUBLE) == 2 and e.session.userdata.fault is None
        steps = ["front", "lost_card", "front"]
        for seq, step in enumerate(steps, start=2):
            await e._take(pv(step, seq=seq))
            await e.hold("event_refused")
        await tick()
        assert e.total_holds == flow_direct.HOLD_CALL_LIMIT + 1 and e.session.userdata.fault is not None
        await e.aclose()
    asyncio.run(go())


def test_no_answer_to_an_offer_of_a_person_asks_again_then_queues_a_person(clock):
    """Call-state holds the step's timeout while an offer of a person is unanswered: the first lapse says the offer again
    under a fresh window, the next queues the caller (trigger flow_step); nothing ends the call."""
    from synapse.workers.escalation_lines import escalation_line

    async def go():
        e, c = engine(events=[{"refused": "offer_pending", "status": 409}, {"refused": "offer_lapsed", "status": 409}])
        c.flow = d(deadline_in=7.0)
        await e.start()
        await tick()
        c.flow = d(deadline_in=30.0)
        v = await e.deliver("timeout")
        await tick()
        assert v.step == "front" and e.offer_held and e.session.said == [lines.HUMAN_OFFER] and clock.delays == [7.0, 30.0]
        assert e.session.userdata.client.calls == []
        await e.deliver("timeout")
        assert e.offer_held and e.session.userdata.client.calls == [("flow_step", "flow")]
        assert e.session.said == [lines.HUMAN_OFFER, escalation_line("queued")] and not e.session.shut
        await e.aclose()
    asyncio.run(go())


def test_no_answer_twice_with_nobody_to_come_is_the_fault_handoff_not_an_end(clock):
    async def go():
        e, c = engine(events=[{"refused": "offer_lapsed", "status": 409}])
        session = e.session
        session.userdata.staff = None  # no team: the fault handoff says so and the call stays open
        async def nobody(trigger, reason, attachment=None):
            return {"eid": "e1", "state": "unstaffed", "mode": "active", "directives": [{"seq": 1, "key": "nobody"}]}
        session.userdata.client.escalate = nobody
        await e.start()
        await e.deliver("timeout")
        assert session.userdata.fault is not None and session.said[-1] == lines.FAULT_NO_TEAM and not session.shut
        await e.aclose()
    asyncio.run(go())


def test_the_flow_hears_of_an_offer_of_a_person_only_once_it_was_played(clock):
    """A reply cut off before the offer code said is no offer heard: a caller turn after it answers nothing."""
    async def go():
        e, c = engine()
        await e.start()
        deps = e.session.userdata
        deps.offer_said = True
        e.spoken(SimpleNamespace(text_content="I found your order. Would", interrupted=True))
        await tick()
        assert deps.offer_said
        e.spoken(SimpleNamespace(text_content=f"I found your order. {lines.HUMAN_OFFER}", interrupted=False))
        await tick()
        assert not deps.offer_said and [x[4] for x in c.calls if x[0] == "spoken"] == [False, True]
        await e.aclose()
    asyncio.run(go())
