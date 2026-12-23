"""Worker chat text mode: the channel comes from dispatch metadata only; chat words and no audio; the same safety."""
import asyncio
import json
import time
from types import SimpleNamespace

import httpx
import pytest

from synapse.workers import lines
from synapse.workers.agent import room_options
from synapse.workers.common import parse_channel
from synapse.workers.confirm import ConfirmedAction
from tests.fake_llm import call
from tests.session_harness import lost_card_harness


def ctx(meta):
    return SimpleNamespace(job=SimpleNamespace(metadata=meta))


@pytest.mark.parametrize("meta,want", [
    (json.dumps({"call_id": "c", "worker_token": "t", "channel": "chat"}), "chat"),
    (json.dumps({"channel": "chat+voice"}), "chat+voice"),
    (json.dumps({"channel": "voice"}), "voice"),
    (json.dumps({"call_id": "c"}), "voice"),
    (json.dumps({"channel": "video"}), "voice"),
    (json.dumps({"channel": ["chat"]}), "voice"),
    ("not json", "voice"), ("", "voice"), (None, "voice"), ("[]", "voice")])
def test_parse_channel(meta, want):
    assert parse_channel(ctx(meta)) == want


def test_chat_lines_differ_and_are_written():
    chat, voice = lines.for_channel("chat"), lines.for_channel("voice")
    assert lines.for_channel("chat+voice") is voice and voice is lines
    assert chat.readback("debit", "1111") == "I'll freeze your debit card ending 1111. Shall I go ahead?"
    assert chat.readback("debit", "1111") != voice.readback("debit", "1111")
    for text in (chat.KEYPAD_ENTRY, chat.MODEL_TROUBLE, chat.MODEL_CLOSING, chat.readback("debit", "1111"), chat.frozen_line("debit", "1111")):
        assert not any(w in text.lower() for w in (" say", "hear", "call back", "calling"))
    with pytest.raises(ValueError):
        chat.readback("debit", "11x1")
    assert chat.FREEZE_FAILED == voice.FREEZE_FAILED


def test_room_options_chat_has_no_room_text_input_and_audio_io_that_entrypoint_starts_off():
    o = room_options("c1", "chat")
    assert o.get_text_input_options() is None and o.get_audio_input_options() is not None
    assert room_options("c1") == room_options("c1", "voice")
    assert room_options("c1").get_text_input_options() is None
    # a chat caller leaving the room (or never in it) is not the end of the call: only a voice-only call closes on it
    assert [room_options("c1", c).close_on_disconnect for c in ("voice", "chat", "chat+voice")] == [True, False, False]


def test_confirm_endpointing_only_for_audio():
    def th(channel):
        async def make():
            t = ConfirmedAction("r", None, None, decide=None, ask_again="a", channel=channel)
            return t._turn_handling if hasattr(t, "_turn_handling") else t.turn_handling
        return asyncio.run(make())
    assert "endpointing" in str(th("voice")) and "endpointing" in str(th("chat+voice"))
    assert "endpointing" not in str(th("chat"))


def test_lost_card_flow_in_text_mode(tmp_path):
    h = lost_card_harness(tmp_path, channel="chat",
                          responses=[call("freeze my debit card", "request_freeze", card="card-1")])
    h.run("freeze my debit card")
    assert h.card() == "active"
    h.run("Yes please")
    assert lines.CHAT.readback("debit", "1111") in h.assistant_texts()
    assert [a for a in h.allowed_actions() if a in ("request_freeze", "confirm_freeze", "freeze_card")] == \
        ["request_freeze", "confirm_freeze", "freeze_card"]
    assert h.card("card-1") == "frozen" and lines.CHAT.frozen_line("debit", "1111") in h.assistant_texts()
    assert lines.CHAT.PROMPT_NOTE in h.session.current_agent.instructions
    assert h.speaker is None


def _entry(monkeypatch, channel):
    import json

    from synapse.workers import agent
    from tests.session_harness import fake_job_ctx
    ctx = fake_job_ctx(monkeypatch)
    ctx.job.metadata = json.dumps({"call_id": "c1", "worker_token": "t", "channel": channel})
    asyncio.run(agent.entrypoint(ctx))
    return ctx


def test_chat_starts_audio_off_and_metadata_switch_enables_it_once(monkeypatch):
    ctx = _entry(monkeypatch, "chat")
    s, (fire,) = ctx.session, ctx.room_handlers["room_metadata_changed"]
    assert (s.input.audio_enabled, s.output.audio_enabled) == (False, False)
    ctx.set_room_metadata('{"channel":"chat+voice"}')
    assert (s.input.audio_enabled, s.output.audio_enabled) == (True, True)
    s.input.set_audio_enabled(False)
    ctx.set_room_metadata('{"channel":"chat+voice"}')
    assert s.input.audio_enabled is False


@pytest.mark.parametrize("channel", ["voice", "chat", "chat+voice"])
def test_entrypoint_starts_the_session_with_no_room_text_input(monkeypatch, channel):
    assert _entry(monkeypatch, channel).start_kwargs["room_options"].get_text_input_options() is None


def test_voice_call_continued_in_chat_starts_the_reader_once_and_outlives_its_caller_leaving_the_room(monkeypatch):
    """Continue in chat: call-state's chat leg sets the room to chat+voice and the caller leaves the room for the chat page.
    The same job starts reading the chat (from the call's own cursor) and no longer closes when the caller leaves."""
    from synapse.workers import agent
    from tests.session_harness import fake_job_ctx
    readers = []

    class Rec:
        def __init__(self, *a, **kw):
            readers.append(kw["cursor"])

        async def run(self):
            pass
    monkeypatch.setattr(agent, "ChatReader", Rec)
    ctx = fake_job_ctx(monkeypatch, consumed=3, active="front_door")
    ctx.job.metadata = json.dumps({"call_id": "c1", "worker_token": "t", "channel": "voice"})

    async def go():
        await agent.entrypoint(ctx)
        opts = SimpleNamespace(close_on_disconnect=True)
        ctx.session.room_io = SimpleNamespace(_options=opts)  # RoomIO's own copy of the options (stay_when_caller_leaves)
        assert readers == [] and ctx.start_kwargs["room_options"].close_on_disconnect is True
        for raw in ("", "not json", '{"channel":"chat"}', '{"channel":"voice"}'):  # only chat+voice adds the chat
            ctx.set_room_metadata(raw)
        assert readers == [] and opts.close_on_disconnect is True
        ctx.set_room_metadata('{"channel":"chat+voice"}')
        ctx.set_room_metadata('{"channel":"chat+voice"}')
        await asyncio.sleep(0.01)
        assert readers == [3] and opts.close_on_disconnect is False
        assert ctx.shutdown_reason is None
    asyncio.run(go())


def _deps(channel):
    from types import SimpleNamespace

    from synapse.workers.agent import switch_to_voice
    from synapse.workers.base import CallDeps
    calls = []
    s = SimpleNamespace(input=SimpleNamespace(set_audio_enabled=lambda v: calls.append(("in", v))),
                        output=SimpleNamespace(set_audio_enabled=lambda v: calls.append(("out", v))))
    return switch_to_voice, s, CallDeps("c1", SimpleNamespace(channel=channel), None, channel=channel), calls


@pytest.mark.parametrize("raw", [None, "", "not json", "[]", '{"channel":"bogus"}', '{"channel":5}', '{"x":1}', '{"channel":"voice"}',
                                 '{"channel":"chat"}'])
def test_garbage_or_downgrade_metadata_is_ignored(raw):
    from synapse.workers import lines
    fn, s, d, calls = _deps("chat")
    fn(s, d, raw)
    assert calls == [] and d.channel == "chat" and d.lines is lines.CHAT


def test_valid_switch_sets_voice_lines_and_chat_plus_voice_never_downgrades():
    import sys

    from synapse.workers import lines
    fn, s, d, calls = _deps("chat")
    fn(s, d, '{"channel":"chat+voice"}')
    assert calls == [("in", True), ("out", True)] and d.channel == "chat+voice" and d.lines is sys.modules[lines.__name__]
    fn(s, d, '{"channel":"chat"}')
    fn(s, d, '{"channel":"voice"}')
    assert d.channel == "chat+voice" and len(calls) == 2


def test_the_switch_drops_the_written_chat_note_from_the_agent_prompt():
    from types import SimpleNamespace

    from synapse.providers.factory import voice_prefix_sha
    from synapse.workers import lines
    fn, s, d, _ = _deps("chat")
    s.current_agent = SimpleNamespace(_base_instructions="You are an agent.\n\n" + lines.CHAT.PROMPT_NOTE, tools=[SimpleNamespace(id="t1")])
    d.evidence.prefix_sha = "stale"
    fn(s, d, '{"channel":"chat+voice"}')
    assert s.current_agent._base_instructions == "You are an agent."
    assert d.evidence.prefix_sha == voice_prefix_sha("You are an agent.", ["t1"])  # the rows after the switch name the prefix they send


def test_voice_call_ignores_the_switch():
    fn, s, d, calls = _deps("voice")
    fn(s, d, '{"channel":"chat+voice"}')
    assert calls == [] and d.channel == "voice"


def _turns(monkeypatch, channel, steps):
    """Run the entrypoint, then play steps through the real conversation_item_added listener; returns the posted lines."""
    from types import SimpleNamespace

    from synapse.workers import agent

    async def go():
        ctx = _entry_ctx(monkeypatch, channel)
        await agent.entrypoint(ctx)
        fire, client = ctx.session.handlers["conversation_item_added"], ctx.client
        for n, (kind, text) in enumerate(steps):
            if kind == "switch":
                ctx.set_room_metadata('{"channel":"chat+voice"}')
                continue
            if kind == "typed":
                client.typed_ids.add(f"item_{n}")
            role = "assistant" if kind == "agent" else "user"
            fire(SimpleNamespace(item=SimpleNamespace(id=f"item_{n}", type="message", role=role, text_content=text, metrics={})))
        await asyncio.sleep(0.05)
        return [(w, o) for w, _, o in ctx.lines]
    return asyncio.run(go())


def _entry_ctx(monkeypatch, channel):
    import json

    from tests.session_harness import fake_job_ctx
    ctx = fake_job_ctx(monkeypatch)
    ctx.job.metadata = json.dumps({"call_id": "c1", "worker_token": "t", "channel": channel})
    return ctx


def test_pure_chat_call_every_line_is_chat(monkeypatch):
    got = _turns(monkeypatch, "chat", [("typed", "a"), ("agent", "b"), ("typed", "c"), ("agent", "d")])
    assert got == [("caller", "chat"), ("agent", "chat")] * 2


def test_voice_call_every_line_is_voice(monkeypatch):
    got = _turns(monkeypatch, "voice", [("audio", "a"), ("agent", "b")])
    assert got == [("caller", "voice"), ("agent", "voice")]


def test_switched_call_lines_follow_each_turns_origin_never_chat_plus_voice(monkeypatch):
    got = _turns(monkeypatch, "chat", [("typed", "a"), ("agent", "b"), ("switch", ""), ("audio", "c"), ("agent", "d"),
                                       ("typed", "e"), ("agent", "f")])
    assert got == [("caller", "chat"), ("agent", "chat"), ("caller", "voice"), ("agent", "voice"),
                   ("caller", "chat"), ("agent", "chat")]
    assert all(o in ("chat", "voice") for _, o in got)


def test_spoken_turn_committed_inside_a_typed_turns_hook_keeps_its_own_origin(monkeypatch):
    """The reader awaits the agent's hook (a call-state read) before generate_reply; an audio turn committed in that
    window must stay voice and the typed turn chat. A shared 'next caller turn is typed' slot swapped them."""
    from contextlib import asynccontextmanager
    from types import SimpleNamespace

    from livekit.agents import llm

    from synapse.workers import agent
    from synapse.workers.chat_inbound import ChatReader

    async def go():
        ctx = _entry_ctx(monkeypatch, "chat+voice")
        await agent.entrypoint(ctx)
        listeners = [ctx.session.handlers["conversation_item_added"]]

        def emit(item):
            for f in list(listeners):
                f(SimpleNamespace(item=item))

        class Hook:
            async def on_user_turn_completed(self, turn_ctx, msg):
                await asyncio.sleep(0)
                emit(llm.ChatMessage(role="user", content=["SPOKEN"]))

        class Sess:
            current_agent, history = Hook(), SimpleNamespace(copy=lambda: None)
            userdata = SimpleNamespace(call_id="c1")

            def on(self, name, f):
                listeners.append(f)

            def off(self, name, f):
                listeners.remove(f)

            @asynccontextmanager
            async def _claim_user_turn(self):
                yield

            async def interrupt(self):
                pass

            def generate_reply(self, user_input):
                emit(user_input if isinstance(user_input, llm.ChatMessage) else llm.ChatMessage(role="user", content=[user_input]))
                emit(llm.ChatMessage(role="assistant", content=["REPLY"]))

        r = ChatReader(ctx.client, Sess(), lambda w, t: True, item_wait=1)
        await r.handle({"id": 1, "text": "TYPED"})
        await asyncio.sleep(0.05)
        assert r.cursor == 1 and ctx.client.typed_ids == set()
        return [(t, o) for _, t, o in ctx.lines]
    assert asyncio.run(go()) == [("SPOKEN", "voice"), ("TYPED", "chat"), ("REPLY", "chat")]


def _chat_entry(monkeypatch, *, metadata="", present=()):
    """A chat call's entrypoint with no caller participant (POST /calls mints a chat call no room token)."""
    import json
    from types import SimpleNamespace

    from synapse.workers import agent
    from tests.session_harness import fake_job_ctx
    monkeypatch.setattr(agent, "CALLER_JOIN_TIMEOUT", 0.2)
    readers = []

    class Rec:
        def __init__(self, *a, **kw):
            readers.append(kw["cursor"])

        async def run(self):
            pass
    monkeypatch.setattr(agent, "ChatReader", Rec)
    ctx = fake_job_ctx(monkeypatch, participant=None)
    ctx.job.metadata = json.dumps({"call_id": "c1", "worker_token": "t", "channel": "chat"})
    ctx.room.metadata = metadata
    ctx.room.remote_participants = {p: SimpleNamespace(identity=i, sid=p) for i, p in present}
    ctx.readers = readers
    return ctx


def test_pure_chat_call_with_no_participant_starts_the_reader(monkeypatch):
    from synapse.workers import agent
    ctx = _chat_entry(monkeypatch)
    asyncio.run(agent.entrypoint(ctx))
    assert ctx.shutdown_reason is None and ctx.session_started and ctx.readers == [0]
    assert "connected" in ctx.events and ctx.sids == []
    assert (ctx.session.input.audio_enabled, ctx.session.output.audio_enabled) == (False, False)


def test_voice_call_still_waits_for_its_caller(monkeypatch):
    import json

    from synapse.workers import agent
    from tests.session_harness import fake_job_ctx
    monkeypatch.setattr(agent, "CALLER_JOIN_TIMEOUT", 0.2)
    for channel in ("voice", "chat+voice"):
        ctx = fake_job_ctx(monkeypatch, participant=None)
        ctx.job.metadata = json.dumps({"call_id": "c1", "worker_token": "t", "channel": channel})
        asyncio.run(agent.entrypoint(ctx))
        assert ctx.shutdown_reason == "caller never joined" and not ctx.session_started


def test_metadata_already_chat_plus_voice_at_start_switches_once(monkeypatch):
    from synapse.workers import agent
    ctx = _chat_entry(monkeypatch, metadata='{"channel":"chat+voice"}')
    asyncio.run(agent.entrypoint(ctx))
    s = ctx.session
    assert (s.input.audio_enabled, s.output.audio_enabled) == (True, True)
    s.input.set_audio_enabled(False)
    ctx.set_room_metadata('{"channel":"chat+voice"}')
    assert s.input.audio_enabled is False


def test_chat_call_reports_the_voice_legs_caller_when_it_joins_or_is_already_there(monkeypatch):
    from types import SimpleNamespace

    from synapse.workers import agent
    ctx = _chat_entry(monkeypatch, present=[("caller-c1", "PA_early"), ("someone", "PA_x")])

    async def go():
        await agent.entrypoint(ctx)
        await asyncio.sleep(0.01)
        ctx.room.emit("participant_connected", SimpleNamespace(identity="caller-c1", sid="PA_early"))
        ctx.room.emit("participant_connected", SimpleNamespace(identity="caller-c1", sid="PA_voice"))
        await asyncio.sleep(0.01)
    asyncio.run(go())
    assert ctx.sids == ["PA_early", "PA_voice"] and ctx.client.caller_sid == "PA_voice"


def _mixed(monkeypatch, steps, channel="chat+voice"):
    """The entrypoint's real listener and a real ChatReader on a fake session. Steps: ("audio", text) a spoken caller item;
    ("agent", text) an agent line; ("spoken_stop", line) a spoken turn the hook stops (no caller item, then its fixed line);
    ("typed", text) a typed turn replied to; ("typed_stop", line) a typed turn the hook stops after saying line;
    ("typed_lost", text) a typed turn the session records only after item_wait; ("late", "") that item, then a reply."""
    from contextlib import asynccontextmanager
    from types import SimpleNamespace

    from livekit.agents import StopResponse, llm

    from synapse.workers import agent, chat_inbound
    from synapse.workers.chat_inbound import ChatReader
    monkeypatch.setattr(chat_inbound, "STOPPED_WAIT", 0.01)

    async def go():
        ctx = _entry_ctx(monkeypatch, channel)
        await agent.entrypoint(ctx)
        listeners, lost = [ctx.session.handlers["conversation_item_added"]], []

        def emit(item):
            for f in list(listeners):
                f(SimpleNamespace(item=item))

        def say(role, text):
            emit(llm.ChatMessage(role=role, content=[text]))

        class Sess:
            mode = None
            userdata = SimpleNamespace(call_id="c1")

            class current_agent:
                @staticmethod
                async def on_user_turn_completed(turn_ctx, msg):
                    if Sess.mode[0] == "typed_stop":
                        say("assistant", Sess.mode[1])
                        raise StopResponse()

            history = SimpleNamespace(copy=lambda: None)

            def on(self, name, f):
                listeners.append(f)

            def off(self, name, f):
                listeners.remove(f)

            @asynccontextmanager
            async def _claim_user_turn(self):
                yield

            async def interrupt(self):
                pass

            def generate_reply(self, user_input):
                if Sess.mode[0] == "typed_lost":
                    lost.append(user_input)
                    return
                emit(user_input)
                say("assistant", "REPLY " + user_input.text_content)

        r = ChatReader(ctx.client, Sess(), lambda w, t: True, item_wait=0.01)
        for n, (kind, text) in enumerate(steps):
            Sess.mode = (kind, text)
            if kind in ("typed", "typed_stop", "typed_lost"):
                await r.handle({"id": n + 1, "text": text if kind != "typed_stop" else "yes"})
            elif kind == "spoken_stop":
                say("assistant", text)
            elif kind == "late":
                emit(lost[0])
                say("assistant", "REPLY " + lost[0].text_content)
            else:
                say("user" if kind == "audio" else "assistant", text)
        await asyncio.sleep(0.05)
        return [(t, o) for _, t, o in ctx.lines]
    return asyncio.run(go())


def test_spoken_request_then_typed_yes_the_fixed_line_is_chat(monkeypatch):
    got = _mixed(monkeypatch, [("audio", "freeze my card"), ("agent", "READBACK"), ("typed_stop", "FROZEN")])
    assert got == [("freeze my card", "voice"), ("READBACK", "voice"), ("FROZEN", "chat")]


def test_typed_request_then_spoken_yes_the_fixed_line_is_chat(monkeypatch):
    got = _mixed(monkeypatch, [("typed", "freeze my card"), ("spoken_stop", "FROZEN")])
    assert got == [("freeze my card", "chat"), ("REPLY freeze my card", "chat"), ("FROZEN", "chat")]


def test_typed_item_recorded_after_item_wait_is_still_chat(monkeypatch):
    got = _mixed(monkeypatch, [("typed_lost", "freeze my card"), ("audio", "hello?"), ("agent", "HI"), ("late", "")])
    assert got == [("hello?", "voice"), ("HI", "chat"), ("freeze my card", "chat"), ("REPLY freeze my card", "chat")]


def test_spoken_turns_on_chat_plus_voice_go_back_to_voice_but_a_stopped_one_is_chat(monkeypatch):
    got = _mixed(monkeypatch, [("typed", "a"), ("audio", "b"), ("agent", "c"), ("spoken_stop", "FROZEN")])
    assert got == [("a", "chat"), ("REPLY a", "chat"), ("b", "voice"), ("c", "voice"), ("FROZEN", "chat")]


def test_typed_request_spoken_turn_between_then_spoken_yes_the_fixed_line_is_chat(monkeypatch):
    got = _mixed(monkeypatch, [("typed", "freeze my card"), ("audio", "which one?"), ("agent", "the debit"),
                               ("spoken_stop", "FROZEN")])
    assert got[-3:] == [("which one?", "voice"), ("the debit", "voice"), ("FROZEN", "chat")]


def test_voice_only_call_with_a_stopped_spoken_turn_stays_voice(monkeypatch):
    got = _turns(monkeypatch, "voice", [("audio", "freeze my card"), ("agent", "READBACK"), ("agent", "FROZEN")])
    assert got == [("caller", "voice"), ("agent", "voice"), ("agent", "voice")]


def test_reader_waits_for_its_own_item_not_any_caller_item(monkeypatch):
    """A spoken item recorded during the typed turn is not the typed turn: with its own item never recorded the cursor holds."""
    from contextlib import asynccontextmanager
    from types import SimpleNamespace

    from livekit.agents import llm

    from synapse.workers.chat_inbound import ChatReader
    listeners = []

    def emit(item):
        for f in list(listeners):
            f(SimpleNamespace(item=item))

    class Sess:
        userdata = SimpleNamespace(call_id="c1")

        class current_agent:
            @staticmethod
            async def on_user_turn_completed(turn_ctx, msg):
                emit(llm.ChatMessage(role="user", content=["SPOKEN"]))

        history = SimpleNamespace(copy=lambda: None)

        def on(self, name, f):
            listeners.append(f)

        def off(self, name, f):
            listeners.remove(f)

        @asynccontextmanager
        async def _claim_user_turn(self):
            yield

        async def interrupt(self):
            pass

        def generate_reply(self, user_input):
            emit(llm.ChatMessage(role="assistant", content=["REPLY"]))

    src = SimpleNamespace(typed_ids=set(), acks=[])

    async def ack_chat(eid):
        src.acks.append(eid)
    src.ack_chat = ack_chat
    posted = []
    r = ChatReader(src, Sess(), lambda w, t: posted.append((w, t)) or True, item_wait=0.05)
    asyncio.run(r.handle({"id": 1, "text": "TYPED"}))
    assert ("agent", lines.CHAT.RESEND) in posted  # only the dropped path says it: taking the SPOKEN item as its own would not
    assert r.cursor == 1 and src.acks == [1]  # workers-1:L3: the turn was not recorded, so it is dropped after one try, not held


def test_chat_call_reports_a_voice_leg_caller_already_in_the_room_with_no_join_event(monkeypatch):
    from synapse.workers import agent
    ctx = _chat_entry(monkeypatch, present=[("caller-c1", "PA_early"), ("someone", "PA_x")])
    asyncio.run(agent.entrypoint(ctx))
    assert ctx.sids == ["PA_early"] and ctx.client.caller_sid == "PA_early"


def _ending_chat_job(monkeypatch, hold_post=False):
    """agent.entrypoint for a chat call whose current agent is a real KnowledgeAgent holding an unposted answer record
    (its real _take and _flushing). The long-poll parks until `ended` is set, then answers 409. hold_post: the record's
    post waits for `release`."""
    from synapse.workers import agent
    from synapse.workers.knowledge import Grounding
    from synapse.workers.knowledge_record import _no_tokens
    from tests.session_harness import fake_job_ctx
    ctx = fake_job_ctx(monkeypatch)
    ctx.job.metadata = json.dumps({"call_id": "c1", "worker_token": "t", "channel": "chat"})
    ctx.ended, ctx.release, ctx.stored = asyncio.Event(), asyncio.Event(), []

    class Client(agent.CallStateClient):
        async def chat_inbound(self, after, wait):
            await ctx.ended.wait()
            raise httpx.HTTPStatusError("x", request=httpx.Request("GET", "http://x"), response=httpx.Response(409))
    monkeypatch.setattr(agent, "CallStateClient", Client)

    class Knowledge:
        async def record(self, rec):
            if hold_post:
                await ctx.release.wait()
            ctx.stored.append(rec["answer_id"])
            ctx.events.append("answer record")
    ka = Grounding.__new__(Grounding)
    ka._open, ka._flushing, ka._tokens = {"answer_id": "a1", "call_id": "c1"}, set(), _no_tokens()
    ka._deps = SimpleNamespace(knowledge=Knowledge())
    ctx.knowledge_agent = SimpleNamespace(grounding=ka)
    shutdown = ctx.shutdown
    ctx.shutdown = lambda reason="": ctx.events.append(f"shutdown: {reason}") or shutdown(reason)
    return ctx


def test_chat_job_posts_its_last_answer_then_ends_within_seconds_of_the_call_ending(monkeypatch, clock_bound):
    """A chat call has no participant to leave the room, so LiveKit would close it only at its empty_timeout (minutes):
    the worker ends its own job when call-state says the call ended, and posts the last answer record first."""
    from synapse.workers import agent
    from tests.session_harness import run_shutdown
    ctx = _ending_chat_job(monkeypatch)

    async def go():
        await agent.entrypoint(ctx)
        ctx.session.current_agent = ctx.knowledge_agent
        await asyncio.sleep(0.2)
        assert ctx.shutdown_reason is None
        t = time.monotonic()
        ctx.ended.set()
        while ctx.shutdown_reason is None and time.monotonic() - t < 3:
            await asyncio.sleep(0.01)
        assert ctx.shutdown_reason == "call ended"
        assert not clock_bound or time.monotonic() - t < 1
        await run_shutdown(ctx)
    asyncio.run(go())
    i = ctx.events.index("answer record")
    assert ctx.events[i + 1] == "shutdown: call ended" and ctx.stored == ["a1"]
    assert {"save", "closed"} <= set(ctx.events[i + 2:])


def test_room_gone_while_the_early_flush_posts_still_stores_the_record_once(monkeypatch):
    """call-state deletes the chat room at the end: the job can shut down (room disconnected) while call_over is posting.
    The shutdown cancels the reader mid-post; the post goes on and the shutdown's flush waits for it."""
    from synapse.workers import agent
    from tests.session_harness import run_shutdown
    ctx = _ending_chat_job(monkeypatch, hold_post=True)

    async def go():
        await agent.entrypoint(ctx)
        ctx.session.current_agent = ctx.knowledge_agent
        ctx.ended.set()
        await asyncio.sleep(0.2)
        assert ctx.knowledge_agent.grounding._open is None and ctx.stored == []
        shutting = asyncio.create_task(run_shutdown(ctx))
        await asyncio.sleep(0.2)
        ctx.release.set()
        await asyncio.wait_for(shutting, 5)
    asyncio.run(go())
    assert ctx.stored == ["a1"] and "save" in ctx.events and "closed" in ctx.events
