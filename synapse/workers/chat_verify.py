"""Chat verification by code: the caller types a customer ID, a date of birth and a one-time code, and the model never
sees any of them. The reader hands each typed secret row to the gate before it builds a model message; the gate reads the
raw text once, calls call-state's verify routes, and posts only fixed lines to the page. It never sets a tier: the
verify_caller tool re-reads it from call-state. Nothing here logs a caller's text, a body or a response."""
import asyncio
import base64
import logging
import os
import re
from collections.abc import Callable

from livekit import rtc

from synapse.workers import lines
from synapse.workers.secret import parse_spoken_dob
from synapse.workers.verify import parse_customer_id

log = logging.getLogger("synapse.workers.chat_verify")
V = lines.CHAT.VERIFY
LIFETIME = 360.0  # seconds one verification may take (call-state's ask also lives 360 s)
TICK = 5.0  # seconds between looks at the call's tier (each GET /record writes one audit row): the page's own form can verify the call too
MISSES = 3  # unreadable or wrong answers per step
ASK = {"id": V.ASK_ID, "dob": V.ASK_DOB, "code": V.ASK_CODE}
RETRY = {"id": V.ID_RETRY, "dob": V.DOB_RETRY, "code": V.CODE_RETRY}
CLIP_RATE = 16000  # a spoken answer is 16 kHz mono PCM16 (call-state checks the shape)
_DIGIT_WORDS = {w: str(i) for i, w in enumerate(["zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine"])} | {"oh": "0", "o": "0"}


def spoken_code(text: str) -> str:
    """Whisper's words for a code ("4 8 2 9 1 3.", "four eight two...") as digits; any other word leaves the text as it was."""
    words = re.findall(r"[a-z]+|\d+", text.lower())
    return "".join(_DIGIT_WORDS.get(w, w) for w in words) if words and all(w.isdigit() or w in _DIGIT_WORDS for w in words) else text


def chat_verify_gate(channel: str, client, post: Callable[[str, str], bool], stt=None) -> "ChatVerifyGate | None":
    """Only a pure chat call with SYNAPSE_CHAT_VERIFY=1; voice and chat+voice keep the voice steps. stt: the session's
    speech-to-text (the local Whisper), for an answer the caller spoke instead of typing."""
    return ChatVerifyGate(client, post, stt) if channel == "chat" and os.environ.get("SYNAPSE_CHAT_VERIFY") == "1" else None


class ChatVerifyGate:
    def __init__(self, client, post: Callable[[str, str], bool], stt=None):
        self._client, self._post, self._lock, self.stt = client, post, asyncio.Lock(), stt
        self.step: str | None = None  # id, dob, code; None: no verification is running
        self._cid: str | None = None  # the customer ID, held here (RAM) only until the call-state route has the date
        self._misses, self._reissued = 0, False
        self._done: asyncio.Future | None = None
        self.stopped = False  # the chat moved to a call: set once by stop(), never cleared; checked after every await below

    async def run(self) -> None:
        """The verify_caller tool awaits this; it returns when the verification ended either way."""
        if self.stopped:  # the chat already moved to a call: nothing to ask
            return
        self._cid, self._misses, self._reissued = None, 0, False
        self._done = asyncio.get_running_loop().create_future()
        try:
            await self._ask("id")
            async with asyncio.timeout(LIFETIME):
                while not self._done.done():
                    try:
                        await asyncio.wait_for(asyncio.shield(self._done), TICK)
                    except TimeoutError:
                        await self._verified_elsewhere()
        except TimeoutError:
            pass
        except Exception as e:  # the type only
            log.warning("chat verify could not start: %s", type(e).__name__)
        finally:
            self.step, self._cid = None, None
            try:
                await self._client.chat_expect("none")
            except Exception as e:
                log.warning("chat verify could not close the ask: %s", type(e).__name__)

    async def _verified_elsewhere(self) -> None:
        """The page's secret form verifies through call-state's caller routes, never through a message: end when the tier says so."""
        try:
            tier = (await self._client.get_record()).get("tier")
        except Exception as e:  # the type only; the next look retries
            log.warning("chat verify could not read the call record: %s", type(e).__name__)
            return
        if tier == "strong_verified":
            self._end()

    @staticmethod
    def kind_of(ev: dict) -> str | None:
        """The secret kind of a row: call-state's `secret`, or (the raw text lost to a restart) the placeholder it stored."""
        return ev.get("secret") or next((k for k, v in V.HELD.items() if v == ev.get("text")), None)

    async def take(self, ev: dict) -> None:
        """One typed secret row from the reader. The caller's line is the fixed placeholder, whatever was typed."""
        kind, raw, audio = self.kind_of(ev), ev.pop("raw", None) or "", ev.pop("audio", None)
        self._post("caller", V.HELD[kind])
        async with self._lock:
            if self.step is None or kind != self.step:  # a late or stray row (stop() clears the step too): nothing is waiting for it
                return
            try:
                if audio:
                    raw = await self._hear(audio)
                    raw = spoken_code(raw) if kind == "code" else raw
                await self._answer(kind, raw)
            except Exception as e:  # the type only: a message could carry the text
                log.warning("chat verify step failed: %s", type(e).__name__)
                if not self.stopped:  # a chat that moved to a call gets no chat line (call-state refuses a chat check there: 409)
                    self._end(V.DOWN)

    async def _hear(self, audio: str) -> str:
        """The spoken answer as text, for the parsers only (never posted, logged or given to the model). Unheard: "", a miss."""
        if self.stt is None:
            return ""
        try:
            pcm = base64.b64decode(audio)
            ev = await self.stt.recognize(rtc.AudioFrame(pcm, CLIP_RATE, 1, len(pcm) // 2))
            return ev.alternatives[0].text if ev.alternatives else ""
        except Exception as e:  # the type only
            log.warning("chat verify could not hear the answer: %s", type(e).__name__)
            return ""

    async def _answer(self, kind: str, raw: str) -> None:
        if kind == "id" and (cid := parse_customer_id(raw)):
            self._cid, self._misses = cid, 0
            return await self._ask("dob")
        if kind == "dob" and (d := parse_spoken_dob(raw)):
            r = await self._client.chat_verify_start(self._cid, d.isoformat())
            if self.stopped:  # the chat moved to a call while the date was checked: no code step, no line
                return
            if r.get("sent"):
                self._misses = 0
                return await self._ask("code")
            if r.get("unavailable"):  # the code could not be sent: an outage, not the caller's fault
                return self._end(V.DOWN)
            if "refused" in r or r.get("attempts_left", 0) <= 0:
                return self._end(V.REFUSED)
        if kind == "code" and re.fullmatch(r"[\d \-]{6,8}", raw.strip()) and len(digits := re.sub(r"\D", "", raw)) == 6:
            tried = self._misses
            r = await self._client.chat_verify_code(digits)
            if self.stopped:  # the chat moved to a call while the code was checked: no retry, no line
                return
            if r.get("verified"):
                return self._end()
            if "refused" in r:
                return self._end(V.REFUSED)
            if r.get("attempts_left", 0) <= 0:  # used up by wrong tries: refuse. Dead before a try (expired): one new code
                if tried or self._reissued:
                    return self._end(V.REFUSED)
                self._reissued, self._misses = True, 0
                self._post("agent", V.CODE_DEAD)
                return await self._ask("dob", say=False)
        self._misses += 1  # unreadable, or the server said try again
        if self._misses >= MISSES:
            return self._end(V.REFUSED)
        self._post("agent", RETRY[kind])
        await self._client.chat_expect(kind)
        if self.stopped:  # stopped while the re-ask was on its way: it may have landed after run() closed the field, so close it again
            await self._client.chat_expect("none")

    async def _ask(self, kind: str, say: bool = True) -> None:
        await self._client.chat_expect(kind)  # before the line: only then can the caller's answer be taken as a secret
        if self.stopped:  # stopped while the ask was on its way: it may have landed after run() closed the field, so close it again
            await self._client.chat_expect("none")
            return
        self.step = kind
        if say:
            self._post("agent", ASK[kind])

    def stop(self) -> None:
        """The chat moved to a call: a check still waiting ends with no line and no tier change; run() then closes the ask.
        Synchronous, so it runs between two awaits of the event loop. Every await that can be in flight at that moment checks
        `stopped` when it resumes (the date and code checks, and the ask, which closes the field again), so a stopped gate never
        sets a step, posts a line or leaves the field open. A row still queued for the lock finds no step."""
        self.stopped = True
        self._end()

    def _end(self, line: str | None = None) -> None:
        if line:
            self._post("agent", line)
        self.step = None
        if self._done and not self._done.done():
            self._done.set_result(None)
