"""The knowledge search started on the caller's final transcript, before the turn commits.

After the last word the turn detector can hold the turn up to its ceiling (endpoint_max, 2.5 s) when it judges the line
unfinished; the search runs inside that wait instead of after it. The turn takes the search only when its committed text is
exactly the text searched and its key (the follow-up topic and the caller's tier) is the same; any other search is cancelled
and the turn searches as before. The host's gate (the turn's own early-search checks, and no flow step that may take the
words) runs when the final arrives and again just before the request is sent. What is sent can still be more than the turn
would have sent: the words of a first final the caller then went on from (only one the strict mask leaves as the search
mask does, whose last word cannot join a number or a date: guard.whole_enough; one it holds logs "held"), or of a turn
a flow step took after the request left. The engine's gate counts a queued or sent flow post and a deliver() or timer
re-read in flight; a move that begins after the request left, by any path (observed() included), is not recalled. The host masks
every query for search (guard.mask_search) before it leaves."""
import asyncio
from collections.abc import Callable, Coroutine, Hashable
from dataclasses import dataclass

from synapse.guard import whole_enough

# /search requests the transcript may send per turn before the commit, the follow-up topic's second query included. Each one
# costs the knowledge service a call-state read. The turn's own search (at most 2) comes on top when it does not take this one.
MAX_REQUESTS = 2


@dataclass(frozen=True)
class Started:
    text: str
    key: Hashable
    task: asyncio.Task
    at: float  # loop time the search started: the prefetch budget counts from it


class Refused(Exception):
    """The gate closed between the final and the request: nothing was sent."""


def _read(task: asyncio.Task) -> None:
    if not task.cancelled():
        task.exception()  # an unused search's error is not "never retrieved"; the turn that uses it logs it


class Speculation:
    """At most one search in flight: each final transcript replaces the last one's search with one for the whole text so
    far, while the turn's requests stay within MAX_REQUESTS."""

    def __init__(self, may: Callable[[str], bool], search: Callable[[str], Coroutine], cost: Callable[[str], int],
                 whole: Callable[[str], bool] = whole_enough):
        self._may, self._search, self._cost, self._whole = may, search, cost, whole
        self._text = ""
        self._held = False  # the last final's words were held for the rest of the line
        self._live: Started | None = None
        self._sent = 0

    def transcribed(self, text: str, key: Hashable) -> None:
        # joined as the library joins a turn's finals (audio_recognition: transcript += f" {t}", then lstrip)
        self._text = f"{self._text} {text}".lstrip()
        self.cancel()
        # "if four eight two is my" may go on "PIN", which makes the whole line strict: such words wait for the rest
        self._held = not self._whole(self._text)
        if self._sent + self._cost(self._text) <= MAX_REQUESTS and not self._held and self._may(self._text):
            task = asyncio.create_task(self._send(self._text))
            task.add_done_callback(_read)
            self._live = Started(self._text, key, task, asyncio.get_running_loop().time())

    async def _send(self, text: str):
        cost = self._cost(text)
        if self._sent + cost > MAX_REQUESTS or not self._may(text):  # just before the request: the flow may have moved
            raise Refused
        self._sent += cost
        return await self._search(text)

    def take(self, text: str, key: Hashable) -> tuple[Started | None, str]:
        """At the commit: the search for exactly this text and key, or None (any other is cancelled), and the outcome:
        kept, changed (other words or key), refused (the gate closed before the request), dropped (started, then capped or
        gated), held (the last final's words waited for the rest of the line) or none (none started). The next turn starts
        empty."""
        live, started, held = self._live, self._sent or self._live is not None, self._held
        self._live, self._text, self._sent, self._held = None, "", 0, False
        if live is None:
            return None, "held" if held else "dropped" if started else "none"
        if live.task.done() and not live.task.cancelled() and isinstance(live.task.exception(), Refused):
            return None, "refused"
        if live.text == text and live.key == key and not live.task.cancelled():
            return live, "kept"
        live.task.cancel()
        return None, "changed"

    @property
    def sent(self) -> int:
        return self._sent

    def cancel(self) -> None:
        if self._live is not None:
            self._live.task.cancel()
            self._live = None

    def reset(self) -> None:
        """A new turn, or the agent's STT stream closed (a pause for a task, an exit): nothing carries over."""
        self.cancel()
        self._text, self._sent, self._held = "", 0, False
