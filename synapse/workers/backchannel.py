"""A short acknowledgement said over the agent ("mm-hm", "yeah", "okay") is not a turn.

The library pauses the agent's speech on any caller voice and turns the pause into an interruption when a non-empty
final transcript arrives (agent_activity.py on_final_transcript, livekit-agents 1.8.11). `hold_backchannels` goes in
an agent's `stt_node` and empties such a final while the agent's interruptible speech is under way, so the library
sees what it sees when Whisper hears nothing: no turn, and the paused speech resumes when the false-interruption
timer fires. Anything else passes unchanged and unawaited, so a real barge-in is as fast as before.

Known limit: the agent still pauses. The VAD pauses it 0.25 s into the sound (interruption min_duration) and only the
false-interruption timer resumes it, 2.0 s after the caller stops (turn.py:196 default; armed in agent_activity.py:2503
on_end_of_speech). About 2.7 s for a short "mm-hm" in tests/test_backchannel.py; the library has no public early resume.

Sounds only: an answer-like word (yeah, okay, right, sure) is never held, so a "yeah" over a question's last words is
still a turn. The text compared is the raw transcript, before guard_turn; it is matched only, never logged or stored."""
import re
from collections.abc import AsyncIterable, AsyncIterator, Callable
from dataclasses import replace

from livekit.agents import stt

# closed vocabulary of non-word sounds and their Whisper spellings ("Mm-hmm", "Mhm", "Uh-huh", "Um-hum", "Hmm")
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
                continue  # an interim would otherwise be kept and joined to the next turn's text
            held()
            ev = replace(ev, alternatives=[replace(ev.alternatives[0], text="", words=None)])
        yield ev
