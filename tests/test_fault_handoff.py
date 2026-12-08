"""A fault never ends a call. The assistant hands the call to a person (the existing escalation, trigger
ai_flag and reason cannot_help), says a fixed line first and stops acting. Nobody free, call-state unreachable or a
failed transfer: the caller is told, the request is tried again a bounded number of times, and the call stays open."""
import asyncio
from types import SimpleNamespace

import httpx
import pytest

from livekit.agents import StopResponse
from synapse.workers import human, lines
from synapse.workers.escalation_lines import NO_COLLEAGUE
from synapse.workers.human import FAULT_TRIES, end_call_no_colleague, start_fault_handoff
from synapse.workers.waiting import gate


def _status(code):
    req = httpx.Request("POST", "http://cs/escalate")
    return httpx.HTTPStatusError("x", request=req, response=httpx.Response(code, request=req))


class Client:
    def __init__(self, *answers):
        self.answers, self.calls = list(answers), []

    async def escalate(self, trigger, reason, attachment=None):
        self.calls.append((trigger, reason))
        a = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        if isinstance(a, Exception):
            raise a
        return a


class Engine:
    def __init__(self):
        self.halted = False

    def halt(self):
        self.halted = True


QUEUED = {"eid": "e1", "mode": "waiting", "directives": [{"seq": 1, "key": "queued"}]}
NOBODY = {"eid": "e1", "mode": "active", "directives": [{"seq": 1, "key": "nobody"}]}
CAPPED = {"eid": None, "mode": "active", "directives": [{"seq": 1, "key": "escalation_limit"}]}


def make(*answers, channel="voice", humans=True):
    said = []
    deps = SimpleNamespace(client=Client(*answers), call_id="c1", mode="active", pump=None, engine=Engine(), fault=None,
                           fault_tries=0, staff=object() if humans else None,
                           end_reason="", end_hint="", ended=asyncio.Event(), lines=lines.for_channel(channel))
    session = SimpleNamespace(say=lambda text, **kw: said.append(text), current_agent=None)
    return deps, session, said


async def settle(deps):
    for _ in range(50):
        t = deps.fault.retry
        if t is None or t.done():
            return
        await asyncio.sleep(0)
        await asyncio.wait([t], timeout=1)


@pytest.fixture(autouse=True)
def no_wait(monkeypatch):
    async def instant(_):
        await asyncio.sleep(0)
    monkeypatch.setattr(human, "sleep", instant)


def test_queued_says_the_fault_line_then_call_states_line_and_stops_the_flow():
    async def go():
        deps, session, said = make(QUEUED)
        start_fault_handoff(deps, session)
        await settle(deps)
        return deps, said
    deps, said = asyncio.run(go())
    assert said == [lines.FAULT_HANDOFF, lines.escalation_line("queued")]
    assert deps.client.calls == [("ai_flag", "cannot_help")] and deps.engine.halted and deps.mode == "waiting"
    assert deps.end_reason == "" and deps.end_hint == ""


def test_once_per_call():
    async def go():
        deps, session, said = make(QUEUED)
        start_fault_handoff(deps, session)
        start_fault_handoff(deps, session)
        await settle(deps)
        return deps, said
    deps, said = asyncio.run(go())
    assert said.count(lines.FAULT_HANDOFF) == 1 and len(deps.client.calls) == 1


def test_said_skips_the_first_line():
    async def go():
        deps, session, said = make(QUEUED)
        start_fault_handoff(deps, session, said=True)
        await settle(deps)
        return said
    assert asyncio.run(go()) == [lines.escalation_line("queued")]


@pytest.mark.parametrize("key", ["nobody", "outside_hours"])
def test_nobody_free_is_final_at_once_never_keep_helping_and_the_call_stays_open(key):
    """No retry burns the per-peer escalation budget: one attempt, then the last line."""
    async def go():
        deps, session, said = make({"eid": "e1", "mode": "active", "directives": [{"seq": 1, "key": key}]})
        start_fault_handoff(deps, session)
        await settle(deps)
        return deps, said
    deps, said = asyncio.run(go())
    assert len(deps.client.calls) == 1 and said == [lines.FAULT_HANDOFF, lines.FAULT_GAVE_UP]
    assert lines.escalation_line(key) not in said and deps.end_reason == ""


def test_unreachable_then_a_person_queued_on_the_retry():
    async def go():
        deps, session, said = make(httpx.ConnectError("down"), QUEUED)
        start_fault_handoff(deps, session)
        await settle(deps)
        return deps, said
    deps, said = asyncio.run(go())
    assert said == [lines.FAULT_HANDOFF, lines.FAULT_RETRY, lines.escalation_line("queued")] and deps.mode == "waiting"


def test_a_timed_out_escalate_that_did_queue_is_not_retried():
    """As ask_for_person: after a failed escalate, call-state is asked whether the caller is queued after all."""
    async def go():
        deps, session, said = make(httpx.ReadTimeout("slow"))

        async def directives(after, wait, mode=None):
            return QUEUED
        deps.client.directives = directives
        start_fault_handoff(deps, session)
        await settle(deps)
        return deps, said
    deps, said = asyncio.run(go())
    assert len(deps.client.calls) == 1 and said == [lines.FAULT_HANDOFF, lines.escalation_line("queued")]


def test_the_budget_holds_across_a_redispatch():
    """The relieved job's deps go with it; the new assistant's own fault with nobody free makes one attempt, not three."""
    async def go():
        calls = 0
        for _ in range(2):
            deps, session, said = make(NOBODY)
            start_fault_handoff(deps, session)
            await settle(deps)
            calls += len(deps.client.calls)
        return calls
    assert asyncio.run(go()) == 2


def test_without_the_humans_flag_no_colleague_is_promised_and_nothing_is_queued():
    async def go():
        deps, session, said = make(QUEUED, humans=False)
        start_fault_handoff(deps, session)
        await asyncio.sleep(0)
        return deps, said
    deps, said = asyncio.run(go())
    assert said == [lines.FAULT_NO_TEAM] and deps.client.calls == [] and "colleague" not in lines.FAULT_NO_TEAM
    assert not human.fault_pending(deps)


def test_the_escalation_starts_before_the_line_so_a_failed_say_still_queues():
    async def go():
        deps, session, said = make(QUEUED)

        def broken(text, **kw):
            raise RuntimeError("tts down")
        session.say = broken
        start_fault_handoff(deps, session)
        await settle(deps)
        return deps
    assert asyncio.run(go()).client.calls == [("ai_flag", "cannot_help")]


def test_call_state_unreachable_retries_with_a_bound_and_never_ends():
    async def go():
        deps, session, said = make(httpx.ConnectError("down"))
        start_fault_handoff(deps, session)
        await settle(deps)
        return deps, said
    deps, said = asyncio.run(go())
    assert len(deps.client.calls) == FAULT_TRIES and said[-1] == lines.FAULT_GAVE_UP and deps.end_reason == ""


def test_a_5xx_is_retried_and_a_4xx_is_final():
    async def go(err):
        deps, session, said = make(err, QUEUED)
        start_fault_handoff(deps, session)
        await settle(deps)
        return deps, said
    deps, said = asyncio.run(go(_status(503)))
    assert len(deps.client.calls) == 2 and said[-1] == lines.escalation_line("queued")
    deps, said = asyncio.run(go(_status(404)))
    assert len(deps.client.calls) == 1 and said == [lines.FAULT_HANDOFF, lines.FAULT_GAVE_UP]


def test_the_escalation_cap_is_final_and_never_asked_around():
    async def go():
        deps, session, said = make(CAPPED)
        start_fault_handoff(deps, session)
        await settle(deps)
        return deps, said
    deps, said = asyncio.run(go())
    assert len(deps.client.calls) == 1 and said == [lines.FAULT_HANDOFF, lines.FAULT_GAVE_UP]


def test_the_pumps_dead_end_on_a_faulted_call_says_the_last_line_and_never_ends():
    """A transfer that fails later (the queue's timeout) reaches the pump's dead end: no goodbye, no retry, no end."""
    async def go():
        deps, session, said = make(QUEUED)
        start_fault_handoff(deps, session)
        await settle(deps)
        engine = deps.engine
        handled = await end_call_no_colleague(deps, session)
        await settle(deps)
        return deps, said, handled, engine
    deps, said, handled, engine = asyncio.run(go())
    assert handled is True and NO_COLLEAGUE not in said and len(deps.client.calls) == 1
    assert said[-1] == lines.FAULT_GAVE_UP and deps.end_reason == "" and deps.end_hint == ""


def test_chat_wording():
    async def go():
        deps, session, said = make(QUEUED, channel="chat")
        start_fault_handoff(deps, session)
        await settle(deps)
        return said
    assert asyncio.run(go())[0] == lines.CHAT.FAULT_HANDOFF and "chat" in lines.CHAT.FAULT_HANDOFF


@pytest.mark.parametrize("text", ["hello?", "never mind", "carry on"])
def test_the_gate_drops_every_turn_of_a_faulted_call_even_a_cancel(text):
    deps = SimpleNamespace(mode="active", fault=object(), client=None, waiting_told=False)
    with pytest.raises(StopResponse):
        asyncio.run(gate(deps, text, lambda: None))


def test_new_lines_are_fixed_lines():
    assert {lines.FAULT_HANDOFF, lines.FAULT_RETRY, lines.FAULT_GAVE_UP, lines.FAULT_NO_TEAM} <= set(lines.fixed_lines())
    assert "Goodbye" not in lines.FAULT_GAVE_UP


def test_a_faulted_calls_failed_transfer_in_the_worker_is_tried_again_not_ended(monkeypatch):
    """The worker's mode hook: a faulted call back with the assistant (a queue timeout, a lost connection, a hand-back) gets
    the retry line and one more attempt; the job is not ended."""
    from session_harness import fake_job_ctx, run_shutdown, with_agent
    from synapse.workers import agent
    from synapse.workers.human import FaultHandoff
    monkeypatch.setenv("ESCALATION_HUMANS", "1")
    ctx = fake_job_ctx(monkeypatch, **with_agent(monkeypatch))
    box, built = [], agent.build_session
    monkeypatch.setattr(agent, "build_session", lambda vad, deps: (box.append(deps), built(vad, deps))[1])

    async def go():
        await agent.entrypoint(ctx)
        deps = box[0]
        deps.fault = FaultHandoff()
        deps.fault_tries = 1
        deps.pump.on_mode("waiting")
        deps.pump.on_mode("active")
        await asyncio.sleep(0.05)
        reason = ctx.shutdown_reason
        await run_shutdown(ctx)
        return reason, deps
    reason, deps = asyncio.run(go())
    assert reason is None and lines.FAULT_RETRY in ctx.said and deps.fault_tries == FAULT_TRIES and deps.end_reason == ""


def test_a_hand_back_after_a_fault_clears_it_and_keeps_the_try_count(monkeypatch):
    from session_harness import fake_job_ctx, run_shutdown, with_agent
    from synapse.workers import agent
    from synapse.workers.human import FaultHandoff
    monkeypatch.setenv("ESCALATION_HUMANS", "1")
    ctx = fake_job_ctx(monkeypatch, **with_agent(monkeypatch))
    box, built = [], agent.build_session
    monkeypatch.setattr(agent, "build_session", lambda vad, deps: (box.append(deps), built(vad, deps))[1])

    async def go():
        await agent.entrypoint(ctx)
        deps = box[0]
        deps.fault, deps.fault_tries = FaultHandoff(), 2
        deps.pump.on_mode("passive")
        deps.pump.on_mode("active")
        await asyncio.sleep(0.01)
        await run_shutdown(ctx)
        return deps
    deps = asyncio.run(go())
    assert deps.fault is None and deps.fault_tries == 2 and lines.FAULT_RETRY not in ctx.said


def test_a_hand_back_after_a_fault_resumes_the_flow_engine(monkeypatch):
    from session_harness import fake_job_ctx, run_shutdown, with_agent
    from synapse.workers import agent
    from synapse.workers.human import FaultHandoff
    monkeypatch.setenv("ESCALATION_HUMANS", "1")
    ctx = fake_job_ctx(monkeypatch, **with_agent(monkeypatch))
    box, built = [], agent.build_session
    monkeypatch.setattr(agent, "build_session", lambda vad, deps: (box.append(deps), built(vad, deps))[1])
    resumed = []

    class Engine:
        async def resume(self):
            resumed.append(1)

        async def aclose(self):
            pass

    async def go():
        await agent.entrypoint(ctx)
        deps = box[0]
        deps.fault, deps.engine = FaultHandoff(), Engine()
        deps.pump.on_mode("passive")
        deps.pump.on_mode("active")
        await asyncio.sleep(0.01)
        await run_shutdown(ctx)
    asyncio.run(go())
    assert resumed == [1]


def test_a_hand_back_of_a_call_that_could_not_start_goes_to_a_person_again(monkeypatch):
    """A start fault leaves the caller on hold with no agent and no flow engine: a person's hand-back must not leave them with
    nobody, so the call is queued for a person again."""
    from session_harness import run_shutdown
    from synapse.workers import agent
    monkeypatch.setattr(agent, "reachable", lambda: asyncio.sleep(0, True))
    ctx, asked = _humans_entry(monkeypatch, metadata={"call_id": "c1", "worker_token": "t", "fault": True})
    box, built = [], agent.build_session
    monkeypatch.setattr(agent, "build_session", lambda vad, deps: (box.append(deps), built(vad, deps))[1])

    async def go():
        await agent.entrypoint(ctx)
        await asyncio.sleep(0.01)
        assert asked == [("ai_flag", "cannot_help")]
        ctx.session.current_agent = ctx.start_kwargs["agent"]  # the Holding agent the session runs
        box[0].pump.on_mode("passive")
        box[0].pump.on_mode("active")
        await asyncio.sleep(0.01)
        await run_shutdown(ctx)
    asyncio.run(go())
    assert asked == [("ai_flag", "cannot_help")] * 2


def test_a_retry_left_from_a_fault_a_person_handed_back_never_acts_for_a_later_fault(monkeypatch):
    """A hand-back clears deps.fault while a retry waits: that retry is the old fault's, never the new one's."""
    gate = asyncio.Event()

    async def parked(_):
        await gate.wait()
    monkeypatch.setattr(human, "sleep", parked)

    async def go():
        deps, session, said = make(httpx.ConnectError("down"), QUEUED, QUEUED)
        start_fault_handoff(deps, session)
        old = deps.fault
        await asyncio.wait([old.retry])
        stale = old.retry
        deps.fault = None
        start_fault_handoff(deps, session)
        await settle(deps)
        gate.set()
        await asyncio.wait([stale])
        return deps, stale
    deps, stale = asyncio.run(go())
    assert len(deps.client.calls) == 2 and stale.exception() is None


def test_an_attempt_in_flight_when_a_person_hands_back_says_nothing_after(monkeypatch):
    gate = asyncio.Event()

    class Slow(Client):
        async def escalate(self, trigger, reason, attachment=None):
            self.calls.append((trigger, reason))
            await gate.wait()
            raise httpx.ConnectError("down")

    async def go():
        deps, session, said = make(QUEUED)
        deps.client = Slow(QUEUED)
        start_fault_handoff(deps, session)
        attempt = deps.fault.retry
        await asyncio.sleep(0)
        deps.fault = None
        gate.set()
        await asyncio.wait([attempt])
        return said, attempt
    said, attempt = asyncio.run(go())
    assert attempt.exception() is None and said == [lines.FAULT_HANDOFF]


def test_a_verification_step_drops_every_turn_after_a_fault():
    from synapse.workers.verify import _Step
    ran = []

    async def turn():
        ran.append(1)
    me = SimpleNamespace(done=lambda: False, _closing=False, _deps=SimpleNamespace(fault=object()))
    with pytest.raises(StopResponse):
        asyncio.run(_Step._guarded(me, turn, "down"))
    assert ran == []


def _humans_entry(monkeypatch, at=None, **kw):
    """agent.entrypoint with the humans flag. The session's start runs a ResumeFailed's on_enter as livekit does: inside
    `await session.start`, before the worker sets up staff and the pump. at: {"build"|"start": callback} runs that callback
    while the session is being built (agent.py's `session` still None) or inside its start. Returns (ctx, escalate calls)."""
    at = at or {}
    from session_harness import fake_job_ctx
    from synapse.workers import agent
    from synapse.workers.resume import ResumeFailed
    monkeypatch.setenv("ESCALATION_HUMANS", "1")
    ctx = fake_job_ctx(monkeypatch, **kw)
    asked, built = [], agent.build_session

    async def escalate(trigger, reason, attachment=None):
        asked.append((trigger, reason))
        return {"eid": 1, "mode": "waiting", "directives": []}

    def build(vad, deps):
        deps.client.escalate = escalate
        if "build" in at:
            at["build"]()
        session = built(vad, deps)
        start = session.start

        async def start_and_enter(**skw):
            await start(**skw)
            if "start" in at:
                at["start"]()
            if isinstance(skw["agent"], ResumeFailed):
                monkeypatch.setattr(ResumeFailed, "session", property(lambda _: SimpleNamespace(userdata=deps, say=session.say)))
                await skw["agent"].on_enter()
        session.start = start_and_enter
        return session
    monkeypatch.setattr(agent, "build_session", build)
    return ctx, asked


def _run(ctx):
    from session_harness import run_shutdown
    from synapse.workers import agent

    async def go():
        await agent.entrypoint(ctx)
        await asyncio.sleep(0.01)
        await run_shutdown(ctx)
    asyncio.run(go())


def test_a_resume_that_cannot_read_the_record_queues_the_caller_for_a_person_with_humans_on(monkeypatch):
    async def no_sleep(*a, **kw):
        pass
    monkeypatch.setattr("synapse.workers.resume.asyncio.sleep", no_sleep)
    ctx, asked = _humans_entry(monkeypatch, record=httpx.ConnectError("down"), metadata={"call_id": "c1", "worker_token": "t", "resume": True})
    _run(ctx)
    assert asked == [("ai_flag", "cannot_help")]
    assert lines.FAULT_HANDOFF in ctx.said and lines.FAULT_NO_TEAM not in ctx.said


@pytest.mark.parametrize("when", ["build", "start"])
def test_a_first_report_that_never_lands_while_the_worker_starts_still_queues_the_caller(monkeypatch, when):
    from synapse.workers import agent
    fail = []

    def kept(client, on_fail, **kw):
        fail.append(on_fail)
        return asyncio.sleep(0)
    monkeypatch.setattr(agent, "retry_first_report", kept)
    ctx, asked = _humans_entry(monkeypatch, at={when: lambda: fail[0]()})
    ctx.failing_sids.add("PA_first")
    _run(ctx)
    assert asked == [("ai_flag", "cannot_help")]
    assert lines.FAULT_HANDOFF in ctx.said and lines.FAULT_NO_TEAM not in ctx.said


def test_a_library_error_close_while_the_worker_starts_still_queues_the_caller_and_the_job_stays(monkeypatch):
    from livekit.agents import CloseReason
    box = {}

    def close():
        box["ctx"].session.handlers["close"](SimpleNamespace(reason=CloseReason.ERROR))
    ctx, asked = _humans_entry(monkeypatch, at={"start": close})
    box["ctx"] = ctx
    from session_harness import run_shutdown
    from synapse.workers import agent

    async def go():
        await agent.entrypoint(ctx)
        await asyncio.sleep(0.01)
        ctx.after_start = ctx.shutdown_reason
        await run_shutdown(ctx)
    asyncio.run(go())
    assert asked == [("ai_flag", "cannot_help")] and ctx.after_start is None


@pytest.mark.parametrize("answer,after", [(NOBODY, [lines.FAULT_GAVE_UP, lines.GOODBYE]), (QUEUED, [])])
def test_caller_turns_after_nobody_can_come_hear_the_line_again_then_end_and_never_while_a_person_may_come(answer, after):
    async def go():
        deps, session, said = make(answer)
        deps.staff = SimpleNamespace(live=False)
        session.shutdown, session.userdata = (lambda drain: None), deps
        start_fault_handoff(deps, session)
        await settle(deps)
        n = len(said)
        for _ in range(2):
            with pytest.raises(StopResponse):
                await gate(deps, "hello?", dead_end=lambda: human.fault_turn(deps, session))
        return deps, said[n:]
    deps, said = asyncio.run(go())
    assert said == after and deps.end_reason == ("no_colleague" if after else "")
