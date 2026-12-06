"""Fixed spoken lines for escalation, keyed by the call-state directive key."""
import re

from synapse.guard.fixed_lines import SPOKEN

ESCALATION: dict[str, str] = {
    "queued": SPOKEN["QUEUED"],
    "reassure": "Thanks for waiting. You're still in the queue for the team.",
    "nobody": "There's no one on the team free right now, so I'll keep helping you myself.",
    "outside_hours": "Our team isn't available at the moment, so I'll keep helping you myself.",
    "timeout": "I'm sorry, the team is still busy. I'll carry on helping you, and you can ask again at any time.",
    "accepted": "Thanks for waiting. I'm putting you through to {display_name} now.",
    "back_to_ai": "Hi, it's the assistant again. Let me pick up from here.",
    "transferred": SPOKEN["TRANSFERRED"],
    "taken_over": "I'm bringing in a colleague to help you. Please hold on a moment.",  # a supervisor took the call from the assistant (R21)
    # the escalation caps (ADR 0097); its second sentence is WAITING_NOTICE's, the fixed way to reach a person later
    "escalation_limit": "I can't ask the team again just now, so I'll keep helping you myself. You can also start a chat or call back later.",
}

UNAVAILABLE = "I can't put you through to a person right now, so I'll keep helping you myself."  # worker-only: not a call-state directive key

# a line whose agent only passes callers to a person says this, then ends, when no person can take the call
NO_COLLEAGUE = "I am sorry, I cannot reach a colleague right now. Please call back later. Goodbye."
# a fault the assistant cannot carry on through (a broken flow, the model or speech failing): the call goes to a person and
# never ends (human.start_fault_handoff). The first line, the one after an attempt that found nobody or could not reach the
# team, and the one once the attempts are spent; the call stays open after each.
FAULT_HANDOFF = "Sorry, I'm having trouble on my side, so I'm passing you to a colleague. Please stay on the line."
FAULT_RETRY = "I couldn't reach a colleague yet. Please stay on the line while I keep trying."
FAULT_NO_TEAM = "Sorry, I'm having trouble on my side and can't help any further right now. Please call back later."  # no humans flag
FAULT_GAVE_UP = "I'm sorry, I can't reach a colleague right now. Please call back later."
DEAD_ENDS = frozenset({"nobody", "outside_hours", "timeout", "escalation_limit"})  # the directive keys after which no person is coming

_SAFE_NAME = re.compile(r"[A-Za-z .'-]{1,40}")


def escalation_line(key: str, display_name: str | None = None) -> str | None:
    text = ESCALATION.get(key)
    if text is None:
        return None
    name = display_name if display_name and _SAFE_NAME.fullmatch(display_name) else "a colleague"
    return text.format(display_name=name)
