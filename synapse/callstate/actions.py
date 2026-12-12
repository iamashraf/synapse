"""A call's card acts from call-state's own audit file, cut down to time, act and outcome (and the tool of a runtime tool write). No ids, reasons or agents leave."""
import json
import re
from datetime import datetime, timezone
from pathlib import Path

ACTION_RE = re.compile(r"[A-Za-z][A-Za-z0-9_.:-]{0,63}")  # any tool or act name: runtime-built tools are not a closed list
# real acts only: the six bank acts and the runtime tools' write/confirm rows (the tool is named in the row's reason). Reads and system rows stay out.
ACT_NAMES = frozenset({"request_freeze", "confirm_freeze", "freeze_card", "request_order_card", "confirm_order_card", "order_card", "tool.write", "tool.confirm"})
TOOL_ACTS = ("tool.write", "tool.confirm")
OUTCOMES = {"allowed": "done", "refused": "refused"}


def _utc_z(ts) -> str | None:
    try:
        t = datetime.fromisoformat(ts)
    except (TypeError, ValueError):
        return None
    return (t if t.tzinfo else t.replace(tzinfo=timezone.utc)).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def read_actions(path: Path, call_id: str, limit: int = 100) -> dict:
    items, truncated = [], False
    try:
        # shortcut: scans the whole AUDIT_LOG per read (about 336 KB live), upgrade to a per-call index past a few MB
        with Path(path).open() as f:
            for line in f:
                try:
                    row = json.loads(line)
                except ValueError:
                    continue  # a write in flight
                if not isinstance(row, dict) or row.get("call_id") != call_id or row.get("action") not in ACT_NAMES \
                        or row.get("outcome") not in OUTCOMES:
                    continue
                if len(items) == limit:
                    truncated = True
                    break
                tool = row.get("reason") if row["action"] in TOOL_ACTS and row["outcome"] == "allowed" else None  # an allowed row's reason is the tool name
                items.append({"at": _utc_z(row.get("ts")), "action": row["action"], "outcome": OUTCOMES[row["outcome"]],
                              **({"tool": tool} if isinstance(tool, str) and ACTION_RE.fullmatch(tool) else {})})
    except FileNotFoundError:
        pass
    return {"items": items, "truncated": truncated}
