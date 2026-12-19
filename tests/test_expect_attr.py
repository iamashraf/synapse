"""The voice worker tells the page to open the PIN pad through the participant attribute synapse.expect.
The value is a fixed enum ("pin" or "" to clear), never text or digits."""
import asyncio
from types import SimpleNamespace

from session_harness import fake_job_ctx, run_shutdown

from synapse.studio.load_agent import load_agent
from synapse.workers import agent
from synapse.workers import verify as verify_mod
from synapse.workers.base import CallDeps, expect_input, settle_expect
from synapse.workers.verify import run_verification


def deps_with(tiers):
    sent = []

    async def publish(kind):
        sent.append(kind)

    class Client:
        async def get_record(self):
            return {"tier": tiers.pop(0) if len(tiers) > 1 else tiers[0]}

    d = CallDeps("c1", Client(), None, channel="voice")
    d.publish_expect = publish
    return d, sent


def test_the_pin_pad_is_asked_for_when_the_caller_is_sent_to_the_keypad():
    d, sent = deps_with(["unverified"])
    assert asyncio.run(run_verification(d, "voice")) == verify_mod._NOT_VERIFIED_VOICE
    assert asyncio.run(run_verification(d, "voice")) == verify_mod._NOT_VERIFIED_VOICE
    assert sent == ["pin", "", "pin"]


def test_the_ask_is_cleared_once_the_caller_is_verified():
    d, sent = deps_with(["unverified"])
    asyncio.run(run_verification(d, "voice"))
    d.client = SimpleNamespace(get_record=lambda: _done({"tier": "voice_verified"}))
    assert asyncio.run(run_verification(d, "voice")) == "verified: voice_verified"
    assert sent == ["pin", ""]


async def _done(v):
    return v


def test_the_attribute_only_ever_carries_the_enum():
    d, sent = deps_with(["unverified"])
    asyncio.run(expect_input(d, "pin"))
    asyncio.run(expect_input(d, "1234 is my pin"))
    assert sent == ["pin", ""]


def test_a_failed_publish_is_swallowed_and_tried_again():
    d, sent = deps_with(["unverified"])

    async def boom(kind):
        raise RuntimeError("room gone")
    d.publish_expect = boom
    asyncio.run(expect_input(d, "pin"))
    assert d.expecting == ""
    d.publish_expect = lambda kind: _done(sent.append(kind))
    asyncio.run(expect_input(d, "pin"))
    assert sent == ["pin"]


def _job(monkeypatch):
    ctx = fake_job_ctx(monkeypatch)
    attrs, box = [], []

    async def set_attrs(a):
        attrs.append(a)
    ctx.room.local_participant = SimpleNamespace(set_attributes=set_attrs)

    def make(*a, **kw):
        box.append(CallDeps(*a, **kw))
        return box[0]
    monkeypatch.setattr(agent, "CallDeps", make)
    return ctx, attrs, box


def test_a_handoff_clears_the_ask(monkeypatch):
    load_agent("lost_card")  # a call pins the whole team
    ctx, attrs, box = _job(monkeypatch)

    async def go():
        await agent.entrypoint(ctx)
        await expect_input(box[0], "pin")
        ctx.session.handlers["conversation_item_added"](SimpleNamespace(item=SimpleNamespace(type="agent_handoff", new_agent_id="lost_card")))
        await asyncio.sleep(0.01)
        seen.extend(a for a in attrs if "synapse.expect" in a)
        await run_shutdown(ctx)
    seen = []
    asyncio.run(go())
    assert seen == [{"synapse.expect": "pin"}, {"synapse.expect": ""}]


def test_the_end_of_the_call_clears_the_ask(monkeypatch):
    ctx, attrs, box = _job(monkeypatch)

    async def go():
        await agent.entrypoint(ctx)
        await expect_input(box[0], "pin")
        await run_shutdown(ctx)
    asyncio.run(go())
    assert [a for a in attrs if "synapse.expect" in a] == [{"synapse.expect": "pin"}, {"synapse.expect": ""}]


def test_the_handoff_span_runs_from_the_handoff_to_the_new_agents_first_speech(monkeypatch, livekit_tracer, mem):
    from livekit.agents.telemetry import set_tracer_provider
    load_agent("lost_card")
    provider, exp = mem
    set_tracer_provider(provider)
    ctx, _attrs, _box = _job(monkeypatch)

    async def go():
        await agent.entrypoint(ctx)
        fire = ctx.session.handlers["conversation_item_added"]
        fire(SimpleNamespace(item=SimpleNamespace(type="agent_handoff", new_agent_id="lost_card", old_agent_id="front_door", created_at=100.0)))
        fire(SimpleNamespace(item=SimpleNamespace(id="i", type="message", role="assistant", text_content="Hi.", metrics={}, created_at=107.0)))
        fire(SimpleNamespace(item=SimpleNamespace(id="j", type="message", role="assistant", text_content="Again.", metrics={}, created_at=108.0)))
        assert [s for s in exp.get_finished_spans() if s.name == "handoff"] == []  # built when the turn closes
        ctx.session.handlers["close"](SimpleNamespace(reason=None))
        await asyncio.sleep(0)
        await run_shutdown(ctx)
    asyncio.run(go())
    (s,) = [s for s in exp.get_finished_spans() if s.name == "handoff"]
    assert (s.attributes["synapse.handoff.from"], s.attributes["synapse.handoff.to"]) == ("front_door", "lost_card")
    assert (s.start_time, s.end_time) == (100 * 10**9, 107 * 10**9)


def test_the_ask_is_cleared_when_call_state_holds_the_tier_after_a_keypad_send():
    d, sent = deps_with(["unverified"])
    asyncio.run(run_verification(d, "strong"))
    asyncio.run(settle_expect(d))
    assert sent == ["pin"]
    d.client = SimpleNamespace(get_record=lambda: _done({"tier": "strong_verified"}))
    asyncio.run(settle_expect(d))
    assert sent == ["pin", ""]


def test_a_record_read_that_never_answers_leaves_the_ask_and_returns(monkeypatch):
    from synapse.workers import base
    monkeypatch.setattr(base, "RECORD_WAIT", 0.05)
    d, sent = deps_with(["unverified"])
    asyncio.run(run_verification(d, "strong"))

    async def never():
        await asyncio.Event().wait()
    d.client = SimpleNamespace(get_record=never)
    asyncio.run(asyncio.wait_for(settle_expect(d), 2))
    assert sent == ["pin"]
