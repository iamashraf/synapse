"""Explain one call: GET /api/calls/{id}/explain (calls.watch). Per agent turn, why the AI did what it did.

One assembler joins sources the console already reads, joined on the call id; it copies no data model:
- call-state's call detail: the agent's transcript turns (seq, time and, for a fixed line code said, its name; never the
  words), the flow path, the turn timings and the voice model's cost of each turn, each answer's retrieval grounding and the
  memory counts;
- call-state's decision rows (callstate/explain.py): checks, hand-offs, joins, holds, guard locks and card acts with their reason, the
  guard rules that fired and the prompt and flow pin the agent acted on;
- the agent worker's audit trail (the tools audit files and the verified worker chain, as the turns panel reads them): tool
  outcomes, turn faults, context compactions, LangGraph faults and which flow engine ran the call;
- the cost ledger (cost_api): the whole call by role. Memory facts per turn are not recorded anywhere the console can
  read, so they are not shown per turn.

A decision, a worker row, a step or a timing belongs to the first agent turn at or after its time (what led up to that
answer); one after the last answer goes in a last group with seq null. Times are `...Z` strings (call-state's to the second,
the worker's with microseconds, which sort before the same second's `Z`), so they compare as text. Every string is masked
(the reason too); a cost file, decision route or worker trail that is missing degrades its section only.
"""
import asyncio
import json
import logging
from typing import Literal

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field

from synapse.workers import lines

from . import cost_api, masking
from .auth import Subject, require
from .calls_api import CallsConfig, Id, MemoryCounts, Name, PathItem, Source, Stamp, TurnTiming, Watcher
from .cost_api import CostReport
from .errors import ApiError
from .masking import Masked, safe
from .tools_api import ToolsConfig, _chain_iter, tail_rows

log = logging.getLogger(__name__)

# call-state's copy (callstate/explain.py) is pinned equal by a test
EXPLAIN_ACTIONS = ("chat_verify_start", "otp_issued", "otp_verify", "dob_verify", "verify", "voice_verify", "handoff", "joined", "guard_flag",
                   "tool_refused", "request_freeze", "confirm_freeze", "freeze_card", "request_order_card", "confirm_order_card",
                   "order_card", "take_over", "flow")
Action = Literal[EXPLAIN_ACTIONS]
LenientSha = safe(r"[0-9a-f]{64}", lenient=True)
FlowPin = safe(r"[A-Za-z0-9_.-]{1,64}@[A-Za-z0-9_.-]{1,32}", lenient=True)
Rule = safe(r"[a-z][a-z0-9_]{0,63}")
# the worker's audit rows shown beside call-state's decisions; flow.engine names the call's engine instead
WORKER_ACTIONS = ("tools.call", "turn.model", "turn.output", "turn.context", "flow.graph")
WORKER_MAX = 200  # rows per call, the oldest
ENGINES = {"engine_direct": "direct", "engine_langgraph": "langgraph"}


class WorkerEvent(BaseModel):
    at: Stamp = None
    action: Literal[WORKER_ACTIONS]
    outcome: Literal["success", "refused", "error"]
    reason: Masked | None = None  # a closed code
    tool: Name = None  # tools.call: the tool's name; null when the row named none


class Decision(BaseModel):
    at: Stamp = None
    action: Action
    outcome: Name = None
    reason: Masked | None = None
    rules: list[Rule] = Field(default_factory=list, max_length=32)
    step: Name = None  # the step this act moved the call to
    policy_sha256: LenientSha = None


class PromptPin(BaseModel):
    agent: Name = None
    version: Name = None
    sha256: LenientSha = None
    flow: FlowPin = None


Verdict = Literal["pass", "fail", "not_run"]


class Checks(BaseModel):
    citation: Verdict
    figures: Verdict
    advice: Verdict
    currency: Verdict


class Grounding(BaseModel):
    status: Literal["answered", "refused_below_floor"]
    gate_score: float | None = Field(None, ge=0, le=1)
    sources: list[Source] = Field(max_length=6)
    checks: Checks | None = None  # the knowledge worker's output checks; null on a line from before they were sent


class ExplainTurn(BaseModel):
    seq: int | None  # the agent line's seq; null: what came after the last answer
    at: Stamp = None
    prompt: PromptPin | None  # the newest pin at or before this turn's answer; null before the first pinned decision
    steps: list[PathItem]
    decisions: list[Decision]
    worker: list[WorkerEvent]
    line: Name = None  # the fixed line code said as this reply (model_trouble), by its name; null: the model's own words
    grounding: Grounding | None
    timing: TurnTiming | None


class CallExplain(BaseModel):
    call_id: Id
    turns: list[ExplainTurn]
    decisions: Literal["ok", "truncated", "unavailable"]
    worker: Literal["ok", "truncated", "unavailable", "off"]  # off: this console reads no worker trail
    engine: Literal["direct", "langgraph"] | None = None  # the flow engine that ran the call; null: no flow, or not recorded
    memory: MemoryCounts | None = None  # for the whole call: memory facts used per turn are not recorded
    cost: CostReport | None = None  # for the whole call by role; null when the ledger cannot be read


masking.check_models([CallExplain])  # at import: a free-text field nobody marked stops the gateway from starting


def _pin(row: dict) -> dict | None:
    if not row.get("prompt_version"):
        return None
    return {"agent": row.get("acting_agent"), "version": row["prompt_version"], "sha256": row.get("prompt_sha256"), "flow": row.get("flow_version")}


def _group(items: list[dict], ends: list[str]) -> list[list[dict]]:
    """items into len(ends) + 1 groups: the first answer at or after each item's time, else the last group."""
    out: list[list[dict]] = [[] for _ in range(len(ends) + 1)]
    for item in items:
        at = item.get("at")
        out[next((i for i, end in enumerate(ends) if isinstance(at, str) and at <= end), len(ends))].append(item)
    return out


def worker_rows(tools: ToolsConfig, call_id: str) -> dict:
    """{"state", "items", "engine"}: the call's rows from the worker's audit files and verified chain, oldest first. Blocking:
    run off the event loop. A chain that fails its check or cannot be read shows none of its rows, and says so.
    shortcut: re-reads the file tails and verifies the whole chain per read, as the turns panel does; upgrade with an index
    by call id when the trail grows."""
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
              "tool": res[5:] if isinstance(res, str) and res.startswith("tool:") and res != "tool:*" else None}
             for res, r in mine if r.get("action") in WORKER_ACTIONS]
    if len(items) > WORKER_MAX and state == "ok":
        state = "truncated"
    return {"state": state, "items": items[:WORKER_MAX], "engine": engine}


def assemble(call_id: str, src: dict) -> dict:
    """The drawer's answer from {"call": call detail, "decisions": decision rows or None, "worker": worker_rows(),
    "cost": cost report or None}."""
    call, found, worker = src["call"], src["decisions"], src["worker"]
    answers = [t for t in call.get("transcript") or [] if t.get("who") == "agent" and t.get("final", True) is not False
               and type(t.get("seq")) is int and isinstance(t.get("at"), str)]
    ends = [t["at"] for t in answers]
    rows = [r for r in (found or {}).get("items") or [] if isinstance(r, dict) and r.get("action") in EXPLAIN_ACTIONS]
    by_turn, steps, done = _group(rows, ends), _group(call.get("path") or [], ends), _group(worker["items"], ends)
    timings = {t.get("seq"): t for t in call.get("turns") or []}
    grounding = {g.get("seq"): {k: g.get(k) for k in ("status", "gate_score", "sources", "checks")} for g in call.get("grounding") or []}
    turns, pin = [], None
    for i, group in enumerate(by_turn):
        seq = answers[i]["seq"] if i < len(answers) else None
        if seq is None and not group and not steps[i] and not done[i]:
            continue  # nothing after the last answer
        for r in group:
            # the agent keeps its prompt until a pinned row says otherwise; a join names the new agent's own pin, or none (a studio agent)
            pin = _pin(r) if (r["action"], r.get("outcome")) == ("joined", "allowed") else _pin(r) or pin
        turns.append({"seq": seq, "at": answers[i]["at"] if seq is not None else None, "prompt": pin, "steps": steps[i],
                      "decisions": group, "worker": done[i], "line": lines.line_id(answers[i].get("text")) if seq is not None else None,
                      "grounding": grounding.get(seq) if seq is not None else None,
                      "timing": timings.get(seq) if seq is not None else None})
    state = "unavailable" if found is None else "truncated" if found.get("truncated") is True else "ok"
    return CallExplain.model_validate({"call_id": call_id, "turns": turns, "decisions": state, "worker": worker["state"],
                                       "engine": worker["engine"], "memory": call.get("memory"), "cost": src["cost"]},
                                      context={"call_id": call_id}).model_dump()


def _cost(call_id: str) -> dict | None:
    try:
        return cost_api.call_report(call_id)
    except ApiError:
        return None  # the ledger is not configured or unreadable: the drawer shows the rest


def build_router(calls: CallsConfig, watcher: Watcher, tools: ToolsConfig = ToolsConfig()) -> APIRouter:
    r = APIRouter(prefix="/api")
    client = calls.client

    async def fetch(call_id: str) -> dict | None:
        call = await client.get_call(call_id)
        if call is None:
            return None
        decisions, worker, cost = await asyncio.gather(client.call_explain(call_id), asyncio.to_thread(worker_rows, tools, call_id),
                                                       asyncio.to_thread(_cost, call_id))
        return {"call": call, "decisions": decisions, "worker": worker, "cost": cost}

    @r.get("/calls/{call_id}/explain", response_model=CallExplain)
    async def call_explain(call_id: str, request: Request, who: Subject = Depends(require("calls.watch"))):
        """Per agent turn of one call: prompt pin, flow steps, decisions with reasons and guard rules, the worker's tool
        outcomes and faults, grounding, timings, and the flow engine that ran the call."""
        await watcher.trail_read(request, who, call_id)
        return await watcher.read(call_id, request, who, fetch, assemble)

    return r
