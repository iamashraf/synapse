"""The idle caller: the library's `user_state_changed` "away" (SPEECH_AWAY_TIMEOUT of silence) gets one fixed prompt, and a
second one the closing line and the end of the call. Nothing is said while the call is in a state where silence is expected."""
import asyncio

import pytest
from fake_llm import call
from session_harness import harness, lost_card_harness

from livekit.agents import AgentTask, UserInputTranscribedEvent
from synapse.workers import confirm, lines
from synapse.workers.away import watch_away
from synapse.workers.human import StaffOnCall

AWAY = 15.0


def watched(h, staff=None):
    """The watcher, as agent.entrypoint attaches it, plus a log of every away the library raised."""
    watch_away(h.session, h.deps, staff)
    h.aways = []
    h.session.on("user_state_changed", lambda ev: ev.new_state == "away" and h.aways.append(h.session.current_agent))
    h.closed = []
    h.session.on("close", lambda ev: h.closed.append(ev))
    return h


def idle(h, seconds=AWAY + 1):
    """The caller says nothing for `seconds`, on the harness loop's skipping clock."""
    async def go():
        loop = asyncio.get_running_loop()
        loop.skip = True
        try:
            await asyncio.sleep(seconds)
        finally:
            loop.skip = False
    h.runner.run(go())


def said(h):
    return [s.text for s in h.says]


def speaks(h, transcript=True):
    """The caller says something (as the VAD or the chat reader marks a user turn); with `transcript` its final transcript
    lands, else it is still being transcribed."""
    async def go():
        async with h.session._claim_user_turn():
            await asyncio.sleep(0)
        if transcript:
            h.session._user_input_transcribed(UserInputTranscribedEvent(transcript="hello", is_final=True))
    h.runner.run(go())


def test_idle_once_asks_if_the_caller_is_still_there(tmp_path):
    h = watched(harness(tmp_path))
    idle(h)
    assert said(h).count(lines.STILL_THERE) == 1 and lines.LAPSE not in said(h) and not h.closed


def test_idle_twice_says_the_lapse_line_and_ends_the_call(tmp_path):
    h = watched(harness(tmp_path))
    idle(h)
    idle(h)
    assert said(h)[-2:] == [lines.STILL_THERE, lines.LAPSE] and h.closed


@pytest.mark.parametrize("engine", ["direct", "langgraph"])
def test_idle_twice_on_a_flow_call_ends_through_call_state_with_the_reason(tmp_path, monkeypatch, engine):
    monkeypatch.setenv("FLOW_ENGINE", engine)
    h = watched(harness(tmp_path, engine=True))
    idle(h)
    idle(h)
    assert said(h)[-2:] == [lines.STILL_THERE, lines.LAPSE] and said(h).count(lines.LAPSE) == 1 and h.closed
    moves = [t["event"] for t in h.app.state.calls[h.call_id]["flow"]["trace"] if t["event"] != "spoken"]
    assert h.engine.view.step == "bye" and moves[-1] == "timeout"
    assert ("flow", "away", "caller away") in [(r["action"], r["outcome"], r["reason"]) for r in h.audit()]


def test_speech_between_two_silences_starts_the_count_again(tmp_path):
    h = watched(harness(tmp_path))
    idle(h)
    speaks(h)
    idle(h)
    assert said(h).count(lines.STILL_THERE) == 2 and lines.LAPSE not in said(h) and not h.closed


def test_no_prompt_while_the_caller_is_asked_to_confirm(tmp_path, monkeypatch):
    monkeypatch.setattr(confirm, "VOICE_WAIT_SECONDS", AWAY * 2)  # the voice wait ends before the away, so hold it open
    h = watched(lost_card_harness(tmp_path, responses=[call("freeze my debit card", "request_freeze", card="card-1")]))
    h.run("freeze my debit card").expect.contains_function_call(name="request_freeze")
    assert lines.readback("debit", "1111") in said(h)
    idle(h)
    assert h.aways and all(isinstance(a, AgentTask) for a in h.aways)
    assert lines.STILL_THERE not in said(h) and isinstance(h.session.current_agent, AgentTask)
    h.run("Yes")
    assert h.card("card-1") == "frozen" and lines.FREEZE_ASK_AGAIN not in said(h)


def test_no_prompt_on_a_chat(tmp_path):
    h = watched(harness(tmp_path, channel="chat"))
    idle(h)
    idle(h)
    assert h.aways and lines.STILL_THERE not in said(h) and lines.LAPSE not in said(h) and not h.closed


@pytest.mark.parametrize("in_room", [True, False])
def test_a_chat_plus_voice_caller_who_left_the_room_for_the_chat_gets_no_prompt(tmp_path, in_room):
    """Continue in chat: the caller types on the chat page, so the room's silence is not an idle caller. On voice it still is."""
    h = harness(tmp_path, channel="chat+voice")
    watch_away(h.session, h.deps, in_room=lambda: in_room)
    h.aways = []
    h.session.on("user_state_changed", lambda ev: ev.new_state == "away" and h.aways.append(ev))
    idle(h)
    assert h.aways and (lines.STILL_THERE in said(h)) is in_room


@pytest.mark.parametrize("state", ["passive", "waiting", "pin", "staff", "fault"])
def test_no_prompt_while_a_person_has_the_call_or_the_caller_is_busy(tmp_path, state):
    staff = StaffOnCall()
    h = watched(harness(tmp_path), staff)
    if state == "pin":
        h.deps.expecting = "pin"
    elif state == "staff":
        staff.joined("agent-human-ann")
    elif state == "fault":
        from synapse.workers.human import FaultHandoff
        h.deps.fault = FaultHandoff()
        h.deps.fault.retry = h.runner.run(_pending())
    else:
        h.deps.mode = state
    idle(h)
    idle(h)
    assert len(h.aways) >= 2 and lines.STILL_THERE not in said(h) and not h.closed


async def _pending():
    return asyncio.get_running_loop().create_future()


def test_after_a_fault_handoff_gave_up_the_silence_time_out_ends_the_call(tmp_path):
    """The silence time-out is not an error. Once no attempt is pending, a silent caller hears LAPSE and the call ends."""
    from synapse.workers.human import FaultHandoff
    h = watched(harness(tmp_path))
    h.deps.fault = FaultHandoff()
    idle(h)
    idle(h)
    assert said(h)[-1] == lines.LAPSE and h.closed and h.deps.end_reason == "lapse"


def test_a_quiet_stretch_after_the_prompt_starts_the_count_again(tmp_path):
    h = watched(harness(tmp_path))
    idle(h)
    h.deps.mode = "passive"
    idle(h)
    h.deps.mode = "active"
    idle(h)
    assert said(h).count(lines.STILL_THERE) == 2 and lines.LAPSE not in said(h) and not h.closed


def test_the_worker_attaches_the_watcher_to_every_call():
    import inspect

    from synapse.workers import agent
    assert "watch_away(session, deps, staff," in inspect.getsource(agent.entrypoint)


def test_a_third_away_while_the_close_still_runs_does_not_start_another(monkeypatch):
    from types import SimpleNamespace
    started, release = [], asyncio.Event()

    async def close(session, deps):
        started.append(1)
        await release.wait()
    monkeypatch.setattr("synapse.workers.away._close", close)
    handlers = {}
    session = SimpleNamespace(on=lambda name: (lambda f: handlers.setdefault(name, f)), reset_away_timer=lambda: None,
                              say=lambda *_: None, current_agent=object())
    deps = SimpleNamespace(channel="voice", mode="active", expecting=None, engine=None, closing=None, call_id="c")
    monkeypatch.setattr("synapse.workers.away.fault_pending", lambda d: False)

    async def go():
        watch_away(session, deps)
        away = SimpleNamespace(old_state="listening", new_state="away")
        for _ in range(4):
            handlers["user_state_changed"](away)
            await asyncio.sleep(0)
        release.set()
        await asyncio.sleep(0)
    asyncio.run(go())
    assert started == [1]


@pytest.mark.parametrize("engine", ["direct", "langgraph"])
def test_silence_after_an_offer_of_a_person_asks_again_then_hands_over_and_never_ends(tmp_path, monkeypatch, engine):
    """An unanswered offer (a tool result over its limit): the second away says the offer again, the third hands the caller
    over. With no team on this harness that is the fault handoff's own line; the call stays open."""
    from synapse.callstate import flowstate
    monkeypatch.setenv("FLOW_ENGINE", engine)
    h = watched(harness(tmp_path, engine=True))
    flowstate.offer_person(h.app.state.calls[h.call_id]["flow"])
    idle(h)
    idle(h)
    assert said(h)[-2:] == [lines.STILL_THERE, lines.HUMAN_OFFER] and not h.closed
    idle(h)
    assert lines.LAPSE not in said(h) and not h.closed and h.deps.fault is not None
    assert h.app.state.calls[h.call_id]["flow"]["pos"]["step"] == h.engine.view.step != "bye"


def test_no_prompt_while_the_callers_words_are_still_being_transcribed(tmp_path):
    """Speech-to-text under load took 14-21 s: silence after the caller stopped speaking is not idle until their transcript
    lands. A transcript that never comes holds the count for at most TRANSCRIBING_S."""
    from synapse.workers.away import TRANSCRIBING_S
    h = watched(harness(tmp_path))
    speaks(h, transcript=False)
    idle(h)
    assert h.aways and lines.STILL_THERE not in said(h)
    idle(h, TRANSCRIBING_S - AWAY)
    assert said(h).count(lines.STILL_THERE) == 1 and not h.closed


def test_a_transcript_ends_the_hold_and_silence_after_it_counts(tmp_path):
    h = watched(harness(tmp_path))
    speaks(h)
    idle(h)
    assert said(h).count(lines.STILL_THERE) == 1


@pytest.mark.parametrize("engine", ["direct", "langgraph"])
def test_silence_after_a_tool_faults_offer_of_a_person_asks_again_then_hands_over(tmp_path, monkeypatch, engine):
    """Call 28ace04b: the tool-unavailable line offered a person and silence ended the call. Heard, the offer is held by
    call-state like the over-limit one: silence asks again, then hands the caller over; the call stays open."""
    from types import SimpleNamespace
    from synapse.workers.common import say_with_offer
    monkeypatch.setenv("FLOW_ENGINE", engine)
    monkeypatch.setattr("synapse.workers.common.person_tool", lambda session: True)  # the agent has request_human
    h = watched(harness(tmp_path, engine=True))
    async def go():
        say_with_offer(SimpleNamespace(userdata=h.deps, session=h.session), h.deps.lines.TOOL_UNAVAILABLE)
        await asyncio.sleep(0.5)
    h.runner.run(go())
    h.settle()
    o = h.app.state.calls[h.call_id]["flow"].get("offer")
    assert said(h)[-1].endswith(lines.HUMAN_OFFER) and o is not None and o["spoken"] and not o["over_limit"]
    idle(h)
    idle(h)
    assert said(h)[-2:] == [lines.STILL_THERE, lines.HUMAN_OFFER] and not h.closed
    idle(h)
    assert lines.LAPSE not in said(h) and not h.closed and h.deps.fault is not None


def test_a_no_to_an_offer_still_being_transcribed_is_not_silence(tmp_path, monkeypatch):
    """Calls A-D: the caller's "no" took 14-21 s to transcribe. Held, silence neither asks again nor queues them."""
    from synapse.callstate import flowstate
    monkeypatch.setenv("FLOW_ENGINE", "direct")
    h = watched(harness(tmp_path, engine=True))
    flowstate.offer_person(h.app.state.calls[h.call_id]["flow"], spoken=True)
    speaks(h, transcript=False)
    idle(h)
    assert h.aways and lines.STILL_THERE not in said(h) and lines.HUMAN_OFFER not in said(h) and not h.closed
    assert flowstate.offer(h.app.state.calls[h.call_id]["flow"])["lapses"] == 0  # nothing asked again, nobody queued
