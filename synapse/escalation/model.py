"""Escalation types: closed sets, rows, event payloads and the two seams (EventSink, Hooks)."""
from dataclasses import dataclass
from typing import Literal, Protocol

from pydantic import BaseModel, ConfigDict

State = Literal["queued", "offered", "connecting", "live", "returned", "unstaffed", "closed"]
Priority = Literal["normal", "high"]
Trigger = Literal["caller_request", "ai_flag", "supervisor_flag", "hop_limit", "account_locked",
                  "knowledge_refused", "regulated_topic", "low_confidence", "flow_step", "consult_take_call",
                  "context_limit"]
# a stored row and its event may also say "transfer", or "over_limit" (call-state's name for the caller's yes to an offer
# made for a tool result over its limit); the worker's Escalate body takes Trigger, so a worker cannot send either
RowTrigger = Literal[Trigger, "transfer", "over_limit"]
Reason = Literal["asked_for_person", "complaint", "cannot_help", "hop_limit", "account_locked", "guard_flag",
                 "supervisor", "knowledge_refused", "regulated_topic", "low_confidence", "flow", "context_limit", "context_overflow", "cost_limit",
                 # the knowledge worker's regulated topics (synapse/knowledge/escalation.py REGULATED_TOPICS), sent as the reason
                 "bereavement", "fraud", "financial_difficulty", "vulnerability", "legal", "investment"]
PresenceState = Literal["offline", "ready", "not_ready", "reserved", "on_call", "wrap_up"]
NotReady = Literal["break", "meal", "training", "meeting", "missed_offer", "connection_lost"]
Mode = Literal["active", "waiting", "passive"]
LineKey = Literal["queued", "reassure", "nobody", "outside_hours", "timeout", "accepted", "back_to_ai", "transferred", "escalation_limit", "taken_over", "holding"]

# The wrap-up disposition: the one closed list, stored in the escalation outcome.
DISPOSITIONS = ("resolved", "callback_needed", "transferred", "no_answer")
SKILLS = ("cards", "accounts", "disputes", "lending", "knowledge")
LINE_KEYS = ("queued", "reassure", "nobody", "outside_hours", "timeout", "accepted", "back_to_ai", "transferred", "escalation_limit", "taken_over", "holding")
OPEN_STATES = frozenset({"queued", "offered", "connecting", "live"})
FINAL_STATES = frozenset({"unstaffed", "returned", "closed"})


def mode_of(state: str) -> Mode:
    if state in ("queued", "offered", "connecting"):
        return "waiting"
    return "passive" if state == "live" else "active"


class MediaUnavailable(Exception):
    pass


@dataclass(frozen=True)
class Snapshot:
    """Queue settings copied into an escalation at creation."""
    ring_s: int
    max_wait_s: int
    sl_target_s: int
    wrapup_s: int
    skills: tuple[str, ...]
    skill_fallback_s: int
    hours_open: bool
    hold: bool = False  # opened by R22 (nobody signed in): the window's end says "nobody" and is unstaffed (R23)


@dataclass(frozen=True)
class Queue:
    qid: str
    name: str
    skills: tuple[str, ...]
    priority: int
    ring_s: int
    max_wait_s: int
    sl_target_s: int
    wrapup_s: int
    hours: object  # "always" or the day map; parsed by hours.parse_hours
    tz: str
    changed_by: str
    changed_at: float


@dataclass(frozen=True)
class Escalation:
    eid: str
    call_id: str
    kind: str
    qid: str
    state: State
    priority: Priority
    trigger: RowTrigger
    reason: Reason
    queued_at: float
    offered_to: str | None
    offer_expires: float | None
    owner: str | None
    accepted_at: float | None
    connect_deadline: float | None
    live_at: float | None
    ended_at: float | None
    outcome: str | None
    declined_by: tuple[str, ...]
    attachment: dict | None
    snapshot: Snapshot
    max_wait_at: float | None
    last_directive_at: float | None
    media_lost_since: float | None


@dataclass(frozen=True)
class Presence:
    user: str
    state: PresenceState
    reason: NotReady | None
    since: float
    last_heartbeat: float
    last_idle_at: float | None
    skills: tuple[str, ...]
    team: str | None
    wrapup_until: float | None
    wrapup_extended: bool
    left_at: float | None = None  # a desk page said it was closing; a beat from another page clears it
    left_pages: tuple[str, ...] = ()  # the ids of the pages that left (newest 8): their late beats do not count
    wrapup_expired: str | None = None  # the eid whose wrap-up ran out unsaved: a late save may still record its disposition


@dataclass(frozen=True)
class Directive:
    call_id: str
    seq: int
    eid: str | None  # None: an escalation_limit line, said with no row
    key: str  # a LineKey, or person_say
    ts: float
    text: str | None = None  # chat text of a person_say; already masked
    author: str | None = None  # the staff user who typed a person_say; never sent to the worker

    def as_json(self) -> dict:
        d = {"seq": self.seq, "key": self.key}
        return {**d, "text": self.text} if self.text is not None else d


class _Payload(BaseModel):
    # Ids, state names, queue ids and counts only: no customer id, no free text.
    model_config = ConfigDict(frozen=True, extra="forbid")


class EscalationEvent(_Payload):
    eid: str
    call_id: str
    qid: str
    state: State
    priority: Priority
    trigger: RowTrigger
    offered_to: str | None = None
    owner: str | None = None
    queued_at: float


class PresenceEvent(_Payload):
    user: str
    state: PresenceState
    reason: NotReady | None = None
    team: str | None = None


class QueueEvent(_Payload):
    qid: str
    queued: int
    oldest_wait_s: float


class EventSink(Protocol):
    """append inside the transaction, publish after commit, discard on failure."""
    def append(self, call_id: str | None, kind: str, payload: dict) -> int: ...
    def publish(self) -> None: ...
    def discard(self) -> None: ...


class Hooks(Protocol):
    def mint_token(self, call_id: str, user: str) -> None: ...
    def revoke_token(self, call_id: str, user: str) -> None: ...
    def on_live(self, call_id: str, user: str) -> None: ...
    def on_returned(self, call_id: str, outcome: str) -> None: ...


class NoHooks:
    def mint_token(self, call_id: str, user: str) -> None:
        raise MediaUnavailable("no media hook installed")

    def revoke_token(self, call_id: str, user: str) -> None:
        pass

    def on_live(self, call_id: str, user: str) -> None:
        pass

    def on_returned(self, call_id: str, outcome: str) -> None:
        pass
