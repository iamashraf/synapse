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
from synapse.callstate.transcript import turns

NONE = {"agent": None, "version": None, "refused": 0, "handoffs": 0, "guard_flags": 0}


def read_call_health(path: Path, calls: list[dict]) -> dict:
    """calls: the staff snapshots (Ctx.fresh_all). Newest first."""
    per: dict[str, dict] = {}
    for line in tail(path, TAIL_BYTES).splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue  # a write in flight
        cid = row.get("call_id") if isinstance(row, dict) else None
        if not (isinstance(cid, str) and _CALL_ID.fullmatch(cid)):
            continue
        c = per.setdefault(cid, dict(NONE))
        agent, version = row.get("prompt_id"), row.get("prompt_version")
        if isinstance(agent, str) and _NAME.fullmatch(agent) and isinstance(version, str) and _VERSION.fullmatch(version):
            c["agent"], c["version"] = agent, version
        c["refused"] += row.get("outcome") == "refused"
        c["handoffs"] += row.get("action") == "handoff" and row.get("outcome") == "allowed"
        c["guard_flags"] += row.get("action") == "guard_flag"
    return {"items": [{"call_id": call["id"], "day": datetime.fromtimestamp(call["created_at"], timezone.utc).date().isoformat(),
                       **per.get(call["id"], NONE),
                       "turns": [{"seq": t["seq"], "at": t["at"], "first_audio_s": t["first_audio_s"]} for t in turns(call.get("transcript") or [])]}
                      for call in sorted(calls, key=lambda c: c["created_at"], reverse=True)]}
