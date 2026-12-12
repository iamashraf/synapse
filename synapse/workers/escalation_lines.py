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
    "taken_over": "I'm bringing in a colleague to help you. Please hold on a moment.",
    "holding": "One moment, please. I'm checking who on the team is free to take your call.",
    "escalation_limit": "I can't ask the team again just now, so I'll keep helping you myself. You can also start a chat or call back later.",
}

UNAVAILABLE = "I can't put you through to a person right now, so I'll keep helping you myself."

NO_COLLEAGUE = "I am sorry, I cannot reach a colleague right now. Please call back later. Goodbye."
FAULT_HANDOFF = "Sorry, I'm having trouble on my side, so I'm passing you to a colleague. Please stay on the line."
FAULT_RETRY = "I couldn't reach a colleague yet. Please stay on the line while I keep trying."
FAULT_NO_TEAM = "Sorry, I'm having trouble on my side and can't help any further right now. Please call back later."
FAULT_GAVE_UP = "I'm sorry, I can't reach a colleague right now. Please call back later."
DEAD_ENDS = frozenset({"nobody", "outside_hours", "timeout", "escalation_limit"})

_SAFE_NAME = re.compile(r"[A-Za-z .'-]{1,40}")


def escalation_line(key: str, display_name: str | None = None) -> str | None:
    text = ESCALATION.get(key)
    if text is None:
        return None
    name = display_name if display_name and _SAFE_NAME.fullmatch(display_name) else "a colleague"
    return text.format(display_name=name)
