"""Task 9: talk-over, silence, change of mind and confirmation outcomes through the direct engine. Fakes only: the real
call-state app in process (tests/session_harness.py), the scripted model, the fake audio, and the engine's fake clock."""
import asyncio
import logging
import time
from types import SimpleNamespace

import pytest
import fake_audio
from fake_llm import Response, call, calls, say
from session_harness import harness, lost_card_harness
from test_worker_flow import events, flow_now, flows_for, settle_posts
from test_worker_flow_engine import CALL, clock, d, engine, tick  # noqa: F401 (clock is a fixture)
from test_worker_flow_steps import FakeClient as StepsClient
from test_worker_flow_steps import FakeSession as StepsSession
from test_worker_flow_steps import fixture as steps_fixture

from livekit.agents import AgentTask
from synapse.callstate import app as callstate_app
from synapse.callstate import flowstate, staff
from synapse.flow import loader
from synapse.flow.graphview import graph_view
from synapse.flow.validate import validate
from synapse.workers import confirm, flow_direct, lines
from synapse.workers.flow_direct import DirectEngine
from synapse.workers.flow_steps import LINES, Holding
from seed_agents import FrontDoor
from session_harness import LostCard
from seeded import CATALOGUE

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
        assert c.calls[-1] == ("spoken", "front", True, len("Your card"), False)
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


def test_deliver_does_not_wait_when_no_item_outstanding(clock, clock_bound):
    async def go():
        e, c = engine(events=[d("bye", seq=1)])
        await e.start()
        started = time.monotonic()
        await e.deliver("timeout")
        assert c.calls[-1][0:2] == ("event", "timeout")
        assert not clock_bound or time.monotonic() - started < 0.5
        await e.aclose()
    asyncio.run(go())


def speaking(e, on=True):
    e.agent_state(SimpleNamespace(new_state="speaking" if on else "listening"))


def test_deliver_waits_at_most_one_second_for_outstanding_report(clock, monkeypatch, clock_bound):
    assert flow_direct.SPOKEN_WAIT == 1.0
    monkeypatch.setattr(flow_direct, "SPOKEN_WAIT", 0.2)  # the bound, shortened to keep the test quick

    async def go():
        e, c = engine(events=[d("bye", seq=1), d("bye", seq=1)])
        await e.start()
        speaking(e)  # a reply started and is never reported
        started = time.monotonic()
        await e.deliver("timeout")
        assert time.monotonic() - started >= 0.19 and [x[0] for x in c.calls if x[0] != "get_flow"][-1] == "event"
        assert not clock_bound or time.monotonic() - started < 0.6
        started = time.monotonic()  # the wait gave up: nothing is outstanding any longer, so the next delivery does not wait
        await e.deliver("timeout")
        assert [x[0:2] for x in c.calls if x[0] == "event"] == [("event", "timeout")] * 2
        assert not clock_bound or time.monotonic() - started < 0.1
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
        session, first_agent, states, name = None, "the-flow-agent", [], "direct"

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
assert validate(QUIET, CATALOGUE).ok


class QuietClient:
    """Call-state's clock for the 5 s fixture flow: `elapsed` is the time since the deadline was last set. An early
    timeout is refused as `not_due`; a turn starts the 5 s again."""
    def __init__(self, doc=QUIET):
        self.doc, self.call_id, self.calls, self.elapsed, self.step, self.seq = doc, CALL, [], 0.0, "front", 0

    def _view(self):
        QUIET = self.doc
        step = QUIET.steps[self.step]
        left = None if step.type == "end" else max(0.0, step.timeout_s - self.elapsed)
        return {"line": "main", "flow": "quiet_flow", "version": "v001", "sha256": "ab" * 32, "step": self.step,
                "type": step.type, "deadline_in": left, "turns": 0, "seq": self.seq, "effects_done": True, "path": []}

    async def get_flow_graph(self):
        return {"position": self._view(), "graph": graph_view(self.doc)}

    async def get_flow(self):
        self.calls.append(("get_flow",))
        return self._view()

    async def flow_event(self, event, from_step, seq):
        self.calls.append(("event", event, from_step, seq))
        if event == "timeout" and self.elapsed < self.doc.steps[from_step].timeout_s:
            return {"refused": "not_due", "status": 409}
        self.step, self.seq, self.elapsed = self.doc.steps[from_step].on[event], seq + 1, 0.0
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


# --- the confirmation outcomes (the freeze through the real call-state, the scripted model, the fake session)

R1 = lines.readback("debit", "1111")


def freezer(tmp_path, version="v001", engine=True, **kw):
    """A verified call at the lost-card step whose model asks for the freeze when the caller says so."""
    flows = flows_for(tmp_path, version)
    return lost_card_harness(tmp_path, engine=engine, flows_root=flows, responses=kw.pop(
        "responses", [call("freeze my debit card", "request_freeze", card="card-1")]), **kw)


def back_with_tools(h):
    """The position is back on the lost-card agent step, in call-state and in the engine, and its tools are offered."""
    settle_posts(h)
    assert flow_now(h)["step"] == "lost_card" == h.engine.view.step
    assert h.session.current_agent.label == "lost_card" and "request_freeze" in {t.id for t in h.session.current_agent.tools}
    assert not h.deps.freeze_lock.locked()


def test_confirm_no_returns_to_agent_with_tools(tmp_path):
    h = freezer(tmp_path)
    h.run("freeze my debit card")
    assert flow_now(h)["step"] == "freeze_confirm"
    h.run("no")
    back_with_tools(h)
    assert events(h)[-2:] == ["confirm_request_freeze", "no"] and h.card() == "active"


class SlowTTS(fake_audio.FakeTTS):
    """Each sentence's audio comes `wait` seconds after the request, as the live service answers a whole sentence."""

    def __init__(self, wait: float, seconds: float) -> None:
        super().__init__(seconds)
        self.wait = wait

    def synthesize(self, text, *, conn_options=fake_audio.DEFAULT_API_CONNECT_OPTIONS):
        self.requests.append(text)
        return _Slow(tts=self, input_text=text, conn_options=conn_options)


class _Slow(fake_audio._Chunked):
    async def _run(self, output_emitter) -> None:
        await asyncio.sleep(self._tts.wait)
        await super()._run(output_emitter)


@pytest.mark.parametrize("model_line", ["Sorry to hear that.", ""])
def test_readback_playing_is_recorded_from_its_own_audio_until_heard(tmp_path, model_line):
    """The model says a line before it asks for the freeze, and each line's audio comes late (the voice answers a whole
    sentence): call-state is on the confirm step while the model line plays and through the silence after it. The staff
    record says "playing" only once the read-back's own audio started, then "heard" once it ended."""
    h = freezer(tmp_path, tts=SlowTTS(0.3, 0.3), responses=[Response("freeze my debit card", content=model_line, tool_calls=call(
        "x", "request_freeze", card="card-1").tool_calls)])
    seen = []  # (time.monotonic(), step type, the record's readback value), every 5 ms

    async def go():
        async def sample():
            while True:
                part = h.app.state.calls[h.call_id]["flow"]
                fv = flowstate.view(part, 0.0)
                seen.append((time.monotonic(), fv["type"], staff.readback(part, fv)))
                await asyncio.sleep(0.005)
        s = asyncio.create_task(sample())
        await h.session.run(user_input="freeze my debit card")
        await asyncio.sleep(0.2)
        s.cancel()
    h.runner.run(go())
    frames = [t for k, t in h.speaker.log if k == "first_frame"]
    ends = [t for k, t in h.speaker.log if k == "playout_end"]
    first = 1 if model_line else 0  # the read-back's first frame
    assert len(frames) == first + 1
    if model_line:
        assert any(kind == "confirm" and rb is None and t < ends[0] for t, kind, rb in seen), "the confirm step began while the model line played"
        assert ends[0] <= [t for t, kind, rb in seen if rb == "playing"][0], "never playing while the model line plays"
    assert any(kind == "confirm" and rb is None and t < frames[first] for t, kind, rb in seen), "not playing in the silence before its audio"
    playing = [t for t, kind, rb in seen if rb == "playing"]
    heard = [t for t, kind, rb in seen if rb == "heard"]
    assert playing and heard and frames[first] <= playing[0] < heard[0]
    assert playing[-1] < heard[0] and all(rb is None for _, kind, rb in seen if kind != "confirm")


def test_confirm_silence_returns_to_agent(tmp_path, monkeypatch):
    monkeypatch.setattr(confirm, "VOICE_WAIT_SECONDS", 0.05)
    h = freezer(tmp_path)
    h.run("freeze my debit card")
    h.runner.run(h._settle_after_stop())
    back_with_tools(h)
    assert events(h)[-1] == "unclear" and h.card() == "active" and lines.FREEZE_NOT_CONFIRMED in h.assistant_texts()


def test_confirm_unclear_twice_returns_to_agent(tmp_path):
    h = freezer(tmp_path)
    h.run("freeze my debit card")
    h.run("hmm maybe")
    h.run("what")
    back_with_tools(h)
    assert events(h)[-1] == "unclear" and h.card() == "active"


def test_confirm_cut_off_readback_returns_to_agent(tmp_path):
    h = freezer(tmp_path)
    original = h.session.say

    def cut(text, **kw):
        handle = original(text, **kw)
        if text == R1:
            handle.interrupt(force=True)
        return handle
    h.session.say = cut
    h.run("freeze my debit card")
    h.runner.run(h._settle_after_stop())
    back_with_tools(h)
    assert events(h)[-1] == "unclear" and h.card() == "active"


def test_confirm_refused_returns_to_agent(tmp_path):
    h = freezer(tmp_path, fail_on="confirm_freeze")  # the yes never reaches call-state: the position is still the confirm step
    h.run("freeze my debit card")
    h.run("yes")
    back_with_tools(h)
    assert events(h)[-1] == "failed" and h.card() == "active" and lines.FREEZE_FAILED in h.assistant_texts()


def test_a_stale_yes_that_call_state_applied_posts_nothing(tmp_path, monkeypatch):
    monkeypatch.setattr(callstate_app, "CONFIRM_TTL", -1)  # refused, but call-state moved the position on the yes itself
    h = freezer(tmp_path)
    h.run("freeze my debit card")
    h.run("yes")
    back_with_tools(h)
    assert events(h)[-2:] == ["confirm_request_freeze", "yes"] and "failed" not in events(h) and h.card() == "active"


def test_readback_error_returns_to_agent(tmp_path, monkeypatch):
    def broken(kind, last4):
        raise ValueError("not plain data")
    monkeypatch.setattr(lines, "readback", broken)  # the tool reads it from userdata.lines (the voice set is this module)
    h = freezer(tmp_path)
    h.run("freeze my debit card")
    back_with_tools(h)
    assert events(h)[-1] == "failed" and h.card() == "active" and lines.FREEZE_FAILED in h.assistant_texts()
    assert not any(isinstance(i, AgentTask) for i in [h.session.current_agent])


def test_confirm_task_cancelled_returns_to_agent(tmp_path):
    h = freezer(tmp_path)
    h.run("freeze my debit card")
    assert isinstance(h.session.current_agent, AgentTask)
    h.runner.run(h.session.aclose())  # the task and the tool call waiting on it are cancelled
    h.settle()
    assert flow_now(h)["step"] == "lost_card" and events(h)[-1] == "failed" and h.card() == "active"
    assert not h.deps.freeze_lock.locked()


@pytest.mark.parametrize("fail_on", ["freeze_card"])
def test_nothing_is_posted_after_a_yes(tmp_path, fail_on):
    h = freezer(tmp_path, "v002", fail_on=fail_on)  # confirm_freeze took the position to the action step; the bank is down
    h.run("freeze my debit card")
    h.run("yes")
    settle_posts(h)
    assert events(h)[-2:] == ["yes", "error"]  # `error` is call-state's own (the action step was left without a run)
    assert not {"no", "unclear", "failed"} & set(events(h))
    assert lines.FREEZE_FAILED in h.assistant_texts() and h.card() == "active"


def test_confirm_yes_runs_freeze_then_agent_step(tmp_path):
    h = freezer(tmp_path, "v002")
    h.run("freeze my debit card")
    h.run("yes")
    back_with_tools(h)
    assert events(h)[-3:] == ["confirm_request_freeze", "yes", "ok"] and h.card() == "frozen"
    assert not {"no", "unclear", "failed"} & set(events(h))


@pytest.mark.parametrize("answer, event", [("no", "no"), ("yes", "failed")])
def test_legacy_path_delivers_confirm_outcome(tmp_path, answer, event):
    h = freezer(tmp_path, engine=False, fail_on="confirm_freeze" if event == "failed" else None)  # step=None: no engine
    h.run("freeze my debit card")
    assert flow_now(h)["step"] == "freeze_confirm"
    h.run(answer)
    settle_posts(h)
    assert flow_now(h)["step"] == "lost_card" and events(h)[-1] == event and h.card() == "active"
    assert h.session.current_agent.label == "lost_card" and not h.deps.freeze_lock.locked()


def test_legacy_path_with_a_client_that_has_no_flow_routes_is_unchanged(tmp_path):
    class Plain:  # the hand-written client of tests/test_workers.py has no flow methods
        def __init__(self, real):
            self.real = real

        def __getattr__(self, name):
            if name in ("get_flow", "flow_event"):
                raise AttributeError(name)
            return getattr(self.real, name)
    h = freezer(tmp_path, engine=False)
    h.deps.client = Plain(h.deps.client)
    h.run("freeze my debit card")
    h.run("no")
    assert lines.FREEZE_NOT_CONFIRMED in h.assistant_texts() and h.card() == "active"


def test_confirm_event_delivered_before_next_request_can_start(tmp_path):
    h = freezer(tmp_path, responses=[calls("freeze both", ("request_freeze", {"card": "card-1"}),
                                           ("request_freeze", {"card": "card-2"}))])
    h.run("freeze both")
    h.run("no")  # the first confirmation ends; its event goes first, then the second request is let through
    assert events(h)[-3:] == ["confirm_request_freeze", "no", "confirm_request_freeze"]
    h.run("yes")
    settle_posts(h)
    assert h.card("card-1") == "active" and h.card("card-2") == "frozen" and not h.deps.freeze_lock.locked()
    assert flow_now(h)["step"] == "lost_card" == h.engine.view.step


# --- change of mind

def test_change_of_mind_to_other_card_after_no(tmp_path):
    h = freezer(tmp_path, responses=[call("freeze my debit card", "request_freeze", card="card-1"),
                                     call("actually the credit one", "request_freeze", card="card-2")])
    h.run("freeze my debit card")
    h.run("no")
    h.run("actually the credit one")  # the agent step is back with its tools: another card can be asked for
    assert flow_now(h)["step"] == "freeze_confirm"
    h.run("yes")
    back_with_tools(h)
    assert h.card("card-1") == "active" and h.card("card-2") == "frozen"
    assert events(h)[-3:] == ["no", "confirm_request_freeze", "yes"]


def test_back_to_menu_after_a_confirmed_freeze(tmp_path):
    h = freezer(tmp_path, "v002", responses=[call("freeze my debit card", "request_freeze", card="card-1"),
                                             call("take me back to the menu", "transfer", target="front_door"),
                                             say(lines.CONTINUE, "How can I help?")])
    h.run("freeze my debit card")
    h.run("yes")
    h.run("take me back to the menu")
    settle_posts(h)
    assert h.card() == "frozen" and flow_now(h)["step"] == "front" == h.engine.view.step
    assert isinstance(h.session.current_agent, FrontDoor) and events(h)[-1] == "handoff_front_door"


def test_lost_card_freeze_texts_unchanged(tmp_path):
    assert lines.FREEZE_NOT_CONFIRMED == "Okay, I haven't frozen anything. What would you like to do?"
    assert lines.FREEZE_FAILED == "Sorry, I couldn't freeze that card, so nothing has changed. Would you like me to try again?"
    assert lines.FREEZE_ASK_AGAIN == "Sorry, I need a plain yes or no. Shall I freeze it?"
    assert R1 == "I'll freeze your debit card ending one one one one. Shall I go ahead?"
    assert lines.frozen_line("debit", "1111") == "Done. Your debit card ending one one one one is now frozen."
    h = freezer(tmp_path)  # and the engine path says them once each, as before
    h.run("freeze my debit card")
    h.run("no")
    assert h.assistant_texts().count(lines.FREEZE_NOT_CONFIRMED) == 1 and R1 in h.assistant_texts()


# --- the caller's words reach a collect step; a say or collect first step is spoken after the session starts

class TurnClient(StepsClient):
    """The 8b fixture client with the turn and spoken posts, recording what each call carried."""
    async def flow_turn(self):
        self.calls.append(("turn",))
        return self._view()

    async def flow_spoken(self, step, interrupted, chars, offered=False):
        self.calls.append(("spoken", step, interrupted, chars))
        return {}


async def started(start, tries=2):
    c = TurnClient(steps_fixture(start=start, tries=tries))
    session = StepsSession()
    e = DirectEngine(c)  # as in the worker: the engine starts before the session is built
    await e.start()
    e.session = session
    return e, c, session


async def settle_all(n=30):
    for _ in range(n):
        await asyncio.sleep(0)


def test_a_collect_step_hears_the_callers_words_through_the_engine():
    async def go():
        e, c, session = await started("pick")
        await e.session_started()
        await settle_all()
        assert session.said == [LINES["KEYPAD_ENTRY"]]
        assert e.turn_completed("please freeze my card") is True  # taken: the model gets no reply for this turn
        await settle_all()
        assert c.events() == ["choice_freeze"] and c.step == "done"
        assert "freeze my card" not in repr(c.calls)  # the label went to call-state, never the words
        assert ("turn",) in c.calls
        await e.aclose()
    asyncio.run(go())


def test_a_turn_with_no_collect_open_is_not_taken_and_is_counted():
    async def go():
        e, c, session = await started("greet")  # the first step is held back: no collect is open
        assert e.turn_completed("hello") is False
        await settle_all()
        assert ("turn",) in c.calls and "hello" not in repr(c.calls)
        await e.aclose()
    asyncio.run(go())


def test_the_callers_words_are_never_posted_to_call_state():
    async def go():
        e, c, session = await started("pick", tries=4)
        await e.session_started()
        await settle_all()
        for words in ("hmm", "I would like to ask about my mortgage", "block my card"):
            e.turn_completed(words)
            await settle_all()
        assert all(w not in repr(c.calls) for w in ("hmm", "mortgage", "block my card"))
        assert c.events()[-1] == "choice_freeze"
        await e.aclose()
    asyncio.run(go())


def test_a_live_agent_stops_its_model_reply_when_a_collect_took_the_turn(tmp_path):
    class Taking:
        texts: list[str] = []

        def turn_completed(self, text=None):
            self.texts.append(text)
            return True
    h = harness(tmp_path, responses=[say("freeze my card", "should not be said")])
    h.deps.engine = Taking()
    h.run("freeze my card")
    assert Taking.texts == ["freeze my card"] and h.fake.requests == [] and "should not be said" not in h.assistant_texts()
    h.deps.engine = None


def test_first_step_say_is_spoken_after_the_session_starts_not_before():
    async def go():
        e, c, session = await started("greet")
        assert session.said == [] and isinstance(e.first_agent, Holding)  # the session start takes this agent
        await e.session_started()
        await settle_all()
        assert session.said[:2] == [LINES["GREETING"], LINES["KEYPAD_ENTRY"]]  # the line, then the collect after its ok
        assert c.events() == ["ok"] and c.step == "pick"
        await e.aclose()
    asyncio.run(go())


def test_first_step_collect_asks_after_the_session_starts_not_before():
    async def go():
        e, c, session = await started("pick")
        assert session.said == [] and isinstance(e.first_agent, Holding)
        await e.session_started()
        await settle_all()
        assert session.said == [LINES["KEYPAD_ENTRY"]]
        await e.aclose()
    asyncio.run(go())


def test_the_holding_agent_gives_the_model_no_turn_and_passes_the_words_on(tmp_path):
    class Watching:
        texts: list[str] = []

        def turn_completed(self, text=None):
            self.texts.append(text)
            return False
    h = harness(tmp_path, start=Holding, responses=[say("hello", "should not be said")])
    h.deps.engine = Watching()
    h.run("hello")
    assert Watching.texts == ["hello"] and h.fake.requests == [] and "should not be said" not in h.assistant_texts()
    h.deps.engine = None


def test_the_holding_agent_realises_the_held_back_step_when_the_session_starts(tmp_path):
    class Engine:
        calls = 0

        async def session_started(self):
            self.calls += 1
    h = harness(tmp_path, start=Holding)
    h.deps.engine = eng = Engine()
    h.runner.run(h.session.current_agent.on_enter())  # what the session does when the agent becomes the current one
    assert eng.calls == 1
    h.deps.engine = None


# --- the lapse line: said before a silent hang-up that the engine delivered

def quiet_doc(*, end_line=None, edge_line=None):
    doc = loader.load_text(f"""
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
    on: {{timeout: bye, max_turns: bye}}
    {"lines: {timeout: " + edge_line + "}" if edge_line else ""}
  bye: {{type: end{", line: " + end_line if end_line else ""}}}
""", fmt="yaml")
    assert validate(doc, CATALOGUE).ok
    return doc


async def lapse_run(doc, event="timeout"):
    c = QuietClient(doc)
    e, _ = engine(client=c)
    await e.start()
    c.elapsed = 5.0
    await e.deliver(event)
    await tick(20)
    await e.aclose()
    return e


def test_lapse_line_is_a_fixed_line_everywhere_the_fixed_lines_are_listed():
    from synapse.flow.catalogue import DEFAULT
    assert lines.LAPSE == "I haven't heard from you, so I'm going to end the call now. Goodbye."
    assert lines.LAPSE in lines.fixed_lines() and "LAPSE" in DEFAULT.line_ids and LINES["LAPSE"] == lines.LAPSE
    assert lines.TURN_LIMIT in lines.fixed_lines() and "heard" not in lines.TURN_LIMIT  # a talkative caller was not silent


def test_timeout_to_an_end_step_without_a_line_says_the_lapse_line_then_hangs_up():
    e = asyncio.run(lapse_run(quiet_doc()))
    assert e.session.said == [lines.LAPSE] and e.session.shut == [{"drain": True}]


def test_max_turns_to_an_end_step_without_a_line_says_the_turn_limit_line_then_hangs_up(clock):
    async def go():
        c = QuietClient(quiet_doc())
        e, _ = engine(client=c)
        await e.start()

        async def over():
            c.step, c.seq = "bye", 1
            return {**c._view(), "path": [{"step": "front", "event": "max_turns", "at": 0}]}
        c.flow_turn = over
        e.turn_completed()
        await tick(20)
        assert e.session.said == [lines.TURN_LIMIT] and e.session.shut == [{"drain": True}]
        await e.aclose()
    asyncio.run(go())


def test_an_end_step_that_has_a_line_says_its_own_line_not_the_lapse_line():
    e = asyncio.run(lapse_run(quiet_doc(end_line="GREETING")))
    assert e.session.said == [lines.GREETING] and e.session.shut == [{"drain": True}]


def test_an_edge_line_on_the_timeout_edge_is_the_only_line_said():
    e = asyncio.run(lapse_run(quiet_doc(edge_line="KEYPAD_ENTRY")))
    assert e.session.said == [lines.KEYPAD_ENTRY] and e.session.shut == [{"drain": True}]


def test_an_end_reached_by_another_event_has_no_lapse_line(clock):
    async def go():
        e, c = engine(flow=d("front", seq=0), events=[d("bye", seq=1)])
        await e.start()
        await e.observed({**d("bye", seq=2), "path": [{"step": "front", "event": "handoff_lost_card", "at": 0}]})
        await tick(10)
        assert e.session.said == [] and e.session.shut == [{"drain": True}]
        await e.aclose()
    asyncio.run(go())


# --- hold: the entry points Task 10b (graph_mismatch) and Task 11 (agent_mismatch) call

@pytest.mark.parametrize("first, second", [("graph_mismatch", "agent_mismatch"), ("agent_mismatch", "agent_mismatch")])
def test_two_holds_of_any_reason_hand_the_call_to_a_person_and_each_logs_its_code_with_the_call_id(clock, caplog, first, second):
    async def go():
        e, c = engine()
        await e.start()
        with caplog.at_level(logging.WARNING):
            await e.hold(first)
            assert e.session.said == [lines.MODEL_TROUBLE] and e.session.shut == []
            await e.hold(second)
        assert e.session.said[:2] == [lines.MODEL_TROUBLE, lines.FAULT_HANDOFF] and e.session.shut == []  # never ended for a fault
        logged = [r.getMessage() for r in caplog.records if "flow hold" in r.getMessage()]
        assert len(logged) == 2 and all(CALL in m for m in logged) and first in logged[0] and second in logged[1]
        assert [x for x in c.calls if x[0] == "event"] == []  # a hold stays on the step: nothing is posted
        await e.aclose()
    asyncio.run(go())


def test_a_hold_reason_is_from_the_closed_list_never_a_step_id_or_text(clock):
    async def go():
        e, _ = engine()
        await e.start()
        with pytest.raises(ValueError):
            await e.hold("lost_card")
        assert e.holds == 0 and e.session.said == []
        await e.aclose()
    asyncio.run(go())
