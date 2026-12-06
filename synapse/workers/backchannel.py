"""A short acknowledgement said over the agent ("mm-hm", "yeah", "okay") is not a turn.

`hold_backchannels` goes in an agent's `stt_node` and empties such a final transcript while the agent's interruptible
speech is under way, so the library sees no turn. Anything else passes unchanged and unawaited.

Sounds only: an answer-like word (yeah, okay, right, sure) is never held. The text compared is the raw transcript,
before guard_turn; it is matched only, never logged or stored."""
import re
from collections.abc import AsyncIterable, AsyncIterator, Callable
from dataclasses import replace

from livekit.agents import stt

_WORDS = {"mm", "mmm", "hm", "hmm", "mhm", "uhhuh"}
_JOINED = [(re.compile(r"\b(?:mm+ ?hm+|m hm+|um ?hum)\b"), "mhm"), (re.compile(r"\buh ?huh\b"), "uhhuh")]
_TEXT = (stt.SpeechEventType.FINAL_TRANSCRIPT, stt.SpeechEventType.INTERIM_TRANSCRIPT,
         stt.SpeechEventType.PREFLIGHT_TRANSCRIPT)


def is_backchannel(text: str) -> bool:
    """One to three acknowledgement sounds and nothing else; a question mark makes it a question ("Hmm?")."""
    if "?" in text:
        return False
    norm = " ".join(re.sub(r"[^a-z]+", " ", text.lower()).split())
    for pattern, joined in _JOINED:
        norm = pattern.sub(joined, norm)
    words = norm.split()
    return 1 <= len(words) <= 3 and all(w in _WORDS for w in words)


async def hold_backchannels(events: AsyncIterable[stt.SpeechEvent], talking: Callable[[], bool],
                            held: Callable[[], None]) -> AsyncIterator[stt.SpeechEvent]:
    async for ev in events:
        if ev.type in _TEXT and ev.alternatives and is_backchannel(ev.alternatives[0].text) and talking():
            if ev.type != stt.SpeechEventType.FINAL_TRANSCRIPT:
                continue
            held()
            ev = replace(ev, alternatives=[replace(ev.alternatives[0], text="", words=None)])
        yield ev
