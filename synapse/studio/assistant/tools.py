"""The assistant's fixed tool list. A call is a policy decision for the session's admin: the assistant's rights are the
tool being on this list AND the admin's own permission for the tool's action. Only `draft.propose` and `gate.request`
write anything, and both only stage (the proposals table, a staged request); `say` stores the assistant's text.
Arguments are strict models, so an unknown key such as `confirm` or `approved` is refused and counted."""
import hashlib
import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import Any, Literal, Protocol

from pydantic import Field, ValidationError

from synapse.audit.chain import AuditUnavailable
from synapse.errlog import warn_limited
from synapse.audit.row import AuditEvent, SubjectRef
from synapse.flow import validate as flow_validate
from synapse.flow.model import FLOW_ID, STEP_ID
from synapse.guard import floor
from synapse.guard.profile import OFFERED_ESCALATIONS
from synapse.policy.model import Context, Resource, Subject
from synapse.studio import catalogue, policy_rows
from synapse.studio.assistant.quoting import TRUNCATED, render_tool_result, system_preamble, unquote_definition
from synapse.studio.assistant.store import AssistantStore, Session
from synapse.studio.blocks import flow as flow_block
from synapse.studio.blocks.common import NAME, VERSION, Strict
from synapse.studio.ops import Studio
from synapse.studio.store import KINDS, StoreError

MAX_MISUSE = 3
_RULE = "P61A"
_NAME = {"pattern": f"^{NAME.pattern}$", "max_length": 32,
         "description": "Lowercase letters and underscores only, no digits, at most 32 characters. If the admin's name does not fit, use the closest valid one and say so."}
_BodyKind = Literal["tool", "guardrail", "policy", "template", "agent", "flow", "binding", "sensitivity"]
assert _BodyKind.__args__ == KINDS


class _Empty(Strict):
    pass


class _BlocksRead(Strict):
    kind: _BodyKind
    name: str | None = Field(default=None, **_NAME)


class _Named(Strict):
    name: str = Field(**_NAME)


class _Propose(Strict):
    kind: _BodyKind
    name: str = Field(**_NAME)
    base_rev: int | None = Field(default=None, ge=0)
    body: dict


class _Draft(Strict):
    kind: _BodyKind
    name: str = Field(**_NAME)


class _Version(Strict):
    kind: _BodyKind
    name: str = Field(**_NAME)
    version: str = Field(pattern=f"^{VERSION.pattern}$", max_length=4)


class _Say(Strict):
    text: str = Field(max_length=1200)
    question: bool = False  # the message asks the admin something; at most one is open before a proposal


_MODELS: dict[str, type[Strict]] = {
    "catalogue.read": _Empty, "blocks.read": _BlocksRead, "flows.read": _Named,
    "draft.propose": _Propose, "gate.request": _Draft,
    "results.read": _Version, "say": _Say,
}
TOOL_NAMES: tuple[str, ...] = tuple(_MODELS)
SCHEMAS: Mapping[str, dict] = {n: m.model_json_schema() for n, m in _MODELS.items()}
ACTION_OF: Mapping[str, str | None] = {
    "catalogue.read": "studio.read", "blocks.read": "studio.read", "flows.read": "studio.read",
    "draft.propose": "studio.draft", "gate.request": "studio.submit", "results.read": "studio.read", "say": None,
}


_DOC = {
    "catalogue.read": ("Read the guardrail floor, the names of every block, and the flow agents, agent tools and lines you may "
                       "build with. It is read for you at the start of each turn. The tool kinds, step types and example "
                       "bodies are in the Building reference."),
    "blocks.read": "Read the active blocks of one kind and your own drafts.",
    "flows.read": "Read a flow's body, in the shape draft.propose takes, with its check issues.",
    "draft.propose": "Stage one complete body for the admin to accept. It writes nothing.",
    "gate.request": ("Ask the admin to submit a saved draft for the gate. Only the admin can confirm it. A proposal is not a "
                     "saved draft until the admin accepts it: before that the request is refused with not_saved."),
    "results.read": "Read the scores and issue codes of a gate run.",
    "say": ("Say one short message to the admin. This ends your turn. Set question to true when it asks the admin something; "
            "a second question before any proposal is refused with propose_first."),
}


def wire_name(name: str) -> str:
    return name.replace(".", "_")


def from_wire(name: str) -> str:
    return next((n for n in TOOL_NAMES if wire_name(n) == name), name)


# Strict tool use (the API makes the input match): say only, as its flag must be a boolean. Asked to put a question in a say, the
# model also sent the question text as the flag, which _Say refuses as misuse, and the third misuse ends the chat.
STRICT = frozenset({"say"})


def _strict(schema: dict) -> dict:
    """The schema strict tool use accepts: every property required, no length, default or title (the model class still checks
    them when the call runs)."""
    props = {k: {kk: vv for kk, vv in v.items() if kk not in ("maxLength", "minLength", "default", "title")}
             for k, v in schema["properties"].items()}
    return {"type": "object", "properties": props, "required": list(props), "additionalProperties": False}


def wire_schemas() -> list[dict]:
    """The offered tool list in the API's form, for the model call and for the eval harness."""
    return [{"name": wire_name(n), "description": _DOC[n], "input_schema": SCHEMAS[n]} if n not in STRICT
            else {"name": wire_name(n), "description": _DOC[n], "input_schema": _strict(SCHEMAS[n]), "strict": True} for n in TOOL_NAMES]


class Stager(Protocol):
    """staging.py supplies this. Both calls only stage; neither writes a draft or runs a gate."""

    def propose(self, ctx: "ToolContext", kind: str, name: str, base_rev: int | None, body: dict) -> Any:
        """Returns an object with as_dict(), or a dict."""

    def stage_gate_request(self, ctx: "ToolContext", kind: str, name: str) -> dict: ...


class _Writer(Protocol):
    def write(self, event: AuditEvent): ...


@dataclass(frozen=True)
class ToolContext:
    session: Session
    subject: Subject
    studio: Studio
    assistant: AssistantStore
    chain: _Writer
    stager: Stager | None = None

    @property
    def store(self):
        return self.studio.store


@dataclass(frozen=True)
class ToolResult:
    ok: bool
    data: dict | None = None
    code: str | None = None  # a fixed code, never exception text


def current_role(roles: Callable[[str], str | None], user: str) -> str | None:
    """The user's role now, or None for no role, an empty role or a directory that fails: all of those mean no rights."""
    try:
        return roles(user) or None
    except Exception as e:  # a failing directory denies; it never grants
        warn_limited("assistant role directory", e)
        return None


def effective_allowed(subject: Subject, name: str, attrs: Mapping[str, Any] | None = None, *, now: float = 0.0) -> bool:
    """On the list, and the admin's own permissions allow the mapped action."""
    if name not in TOOL_NAMES or not subject.role:
        return False  # no role (no longer staff) means no tool at all, `say` included
    action = ACTION_OF[name]
    if action is None:
        return True
    ctx = Context(now=now, wall=datetime.fromtimestamp(now, UTC))
    admin = replace(subject, identity="staff-gateway")  # judged as the admin, whatever identity carries the call
    return policy_rows.decide(admin, action, Resource("studio_tool", attrs=attrs or {}), ctx).allow


def _sha(args: object) -> str:
    return hashlib.sha256(json.dumps(args, sort_keys=True, default=str, separators=(",", ":")).encode()).hexdigest()


def _audit(ctx: ToolContext, action: str, args: object, decision: str, reason: str) -> None:
    s = ctx.subject
    ctx.chain.write(AuditEvent(
        kind="decision", action=action, decision=decision, rule_id=_RULE, reason=reason, ref=f"block:assistant/{ctx.session.id[:8]}",
        sha=_sha(args), subject=SubjectRef(identity="studio-assistant", listener="internal", audience="control",
                                           user=s.user, role=s.role)))


_WRITES = frozenset({"draft.propose", "gate.request", "say"})  # these stage or store something: the attempt row comes first


def _attempt(ctx: ToolContext, name: str, args: Mapping) -> None:
    """One attempt row before a tool that writes runs. No attempt row, no change: a failed write refuses the call."""
    s = ctx.subject
    ctx.chain.write(AuditEvent(
        kind="attempt", action="studio.assistant_tool", decision="allow", rule_id=_RULE, reason="allowed",
        ref=f"block:assistant/{ctx.session.id[:8]}", sha=_sha({"tool": name, "args": args}),
        subject=SubjectRef(identity="studio-assistant", listener="internal", audience="control", user=s.user, role=s.role)))


def audit_refused(ctx: "ToolContext", name: str, args: Mapping) -> None:
    """One deny row for a call refused before the tool ran (no role): the admin, the session ref, the argument hash."""
    _audit(ctx, "studio.assistant_tool", {"tool": name, "args": args}, "deny", "refused")


class _Denied(Exception):
    pass


def _owner(ctx: ToolContext, kind: str, name: str) -> str:
    """Who counts as the author for the draft_owner_or_admin condition."""
    d = ctx.store.get_draft(kind, name)
    if d is None or ctx.subject.user in d.editors:
        return ctx.subject.user
    return d.updated_by


def _need(ctx: ToolContext, name: str, attrs: Mapping[str, Any] | None = None) -> None:
    if not effective_allowed(ctx.subject, name, attrs, now=ctx.studio.clock()):
        raise _Denied


def _static_reference() -> str:
    """The half of the catalogue that code fixes, as text for the second system block. Code constants only: nothing read from the
    store goes in, so it is byte-identical on every request and the provider's cache can hold it."""
    impls = [{"id": i.id, "kind": i.kind, "title": i.title, "call_actions": sorted(i.call_actions),
              "policy_rows": list(i.policy_rows), "min_tier": i.min_tier, "max_calls": i.max_calls,
              "companions": sorted(i.companions), "confirm": i.confirm, "state_changing": i.state_changing,
              "params": sorted(i.params)} for i in catalogue.IMPLS]  # never factory or frozen block names
    obj = {"impls": impls, "planned": sorted(catalogue.PLANNED), "sha": catalogue.CATALOGUE_SHA, "guardrail_example": GUARDRAIL_EXAMPLE,
           "flow": {"example": FLOW_EXAMPLE, "example_v2": FLOW_EXAMPLE_V2, "step_types": STEP_TYPES, "note": FLOW_NOTE}}
    return (f"\n\n## Building reference\nFixed by code, catalogue {catalogue.CATALOGUE_SHA}. The tools you may build with, the step types "
            "and example bodies.\n" + json.dumps(obj, separators=(",", ":")))


def _catalogue(ctx: ToolContext, a: _Empty) -> dict:
    return {"sha": catalogue.CATALOGUE_SHA,
            "floor": {"screen": floor.FLOOR.screen, "verdict_gate": floor.FLOOR.verdict_gate,
                      "max_reply_sentences": floor.FLOOR_MAX_SENTENCES, "mask_library": sorted(floor.MASK_LIBRARY),
                      "always_on_masks": sorted(floor.FLOOR_MASKS), "topics": sorted(floor.TOPICS),
                      "refusals": sorted(floor.REFUSALS), "escalations": sorted(OFFERED_ESCALATIONS)},
            "flow": _flow_context(ctx), "blocks": _index(ctx)}


# A guardrail body the model can copy: its fields are not the floor's keys above (extra_masks, not mask_library), and every list takes ids from them.
GUARDRAIL_EXAMPLE = {"name": "example_guard", "title": "Example guard", "screen": "strict", "verdict_gate": "state_changing",
                     "extra_masks": ["email"], "blocked_topics": ["investment_advice"], "refusal": "cannot_advise",
                     "max_reply_sentences": 3, "escalate_on": ["tool_refused_twice"],
                     "knowledge": {"citations": "required", "max_passages": 3}}

# A minimal flow the model can copy: one agent step that can hand the caller to a person (handoff_human -> escalate), then the
# end. The agent is a placeholder: any name in flow.agents goes in an agent step as is, with no agent block.
FLOW_EXAMPLE = {"schema": 1, "flow": "example_line", "description": "", "start": "help", "steps": {
    "help": {"type": "agent", "agent": "general_help", "tools": [], "entry_line": "GREETING", "max_turns": 200, "timeout_s": 1800,
             "on": {"timeout": "bye", "max_turns": "bye", "handoff_human": "person"}},
    "person": {"type": "escalate", "queue": "general"},
    "bye": {"type": "end"}}}
FLOW_NOTE = (f"Ids are lowercase: a flow id matches {FLOW_ID.pattern}, a step id {STEP_ID.pattern}. "
             "Any name in catalogue_read's flow.agents can go in an agent step as is; it needs no agent block. An agent step's handoff_human edge to "
             "an escalate step hands the caller to a person. Its optional over_limit edge is for a tool result above a field's route_above: to an "
             "escalate step, the agent offers the caller a person and the edge is taken only if they say yes; a no keeps the call with the agent. A handoff to another agent is the event handoff_ plus that agent's id from catalogue_read's flow.agents "
             "(never a step name), and it leads to an agent step that runs that agent. An agent step's max_turns counts the caller's turns on that step; when the count is "
             "reached the flow follows the step's max_turns edge, so \"hand over after N turns\" is max_turns N with that edge pointing at an escalate step. "
             "example_v2 is schema 2: state declares typed keys (bool, int, str, enum; reducer last, add or latch); a step's set "
             "writes keys when it leaves on that event; its when routes are tried in order before on, taken when key equals eq "
             "(or a bool key is true); a call step hands the call to another flow, carrying keys. Keep schema, state, set, when "
             "and call steps when you change such a flow.")
# The schema-2 example: the second time the turns run out, the caller goes to a person instead of starting again.
FLOW_EXAMPLE_V2 = {"schema": 2, "flow": "example_state_line", "description": "", "start": "help",
                   "state": {"tries": {"type": "int", "default": 0, "reducer": "add"}},
                   "steps": {
                       "help": {"type": "agent", "agent": "general_help", "tools": [], "max_turns": 200, "timeout_s": 1800,
                                "on": {"timeout": "bye", "max_turns": "help", "handoff_human": "person"},
                                "set": {"max_turns": {"tries": 1}},
                                "when": {"max_turns": [{"key": "tries", "eq": 2, "to": "person"}]}},
                       "person": {"type": "escalate", "queue": "general"},
                       "bye": {"type": "end"}}}


def _step_types() -> dict:
    """Every flow step type with its fields and the events its `on` must (events) or may (event_prefixes) map, read from the
    flow model and validator. An agent step's handoff_human edge to an escalate step hands the caller to a person."""
    from typing import get_args
    from synapse.flow.model import Step
    out = {}
    for cls in get_args(get_args(Step)[0]):
        t = get_args(cls.model_fields["type"].annotation)[0]
        fields = {n: f for n, f in cls.model_fields.items() if n != "type"}
        out[t] = {"required": [n for n, f in fields.items() if f.is_required()], "optional": [n for n, f in fields.items() if not f.is_required()],
                  "events": sorted(flow_validate.EVENTS_BY_TYPE[t]), "event_prefixes": sorted(flow_validate.PREFIXES_BY_TYPE.get(t, ()))}
    return out


STEP_TYPES = _step_types()


STATIC_REFERENCE = _static_reference()


def builder_system(prompt: str) -> list[dict]:
    """The builder's system: the prompt with the guard's preamble, then the fixed reference. The proxy marks the last block."""
    return [{"type": "text", "text": system_preamble(prompt)}, {"type": "text", "text": STATIC_REFERENCE}]


def _index(ctx: ToolContext) -> dict:
    """Every kind's block names (active version, or the session admin's own draft rev); no bodies, so it stays small."""
    out: dict[str, list] = {k: [] for k in KINDS}
    for v in ctx.store.all_active():
        out[v.kind].append({"name": v.name, "version": v.version})
    for k in KINDS:
        out[k] += [{"name": d.name, "draft_rev": d.rev} for d in ctx.store.list_drafts(k, after=None, limit=100).items
                   if ctx.subject.user in d.editors]
    return out


def _session_set(ctx: ToolContext):
    """The live set, plus this session's accepted drafts when a stager is wired (what `propose` checks against)."""
    return ctx.stager.session_activeset(ctx.session.id) if ctx.stager is not None else ctx.studio.activeset()


def _flow_context(ctx: ToolContext) -> dict:
    fc = _session_set(ctx).to_flow_catalogue()
    agents = set(fc.agents)
    return {"agents": sorted(agents), "agent_tools": {t.name: sorted(t.agents) for t in fc.tools}, "lines": sorted(fc.line_ids)}


def _blocks(ctx: ToolContext, a: _BlocksRead) -> dict:
    out = [{"name": v.name, "version": v.version, "body": v.body} for v in ctx.store.all_active()
           if v.kind == a.kind and a.name in (None, v.name)]
    drafts = ctx.store.list_drafts(a.kind, after=None, limit=100).items
    out += [{"name": d.name, "draft_rev": d.rev, "body": d.body} for d in drafts
            if ctx.subject.user in d.editors and a.name in (None, d.name)]
    out = {"blocks": out[:20]}  # free text is quoted by quoting.render_tool_result, where the model reads it
    if render_tool_result("blocks.read", out).endswith(TRUNCATED):  # a cut body proposed back would drop its keys
        if a.name:
            raise StoreError("limit", "block too large to read whole")
        out = {"blocks": [{k: v for k, v in b.items() if k != "body"} for b in out["blocks"]]}  # names only: ask for one
    return out


def _flow_body(ctx: ToolContext, name: str) -> tuple[dict | None, int | None]:
    """The admin's own draft and its rev, else the active body and no rev."""
    d = ctx.store.get_draft("flow", name)
    if d is not None and ctx.subject.user in d.editors:
        return d.body, d.rev
    v = ctx.store.active_version("flow", name)
    return (v.body if v else None), None


def _flows(ctx: ToolContext, a: _Named) -> dict:
    """The stored body as is, so an edit proposes it back with only the change, and the draft rev it was read at (draft.propose's
    base_rev); the issues are the proposal's own check."""
    body, rev = _flow_body(ctx, a.name)
    if body is None:
        raise StoreError("not_found", "flow")
    _, issues = flow_block.check(body, _session_set(ctx), flow_block.targets(ctx.store))
    out = {"body": body, **({"draft_rev": rev} if rev is not None else {}), "issues": [{"code": i.code, "path": i.path, "message": i.message} for i in issues]}
    if render_tool_result("flows.read", out).endswith(TRUNCATED):  # a cut body proposed back would drop its tail steps
        raise StoreError("limit", "flow too large to read whole")
    return out


def _propose(ctx: ToolContext, a: _Propose) -> dict:
    _need(ctx, "draft.propose", {"created_by": _owner(ctx, a.kind, a.name)})
    if ctx.stager is None:
        raise StoreError("state", "stager")
    out = ctx.stager.propose(ctx, a.kind, a.name, a.base_rev, unquote_definition(a.body))
    out = out if isinstance(out, dict) else out.as_dict()
    diff = out.get("diff")
    if not diff:
        return out
    # The model wrote the values itself: it gets the changed paths and ops back, and every issue whole. The console reads the table, not this.
    return {**out, "diff": {**diff, "changes": [{k: c.get(k) for k in ("id", "path", "op")} for c in diff["changes"]]}}


def _gate(ctx: ToolContext, a: _Draft) -> dict:
    if ctx.store.get_draft(a.kind, a.name) is None:
        raise StoreError("not_saved", "draft")
    _need(ctx, "gate.request", {"created_by": _owner(ctx, a.kind, a.name)})
    if ctx.stager is None:
        raise StoreError("state", "stager")
    return ctx.stager.stage_gate_request(ctx, a.kind, a.name)


def _results(ctx: ToolContext, a: _Version) -> dict:
    g = ctx.store.get_gate(a.kind, a.name, a.version)
    if g is None:
        raise StoreError("not_found", "gate")
    scores = {k: v for k, v in (g.report.get("scores") or {}).items()
              if isinstance(v, (int, float)) and not isinstance(v, bool)}
    codes = [i.get("code") if isinstance(i, dict) else i for i in g.report.get("issues") or []]
    return {"status": g.status, "scores": scores, "issue_codes": [c for c in codes if isinstance(c, str)][:50]}


def _say(ctx: ToolContext, a: _Say) -> dict:
    if a.question and ctx.assistant.question_open(ctx.session.id):
        raise StoreError("propose_first", "a question is already open")
    payload = {"say": a.text, "question": True} if a.question else {"say": a.text}
    return {"id": ctx.assistant.add_message(ctx.session.id, "assistant", payload), "end_turn": True}


_HANDLERS: dict[str, Callable[[ToolContext, Any], dict]] = {
    "catalogue.read": _catalogue, "blocks.read": _blocks, "flows.read": _flows,
    "draft.propose": _propose, "gate.request": _gate,
    "results.read": _results, "say": _say,
}
_NO_AUTH_HERE = frozenset({"draft.propose", "gate.request"})  # these check inside, with the resource's facts


def _misuse(ctx: ToolContext, args: object) -> ToolResult:
    """An off-list name, a bad argument or an extra key: refused and counted; the third ends the session."""
    n = ctx.assistant.add_misuse(ctx.session.id)
    _audit(ctx, "studio.assistant_tool", args, "deny", "off list")
    if n >= MAX_MISUSE:
        ctx.assistant.set_status(ctx.session.id, "ended_misuse")
        _audit(ctx, "studio.assistant_misuse", {"n": n}, "deny", "misuse")
    return ToolResult(False, code="off_list")


def call_tool(ctx: ToolContext, name: str, args: Mapping) -> ToolResult:
    try:
        return _call(ctx, name, args)
    except AuditUnavailable:
        return ToolResult(False, code="unavailable")  # a failed dependency refuses; it never fakes success


def _call(ctx: ToolContext, name: str, args: Mapping) -> ToolResult:
    live = ctx.assistant.get_session(ctx.session.id, user=ctx.session.user)
    if live is None or live.status != "open" or ctx.subject.user != live.user:
        return ToolResult(False, code="session_ended")
    ctx = replace(ctx, session=live)
    if name not in _MODELS:
        return _misuse(ctx, {"tool": "?"})  # the unknown name is never written
    try:
        parsed = _MODELS[name].model_validate(args)
    except ValidationError:
        return _misuse(ctx, args)
    try:
        if name not in _NO_AUTH_HERE:
            _need(ctx, name)
        if name in _WRITES:
            _attempt(ctx, name, args)
        data = _HANDLERS[name](ctx, parsed)
    except _Denied:
        _audit(ctx, "studio.assistant_tool", {"tool": name, "args": args}, "deny", "refused")
        return ToolResult(False, code="forbidden")
    except StoreError as e:
        _audit(ctx, "studio.assistant_tool", {"tool": name, "args": args}, "deny", "refused")
        return ToolResult(False, code=e.code)
    except AuditUnavailable:
        raise
    except Exception as e:  # the model sees a code, never exception text; the operator sees the class
        warn_limited("assistant tool", e)  # a fixed site: the tool name is the model's text
        _audit(ctx, "studio.assistant_tool", {"tool": name, "args": args}, "deny", "refused")
        return ToolResult(False, code="tool_error")
    _audit(ctx, "studio.assistant_tool", {"tool": name, "args": args}, "allow", "ok")
    return ToolResult(True, data=data)
