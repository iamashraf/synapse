"""Explain one call: GET /api/calls/{id}/explain (calls.watch). Per agent turn, why the AI did what it did.

One assembler joins four sources on the call id and copies no data model:
- call-state's call detail: transcript turns (seq, time, a fixed line code's name, never the words), flow path, turn
  timings and cost, retrieval grounding, memory counts;
- call-state's decision rows (callstate/explain.py): checks, hand-offs, joins, holds, guard locks, card acts, the
  prompt and flow pin, and the observers' coverage and post-call review (callstate/observer_routes.py);
- the agent worker's audit trail (tools audit files and the verified chain): tool outcomes, turn faults, context
  compactions, LangGraph faults and the flow engine;
- the cost ledger (cost_api): the whole call by role.

A decision, a worker row, a step or a timing belongs to the first agent turn at or after its time (what led up to that
answer); one after the last answer goes in a last group with seq null. Times are `...Z` strings (call-state's to the second,
the worker's with microseconds, which sort before the same second's `Z`), so they compare as text. Every string is masked
(the reason too); a cost file, decision route or worker trail that is missing degrades its section only.
"""
import asyncio
import json
import logging
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field

from synapse.prompts.registry import load_registry, promoted_how
from synapse.versioned import iso_z
from synapse.callstate.explain import EXPLAIN_ACTIONS
from synapse.callstate.signals import VALUES as SIGNAL_VALUES
from synapse.interventions import REJECT_REASONS
from synapse.workers import lines

from . import cost_api, masking
from .auth import Subject, require
from .authz import authorize
from .calls_api import CallsConfig, Id, MemoryCounts, Name, PathItem, Source, Stamp, TurnTiming, Watcher
from .cost_api import CostReport
from .errors import ApiError
from .masking import KeptMasked, Masked, PublicValue, safe
from .names import visible
from .store import tx
from .tools_api import ToolsConfig, _chain_iter, tail_rows

log = logging.getLogger("synapse.console")

Action = Literal[EXPLAIN_ACTIONS]
LenientSha = safe(r"[0-9a-f]{64}", lenient=True)
FlowPin = safe(r"[A-Za-z0-9_.-]{1,64}@[A-Za-z0-9_.-]{1,32}", lenient=True)
Rule = safe(r"[a-z][a-z0-9_]{0,63}")
StaffId = safe(r"[a-z0-9._-]{1,64}", lenient=True)  # a console staff id (prompts_api._staff), never a name
PolicyRule = safe(r"P[0-9A-Za-z-]{1,8}", lenient=True)  # the policy library's rule id (audit/row.py)
WORKER_ACTIONS = ("tools.call", "turn.model", "turn.output", "turn.context", "flow.graph", "memory.save", "turn.loop", "turn.cost")
ByKind = Literal["person", "agent", "rule", "code", "caller", "clock"]
# the worker rows fixed code wrote (a worker row under no agent or tool names no actor, bar the memory writer)
WORKER_BY = {"turn.loop": "repeat_limit", "turn.cost": "cost_budget"}
WORKER_MAX = 200


def worker_actor(action: str, res) -> dict:
    """Who a worker row acted for, from the row alone: a fixed stop, the agent the row is under, the tool run or the memory writer."""
    if action in WORKER_BY:
        return {"by": WORKER_BY[action], "by_kind": "code"}
    if isinstance(res, str) and res.startswith("agent:"):
        return {"by": res[6:], "by_kind": "agent"}
    if isinstance(res, str) and res.startswith("tool:"):
        return {"by": "tool_config" if res == "tool:*" else res[5:], "by_kind": "code"}
    return {"by": "call_memory", "by_kind": "code"} if action == "memory.save" else {}


ENGINES = {"engine_direct": "direct", "engine_langgraph": "langgraph"}


class WorkerEvent(BaseModel):
    at: Stamp = None
    action: Literal[(*WORKER_ACTIONS, "other")]  # "other": an action this console does not name yet, shown rather than dropped
    outcome: Literal["success", "refused", "error"]
    reason: Masked | None = None
    tool: Name = None
    by: Name = None  # who acted, set server-side by the action: a fixed code for the loop and cost stops
    by_kind: ByKind | None = None


class Decision(BaseModel):
    at: Stamp = None
    action: Action
    outcome: Name = None
    reason: Masked | None = None
    rules: list[Rule] = Field(default_factory=list, max_length=32)
    step: Name = None
    policy_sha256: LenientSha = None
    rule: PolicyRule = None  # the policy rule that allowed or refused this act
    agent: Name = None  # who acted, its pinned version, the grant that gave it the action and the tier the grant needs
    version: Name = None
    sha256: LenientSha = None
    grant: Name = None
    tier: Name = None
    route_reason: Name = None  # the edge a hand-off took
    admitted_by: Name = None
    by: Name = None  # who acted: a sign-in name, an agent id (its version is `version`), a rule id or a closed code, derived from the audit row (callstate/explain.py)
    by_kind: ByKind | None = None
    queue: Name = None  # the queue an escalation raise put the call in
    turn: int | None = None  # the transcript line a coach or intervention row was on


class ReviewFeedback(BaseModel):
    """A reviewer's decision on a pending action, with the closed reason code and the reviewer's note (masked)."""
    at: Stamp = None
    tool: Name = None
    outcome: Literal["approved", "edited", "rejected"]
    reason: Literal[REJECT_REASONS] | None = None
    note: Masked | None = None


def staff_reviews(rows, call_id: str) -> list[dict]:
    """The review rows that validate; one that does not is dropped (and logged by class), never the whole drawer."""
    out = []
    for r in rows[:50] if isinstance(rows, list) else []:
        try:
            out.append(ReviewFeedback.model_validate(r, context={"call_id": call_id}).model_dump())
        except (ValueError, TypeError) as e:
            log.warning(json.dumps({"event": "staff_review_skipped", "error_type": type(e).__name__}))
    return out


class PromptPin(BaseModel):
    agent: Name = None
    version: Name = None
    sha256: LenientSha = None
    flow: FlowPin = None
    released_by: StaffId = None  # who released this version from the console (prompts.read viewers only)
    released_at: Stamp = None
    approved_by: StaffId = None  # a second approver recorded before 2026-12-08, when releases needed one; None: one person released it
    released_how: Literal["console", "gate", "seed"] | None = None  # gate and seed moves record no person


Verdict = Literal["pass", "fail", "not_run"]


class Checks(BaseModel):
    citation: Verdict
    figures: Verdict
    advice: Verdict
    currency: Verdict


class Grounding(BaseModel):
    status: Literal["answered", "refused_below_floor", "uncited", "model_error"]
    gate_score: float | None = Field(None, ge=0, le=1)
    sources: list[Source] = Field(max_length=6)
    checks: Checks | None = None


LineObserver = Literal["guard", "sentiment", "quality"]
LINE_OBSERVERS = ("guard", "sentiment", "quality")
CoverageStatus = Literal["ok", "error", "timeout", "dropped", "spend_cap", "cap_unreadable", "no_prompt", "no_model", "off",
                         "not_reported", "ok_stronger"]
ObserverState = Literal["ok", "partial", "not_running", "off", "no_prompt", "no_model", "spend_cap", "cap_unreadable", "failing",
                        "idle"]


class Observed(BaseModel):
    observer: LineObserver
    seq: int
    status: CoverageStatus


class ObserverSummary(BaseModel):
    """One observer over the whole call. expected: lines it was due to judge (caller lines for guard and sentiment, final
    answers for quality; 1 for the reviewer once the call ended). counts: how each of those went."""
    observer: Literal["guard", "sentiment", "quality", "reviewer"]
    state: ObserverState
    expected: int = Field(ge=0)
    counts: dict[CoverageStatus, int]


class ReviewQuestion(BaseModel):
    seq: int | None = None
    about: Masked


class PostCallReview(BaseModel):
    status: Literal["ok", "error", "timeout", "spend_cap", "cap_unreadable", "no_prompt", "no_model", "off", "empty"]
    summary: Masked = ""
    quality: int | None = Field(None, ge=1, le=5)
    quality_by: safe(r"[a-z_]{0,32}") = ""
    went_well: list[Masked] = Field(default_factory=list, max_length=5)
    went_badly: list[Masked] = Field(default_factory=list, max_length=5)
    questions: list[ReviewQuestion] = Field(default_factory=list, max_length=5)
    partial: bool = False
    model: Name = None
    input_tokens: int = Field(0, ge=0)
    output_tokens: int = Field(0, ge=0)
    cost_usd: float = Field(0.0, ge=0)


class ToolResult(BaseModel):
    name: Name
    public: list[PublicValue] = Field(default_factory=list, max_length=8)  # the worker's declared-public values: `result` keeps them; served, as the route validates its own dump again
    result: KeptMasked  # a public tool's result, or "withheld" (the worker decides: workers/common.py shown_result)


class QualityCheck(BaseModel):
    """The quality observer's newest verdict on the reply, its reason, and the tool results it was judged against."""
    value: Literal[SIGNAL_VALUES["quality"]]  # type: ignore[valid-type]  the one list call-state accepts
    reason: Masked = ""
    tools: list[ToolResult] = Field(default_factory=list, max_length=8)


class PersonLine(BaseModel):
    seq: int
    by: Name = None  # the sign-in name call-state stamped on the line
    by_kind: Literal["person"] = "person"


class ExplainTurn(BaseModel):
    seq: int | None
    at: Stamp = None
    prompt: PromptPin | None
    steps: list[PathItem]  # the moves that led up to this reply
    step: Name = None  # the step the reply was written in: the last move at or before it; None when the path cap cut it
    decisions: list[Decision]
    worker: list[WorkerEvent]
    line: Name = None
    grounding: Grounding | None
    timing: TurnTiming | None
    observed: list[Observed] = Field(default_factory=list)
    heard: list[int] = Field(default_factory=list)  # the caller lines this reply answered, by seq; the transcript has the words
    people: list["PersonLine"] = Field(default_factory=list)  # what a person said on the call before this reply (or after the last), by seq; the transcript has the words
    cut: bool = False  # written, but the caller cut it off before it was all played
    quality: QualityCheck | None = None


class Gap(BaseModel):
    """Something the story should hold and does not: an unclosed pair, a silent component or an agent with no version."""
    code: Literal["open_pair", "missing", "unversioned"]
    what: Name
    seq: int | None = None


Thread = safe(r"[0-9a-f]{32}(/[0-9]{1,2})?")
NodeName = safe(r"__init__|__resync__|[a-z][a-z0-9_]{0,23}__(enter|wait)")
Value = bool | int | Name


class GraphDecider(BaseModel):
    kind: Literal["staff", "clock", "caller", "escalation", "call-state", "assistant"]
    who: Name = None  # a staff sign-in name, only when a person decided


class GraphPrompt(BaseModel):
    prompt_id: Name = None
    prompt_version: Name = None
    prompt_sha256: LenientSha = None
    system_sha256: LenientSha = None
    studio_version_sha: LenientSha = None


class GraphNode(BaseModel):
    """One node run of the call's flow graph (call-state's call.delta row): ids, codes, numbers and the flow keys only."""
    at: Stamp = None
    thread: Thread
    flow: Name = None
    version: Name = None
    node: NodeName
    step: Name = None
    event: Name = None
    status: Literal["done", "waiting", "failed"] = "done"
    duration_ms: float | None = Field(None, ge=0)
    agent: Name = None
    tool: Name = None
    cost: float | None = Field(None, ge=0)
    by: GraphDecider | None = None
    prompt: GraphPrompt | None = None
    model: Name = None
    delta: dict[Name, Value | None] = Field(default_factory=dict, max_length=24)
    state: dict[Name, Value | None] = Field(default_factory=dict, max_length=24)
    partial: bool = False  # the event cap trimmed this thread's first rows: no state is folded


def graph_nodes(rows, call_id: str) -> list[dict] | None:
    """The rows that validate; one that does not is dropped (and logged by class), never the whole drawer."""
    if not isinstance(rows, list):
        return None
    out = []
    for r in rows[:1000]:
        try:
            out.append(GraphNode.model_validate(r, context={"call_id": call_id}).model_dump())
        except (ValueError, TypeError) as e:
            log.warning(json.dumps({"event": "graph_node_skipped", "error_type": type(e).__name__}))
    return out


class SignalRow(BaseModel):
    """One observer signal: a reading of a line, or (supervisor) what was decided on it, "none" included."""
    seq: int
    at: Stamp = None
    name: Literal["guard", "sentiment", "quality", "supervisor"]
    value: Name
    turn: int
    reason: Masked = ""
    by: Literal["rules", "model"] | None = None
    code: Name = None
    sent: bool | None = None


class InterventionRow(BaseModel):
    """An intervention that landed. source supervisor: a person's coach note."""
    kind: Literal["coach", "flag", "lock"]
    code: Name = None
    source: Literal["observer", "supervisor"]
    turn: int | None = None
    at: Stamp = None


SIGNAL_MAX, INTERVENTION_MAX = 400, 100


def story_rows(model: type[BaseModel], rows, cap: int, call_id: str) -> list[dict] | None:
    """As graph_nodes, the newest `cap` rows: a row that does not validate is dropped (and logged by class). None: call-state sent no list."""
    if not isinstance(rows, list):
        return None
    out = []
    for r in rows[-cap:]:  # the newest, still oldest first
        try:
            out.append(model.model_validate(r, context={"call_id": call_id}).model_dump())
        except (ValueError, TypeError) as e:
            log.warning(json.dumps({"event": "story_row_skipped", "row": model.__name__, "error_type": type(e).__name__}))
    return out


class CallExplain(BaseModel):
    call_id: Id
    turns: list[ExplainTurn]
    decisions: Literal["ok", "truncated", "unavailable"]
    worker: Literal["ok", "truncated", "unavailable", "off"]
    engine: Literal["direct", "langgraph"] | None = None
    memory: MemoryCounts | None = None
    cost: CostReport | None = None
    observers: list[ObserverSummary] | None = None
    review: PostCallReview | None = None
    gaps: list[Gap] = Field(default_factory=list, max_length=50)
    graph: list[GraphNode] | None = None  # the graph engine's node records, oldest first; None on the machine
    reviews: list[ReviewFeedback] = Field(default_factory=list, max_length=50)  # staff decisions with a reason or note
    signals: list[SignalRow] | None = None  # every observer signal, oldest first; None: not read
    interventions: list[InterventionRow] | None = None


masking.check_models([CallExplain])  # at import: a free-text field nobody marked stops the gateway from starting


def _pin(row: dict) -> dict | None:
    if not row.get("prompt_version"):
        return None
    return {"agent": row.get("acting_agent"), "version": row["prompt_version"], "sha256": row.get("prompt_sha256"), "flow": row.get("flow_version")}


def _graph_pin(row) -> dict | None:
    """The pin of a graph node row an agent step ran (call-state's registry pin), in _pin's shape. Graph calls write a
    decision row only when the worker asks call-state for something, so a front-door turn may have none."""
    p = row.get("prompt") if isinstance(row, dict) else None
    if not isinstance(p, dict) or not isinstance(p.get("prompt_version"), str) or not isinstance(row.get("agent"), str):
        return None
    flow = f"{row['flow']}@{row['version']}" if isinstance(row.get("flow"), str) and isinstance(row.get("version"), str) else None
    return {"agent": row["agent"], "version": p["prompt_version"], "sha256": p.get("prompt_sha256"), "flow": flow}


def releases(db: Path | None, pins: set[tuple[str, str]], prompts_root: Path | None = None) -> dict[tuple[str, str], dict]:
    """(agent, version) -> who released that version from the console, when, and who approved an older two-person release. Blocking.
    A version released outside the console (the CLI) has no row: nobody is named. A read failure names nobody."""
    out: dict[tuple[str, str], dict] = {}
    if db is None or not pins:
        return out
    try:
        with tx(db) as c:
            for agent, version in sorted(pins)[:20]:
                row = c.execute("SELECT actor, approvals, at FROM prompt_releases WHERE agent=? AND to_version=? AND action='promote' "
                                "ORDER BY id DESC LIMIT 1", (agent, version)).fetchone()
                if row is None:
                    continue
                ids = [i for i in json.loads(row[1]) if type(i) is int]
                approver = c.execute(f"SELECT approver FROM prompt_approvals WHERE kind='approve' AND id IN ({','.join('?' * len(ids))})",
                                     ids).fetchone() if ids else None
                out[(agent, version)] = {"released_by": row[0], "released_at": iso_z(row[2]), "approved_by": approver[0] if approver else None,
                                         "released_how": "console"}
    except Exception as e:
        log.warning(json.dumps({"event": "explain_releases_unreadable", "error_type": type(e).__name__}))
    if prompts_root is not None and (rest := pins - set(out)):
        try:  # promoted outside the console: the registry says by the gate or a seed record, and when
            agents = load_registry(prompts_root, "").agents
            for agent, version in rest:
                if agent in agents and (h := promoted_how(agents[agent], version)):
                    out[(agent, version)] = {"released_how": h[0], "released_at": h[1]}
        except (ValueError, OSError) as e:
            log.warning(json.dumps({"event": "explain_registry_unreadable", "error_type": type(e).__name__}))
    return out


def _group(items: list[dict], ends: list[str]) -> list[list[dict]]:
    """items into len(ends) + 1 groups: the first answer at or after each item's time, else the last group."""
    out: list[list[dict]] = [[] for _ in range(len(ends) + 1)]
    for item in items:
        at = item.get("at")
        out[next((i for i, end in enumerate(ends) if isinstance(at, str) and at <= end), len(ends))].append(item)
    return out


def _due(call: dict) -> list[tuple[str, int]]:
    """(observer, seq) of every line an observer was due to judge: caller lines to guard and sentiment, finished answers to
    quality (an answer the caller cut off is a played start, never judged)."""
    out = []
    for t in call.get("transcript") or []:
        if t.get("final", True) is False or type(t.get("seq")) is not int:
            continue
        if t.get("who") == "caller":
            out += [("guard", t["seq"]), ("sentiment", t["seq"])]
        elif t.get("who") == "agent" and not t.get("truncated"):
            out.append(("quality", t["seq"]))
    return out


def _summary(name: str, statuses: list[str], expected: int) -> dict:
    counts = {s: statuses.count(s) for s in dict.fromkeys(statuses)}
    reported = [s for s in statuses if s != "not_reported"]
    if expected == 0:
        state = "idle"
    elif not reported:
        state = "not_running"
    elif all(s in ("ok", "ok_stronger") for s in statuses):
        state = "ok"
    elif len(set(reported)) == 1 and reported[0] in ("off", "no_prompt", "no_model", "spend_cap", "cap_unreadable") \
            and len(reported) == len(statuses):
        state = reported[0]
    else:
        state = "partial" if {"ok", "ok_stronger"} & set(reported) else "failing"
    return {"observer": name, "state": state, "expected": expected, "counts": counts}


def observer_view(call: dict, found: dict | None) -> tuple[list[dict] | None, dict[tuple[str, int], str] | None, dict | None, list]:
    """(the per-observer summary, {(observer, seq): status}, the review, the due lines). None for the first three when
    call-state's decision read is unavailable: nothing is known, which is never shown as "not running"."""
    due = _due(call)
    obs = (found or {}).get("observers") if found is not None else None
    if not isinstance(obs, dict):
        return None, None, None, due
    got = {(c.get("observer"), c.get("turn")): c.get("status") for c in obs.get("coverage") or [] if isinstance(c, dict)}
    status = {k: got.get(k, "not_reported") for k in due}
    rows = [_summary(n, [s for (o, _), s in status.items() if o == n], sum(o == n for o, _ in due)) for n in LINE_OBSERVERS]
    review = obs.get("review") if isinstance(obs.get("review"), dict) else None
    ended = call.get("state") == "ended"
    rv = [] if not ended else ["not_reported"] if review is None else ["ok" if review.get("status") in ("ok", "empty") else review["status"]]
    rows.append(_summary("reviewer", rv, 1 if ended else 0))
    if review is not None:
        review = {**review, "questions": [{"seq": q.get("turn"), "about": q.get("about", "")} for q in review.get("questions") or []]}
    return rows, status, review, due


def worker_rows(tools: ToolsConfig, call_id: str) -> dict:
    """{"state", "items", "engine"}: the call's rows from the worker's audit files and verified chain, oldest first. Blocking:
    run off the event loop. A chain that fails its check or cannot be read shows none of its rows, and says so.
"""
    if not tools.audit_files and not tools.audit_chain:
        return {"state": "off", "items": [], "engine": None}
    rows, state = [(r.get("resource"), r) for r in tail_rows(tools.audit_files)], "ok"
    try:
        if tools.audit_chain:
            rows += list(_chain_iter(*tools.audit_chain))
    except ApiError as e:
        log.warning(json.dumps({"event": "explain_worker_unreadable", "code": e.code}))
        state = "unavailable"
    mine = sorted(((res, r) for res, r in rows if r.get("call_id") == call_id and r.get("actor") == "worker"), key=lambda x: str(x[1].get("ts")))
    engine = next((ENGINES[r["reason"]] for _, r in reversed(mine) if r.get("action") == "flow.engine" and r.get("reason") in ENGINES), None)
    items = [{"at": r.get("ts"), "action": r["action"], "outcome": r.get("outcome"), "reason": r.get("reason"),
              "tool": res[5:] if isinstance(res, str) and res.startswith("tool:") and res != "tool:*" else None,
              **worker_actor(r["action"], res)} if r["action"] in WORKER_ACTIONS else
             {"at": r.get("ts"), "action": "other", "outcome": r.get("outcome")}  # a name this console does not know: when and how it ended, nothing else
             for res, r in mine if isinstance(r.get("action"), str) and r["action"] != "flow.engine"  # the engine shows as `engine`
             and not r["action"].startswith("console.")]  # the console's own rows are not the worker's
    if len(items) > WORKER_MAX and state == "ok":
        state = "truncated"
    return {"state": state, "items": items[:WORKER_MAX], "engine": engine}


# (the row that opens a pair, the rows that close it, its name)
PAIRS = (("escalation.raise", ("escalation.cancel", "staff.escalation_accept", "staff.escalation_decline"), "escalation"),
         ("request_freeze", ("confirm_freeze", "freeze_card"), "card_freeze"),
         ("request_order_card", ("confirm_order_card", "order_card"), "card_order"),
         ("request_dispute", ("confirm_dispute", "open_dispute"), "dispute"))


def _pair(row: dict) -> tuple[str | None, str | None]:
    """(the pair this row opens, the pair it closes): the bank PAIRS, or a runtime tool's write and confirm, which
    call-state audits as tool.write / tool.confirm with the tool's name as the reason."""
    a = row["action"]
    for opening, closing, what in PAIRS:
        if a == opening or a in closing:
            return (what, None) if a == opening else (None, what)
    if a in ("tool.write", "tool.confirm") and row.get("reason"):
        return (row["reason"], None) if a == "tool.write" else (None, row["reason"])
    return None, None


def story_gaps(call: dict, rows: list[dict], turns: list[dict], observers: list[dict] | None) -> list[dict]:
    """Pairs and expected components are judged once the call has ended; a missing version at any time."""
    out = []
    for t in turns:
        p = t["prompt"]
        if p and p.get("agent") and not p.get("version"):
            out.append({"code": "unversioned", "what": p["agent"], "seq": t["seq"]})
    out += [{"code": "unversioned", "what": r["acting_agent"]} for r in rows if r.get("acting_agent") and not r.get("prompt_version")]
    if call.get("state") == "ended":
        for what in {p for r in rows if (p := _pair(r)[0])}:
            open_ = False
            for r in rows:
                opens, closes = _pair(r)
                if opens == what and r.get("outcome") != "refused":
                    open_ = True
                elif closes == what:
                    open_ = False
            if open_:
                out.append({"code": "open_pair", "what": what})
        out += [{"code": "open_pair", "what": "reply", "seq": t["seq"]} for t in call.get("transcript") or []
                if t.get("who") == "agent" and t.get("final", True) is False]
        if not any(t["seq"] is not None for t in turns):
            out.append({"code": "missing", "what": "agent"})
        out += [{"code": "missing", "what": o["observer"]} for o in observers or [] if o["state"] == "not_running"]
    return list({(g["code"], g["what"], g.get("seq")): g for g in out}.values())[:50]


def _decision(row: dict, grants: dict) -> dict:
    agent = row.get("acting_agent")
    found = (grants.get(agent) or {}).get(row["action"]) or {}
    return {**row, "agent": agent, "version": row.get("prompt_version"), "sha256": row.get("prompt_sha256"), **found}


def name_people(ctx, viewer, out: dict) -> dict:
    """The staff ids call-state stamped (a person's line, a graph decision's decider) as the names this viewer may see."""
    turns, graph = out.get("turns") or [], out.get("graph") or []
    ids = [p.get("by") for t in turns for p in t.get("people") or []] + [(g.get("by") or {}).get("who") for g in graph if isinstance(g, dict)]
    names = visible(ctx, viewer, ids)
    nm = lambda v: names.get(v, v)  # noqa: E731
    return {**out, "turns": [{**t, "people": [{**p, "by": nm(p.get("by"))} for p in t.get("people") or []]} for t in turns],
            "graph": None if out.get("graph") is None else [
                {**g, "by": {**g["by"], "who": nm(g["by"].get("who"))}} if isinstance(g, dict) and isinstance(g.get("by"), dict) else g for g in graph]}


def assemble(call_id: str, src: dict) -> dict:
    """The drawer's answer from {"call": call detail, "decisions": decision rows or None, "worker": worker_rows(),
    "cost": cost report or None}."""
    call, found, worker = src["call"], src["decisions"], src["worker"]
    answers = [t for t in call.get("transcript") or [] if t.get("who") == "agent" and t.get("final", True) is not False
               and type(t.get("seq")) is int and isinstance(t.get("at"), str)]
    ends = [t["at"] for t in answers]
    rows = [r for r in (found or {}).get("items") or [] if isinstance(r, dict) and r.get("action") in EXPLAIN_ACTIONS]
    said_by_worker = worker["items"]
    if call.get("tier") == "unverified":  # memory refuses an unverified caller's save by design (policy P8): not a fault
        said_by_worker = [w for w in said_by_worker if (w["action"], w.get("reason")) != ("memory.save", "memory_transcript")
                          or w.get("outcome") != "error"]
    path = call.get("path") or []
    by_turn, steps, done = _group(rows, ends), _group(path, ends), _group(said_by_worker, ends)
    graph = (found or {}).get("graph")
    nodes = _group([r for r in graph if _graph_pin(r)] if isinstance(graph, list) else [], ends)
    observers, covered, review, due = observer_view(call, found)
    seqs = [a["seq"] for a in answers]
    per_turn: list[list[dict]] = [[] for _ in range(len(answers) + 1)]
    for o, seq in due if covered is not None else []:
        per_turn[next((i for i, s in enumerate(seqs) if seq <= s), len(seqs))].append({"observer": o, "seq": seq, "status": covered[(o, seq)]})
    timings = {t.get("seq"): t for t in call.get("turns") or []}
    checks = {q.get("turn"): {"value": q.get("value"), "reason": q.get("reason") or "", "tools": q.get("tools") or []}
              for q in ((found or {}).get("observers") or {}).get("quality") or [] if isinstance(q, dict)}
    grounding = {g.get("seq"): {k: g.get(k) for k in ("status", "gate_score", "sources", "checks")} for g in call.get("grounding") or []}
    turns, pin = [], None
    said = {a.get("seq"): a for a in call.get("actors") or []}  # what call-state stamped on each line: it wins over the rows
    grants = (found or {}).get("grants") or {}
    heard: list[list[int]] = [[] for _ in range(len(answers) + 1)]
    people: list[list[dict]] = [[] for _ in range(len(answers) + 1)]
    for t in call.get("transcript") or []:
        if t.get("who") == "caller" and t.get("final", True) is not False and type(t.get("seq")) is int:
            heard[next((i for i, s in enumerate(seqs) if t["seq"] < s), len(seqs))].append(t["seq"])
        elif t.get("who") == "person" and t.get("final", True) is not False and type(t.get("seq")) is int:
            people[next((i for i, s in enumerate(seqs) if t["seq"] < s), len(seqs))].append({"seq": t["seq"], "by": t.get("person")})
    for i, group in enumerate(by_turn):
        seq = answers[i]["seq"] if i < len(answers) else None
        if seq is None and not group and not steps[i] and not done[i] and not per_turn[i] and not people[i]:
            continue
        for r in group:
            pin = _pin(r) if (r["action"], r.get("outcome")) == ("joined", "allowed") else _pin(r) or pin
        if nodes[i] and not any(_pin(r) or (r["action"], r.get("outcome")) == ("joined", "allowed") for r in group):
            pin = _graph_pin(nodes[i][-1])
        # a stamp without a version never hides a version the rows already hold for the same agent
        if (by := said.get(seq)) and (by.get("version") or not pin or pin.get("agent") != by.get("agent")):
            pin = {"agent": by.get("agent"), "version": by.get("version"), "sha256": by.get("sha256"), "flow": (pin or {}).get("flow")}
        if pin is not None:
            pin = {**pin, **src.get("releases", {}).get((pin["agent"], pin["version"]), {})}
        # no move before the reply (the path cap cut it): the step is unknown, never guessed
        before = [p for p in path if isinstance(p.get("at"), str) and p["at"] <= answers[i]["at"]] if seq is not None else []
        turns.append({"seq": seq, "at": answers[i]["at"] if seq is not None else None, "prompt": pin, "steps": steps[i],
                      "step": before[-1].get("step") if before else None,
                      "decisions": [_decision(r, grants) for r in group], "worker": done[i], "line": lines.line_id(answers[i].get("text")) if seq is not None else None,
                      "grounding": grounding.get(seq) if seq is not None else None,
                      "timing": timings.get(seq) if seq is not None else None, "observed": per_turn[i],
                      "heard": heard[i], "people": people[i], "cut": seq is not None and bool(answers[i].get("truncated")),
                      "quality": checks.get(seq) if seq is not None else None})
    told = (found or {}).get("observers") or {}
    state = "unavailable" if found is None else "truncated" if found.get("truncated") is True else "ok"
    return CallExplain.model_validate({"call_id": call_id, "turns": turns, "decisions": state, "worker": worker["state"],
                                       "engine": worker["engine"], "memory": call.get("memory"), "cost": src["cost"],
                                       "observers": observers, "review": review, "gaps": story_gaps(call, rows, turns, observers),
                                       "graph": graph_nodes((found or {}).get("graph"), call_id),
                                       "reviews": staff_reviews((found or {}).get("reviews"), call_id),
                                       "signals": story_rows(SignalRow, told.get("signals"), SIGNAL_MAX, call_id),
                                       "interventions": story_rows(InterventionRow, told.get("interventions"), INTERVENTION_MAX, call_id)},
                                      context={"call_id": call_id}).model_dump()


def _cost(call_id: str) -> dict | None:
    try:
        return cost_api.call_report(call_id)
    except ApiError:
        return None


def build_router(calls: CallsConfig, watcher: Watcher, tools: ToolsConfig = ToolsConfig(), db: Path | None = None,
                 prompts_root: Path | None = None) -> APIRouter:
    r = APIRouter(prefix="/api")
    client = calls.client

    async def fetch(call_id: str, prompts: bool = False) -> dict | None:
        call = await client.get_call(call_id)
        if call is None:
            return None
        decisions, worker, cost = await asyncio.gather(client.call_explain(call_id), asyncio.to_thread(worker_rows, tools, call_id),
                                                       asyncio.to_thread(_cost, call_id))
        pins = {(r.get("acting_agent"), r["prompt_version"]) for r in (decisions or {}).get("items") or []
                if isinstance(r, dict) and isinstance(r.get("acting_agent"), str) and isinstance(r.get("prompt_version"), str)}
        pins |= {(a["agent"], a["version"]) for a in call.get("actors") or [] if a.get("version")}
        graph = (decisions or {}).get("graph")
        pins |= {(p["agent"], p["version"]) for r in (graph if isinstance(graph, list) else []) if (p := _graph_pin(r))}
        rel = await asyncio.to_thread(releases, db, pins, prompts_root) if prompts else {}  # the release record is the Prompts screen's to show
        return {"call": call, "decisions": decisions, "worker": worker, "cost": cost, "releases": rel}

    @r.get("/calls/{call_id}/explain", response_model=CallExplain)
    async def call_explain(call_id: str, request: Request, who: Subject = Depends(require("calls.watch"))):
        """Per agent turn of one call: prompt pin, flow steps, decisions with reasons and guard rules, the worker's tool
        outcomes and faults, grounding, timings, and the flow engine that ran the call."""
        await watcher.trail_read(request, who, call_id)
        prompts = authorize(who.user, "prompts.read").allowed
        out = await watcher.read(call_id, request, who, lambda cid: fetch(cid, prompts), assemble)
        return await asyncio.to_thread(name_people, request.app.state.ctx, who.user, out)

    return r
