"""Task 9: talk-over, silence, change of mind and confirmation outcomes through the direct engine. Fakes only: the real
call-state app in process (tests/session_harness.py), the scripted model, the fake audio, and the engine's fake clock."""
import asyncio
import logging
import time
from types import SimpleNamespace

import pytest
from fake_llm import call, say
from session_harness import harness
from test_worker_flow import flow_now, flows_for, settle_posts
from test_worker_flow_engine import CALL, FakeClient, FakeSession, clock, d, engine, tick  # noqa: F401 (clock is a fixture)

from synapse.flow import loader
from synapse.flow.graphview import graph_view
from synapse.flow.validate import validate
from synapse.workers import flow_direct
from synapse.workers.flow_steps import LINES

LONG = ("Your card has been blocked while we look into it, and I can also help you with other things on this call, "
        "such as checking your recent transactions or ordering a replacement card today.")


def item(text, interrupted=False):
    return SimpleNamespace(text_content=text, interrupted=interrupted, type="message", role="assistant")


def trace(h) -> list[dict]:
    return h.app.state.calls[h.call_id]["flow"]["trace"]


def spoken_entries(h) -> list[dict]:
    return [t for t in trace(h) if t["event"] == "spoken"]


# --- talk-over

def test_interrupted_reply_does_not_move_position(clock):
    async def go():
        e, c = engine()
        await e.start()
        before = (e.view.step, e.view.seq)
        e.spoken(item("Your card", interrupted=True))
        await tick(20)
        assert c.calls[-1] == ("spoken", "front", True, len("Your card"))
        assert [x for x in c.calls if x[0] == "event"] == [] and (e.view.step, e.view.seq) == before
        await e.aclose()
    asyncio.run(go())


def interrupted_call(tmp_path):
    """A reply that takes about two seconds to play (the fake speaker), cut off by the caller after the first frame."""
    h = harness(tmp_path, engine=True, flows_root=flows_for(tmp_path), audio=1.0, responses=[say("hello", LONG)])

    async def go():
        run = h.session.run(user_input="hello")
        while not any(t == "first_frame" for t, _ in h.speaker.log[1:]):
            await asyncio.sleep(0.01)
        await asyncio.sleep(0.5)
        await h.session.interrupt(force=True)
        await run
    h.runner.run(go())
    settle_posts(h)
    return h


def test_interrupted_reply_records_interrupted_and_chars(tmp_path):
    h = interrupted_call(tmp_path)
    reply = [t for t in h.session.history.items if t.type == "message" and t.role == "assistant"][-1]
    last = spoken_entries(h)[-1]
    assert reply.interrupted is True and last["interrupted"] is True and last["chars"] == len(reply.text_content or "")
    assert h.engine.view.step == "front" == flow_now(h)["step"] and flow_now(h)["seq"] == 0


def test_spoken_report_matches_committed_item_length(tmp_path):
    h = harness(tmp_path, engine=True, flows_root=flows_for(tmp_path), responses=[say("hello", "Hi there.")])
    h.run("hello")
    settle_posts(h)
    texts = [t.text_content for t in h.session.history.items if t.type == "message" and t.role == "assistant"]
    assert [t["chars"] for t in spoken_entries(h)] == [len(x) for x in texts]
    assert not any(t["interrupted"] for t in spoken_entries(h))


def test_committed_text_of_interrupted_item_recorded_for_decision_record(tmp_path):
    h = interrupted_call(tmp_path)
    reply = [t for t in h.session.history.items if t.type == "message" and t.role == "assistant"][-1]
    generated, committed = len(LONG), len(reply.text_content or "")
    print(f"generated={generated} committed={committed} interrupted={reply.interrupted}")
    assert spoken_entries(h)[-1]["chars"] == committed  # the report is the committed length, whatever it is


def test_deliver_does_not_wait_when_no_item_outstanding(clock):
    async def go():
        e, c = engine(events=[d("bye", seq=1)])
        await e.start()
        started = time.monotonic()
        await e.deliver("timeout")
        assert time.monotonic() - started < 0.5 and c.calls[-1][0:2] == ("event", "timeout")
        await e.aclose()
    asyncio.run(go())


def speaking(e, on=True):
    e.agent_state(SimpleNamespace(new_state="speaking" if on else "listening"))


def test_deliver_waits_at_most_one_second_for_outstanding_report(clock, monkeypatch):
    assert flow_direct.SPOKEN_WAIT == 1.0
    monkeypatch.setattr(flow_direct, "SPOKEN_WAIT", 0.2)  # the bound, shortened to keep the test quick

    async def go():
        e, c = engine(events=[d("bye", seq=1), d("bye", seq=1)])
        await e.start()
        speaking(e)  # a reply started and is never reported
        started = time.monotonic()
        await e.deliver("timeout")
        assert 0.19 <= time.monotonic() - started < 0.6 and [x[0] for x in c.calls if x[0] != "get_flow"][-1] == "event"
        started = time.monotonic()  # the wait gave up: nothing is outstanding any longer, so the next delivery does not wait
        await e.deliver("timeout")
        assert time.monotonic() - started < 0.1
        await e.aclose()
    asyncio.run(go())


def test_the_report_goes_before_the_event_when_it_comes_in_time(clock):
    async def go():
        e, c = engine(events=[d("bye", seq=1)])
        await e.start()
        speaking(e)
        deliver = asyncio.create_task(e.deliver("timeout"))
        await tick(10)
        assert not deliver.done() and [x for x in c.calls if x[0] == "event"] == []  # held for the report
        e.spoken(item("Hi there."))
        await deliver
        kinds = [x[0] for x in c.calls if x[0] in ("spoken", "event")]
        assert kinds == ["spoken", "event"] and c.calls[-1][2:] == ("front", 0)
        await e.aclose()
    asyncio.run(go())


def test_the_entrypoint_hands_the_sessions_speaking_state_to_the_engine(monkeypatch):
    from session_harness import run_shutdown
    from test_worker_flow import entry_with, worker_agent

    class Eng:
        session, first_agent, states = None, "the-flow-agent", []

        async def start(self): ...

        async def aclose(self): ...

        def agent_state(self, ev):
            self.states.append(ev.new_state)

    eng = Eng()
    ctx, _, _ = entry_with(monkeypatch, {"step": "front"}, eng)

    async def go():
        await worker_agent.entrypoint(ctx)
        ctx.session.handlers["agent_state_changed"](SimpleNamespace(new_state="speaking"))
        await run_shutdown(ctx)
    asyncio.run(go())
    assert eng.states == ["speaking"]


# --- silence

QUIET = loader.load_text("""
schema: 1
flow: quiet_flow
start: front
steps:
  front:
    type: agent
    agent: front_door
    entry_line: GREETING
    tools: [check_verification]
    max_turns: 5
    timeout_s: 5
    on: {timeout: bye, max_turns: bye}
  bye: {type: end}
""", fmt="yaml")
assert validate(QUIET).ok


class QuietClient:
    """Call-state's clock for the 5 s fixture flow: `elapsed` is the time since the deadline was last set. An early
    timeout is refused as `not_due`; a turn starts the 5 s again."""
    def __init__(self):
        self.call_id, self.calls, self.elapsed, self.step, self.seq = CALL, [], 0.0, "front", 0

    def _view(self):
        step = QUIET.steps[self.step]
        left = None if step.type == "end" else max(0.0, step.timeout_s - self.elapsed)
        return {"line": "main", "flow": "quiet_flow", "version": "v001", "sha256": "ab" * 32, "step": self.step,
                "type": step.type, "deadline_in": left, "turns": 0, "seq": self.seq, "effects_done": True, "path": []}

    async def get_flow_graph(self):
        return {"position": self._view(), "graph": graph_view(QUIET)}

    async def get_flow(self):
        self.calls.append(("get_flow",))
        return self._view()

    async def flow_event(self, event, from_step, seq):
        self.calls.append(("event", event, from_step, seq))
        if event == "timeout" and self.elapsed < QUIET.steps[from_step].timeout_s:
            return {"refused": "not_due", "status": 409}
        self.step, self.seq, self.elapsed = QUIET.steps[from_step].on[event], seq + 1, 0.0
        return self._view()

    async def flow_turn(self):
        self.calls.append(("turn",))
        self.elapsed = 0.0
        return self._view()


def events_of(c):
    return [x for x in c.calls if x[0] == "event"]


def test_silence_reaches_timeout_edge(clock):
    async def go():
        c = QuietClient()
        e, _ = engine(client=c)
        await e.start()
        await tick()
        assert clock.delays == [5.0]
        c.elapsed = 5.0
        clock.release.set()
        await tick(20)
        assert events_of(c) == [("event", "timeout", "front", 0)] and e.view.step == "bye" and e.session.shut == [{"drain": True}]
        await e.aclose()
    asyncio.run(go())


def test_early_timeout_event_409_and_position_held(clock):
    async def go():
        c = QuietClient()
        e, _ = engine(client=c)
        await e.start()
        await tick()
        c.elapsed = 2.0  # the timer fired early: its clock runs ahead of call-state's
        clock.release.set()
        await tick(20)
        assert events_of(c)[0] == ("event", "timeout", "front", 0)
        assert (e.view.step, e.view.seq) == ("front", 0) and e.session.said == [] and e.session.shut == []
        assert clock.delays[1] >= flow_direct.RETRY_FLOOR and clock.delays[1] == 3.0  # again, for what is left
        await e.aclose()
    asyncio.run(go())


def test_turn_resets_the_deadline(clock):
    async def go():
        c = QuietClient()
        e, _ = engine(client=c)
        await e.start()
        await tick()
        c.elapsed = 3.0  # call-state would time out in 2 s
        e.turn_completed()
        await tick(20)
        assert ("turn",) in c.calls and clock.delays == [5.0, 5.0]  # the timer was set again from the new deadline
        await e.aclose()
    asyncio.run(go())


def test_early_timeout_against_call_state_is_refused_and_the_position_held(tmp_path):
    h = harness(tmp_path, engine=True, flows_root=flows_for(tmp_path), responses=[])
    settle_posts(h)
    h.runner.run(h.engine.deliver("timeout"))  # a clock that ran ahead: call-state answers 409 not_due
    pos = flow_now(h)
    assert (pos["step"], pos["seq"]) == ("front", 0) == (h.engine.view.step, h.engine.view.seq)
    assert h.assistant_texts() == [LINES["GREETING"]] and not [t for t in trace(h) if t["event"] == "timeout"]
