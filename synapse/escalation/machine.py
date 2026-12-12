"""Pure escalation state machine: (state, event, row, ctx) -> Move. No clock, no I/O; the engine applies effects."""
from dataclasses import dataclass

from .model import FINAL_STATES, OPEN_STATES, Escalation, Snapshot

@dataclass(frozen=True)
class Trigger:
    trigger: str
    reason: str
    priority: str

@dataclass(frozen=True)
class Offer:
    user: str

@dataclass(frozen=True)
class Decline:
    user: str
    left: bool = False  # the desk page closed: back to the queue without barring the agent, who may be back after a reload

@dataclass(frozen=True)
class RingExpired:
    user: str

@dataclass(frozen=True)
class Accept:
    user: str

@dataclass(frozen=True)
class TakeOver:
    user: str

@dataclass(frozen=True)
class Transfer:
    user: str
    qid: str

@dataclass(frozen=True)
class TrackSeen: pass
@dataclass(frozen=True)
class ConnectTimeout: pass
@dataclass(frozen=True)
class MaxWait: pass
@dataclass(frozen=True)
class Cancel: pass
@dataclass(frozen=True)
class HandBack: pass
@dataclass(frozen=True)
class MediaLost: pass
@dataclass(frozen=True)
class CallEnded: pass
@dataclass(frozen=True)
class ReassureDue: pass

Event = (Trigger | Offer | Decline | RingExpired | Accept | TrackSeen | ConnectTimeout | MaxWait | Cancel
         | HandBack | MediaLost | TakeOver | CallEnded | ReassureDue | Transfer)

@dataclass(frozen=True)
class Say:
    key: str

@dataclass(frozen=True)
class SetMode:
    mode: str

@dataclass(frozen=True)
class SetPresence:
    user: str
    state: str
    reason: str | None = None
    forced_note: bool = False

@dataclass(frozen=True)
class MintToken:
    user: str

@dataclass(frozen=True)
class RevokeToken:
    user: str

@dataclass(frozen=True)
class OnLive:
    user: str

@dataclass(frozen=True)
class Outcome:
    text: str

@dataclass(frozen=True)
class RaisePriority: pass

@dataclass(frozen=True)
class Deadline:
    name: str
    at: float

@dataclass(frozen=True)
class AddDeclined:
    user: str

@dataclass(frozen=True)
class SetOwner:
    user: str

Effect = (Say | SetMode | SetPresence | MintToken | RevokeToken | OnLive | Outcome | RaisePriority | Deadline
          | AddDeclined | SetOwner)
EFFECTS_NAMES = frozenset({"Say", "SetMode", "SetPresence", "MintToken", "RevokeToken", "OnLive", "Outcome",
                           "RaisePriority", "Deadline", "AddDeclined", "SetOwner"})


@dataclass(frozen=True)
class Move:
    new_state: str
    effects: tuple
    row: str


@dataclass(frozen=True)
class Refusal:
    code: str


@dataclass(frozen=True)
class StepCtx:
    now: float
    signed_in: bool
    open_now: bool
    snap: Snapshot
    hold_s: float = 0.0  # >0: nobody signed in holds the caller this long (R22) instead of R1 at once


CONNECT_S = 15
OPEN, FINAL = OPEN_STATES, FINAL_STATES

# (state, event class name) -> row id
TABLE: dict[tuple[str | None, str], str] = {
    (None, "Trigger"): "R3",
    ("returned", "Trigger"): "R16",
    ("queued", "Offer"): "R4",
    ("offered", "Decline"): "R5",
    ("offered", "RingExpired"): "R6",
    ("offered", "Accept"): "R7",
    ("connecting", "TrackSeen"): "R8",
    ("connecting", "ConnectTimeout"): "R9",
    ("queued", "MaxWait"): "R10",
    ("queued", "Cancel"): "R11",
    ("live", "HandBack"): "R12",
    ("live", "MediaLost"): "R13",
    ("live", "TakeOver"): "R14",
    **{(s, "CallEnded"): "R15" for s in OPEN | FINAL},
    ("queued", "ReassureDue"): "R17",
    **{(s, "Trigger"): "R18" for s in OPEN},
    ("live", "Transfer"): "R19",
    (None, "Transfer"): "R20",
    (None, "TakeOver"): "R21",
}
for _r in ("R1", "R2", "R22"):
    TABLE[(None, f"Trigger:{_r}")] = _r
TABLE[("queued", "MaxWait:R23")] = "R23"


def open_escalation(ev: Trigger, ctx: StepCtx) -> Move:
    if not ctx.signed_in and ctx.open_now and ctx.hold_s > 0:
        return Move("queued", (Say("holding"), SetMode("waiting"),
                               Deadline("max_wait", ctx.now + min(ctx.hold_s, ctx.snap.max_wait_s))), "R22")
    if not ctx.open_now:  # closed is the truer reason than nobody-signed-in
        return Move("unstaffed", (Say("outside_hours"), SetMode("active")), "R2")
    if not ctx.signed_in:
        return Move("unstaffed", (Say("nobody"), SetMode("active")), "R1")
    return Move("queued", (Say("queued"), SetMode("waiting"), Deadline("max_wait", ctx.now + ctx.snap.max_wait_s)), "R3")


def open_transfer(ctx: StepCtx) -> Move:
    return Move("queued", (Say("transferred"), SetMode("waiting"), Deadline("max_wait", ctx.now + ctx.snap.max_wait_s)), "R20")


def _agent(user, state, reason=None, **kw):
    return (SetPresence(user, state, reason, **kw),) if user else ()


def _call_ended(state, e: Escalation, ctx):
    if state in FINAL:
        return Move(state, (), "R15")
    who = {"offered": _agent(e.offered_to, "ready"), "connecting": _agent(e.owner, "wrap_up"),
           "live": _agent(e.owner, "wrap_up")}.get(state, ())
    return Move("closed", (SetMode("active"),) + who + (Outcome("call_ended"),), "R15")


def _trigger_open(state, ev: Trigger, e, ctx):
    return Move(state, (RaisePriority(),) if ev.priority == "high" and e.priority != "high" else (), "R18")


_HANDLERS = {
    ("queued", "Offer"): lambda s, ev, e, c: Move("offered", (SetPresence(ev.user, "reserved"), Deadline("ring", c.now + c.snap.ring_s)), "R4"),
    ("offered", "Decline"): lambda s, ev, e, c: Move("queued", (SetPresence(ev.user, "ready"),) + (() if ev.left else (AddDeclined(ev.user),)), "R5"),
    ("offered", "RingExpired"): lambda s, ev, e, c: Move("queued", (SetPresence(ev.user, "not_ready", "missed_offer"), AddDeclined(ev.user)), "R6"),
    ("offered", "Accept"): lambda s, ev, e, c: Move("connecting", (MintToken(ev.user), Say("accepted"), Deadline("connect", c.now + CONNECT_S)), "R7"),
    ("connecting", "TrackSeen"): lambda s, ev, e, c: Move("live", (SetMode("passive"),) + _agent(e.owner, "on_call") + ((OnLive(e.owner),) if e.owner else ()), "R8"),
    ("connecting", "ConnectTimeout"): lambda s, ev, e, c: Move("queued", ((RevokeToken(e.owner),) if e.owner else ()) + _agent(e.owner, "not_ready", "connection_lost") + (Say("reassure"),), "R9"),
    ("queued", "MaxWait"): lambda s, ev, e, c: (Move("unstaffed", (Say("nobody"), SetMode("active")), "R23") if e.snapshot.hold
                                                else Move("returned", (Say("timeout"), SetMode("active"), Outcome("timeout")), "R10")),
    ("queued", "Cancel"): lambda s, ev, e, c: Move("returned", (SetMode("active"), Outcome("cancelled")), "R11"),
    ("live", "HandBack"): lambda s, ev, e, c: Move("returned", (Say("back_to_ai"), SetMode("active")) + _agent(e.owner, "wrap_up") + (Outcome("handed_back"),), "R12"),
    ("live", "MediaLost"): lambda s, ev, e, c: Move("returned", (Say("back_to_ai"), SetMode("active")) + _agent(e.owner, "wrap_up", forced_note=True) + (Outcome("media_lost"),), "R13"),
    ("live", "TakeOver"): lambda s, ev, e, c: Move("live", (SetOwner(ev.user),) + _agent(e.owner, "wrap_up") + (SetPresence(ev.user, "on_call"),), "R14"),
    ("queued", "ReassureDue"): lambda s, ev, e, c: Move("queued", (Say("reassure"),), "R17"),
    ("live", "Transfer"): lambda s, ev, e, c: Move("closed", (SetMode("active"),) + _agent(e.owner, "wrap_up") + ((RevokeToken(e.owner),) if e.owner else ()) + (Outcome("transferred"),), "R19"),
    (None, "Transfer"): lambda s, ev, e, c: open_transfer(c),
    (None, "TakeOver"): lambda s, ev, e, c: Move("live", (SetOwner(ev.user), SetPresence(ev.user, "on_call"), Say("taken_over"), SetMode("passive")), "R21"),
}


def step(state: str | None, ev, esc: Escalation | None, ctx: StepCtx) -> Move | Refusal:
    name = type(ev).__name__
    if name == "CallEnded" and (state, name) in TABLE:
        return _call_ended(state, esc, ctx)
    if name == "Trigger":
        if state is None or state == "returned":
            return open_escalation(ev, ctx)
        if state in OPEN:
            return _trigger_open(state, ev, esc, ctx)
    h = _HANDLERS.get((state, name))
    return h(state, ev, esc, ctx) if h else Refusal("no_row")
