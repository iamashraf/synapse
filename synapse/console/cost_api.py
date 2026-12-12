"""LLM cost per role: GET /api/calls/{id}/cost (calls.watch) and GET /api/cost?days=N (cost.read: supervisor), with a per-day split.
`hit_rate` is the prompt-cache share of a role's input tokens (synapse.usage.hit_rate), over the same rows as its cost.

Reads the usage_summary lines the workers append to USAGE_SUMMARY_FILE (synapse.usage.log_usage_summary). Only counts and
USD leave: each field is picked by name, so call text in a line can never reach a response. A role is counted once per
(call_id, role, service): the agent worker and the control service each log their own roles, and a repeated line is the same fact.
A role with no price shows cost_usd null and priced false ("unpriced"), never 0.
"""
import json
import os
import re
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel

from synapse.ids import HEX32 as CALL_ID
from synapse.usage import hit_rate

from . import masking
from .auth import Subject, require
from .errors import ApiError
from .masking import safe

ROLES = ("voice", "summariser", "observer", "supervisor", "eval.judge", "builder")  # the known order; any other safe name follows, A to Z
ROLE_NAME = re.compile(r"[a-z][a-z0-9._-]{0,39}")
Role = safe(ROLE_NAME.pattern, mask=True)
MAX_BYTES = 16 * 1024 * 1024
COUNTS = ("requests", "input", "cache_read", "cache_creation", "output")


class RoleCost(BaseModel):
    role: Role
    requests: int
    input: int
    cache_read: int
    cache_creation: int
    output: int
    cost_usd: float | None
    priced: bool
    calls: int
    hit_rate: float


class CostReport(BaseModel):
    roles: list[RoleCost]
    total_usd: float | None
    unpriced: bool


class DayCost(CostReport):
    day: str


class FleetCost(CostReport):
    by_day: list[DayCost]


class CallCost(CostReport):
    call_id: str


def _num(v) -> int:
    return v if type(v) is int and v >= 0 else 0


def _read() -> dict[tuple[str, str, str], dict]:
    """(call_id, role, service) -> the latest row."""
    path = os.environ.get("USAGE_SUMMARY_FILE")
    if not path:
        raise ApiError(503, "not_configured", "Cost data is not configured on this server.")
    lines: list[str] = []
    for p in (path + ".1", path):  # the writer rotates to .1 past its size cap: older lines first, so the latest row wins
        try:
            with open(p, "rb") as f:
                size = f.seek(0, os.SEEK_END)
                f.seek(max(0, size - MAX_BYTES))
                raw = f.read(MAX_BYTES).decode("utf-8", "replace").splitlines()
            lines += raw[1:] if size > MAX_BYTES else raw
        except FileNotFoundError:
            continue
        except OSError:
            raise ApiError(503, "dependency_down", "Cost data is not available right now.") from None
    out: dict[tuple[str, str, str], dict] = {}
    for line in lines:
        try:
            d = json.loads(line)
            if d["event"] != "usage_summary" or not isinstance(d["agents"], dict):
                continue
            call, service, at = d["call_id"], d["service"], datetime.strptime(d["at"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
            for role, u in d["agents"].items():
                if isinstance(role, str) and ROLE_NAME.fullmatch(role) and CALL_ID.fullmatch(call) and isinstance(service, str):
                    cost = u.get("cost_usd")
                    out[(call, role, service)] = {"at": at, **{k: _num(u.get(k)) for k in COUNTS},
                                                 "cost_usd": float(cost) if type(cost) in (int, float) else None}
        except (ValueError, KeyError, TypeError, AttributeError):
            continue  # a torn or foreign line is skipped, never a 500
    return out


def _report(rows: list[tuple[str, dict]]) -> dict:
    """rows: (role, row). Totals per role; a role with any unpriced row has cost_usd null."""
    roles: dict[str, dict] = {}
    for role, r in rows:
        t = roles.setdefault(role, {"role": role, **{k: 0 for k in COUNTS}, "cost_usd": 0.0, "priced": True, "calls": set()})
        for k in COUNTS:
            t[k] += r[k]
        if r["cost_usd"] is None:
            t["priced"], t["cost_usd"] = False, None
        elif t["priced"]:
            t["cost_usd"] += r["cost_usd"]
        t["calls"].add(r["call"])
    items = [RoleCost(**{**t, "calls": len(t["calls"]), "hit_rate": hit_rate(t["input"], t["cache_read"], t["cache_creation"])}) for t in sorted(roles.values(), key=lambda t: (ROLES.index(t["role"]) if t["role"] in ROLES else len(ROLES), t["role"]))]
    unpriced = any(not i.priced for i in items)
    return {"roles": items, "total_usd": None if unpriced else sum(i.cost_usd for i in items), "unpriced": unpriced}


def call_report(call_id: str) -> dict:
    """One call's cost by role (also the Explain drawer's cost section). ApiError 503 when the file is not set or unreadable."""
    return _report([(k[1], {**v, "call": k[0]}) for k, v in _read().items() if k[0] == call_id])


def build_router() -> APIRouter:
    r = APIRouter(prefix="/api")

    @r.get("/calls/{call_id}/cost", response_model=CallCost)
    def call_cost(call_id: str, who: Subject = Depends(require("calls.watch"))):
        if not CALL_ID.fullmatch(call_id):
            raise ApiError(404, "not_found", "Nothing was found here.")
        return {"call_id": call_id, **call_report(call_id)}

    @r.get("/cost", response_model=FleetCost)
    def cost(days: int = Query(7, ge=1, le=90), who: Subject = Depends(require("cost.read"))):
        since = datetime.now(timezone.utc) - timedelta(days=days)
        rows = [(k[1], {**v, "call": k[0]}) for k, v in _read().items() if v["at"] >= since]

        def day(x):
            return x[1]["at"].date().isoformat()
        return {**_report(rows), "by_day": [{"day": d, **_report([x for x in rows if day(x) == d])} for d in sorted({day(x) for x in rows})]}

    return r
