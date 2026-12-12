"""Task 10b-1: the LangGraph engine. Call-state decides every move; the graph replays it and checks it. A scripted
call-state (the DirectEngine's fake) for the mismatch and replay cases, the real call-state app in process for the freeze."""
import asyncio
import logging

import httpx
import pytest

pytest.importorskip("langgraph")
from flow_registry_fixtures import v002_flows
from session_harness import BASE, FakeDispatcher
from test_worker_flow_engine import CALL, DOC, FakeClient, FakeSession, clock, d, tick  # noqa: F401 (clock is a fixture)

from synapse.callstate.app import create_app
from synapse.workers import agent as worker_agent
from synapse.workers import flow_direct, lines
from synapse.workers.common import CallStateClient
from synapse.workers.flow_engine import make_engine
from seed_agents import FrontDoor
from synapse.workers.flow_langgraph import LangGraphEngine


def P(*pairs):
    """A call-state path: (step, event) pairs; an event "spoken" is a count entry."""
    return [{"step": s, "event": e, "at": 1, **({"interrupted": False, "chars": 3} if e == "spoken" else {})}
            for s, e in pairs]


class Rec:
    """The realiser as the engine sees it: records every step it is asked to realise."""
    first_agent = None
    listening = False

    def __init__(self):
        self.entered, self.engine, self.background = [], None, set()

    async def enter(self, view, session, *, first=False):
        self.entered.append((view.step, first))

    async def started(self, session):
        pass


def lg(client=None, **kw):
    c = client or FakeClient(**kw)
    r = Rec()
    e = LangGraphEngine(c, FakeSession(FrontDoor(step=DOC.steps["front"])), r)
    visited, orig = [], e._effect

    async def spy(sid, state):
        visited.append(sid)
        return await orig(sid, state)
    e._effect = spy
    return e, c, r, visited


async def at(e):
    return (await e._lg.aget_state(e._cfg)).next


def events_posted(c):
    return [x for x in c.calls if x[0] == "event"]


# --- mismatch

def test_graph_next_step_mismatch_holds(clock):
    async def go():
        e, c, r, visited = lg(events=[d("lost_card", seq=1, path=P(("lost_card", "timeout")))])  # the graph says bye
        await e.start()
        await e.deliver("timeout")
        assert e.holds == 1 and e.session.said == [lines.MODEL_TROUBLE]
        assert visited == ["bye"]
        await e.aclose()
    asyncio.run(go())


def test_mismatch_holds_step_speaks_model_trouble_and_logs_hold_code(clock, caplog):
    async def go():
        e, c, r, _ = lg(events=[d("lost_card", seq=1, path=P(("lost_card", "timeout")))])
        await e.start()
        with caplog.at_level(logging.WARNING):
            await e.deliver("timeout")
        assert e.session.said == [lines.MODEL_TROUBLE] and e.session.shut == []
        assert any("graph_mismatch" in m and CALL in m for m in (r.getMessage() for r in caplog.records))
        await e.aclose()
    asyncio.run(go())


def test_second_mismatch_hands_the_call_to_a_person(clock):
    async def go():
        e, c, r, _ = lg(events=[d("lost_card", seq=1, path=P(("lost_card", "timeout"))),
                               d("front", seq=2, path=P(("front", "timeout")))])
        await e.start()
        await e.deliver("timeout")
        await e.deliver("timeout")
        assert e.session.said[:2] == [lines.MODEL_TROUBLE, lines.FAULT_HANDOFF] and e.session.shut == []  # never ended for a fault
        await e.aclose()
    asyncio.run(go())


def test_mismatch_adopts_callstate_position_and_never_moves_it_back(clock):
    async def go():
        e, c, r, visited = lg(events=[d("lost_card", seq=1, path=P(("lost_card", "timeout")))])
        await e.start()
        await e.deliver("timeout")
        assert (e.view.step, e.view.seq) == ("lost_card", 1) and await at(e) == ("lost_card__wait",)
        assert r.entered[-1] == ("lost_card", False) and len(events_posted(c)) == 1  # nothing posted back
        await e.observed(d("freeze_confirm", seq=2, deadline_in=100.0, path=P(("freeze_confirm", "confirm_request_freeze"))))
        assert e.total_holds == 1 and e.holds == 0 and await at(e) == ("freeze_confirm__wait",)  # the graph goes on from the adopted step
        await e.aclose()
    asyncio.run(go())


def test_a_call_state_move_the_graph_refuses_is_a_mismatch(clock):
    async def go():
        e, c, r, _ = lg()
        await e.start()  # front: the graph has no `no` edge here
        await e.observed(d("lost_card", seq=1, path=P(("lost_card", "no"))))
        assert e.holds == 1 and (e.view.step, await at(e)) == ("lost_card", ("lost_card__wait",))
        await e.aclose()
    asyncio.run(go())


def test_a_hand_back_realises_call_states_step_again_through_a_resync(clock):
    """The position the graph already holds is realised again after a hand-back (a halted run may have skipped it)."""
    async def go():
        e, c, r, _ = lg()
        await e.start()
        e.halt()
        await e.resume()
        assert r.entered[-1] == ("front", False) and not e._stopped and await at(e) == ("front__wait",)
        await e.aclose()
    asyncio.run(go())


# --- repeat, replay, resync

def test_event_repeat_is_noop_through_the_graph(clock):
    async def go():
        moved = d("lost_card", seq=3, path=P(("lost_card", "no")))
        e, c, r, visited = lg(flow=d("freeze_confirm", seq=2, deadline_in=100.0), events=[moved, moved])
        await e.start()
        await e.deliver("no")
        await e.deliver("no")  # call-state answers the repeat with the position it already holds
        assert visited == ["lost_card"] and r.entered == [("freeze_confirm", True), ("lost_card", False)]
        await e.aclose()
    asyncio.run(go())


def test_observed_replays_path_entries_in_order(clock):
    async def go():
        e, c, r, visited = lg(flow=d("lost_card", seq=2))
        await e.start()
        path = P(("front", "start"), ("freeze_confirm", "confirm_request_freeze"), ("lost_card", "spoken"), ("lost_card", "no"))
        await e.observed(d("lost_card", seq=4, path=path))
        assert visited == ["freeze_confirm", "lost_card"] and e.holds == 0 and await at(e) == ("lost_card__wait",)
        await e.aclose()
    asyncio.run(go())


def test_observed_resyncs_when_seq_jumped_past_the_path(clock):
    async def go():
        e, c, r, visited = lg(flow=d("lost_card", seq=2))
        await e.start()
        await e.observed(d("freeze_confirm", seq=60, deadline_in=100.0, path=P(("freeze_confirm", "confirm_request_freeze"))))
        assert e.holds == 0 and e.session.said == [] and visited == []  # effects_done: only waits
        assert await at(e) == ("freeze_confirm__wait",) and r.entered[-1] == ("freeze_confirm", False)
        await e.observed(d("lost_card", seq=61, path=P(("freeze_confirm", "x"), ("lost_card", "no"))))
        assert e.holds == 0 and await at(e) == ("lost_card__wait",)
        await e.aclose()
    asyncio.run(go())


def test_multi_move_replay_runs_one_realiser_effect(clock):
    async def go():
        e, c, r, visited = lg(flow=d("lost_card", seq=2))
        await e.start()
        await e.observed(d("lost_card", seq=4, path=P(("freeze_confirm", "confirm_request_freeze"), ("lost_card", "no"))))
        assert visited == ["freeze_confirm", "lost_card"] and r.entered == [("lost_card", True), ("lost_card", False)]
        await e.aclose()
    asyncio.run(go())


# --- the action step stalls the graph

def test_action_step_stall_waits_for_the_settled_event(clock):
    async def go():
        e, c, r, visited = lg(flow=d("freeze_confirm", seq=2, deadline_in=100.0))
        await e.start()
        await e.observed(d("freeze", seq=3, deadline_in=30.0, path=P(("freeze", "yes"))))
        assert await at(e) == ("freeze_confirm__wait",) and visited == [] and r.entered[-1] == ("freeze", False)
        await e.observed(d("lost_card", seq=4, path=P(("freeze", "yes"), ("lost_card", "ok"))))
        assert visited == ["freeze", "lost_card"] and await at(e) == ("lost_card__wait",) and e.holds == 0
        assert [s for s, _ in r.entered] == ["freeze_confirm", "freeze", "lost_card"]
        await e.aclose()
    asyncio.run(go())


def test_resync_into_an_action_step_waits_at_the_confirm_step(clock):
    async def go():
        e, c, r, visited = lg(flow=d("freeze", seq=3, deadline_in=30.0, path=P(("freeze", "yes"))))
        await e.start()
        assert await at(e) == ("freeze_confirm__wait",) and visited == []
        await e.observed(d("lost_card", seq=4, path=P(("freeze", "yes"), ("lost_card", "refused"))))
        assert e.holds == 0 and visited == ["freeze", "lost_card"]
        await e.aclose()
    asyncio.run(go())


class Clk:
    t = 1000.0

    def __call__(self):
        return self.t


class Real:
    """The real call-state in process, on v002, with a worker client and the engine under test."""
    def __init__(self, tmp_path):
        self.clk = Clk()
        self.app = create_app(dispatcher=FakeDispatcher(), audit_path=str(tmp_path / "audit.jsonl"), clock=self.clk,
                              flows_root=v002_flows(tmp_path))
        transport = httpx.ASGITransport(app=self.app)
        self.http = httpx.AsyncClient(transport=transport, base_url=BASE, headers={"Origin": BASE})

    async def open(self):
        call = (await self.http.post("/calls")).json()
        self.id = call["call_id"]
        self.auth = {"Authorization": f"Bearer {self.app.state.calls[self.id]['worker_token']}",
                     "X-Caller-Sid": "PA_first"}  # int-3: worker requests carry the caller's sid once it has joined
        await self.http.post(f"/calls/{self.id}/caller_joined", json={"sid": "PA_first"}, headers=self.auth)
        await self.http.post(f"/calls/{self.id}/verify", headers={"X-Keypad-Token": call["keypad_token"]},
                             json={"customer_id": "C1001", "pin": "4821", "card_last4": "1111"})
        client = CallStateClient(self.id, self.app.state.calls[self.id]["worker_token"], agent="front_door",
                                 base_url=BASE, transport=httpx.ASGITransport(app=self.app))
        client.caller_sid = "PA_first"
        r = Rec()
        self.engine = LangGraphEngine(client, FakeSession(FrontDoor(step=DOC.steps["front"])), r)
        self.rec, self.visited, orig = r, [], self.engine._effect

        async def spy(sid, state):
            self.visited.append(sid)
            return await orig(sid, state)
        self.engine._effect = spy
        await self.engine.start()

    async def act(self, name, card="card-1"):
        r = await self.http.post(f"/calls/{self.id}/action/{name}?flow=true", json={"card": card}, headers=self.auth)
        if r.status_code == 200:
            await self.engine.observed(r.json()["flow"])
        return r

    async def to_action_step(self):
        await self.open()
        await self.http.post(f"/calls/{self.id}/handoff", json={"to": "lost_card"}, headers=self.auth)
        r = await self.http.post(f"/calls/{self.id}/joined?flow=true", json={"agent": "lost_card"}, headers=self.auth)
        await self.engine.observed(r.json()["flow"])
        await self.act("request_freeze")
        await self.act("confirm_freeze")
        assert self.engine.view.step == "freeze" and await at(self.engine) == ("freeze_confirm__wait",)

    def finish(self, step="lost_card"):
        e = self.engine
        assert (e.view.step, e.holds, e.session.said) == (step, 0, [])
        return e.aclose()


def test_freeze_ok_replays_yes_then_ok(clock, tmp_path):
    async def go():
        w = Real(tmp_path)
        await w.to_action_step()
        assert w.visited == ["front", "lost_card", "freeze_confirm"]  # the yes is not replayed yet
        assert (await w.act("freeze_card")).status_code == 200
        assert w.visited[-2:] == ["freeze", "lost_card"] and await at(w.engine) == ("lost_card__wait",)
        assert [s for s, _ in w.rec.entered] == ["front", "lost_card", "freeze_confirm", "freeze", "lost_card"]
        await w.finish()
    asyncio.run(go())


def test_freeze_refused_and_expiry_error_replay(clock, tmp_path):
    async def go():
        w = Real(tmp_path)  # a refused run
        await w.to_action_step()
        w.app.state.calls[w.id]["pending"]["confirmed_at"] -= 10_000  # the yes went stale: freeze_card is refused
        assert (await w.act("freeze_card")).status_code == 403
        r = await w.engine.client.get_flow()
        await w.engine.observed(r)
        assert w.visited[-2:] == ["freeze", "lost_card"] and await at(w.engine) == ("lost_card__wait",)
        await w.finish()
        w = Real(tmp_path)  # an action step that is never run: call-state's clock settles it as `error`
        await w.to_action_step()
        w.clk.t += 31
        await w.engine.observed(await w.engine.client.get_flow())
        assert w.visited[-2:] == ["freeze", "lost_card"] and await at(w.engine) == ("lost_card__wait",)
        await w.finish()
    asyncio.run(go())


# --- one driver

def test_graph_is_driven_by_one_task_not_the_caller_task(clock):
    async def go():
        e, c, r, visited = lg(flow=d("freeze_confirm", seq=2, deadline_in=100.0), events=[d("lost_card", seq=3, path=P(("lost_card", "no")))])
        gate, started, ran = asyncio.Event(), asyncio.Event(), []
        orig = e._effect

        async def slow(sid, state):
            started.set()
            await gate.wait()
            ran.append((sid, asyncio.current_task()))
            return await orig(sid, state)
        e._effect = slow
        await e.start()
        caller = asyncio.create_task(e.deliver("no"))
        await started.wait()
        caller.cancel()
        await asyncio.gather(caller, return_exceptions=True)
        gate.set()
        await tick(20)
        assert caller.cancelled() and [s for s, _ in ran] == ["lost_card"]
        assert ran[0][1] is not caller and await at(e) == ("lost_card__wait",)
        await e.aclose()
        await tick()
        assert e._driver.done()
    asyncio.run(go())


# --- entering at a recorded step

def test_resume_after_start_at_a_recorded_step(clock):
    async def go():
        e, c, r, visited = lg(flow=d("lost_card", seq=2, effects_done=False))
        await e.start()
        assert visited == ["lost_card"] and r.entered == [("lost_card", True)] and await at(e) == ("lost_card__wait",)
        await e.aclose()
        e, c, r, visited = lg(flow=d("lost_card", seq=2, effects_done=True))
        await e.start()
        assert visited == [] and r.entered == [("lost_card", True)] and await at(e) == ("lost_card__wait",)
        await e.observed(d("freeze_confirm", seq=3, deadline_in=100.0, path=P(("freeze_confirm", "confirm_request_freeze"))))
        assert visited == ["freeze_confirm"] and await at(e) == ("freeze_confirm__wait",)  # a resume still works
        await e.aclose()
    asyncio.run(go())


# --- the factory and the worker

def test_langgraph_engine_accepted_by_make_engine():
    assert isinstance(make_engine("langgraph", client=FakeClient()), LangGraphEngine)
    assert isinstance(make_engine("direct", client=FakeClient()), flow_direct.DirectEngine)


def test_unknown_engine_still_exits(monkeypatch):
    with pytest.raises(SystemExit):
        make_engine("nope")
    monkeypatch.setenv("FLOW_ENGINE", "nope")
    with pytest.raises(SystemExit) as e:
        worker_agent.main()
    assert "FLOW_ENGINE" in str(e.value)


def test_main_accepts_the_langgraph_engine(monkeypatch):
    monkeypatch.setenv("FLOW_ENGINE", "langgraph")
    monkeypatch.setattr(worker_agent, "refuse_dev_mode", lambda *a: None)

    def went_on():
        raise RuntimeError("start-up went on")
    monkeypatch.setattr(worker_agent, "stt_model", went_on)
    with pytest.raises(RuntimeError, match="went on"):
        worker_agent.main()


# --- traceability and the hold codes

def test_langgraph_engine_logs_call_id_flow_step_event(clock, caplog, monkeypatch):
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    monkeypatch.setattr(flow_direct, "tracer", provider.get_tracer("test"))

    async def go():
        e, c, r, _ = lg(events=[d("lost_card", seq=1, path=P(("lost_card", "handoff_lost_card")))])
        with caplog.at_level(logging.INFO):
            await e.start()
            await e.observed(d("lost_card", seq=1, path=P(("lost_card", "handoff_lost_card"))))
        await e.aclose()
    asyncio.run(go())
    spans = [s for s in exporter.get_finished_spans() if s.name == "flow.transition"]
    graph = [s for s in spans if s.attributes["synapse.flow.via"] == "graph"]
    assert [(s.attributes["synapse.flow.step"], s.attributes["synapse.flow.event"]) for s in graph] == [
        ("lost_card", "handoff_lost_card")]
    for s in graph:
        assert s.attributes["langfuse.session.id"] == CALL and s.attributes["synapse.flow"] == "lost_card_line@v002"
    logged = [m for m in (r.getMessage() for r in caplog.records) if "via graph" in m]
    assert len(logged) == 1 and f"call {CALL}:" in logged[0] and "lost_card_line@v002" in logged[0]
    assert "step lost_card event handoff_lost_card via graph" in logged[0]


def test_hold_codes_for_refused_event_transition_limit_and_second_hold(clock, caplog):
    async def go():
        e, c, r, _ = lg(events=[{"refused": "too_many_transitions", "status": 409}])  # "yes" is refused locally
        await e.start()
        with caplog.at_level(logging.WARNING):
            await e.deliver("yes")
            assert e.session.said == []  # a refused event only logs its code
            await e.deliver("timeout")
            assert e.holds == 1 and e.session.said == [lines.MODEL_TROUBLE]
            await e.hold("graph_mismatch")
        msgs = [r.getMessage() for r in caplog.records]
        for code in ("event_refused", "transition_limit", "hold_limit"):
            assert any(code in m and CALL in m for m in msgs), code
        await e.aclose()
    asyncio.run(go())


# --- holds reported to call-state (client.flow_hold)

class HoldClient(FakeClient):
    def __init__(self, result=True, **kw):
        super().__init__(**kw)
        self.holds, self.result = [], result

    async def flow_hold(self, reason):
        self.holds.append((reason, len(self.calls)))
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


def _engine(kind, client):
    if kind == "direct":
        return flow_direct.DirectEngine(client, FakeSession(FrontDoor(step=DOC.steps["front"])), None)
    return LangGraphEngine(client, FakeSession(FrontDoor(step=DOC.steps["front"])), Rec())


@pytest.mark.parametrize("kind", ["direct", "langgraph"])
def test_the_code_posted_equals_the_reason_for_each_of_the_five_codes(clock, kind):
    async def go():
        c = HoldClient(events=[{"refused": "not a worker event", "status": 403}])
        e = _engine(kind, c)
        await e.start()
        await e.deliver("yes")  # event_refused
        await e.hold("graph_mismatch")
        await e.hold("agent_mismatch")  # the second hold: hold_limit follows
        await tick(10)
        assert [r for r, _ in c.holds] == ["event_refused", "graph_mismatch", "agent_mismatch", "hold_limit"]
        await e.aclose()
        c = HoldClient(events=[{"refused": "too_many_transitions", "status": 409}])
        e = _engine(kind, c)
        await e.start()
        await e.deliver("timeout")
        await tick(10)
        assert [r for r, _ in c.holds] == ["transition_limit"]
        await e.aclose()
    asyncio.run(go())


@pytest.mark.parametrize("kind", ["direct", "langgraph"])
@pytest.mark.parametrize("result", [False, RuntimeError("down")])
def test_a_flow_hold_that_fails_leaves_the_call_going(clock, kind, result):
    async def go():
        c = HoldClient(result=result)
        e = _engine(kind, c)
        await e.start()
        await e.hold("graph_mismatch")
        await tick(10)
        assert c.holds and e.session.said == [lines.MODEL_TROUBLE] and e.session.shut == []
        await e.aclose()
    asyncio.run(go())


@pytest.mark.parametrize("kind", ["direct", "langgraph"])
def test_second_hold_sends_hold_limit_then_hands_over(clock, kind):
    async def go():
        c = HoldClient()
        e = _engine(kind, c)
        order = []
        await e.start()
        orig = e.session.say
        e.session.say = lambda t, **kw: (order.append(("say", t)), orig(t, **kw))[1]
        flow_hold = c.flow_hold

        async def spy(reason):
            order.append(("hold", reason))
            return await flow_hold(reason)
        c.flow_hold = spy
        await e.hold("graph_mismatch")
        await e.hold("graph_mismatch")
        assert order[-2:] == [("hold", "hold_limit"), ("say", lines.FAULT_HANDOFF)] and e.session.shut == []
        await e.aclose()
    asyncio.run(go())


def test_a_client_without_flow_hold_is_fine(clock):
    async def go():
        e = _engine("direct", FakeClient())
        await e.start()
        await e.hold("graph_mismatch")
        await tick(10)
        assert e.session.said == [lines.MODEL_TROUBLE]
        await e.aclose()
    asyncio.run(go())


# --- the legacy confirm-outcome post (no engine)

def test_legacy_confirm_outcome_is_posted_only_while_a_confirm_step_is_shown():
    from synapse.workers.flow_engine import confirm_over_without_engine

    class C(FakeClient):
        pass

    async def go(step, seq):
        c = C(flow=d(step, seq=seq), events=[d("lost_card", seq=seq + 1)])
        await confirm_over_without_engine(c, "no")
        return events_posted(c)
    assert asyncio.run(go("freeze_confirm", 2)) == [("event", "no", "freeze_confirm", 2)]
    assert asyncio.run(go("lost_card", 2)) == []  # an agent step, an action step: nothing is posted
    assert asyncio.run(go("freeze", 3)) == []


def test_turn_and_spoken_posts_run_on_the_langgraph_engine(clock):
    async def go():
        e, c, r, _ = lg()
        await e.start()
        e.turn_completed()
        await tick(20)
        assert ("turn_start",) in c.calls and ("turn_done",) in c.calls
        await e.aclose()
    asyncio.run(go())


# --- flow-engine-followups-r

def test_unset_flow_engine_gives_the_langgraph_engine(monkeypatch):
    monkeypatch.delenv("FLOW_ENGINE", raising=False)
    e = make_engine(None, client=FakeClient())
    assert type(e) is LangGraphEngine


def test_main_refuses_a_foreign_base_url_under_langgraph(monkeypatch):
    from synapse.providers import factory
    monkeypatch.setenv("FLOW_ENGINE", "langgraph")
    monkeypatch.setattr(worker_agent, "refuse_dev_mode", lambda *a: None)

    def foreign():
        raise SystemExit("foreign base url")
    monkeypatch.setattr(factory, "refuse_foreign_anthropic_base_url", foreign)
    with pytest.raises(SystemExit, match="foreign base url"):
        worker_agent.main()


def test_a_failed_later_run_holds_and_is_audible(clock, monkeypatch):
    async def go():
        e, c, r, _ = lg(events=[d("lost_card", seq=1, path=P(("lost_card", "timeout")))])
        await e.start()

        async def boom(job):
            raise RuntimeError("graph broke")
        monkeypatch.setattr(e, "_replay", boom)
        await e.deliver("timeout")
        assert e.holds == 1 and e.session.said == [lines.MODEL_TROUBLE]
        await e.aclose()
    asyncio.run(go())


@pytest.mark.parametrize("kind", ["action", "confirm"])
def test_action_and_confirm_steps_offer_no_tools_even_when_the_node_lists_some(kind):
    from synapse.workers.flow_engine import PositionView
    v = PositionView(flow="f", version="v", sha256="a" * 64, step="s", type=kind, deadline_in=None, turns=0,
                     effects_done=False, seq=1, tools=("list_cards",))
    assert v.tool_names == frozenset()


@pytest.fixture
def graph_trail(monkeypatch, tmp_path):
    """The flow.graph spans as (move, step, event) through the masking exporter, and the worker's audit rows (JSONL sink)."""
    import json
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
    from synapse.tracing import MaskingExporter
    from synapse.workers.connector_tools import audit_pool
    mem, provider = InMemorySpanExporter(), TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(MaskingExporter(mem)))
    monkeypatch.setattr(flow_direct, "tracer", provider.get_tracer("test"))
    monkeypatch.setenv("TOOLS_AUDIT_JSONL", "1")
    monkeypatch.setenv("TOOLS_AUDIT_FILE", str(tmp_path / "a.jsonl"))
    spans = lambda: [s.attributes for s in mem.get_finished_spans() if s.name == "flow.graph"]  # noqa: E731
    def rows():
        audit_pool().submit(lambda: None).result()  # the rows are written on the audit thread, in order: wait for the queue
        f = tmp_path / "a.jsonl"
        return [(r["action"], r["reason"]) for r in map(json.loads, f.read_text().splitlines())] if f.exists() else []
    return spans, rows


def test_graph_resume_and_pause_are_spans_and_no_audit_row(clock, graph_trail):
    spans, rows = graph_trail

    async def go():
        e, c, r, _ = lg()
        await e.start()
        await e.observed(d("lost_card", seq=1, path=P(("lost_card", "handoff_lost_card"))))
        await e.aclose()
    asyncio.run(go())
    got = [(a["synapse.flow.graph"], a.get("synapse.flow.step"), a.get("synapse.flow.event")) for a in spans()]
    assert got == [("resync", "front", None), ("pause", "front", None), ("resume", None, "handoff_lost_card"),
                   ("pause", "lost_card", None)]
    assert all(a["synapse.flow.engine"] == "langgraph" and a["langfuse.session.id"] == CALL for a in spans())
    assert rows() == []


def test_a_mismatch_is_a_span_and_a_worker_row_beside_the_hold(clock, graph_trail):
    spans, rows = graph_trail

    async def go():
        e, c, r, _ = lg(events=[d("lost_card", seq=1, path=P(("lost_card", "timeout")))])  # the graph says bye
        await e.start()
        await e.deliver("timeout")
        assert e.holds == 1
        await e.aclose()
    asyncio.run(go())
    assert "mismatch" in [a["synapse.flow.graph"] for a in spans()]
    assert rows() == [("flow.graph", "graph_mismatch")]


def test_a_failed_graph_run_is_told_apart_from_a_mismatch(clock, graph_trail):
    spans, rows = graph_trail

    async def go():
        e, c, r, _ = lg()
        await e.start()

        async def broken(*a, **kw):
            raise RuntimeError("caller words never reach a span")
        e._lg.ainvoke = broken
        await e.observed(d("lost_card", seq=1, path=P(("lost_card", "handoff_lost_card"))))
        assert e.holds == 1 and e.session.said == [lines.MODEL_TROUBLE]  # the call goes on: trouble line, then a person
        await e.aclose()
    asyncio.run(go())
    (failed,) = [a for a in spans() if a["synapse.flow.graph"] == "failed"]
    assert failed["error.type"] == "RuntimeError" and "caller words" not in repr(dict(failed))
    assert rows() == [("flow.graph", "graph_failed")]


# --- a call call-state runs on its own graph (FLOW_EXEC=graph): the worker follows its position, one decision only

def test_a_call_hosted_on_call_states_graph_builds_no_worker_graph_and_never_holds(clock):
    async def go():
        flow = d("front", exec="graph")
        # call-state's graph took `timeout` from lost_card to bye: the worker's own graph would have disagreed and held
        e, c, r, visited = lg(flow=flow, events=[d("lost_card", seq=1, exec="graph", path=P(("lost_card", "timeout")))])
        await e.start()
        assert e._lg is None and e._jobs is None and visited == []
        await e.deliver("timeout")
        assert e.holds == 0 and e.view.step == "lost_card" and [s for s, _ in r.entered] == ["front", "lost_card"]
        assert events_posted(c) == [("event", "timeout", "front", 0)]  # one post: call-state decided, nothing replayed
        await e.aclose()
    asyncio.run(go())


def test_a_view_of_another_pinned_flow_reads_its_graph_again(clock):
    """A call step handed the call to the next flow: the view's sha256 changes and the step bodies come from that flow."""
    async def go():
        flow = d("front", exec="graph")
        e, c, r, _ = lg(flow=flow, events=[d("lost_card", seq=1, exec="graph", sha256="f" * 64)])
        await e.start()
        reads = c.graph_reads
        c.flow = d("lost_card", seq=1, exec="graph", sha256="f" * 64)  # what flow/graph's position now says
        await e.deliver("timeout")
        assert c.graph_reads == reads + 1 and e._sha == "f" * 64
        await e.aclose()
    asyncio.run(go())
