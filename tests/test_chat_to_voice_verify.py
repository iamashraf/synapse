"""A chat that moves to a call (chat+voice) is verified by the voice steps, not by the typed chat check: switch_to_voice drops the
chat gate (its docstring: voice and chat+voice keep the voice steps) and stops a check that is still waiting for a typed answer.
A tier the chat already earned stays on the call record, as for any call (run_verification skips met tiers); the switch itself
never raises it. Against the real call-state (ASGI), as test_chat_verify_worker.py."""
import asyncio
import logging

import httpx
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
