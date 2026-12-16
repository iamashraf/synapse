"""Waiting mode: the cancel phrase, the turn gate and the directive pump."""
import asyncio
import random
import logging
import re
import time
import unicodedata
from typing import Awaitable, Callable

from livekit.agents import StopResponse

from synapse.errlog import task_failed
from synapse.guard import mask_display

from . import lines
from .escalation_lines import DEAD_ENDS, escalation_line

log = logging.getLogger(__name__)

_FILLER = {"please", "thanks", "thank", "just", "ok", "okay", "actually", "um", "uh", "yes"}
_CANCEL = {
    "never mind", "nevermind", "forget it", "carry on", "carry on with you", "carry on with the assistant",
    "you carry on", "keep going", "keep going with you", "continue with you", "stay with you",
    "i'll carry on with you", "i will carry on with you", "cancel that", "cancel the transfer",
    "i don't need a person", "i don't need a person any more", "no need for a person",
}


PARK_RAISES = 5  # a parked staff reply whose delivery raises is retried this many times, then dropped
MODES = frozenset({"active", "waiting", "passive"})


def set_mode(deps, mode) -> None:
    """The one place a worker follows call-state's mode. Leaving the wait lets the next wait say its notice again."""
    if mode not in MODES:
        return
    deps.mode = mode
    if mode != "waiting":
        deps.waiting_told = False
    if mode != "active":
        deps.offer_due = False  # a person is coming: a reply after a hand-back never offers one for an old result


def is_cancel(text: str) -> bool:
    """Exact match of the filtered word sequence against a closed set. No substring or prefix match."""
    t = re.sub(r"[^a-z0-9']+", " ", unicodedata.normalize("NFKC", text).lower())
    # "you" is dropped only as the tail of "thank you", so "you carry on" survives.
    t = re.sub(r"\bthank you\b", "thanks", t)
    return " ".join(w for w in t.split() if w not in _FILLER) in _CANCEL


class DirectivePump:
    def __init__(self, client, say: Callable[[str], Awaitable[None]], on_mode: Callable[[str], None], *,
                 wait: float = 20.0, fail_safe: float = 60.0, clock=time.monotonic, backoff: float = 1.0,
                 dead_end: Callable[[], Awaitable[bool]] | None = None,
                 person: Callable[[int, str], Awaitable[bool]] | None = None, catch_up: bool = False, person_tries: int = 10,
                 park_interval: float = 30.0, park_jitter: float = 0.25, park_tick: float = 1.0):
        self.client, self.say, self.on_mode = client, say, on_mode
        # person(seq, text) delivers a person's typed chat reply as a person line (never spoken); True once settled, False keeps it
        self.person = person
        self.catch_up = catch_up  # a restarted worker: of the status lines waiting at the start only the newest is said
        self.dead_end = dead_end  # True when it ended the call itself, in place of the directive's line
        self.wait, self.fail_safe, self.clock, self.backoff = wait, fail_safe, clock, backoff
        self.after = 0
        self.mode = "active"
        self.coming = False  # a person accepted and is connecting: the call is theirs (closing.person_has_call)
        self._failing_since: float | None = None
        self._fails = 0  # polls failed in a row: the pause between tries doubles to eight times the backoff
        self._tripped = False
        self.malformed = 0
        self._held: tuple[str, bool] | None = None
        self._waiters: set[asyncio.Task] = set()  # cancelled with the pump
        self.person_tries = person_tries
        self._tries: dict[int, int] = {}
        # a turn the fast tries could not deliver is parked: retried on a slow jittered timer, and at once when the caller's sid changes
        self.park_interval, self.park_jitter, self.park_tick = park_interval, park_jitter, park_tick
        self._parked: dict[int, str] = {}
        self._raised: dict[int, int] = {}  # parked turn -> times its delivery raised
        self._parker: asyncio.Task | None = None
        self._wake = asyncio.Event()
        self._delay = backoff

    def consumed(self, seq: int) -> None:
        """A tool already spoke directives up to seq."""
        self.after = max(self.after, seq)

    async def run(self) -> None:
        try:
            await self._run()
        finally:
            if self._parker is not None:
                self._parker.cancel()
            for w in list(self._waiters):
                w.cancel()

    async def _speak(self, line: str, wait_staff: bool) -> None:
        """A line that waits for staff runs beside the pump so it never holds up later directives."""
        if not wait_staff:
            await self.say(line)
            return
        t = asyncio.create_task(self.say(line, wait_staff=True))
        self._waiters.add(t)
        t.add_done_callback(self._waiters.discard)
        t.add_done_callback(task_failed("transfer line"))

    def _park(self, seq: int, text: str) -> None:
        self._parked[seq] = text
        if self._parker is None or self._parker.done():
            self._parker = asyncio.create_task(self._park_loop())
            self._parker.add_done_callback(self._parker_done)
        else:
            self._wake.set()

    @staticmethod
    def _parker_done(t: asyncio.Task) -> None:
        if not t.cancelled() and t.exception() is not None:
            log.error("the parked person turn retry stopped: %s", type(t.exception()).__name__)

    async def _park_loop(self) -> None:
        sid = getattr(self.client, "caller_sid", None)
        waited, due = 0.0, self.park_interval * (1 + random.uniform(-self.park_jitter, self.park_jitter))
        while self._parked:
            try:
                await asyncio.wait_for(self._wake.wait(), self.park_tick)
                woken = True
            except asyncio.TimeoutError:
                woken = False
            self._wake.clear()
            waited += self.park_tick
            now_sid = getattr(self.client, "caller_sid", None)
            if not woken and now_sid == sid and waited < due:
                continue
            sid, waited = now_sid, 0.0
            due = self.park_interval * (1 + random.uniform(-self.park_jitter, self.park_jitter))
            for seq, text in list(self._parked.items()):
                try:
                    ok = await self.person(seq, text)
                except asyncio.CancelledError:
                    raise
                except Exception as e:
                    self._raised[seq] = self._raised.get(seq, 0) + 1
                    ok = self._raised[seq] >= PARK_RAISES  # a staff reply is kept until it has raised this often
                    log.warning("a parked person turn %s: %s", "was dropped" if ok else "raised, kept", type(e).__name__)
                if not ok:
                    break
                del self._parked[seq]
                self._raised.pop(seq, None)

    async def _run(self) -> None:
        while True:
            try:
                answer = await self.client.directives(self.after, self.wait, self.mode)
            except asyncio.CancelledError:
                raise
            except Exception as e:
                await self._failed(e)
                continue
            self._failing_since, self._tripped, self._fails = None, False, 0
            early = isinstance(answer, dict) and answer.get("mode") == "passive" and self.mode == "active"
            if early:
                self.mode = "passive"
                self.on_mode(self.mode)
            retry = False
            got = (answer.get("directives") or []) if isinstance(answer, dict) else []
            for d in got:
                try:
                    if d["seq"] <= self.after:
                        continue
                    if d["key"] == "person_say":
                        if self._parked and isinstance(d.get("text"), str) and d["text"]:
                            self._park(d["seq"], d["text"])
                            self.after = d["seq"]
                            continue
                        if self.person is not None and isinstance(d.get("text"), str) and d["text"] and not await self.person(d["seq"], d["text"]):
                            n = self._tries[d["seq"]] = self._tries.get(d["seq"], 0) + 1
                            if n < self.person_tries:
                                retry = True
                                self._delay = min(self.backoff * 2 ** (n - 1), self.backoff * 8)
                                break
                            log.warning("a person turn was not delivered after %d tries; it is parked and retried slowly", n)
                            self._park(d["seq"], d["text"])
                        self._tries.pop(d["seq"], None)
                        self.after = d["seq"]
                        continue
                    self.after = d["seq"]
                    if d["key"] == "accepted":
                        self.coming = True
                    elif d["key"] == "reassure":
                        self.coming = False
                    if d["key"] in DEAD_ENDS and self.dead_end is not None and await self.dead_end():
                        continue
                    line = escalation_line(d["key"])
                    wait_staff = d["key"] in ("transferred", "back_to_ai")
                    if line and self.catch_up:
                        self._held = (line, wait_staff)
                    elif line:
                        await self._speak(line, wait_staff)
                except asyncio.CancelledError:
                    raise
                except Exception as e:
                    self.after = max(self.after, d["seq"]) if isinstance(d, dict) and isinstance(d.get("seq"), int) else self.after
                    self.malformed += 1
                    log.warning("malformed directive skipped (%d so far): %s", self.malformed, type(e).__name__)
            if got and not retry:
                self.catch_up = False
                line, self._held = self._held, None
                if line:
                    await self._speak(*line)
            if isinstance(answer, dict) and answer.get("mode") in MODES and not early:
                self.mode = answer["mode"]
                self.coming = self.coming and self.mode == "waiting"
                self.on_mode(self.mode)
            if retry:
                await asyncio.sleep(self._delay)

    async def _failed(self, e: Exception) -> None:
        now = self.clock()
        if self._failing_since is None:
            self._failing_since = now
        if not self._tripped and self.mode != "active" and now - self._failing_since >= self.fail_safe:
            self._tripped, self.mode, self.coming = True, "active", False
            log.warning("directive polls failing, back to active: %s", type(e).__name__)
            self.on_mode("active")
        self._fails += 1
        await asyncio.sleep(min(self.backoff * 2 ** (self._fails - 1), self.backoff * 8))


def on_pump_done(on_mode: Callable[[str], None]):
    """Done-callback for the pump task: if it ever dies, say so (type only) and hand the caller back to the agent."""
    def cb(t: asyncio.Task) -> None:
        if t.cancelled():
            return
        e = t.exception()
        log.error("directive pump died: %s", type(e).__name__ if e else "returned")
        on_mode("active")
    return cb


def person_held(session, text: str) -> None:
    """A person's typed turn goes into the session's history, so the call-end summary and memory transcript keep both sides.
    A later agent gets it only through handoff_context, as an assistant line marked [person] (SYSTEM_LINES_NOTE says what that is)."""
    try:
        session.history.add_message(role="assistant", content=lines.PERSON_TAG + mask_display(text), extra={lines.PERSON_MARK: True})
    except Exception as e:
        log.warning("person turn not kept in the history: %s", type(e).__name__)


async def gate(deps, text: str, notice: Callable[[], object] | None = None, dead_end: Callable[[], object] | None = None) -> None:
    """notice: says WAITING_NOTICE; called once per call, on the first turn the gate drops while waiting. A call handed to a
    person after a fault (human.start_fault_handoff) drops every turn, a cancel too. dead_end: called for each such turn
    (human.fault_turn)."""
    if getattr(deps, "fault", None) is not None:
        if dead_end is not None:
            dead_end()
        raise StopResponse()
    if deps.mode == "waiting" and is_cancel(text):
        try:
            await deps.client.cancel_escalation()
        except Exception as e:
            log.warning("cancel escalation failed: %s", type(e).__name__)
            raise StopResponse()
        set_mode(deps, "active")
        return
    if deps.mode == "waiting" and notice is not None and not getattr(deps, "waiting_told", False):
        deps.waiting_told = True
        notice()
    if deps.mode in ("waiting", "passive"):
        raise StopResponse()
