"""The fixed list of supervisor interventions: plain data, no livekit import. Coach notes are written here, never by a model.
The desk's request bodies are here too, so the console and call-state validate them with one definition."""
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt

KINDS = ("coach", "lock", "flag")  # what an observer may propose; ending or moving a call is never one
# the (signal name, value) pairs that back each kind: an intervention cites at least one such signal of the same call
EVIDENCE: dict[str, frozenset[tuple[str, str]]] = {
    "coach": frozenset({("sentiment", "frustrated"), ("sentiment", "angry"), ("sentiment", "distressed")}),
    "flag": frozenset({("sentiment", "angry"), ("sentiment", "distressed"), ("guard", "medium"), ("guard", "high")}),
    "lock": frozenset({("guard", "medium"), ("guard", "high")}),
}


def allowed_kinds(raw: str) -> frozenset[str]:
    """OBSERVER_INTERVENTIONS: a comma list from KINDS. Empty, the default, is score-only. Anything else (`end` too) stops the start."""
    got = {k.strip() for k in raw.split(",") if k.strip()}
    if bad := got - set(KINDS):
        raise ValueError("OBSERVER_INTERVENTIONS: not allowed: " + ", ".join(sorted(bad)))
    return frozenset(got)

COACH_NOTES: dict[str, str] = {
    "apologise_then_answer": "The caller is frustrated. Apologise once in a few words, then give the answer first.",
    "calm_and_brief": "The caller is angry. Stay calm, keep each reply to one short sentence, and offer one clear next step.",
    "check_in": "The caller sounds distressed. Be gentle, ask one short question about how you can help, and do not rush them.",
}

HANDBACK_DISPOSITIONS = ("resolved", "callback_needed", "no_answer")
HANDBACK_TOPICS: dict[str, str] = {
    "card_lost": "the lost or stolen card",
    "card_freeze": "freezing a card",
    "card_replacement": "a replacement card",
    "balance": "the account balance",
    "transactions": "recent transactions",
    "complaint": "the complaint",
    "other": "another question",
}
HANDBACK_MOODS: dict[str, str] = {
    "calm": "",
    "upset": "The caller was upset: be brief and kind.",
    "confused": "The caller was confused: use short, plain steps.",
}


class HandBack(BaseModel):  # the closed hand-back summary: codes only, nothing typed reaches the assistant
    model_config = ConfigDict(extra="forbid", strict=True)
    disposition: Literal[HANDBACK_DISPOSITIONS]  # type: ignore[valid-type]
    done: list[Literal[tuple(HANDBACK_TOPICS)]] = Field(default_factory=list, max_length=len(HANDBACK_TOPICS))  # type: ignore[valid-type]
    todo: list[Literal[tuple(HANDBACK_TOPICS)]] = Field(default_factory=list, max_length=len(HANDBACK_TOPICS))  # type: ignore[valid-type]
    mood: Literal[tuple(HANDBACK_MOODS)]  # type: ignore[valid-type]
    identity_checked: StrictBool


class DeskPresence(BaseModel):  # what the desk browser may set: its own state only, never a name, team or routing skill
    model_config = ConfigDict(extra="forbid")
    state: str = Field(max_length=16)
    reason: str | None = Field(None, max_length=16)


class Presence(DeskPresence):  # call-state's body; people are keyed by staff id and named by the console, never here
    team: str | None = Field(None, max_length=32)
    skills: list[Annotated[str, Field(max_length=40)]] | None = Field(None, max_length=8)


class Page(BaseModel):
    model_config = ConfigDict(extra="forbid")
    page: str | None = Field(None, pattern=r"^[0-9a-f]{32}$")


class RoutingMode(BaseModel):
    model_config = ConfigDict(extra="forbid")
    mode: StrictInt = Field(ge=0, le=2)  # 0 today's pick, 1 rules, 2 scored
    version: StrictInt = Field(ge=0)  # the version the caller read; a stale one is a 409


class RoutingQueue(BaseModel):  # one queue as Engine.save_routing takes it; the engine's validate_routing judges the values
    model_config = ConfigDict(extra="forbid")
    qid: str = Field(max_length=32)
    name: str = Field(max_length=40)
    skills: list[Annotated[str, Field(max_length=40)]] = Field(max_length=8)
    hours: str | dict[str, list[list[str]]]  # "always" or a day map
    tz: str = Field(max_length=64)
    priority: StrictInt
    ring_s: StrictInt
    max_wait_s: StrictInt
    sl_target_s: StrictInt
    wrapup_s: StrictInt


class RoutingSave(BaseModel):  # the whole routing document: a save replaces it, so the same body twice is the same state
    model_config = ConfigDict(extra="forbid")
    queues: list[RoutingQueue] = Field(max_length=8)
    queue_map: dict[Annotated[str, Field(max_length=40)], Annotated[str, Field(max_length=32)]] = Field(max_length=8)
    skill_fallback_s: StrictInt


def handback_note(summary: dict) -> str | None:
    """The fixed note for the assistant's next turn from a hand-back's closed summary; None for anything off the lists.
    The colleague's "identity checked" never relaxes verification: only a "no" is told, so the assistant stays careful."""
    try:
        done, todo, mood, checked = list(summary["done"]), list(summary["todo"]), summary["mood"], summary["identity_checked"]
    except (KeyError, TypeError):
        return None
    if not all(t in HANDBACK_TOPICS for t in done + todo) or mood not in HANDBACK_MOODS or not isinstance(checked, bool):
        return None
    parts = ["A colleague spoke with the caller and has handed the call back to you. Do not ask the caller to repeat what they told your colleague."]
    if done:
        parts.append("Your colleague dealt with: " + ", ".join(HANDBACK_TOPICS[t] for t in done) + ". Do not ask about these again.")
    parts.append("Still to do: " + ", ".join(HANDBACK_TOPICS[t] for t in todo) + ". Offer the first of these next." if todo
                 else "Nothing is left to do: ask whether there is anything else.")
    if HANDBACK_MOODS[mood]:
        parts.append(HANDBACK_MOODS[mood])
    if not checked:
        parts.append("Your colleague did not check who the caller is.")
    return " ".join(parts)

# a reviewer's reason for rejecting a pending action: a closed code the caller hears as a fixed line (workers.lines.review_rejected)
REJECT_REASONS = ("checks_needed", "not_eligible", "team_will_call")
NOTE_MAX = 200  # a reviewer's note: staff text, masked, kept for Explain; never said to the caller nor shown to the model
