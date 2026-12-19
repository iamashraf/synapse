"""The live transcript: words as they are played (the assistant) or heard (the caller, with a streaming STT), masked here
before they leave the worker, posted to call-state as one replaceable partial per speaker.

Room text output stays off: nothing here writes to the room. The assistant's words come from our own
TranscriptSynchronizer, which paces them to the audio actually played."""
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

INTERVAL = 0.5  # seconds between sends: at most 2/s per speaker, call-state allows 10/s per call
PAUSE = 1.0
DONE_KEEP = 256  # finished segs remembered: a put for an older one cannot come
GONE_PAUSE = 60.0
SEND_CHARS = 2000  # the most call-state takes


def new_seg() -> str:
    return "".join(secrets.choice("abcdefghijklmnopqrstuvwxyz") for _ in range(12))  # letters only: call-state's SEG format


class PartialPoster:
    """Latest wins, nothing queued: one slot per speaker, one request in flight per call, separate from the finals queue
    so a partial never delays a final. The whole segment text is masked here (guard.mask_partial) every time; an unchanged
    masked text is not sent."""

    def __init__(self, client, worker_token: str = "", clock=time.monotonic):
        self.client, self.token, self.clock = client, worker_token, clock
        self.slots: dict[str, tuple[str, str]] = {}  # who -> (seg, raw text)
        self.sent: dict[str, tuple[str, str, bool]] = {}  # who -> (seg, masked text, held) last sent
        self.revs: dict[str, tuple[str, int]] = {}  # who -> (seg, last rev)
        self.paused: dict[str, float] = {}
        self.done: dict[str, None] = {}  # the latest DONE_KEEP segs whose final was queued, oldest first: never sent again
        self.wake = asyncio.Event()

    def put(self, who: str, seg: str, raw: str) -> None:
        if seg in self.done:
            return
        self.slots[who] = (seg, raw)
        self.wake.set()

    def finish(self, who: str, seg: str | None) -> None:
        """The final for this speaker's segment is queued: drop its pending text."""
        if seg:
            self.done[seg] = None
            if len(self.done) > DONE_KEEP:
                del self.done[next(iter(self.done))]
        if seg is None or self.slots.get(who, ("",))[0] == seg:
            self.slots.pop(who, None)

    async def send_one(self, who: str) -> None:
        seg, raw = self.slots[who]
        if seg in self.done:
            del self.slots[who]
            return
        if self.paused.get(who, 0.0) > self.clock():
            return
        del self.slots[who]
        text, held = mask_partial(raw, (self.token,))
        text = text[-SEND_CHARS:]  # cut after masking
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
        elif status == 409:  # its final is stored or the call ended: this segment takes no more partials
            self.finish(who, seg)
        elif status == 429 or status >= 500 or status == 0:
            self.paused[who] = self.clock() + PAUSE

    async def run(self) -> None:
        while True:
            await self.wake.wait()
            self.wake.clear()
            for who in list(self.slots):
                try:
                    await self.send_one(who)
                except Exception as e:
                    log.warning("call %s: partial send failed: %s", getattr(self.client, "call_id", "?"), type(e).__name__)
            if self.slots:
                self.wake.set()
            await asyncio.sleep(INTERVAL)


class MaskedSink(io.TextOutput):
    """The end of our TranscriptSynchronizer's text chain: paced words of the assistant, one flush per segment. Holds the
    raw segment text in memory only and hands it to the poster, which masks it before anything leaves."""

    def __init__(self, poster: PartialPoster, who: str = "agent"):
        super().__init__(label="SynapseMaskedSink", next_in_chain=None)
        self.poster, self.who = poster, who
        self.seg: str | None = None
        self.text = ""
        self.flushed: deque[str] = deque(maxlen=8)
        self.claimed: str | None = None  # a seg a final took before its flush came: the flush must not queue it again
        self.sync: TranscriptSynchronizer | None = None
        self.tap: GeneratedTap | None = None
        self.watch: asyncio.Task | None = None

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
        """The seg this final line ends: the newest played segment, and the queue is cleared. A segment still being
        forwarded when its final comes is claimed, so its later flush does not hand it to the next final."""
        if self.flushed:
            seg = self.flushed[-1]
            self.flushed.clear()
            return seg
        self.claimed = self.seg
        return self.seg

    def take_generated(self) -> list[str]:
        """Every whole generated text since the last take, played or not (for the cue window and the digit pace only, never
        shown)."""
        return self.tap.take() if self.tap is not None else []

    async def aclose(self) -> None:
        if self.watch is not None:
            self.watch.cancel()
        if self.sync is not None:
            await self.sync.aclose()


class GeneratedTap(io.TextOutput):
    """In front of the synchroniser: keeps the whole generated text of each segment, so a reply cut off before its "say
    your PIN" still opens the cue window. Never posted."""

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
    """Wrap the session's audio output in a TranscriptSynchronizer whose text goes to a MaskedSink. Called right after
    session.start. The chain goes in only once no speech is in flight: a speech holds the outputs it read when it started.
    Until then nothing is paced and there are no partials. None when the session has no audio output."""
    audio = getattr(session.output, "audio", None)
    if audio is None:
        return None
    sink = MaskedSink(poster)

    def idle() -> bool:
        return getattr(session, "current_speech", None) is None and not getattr(audio, "_pending_playback_count", 0)

    def swap() -> None:
        sink.sync = TranscriptSynchronizer(next_in_chain_audio=audio, next_in_chain_text=sink)
        sink.tap = GeneratedTap(sink.sync.text_output)
        session.output.audio = sink.sync.audio_output
        session.output.transcription = sink.tap

    async def when_idle() -> None:
        while session.output.audio is audio:
            try:
                await session.wait_for_idle()
            except Exception as e:
                log.info("live transcript: session closing: %s", type(e).__name__)
                return
            if idle():
                return swap()  # checked and done in one step: no speech can start in between
            await asyncio.sleep(0.05)

    if idle():
        swap()
    else:
        sink.watch = asyncio.create_task(when_idle())
        sink.watch.add_done_callback(task_failed("live transcript swap"))
    return sink


class CallerInterim:
    """The caller's words before the turn is final, from a streaming STT's interim results. Inside a secret window (a PIN
    was asked for, or a sensitive-digit cue is live) nothing is sent at all."""

    def __init__(self, poster: PartialPoster, deps, call_id: str):
        self.poster, self.deps, self.call_id = poster, deps, call_id
        self.seg: str | None = None
        self.closed: deque[str] = deque(maxlen=8)

    def secret_window(self) -> bool:
        return bool(getattr(self.deps, "expecting", "")) or cue_state.live(self.call_id)

    def heard(self, ev) -> None:
        if getattr(ev, "is_final", True):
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
