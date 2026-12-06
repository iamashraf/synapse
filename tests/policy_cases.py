"""Builders and the case table for the production rules. Later pieces append cases for the routes they wire."""
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from typing import Any

from synapse.callmemory import CallMemory
from synapse.policy.model import CallFacts, Context, Resource, Subject

CALL_ID = "a" * 32
OTHER_CALL = "b" * 32
NOW = 1000.0
LIMITS = {"hop_limit": 6, "confirm_ttl": 120}
HANDLES = {"card-1": "CARD-1001-A", "card-3": "CARD-1002-A"}  # card-3 belongs to another customer
OWNERS = {"CARD-1001-A": "C1001", "CARD-1001-B": "C1001", "CARD-1002-A": "C1002"}
WALL = datetime(2026, 11, 13, tzinfo=timezone.utc)

AGENT_CAP = Subject("agent", "internal", "capability", CALL_ID)
AGENT_MEM = replace(AGENT_CAP, audience="memory")
AGENT_KNW = replace(AGENT_CAP, audience="knowledge")
MEMORY_CAP = replace(AGENT_CAP, identity="memory")  # the legacy forwarded worker token
KNOWLEDGE_CAP = replace(AGENT_CAP, identity="knowledge")
MEMORY_TICKET = Subject("memory", "internal", "memory", CALL_ID)
KNOWLEDGE_TICKET = Subject("knowledge", "internal", "knowledge", CALL_ID)
BROWSER_ANON = Subject("browser", "public")
BROWSER_CALLER = Subject("browser", "public", "caller", CALL_ID)

PENDING_FRESH = {"card_id": "CARD-1001-A", "confirmed_at": NOW - 120.0}  # on the boundary: still usable
PENDING_STALE = {"card_id": "CARD-1001-A", "confirmed_at": NOW - 121.0}
PENDING_UNCONFIRMED = {"card_id": "CARD-1001-A", "confirmed_at": None}
PENDING_OTHER_CARD = {"card_id": "CARD-1001-B", "confirmed_at": NOW}
ORDER_FRESH = {**PENDING_FRESH, "action": "order_card"}  # the same record, naming the order
ORDER_UNCONFIRMED = {**PENDING_UNCONFIRMED, "action": "order_card"}


def facts(state="verified", customer="C1001", pending_handoff=None, pending=None, active="lost_card",
          tier="strong_verified", hops=0, guard_locked=False) -> CallFacts:
    return CallFacts(state, customer, pending_handoff, pending, dict(HANDLES), CallMemory(active=active, tier=tier, hops=hops), guard_locked)


def ctx(call: CallFacts | None = None, now: float = NOW) -> Context:
    return Context(now=now, wall=WALL, call=call, limits=dict(LIMITS))


def call_res(**attrs: Any) -> Resource:
    return Resource("call", CALL_ID, attrs=attrs)


def bank_res(name: str, card: str = "card-1", call_id: str = CALL_ID) -> Resource:
    real = HANDLES.get(card)
    return Resource("card", call_id, attrs={"name": name, "card_real": real, "card_owner": OWNERS.get(real)})


@dataclass(frozen=True)
class Case:
    rule_id: str  # the rule row this case exercises
    name: str
    subject: Subject
    action: str
    resource: Resource
    ctx: Context
    allow: bool
    rule: str  # the rule that must decide
    reason: str | None = None


CASES: list[Case] = []


def add(rule_id, name, subject, action, resource, context, allow, rule=None, reason=None):
    CASES.append(Case(rule_id, name, subject, action, resource, context, allow, rule or rule_id, reason))


OPEN, ENDED = ctx(facts()), ctx(facts(state="ended"))
add("P0a", "page on public", BROWSER_ANON, "page.read", Resource("page"), ctx(), True)
add("P0a", "page on internal", AGENT_CAP, "page.read", Resource("page"), ctx(), False, "P29", "wrong listener")
add("P0b", "health from agent", AGENT_CAP, "health.read", Resource("health"), ctx(), True)
add("P0b", "health from browser", replace(BROWSER_ANON, listener="internal"), "health.read", Resource("health"), ctx(), False, "P29", "identity not allowed")
add("P0b", "health on public", BROWSER_ANON, "health.read", Resource("health"), ctx(), False, "P29", "wrong listener")
add("P0b", "health with no identity", Subject(None, "internal"), "health.read", Resource("health"), ctx(), False, "P29", "identity not allowed")

add("P0c", "test reset from e2e", Subject("e2e", "internal"), "test.reset_bank", Resource("test"), ctx(), True)
for _who in ("agent", "ops", "memory", "console"):
    add("P0c", f"test reset from {_who}", Subject(_who, "internal"), "test.reset_bank", Resource("test"), ctx(), False, "P29", "identity not allowed")
add("P0c", "test reset on public", Subject("ops", "public"), "test.reset_bank", Resource("test"), ctx(), False, "P29", "wrong listener")
add("P0c", "test reset with no identity", Subject(None, "internal"), "test.reset_bank", Resource("test"), ctx(), False, "P29", "identity not allowed")

# P1 create
add("P1", "good origin, admitted", BROWSER_ANON, "call.create", Resource("call", attrs={"origin_ok": True, "admit_refusal": None}), ctx(), True)
add("P1", "bad origin", BROWSER_ANON, "call.create", Resource("call", attrs={"origin_ok": False, "admit_refusal": None}), ctx(), False, reason="origin")
for r in ("rate_limit", "client_cap", "concurrent_cap"):
    add("P1", f"refused {r}", BROWSER_ANON, "call.create", Resource("call", attrs={"origin_ok": True, "admit_refusal": r}), ctx(), False, reason=r)
add("P1", "an agent cannot create", AGENT_CAP, "call.create", Resource("call", attrs={"origin_ok": True, "admit_refusal": None}), ctx(), False, "P29", "wrong listener")
add("P1", "wrong identity on public", Subject("agent", "public"), "call.create", Resource("call", attrs={"origin_ok": True, "admit_refusal": None}), ctx(), False, "P29", "identity not allowed")

# P2 verify
V = lambda cid="C1001", locked=False: call_res(customer_id=cid, locked=locked)  # noqa: E731
add("P2", "first verify", BROWSER_CALLER, "call.verify", V(), ctx(facts("unverified", None)), True)
add("P2", "same customer again", BROWSER_CALLER, "call.verify", V(), OPEN, True)
add("P2", "no token", BROWSER_ANON, "call.verify", V(), ctx(facts("unverified", None)), False, "P29", "wrong audience")
add("P2", "token of another call", replace(BROWSER_CALLER, bound_call=OTHER_CALL), "call.verify", V(), ctx(facts("unverified", None)), False, reason="bad token")
add("P2", "worker capability on public", Subject("browser", "public", "capability", CALL_ID), "call.verify", V(), ctx(facts("unverified", None)), False, "P29", "wrong audience")
add("P2", "ended", BROWSER_CALLER, "call.verify", V(), ENDED, False, reason="call ended")
add("P2", "other customer", BROWSER_CALLER, "call.verify", V("C1002"), OPEN, False, reason="already verified")
add("P2", "locked", BROWSER_CALLER, "call.verify", V(locked=True), ctx(facts("unverified", None)), False, reason="account locked")
add("P2", "internal listener", replace(BROWSER_CALLER, listener="internal"), "call.verify", V(), ctx(facts("unverified", None)), False, "P29", "wrong listener")

# P3 / P3a end and closed
add("P3", "caller hangs up", BROWSER_CALLER, "call.end", call_res(), OPEN, True)
add("P3", "token of another call", replace(BROWSER_CALLER, bound_call=OTHER_CALL), "call.end", call_res(), OPEN, False, reason="bad token")
add("P3", "no token", BROWSER_ANON, "call.end", call_res(), OPEN, False, "P29", "wrong audience")
for act in ("call.end", "call.closed"):
    add("P3a", f"agent {act}", AGENT_CAP, act, call_res(), OPEN, True)
    add("P3a", f"{act} with a ticket", AGENT_MEM, act, call_res(), OPEN, False, "P29", "wrong audience")
    add("P3a", f"{act} of another call", replace(AGENT_CAP, bound_call=OTHER_CALL), act, call_res(), OPEN, False, reason="bad token")
add("P3v", "caller adds a voice leg", BROWSER_CALLER, "call.voice_leg", call_res(), OPEN, True)
add("P3v", "voice leg of another call", replace(BROWSER_CALLER, bound_call=OTHER_CALL), "call.voice_leg", call_res(), OPEN, False, reason="bad token")
add("P3v", "voice leg with no token", BROWSER_ANON, "call.voice_leg", call_res(), OPEN, False, "P29", "wrong audience")
add("P3r", "caller refreshes the room token", BROWSER_CALLER, "call.token_refresh", call_res(), OPEN, True)
add("P3r", "after the end: the route answers, as for an unknown call", BROWSER_CALLER, "call.token_refresh", call_res(), ENDED, True)
add("P3r", "token refresh of another call", replace(BROWSER_CALLER, bound_call=OTHER_CALL), "call.token_refresh", call_res(), OPEN, False, reason="bad token")
add("P3r", "token refresh with no token", BROWSER_ANON, "call.token_refresh", call_res(), OPEN, False, "P29", "wrong audience")
add("P3r", "token refresh with the worker's capability token", replace(BROWSER_CALLER, audience="capability"), "call.token_refresh", call_res(), OPEN, False, "P29", "wrong audience")
add("P3u", "caller voice_forget", BROWSER_CALLER, "call.voice_forget", call_res(), OPEN, True)
add("P3u", "voice_forget after the end", BROWSER_CALLER, "call.voice_forget", call_res(), ENDED, False, reason="call ended")
add("P3u", "voice_forget with no token", BROWSER_ANON, "call.voice_forget", call_res(), OPEN, False, "P29", "wrong audience")
add("P3u", "voice_forget of another call", replace(BROWSER_CALLER, bound_call=OTHER_CALL), "call.voice_forget", call_res(), OPEN, False, reason="bad token")
for _a in ("call.caller_verify_start", "call.caller_verify_code", "call.demo_phone"):  # the caller page's chat verify and demo phone: the call's own caller only
    add("P3x", f"caller {_a}", BROWSER_CALLER, _a, call_res(), OPEN, True)
    add("P3x", f"{_a} after the end", BROWSER_CALLER, _a, call_res(), ENDED, False, reason="call ended")
    add("P3x", f"{_a} with no token", BROWSER_ANON, _a, call_res(), OPEN, False, "P29", "wrong audience")
    add("P3x", f"{_a} with the worker's capability token", replace(BROWSER_CALLER, audience="capability"), _a, call_res(), OPEN, False, "P29", "wrong audience")
    add("P3x", f"{_a} of another call", replace(BROWSER_CALLER, bound_call=OTHER_CALL), _a, call_res(), OPEN, False, reason="bad token")
add("P3v", "voice leg after the end", BROWSER_CALLER, "call.voice_leg", call_res(), ENDED, False, reason="call ended")
add("P3c", "caller sends a chat message", BROWSER_CALLER, "call.chat_send", call_res(), OPEN, True)
add("P3c", "chat message to another call", replace(BROWSER_CALLER, bound_call=OTHER_CALL), "call.chat_send", call_res(), OPEN, False, reason="bad token")
for act in ("call.transcript_export", "call.feedback", "call.caller_verification"):
    add("P3t", f"caller {act}", BROWSER_CALLER, act, call_res(), OPEN, True)
    add("P3t", f"caller {act} after the end", BROWSER_CALLER, act, call_res(), ENDED, True)
    add("P3t", f"{act} of another call", replace(BROWSER_CALLER, bound_call=OTHER_CALL), act, call_res(), OPEN, False, reason="bad token")
    add("P3t", f"{act} with no token", BROWSER_ANON, act, call_res(), OPEN, False, "P29", "wrong audience")
for act in ("call.chat_leg",):
    add("P3w", f"caller {act}", BROWSER_CALLER, act, call_res(), OPEN, True)
    add("P3w", f"{act} after the end", BROWSER_CALLER, act, call_res(), ENDED, False, reason="call ended")
    add("P3w", f"{act} with no token", BROWSER_ANON, act, call_res(), OPEN, False, "P29", "wrong audience")
add("P3c", "chat message with no token", BROWSER_ANON, "call.chat_send", call_res(), OPEN, False, "P29", "wrong audience")
add("P3c", "chat message on the internal listener", replace(BROWSER_CALLER, listener="internal"), "call.chat_send", call_res(), OPEN, False, "P29", "wrong listener")
add("P3s", "caller reads the chat stream", BROWSER_CALLER, "call.chat_stream", call_res(), OPEN, True)
add("P3s", "caller replays an ended call", BROWSER_CALLER, "call.chat_stream", call_res(), ENDED, True)
add("P3s", "stream of another call", replace(BROWSER_CALLER, bound_call=OTHER_CALL), "call.chat_stream", call_res(), OPEN, False, reason="bad token")
add("P3s", "stream with no token", BROWSER_ANON, "call.chat_stream", call_res(), OPEN, False, "P29", "wrong audience")
add("P3a", "memory cannot close", MEMORY_CAP, "call.closed", call_res(), OPEN, False, "P29", "identity not allowed")

# P4 reads
for act in ("call.read_state", "call.read_record"):
    add("P4", f"agent {act}", AGENT_CAP, act, call_res(), OPEN, True)
    add("P4", f"{act} wrong call", replace(AGENT_CAP, bound_call=OTHER_CALL), act, call_res(), OPEN, False, reason="bad token")
add("P4", "record from memory", MEMORY_CAP, "call.read_record", call_res(), OPEN, False, "P29", "identity not allowed")
add("P4", "record on public", replace(AGENT_CAP, listener="public"), "call.read_record", call_res(), OPEN, False, "P29", "wrong listener")
add("P4L", "memory forwards the worker token", MEMORY_CAP, "call.read_state", call_res(), OPEN, True)
add("P4L", "knowledge forwards the worker token", KNOWLEDGE_CAP, "call.read_state", call_res(), OPEN, True)
add("P4L", "wrong call", replace(MEMORY_CAP, bound_call=OTHER_CALL), "call.read_state", call_res(), OPEN, False, reason="bad token")
add("P4s", "memory ticket at memory", MEMORY_TICKET, "call.read_subject", call_res(), OPEN, True)
add("P4s", "knowledge ticket at knowledge", KNOWLEDGE_TICKET, "call.read_subject", call_res(), OPEN, True)
add("P4s", "memory ticket sent by knowledge", replace(MEMORY_TICKET, identity="knowledge"), "call.read_subject", call_res(), OPEN, False, reason="wrong audience")
add("P4s", "agent cannot read the subject", replace(MEMORY_TICKET, identity="agent"), "call.read_subject", call_res(), OPEN, False, "P29", "identity not allowed")
add("P4s", "capability is not a ticket", MEMORY_CAP, "call.read_subject", call_res(), OPEN, False, "P29", "wrong audience")
add("P4s", "ticket of another call", replace(MEMORY_TICKET, bound_call=OTHER_CALL), "call.read_subject", call_res(), OPEN, False, reason="bad token")

# P5 handoff
H = lambda to: call_res(to=to)  # noqa: E731
add("P5", "handoff to lost_card", AGENT_CAP, "call.handoff", H("lost_card"), ctx(facts(active="front_door")), True)
add("P5", "repeat of the pending target", AGENT_CAP, "call.handoff", H("lost_card"), ctx(facts(active="front_door", pending_handoff="lost_card", state="ended")), True)
add("P5", "another target while pending", AGENT_CAP, "call.handoff", H("front_door"), ctx(facts(pending_handoff="lost_card")), False, reason="handoff pending")
add("P5", "ended", AGENT_CAP, "call.handoff", H("lost_card"), ctx(facts(state="ended", active="front_door")), False, reason="state is ended")
add("P5", "unknown target", AGENT_CAP, "call.handoff", H("nope"), ctx(facts(active="front_door")), False, reason="unknown target")
add("P5", "already active", AGENT_CAP, "call.handoff", H("lost_card"), OPEN, False, reason="already active")
add("P5", "hop limit", AGENT_CAP, "call.handoff", H("lost_card"), ctx(facts(active="front_door", hops=6)), False, reason="hop limit reached")
add("P5", "unverified caller, tier too low", AGENT_CAP, "call.handoff", H("lost_card"), ctx(facts(active="front_door", tier="unverified")), False, reason="tier too low: needs strong_verified")
add("P5", "voice-only caller, tier too low", AGENT_CAP, "call.handoff", H("lost_card"), ctx(facts(active="front_door", tier="voice_verified")), False, reason="tier too low: needs strong_verified")
add("P5", "hop 5 still allowed", AGENT_CAP, "call.handoff", H("lost_card"), ctx(facts(active="front_door", hops=5)), True)
add("P5", "caller cannot hand off", BROWSER_CALLER, "call.handoff", H("lost_card"), OPEN, False, "P29", "wrong listener")
add("P5", "wrong call", replace(AGENT_CAP, bound_call=OTHER_CALL), "call.handoff", H("lost_card"), ctx(facts(active="front_door")), False, reason="bad token")

# P5b joined, P5c caller_joined
J = lambda agent: call_res(agent=agent)  # noqa: E731
add("P5b", "join the pending agent", AGENT_CAP, "call.joined", J("lost_card"), ctx(facts(pending_handoff="lost_card")), True)
add("P5b", "join an agent nobody asked for", AGENT_CAP, "call.joined", J("front_door"), ctx(facts(pending_handoff="lost_card")), False, reason="no handoff pending for front_door")
add("P5b", "join with nothing pending", AGENT_CAP, "call.joined", J("lost_card"), OPEN, False, reason="no handoff pending for lost_card")
add("P5b", "unknown name is never echoed", AGENT_CAP, "call.joined", J("nope"), ctx(facts(pending_handoff="nope")), False, reason="no handoff pending for unknown")
add("P5b", "ticket cannot join", AGENT_MEM, "call.joined", J("lost_card"), ctx(facts(pending_handoff="lost_card")), False, "P29", "wrong audience")
add("P5c", "caller joined", AGENT_CAP, "call.caller_joined", call_res(), OPEN, True)
add("P5c", "caller joined after end", AGENT_CAP, "call.caller_joined", call_res(), ENDED, False, reason="call ended")
add("P5c", "from memory", MEMORY_CAP, "call.caller_joined", call_res(), OPEN, False, "P29", "identity not allowed")

# P6 / P7 / P7a bank
def bank_case(rule, name, action, *, subject=AGENT_CAP, allow, decided=None, reason=None, card="card-1", now=NOW, **f):
    add(rule, name, subject, f"bank.{action}", bank_res(action, card), ctx(facts(**f), now), allow, decided, reason)


P6_ACTS = ("list_cards", "request_freeze")
for rule, act, extra in (("P6", "list_cards", {}), ("P6", "request_freeze", {}), ("P7", "confirm_freeze", {"pending": PENDING_UNCONFIRMED}),
                         ("P7a", "freeze_card", {"pending": PENDING_FRESH}), ("P6", "request_order_card", {}),
                         ("P7", "confirm_order_card", {"pending": ORDER_UNCONFIRMED}), ("P7a", "order_card", {"pending": ORDER_FRESH})):
    bank_case(rule, f"{act} allowed", act, allow=True, **extra)
    bank_case(rule, f"{act} from memory", act, subject=MEMORY_CAP, allow=False, decided="P29", reason="identity not allowed", **extra)
    bank_case(rule, f"{act} with a memory ticket", act, subject=AGENT_MEM, allow=False, decided="P29", reason="wrong audience", **extra)
    bank_case(rule, f"{act} on public", act, subject=replace(AGENT_CAP, listener="public"), allow=False, decided="P29", reason="wrong listener", **extra)
    bank_case(rule, f"{act} wrong call", act, subject=replace(AGENT_CAP, bound_call=OTHER_CALL), allow=False, reason="bad token", **extra)
    bank_case(rule, f"{act} unverified", act, allow=False, reason="state is unverified", state="unverified", customer=None, **extra)
    bank_case(rule, f"{act} ended", act, allow=False, reason="state is ended", state="ended", **extra)
    bank_case(rule, f"{act} front door not allowed", act, allow=False, reason="not allowed for front_door", active="front_door", **extra)
    bank_case(rule, f"{act} tier too low", act, allow=False, reason="tier too low", tier="unverified", **extra)
    bank_case(rule, f"{act} voice tier is not enough", act, allow=False, reason="tier too low", tier="voice_verified", **extra)
    bank_case(rule, f"{act} strong tier is enough", act, allow=True, tier="strong_verified", **extra)
    bank_case(rule, f"{act} on a locked call", act, allow=False, reason="call locked", guard_locked=True, **extra)
    if act != "list_cards":
        bank_case(rule, f"{act} unknown card", act, allow=False, reason="unknown card", card="card-9", **extra)
        bank_case(rule, f"{act} card of another customer", act, allow=False, reason="card does not belong to caller", card="card-3", **extra)
    else:
        bank_case(rule, "list_cards needs no card", act, allow=True, card="card-9")
for rule, act in (("P7", "confirm_freeze"), ("P7a", "freeze_card")):
    bank_case(rule, f"{act} no pending freeze", act, allow=False, reason="no pending freeze for this card" if rule == "P7" else "not confirmed", pending=None)
    bank_case(rule, f"{act} pending for another card", act, allow=False, reason="no pending freeze for this card" if rule == "P7" else "not confirmed", pending=PENDING_OTHER_CARD)
bank_case("P7a", "freeze_card not confirmed", "freeze_card", allow=False, reason="not confirmed", pending=PENDING_UNCONFIRMED)
bank_case("P7a", "freeze_card confirmed 121 s ago", "freeze_card", allow=False, reason="not confirmed", pending=PENDING_STALE)
bank_case("P7a", "freeze_card confirmed 120.0 s ago", "freeze_card", allow=True, pending=PENDING_FRESH)
bank_case("P6", "open_dispute is not available", "open_dispute", allow=False, reason="not available", card="")
bank_case("P6", "open_dispute not available even with a card", "open_dispute", allow=False, reason="not available")
# the order shares the freeze's record: each needs a record naming its own action, for this card, confirmed in the window
bank_case("P7", "confirm_order_card no pending order", "confirm_order_card", allow=False, reason="no pending order for this card")
bank_case("P7", "confirm_order_card on a pending freeze", "confirm_order_card", allow=False, reason="no pending order for this card", pending=PENDING_UNCONFIRMED)
bank_case("P7", "confirm_freeze on a pending order", "confirm_freeze", allow=False, reason="no pending freeze for this card", pending=ORDER_UNCONFIRMED)
bank_case("P7a", "order_card on a confirmed freeze", "order_card", allow=False, reason="not confirmed", pending=PENDING_FRESH)
bank_case("P7a", "freeze_card on a confirmed order", "freeze_card", allow=False, reason="not confirmed", pending=ORDER_FRESH)
bank_case("P7a", "order_card confirmed for another card", "order_card", allow=False, reason="not confirmed", pending={**ORDER_FRESH, "card_id": "CARD-1001-B"})
bank_case("P7a", "order_card not confirmed", "order_card", allow=False, reason="not confirmed", pending=ORDER_UNCONFIRMED)
bank_case("P7a", "order_card confirmed 121 s ago", "order_card", allow=False, reason="not confirmed", pending={**ORDER_FRESH, "confirmed_at": NOW - 121.0})
bank_case("P7a", "freeze_card confirmed a moment ago", "freeze_card", allow=True, pending={"card_id": "CARD-1001-A", "confirmed_at": NOW})

# P5g the worker reports a flagged caller turn: the call locks
add("P5g", "guard_flag from the agent", AGENT_CAP, "call.guard_flag", call_res(), OPEN, True)
add("P5g", "guard_flag on an ended call", AGENT_CAP, "call.guard_flag", call_res(), ENDED, False, reason="call ended")
add("P5g", "guard_flag wrong call", replace(AGENT_CAP, bound_call=OTHER_CALL), "call.guard_flag", call_res(), OPEN, False, reason="bad token")
add("P5g", "guard_flag from memory", MEMORY_CAP, "call.guard_flag", call_res(), OPEN, False, "P29", "identity not allowed")
# P8 / P9 / P10 (and the legacy rows)
M = lambda ended=False: call_res(allow_ended=ended)  # noqa: E731
for rule, subj in (("P8", AGENT_MEM), ("P8L", AGENT_CAP)):
    add(rule, "memory.save verified", subj, "memory.save", M(), OPEN, True)
    add(rule, "memory.save unverified", subj, "memory.save", M(), ctx(facts("unverified", None)), False, reason="caller not verified")
    add(rule, "memory.save wrong call", replace(subj, bound_call=OTHER_CALL), "memory.save", M(), OPEN, False, reason="bad token")
    add(rule, "memory.save wrong audience", AGENT_KNW, "memory.save", M(), OPEN, False, "P29", "wrong audience")
    add(rule, "save at hang-up", subj, "memory.save", M(True), ENDED, True)
    add(rule, "save with no customer ever", subj, "memory.save", M(True), ctx(facts("ended", None)), False, reason="caller not verified")
    add(rule, "save by a voice-verified caller", subj, "memory.save", M(), ctx(facts(tier="voice_verified")), True)
def T(attrs):
    return call_res(**attrs)


add("P8T", "connector tool, strong caller, default tier", AGENT_CAP, "tool.connector_call", T({"need": ""}), OPEN, True)
add("P8T", "connector tool, unverified caller", AGENT_CAP, "tool.connector_call", T({"need": ""}), ctx(facts("unverified", None, tier="unverified")), False, reason="tier too low")
add("P8T", "connector tool, unknown tier fails closed", AGENT_CAP, "tool.connector_call", T({"need": "bogus"}), ctx(facts(tier="voice_verified")), False, reason="tier too low")
add("P8T", "connector tool, locked call", AGENT_CAP, "tool.connector_call", T({"need": ""}), ctx(facts(guard_locked=True)), False, reason="call locked")
add("P8T", "connector tool, ended call", AGENT_CAP, "tool.connector_call", T({"need": ""}), ENDED, False, reason="forbidden")
add("P8T", "connector tool, wrong call", replace(AGENT_CAP, bound_call=OTHER_CALL), "tool.connector_call", T({"need": ""}), OPEN, False, reason="bad token")
# P8TR the fetch's report for the breaker: bound to the call only, so a lock or a lower tier never loses a report
add("P8TR", "connector report, unverified and locked caller", AGENT_CAP, "tool.connector_result", T({}),
    ctx(facts("unverified", None, tier="unverified", guard_locked=True)), True)
add("P8TR", "connector report, wrong call", replace(AGENT_CAP, bound_call=OTHER_CALL), "tool.connector_result", T({}), OPEN, False, reason="bad token")

for rule, subj in (("P8R", AGENT_MEM), ("P8RL", AGENT_CAP)):
    add(rule, "memory.recall verified", subj, "memory.recall", M(), OPEN, True)
    add(rule, "memory.recall locked call", subj, "memory.recall", M(), ctx(facts(guard_locked=True)), False, reason="call locked")
    add(rule, "memory.recall unverified", subj, "memory.recall", M(), ctx(facts("unverified", None)), False, reason="caller not verified")
    add(rule, "memory.recall wrong call", replace(subj, bound_call=OTHER_CALL), "memory.recall", M(), OPEN, False, reason="bad token")
    add(rule, "memory.recall wrong audience", AGENT_KNW, "memory.recall", M(), OPEN, False, "P29", "wrong audience")
    add(rule, "recall after the call ended", subj, "memory.recall", M(), ENDED, False, reason="caller not verified")
    add(rule, "recall by a voice-verified caller", subj, "memory.recall", M(), ctx(facts(tier="voice_verified")), False, reason="caller not verified")
for rule, subj in (("P9", AGENT_MEM), ("P9L", AGENT_CAP)):
    add(rule, "forget verified", subj, "memory.forget", M(), OPEN, True)
    add(rule, "forget unverified", subj, "memory.forget", M(), ctx(facts("unverified", None)), False, reason="caller not verified")
    add(rule, "forget on public", replace(subj, listener="public"), "memory.forget", M(), OPEN, False, "P29", "wrong listener")
for rule, subj in (("P10", AGENT_KNW), ("P10L", AGENT_CAP)):
    add(rule, "search open call", subj, "knowledge.search", call_res(), OPEN, True)
    add(rule, "search unverified call", subj, "knowledge.search", call_res(), ctx(facts("unverified", None)), True)
    add(rule, "search ended call", subj, "knowledge.search", call_res(), ENDED, False, reason="forbidden")
    add(rule, "search from memory", replace(subj, identity="memory"), "knowledge.search", call_res(), OPEN, False, "P29", "identity not allowed")
add("P10", "search with a memory ticket", AGENT_MEM, "knowledge.search", call_res(), OPEN, False, "P29", "wrong audience")

# P4f flow reads, P5f the worker's flow and transcript writes, P5v voice login
FLOW_READS = ("call.flow_read", "call.flow_graph_read", "call.chat_read")
VOICE_LOGIN = ("call.voice_verify", "call.dob_verify", "call.reset_verification", "call.forget_voiceprint", "call.forget_me",
               "call.chat_verify_start", "call.chat_verify_code", "call.voice_enrol")
FLOW_WRITES = ("call.flow_event", "call.flow_turn", "call.flow_entered", "call.flow_spoken", "call.flow_hold", "call.transcript_write", "call.transcript_live", "call.chat_ack", "call.chat_expect", "call.memory_offer")
for rule, acts in (("P4f", FLOW_READS), ("P5f", FLOW_WRITES), ("P5v", VOICE_LOGIN)):
    for act in acts:
        add(rule, f"agent {act}", AGENT_CAP, act, call_res(), OPEN, True)
        add(rule, f"{act} wrong call", replace(AGENT_CAP, bound_call=OTHER_CALL), act, call_res(), OPEN, False, reason="bad token")
        add(rule, f"{act} from memory", MEMORY_CAP, act, call_res(), OPEN, False, "P29", "identity not allowed")
        add(rule, f"{act} with a memory ticket", AGENT_MEM, act, call_res(), OPEN, False, "P29", "wrong audience")
        add(rule, f"{act} on public", replace(AGENT_CAP, listener="public"), act, call_res(), OPEN, False, "P29", "wrong listener")
        add(rule, f"{act} with no identity", Subject(None, "internal"), act, call_res(), OPEN, False, "P29", "identity not allowed")

# P30 / P31 staff routes: identity only, no call binding
STAFF_S1 = ("staff.calls_list", "staff.call_read", "staff.events_read", "staff.flows_adopted", "staff.flows_reload", "staff.call_actions_read",
            "staff.customer_locks", "staff.refusals_read", "staff.prompt_usage_read", "staff.customer_ref", "staff.call_explain_read", "staff.health_calls_read", "staff.breakers_read")  # customer_locks: the lock page's read, the console only (not e2e, not retention)
for act in STAFF_S1 + ("staff.call_state_read", "staff.voice_status", "staff.voice_summary"):
    rule, who = ("P31", ("console", "e2e")) if act in ("staff.call_state_read", "staff.voice_status", "staff.voice_summary") else ("P30", ("console",))
    for ident in who:
        add(rule, f"{act} from {ident}", Subject(ident, "internal"), act, Resource("staff"), ctx(), True)
    add(rule, f"{act} from the agent", AGENT_CAP, act, Resource("staff"), ctx(), False, "P29", "identity not allowed")
    add(rule, f"{act} from the browser", replace(BROWSER_ANON, listener="internal"), act, Resource("staff"), ctx(), False, "P29", "identity not allowed")
    add(rule, f"{act} on public", Subject("console", "public"), act, Resource("staff"), ctx(), False, "P29", "wrong listener")
    add(rule, f"{act} with no identity", Subject(None, "internal"), act, Resource("staff"), ctx(), False, "P29", "identity not allowed")
for act in STAFF_S1 + ("staff.call_state_read", "staff.voice_status", "staff.voice_summary"):
    add("P31" if act in ("staff.call_state_read", "staff.voice_status", "staff.voice_summary") else "P30", f"{act} from owner-cli", Subject("owner-cli", "internal"), act, Resource("staff"), ctx(), False, "P29", "identity not allowed")

# P36 the observer service: it reads the event feed and writes signals, nothing else (deny by default)
OBS = Subject("observer", "internal")
for act in ("staff.events_read", "staff.signal_write", "staff.intervention_write", "staff.verdict_write"):
    add("P36", f"{act} from the observer", OBS, act, Resource("staff"), ctx(), True)
    for who, subj in (("the console", Subject("console", "internal")), ("the agent", AGENT_CAP)):
        if act != "staff.events_read":
            add("P36", f"{act} from {who}", subj, act, Resource("staff"), ctx(), False, "P29", "identity not allowed")

# P39 the console: the supervisor's coach code and the desk's staff reviews (the role is the route's check); nobody else
for act in ("staff.coach", "staff.approvals_read", "staff.approval_claim", "staff.approval_decide"):
    add("P39", f"{act} from the console", Subject("console", "internal"), act, Resource("staff"), ctx(), True)
    add("P39", f"{act} from the observer", OBS, act, Resource("staff"), ctx(), False, "P29", "identity not allowed")
    add("P39", f"{act} from the agent", AGENT_CAP, act, Resource("staff"), ctx(), False, "P29", "identity not allowed")
    add("P39", f"{act} on public", Subject("console", "public"), act, Resource("staff"), ctx(), False, "P29", "wrong listener")
    add("P36", f"{act} on public", Subject("observer", "public"), act, Resource("staff"), ctx(), False, "P29", "wrong listener")
for act in ("staff.calls_list", "staff.call_read", "staff.call_state_read", "staff.flows_reload", "staff.customer_forget", "staff.dob_unlock",
            "staff.pin_unlock", "staff.customer_locks",
            "call.read_state", "call.transcript_write", "tool.connector_call"):
    add("P36", f"{act} from the observer is denied", OBS, act, Resource("staff"), ctx(), False, "P29", "identity not allowed")
for who, subj in (("the console", Subject("console", "internal")), ("the agent", AGENT_CAP), ("no identity", Subject(None, "internal"))):
    add("P36", f"staff.signal_write from {who}", subj, "staff.signal_write", Resource("staff"), ctx(), False, "P29", "identity not allowed")

# P33 full forget by customer: the retention identity only
add("P33", "staff.customer_forget from retention", Subject("retention", "internal"), "staff.customer_forget", Resource("staff"), ctx(), True)
# P34 the two unlocks: retention, and the console (the supervisor's lock page; a deliberate new right, pinned here)
for act in ("staff.dob_unlock", "staff.pin_unlock"):
    add("P34", f"{act} from retention", Subject("retention", "internal"), act, Resource("staff"), ctx(), True)
    add("P34", f"{act} from the console", Subject("console", "internal"), act, Resource("staff"), ctx(), True)
    for who, subj in (("the agent", AGENT_CAP), ("no identity", Subject(None, "internal")), ("memory", Subject("memory", "internal")),
                      ("e2e", Subject("e2e", "internal")), ("the browser", replace(BROWSER_ANON, listener="internal"))):
        add("P34", f"{act} from {who}", subj, act, Resource("staff"), ctx(), False, "P29", "identity not allowed")
    add("P34", f"{act} on public", Subject("retention", "public"), act, Resource("staff"), ctx(), False, "P29", "wrong listener")
    add("P34", f"{act} from the console on public", Subject("console", "public"), act, Resource("staff"), ctx(), False, "P29", "wrong listener")
add("P33", "staff.customer_forget from the console", Subject("console", "internal"), "staff.customer_forget", Resource("staff"), ctx(), True)
add("P33", "staff.customer_forget from the console on public", Subject("console", "public"), "staff.customer_forget", Resource("staff"), ctx(), False, "P29", "wrong listener")
for who, subj in (("the agent", AGENT_CAP), ("the observer", OBS), ("e2e", Subject("e2e", "internal"))):
    add("P33", f"staff.customer_forget from {who}", subj, "staff.customer_forget", Resource("staff"), ctx(), False, "P29", "identity not allowed")
for act, rule in (("staff.customer_forget", "P33"), ("staff.dob_unlock", "P34"), ("staff.pin_unlock", "P34")):  # what the lenient decider gives a no-peer request
    add(rule, f"{act} with no identity", Subject(None, "internal"), act, Resource("staff"), ctx(), False, "P29", "identity not allowed")
add("P35", "staff.simulator_phone from the console", Subject("console", "internal"), "staff.simulator_phone", Resource("staff"), ctx(), True)
for who, subj in (("the agent", AGENT_CAP), ("the browser", replace(BROWSER_ANON, listener="internal")), ("no identity", Subject(None, "internal")),
                  ("retention", Subject("retention", "internal"))):
    add("P35", f"staff.simulator_phone from {who}", subj, "staff.simulator_phone", Resource("staff"), ctx(), False, "P29", "identity not allowed")
add("P35", "staff.simulator_phone on public", Subject("console", "public"), "staff.simulator_phone", Resource("staff"), ctx(), False, "P29", "wrong listener")
# P32 bank counts: the e2e identity only, not even the console
add("P32", "staff.bank_counts from e2e", Subject("e2e", "internal"), "staff.bank_counts", Resource("staff"), ctx(), True)
for who, subj in (("console", Subject("console", "internal")), ("the agent", AGENT_CAP), ("no identity", Subject(None, "internal"))):
    add("P32", f"staff.bank_counts from {who}", subj, "staff.bank_counts", Resource("staff"), ctx(), False, "P29", "identity not allowed")
add("P32", "staff.bank_counts on public", Subject("e2e", "public"), "staff.bank_counts", Resource("staff"), ctx(), False, "P29", "wrong listener")

add("P28", "nobody manages staff", Subject("staff-gateway", "internal", None, None, "u1", "admin"), "staff.manage", Resource("staff"), ctx(), False, "P28")
add("P28", "not even the agent", AGENT_CAP, "staff.manage", Resource("staff"), ctx(), False, "P28")

# P40 to P4C escalation rows (route wiring and the mTLS identity map are not in this tree)
STAFF_GW = Subject("staff-gateway", "internal", "staff", None, "u1", "agent", "t1")
as_role = lambda role, **kw: replace(STAFF_GW, role=role, **kw)  # noqa: E731
E = lambda **attrs: Resource("escalation", CALL_ID, attrs=attrs)  # noqa: E731
for rule, act, extra in (("P40", "escalation.raise", {}), ("P41", "escalation.cancel", {"waiting": True}), ("P42", "escalation.read", {}), ("P4E", "escalation.media", {})):
    add(rule, f"{act} allowed", AGENT_CAP, act, E(**extra), OPEN, True)
    add(rule, f"{act} wrong call", replace(AGENT_CAP, bound_call=OTHER_CALL), act, E(**extra), OPEN, False, reason="bad token")
    add(rule, f"{act} from memory", MEMORY_CAP, act, E(**extra), OPEN, False, "P29", "identity not allowed")
    add(rule, f"{act} with a ticket", AGENT_MEM, act, E(**extra), OPEN, False, "P29", "wrong audience")
    add(rule, f"{act} on public", replace(AGENT_CAP, listener="public"), act, E(**extra), OPEN, False, "P29", "wrong listener")
add("P40", "raise on an ended call", AGENT_CAP, "escalation.raise", E(), ENDED, False, reason="call ended")
add("P41", "cancel with nothing queued", AGENT_CAP, "escalation.cancel", E(waiting=False), OPEN, False, reason="no escalation to cancel")
ROWS = {  # rule: (action, allowed roles, a role that is refused, attrs that pass, (attrs that fail, reason) or None)
    "P43": ("presence.set", ("agent",), "supervisor", {"move_ok": True}, ({"move_ok": False}, "move not allowed")),
    "P44": ("presence.heartbeat", ("agent",), "admin", {}, None),
    "P46": ("queue.read", ("agent", "supervisor"), "admin", {}, None),
    "P47": ("escalation.accept", ("agent",), "supervisor", {"offered_to": "u1"}, ({"offered_to": "u2"}, "not offered to you")),
    "P48": ("escalation.decline", ("agent",), "supervisor", {"offered_to": "u1"}, ({"offered_to": "u2"}, "not offered to you")),
    "P49": ("call.flag", ("supervisor",), "agent", {"call_team": "t1"}, ({"call_team": "t2"}, "not your team")),
    "P4A": ("call.facts", ("agent", "supervisor"), "admin", {"owner": "u1", "call_team": "t1"}, ({"owner": "u2", "call_team": "t2"}, "not assigned")),
    "P4B": ("routing.read", ("admin",), "supervisor", {}, None),
    "P4C": ("routing.edit", ("admin",), "agent", {}, None),
}
for rule, (act, roles, bad_role, ok, bad) in ROWS.items():
    for role in roles:
        add(rule, f"{act} as {role}", as_role(role), act, E(**ok), ctx(), True)
    add(rule, f"{act} as {bad_role}", as_role(bad_role), act, E(**ok), ctx(), False, "P29", "role not allowed")
    add(rule, f"{act} from the agent worker", replace(AGENT_CAP, role=roles[0]), act, E(**ok), ctx(), False, "P29", "identity not allowed")
    add(rule, f"{act} wrong audience", replace(as_role(roles[0]), audience="capability"), act, E(**ok), ctx(), False, "P29", "wrong audience")
    add(rule, f"{act} on public", replace(as_role(roles[0]), listener="public"), act, E(**ok), ctx(), False, "P29", "wrong listener")
    if bad:
        add(rule, f"{act} condition fails", as_role(roles[0]), act, E(**bad[0]), ctx(), False, reason=bad[1])
for role in ("agent", "supervisor", "admin"):  # P45 has no role: the identity is the whole check
    add("P45", f"offline as {role}", as_role(role), "presence.offline", E(), ctx(), True)
add("P45", "offline from the agent worker", AGENT_CAP, "presence.offline", E(), ctx(), False, "P29", "identity not allowed")
add("P4A", "a supervisor of the calls team", as_role("supervisor", user="u9"), "call.facts", E(owner="u2", call_team="t1"), ctx(), True)
add("P4A", "an agent on a team call they do not hold", as_role("agent"), "call.facts", E(owner="u2", call_team="t1"), ctx(), False, reason="not assigned")
add("P-ESC-SYS", "tick move by call-state", Subject("callstate", "internal"), "escalation.move", E(), ctx(), True)
add("P-ESC-SYS", "tick move by a worker", AGENT_CAP, "escalation.move", E(), ctx(), False, "P29", "identity not allowed")
# P4D the staff escalation routes as call-state serves them: the console's identity, decided by the guard
for act in ("staff.presence_set", "staff.heartbeat", "staff.leaving", "staff.wrapup", "staff.offers_read", "staff.escalation_accept",
            "staff.escalation_decline", "staff.escalation_say", "staff.escalation_hand_back", "staff.escalation_end_call", "staff.escalation_mine", "staff.escalations_handled", "staff.monitor_read", "staff.monitor_start", "staff.monitor_renew", "staff.monitor_stop", "staff.take_over", "staff.escalation_aside",
            "staff.routing_mode_read", "staff.routing_mode_set", "staff.transfer_targets", "staff.escalation_transfer"):
    add("P4D", f"{act} from the console", Subject("console", "internal"), act, Resource("staff"), ctx(), True)
    add("P4D", f"{act} from the agent", AGENT_CAP, act, Resource("staff"), ctx(), False, "P29", "identity not allowed")
    add("P4D", f"{act} from e2e", Subject("e2e", "internal"), act, Resource("staff"), ctx(), False, "P29", "identity not allowed")

# P37 the answers page's read of the knowledge answer log: the console identity only, internal listener only
KA = "knowledge.answers_read"
add("P37", "answers read from the console", Subject("console", "internal"), KA, Resource("knowledge"), ctx(), True)
add("P37", "answers read on public", Subject("console", "public"), KA, Resource("knowledge"), ctx(), False, "P29", "wrong listener")
for who, subj in (("the agent", AGENT_CAP), ("callstate", Subject("callstate", "internal")), ("memory", MEMORY_CAP), ("studio", Subject("studio", "internal")),
                  ("knowledge", KNOWLEDGE_CAP), ("retention", Subject("retention", "internal")), ("observer", Subject("observer", "internal")),
                  ("the browser", replace(BROWSER_ANON, listener="internal")), ("no identity", Subject(None, "internal"))):
    add("P37", f"answers read from {who}", subj, KA, Resource("knowledge"), ctx(), False, "P29", "identity not allowed")

# P38 the documents page and the answer review: the console identity only, internal listener only, for the reads and for upload, approve, reject, review
for act in ("knowledge.documents_read", "knowledge.documents_write", "knowledge.answers_review"):
    add("P38", f"{act} from the console", Subject("console", "internal"), act, Resource("knowledge"), ctx(), True)
    add("P38", f"{act} on public", Subject("console", "public"), act, Resource("knowledge"), ctx(), False, "P29", "wrong listener")
    for who, subj in (("the agent", AGENT_CAP), ("callstate", Subject("callstate", "internal")), ("memory", MEMORY_CAP), ("studio", Subject("studio", "internal")),
                      ("knowledge", KNOWLEDGE_CAP), ("retention", Subject("retention", "internal")), ("observer", Subject("observer", "internal")),
                      ("the browser", replace(BROWSER_ANON, listener="internal")), ("no identity", Subject(None, "internal"))):
        add("P38", f"{act} from {who}", subj, act, Resource("knowledge"), ctx(), False, "P29", "identity not allowed")
