"""Fixed spoken lines for escalation, keyed by the call-state directive key. No line names a person."""
from synapse.guard.fixed_lines import SPOKEN

ESCALATION: dict[str, str] = {
    "queued": SPOKEN["QUEUED"],
    "reassure": "Thanks for waiting. You're still in the queue for the team.",
    "nobody": "Nobody on the team is free right now, so I'll keep helping you. What do you need?",
    "outside_hours": "Our team isn't available right now, so I'll keep helping you. What do you need?",
    "timeout": "Sorry, the team is still busy. I'll keep helping you. What do you need?",
    "accepted": "Thanks for waiting. I'm putting you through to a colleague now.",
    "back_to_ai": "Hi, it's the assistant again. Let me pick up from here.",
    "transferred": SPOKEN["TRANSFERRED"],
    "taken_over": "I'm bringing in a colleague to help you. Please hold on a moment.",
    "holding": "Just a moment, please. I'm checking who on the team is free to take your call.",
    "escalation_limit": "I can't ask the team again just now. Would you like me to keep helping, or would you rather call back later?",
}

UNAVAILABLE = "I can't put you through to a person right now. What do you need?"

NO_COLLEAGUE = "I am sorry, I cannot reach a colleague right now. Please call back later. Goodbye."
FAULT_HANDOFF = "Sorry, I'm having trouble on my side, so I'm passing you to a colleague. Please stay on the line."
FAULT_RETRY = "I couldn't reach a colleague yet. Please stay on the line while I keep trying."
FAULT_NO_TEAM = "Sorry, I'm having trouble on my side and can't help any further right now. Please call back later."
FAULT_GAVE_UP = "I'm sorry, I can't reach a colleague right now. Please call back later."
DEAD_ENDS = frozenset({"nobody", "outside_hours", "timeout", "escalation_limit"})


def escalation_line(key: str) -> str | None:
    return ESCALATION.get(key)
