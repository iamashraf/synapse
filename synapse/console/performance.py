"""One agent's measures per version, over the last WINDOW_DAYS: call-state's per call facts, the worker's tool audit rows
(only the console reads that chain), the usage ledger and the staff scorecards. Numbers and closed names only.

shortcut: scored on read over what call-state keeps (live calls and the newest 200 ended ones), no facts table; store
rows per call when a version needs a longer history. A tool error or cut loop counts for every version on the call."""
import asyncio
import json
import logging
from datetime import datetime, timedelta, timezone
from pathlib import Path

from pydantic import BaseModel

from synapse import measures

from .calls_api import CallsConfig
from .callstate_client import CallStateDown
from .errors import ApiError
from .health_api import CALLS_TIMEOUT, _cost_by_call, well_formed
from .store import tx
from .tools_api import ToolsConfig, _chain_iter, tail_rows

log = logging.getLogger("synapse.console")
REVIEWED_CALLS = 5  # the newest weak calls whose review is read for one proposal
MAX_FINDINGS = 20  # the studio's cap on one request


class MeasureRow(BaseModel):
    id: str
    kind: str  # judged (advisory), code, latency, cost
    value: float | None  # null: nothing to score it from
    target: float | None
    blocks: bool
    missed: bool
    min_calls: int  # calls this target is judged from
    enough: bool


class VersionPerformance(BaseModel):
    version: str
    calls: int
    enough: bool  # calls reach the smallest target minimum
    cost_per_success_usd: float | None
    measures: list[MeasureRow]


class JudgeAgreement(BaseModel):
    """Advisory: the reviewer's pass or fail against the staff scorecard's, on calls that have both."""
    agree: int
    n: int


class Performance(BaseModel):
    agent: str
    live: str | None
    window_days: int
    min_calls: int
    versions: list[VersionPerformance]
    judge: JudgeAgreement


def _errors(cfg: ToolsConfig) -> dict[str, list[tuple[str, str]]]:
    """call id -> [(tool or loop, time)] from the worker's audit rows. Blocking: run off the event loop."""
    rows = list(tail_rows(cfg.audit_files))
    if cfg.audit_chain:
        rows += [r for _, r in _chain_iter(*cfg.audit_chain)]
    out: dict[str, list[tuple[str, str]]] = {}
    for r in rows:
        kind = ("loop" if r.get("action") == "turn.loop" else
                "tool" if r.get("action") == "tools.call" and r.get("outcome") == "error" else None)
        if kind:
            out.setdefault(str(r.get("call_id")), []).append((kind, str(r.get("ts"))))
    return out


def _agreement(db: Path, calls: list[dict]) -> dict:
    reviewed = {c["call_id"]: measures.succeeded(c) for c in calls if measures.succeeded(c) is not None}
    with tx(db) as c:
        cards = c.execute("SELECT call_id, scorecard FROM review_scores").fetchall()
    pairs = [(reviewed[cid], all(i.get("score") != "no" for i in json.loads(card))) for cid, card in cards if cid in reviewed]
    return {"agree": sum(a == b for a, b in pairs), "n": len(pairs)}


class Reader:
    def __init__(self, calls: CallsConfig, tools: ToolsConfig, db: Path):
        self.calls, self.tools, self.db = calls, tools, db

    async def calls_for(self, agent: str) -> list[dict]:
        """The window's calls `agent` spoke on, with their tool errors. Raises 503 when the facts cannot be read: a release
        check must not pass on missing evidence."""
        try:
            if self.calls.client is None:
                items = []
            else:
                items = (await asyncio.wait_for(self.calls.client.health_calls(), CALLS_TIMEOUT))["items"]
            errors = await asyncio.to_thread(_errors, self.tools)
        except (CallStateDown, TimeoutError, KeyError, TypeError, ApiError) as e:
            log.warning(json.dumps({"event": "performance_unavailable", "error_type": type(e).__name__}))
            raise ApiError(503, "dependency_down", "The call records cannot be read right now.") from None
        first = (datetime.now(timezone.utc) - timedelta(days=measures.WINDOW_DAYS - 1)).date().isoformat()
        return [{**c, "errors": errors.get(c["call_id"], [])} for c in items
                if well_formed(c) and c["day"] >= first and any(isinstance(a, dict) and a.get("agent") == agent for a in c.get("agents") or [])]

    async def __call__(self, agent: str, targets: list[dict]) -> dict:
        calls = await self.calls_for(agent)
        costs, _ = await asyncio.to_thread(_cost_by_call)
        return {"agent": agent, "window_days": measures.WINDOW_DAYS, "min_calls": measures.min_calls(targets),
                "versions": measures.report(agent, calls, targets, costs),
                "judge": await asyncio.to_thread(_agreement, self.db, calls)}

    async def review(self, call_id: str) -> dict | None:
        """One ended call's post-call review (call-state masks its text on write); None when it cannot be read."""
        try:
            found = await asyncio.wait_for(self.calls.client.call_explain(call_id), CALLS_TIMEOUT)
        except (CallStateDown, TimeoutError, AttributeError, ApiError) as e:
            log.warning(json.dumps({"event": "review_unavailable", "error_type": type(e).__name__}))
            return None
        review = ((found or {}).get("observers") or {}).get("review")
        return review if isinstance(review, dict) and review.get("status") == "ok" else None

    async def findings(self, agent: str, live: str, targets: list[dict]) -> list[str]:
        """What the improvement loop is told about the live version: each missed target, and what the post-call reviewer
        found on its newest weak calls (quality under measures.SUCCESS_QUALITY). Text only from call-state's masked review."""
        seen = (await self(agent, targets))["versions"]
        out = [f"Measure {m['id']} missed: {m['value']:.3g} against target {m['target']:g} over {x['calls']} calls."
               for x in seen if x["version"] == live for m in x["measures"] if m["missed"]]
        weak = [c for c in await self.calls_for(agent) if measures.succeeded(c) is False
                and any(a["agent"] == agent and a["version"] == live for a in c.get("agents", []))]
        for c in weak[:REVIEWED_CALLS]:  # newest first
            if (r := await self.review(c["call_id"])) is None:
                continue
            said = [*(r.get("went_badly") or []), *(q.get("about", "") for q in r.get("questions") or [])] or [r.get("summary") or ""]
            text = "; ".join(t for t in said if t)
            if text:
                out.append(f"Reviewer, quality {r.get('quality')} ({r.get('quality_by') or 'no reason'}): {text}"[:400])
        return out[:MAX_FINDINGS]
