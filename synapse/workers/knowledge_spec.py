"""The knowledge search started on the caller's final transcript, before the turn commits.

After the last word the turn detector can hold the turn up to its ceiling (endpoint_max, 2.5 s) when it judges the line
unfinished; the search runs inside that wait instead of after it. The turn takes the search only when its committed text is
exactly the text searched and the follow-up topic is the same; any other search is cancelled and the turn searches as
before. The host's gate decides on the same in-process checks as the turn's own early search, and the host masks before
anything leaves, so no text leaves that the turn would not have sent."""
import asyncio
from collections.abc import Callable, Coroutine
from dataclasses import dataclass


@dataclass(frozen=True)
class Started:
    text: str
    topic: str
    task: asyncio.Task
    at: float  # loop time the search started: the prefetch budget counts from it


def _read(task: asyncio.Task) -> None:
    if not task.cancelled():
        task.exception()  # an unused search's error is not "never retrieved"; the turn that uses it logs it


class Speculation:
    """At most one search in flight: each final transcript replaces the last one's search with one for the whole text so far."""

    def __init__(self, may: Callable[[str], bool], search: Callable[[str], Coroutine]):
        self._may, self._search = may, search
        self._text = ""
        self._live: Started | None = None

    def transcribed(self, text: str, topic: str) -> None:
        # joined as the library joins a turn's finals (audio_recognition: transcript += f" {t}", then lstrip)
        self._text = f"{self._text} {text}".lstrip()
        self.cancel()
        if self._may(self._text):
            task = asyncio.create_task(self._search(self._text))
            task.add_done_callback(_read)
            self._live = Started(self._text, topic, task, asyncio.get_running_loop().time())

    def take(self, text: str, topic: str) -> Started | None:
        """At the commit: the search for exactly this text and topic, or None (any other is cancelled). The next turn starts empty."""
        live, self._live, self._text = self._live, None, ""
        if live is None:
            return None
        if live.text == text and live.topic == topic and not live.task.cancelled():
            return live
        live.task.cancel()
        return None

    def cancel(self) -> None:
        if self._live is not None:
            self._live.task.cancel()
            self._live = None

    def reset(self) -> None:
        self.cancel()
        self._text = ""
