"""Alerts from the worker's audit trail: a call that hit the repeat limit (turn.loop) or its cost budget (turn.cost).

One alert per call and kind, for an hour after the newest row, with the count of rows behind it. Ids, codes and counts only.
They join call-state's own on /api/alerts. The files are read at most every TTL seconds.

shortcut: the trail's tail is re-read each TTL; push on the row when alerts get a push."""
import asyncio
import hashlib
import json
import logging
import re
import time
from datetime import datetime

from synapse.callstate.staff_monitor import AGENT as AGENT_NAME, _label
from synapse.versioned import iso_z

from .errors import ApiError
from .tools_api import ToolsConfig, _chain_iter, tail_rows

log = logging.getLogger("synapse.console")
TTL = 15.0
WINDOW_S = 3600.0
KINDS = {"turn.loop": "loop_limit", "turn.cost": "cost_limit"}
AGENT = re.compile(rf"agent:({AGENT_NAME.pattern})")
CALL = re.compile(r"[0-9a-f]{32}")
CODE = re.compile(r"[a-z_]{1,32}")


def _epoch(ts) -> float | None:
    try:
        return datetime.fromisoformat(str(ts).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def read(tools: ToolsConfig, now: float) -> list[dict]:
    """The alerts from the trail's rows in the last hour. Blocking: run off the event loop. An unreadable chain adds none of its rows."""
    rows = [(r.get("resource"), r) for r in tail_rows(tools.audit_files)]
    try:
        if tools.audit_chain:
            rows += list(_chain_iter(*tools.audit_chain))
    except ApiError as e:
        log.warning(json.dumps({"event": "worker_alerts_chain_unreadable", "code": e.code}))
    found: dict[tuple[str, str], dict] = {}
    for res, r in rows:
        kind, at = KINDS.get(r.get("action")), _epoch(r.get("ts"))
        if r.get("actor") != "worker" or kind is None or at is None or now - at > WINDOW_S or not CALL.fullmatch(str(r.get("call_id"))):
            continue
        a = found.setdefault((r["call_id"], kind), {"count": 0, "at": 0.0})
        a["count"] += 1
        if at >= a["at"]:
            reason = r.get("reason")
            a.update(at=at, reason=reason if CODE.fullmatch(str(reason)) else kind,
                     agent=m.group(1) if isinstance(res, str) and (m := AGENT.fullmatch(res)) else None)
    return [{"id": hashlib.sha256(f"{call}.{kind}".encode()).hexdigest()[:32], "kind": kind, "call_id": call, "caller_label": _label(call),
             "line": None, "detail_code": a["reason"], "raised_at": iso_z(a["at"]), "waited_seconds": None, "count": a["count"],
             **({"agent": a["agent"]} if a["agent"] else {})} for (call, kind), a in sorted(found.items(), key=lambda kv: -kv[1]["at"])]


class WorkerAlerts:
    def __init__(self, tools: ToolsConfig, clock=time.time):
        self.tools, self.clock = tools, clock
        self._at, self._alerts = float("-inf"), []

    async def alerts(self) -> list[dict]:
        now = self.clock()
        if now - self._at >= TTL and (self.tools.audit_files or self.tools.audit_chain):
            self._at = now
            self._alerts = await asyncio.to_thread(read, self.tools, now)
        return self._alerts
