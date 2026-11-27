"""A chat that moves to a call (chat+voice) is verified by the voice steps, not by the typed chat check: switch_to_voice drops the
chat gate (its docstring: voice and chat+voice keep the voice steps) and stops a check that is still waiting for a typed answer.
A tier the chat already earned stays on the call record, as for any call (run_verification skips met tiers); the switch itself
never raises it. Against the real call-state (ASGI), as test_chat_verify_worker.py."""
import asyncio
import logging
import time

import httpx
import pytest
from test_chat_expect import ORIGIN
from test_chat_verify_worker import DOB_TEXT, V, NoSession, Rig

from synapse.workers.chat_inbound import ChatReader
from synapse.workers.chat_verify import ChatVerifyGate
from synapse.workers.common import CallStateClient

from synapse.workers import verify as verify_mod
from synapse.workers.agent import switch_to_voice
from synapse.workers.base import CallDeps

SWITCH = '{"channel":"chat+voice"}'


class Session:
    def __init__(self):
        self.input = self.output = self
        self.audio = []

    def set_audio_enabled(self, on):
        self.audio.append(on)


class VoiceRig(Rig):
    """The Rig with real CallDeps (switch_to_voice needs channel and lines) and a recorder in place of the voice steps."""
    task = None

    async def start(self, run=True):
        await self.start_call()
        self.deps = CallDeps(self.cid, self.client, None, channel="chat")
        self.deps.chat_gate = self.gate
        self.expects = []

        async def publish(kind):
            self.expects.append(kind)
        self.deps.publish_expect = publish
        self.voice_steps = []

        async def steps(deps, *, strong, voice=True):  # stands in for the LiveKit task group: records what would run
            self.voice_steps.append({"strong": strong, "voice": voice})
        self.mp.setattr(verify_mod, "build_verification", steps)
        if run:
            self.task = asyncio.create_task(verify_mod.run_verification(self.deps, "strong"))
            await self.asked(V.ASK_ID)

    async def start_call(self):
        self.call = (await self.http.post("/calls", json={"channel": "chat"})).json()
        self.cid = self.call["call_id"]
        self.client = CallStateClient(self.cid, self.app.state.calls[self.cid]["worker_token"], agent="front_door", base_url=ORIGIN,
                                      transport=httpx.ASGITransport(app=self.app))
        self.gate = ChatVerifyGate(self.client, lambda who, text: self.posts.append((who, text)) or True)
        self.reader = ChatReader(self.client, NoSession(), lambda who, text: self.posts.append((who, text)) or True, gate=self.gate)
        self.task = None


def voice_rig(fn):
    def wrapper(tmp_path, monkeypatch, caplog):
        caplog.set_level(logging.DEBUG)

        async def go():
            r = VoiceRig(tmp_path, monkeypatch)
            try:
                await fn(r)
            finally:
                if r.task:
                    r.task.cancel()
                    await asyncio.gather(r.task, return_exceptions=True)
                await r.http.aclose()
                await r.client.aclose()
        asyncio.run(go())
    wrapper.__name__ = fn.__name__
    return wrapper


@voice_rig
async def test_a_switch_mid_check_stops_the_typed_check_and_runs_the_voice_steps(r):
    await r.start()
    await r.type("my id is C1001")
    await r.asked(V.ASK_DOB)
    s = Session()
    switch_to_voice(s, r.deps, SWITCH)
    assert r.deps.chat_gate is None and r.deps.channel == "chat+voice" and s.audio == [True, True]
    result = await asyncio.wait_for(r.task, 5)  # the typed check no longer waits out its 360 s
    assert r.voice_steps == [{"strong": True, "voice": True}]  # voiceprint first, then the spoken date of birth
    assert r.tier() == "unverified"  # the half-done chat check (an ID, no date, no code) earned nothing
    assert result == verify_mod._NOT_VERIFIED_VOICE and r.expects == ["pin"]  # the steps failed here: the keypad is the fallback
    assert "chat_expect" not in r.app.state.calls[r.cid]  # the private chat field is closed on the page


@voice_rig
async def test_a_switch_before_any_check_runs_the_voice_steps_and_never_asks_in_the_chat(r):
    await r.start(run=False)
    switch_to_voice(Session(), r.deps, SWITCH)
    assert await asyncio.wait_for(verify_mod.run_verification(r.deps, "strong"), 5) == verify_mod._NOT_VERIFIED_VOICE  # bounded: a kept gate would wait 360 s
    assert r.voice_steps == [{"strong": True, "voice": True}]
    assert ("agent", V.ASK_ID) not in r.posts and r.tier() == "unverified"


@voice_rig
async def test_a_tier_earned_in_the_chat_stays_and_the_switch_never_raises_one(r):
    await r.start()
    await r.type("my id is C1001")
    await r.asked(V.ASK_DOB)
    await r.type(DOB_TEXT)
    await r.asked(V.ASK_CODE)
    await r.type(r.code())
    assert await r.task == "verified: strong_verified"  # ID, date of birth and the one-time code: strong, as ADR 0079 sets
    switch_to_voice(Session(), r.deps, SWITCH)
    assert r.tier() == "strong_verified" and r.deps.chat_gate is None
    assert await verify_mod.run_verification(r.deps, "strong") == "verified: strong_verified"
    assert r.voice_steps == []  # met already: no step runs, as for any call (test_verify_flow)


@voice_rig
async def test_a_refused_switch_leaves_the_typed_check_running(r):
    await r.start()
    switch_to_voice(Session(), r.deps, '{"channel":"voice"}')  # not chat -> chat+voice: ignored
    assert r.deps.chat_gate is r.gate and r.gate.step == "id" and not r.task.done()


# --- a stopped gate stays stopped: the races of a switch while a call-state request is on its way -------------------------------------------------

def paused(r, name, when=lambda *a: True):
    """Wraps one client method so the call waits on `go` once it is entered; returns (entered, go)."""
    entered, go, real = asyncio.Event(), asyncio.Event(), getattr(r.client, name)

    async def wrapper(*a, **kw):
        if when(*a):
            entered.set()
            await go.wait()
        return await real(*a, **kw)
    r.mp.setattr(r.client, name, wrapper)
    return entered, go


def leg_ok(r):
    """The test dispatcher can set room metadata, so call-state's voice-leg route runs as in production."""
    import test_voice_callstate
    r.mp.setattr(test_voice_callstate.NoDispatch, "set_room_metadata", lambda self, room, meta: None, raising=False)


def voice_leg(r):
    return r.http.post(f"/calls/{r.cid}/voice-leg", headers={"X-Keypad-Token": r.call["keypad_token"]})


async def join(r, sid="PA_leg"):
    """The voice leg's caller joins: the worker's participant_connected handler sets the sid, then reports it."""
    r.client.caller_sid = sid
    await r.client.caller_joined(sid)


def asked_after(r, n, line):
    return ("agent", line) in r.posts[n:]


@voice_rig
async def test_a_switch_while_the_code_is_being_sent_never_asks_for_it_or_opens_the_field(r):
    await r.start()
    await r.type("my id is C1001")
    await r.asked(V.ASK_DOB)
    entered, go = paused(r, "chat_verify_start")
    typing = asyncio.create_task(r.type(DOB_TEXT))
    await asyncio.wait_for(entered.wait(), 5)
    n = len(r.posts)
    switch_to_voice(Session(), r.deps, SWITCH)
    go.set()
    await typing
    await asyncio.wait_for(r.task, 5)
    assert not asked_after(r, n, V.ASK_CODE) and r.gate.step is None
    assert "chat_expect" not in r.app.state.calls[r.cid]  # the private field stays closed: nothing can be typed as a code
    assert (await r.type(r.code())).status_code == 422 and r.tier() == "unverified"  # the late code is a plain number: refused, no tier


@voice_rig
async def test_a_switch_while_the_first_ask_is_on_its_way_leaves_no_ask_open(r):
    await r.start(run=False)
    entered, go = paused(r, "chat_expect", when=lambda kind: kind == "id")
    r.task = asyncio.create_task(verify_mod.run_verification(r.deps, "strong"))
    await asyncio.wait_for(entered.wait(), 5)
    switch_to_voice(Session(), r.deps, SWITCH)
    go.set()
    await asyncio.wait_for(r.task, 5)
    await asyncio.sleep(0.05)
    assert ("agent", V.ASK_ID) not in r.posts and r.gate.step is None
    assert "chat_expect" not in r.app.state.calls[r.cid]


@voice_rig
async def test_a_switch_while_a_wrong_code_is_checked_posts_no_retry_and_reopens_nothing(r):
    await r.start()
    await r.type("my id is C1001")
    await r.asked(V.ASK_DOB)
    await r.type(DOB_TEXT)
    await r.asked(V.ASK_CODE)
    entered, go = paused(r, "chat_verify_code")
    wrong = "000000" if r.code() != "000000" else "111111"
    typing = asyncio.create_task(r.type(wrong))
    await asyncio.wait_for(entered.wait(), 5)
    n = len(r.posts)
    switch_to_voice(Session(), r.deps, SWITCH)
    go.set()
    await typing
    await asyncio.wait_for(r.task, 5)
    assert not asked_after(r, n, V.CODE_RETRY) and r.gate.step is None
    assert "chat_expect" not in r.app.state.calls[r.cid] and r.tier() == "unverified"


@voice_rig
async def test_a_typed_secret_that_lands_after_the_switch_reaches_no_gate(r):
    await r.start()
    await r.type("my id is C1001")
    await r.asked(V.ASK_DOB)
    stored = await r.http.post(f"/calls/{r.cid}/messages", json={"text": DOB_TEXT}, headers={"X-Keypad-Token": r.call["keypad_token"]})
    assert stored.status_code < 300  # the row was taken while the field was open; the reader sees it only after the switch
    n = len(r.posts)
    switch_to_voice(Session(), r.deps, SWITCH)
    await asyncio.wait_for(r.task, 5)
    for ev in await r.client.chat_inbound(r.reader.cursor, 1):
        await r.reader.handle(ev)  # NoSession: a model turn would raise
    assert r.posts[n:] == []  # no placeholder from the gate, no prompt, no model line
    assert r.app.state.otp_outbox.get(r.cid) is None and r.tier() == "unverified"  # no code was sent for it


@voice_rig
async def test_a_tier_earned_while_the_switch_lands_skips_the_voice_steps(r):
    await r.start()
    r.app.state.calls[r.cid]["record"].tier = "strong_verified"  # the page's own form verified the call while the chat check waited
    switch_to_voice(Session(), r.deps, SWITCH)
    assert await asyncio.wait_for(r.task, 5) == "verified: strong_verified"
    assert r.voice_steps == []  # the tier is read again after the gate stops: no voice question for a verified caller


@voice_rig
async def test_the_voice_leg_withdraws_a_code_sent_in_the_chat(r):
    leg_ok(r)
    await r.start()
    await r.type("my id is C1001")
    await r.asked(V.ASK_DOB)
    await r.type(DOB_TEXT)
    await r.asked(V.ASK_CODE)
    code = r.code()
    assert code
    assert (await voice_leg(r)).status_code == 200
    assert r.app.state.otp_outbox.get(r.cid) is None  # the demo phone stops showing it
    live = r.app.state.bank.execute("SELECT COUNT(*) FROM otp WHERE call_id=? AND used=0", (r.cid,)).fetchone()[0]
    assert live == 0  # no route can consume it any more, whoever holds it


@voice_rig
async def test_a_refusal_that_lands_after_the_switch_posts_no_line(r):
    await r.start()
    await r.type("my id is C1001")
    await r.asked(V.ASK_DOB)
    entered, go = asyncio.Event(), asyncio.Event()

    async def refused(*a):  # call-state answers after the switch: this date is locked
        entered.set()
        await go.wait()
        return {"refused": "locked"}
    r.mp.setattr(r.client, "chat_verify_start", refused)
    typing = asyncio.create_task(r.type(DOB_TEXT))
    await asyncio.wait_for(entered.wait(), 5)
    n = len(r.posts)
    switch_to_voice(Session(), r.deps, SWITCH)
    go.set()
    await typing
    await asyncio.wait_for(r.task, 5)
    assert r.posts[n:] == []  # no "Sorry, I can't check" in a call that has moved on


@voice_rig
async def test_a_code_check_refused_by_call_state_after_the_voice_leg_posts_no_line(r):
    """The real order: the code check is on its way, call-state takes the voice leg, the worker switches; call-state then
    refuses the check (409 caller not joined: a chat+voice call needs a joined caller) and the client raises."""
    leg_ok(r)
    r.mp.setattr(verify_mod, "JOIN_WAIT", 0.3)  # the caller never joins here: the re-read gives up fast
    await r.start()
    await r.type("my id is C1001")
    await r.asked(V.ASK_DOB)
    await r.type(DOB_TEXT)
    await r.asked(V.ASK_CODE)
    code = r.code()
    entered, go = paused(r, "chat_verify_code")
    typing = asyncio.create_task(r.type(code))
    await asyncio.wait_for(entered.wait(), 5)
    n = len(r.posts)
    assert (await voice_leg(r)).status_code == 200
    switch_to_voice(Session(), r.deps, SWITCH)
    go.set()
    await typing
    await asyncio.wait_for(r.task, 5)
    assert r.posts[n:] == [] and r.tier() == "unverified"  # no "Sorry, I can't check" in a call that has moved on


@voice_rig
async def test_a_gate_stopped_before_it_runs_returns_at_once_and_asks_nothing(r):
    await r.start(run=False)
    switch_to_voice(Session(), r.deps, SWITCH)
    await asyncio.wait_for(r.gate.run(), 5)  # never waits out its 360 s
    assert ("agent", V.ASK_ID) not in r.posts and r.gate.step is None and "chat_expect" not in r.app.state.calls[r.cid]


@voice_rig
async def test_a_switch_while_a_date_re_ask_is_on_its_way_leaves_no_ask_open(r):
    await r.start()
    await r.type("my id is C1001")
    await r.asked(V.ASK_DOB)
    entered, go = paused(r, "chat_expect", when=lambda kind: kind == "dob")  # the re-ask after an unreadable date
    typing = asyncio.create_task(r.type("sometime in spring"))
    await asyncio.wait_for(entered.wait(), 5)
    switch_to_voice(Session(), r.deps, SWITCH)
    await asyncio.wait_for(r.task, 5)  # run() closes the field first
    go.set()
    await typing  # then the re-ask lands
    await asyncio.sleep(0.05)
    assert "chat_expect" not in r.app.state.calls[r.cid] and r.gate.step is None


# --- production order: call-state takes the voice leg, the worker switches, then the caller joins -------------------------------------------------

@voice_rig
async def test_in_production_order_the_voice_steps_run_once_the_caller_joins(r):
    leg_ok(r)
    await r.start()
    await r.type("my id is C1001")
    await r.asked(V.ASK_DOB)
    assert (await voice_leg(r)).status_code == 200  # call-state: chat+voice, no caller bound yet
    switch_to_voice(Session(), r.deps, SWITCH)
    await asyncio.sleep(0.3)
    assert not r.task.done() and r.voice_steps == []  # waiting for the caller, not falling to the keypad
    await join(r)
    assert await asyncio.wait_for(r.task, 5) == verify_mod._NOT_VERIFIED_VOICE  # the stand-in steps verify nobody
    assert r.voice_steps == [{"strong": True, "voice": True}]  # the voiceprint step ran, after the join
    assert r.tier() == "unverified" and r.expects == ["pin"]


@voice_rig
async def test_in_production_order_a_switch_before_the_check_also_waits_for_the_caller(r):
    leg_ok(r)
    await r.start(run=False)
    assert (await voice_leg(r)).status_code == 200
    switch_to_voice(Session(), r.deps, SWITCH)
    task = asyncio.create_task(verify_mod.run_verification(r.deps, "strong"))
    await asyncio.sleep(0.3)
    await join(r)
    assert await asyncio.wait_for(task, 5) == verify_mod._NOT_VERIFIED_VOICE
    assert r.voice_steps == [{"strong": True, "voice": True}]


@voice_rig
async def test_a_caller_who_never_joins_gets_the_keypad_within_the_bound_and_no_tier(r):
    leg_ok(r)
    r.mp.setattr(verify_mod, "JOIN_WAIT", 0.5)
    await r.start()
    assert (await voice_leg(r)).status_code == 200
    switch_to_voice(Session(), r.deps, SWITCH)
    t0 = asyncio.get_running_loop().time()
    assert await asyncio.wait_for(r.task, 5) == verify_mod._NOT_VERIFIED_VOICE  # fails closed: the keypad
    assert asyncio.get_running_loop().time() - t0 < 3  # no hang past the bound
    assert r.voice_steps == [] and r.tier() == "unverified"



@pytest.mark.parametrize("chat_seconds", [0.2, 0.8])  # 0.8 > JOIN_WAIT: the bound starts at the first "caller not joined", not at the check's start
def test_the_join_bound_starts_when_the_caller_is_first_missing(tmp_path, monkeypatch, caplog, chat_seconds):
    @voice_rig
    async def body(r):
        leg_ok(r)
        r.mp.setattr(verify_mod, "JOIN_WAIT", 0.5)
        await r.start()
        await asyncio.sleep(chat_seconds)  # the caller spends a while in the chat check first
        assert (await voice_leg(r)).status_code == 200
        switch_to_voice(Session(), r.deps, SWITCH)
        await asyncio.sleep(0.1)
        await join(r)
        await asyncio.wait_for(r.task, 5)
        assert r.voice_steps == [{"strong": True, "voice": True}]
    body(tmp_path, monkeypatch, caplog)


# --- the wait itself, against a stand-in call-state: bounded polling, only the one refusal, only on chat+voice, and the end of the call ------------

class NotJoined:
    """get_record answers call-state's 409 "caller not joined" (or `status`/`detail`) every time and counts the reads."""

    def __init__(self, status=409, detail="caller not joined"):
        self.reads, self.status, self.detail = 0, status, detail

    async def get_record(self):
        import httpx
        self.reads += 1
        req = httpx.Request("GET", "http://callstate/calls/c1/record")
        raise httpx.HTTPStatusError("refused", request=req, response=httpx.Response(self.status, json={"detail": self.detail}, request=req))


def waiting_deps(monkeypatch, client, channel="chat+voice", wait=3.0):
    monkeypatch.setattr(verify_mod, "JOIN_WAIT", wait)
    steps, published = [], []

    async def fake_steps(deps, *, strong, voice=True):
        steps.append(voice)
    monkeypatch.setattr(verify_mod, "build_verification", fake_steps)
    d = CallDeps("c1", client, None, channel=channel)

    async def publish(kind):
        published.append(kind)
    d.publish_expect = publish
    return d, steps, published


def test_the_wait_polls_at_most_about_once_a_second(monkeypatch):
    client = NotJoined()
    d, steps, _ = waiting_deps(monkeypatch, client, wait=3.0)
    t0 = time.monotonic()
    assert asyncio.run(verify_mod.run_verification(d, "strong")) == verify_mod._NOT_VERIFIED_VOICE
    took = time.monotonic() - t0
    assert 2.5 < took < 5 and steps == []
    assert client.reads <= 3 + 5  # a 0.25 s start doubling to 1 s: one call-state audit row per read, about one a second (no hot spin)


@pytest.mark.parametrize("status,detail", [(500, "boom"), (409, "reverify-other"), (403, "refused")])
def test_any_other_refusal_ends_the_wait_at_once(monkeypatch, status, detail):
    client = NotJoined(status, detail)
    d, steps, _ = waiting_deps(monkeypatch, client, wait=3.0)
    t0 = time.monotonic()
    asyncio.run(verify_mod.run_verification(d, "strong"))
    assert time.monotonic() - t0 < 1 and client.reads <= 2  # the first read, and the final one


def test_a_voice_call_never_waits_for_a_join(monkeypatch):
    client = NotJoined()
    d, _, _ = waiting_deps(monkeypatch, client, channel="voice", wait=3.0)
    t0 = time.monotonic()
    asyncio.run(verify_mod.run_verification(d, "strong"))
    assert time.monotonic() - t0 < 1  # a voice call's caller is joined before any step: a 409 there is not a wait


def test_the_wait_ends_with_the_call_and_publishes_nothing(monkeypatch):
    client = NotJoined()
    d, steps, published = waiting_deps(monkeypatch, client, wait=30.0)

    async def go():
        task = asyncio.create_task(verify_mod.run_verification(d, "strong"))
        await asyncio.sleep(0.4)
        reads, t = client.reads, time.monotonic()
        d.ended.set()  # the job shuts down or the room disconnects (agent.py)
        await asyncio.wait_for(task, 2)
        return client.reads - reads, time.monotonic() - t
    extra, took = asyncio.run(go())
    assert took < 0.5 and extra <= 2  # stops at once: no more polling of an ended call
    assert steps == [] and published == []  # no keypad ask to a call that is over


def test_the_room_disconnect_and_the_job_shutdown_mark_the_call_ended(monkeypatch):
    from session_harness import run_shutdown
    from test_expect_attr import _job

    from synapse.workers import agent
    for end in ("disconnect", "shutdown"):
        ctx, _, box = _job(monkeypatch)

        async def go():
            await agent.entrypoint(ctx)
            assert not box[0].ended.is_set()
            if end == "disconnect":
                ctx.room.emit("disconnected", "client initiated")
            else:
                await run_shutdown(ctx)
            assert box[0].ended.is_set(), end
        asyncio.run(go())
