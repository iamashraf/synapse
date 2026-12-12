"""Fleet health: GET /api/health/fleet?days=N (cost.read: supervisor). Per day, agent and prompt version: calls, cost, first
audio p50/p95, and the share of calls with a refusal, a guard hit, a hand-off or a missed first-token deadline.

Three own stores: call-state's per call facts
(callstate/health_calls.py: audit counts, turn timings, attribution to the call's last pinned agent and version), the usage
file (cost_api: cost per call, budget breach = a call whose priced cost passes CALL_COST_BUDGET_USD) and the tools audit
rows `turn.model first_token_deadline`. Numbers, closed names and call ids only. A source that is off or down leaves its
columns null and says so in `evidence`, never a 500. call-state keeps the live calls and the newest 200 ended ones, so a
long window can cover fewer days than asked.
"""
import asyncio
import json
import logging
import math
from collections import defaultdict
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel

from synapse.usage import CALL_COST_BUDGET_USD

from .auth import Subject, require
from .callstate_client import CallStateDown
from .calls_api import CallsConfig
from .cost_api import CALL_ID
from .cost_api import _read as read_usage
from .errors import ApiError
from .tools_api import ToolsConfig, _chain_iter, tail_rows

CALLS_TIMEOUT = 5.0
WORST = 10
log = logging.getLogger("synapse.console")


class HealthRow(BaseModel):
    day: str
    agent: str | None  # null: the call has no audit row that names its prompt
    version: str | None
    calls: int
    turns: int
    cost_usd: float | None  # null: no call of the bucket has a usage line, or one is unpriced
    cost_calls: int
    budget_breaches: int
    first_audio_p50_s: float | None
    first_audio_p95_s: float | None
    refusal_rate: float
    guard_rate: float
    handoff_rate: float
    deadline_rate: float | None  # ... with a missed first-token deadline; null when the audit rows are not readable


class WorstTurn(BaseModel):
    call_id: str
    seq: int
    at: str
    day: str
    agent: str | None
    version: str | None
    first_audio_s: float


class Evidence(BaseModel):
    calls: str
    cost: str
    deadlines: str


class FleetHealth(BaseModel):
    days: int
    budget_usd: float
    evidence: Evidence
    rows: list[HealthRow]
    worst_turns: list[WorstTurn]


def _pct(xs: list[float], p: float) -> float | None:
    return sorted(xs)[max(0, math.ceil(p * len(xs)) - 1)] if xs else None


def _deadline_calls(cfg: ToolsConfig) -> tuple[set[str], str]:
    """Call ids with a first_token_deadline row, from the audit files and the verified chain. Blocking: run off the event loop."""
    if not cfg.audit_files and not cfg.audit_chain:
        return set(), "off"
    rows = list(tail_rows(cfg.audit_files))
    try:
        if cfg.audit_chain:
            rows += [r for _, r in _chain_iter(*cfg.audit_chain)]
    except ApiError:
        return set(), "unreadable"
    return {r["call_id"] for r in rows if r.get("action") == "turn.model" and r.get("reason") == "first_token_deadline"
            and isinstance(r.get("call_id"), str) and CALL_ID.fullmatch(r["call_id"])}, "ok"


def _cost_by_call() -> tuple[dict[str, float | None], str]:
    """call id -> priced total, None when any of its roles is unpriced."""
    try:
        rows = read_usage()
    except ApiError as e:
        return {}, "off" if e.code == "not_configured" else "unavailable"
    out: dict[str, float | None] = {}
    for (call, _, _), v in rows.items():
        prev = out.get(call, 0.0)
        out[call] = None if prev is None or v["cost_usd"] is None else prev + v["cost_usd"]
    return out, "ok"


def well_formed(c: object) -> bool:
    """A health-feed call that carries the fields the reports read; one odd row is dropped, never a 500 for the fleet."""
    return (isinstance(c, dict) and isinstance(c.get("call_id"), str) and CALL_ID.fullmatch(c["call_id"]) is not None
            and isinstance(c.get("day"), str) and {"agent", "version", "refused", "guard_flags", "handoffs"} <= c.keys()
            and isinstance(c.get("turns"), list)
            and all(isinstance(t, dict) and {"seq", "at"} <= t.keys() and (t.get("first_audio_s") is None or isinstance(t["first_audio_s"], (int, float)))
                    for t in c["turns"]))


def build_report(items: list[dict], costs: dict[str, float | None], deadlines: set[str] | None, days: int, evidence: Evidence) -> dict:
    first = (datetime.now(timezone.utc) - timedelta(days=days - 1)).date().isoformat()
    buckets: dict[tuple, list[dict]] = defaultdict(list)
    for c in items:
        if c["day"] >= first:
            buckets[(c["day"], c["agent"], c["version"])].append(c)
    rows, worst = [], []
    for (day, agent, version), cs in buckets.items():
        gaps = [t["first_audio_s"] for c in cs for t in c["turns"] if t["first_audio_s"] is not None]
        priced = [costs[c["call_id"]] for c in cs if c["call_id"] in costs]
        n = len(cs)

        def share(hit):
            return round(sum(map(bool, hit)) / n, 4)
        rows.append({"day": day, "agent": agent, "version": version, "calls": n, "turns": sum(len(c["turns"]) for c in cs),
                     "cost_usd": sum(priced) if priced and None not in priced else None, "cost_calls": len(priced),
                     "budget_breaches": sum(x is not None and x > CALL_COST_BUDGET_USD for x in priced),
                     "first_audio_p50_s": _pct(gaps, 0.5), "first_audio_p95_s": _pct(gaps, 0.95),
                     "refusal_rate": share(c["refused"] for c in cs), "guard_rate": share(c["guard_flags"] for c in cs),
                     "handoff_rate": share(c["handoffs"] for c in cs),
                     "deadline_rate": None if deadlines is None else share(c["call_id"] in deadlines for c in cs)})
        worst += [{"call_id": c["call_id"], "seq": t["seq"], "at": t["at"], "day": day, "agent": agent, "version": version,
                   "first_audio_s": t["first_audio_s"]} for c in cs for t in c["turns"] if t["first_audio_s"] is not None]
    rows.sort(key=lambda r: (r["agent"] or "", r["version"] or ""))
    rows.sort(key=lambda r: r["day"], reverse=True)
    worst.sort(key=lambda w: -w["first_audio_s"])
    return {"days": days, "budget_usd": CALL_COST_BUDGET_USD, "evidence": evidence, "rows": rows, "worst_turns": worst[:WORST]}


def build_router(cfg: ToolsConfig, calls: CallsConfig) -> APIRouter:
    r = APIRouter(prefix="/api")

    @r.get("/health/fleet", response_model=FleetHealth)
    async def fleet(days: int = Query(7, ge=1, le=90), who: Subject = Depends(require("cost.read"))):
        """`rows` are per call-start day, agent and prompt version. Rates are shares of that bucket's calls, 0 to 1."""
        items, calls_state = [], "off"
        if calls.client is not None:
            try:
                got = (await asyncio.wait_for(calls.client.health_calls(), CALLS_TIMEOUT))["items"]
                if not isinstance(got, list):
                    raise TypeError("items")
                items, calls_state = [c for c in got if well_formed(c)], "ok"
            except (CallStateDown, TimeoutError, TypeError, KeyError) as e:
                calls_state = "unavailable"
                log.warning(json.dumps({"event": "health_calls_unavailable", "error_type": type(e).__name__}))
        (costs, cost_state), (deadlines, deadline_state) = await asyncio.gather(
            asyncio.to_thread(_cost_by_call), asyncio.to_thread(_deadline_calls, cfg))
        ev = Evidence(calls=calls_state, cost=cost_state, deadlines=deadline_state)
        return build_report(items, costs, deadlines if deadline_state == "ok" else None, days, ev)

    return r
