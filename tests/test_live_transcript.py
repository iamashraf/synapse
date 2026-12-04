"""The worker's live transcript: the partial poster (latest wins, masked, paced), the caller's interim text and its
secret windows, and the assistant's words paced by a real TranscriptSynchronizer through a barge-in."""
import asyncio
import json
from types import SimpleNamespace

import numpy as np
from fake_io import FakeAudioOutput
from livekit import rtc

from synapse.guard import cue_state, mask_partial
from synapse.workers import live_transcript
from synapse.workers.live_transcript import CallerInterim, MaskedSink, PartialPoster, install


class Client:
    call_id = "c1"

    def __init__(self, status=204, delay=0.0):
        self.sent, self.status, self.delay, self.inflight, self.most = [], status, delay, 0, 0

    async def partial(self, who, seg, rev, text, held):
        self.inflight += 1
        self.most = max(self.most, self.inflight)
        await asyncio.sleep(self.delay)
        self.inflight -= 1
        self.sent.append((who, seg, rev, text, held))
        return self.status


def run(coro):
    return asyncio.run(coro)


async def drive(poster, seconds):
    t = asyncio.create_task(poster.run())
    await asyncio.sleep(seconds)
    t.cancel()


def test_latest_wins_and_text_is_masked_before_it_leaves(monkeypatch):
    monkeypatch.setattr(live_transcript, "INTERVAL", 0.01)
    c = Client()
    p = PartialPoster(c, "tok_Zq81Lm40Rt")

    async def go():
        for raw in ("my card is 4", "my card is 4 1 1 7 and the ", "my card is 4 1 1 7 and the fee tok_Zq81Lm40Rt is "):
            p.put("caller", "aaa", raw)
        await drive(p, 0.05)
    run(go())
    assert len(c.sent) == 1  # only the newest text was sent
    who, seg, rev, text, held = c.sent[0]
    assert (who, seg, rev) == ("caller", "aaa", 0) and not any(ch.isdigit() for ch in text) and "Zq81" not in text


def test_an_unchanged_masked_text_is_not_sent_again_and_revs_rise(monkeypatch):
    monkeypatch.setattr(live_transcript, "INTERVAL", 0.01)
    c = Client()
    p = PartialPoster(c)

    async def go():
        p.put("agent", "aaa", "hello the")
        await drive(p, 0.03)
        p.put("agent", "aaa", "hello ther")  # the same shown text: "hello"
        await drive(p, 0.03)
        p.put("agent", "aaa", "hello there you ")
        await drive(p, 0.03)
        p.put("agent", "bbb", "next ")
        await drive(p, 0.03)
    run(go())
    assert [(s, r, t) for _, s, r, t, _ in c.sent] == [("aaa", 0, "hello"), ("aaa", 1, "hello there you"), ("bbb", 0, "next")]


def test_one_request_in_flight_and_a_busy_answer_pauses_the_speaker(monkeypatch):
    monkeypatch.setattr(live_transcript, "INTERVAL", 0.01)
    c = Client(status=429, delay=0.02)
    p = PartialPoster(c)

    async def go():
        p.put("agent", "aaa", "one more ")
        p.put("caller", "bbb", "and me ")
        await drive(p, 0.1)
        p.put("agent", "aaa", "one more word ")
        await drive(p, 0.1)  # still inside the 1 s pause: nothing sent for the agent
    run(go())
    assert c.most == 1
    assert [w for w, *_ in c.sent] == ["agent", "caller"]


def test_a_finished_segment_is_never_sent_again(monkeypatch):
    monkeypatch.setattr(live_transcript, "INTERVAL", 0.01)
    c = Client()
    p = PartialPoster(c)

    async def go():
        p.put("agent", "aaa", "the unspoken rest ")
        p.finish("agent", "aaa")
        p.put("agent", "aaa", "the unspoken rest of it ")
        await drive(p, 0.05)
    run(go())
    assert c.sent == []


def test_caller_interim_is_sent_masked_and_never_inside_a_secret_window(monkeypatch):
    """P5: with the PIN pad asked for, or a sensitive-digit cue live, zero caller partials are sent."""
    monkeypatch.setattr(live_transcript, "INTERVAL", 0.01)
    c = Client()
    p = PartialPoster(c)
    deps = SimpleNamespace(expecting="")
    heard = CallerInterim(p, deps, "c-secret")
    ev = lambda t, final=False: SimpleNamespace(transcript=t, is_final=final)  # noqa: E731

    async def go():
        cue_state.end("c-secret")
        heard.heard(ev("it is 4 8 2 1 thanks "))
        await drive(p, 0.03)
        heard.heard(ev("final words ", True))  # finals are not partials
        deps.expecting = "pin"
        heard.heard(ev("four eight two one okay "))
        await drive(p, 0.03)
        deps.expecting = ""
        cue_state.step("c-secret", "please say your pin")
        heard.heard(ev("four eight two one okay now "))
        await drive(p, 0.03)
        cue_state.end("c-secret")
    run(go())
    assert len(c.sent) == 1 and not any(ch.isdigit() for ch in c.sent[0][3])


def test_cue_state_live_reads_without_counting():
    cue_state.end("c-live")
    assert cue_state.live("c-live") is False
    cue_state.step("c-live", "what is your pin")
    for _ in range(20):
        assert cue_state.live("c-live") is True
    cue_state.end("c-live")


def _frames(seconds, rate=24000, tick=0.05):
    n = int(rate * tick)
    return [rtc.AudioFrame(data=np.zeros(n, dtype=np.int16).tobytes(), sample_rate=rate, num_channels=1, samples_per_channel=n)
            for _ in range(int(seconds / tick))]


def test_a_barge_in_shows_only_what_was_played():
    """P7 with the SDK's real TranscriptSynchronizer: the caller cuts in a third of the way through. Every partial the
    sink saw, as it would be sent (masked, its unfinished last word held), is a prefix of what was played; the unplayed
    words never reach it; and the played transcript the session keeps (posted as the final, truncated) is that prefix.
    The synchroniser hands a word over half way through playing it, so the raw text may run one word ahead: the hold-back
    of the unfinished last word is what keeps it off the screen."""
    words = "your new card arrives within five working days and we will text you when it is on its way to you".split()

    async def go():
        speaker = FakeAudioOutput()
        session = SimpleNamespace(output=SimpleNamespace(audio=speaker, transcription=None))
        seen = []
        poster = SimpleNamespace(put=lambda who, seg, raw: seen.append(raw))
        sink = install(session, poster)
        finished = []
        session.output.audio.on("playback_finished", lambda ev: finished.append(ev))
        for w in words:
            await session.output.transcription.capture_text(w + " ")
        session.output.transcription.flush()
        for f in _frames(3.0):
            await session.output.audio.capture_frame(f)
        session.output.audio.flush()
        await asyncio.sleep(1.0)
        session.output.audio.clear_buffer()  # the caller spoke: playback stops here
        await asyncio.sleep(0.3)
        return seen, finished, sink

    seen, finished, sink = run(go())
    played = finished[0].synchronized_transcript
    assert finished[0].interrupted and played and len(played.split()) < len(words) - 3
    shown = [mask_partial(s)[0] for s in seen]
    assert shown and all(played.startswith(s) for s in shown), (played, shown[-3:])
    assert all(len(s.split()) <= len(played.split()) + 1 for s in seen)  # the raw text: at most the word being played
    assert "way" not in " ".join(seen)
    assert sink.take_seg() is not None  # the segment was flushed at the cut: its final finds its seg


def test_install_sends_nothing_to_the_room():
    """P9: the sink is the end of the chain; it has no next text output (the room's would be)."""
    run(_install_sends_nothing())


async def _install_sends_nothing():
    speaker = FakeAudioOutput()
    session = SimpleNamespace(output=SimpleNamespace(audio=speaker, transcription=None))
    sink = install(session, SimpleNamespace(put=lambda *a: None))
    assert isinstance(sink, MaskedSink) and sink.next_in_chain is None
    chain, out = [], session.output.transcription
    while out is not None:
        chain.append(type(out).__name__)
        out = out.next_in_chain
    assert chain == ["GeneratedTap", "_SyncedTextOutput", "MaskedSink"]
    assert install(SimpleNamespace(output=SimpleNamespace()), None) is None  # no audio output: nothing to pace


def test_the_worker_wires_speaking_edges_partials_and_the_final_seg(monkeypatch):
    from session_harness import fake_job_ctx
    from synapse.workers import agent

    async def go():
        ctx = fake_job_ctx(monkeypatch)
        ctx.job.metadata = json.dumps({"call_id": "c1", "worker_token": "tok-live-transcript-test", "channel": "voice"})
        await agent.entrypoint(ctx)
        h = ctx.session.handlers
        for state in ("speaking", "speaking", "listening"):
            h["user_state_changed"](SimpleNamespace(new_state=state, old_state=""))
        h["user_input_transcribed"](SimpleNamespace(transcript="I lost my card ", is_final=False))
        await asyncio.sleep(0.4)
        item = SimpleNamespace(id="i0", type="message", role="user", text_content="I lost my card", metrics={})
        h["conversation_item_added"](SimpleNamespace(item=item))
        await asyncio.sleep(0.05)
        return ctx
    ctx = run(go())
    assert ("caller", True) in ctx.speaking and ctx.speaking.count(("caller", True)) == 1 and ("caller", False) in ctx.speaking
    assert [(w, t) for w, _, _, t, _ in ctx.partials] == [("caller", "I lost my card")]


class _TwoLines:
    FIRST = "Hello, thanks for calling the bank today."
    LINE = "Here is a long answer that the agent reads out for several seconds before the caller stops it."


def test_on_a_real_session_each_final_gets_its_own_seg_and_a_cut_line_is_the_played_text():
    """install() on a real AgentSession (virtual clock): two lines, the caller stops the second. Each assistant item takes
    the seg its own partials used, and the interrupted item's text is what was played: every partial shown for it is a
    prefix of it, and it never holds the line's unplayed end."""
    import virtual_clock
    from voice_session import Speech, run_voice_session

    from livekit.agents import Agent

    puts: list[tuple[str, str]] = []
    finals: list[tuple[str, bool, str | None]] = []
    generated: list[str | None] = []

    class Talker(Agent):
        def __init__(self):
            super().__init__(instructions="test")

        async def on_enter(self):
            await asyncio.sleep(0.3)  # after install: the worker's greeting may race it, this test's lines do not
            self.session.say(_TwoLines.FIRST)
            self.session.say(_TwoLines.LINE)

    def after_start(session):
        sink = install(session, SimpleNamespace(put=lambda who, seg, raw: puts.append((seg, raw))))

        @session.on("conversation_item_added")
        def _(ev):
            if ev.item.type == "message" and ev.item.role == "assistant":
                finals.append((ev.item.text_content, bool(ev.item.interrupted), sink.take_seg()))
                generated.append(" ".join(sink.take_generated()))

    async def go():
        return await run_voice_session(Talker(), [Speech("Stop.", 8.5, 8.9)], tts_seconds=6.0, can_pause=True, settle=6.0,
                                       after_start=after_start)
    virtual_clock.run(go())
    assert [(t == _TwoLines.FIRST, cut) for t, cut, _ in finals] == [(True, False), (False, True)]
    (first, _, seg1), (cut_text, _, seg2) = finals
    assert seg1 and seg2 and seg1 != seg2
    assert cut_text and _TwoLines.LINE.startswith(cut_text.strip()) and len(cut_text) < len(_TwoLines.LINE) - 20
    for seg, text in ((seg1, first), (seg2, cut_text)):
        shown = [mask_partial(raw)[0] for s, raw in puts if s == seg]
        assert shown and all(text.startswith(x) for x in shown), (seg, shown[-2:], text)
    assert not any("caller stops it" in raw for _, raw in puts)
    assert [g.strip() if g else g for g in generated] == [_TwoLines.FIRST, _TwoLines.LINE]  # the cue window reads the whole reply


def test_a_final_that_comes_before_its_flush_claims_its_seg():
    sink = MaskedSink(SimpleNamespace(put=lambda *a: None))

    async def go():
        await sink.capture_text("one segment ")
        seg = sink.take_seg()  # the item came while the words were still being forwarded
        sink.flush()
        await sink.capture_text("the next ")
        sink.flush()
        return seg, sink.take_seg()
    first, second = run(go())
    assert first and second and first != second


def test_an_orphan_segment_never_shifts_later_finals():
    """A segment that flushed with no item (nothing played) must not push every later final onto the previous seg, nor
    make the cue window read the previous reply: both takes drain."""
    sink = MaskedSink(SimpleNamespace(put=lambda *a: None))
    sink.tap = live_transcript.GeneratedTap(SimpleNamespace(capture_text=lambda t: asyncio.sleep(0), flush=lambda: None,
                                                            on_attached=lambda: None, on_detached=lambda: None))

    async def segment(text):
        await sink.tap.capture_text(text)
        await sink.capture_text(text)
        sink.tap.flush()
        seg = sink.seg
        sink.flush()
        return seg

    async def go():
        await segment("orphan ")
        b = await segment("please say your pin ")
        first = (sink.take_seg(), sink.take_generated())
        c = await segment("thanks ")
        return b, c, first, (sink.take_seg(), sink.take_generated())
    b, c, (seg1, gen1), (seg2, gen2) = run(go())
    assert seg1 == b and seg2 == c
    assert "please say your pin " in gen1 and gen2 == ["thanks "]


def test_a_greeting_playing_at_install_leaves_the_synchroniser_quiet_and_the_next_line_paced():
    """The worker installs right after session.start, while the greeting plays on the bare sink. Its playback events must
    not reach a synchroniser that never counted it: that logged `playback_finished called more times than playback
    segments were captured` and `on_playback_started called after start_fut is set`, and paced the next line from the
    greeting's start. The chain goes in once the greeting is over; the next line is still paced into its own seg."""
    import virtual_clock
    from voice_session import run_voice_session

    from livekit.agents import Agent

    puts: list[tuple[str, str]] = []

    class Greeter(Agent):
        def __init__(self):
            super().__init__(instructions="test")

        async def on_enter(self):
            self.session.say(_TwoLines.FIRST)  # as the worker's greeting: playing when install runs

    def after_start(session):
        install(session, SimpleNamespace(put=lambda who, seg, raw: puts.append((seg, raw))))

        async def later():
            await asyncio.sleep(4.0)
            session.say(_TwoLines.LINE)
        asyncio.get_running_loop().create_task(later())

    async def go():
        return await run_voice_session(Greeter(), [], tts_seconds=2.0, settle=9.0, after_start=after_start)
    run = virtual_clock.run(go())
    noisy = [line for line in run.logs if "more times than playback segments" in line or "after start_fut" in line]
    assert noisy == []
    assert puts and {seg for seg, _ in puts} and all(not raw.startswith("Hello") for _, raw in puts)
    assert len({seg for seg, _ in puts}) == 1 and _TwoLines.LINE.startswith(puts[-1][1].strip())
