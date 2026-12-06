"""Refused verification and hand-off attempts, tools the worker refused, and the guard's lock, from call-state's own audit file, cut down to time, act and
outcome (plus the last 6 characters of the call id across calls). No customer ids, reasons, trace ids, agents, steps or caller text leave."""
import json
import re
from pathlib import Path

from synapse.callstate.actions import _utc_z

REFUSAL_ACTIONS = ("chat_verify_start", "otp_verify", "dob_verify", "verify", "voice_verify", "handoff", "tool_refused", "guard_lock")
GUARD_LOCK = ("guard_flag", "allowed", "guard lock engaged")  # the one row app.py's guard_flag writes when it locks a call: read as guard_lock
TAIL_BYTES = 2_000_000
_CALL_ID = re.compile(r"[0-9a-f]{32}")


def _name(row) -> str | None:
    """The name a row leaves as, or None when it is not a refusal: the guard's lock row, or a refused attempt (never a raw guard_lock)."""
    if not isinstance(row, dict):
        return None
    if (row.get("action"), row.get("outcome"), row.get("reason")) == GUARD_LOCK:
        return "guard_lock"
    a = row.get("action")
    return a if a in REFUSAL_ACTIONS and a != "guard_lock" and row.get("outcome") == "refused" else None


def read_call_refusals(path: Path, call_id: str, limit: int = 100) -> dict:
    items, truncated = [], False
    try:
        # shortcut: scans the whole AUDIT_LOG per read (about 336 KB live), upgrade to a per-call index past a few MB
        with Path(path).open() as f:
            for line in f:
                try:
                    row = json.loads(line)
                except ValueError:
                    continue  # a write in flight
                if (name := _name(row)) is None or row.get("call_id") != call_id:
                    continue
                if len(items) == limit:
                    truncated = True
                    break
                items.append({"at": _utc_z(row.get("ts")), "action": name, "outcome": "refused"})
    except FileNotFoundError:
        pass
    return {"items": items, "truncated": truncated}


def tail(path: Path, size: int) -> bytes:
    """The last `size` bytes of the file (b"" when it is absent), less the one line the cut went through."""
    try:
        with Path(path).open("rb") as f:
            start = max(0, f.seek(0, 2) - size)
            f.seek(max(0, start - 1))
            data = f.read()
    except FileNotFoundError:
        return b""
    return data.partition(b"\n")[2] if start else data  # read one byte early, so only a cut line is dropped


def read_refusals(path: Path, limit: int) -> dict:
    items = []
    for line in reversed(tail(path, TAIL_BYTES).splitlines()):
        try:
            row = json.loads(line)
        except ValueError:
            continue
        cid = row.get("call_id") if isinstance(row, dict) else None
        if (name := _name(row)) is None or not isinstance(cid, str) or not _CALL_ID.fullmatch(cid):
            continue
        items.append({"at": _utc_z(row.get("ts")), "call_ref": cid[-6:], "action": name, "outcome": "refused"})
        if len(items) == limit:
            break
    return {"items": items}
