"""Fixed spoken lines for escalation, keyed by the call-state directive key."""
import re

ESCALATION: dict[str, str] = {
    "queued": "I'll get a member of our team for you. It may take a minute or two.",
    "reassure": "Thanks for waiting. You're still in the queue for the team.",
    "nobody": "There's no one on the team free right now, so I'll keep helping you myself.",
    "outside_hours": "Our team isn't available at the moment, so I'll keep helping you myself.",
    "timeout": "I'm sorry, the team is still busy. I'll carry on helping you, and you can ask again at any time.",
    "accepted": "Thanks for waiting. I'm putting you through to {display_name} now.",
    "back_to_ai": "Hi, it's the assistant again. Let me pick up from here.",
}

UNAVAILABLE = "I can't put you through to a person right now, so I'll keep helping you myself."  # worker-only: not a call-state directive key

_SAFE_NAME = re.compile(r"[A-Za-z .'-]{1,40}")


def escalation_line(key: str, display_name: str | None = None) -> str | None:
    text = ESCALATION.get(key)
    if text is None:
        return None
    name = display_name if display_name and _SAFE_NAME.fullmatch(display_name) else "a colleague"
    return text.format(display_name=name)
