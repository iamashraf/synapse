"""Per call, what the fleet Health page needs from call-state: the day, the acting agent and prompt version, refusal,
hand-off and guard counts from the audit file, and each timed turn's first-audio gap from the transcript.

Closed fields and numbers only: no customer ids, reasons, text or trace ids leave. A call is attributed to the agent and
version of its LAST pinned audit row (a call handed off between agents counts under the one that finished it); a call
with no pinned row has agent and version null. Same 4 MB audit tail as prompt_usage, so older calls drop out."""
import json
from datetime import datetime, timezone
from pathlib import Path

from synapse.callstate.prompt_usage import _CALL_ID, _NAME, _VERSION, TAIL_BYTES
from synapse.callstate.refusals import tail
from synapse.callstate.transcript import TOKEN_KEYS, turns

NONE = {"agent": None, "version": None, "refused": 0, "handoffs": 0, "guard_flags": 0}


def _agents(lines: list[dict], rows: list[dict], quality: dict[int, str]) -> list[dict]:
    """What each agent version did on one call, from the version stamp on every agent line (transcript.actor_of).
    A guard flag or escalation goes to the version its audit row names, else to whoever spoke last before it."""
    per: dict[tuple, dict] = {}
    spoke: list[tuple[str, tuple]] = []
    for l in lines:
        if l.get("who") != "agent" or not (by := l.get("by")):
            continue
        key = (by["agent"], by.get("version"))
        a = per.setdefault(key, {"agent": key[0], "version": key[1], "ats": [], "first_audio": [], "tokens": 0,
                                 "cost_usd": None, "quality_ok": 0, "quality_n": 0, "guard": False, "escalated": False})
        spoke.append((l["at"][:19], key))
        a["ats"].append(l["at"][:19])
        t = l.get("timings") or {}
        if t.get("first_audio_s") is not None:
            a["first_audio"].append(t["first_audio_s"])
        a["tokens"] += sum(t.get(k) or 0 for k in TOKEN_KEYS)
        if t.get("cost_usd") is not None:
            a["cost_usd"] = (a["cost_usd"] or 0) + t["cost_usd"]
        if q := quality.get(l.get("seq")):
            a["quality_n"] += 1
            a["quality_ok"] += q == "ok"
    for row in rows:
        flag = "guard" if row.get("action") == "guard_flag" else "escalated" if (
            row.get("action") == "escalation.raise" and row.get("outcome") != "refused"
            and row.get("reason") != "escalation limit") else None
        if flag and spoke:
            key = (row.get("prompt_id"), row.get("prompt_version"))
            if key not in per:
                at = str(row.get("ts"))[:19]
                key = next((k for t, k in reversed(spoke) if t <= at), spoke[0][1])
            per[key][flag] = True
    return list(per.values())


def read_call_health(path: Path, calls: list[dict], observed=lambda cid: ({}, None)) -> dict:
    """calls: the staff snapshots (Ctx.fresh_all). Newest first. observed(call_id): the quality signal per line seq and
    the post-call review's quality."""
    per: dict[str, dict] = {}
    audit: dict[str, list[dict]] = {}
    for line in tail(path, TAIL_BYTES).splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue  # a write in flight
        cid = row.get("call_id") if isinstance(row, dict) else None
        if not (isinstance(cid, str) and _CALL_ID.fullmatch(cid)):
            continue
        c = per.setdefault(cid, dict(NONE))
        audit.setdefault(cid, []).append(row)
        agent, version = row.get("prompt_id"), row.get("prompt_version")
        if isinstance(agent, str) and _NAME.fullmatch(agent) and isinstance(version, str) and _VERSION.fullmatch(version):
            c["agent"], c["version"] = agent, version
        c["refused"] += row.get("outcome") == "refused"
        c["handoffs"] += row.get("action") == "handoff" and row.get("outcome") == "allowed"
        c["guard_flags"] += row.get("action") == "guard_flag"
    items = []
    for call in sorted(calls, key=lambda c: c["created_at"], reverse=True):
        cid, lines = call["id"], call.get("transcript") or []
        quality, review = observed(cid)
        items.append({"call_id": cid, "day": datetime.fromtimestamp(call["created_at"], timezone.utc).date().isoformat(),
                      **per.get(cid, NONE), "agents": _agents(lines, audit.get(cid, []), quality), "review_quality": review,
                      "turns": [{"seq": t["seq"], "at": t["at"], "first_audio_s": t["first_audio_s"]} for t in turns(lines)]})
    return {"items": items}
