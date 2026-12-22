"""The offer of a person: the caller's yes or no to it, and the speech handle of the reply that made it."""
import importlib
import logging
import re
from typing import NamedTuple

log = logging.getLogger(__name__)
_SPEECH_VAR = ("livekit.agents.voice.agent_activity", "_SpeechHandleContextVar")
_WARNED_NO_SPEECH_HANDLE = False


def _speech_var():
    """The library's private context variable that holds the reply's speech handle, or None (one warning) when a library
    upgrade removed or changed it."""
    global _WARNED_NO_SPEECH_HANDLE
    try:
        module, name = _SPEECH_VAR
        return getattr(importlib.import_module(module), name)
    except Exception as e:
        if not _WARNED_NO_SPEECH_HANDLE:
            _WARNED_NO_SPEECH_HANDLE = True
            log.warning("no offer is armed: the library's speech handle lookup failed: %s", type(e).__name__)
        return None


def _reply_speech():
    """The speech handle of the reply being generated. Not session.current_speech: the model starts before the reply's
    speech does. None when the library's private symbol is gone: no offer is armed."""
    var = _speech_var()
    return None if var is None else var.get(None)


_YES = {"yes", "yeah", "yep", "yes please", "yeah please", "yes pass it on", "pass it on", "please do", "yes please do", "sure", "sure please",
        "okay yes", "ok yes", "yes okay", "yes ok"}


# "yes, pass the question", "go ahead please": a yes that names only the offer itself, never another request
_YES_PASS = re.compile(r"(?:(?:yes|yeah|yep|sure|ok|okay|please) )*(?:(?:pass|send|give) (?:it|that|the question|my question)"
                       r"(?: on| over| along)?(?: to (?:them|the team|your team))?|go ahead|do that)(?: please)?")


def _is_yes(text: str) -> bool:
    words = " ".join(re.findall(r"[a-z]+", text.lower().replace("\u2019", "'")))
    return words in _YES or _YES_PASS.fullmatch(words) is not None


_NO = {"no", "no thanks", "no thank you", "nope", "not now", "no please"}


def _is_no(text: str) -> bool:
    return " ".join(re.findall(r"[a-z]+", text.lower().replace("\u2019", "'"))) in _NO


class _Offer(NamedTuple):
    trigger: str
    reason: str
    attachment: dict
    speech: object
    answer_id: str

