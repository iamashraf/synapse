"""The flow part of a call record: the pinned document, the position and the trace. Plain JSON-safe data, so the
store keeps it with the call and a restart gets it back. Every transition goes through `synapse.flow.machine`; this
module adds the trace, the audit and the lazy clock. Callers hold call-state's lock and work inside `mutate`."""
import json
from dataclasses import asdict, replace
from functools import lru_cache
from typing import Callable

from synapse.flow import loader, machine
from synapse.errlog import warn_limited
from synapse.flow.machine import Position, Refused
from synapse.flow.model import ActionStep, AgentStep, FlowDoc, Step
from synapse.flow.validate import OVER_LIMIT, validate_structure

TRACE_CAP = 200
PATH_LAST = 50
WORKER_EVENTS = frozenset({"timeout", "max_turns", "ok", "refused", "error", "unclear", "no", "failed"})
Audit = Callable[[str, str], None]  # (outcome, reason), already bound to the call


# why a worker's flow engine put a call on hold; the only values POST /flow/hold accepts
HOLD_REASONS = ("graph_mismatch", "agent_mismatch", "event_refused", "transition_limit", "hold_limit")


def worker_deliverable(event: str) -> bool:
    return event in WORKER_EVENTS or (event.startswith("choice_") and len(event) > len("choice_"))


def new(resolved, now: float, wall: float) -> dict:
    """The flow part for a call just pinned to `resolved` (a flow.lines.Resolved)."""
    doc = json.loads(loader.canonical(resolved.doc))  # a copy: a later publish, rebind or rollback never reaches it
    pos = machine.start(resolved.doc, now)
    part = {"line": resolved.line, "name": resolved.flow, "version": resolved.version, "sha256": resolved.sha256,
            "doc": doc, "pos": asdict(pos), "last": None,
            "trace": [{"step": pos.step, "event": "start", "at": int(wall)}]}
    if resolved.source == "studio":  # where it came from, kept for the life of the call: a promotion never reaches it
        part["studio"] = {"seq": resolved.seq, "version_sha": resolved.version_sha, "binding_version": resolved.binding_version}
    if resolved.agents:  # a copy: the policy and the worker read this pinned record for the whole call, whatever the line's source
        part.setdefault("studio", {})["agents"] = json.loads(json.dumps(resolved.agents))
    return part


def start_agent(part: dict | None) -> str:
    """The agent of the flow's start step: the call's first active agent. Empty for no flow or a start step that is not an agent's."""
    if part is None:
        return ""
    return getattr(step_of(part), "agent", "") or ""


@lru_cache(maxsize=64)
def _parse(text: str) -> FlowDoc:
    return loader.load_text(text, fmt="json")


def doc_of(part: dict) -> FlowDoc:
    return _parse(json.dumps(part["doc"], sort_keys=True, separators=(",", ":")))


def position(part: dict) -> Position:
    return Position(**part["pos"])


def step_of(part: dict) -> Step:
    return doc_of(part).steps[part["pos"]["step"]]


def verified(part: dict | None) -> bool:
    """A stored flow part that still is what it was pinned as: it parses, hashes to its recorded sha256, validates as a
    graph and has a position inside it. Anything else is dropped, and the call then refuses every action."""
    try:
        doc = doc_of(part)
        return (loader.sha256(doc) == part["sha256"] and not validate_structure(doc)
                and position(part).step in doc.steps)
    except Exception as e:  # damaged or hand-edited: not usable
        warn_limited("stored flow part check", e)
        return False


def rearm(part: dict, now: float) -> None:
    """After a restart the monotonic clock is new: the step's window starts again."""
    part["pos"] = asdict(machine.rearm(doc_of(part), position(part), now))


def _record(part: dict, pos: Position, event: str, from_step: str, from_seq: int, wall: float) -> None:
    part["pos"] = asdict(pos)
    part["last"] = {"from_step": from_step, "seq": from_seq, "event": event}
    part["trace"] = [*part["trace"], {"step": pos.step, "event": event, "at": int(wall)}][-TRACE_CAP:]


def enter(part: dict, event: str, now: float, wall: float, audit: Audit) -> Position:
    """Apply `event` through the machine, trace and audit it. Raises Refused (audited, with the machine's reason).
    A call pinned to the graph engine moves through its compiled graph instead (graphexec.enter): the machine still
    refuses first, then the graph's router picks the step."""
    if part.get("exec") == "graph":
        from synapse.callstate import graphexec
        graphexec.enter(part, event, now, wall, audit)
        return position(part)
    before = position(part)
    try:
        pos = machine.apply(doc_of(part), before, event, now)
    except Refused as e:
        audit("refused", e.reason)
        raise
    _record(part, pos, event, before.step, before.transitions, wall)
    audit("enter", pos.step)
    return pos


def resume(part: dict, now: float, wall: float, audit: Audit) -> None:
    """The escalation is over: a position left on the terminal escalate step goes back to the step it left, so the agent's
    tools and edges work again. The flow schema is unchanged; the saved position is call-state's own note (`resume`)."""
    saved = part.pop("resume", None)
    if saved is not None and step_of(part).type == "escalate":
        before = position(part)
        # the count goes forward, never back: a stale event for the saved (step, seq) is refused and the loop bound never resets
        pos = replace(machine.rearm(doc_of(part), Position(**saved), now), transitions=before.transitions + 1)
        _record(part, pos, "resume", before.step, before.transitions, wall)
        audit("enter", pos.step)


def offers_person(part: dict) -> bool:
    """The step's over_limit edge can reach an escalate step: the caller is offered a person and the edge waits for their
    yes. An edge that reaches no person (another agent's step) is taken at once."""
    doc = doc_of(part)
    step = doc.steps[part["pos"]["step"]]
    targets = [step.on.get(OVER_LIMIT), *(r.to for r in step.when.get(OVER_LIMIT, ()))]
    return any(t in doc.steps and doc.steps[t].type == "escalate" for t in targets)


def offer_person(part: dict, over_limit: bool = True, spoken: bool = False) -> None:
    """The caller is offered a person on this step: a tool result crossed its limit (a new result starts a new offer), or
    the worker said the offer after a tool fault (`over_limit` False: a yes takes no over_limit edge)."""
    part["offer"] = {"seq": part["pos"]["transitions"], "spoken": spoken, "answered": False, "lapses": 0, "over_limit": over_limit}


def offer(part: dict | None) -> dict | None:
    """The offer of a person made on the current position; one left by an earlier position is gone."""
    o = (part or {}).get("offer")
    return o if o is not None and o["seq"] == part["pos"]["transitions"] else None


def offer_open(part: dict | None) -> bool:
    """Offered, and the caller has not spoken since the offer was said: the step's timeout waits for them."""
    o = offer(part)
    return o is not None and not o["answered"]


def due_event(part: dict, now: float) -> str | None:
    """The event the clock owes the position: `timeout` where the step has one, `error` for an action step that has
    not run in its time (it has no timeout edge). An open offer of a person holds the timeout: the worker's own timeout
    asks again, then hands the caller to a person (flow/event), so the clock never ends the call under it."""
    doc, pos = doc_of(part), position(part)
    if (event := machine.due(doc, pos, now)):
        return None if event == "timeout" and offer_open(part) else event
    step = doc.steps[pos.step]
    return "error" if isinstance(step, ActionStep) and "error" in step.on and now >= pos.deadline_at else None


def expire(part: dict | None, now: float, wall: float, audit: Audit) -> None:
    """Lazy expiry: apply what the clock owes. A chain of expired steps is followed (bounded by the machine)."""
    while part is not None and (event := due_event(part, now)):
        try:
            enter(part, event, now, wall, audit)
        except Refused:
            return


def agent_cap(part: dict, doc: FlowDoc, step: str) -> int | None:
    """max_turns of the agent pinned for this step; None for a step with no pinned agent."""
    rec = ((part.get("studio") or {}).get("agents") or {}).get(getattr(doc.steps.get(step), "agent", None))
    return rec["definition"]["limits"]["max_turns"] if rec else None


def turn(part: dict, now: float, wall: float, audit: Audit) -> Position:
    """Count a caller turn; a turn past the step's limit moves on `max_turns`."""
    doc = doc_of(part)
    pos = position(part)
    if (o := offer(part)) is not None and o["spoken"]:
        o["answered"] = True  # a yes is the model's request_human; anything else leaves the call with the agent
    moved, over = machine.turn(doc, pos, now, agent_cap(part, doc, pos.step))
    part["pos"] = asdict(moved)
    return enter(part, over, now, wall, audit) if over else moved


def entered(part: dict) -> Position:
    pos = replace(position(part), effects_done=True)
    part["pos"] = asdict(pos)
    return pos


def started(part: dict) -> None:
    """The step's line (a confirm step's read-back) started playing: kept for this visit of the step only (its seq)."""
    part["started"] = position(part).transitions


def spoken_step_ok(part: dict, step: str) -> bool:
    """A spoken report may name the current step, or the step the last move left: a line the worker spoke there can
    finish playing after call-state moved the position (a person taking the call). Any other step is refused."""
    return step == part["pos"]["step"] or step == (part["last"] or {}).get("from_step")


def spoken(part: dict, step: str, interrupted: bool, chars: int, wall: float, offered: bool = False) -> None:
    """What the caller heard of a reply, kept under the step that spoke it: a count only, never text. `offered`: the
    caller heard the offer of a person; from then a caller turn answers it. A reply without it never marks an offer heard.
    An offer heard with none open (a tool fault's) opens one, so silence asks again and then queues a person."""
    entry = {"step": step, "event": "spoken", "interrupted": interrupted, "chars": chars, "at": int(wall)}
    part["trace"] = [*part["trace"], entry][-TRACE_CAP:]
    if not offered or step != part["pos"]["step"]:
        return
    if (o := offer(part)) is None or o["answered"]:
        offer_person(part, over_limit=False, spoken=True)
    else:
        o["spoken"] = True  # an open offer keeps its lapses: the offer said again never restarts the count


def body_of(step: Step) -> dict:
    """The current step's fields as plain data. The document's other steps and every token stay out."""
    body = step.model_dump(mode="json")
    if isinstance(step, AgentStep):
        body["handoffs"] = sorted(e.removeprefix("handoff_") for e in step.on if e.startswith("handoff_"))
    return body


def view(part: dict | None, now: float) -> dict | None:
    """What a worker or the console reads: where the call is and the current step's body. No other step, no token."""
    if part is None:
        return None
    doc, pos = doc_of(part), position(part)
    step = doc.steps[pos.step]
    has_deadline = hasattr(step, "timeout_s")
    out = {"line": part["line"], "flow": part["name"], "version": part["version"], "sha256": part["sha256"],
           "step": pos.step, "type": step.type, "body": body_of(step), "deadline_in": machine.deadline_in(pos, now) if has_deadline else None,
           "turns": pos.turns, "seq": pos.transitions, "effects_done": pos.effects_done,
           "path": [dict(t) for t in part["trace"][-PATH_LAST:]], "exec": part.get("exec", "machine")}
    if agents := (part.get("studio") or {}).get("agents"):  # the pinned studio agents: the worker builds them only from this
        out["studio_agents"] = agents
    return out


def step_info(part: dict | None) -> dict | None:
    """The current step as plain data for policy.flow_refusal; None when the call has no usable flow."""
    if part is None:
        return None
    step = step_of(part)
    info: dict = {"type": step.type}
    if isinstance(step, AgentStep):
        info["tools"] = list(step.tools)
        info["handoffs"] = sorted(e.removeprefix("handoff_") for e in step.on if e.startswith("handoff_"))
    elif step.type in ("confirm", "action", "review"):  # a review step grants nothing: flow_refusal refuses every action there
        info["action"] = step.action
    return info


def continuing(info: dict, cat) -> frozenset[str]:
    """What a confirm or action step waits for: the tool's own actions after the request (the yes and the run), or
    the action step's own action."""
    if info["type"] == "action":
        return frozenset({info["action"]})
    tool = cat.tool(info["action"])
    return frozenset() if tool is None else tool.call_actions - {tool.name}


def unconfirm(part: dict, now: float) -> None:
    """The caller's yes is gone (a restart): a position past the confirmation goes back to the confirm step that led
    to it, so the caller is asked again and the flow's own `yes` edge is taken once they say it."""
    doc, pos = doc_of(part), position(part)
    if not isinstance(doc.steps[pos.step], ActionStep):
        return
    back = next((sid for sid, s in doc.steps.items() if s.type == "confirm" and s.on.get("yes") == pos.step), None)
    if back is not None:
        part["pos"] = asdict(machine.rearm(doc, replace(pos, step=back, effects_done=False), now))
