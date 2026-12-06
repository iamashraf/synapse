"""The live transcript: words as they are played (the assistant) or heard (the caller, with a streaming STT), masked here
before they leave the worker, posted to call-state as one replaceable partial per speaker.

Room text output stays off (agent.room_options): nothing here writes to the room. The assistant's words come from our
own TranscriptSynchronizer, which paces them to the audio actually played, so after a barge-in the partial stops near
where the audio stopped and the item's text is the played text."""
import asyncio
import logging
import secrets
import time
from collections import deque

from livekit.agents.voice import io
from livekit.agents.voice.transcription import TranscriptSynchronizer

from synapse.errlog import task_failed
from synapse.guard import cue_state, mask_partial

log = logging.getLogger(__name__)

INTERVAL = 0.25  # seconds between sends: at most 4/s per speaker, call-state allows 10/s per call
PAUSE = 1.0  # seconds a speaker is paused after a 429 or 5xx; no retry
GONE_PAUSE = 60.0  # seconds after a 404: a call-state from before /partial existed (a rolling deploy)
SEND_CHARS = 2000  # the most call-state takes; a longer line sends its masked end, so it keeps moving


def new_seg() -> str:
    return "".join(secrets.choice("abcdefghijklmnopqrstuvwxyz") for _ in range(12))  # letters only (callstate SEG)


class PartialPoster:
    """Latest wins, nothing queued: one slot per speaker, one request in flight per call, separate from the finals queue
    so a partial can never delay or displace a final. The text is masked here (guard.mask_partial) on the whole segment
    text every time; an unchanged masked text is not sent."""

    def __init__(self, client, worker_token: str = "", clock=time.monotonic):
        self.client, self.token, self.clock = client, worker_token, clock
        self.slots: dict[str, tuple[str, str]] = {}  # who -> (seg, raw text)
        self.sent: dict[str, tuple[str, str, bool]] = {}  # who -> (seg, masked text, held) last sent
        self.revs: dict[str, tuple[str, int]] = {}  # who -> (seg, last rev)
        self.paused: dict[str, float] = {}
        self.done: set[str] = set()  # segs whose final was queued: never sent again
        self.wake = asyncio.Event()

    def put(self, who: str, seg: str, raw: str) -> None:
        if seg in self.done:
            return
        self.slots[who] = (seg, raw)
        self.wake.set()

    def finish(self, who: str, seg: str | None) -> None:
        """The final for this speaker's segment is queued: drop its pending text."""
        if seg:
            self.done.add(seg)
        if seg is None or self.slots.get(who, ("",))[0] == seg:
            self.slots.pop(who, None)

    async def send_one(self, who: str) -> None:
        seg, raw = self.slots[who]
        if seg in self.done:
            del self.slots[who]
            return
        if self.paused.get(who, 0.0) > self.clock():
            return  # kept for after the pause, unless a newer text replaces it
        del self.slots[who]  # before the send: a text that arrives while it is in flight waits in the slot
        text, held = mask_partial(raw, (self.token,))
        text = text[-SEND_CHARS:]  # cut after masking: the end is what is being spoken now
        if not text and not held or self.sent.get(who) == (seg, text, held):
            return
        last_seg, rev = self.revs.get(who, (seg, -1))
        rev = rev + 1 if last_seg == seg else 0
        self.revs[who] = (seg, rev)
        status = await self.client.partial(who, seg, rev, text, held)
        if status == 204:
            self.sent[who] = (seg, text, held)
        elif status == 404:
            self.paused[who] = self.clock() + GONE_PAUSE
        elif status == 429 or status >= 500 or status == 0:
            self.paused[who] = self.clock() + PAUSE

    async def run(self) -> None:
        while True:
            await self.wake.wait()
            self.wake.clear()
            for who in list(self.slots):
                try:
                    await self.send_one(who)
                except Exception as e:  # the type only, never the text
                    log.warning("call %s: partial send failed: %s", getattr(self.client, "call_id", "?"), type(e).__name__)
            if self.slots:
                self.wake.set()  # paused or newer text: look again after the interval
            await asyncio.sleep(INTERVAL)


class MaskedSink(io.TextOutput):
    """The end of our TranscriptSynchronizer's text chain: paced words of the assistant, one flush per segment (an
    interrupted segment is flushed too, at the point the words stopped). Holds the raw segment text in memory only and
    hands it to the poster, which masks it before anything leaves."""

    def __init__(self, poster: PartialPoster, who: str = "agent"):
        super().__init__(label="SynapseMaskedSink", next_in_chain=None)
        self.poster, self.who = poster, who
        self.seg: str | None = None
        self.text = ""
        self.flushed: deque[str] = deque(maxlen=8)  # segs played and not yet matched to their final line
        self.claimed: str | None = None  # a seg a final took before its flush came: the flush must not queue it again
        self.sync: TranscriptSynchronizer | None = None  # closed with the job
        self.tap: GeneratedTap | None = None
        self.watch: asyncio.Task | None = None  # waits to put the chain in (install)

    async def capture_text(self, text: str) -> None:
        if self.seg is None:
            self.seg, self.text = new_seg(), ""
        self.text += str(text)
        self.poster.put(self.who, self.seg, self.text)

    def flush(self) -> None:
        if self.seg is not None and self.seg != self.claimed:
            self.flushed.append(self.seg)
        self.seg, self.text = None, ""

    def take_seg(self) -> str | None:
        """The seg this final line ends: the newest played segment, and the queue is cleared. Draining keeps one segment
        that never got an item (nothing played) from shifting every later final onto the wrong seg; the cost is at most one
        line whose partial waits out the 10 s expiry. A segment still being forwarded when its final comes is claimed, so
        its later flush does not hand it to the next final."""
        if self.flushed:
            seg = self.flushed[-1]
            self.flushed.clear()
            return seg
        self.claimed = self.seg
        return self.seg

    def take_generated(self) -> list[str]:
        """Every whole generated text since the last take, played or not (for the cue window and the digit pace only, never
        shown). Drained, so an orphan segment can only make the window open more often, never a turn late."""
        return self.tap.take() if self.tap is not None else []

    async def aclose(self) -> None:
        if self.watch is not None:
            self.watch.cancel()
        if self.sync is not None:
            await self.sync.aclose()


class GeneratedTap(io.TextOutput):
    """In front of the synchroniser: keeps the whole generated text of each segment, so a reply cut off before its "say
    your PIN" still opens the cue window, as it did when the item held the whole generated text. Never posted."""

    def __init__(self, next_in_chain: io.TextOutput):
        super().__init__(label="SynapseGeneratedTap", next_in_chain=next_in_chain)
        self.text = ""
        self.done: deque[str] = deque(maxlen=8)

    async def capture_text(self, text: str) -> None:
        self.text += str(text)
        await self.next_in_chain.capture_text(text)

    def flush(self) -> None:
        self.done.append(self.text)
        self.text = ""
        self.next_in_chain.flush()

    def take(self) -> list[str]:
        out = list(self.done) or ([self.text] if self.text else [])
        self.done.clear()
        return out


def install(session, poster: PartialPoster) -> MaskedSink | None:
    """Wrap the session's audio output in a TranscriptSynchronizer whose text goes to a MaskedSink, as RoomIO would do
    for its room text stream (room_io.py: TranscriptSynchronizer(next_in_chain_audio=..., next_in_chain_text=...)).
    Called right after session.start. The chain goes in only once no speech is in flight: a speech holds the outputs it
    read when it started, so a greeting still playing on the bare sink would send its playback events to a synchroniser
    that never counted it (SDK warnings, and the next line paced from the greeting's start). Until then nothing is paced
    and there are no partials. None when the session has no audio output.
    shortcut: a reply cut while the greeting plays is not paced, so its text is the generated one; upgrade by wrapping the
    outputs before session.start if that shows up."""
    audio = getattr(session.output, "audio", None)
    if audio is None:
        return None
    sink = MaskedSink(poster)

    def idle() -> bool:  # no speech, and nothing captured on the sink still to play
        return getattr(session, "current_speech", None) is None and not getattr(audio, "_pending_playback_count", 0)

    def swap() -> None:
        sink.sync = TranscriptSynchronizer(next_in_chain_audio=audio, next_in_chain_text=sink)  # it listens to the sink from here
        sink.tap = GeneratedTap(sink.sync.text_output)
        session.output.audio = sink.sync.audio_output
        session.output.transcription = sink.tap

    async def when_idle() -> None:
        while session.output.audio is audio:  # someone else replaced the output: leave it
            try:
                await session.wait_for_idle()  # waits out the current speech and the queue; re-targets on a handoff
            except Exception as e:  # raised only when the session is closing
                log.info("live transcript: session closing: %s", type(e).__name__)
                return
            if idle():
                return swap()  # checked and done in one step: no speech can start in between
            await asyncio.sleep(0.05)  # the finished speech is cleared just after the activity reports idle

    if idle():
        swap()
    else:
        sink.watch = asyncio.create_task(when_idle())
        sink.watch.add_done_callback(task_failed("live transcript swap"))
    return sink


class CallerInterim:
    """The caller's words before the turn is final, from a streaming STT's interim results. With batch Whisper
    (StreamAdapter, interim_results=False) this never fires. Inside a secret window (the page was asked for a PIN, or a
    sensitive-digit cue is live) nothing is sent at all."""

    def __init__(self, poster: PartialPoster, deps, call_id: str):
        self.poster, self.deps, self.call_id = poster, deps, call_id
        self.seg: str | None = None
        self.closed: deque[str] = deque(maxlen=8)  # segs closed by a final, oldest first, waiting for their item

    def secret_window(self) -> bool:
        return bool(getattr(self.deps, "expecting", "")) or cue_state.live(self.call_id)

    def heard(self, ev) -> None:
        if getattr(ev, "is_final", True):  # the turn's words are final: the next interim is a new segment
            if self.seg is not None:
                self.closed.append(self.seg)
                self.seg = None
            return
        if not getattr(ev, "transcript", ""):
            return
        if self.secret_window():
            self.poster.finish("caller", None)
            return
        if self.seg is None:
            self.seg = new_seg()
        self.poster.put("caller", self.seg, ev.transcript)

    def take_seg(self) -> str | None:
        """The seg this caller item ends: the oldest one a final closed, else the open one (closed here)."""
        if self.closed:
            return self.closed.popleft()
        seg, self.seg = self.seg, None
        return seg
