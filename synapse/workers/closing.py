"""The end_call tool: the caller is done. The first call asks once for brief feedback; the next call says goodbye and
ends the call. Code speaks both lines. A plain answer to the feedback question never reaches the model: code says the
goodbye (is_feedback). The spoken answer stays in the call's transcript; its rating (spoken_rating) is stored once per call.

The tool is on unless SYNAPSE_CLOSING_FEEDBACK=0. end() is not behind the flag: it is every end the assistant makes."""
import logging
import os
import re

from livekit.agents import AgentTask, RunContext, StopResponse, function_tool

from synapse.workers import lines
from synapse.workers.common import audit_rows

log = logging.getLogger(__name__)


def enabled() -> bool:
    return os.environ.get("SYNAPSE_CLOSING_FEEDBACK", "1") != "0"

DESCRIPTION = ("Call this when the caller says they have nothing more and want to finish the call. The first call asks "
               "the caller for brief feedback; the system speaks it. After they answer or decline, call it again: the "
               "system says goodbye and ends the call. If they raise a new request instead, help them and do not call it. "
               "Say nothing yourself when you call it.")
REFUSED = "The call cannot end now. Nothing was said. Carry on helping the caller."

# a closed list: one word outside it and the model decides, so a new request is never hung up on
_FEEDBACK_WORDS = frozenset("""yes yeah yep no nope not it it's its that that's was is wasn't isn't very really quite so pretty too bit
a the call at all and but good great fine okay ok alright right helpful unhelpful useful useless quick fast slow easy clear
nice lovely perfect excellent brilliant amazing happy bad poor terrible nothing everything thanks thank you much cheers
bye goodbye""".split())
_WORD = re.compile(r"[a-z']+|\d+")
MAX_FEEDBACK_WORDS = 12


def is_feedback(text: str) -> bool:
    """A short answer or refusal to the feedback question, with no request in it."""
    words = _WORD.findall(text.lower().replace("\u2019", "'"))
    return 0 < len(words) <= MAX_FEEDBACK_WORDS and not text.rstrip().endswith("?") and all(w in _FEEDBACK_WORDS for w in words)


# a closed word map: the answer becomes a number, never stored as text; anything else is unrated
_RATING_WORDS = {
    **dict.fromkeys(("awful", "terrible", "horrible", "dreadful", "appalling", "rubbish", "useless", "worst"), 1),
    **dict.fromkeys(("bad", "poor", "unhelpful", "disappointing", "frustrating", "slow"), 2),
    **dict.fromkeys(("okay", "ok", "fine", "alright", "average"), 3),
    **dict.fromkeys(("good", "helpful", "useful", "nice", "quick"), 4),
    **dict.fromkeys(("great", "excellent", "brilliant", "amazing", "perfect", "fantastic", "wonderful", "lovely", "superb"), 5),
}
_NEGATIONS = frozenset({"not", "no", "never", "wasn't", "isn't", "wasnt", "isnt", "didn't", "didnt", "nothing"})


def spoken_rating(text: str) -> int | None:
    """The caller's answer to the feedback question as 1 to 5: rating words that agree, no negation. Else None (unrated)."""
    words = _WORD.findall(text.lower().replace("’", "'"))
    found = {_RATING_WORDS[w] for w in words if w in _RATING_WORDS}
    return found.pop() if len(found) == 1 and not _NEGATIONS & set(words) else None


def can_close(deps, session) -> bool:
    """Only a voice call the assistant holds: not a chat, not while a person has the call, is on it or is waited for,
    not while the keypad is open, and not inside a confirmation or verification (an AgentTask)."""
    return (deps.channel == "voice" and deps.mode == "active" and not deps.expecting
            and not (deps.staff is not None and deps.staff.live) and not isinstance(session.current_agent, AgentTask))


def person_has_call(deps) -> bool:
    """A person has the call: taken over or live (passive), a staff voice in the room, or one accepted and connecting."""
    pump = getattr(deps, "pump", None)
    return (deps.mode == "passive" or (deps.staff is not None and deps.staff.live)
            or (pump is not None and getattr(pump, "coming", False)))


def note_end(deps, reason: str) -> None:
    """Why the coming end step will end the call (an agent's store.END_REASONS), said before that step is reached. Only
    end() turns it into the call's end reason; an end that is refused, or never comes, forgets it."""
    deps.end_hint = deps.end_hint or reason


def keep_reply(session) -> None:
    """The reply being generated carries a closing line: the caller cannot cut it off."""
    if (h := session.current_speech) is not None and not h.interrupted:
        h.allow_interruptions = False


def end(session, reason: str, line: str | None = None) -> bool:
    """Every end the assistant makes: `line` (or the closing line already queued) plays in full, uninterruptible; the
    session drains and closes, and agent.py then ends the job and reports the reason. Never while a person has the call:
    False, nothing said, and the call stays theirs."""
    deps = session.userdata
    reason, deps.end_hint = deps.end_hint or reason, ""
    if person_has_call(deps):
        log.warning("call %s: the assistant's end (%s) refused: a person has the call", deps.call_id, reason)
        return False
    if line:
        session.say(line, allow_interruptions=False)
    deps.end_reason = deps.end_reason or reason
    session.shutdown(drain=True)
    return True


def say_goodbye(session, deps) -> None:
    """The goodbye, uninterruptible so it plays in full; drain closes the session after it. Once only."""
    if deps.closing == "done":
        return
    deps.closing = "done"
    end(session, "goodbye", lines.GOODBYE)


def close(session, deps) -> None:
    """The first time, ask for feedback; once asked, the goodbye."""
    if deps.closing:
        say_goodbye(session, deps)
    else:
        deps.closing = "asked"
        session.say(lines.FEEDBACK_ASK)


def make_end_call_tool():
    @function_tool(name="end_call", description=DESCRIPTION)
    async def end_call(context: RunContext) -> str:
        deps, session = context.userdata, context.session
        agent = session.current_agent
        if not can_close(deps, session):
            audit_rows(deps.call_id, agent.label, [("tools.call", "refused", "tool_denied")], resource="tool:end_call")
            return REFUSED
        if agent._claim == "end" or not agent._claim_turn("end"):
            raise StopResponse()
        audit_rows(deps.call_id, agent.label, [("tools.call", "success", "tool_ok")], resource="tool:end_call")
        close(session, deps)
        raise StopResponse()
    return end_call
