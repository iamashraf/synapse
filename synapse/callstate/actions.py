"""A call's card acts from call-state's own audit file, cut down to time, act and outcome. No ids, reasons or agents leave."""
import json
import re
from datetime import datetime, timezone
from pathlib import Path

ACTION_RE = re.compile(r"[A-Za-z][A-Za-z0-9_.:-]{0,63}")  # any tool or act name: runtime-built tools are not a closed list
OUTCOMES = {"allowed": "done", "refused": "refused"}


def _utc_z(ts) -> str | None:
    try:
        t = datetime.fromisoformat(ts)
    except (TypeError, ValueError):
        return None
    return (t if t.tzinfo else t.replace(tzinfo=timezone.utc)).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def read_actions(path: Path, call_id: str, limit: int = 100) -> dict:
    from synapse.callstate.refusals import REFUSAL_ACTIONS  # lazy: refusals imports this module
    items, truncated = [], False
    try:
        # shortcut: scans the whole AUDIT_LOG per read (about 336 KB live), upgrade to a per-call index past a few MB
        with Path(path).open() as f:
            for line in f:
                try:
                    row = json.loads(line)
                except ValueError:
                    continue  # a write in flight
                if not isinstance(row, dict) or row.get("call_id") != call_id or not ACTION_RE.fullmatch(str(row.get("action"))) \
                        or row["action"] in REFUSAL_ACTIONS or row.get("outcome") not in OUTCOMES:
                    continue
                if len(items) == limit:
                    truncated = True
                    break
                items.append({"at": _utc_z(row.get("ts")), "action": row["action"], "outcome": OUTCOMES[row["outcome"]]})
    except FileNotFoundError:
        pass
    return {"items": items, "truncated": truncated}
