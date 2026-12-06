"""Owner rule: a fault never ends a call. The assistant hands the call to a person (the existing escalation, trigger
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


def make(*answers, channel="voice"):
    said = []
    deps = SimpleNamespace(client=Client(*answers), call_id="c1", mode="active", pump=None, engine=Engine(), fault=None,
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


def test_nobody_free_never_says_keep_helping_and_tries_again_then_stays_open():
    async def go():
        deps, session, said = make(NOBODY)
        start_fault_handoff(deps, session)
        await settle(deps)
        return deps, said
    deps, said = asyncio.run(go())
    assert len(deps.client.calls) == FAULT_TRIES
    assert said == [lines.FAULT_HANDOFF, *[lines.FAULT_RETRY] * (FAULT_TRIES - 1), lines.FAULT_GAVE_UP]
    assert lines.escalation_line("nobody") not in said and deps.end_reason == ""


def test_nobody_then_a_person_queued_on_the_retry():
    async def go():
        deps, session, said = make(NOBODY, QUEUED)
        start_fault_handoff(deps, session)
        await settle(deps)
        return deps, said
    deps, said = asyncio.run(go())
    assert said == [lines.FAULT_HANDOFF, lines.FAULT_RETRY, lines.escalation_line("queued")] and deps.mode == "waiting"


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
    deps, said = asyncio.run(go(_status(404)))  # no route (the humans flag off): no retry changes that
    assert len(deps.client.calls) == 1 and said == [lines.FAULT_HANDOFF, lines.FAULT_GAVE_UP]


def test_the_escalation_cap_is_final_and_never_asked_around():
    async def go():
        deps, session, said = make(CAPPED)
        start_fault_handoff(deps, session)
        await settle(deps)
        return deps, said
    deps, said = asyncio.run(go())
    assert len(deps.client.calls) == 1 and said == [lines.FAULT_HANDOFF, lines.FAULT_GAVE_UP]


def test_the_pumps_dead_end_on_a_faulted_call_retries_instead_of_ending():
    """A transfer that fails later (the queue's timeout) reaches the pump's dead end: no goodbye, one more try."""
    async def go():
        deps, session, said = make(QUEUED)
        start_fault_handoff(deps, session)
        await settle(deps)
        engine = deps.engine
        handled = await end_call_no_colleague(deps, session)
        await settle(deps)
        return deps, said, handled, engine
    deps, said, handled, engine = asyncio.run(go())
    assert handled is True and NO_COLLEAGUE not in said and len(deps.client.calls) == 2
    assert said[-2:] == [lines.FAULT_RETRY, lines.escalation_line("queued")]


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
    assert {lines.FAULT_HANDOFF, lines.FAULT_RETRY, lines.FAULT_GAVE_UP} <= set(lines.fixed_lines())
    assert "Goodbye" not in lines.FAULT_GAVE_UP


def test_a_faulted_calls_failed_transfer_in_the_worker_is_tried_again_not_ended(monkeypatch):
    """The worker's mode hook: a faulted call back with the assistant (a queue timeout, a lost connection, a hand-back) gets
    the retry line and one more attempt; the job is not ended."""
    from session_harness import fake_job_ctx, run_shutdown
    from synapse.workers import agent
    from synapse.workers.human import FaultHandoff
    monkeypatch.setenv("ESCALATION_HUMANS", "1")
    ctx = fake_job_ctx(monkeypatch)
    box, built = [], agent.build_session
    monkeypatch.setattr(agent, "build_session", lambda vad, deps: (box.append(deps), built(vad, deps))[1])

    async def go():
        await agent.entrypoint(ctx)
        deps = box[0]
        deps.fault = FaultHandoff()
        deps.fault.tries = 1
        deps.pump.on_mode("waiting")
        deps.pump.on_mode("active")
        await asyncio.sleep(0.05)  # the retries run on the instant clock
        reason = ctx.shutdown_reason
        await run_shutdown(ctx)
        return reason, deps
    reason, deps = asyncio.run(go())
    assert reason is None and lines.FAULT_RETRY in ctx.said and deps.fault.tries == FAULT_TRIES and deps.end_reason == ""


def test_a_verification_step_drops_every_turn_after_a_fault():
    from synapse.workers.verify import _Step
    ran = []

    async def turn():
        ran.append(1)
    me = SimpleNamespace(done=lambda: False, _closing=False, _deps=SimpleNamespace(fault=object()))
    with pytest.raises(StopResponse):
        asyncio.run(_Step._guarded(me, turn, "down"))
    assert ran == []
