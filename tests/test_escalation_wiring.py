"""The escalation modules wired into the worker: the flag, the hook order, the client calls, the pump's speech."""
import asyncio
import json
from types import SimpleNamespace

import httpx
import pytest
from livekit.agents import StopResponse, llm

from synapse.workers import agent as agent_mod, base, lines
from synapse.workers.base import CallDeps, resolve
from synapse.workers.common import CallStateClient
from synapse.workers.front_door import FrontDoor
from synapse.workers.lost_card import LostCard
from synapse import specialists

pytestmark = pytest.mark.anyio


@pytest.fixture
def anyio_backend():
    return "asyncio"


def names(a):
    return {t.id for t in a.tools}


def test_default_agents_keep_exactly_their_old_tool_sets():
    assert names(FrontDoor()) == {"check_verification", "end_call", "forget_me", "transfer", "verify_caller"}  # 61's verification tools, closing.py's end_call
    assert names(LostCard()) == {"end_call", "list_cards", "request_freeze", "recall_memory", "transfer", "check_balance", "list_transactions", "order_replacement_card"}  # int-3's set


@pytest.mark.parametrize("name", sorted(specialists.names() | {specialists.FRONT_DOOR}))
def test_request_human_is_on_every_agent_when_humans_is_true(name):
    assert "request_human" in names(resolve(name)(humans=True))
    assert "request_human" not in names(resolve(name)())


def test_lines_reexports_escalation_lines():
    assert lines.escalation_line("queued") and set(lines.ESCALATION)


def test_call_deps_defaults_to_active_with_no_pump():
    d = CallDeps("c", None, None)
    assert d.mode == "active" and d.pump is None


async def test_hook_runs_guard_and_verification_before_the_gate(monkeypatch):
    order = []
    monkeypatch.setattr(base, "guard_turn", lambda m, call_id=None: order.append("guard"))

    async def tell(self, ctx):
        order.append("verify")

    async def gate(deps, text, notice=None):
        order.append("gate")
        raise StopResponse()
    monkeypatch.setattr(FrontDoor, "_tell_verification", tell)
    monkeypatch.setattr(base, "gate", gate)
    a = FrontDoor()
    monkeypatch.setattr(FrontDoor, "session", SimpleNamespace(_conversation_item_added=lambda m: None, userdata=SimpleNamespace(
        mode="waiting", digit_pace=None, offer_open=None, call_id="c1", evidence=SimpleNamespace(turn_ended=lambda _message: order.append("turn_ended")))))
    with pytest.raises(StopResponse):
        await a.on_user_turn_completed(llm.ChatContext(), llm.ChatMessage(role="user", content=["hello"]))
    assert order == ["turn_ended", "guard", "verify", "gate"]


def client(handler):
    return CallStateClient("c1", "tok", agent="front_door", transport=httpx.MockTransport(handler))


async def test_directives_polls_with_after_and_a_longer_client_timeout():
    seen = []

    def h(req):
        seen.append(req)
        return httpx.Response(200, json={"directives": [{"seq": 2, "key": "queued"}], "mode": "waiting"})
    c = client(h)
    assert (await c.directives(1, 20.0))["mode"] == "waiting"
    r = seen[0]
    assert r.method == "GET" and r.url.path == "/calls/c1/directives" and r.url.params["after"] == "1"
    assert r.extensions["timeout"]["read"] == 25.0


async def test_cancel_escalation_posts_once_and_does_not_retry():
    n = []

    def h(req):
        n.append(req.url.path)
        return httpx.Response(500)
    with pytest.raises(httpx.HTTPStatusError):
        await client(h).cancel_escalation()
    assert n == ["/calls/c1/escalation/cancel"]


async def test_escalate_returns_the_whole_answer():
    def h(req):
        assert json.loads(req.content) == {"trigger": "caller_request", "reason": "complaint", "attachment": None}
        return httpx.Response(200, json={"mode": "waiting", "directives": [{"seq": 1, "key": "queued"}]})
    assert (await client(h).escalate("caller_request", "complaint", None))["mode"] == "waiting"


async def test_pump_says_through_the_session_in_order_and_survives_a_say_error():
    done, order = [], []

    class Handle:
        def __init__(self, t):
            self.t = t

        def __await__(self):
            order.append("start " + self.t)
            yield from asyncio.sleep(0).__await__()
            order.append("end " + self.t)
            if self.t == "bad":
                raise RuntimeError("closed")
    say = agent_mod.fixed_line_say(SimpleNamespace(say=Handle))
    await asyncio.gather(say("a"), say("bad"))  # never raises
    assert order[0] == "start a"


async def test_pump_does_not_speak_over_a_line_in_progress():
    order = []

    class Handle:
        def __init__(self, t):
            self.t = t

        def __await__(self):
            order.append("start " + self.t)
            yield from asyncio.sleep(0.01).__await__()
            order.append("end " + self.t)
    from synapse.workers.waiting import DirectivePump

    class C:
        n = 0

        async def directives(self, after, wait, mode=None):
            self.n += 1
            if self.n == 1:
                return {"mode": "waiting", "directives": [{"seq": 1, "key": "queued"}, {"seq": 2, "key": "reassure"}]}
            await asyncio.sleep(10)
    p = DirectivePump(C(), agent_mod.fixed_line_say(SimpleNamespace(say=Handle)), lambda m: None)
    t = asyncio.create_task(p.run())
    await asyncio.sleep(0.1)
    t.cancel()
    assert [o.split()[0] for o in order] == ["start", "end", "start", "end"]


def test_humans_follows_the_env_flag_and_defaults_off():
    assert agent_mod.humans_enabled({}) is False and agent_mod.humans_enabled({"ESCALATION_HUMANS": "0"}) is False
    assert agent_mod.humans_enabled({"ESCALATION_HUMANS": "1"}) is True


async def test_no_assistant_line_once_staff_joined_and_lines_resume_after_they_leave():
    from synapse.workers.human import StaffOnCall
    said, cut = [], []

    class H:
        def __init__(self, t):
            self.t, self.fut = t, asyncio.get_event_loop().create_future()
            said.append(t)

        def __await__(self):
            return self.fut.__await__()

        def done(self):
            return self.fut.done()

        def interrupt(self):
            cut.append(self.t)
            self.fut.set_result(None)
    staff = StaffOnCall()
    say = agent_mod.fixed_line_say(SimpleNamespace(say=H), staff)
    t = asyncio.create_task(say("accepted"))  # in flight when the staff voice arrives
    await asyncio.sleep(0)
    staff.joined('agent-human-a')
    await t
    await say("late")  # a directive that trails the join
    assert said == ["accepted"] and cut == ["accepted"]
    staff.left('agent-human-a')
    t = asyncio.create_task(say("back"))
    await asyncio.sleep(0)
    assert said == ["accepted", "back"]
    staff.joined('agent-human-a')
    await t


async def _expired(aw, timeout):
    aw.close()
    raise asyncio.TimeoutError


def _staff_say(wait=10.0, timer=asyncio.wait_for):
    from synapse.workers.human import StaffOnCall
    said = []

    class H:
        def __init__(self, t):
            said.append(t)

        def __await__(self):
            return asyncio.sleep(0).__await__()

        def done(self):
            return True

        def interrupt(self):
            pass
    staff = StaffOnCall(timer)
    return staff, said, agent_mod.fixed_line_say(SimpleNamespace(say=H), staff, wait=wait)


async def test_transfer_line_waits_for_the_person_to_leave_and_is_said_the_moment_they_do():
    staff, said, say = _staff_say()  # wait 10 s: an event, not the timer, ends it
    staff.joined('agent-human-a')
    t = asyncio.create_task(say("passing", wait_staff=True))
    for _ in range(5):
        await asyncio.sleep(0)
    assert said == [] and not t.done()
    staff.left('agent-human-a')
    await asyncio.wait_for(t, 1)
    assert said == ["passing"]


async def test_transfer_line_is_said_anyway_when_the_person_never_leaves():
    staff, said, say = _staff_say(timer=_expired)  # the injected timer runs out at once
    staff.joined('agent-human-a')
    await asyncio.wait_for(say("passing", wait_staff=True), 1)
    assert said == ["passing"]


async def test_transfer_line_is_said_at_once_when_the_person_is_already_gone_or_never_came():
    staff, said, say = _staff_say(wait=30)
    await asyncio.wait_for(say("passing", wait_staff=True), 1)
    staff.joined('agent-human-a')
    staff.left('agent-human-a')
    await asyncio.wait_for(say("again", wait_staff=True), 1)
    assert said == ["passing", "again"]


async def test_other_lines_are_still_dropped_at_once_while_the_person_is_live():
    staff, said, say = _staff_say(wait=30)
    staff.joined('agent-human-a')
    await asyncio.wait_for(say("accepted"), 1)
    assert said == []


async def test_cancelling_the_wait_says_nothing_and_leaks_no_task():
    staff, said, say = _staff_say()
    staff.joined('agent-human-a')
    t = asyncio.create_task(say("passing", wait_staff=True))
    await asyncio.sleep(0)
    before = len(asyncio.all_tasks())
    t.cancel()
    with pytest.raises(asyncio.CancelledError):
        await t
    staff.left('agent-human-a')
    await asyncio.sleep(0)
    assert said == [] and len(asyncio.all_tasks()) < before


async def test_two_staff_one_leaves_is_still_live_and_the_line_waits_for_the_last():
    staff, said, say = _staff_say()
    staff.joined('agent-human-a')
    staff.joined('agent-human-b')
    t = asyncio.create_task(say("passing", wait_staff=True))
    staff.left('agent-human-a')
    for _ in range(5):
        await asyncio.sleep(0)
    assert staff.live and said == [] and not t.done()
    staff.left('agent-human-b')
    await asyncio.wait_for(t, 1)
    assert said == ["passing"] and not staff.live


def test_the_same_identity_joining_twice_counts_once():
    from synapse.workers.human import StaffOnCall
    staff = StaffOnCall()
    staff.joined('agent-human-a')
    staff.joined('agent-human-a')
    staff.left('agent-human-a')
    assert not staff.live
    staff.left('agent-human-z')  # a leave for one never seen changes nothing
    assert not staff.live


async def test_a_status_line_during_the_wait_is_dropped_not_spoken_over_the_person():
    staff, said, say = _staff_say()
    staff.joined('agent-human-a')
    t = asyncio.create_task(say("passing", wait_staff=True))
    await say("reassure")
    assert said == []
    staff.left('agent-human-a')
    await asyncio.wait_for(t, 1)
    assert said == ["passing"]
