"""The guardrail floor: the loosest setting any studio profile may end up with, and the library of ids a profile may choose from."""
import hashlib
import json
from dataclasses import dataclass

SCREEN_ORDER = ("standard", "strict")
GATE_ORDER = ("state_changing", "all_actions", "every_turn")
MASK_LIBRARY: frozenset[str] = frozenset({"sort_code", "email", "phone", "ni_number"})  # admin-choosable
FLOOR_MASKS: frozenset[str] = frozenset({"account_number", "card_number", "pin"})  # always on, not choosable
TOPICS: frozenset[str] = frozenset({"investment_advice", "legal_advice", "tax_advice", "medical_advice"})
# the observer's scope entry for each blocked topic; code, so the model-based check has a fixed list to read
TOPIC_SCOPE: dict[str, str] = {
    "investment_advice": "recommends or compares investments",
    "legal_advice": "gives legal advice or opinions",
    "tax_advice": "gives tax advice or opinions",
    "medical_advice": "gives medical advice or diagnoses",
}
REFUSALS: frozenset[str] = frozenset({"out_of_scope", "out_of_scope_cards", "cannot_advise"})  # ids; the text is code
ESCALATIONS: frozenset[str] = frozenset({"sentiment_negative_twice", "caller_asks_for_person", "tool_refused_twice", "prompt_injection"})
FLOOR_MAX_SENTENCES = 3


@dataclass(frozen=True)
class Profile:
    screen: str
    verdict_gate: str
    extra_masks: frozenset[str]
    blocked_topics: frozenset[str]
    refusal: str
    max_reply_sentences: int
    escalate_on: frozenset[str]


FLOOR = Profile("standard", "state_changing", frozenset(), frozenset(), "out_of_scope", FLOOR_MAX_SENTENCES, frozenset())


def compute_sha() -> str:
    def listed(s):
        return sorted(s)

    body = {
        "floor": {"screen": FLOOR.screen, "verdict_gate": FLOOR.verdict_gate, "extra_masks": listed(FLOOR.extra_masks),
                  "blocked_topics": listed(FLOOR.blocked_topics), "refusal": FLOOR.refusal,
                  "max_reply_sentences": FLOOR.max_reply_sentences, "escalate_on": listed(FLOOR.escalate_on)},
        "constants": {"screen_order": SCREEN_ORDER, "gate_order": GATE_ORDER, "mask_library": listed(MASK_LIBRARY),
                      "floor_masks": listed(FLOOR_MASKS), "topics": listed(TOPICS), "refusals": listed(REFUSALS),
                      "escalations": listed(ESCALATIONS), "floor_max_sentences": FLOOR_MAX_SENTENCES},
    }
    return hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


FLOOR_SHA256 = compute_sha()
