"""Waiting mode: the cancel phrase, the turn gate and the directive pump."""
import asyncio
import logging
import re
import time
import unicodedata
from typing import Awaitable, Callable

from livekit.agents import StopResponse

from .escalation_lines import DEAD_ENDS, escalation_line

log = logging.getLogger(__name__)

_FILLER = {"please", "thanks", "thank", "just", "ok", "okay", "actually", "um", "uh", "yes"}
_CANCEL = {
    "never mind", "nevermind", "forget it", "carry on", "carry on with you", "carry on with the assistant",
    "you carry on", "keep going", "keep going with you", "continue with you", "stay with you",
    "i'll carry on with you", "i will carry on with you", "cancel that", "cancel the transfer",
    "i don't need a person", "i don't need a person any more", "no need for a person",
}


MODES = frozenset({"active", "waiting", "passive"})  # call-state's closed set; anything else is ignored


def set_mode(deps, mode) -> None:
    """The one place a worker follows call-state's mode. Leaving the wait lets the next wait say its notice again."""
    if mode not in MODES:
        return
    deps.mode = mode
    if mode != "waiting":
        deps.waiting_told = False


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
                 person: Callable[[int, str], Awaitable[bool]] | None = None, catch_up: bool = False, person_tries: int = 10):
        self.client, self.say, self.on_mode = client, say, on_mode
        # a person's typed chat reply: person(seq, text) delivers it as a person line (never spoken) and answers True once it is
        # settled; False keeps the directive and the pump asks for it again
        self.person = person
        self.catch_up = catch_up  # a restarted worker: of the status lines waiting at the start only the newest is said
        self.dead_end = dead_end  # no person is coming: True when it ended the call itself, in place of the directive's line
        self.wait, self.fail_safe, self.clock, self.backoff = wait, fail_safe, clock, backoff
        self.after = 0
        self.mode = "active"
        self._failing_since: float | None = None
        self._tripped = False
        self.malformed = 0
        self._held: str | None = None
        self.person_tries = person_tries  # tries per person turn: then the pump moves on and the turn stays open for the next worker
        self._tries: dict[int, int] = {}
        self._delay = backoff

    def consumed(self, seq: int) -> None:
        """A tool already spoke directives up to seq."""
        self.after = max(self.after, seq)

    async def run(self) -> None:
        while True:
            try:
                answer = await self.client.directives(self.after, self.wait, self.mode)
            except asyncio.CancelledError:
                raise
            except Exception as e:
                await self._failed(e)
                continue
            self._failing_since, self._tripped = None, False
            retry = False
            got = (answer.get("directives") or []) if isinstance(answer, dict) else []
            for d in got:
                try:
                    if d["seq"] <= self.after:
                        continue
                    if d["key"] == "person_say":
                        if self.person is not None and isinstance(d.get("text"), str) and d["text"] and not await self.person(d["seq"], d["text"]):
                            n = self._tries[d["seq"]] = self._tries.get(d["seq"], 0) + 1
                            if n < self.person_tries:
                                retry = True  # not delivered: later directives wait, so the order holds
                                self._delay = min(self.backoff * 2 ** (n - 1), self.backoff * 8)
                                break
                            log.warning("a person turn was not delivered after %d tries; moving on, it stays open for the next worker", n)
                        self._tries.pop(d["seq"], None)
                        self.after = d["seq"]
                        continue
                    self.after = d["seq"]
                    if d["key"] in DEAD_ENDS and self.dead_end is not None and await self.dead_end():
                        continue
                    line = escalation_line(d["key"], d.get("display_name"))
                    if line and self.catch_up:
                        self._held = line  # the newest wins, even across a retry
                    elif line:
                        await self.say(line)
                except asyncio.CancelledError:
                    raise
                except Exception as e:  # a malformed directive is skipped; the pump keeps going (type only, never its text)
                    self.after = max(self.after, d["seq"]) if isinstance(d, dict) and isinstance(d.get("seq"), int) else self.after
                    self.malformed += 1
                    log.warning("malformed directive skipped (%d so far): %s", self.malformed, type(e).__name__)
            if got and not retry:  # a retry keeps the held line: the catch-up says one status line, after the person turn
                self.catch_up = False  # the backlog is done; later lines are said as they come
                held, self._held = self._held, None
                if held:
                    await self.say(held)
            if isinstance(answer, dict) and answer.get("mode") in MODES:
                self.mode = answer["mode"]
                self.on_mode(self.mode)
            if retry:
                await asyncio.sleep(self._delay)

    async def _failed(self, e: Exception) -> None:
        now = self.clock()
        if self._failing_since is None:
            self._failing_since = now
        if not self._tripped and self.mode != "active" and now - self._failing_since >= self.fail_safe:
            self._tripped, self.mode = True, "active"
            log.warning("directive polls failing, back to active: %s", type(e).__name__)
            self.on_mode("active")
        await asyncio.sleep(self.backoff)


def on_pump_done(on_mode: Callable[[str], None]):
    """Done-callback for the pump task: if it ever dies, say so (type only) and hand the caller back to the agent."""
    def cb(t: asyncio.Task) -> None:
        if t.cancelled():
            return
        e = t.exception()
        log.error("directive pump died: %s", type(e).__name__ if e else "returned")
        on_mode("active")
    return cb


async def gate(deps, text: str, notice: Callable[[], object] | None = None) -> None:
    """notice: says WAITING_NOTICE; called once per call, on the first turn the gate drops while waiting. The wait itself is
    bounded by the queue's max_wait_s in call-state (seeded 180 s), which then says the timeout line."""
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
