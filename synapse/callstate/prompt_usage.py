"""Per prompt version, what call-state's own audit file says about the calls it served, plus the version this image's
registry makes active (what the running agents load, since they share the image).

Rows carry prompt_id/prompt_version only when a worker wrote them (the acting agent's pin, app.py audit). Counts are
closed fields: calls, refused rows, hand-offs, guard flags, calls a person handled, end reasons; up to EXAMPLES call ids
of calls with a refusal, a guard flag or a person, newest last. No customer ids, reasons, text or trace ids leave."""
import json
import re
from collections.abc import Callable
from pathlib import Path

from synapse.callstate.store import END_REASONS
from synapse.prompts.registry import prompt_pin

TAIL_BYTES = 4_000_000  # shortcut: the newest 4 MB of AUDIT_LOG only; older calls drop out of the counts. Upgrade: a per-version index
EXAMPLES = 5
_CALL_ID = re.compile(r"[0-9a-f]{32}")
_NAME = re.compile(r"[a-z][a-z_]{0,31}")
_VERSION = re.compile(r"v[0-9]{3}")


def _tail(path: Path) -> bytes:
    try:
        with Path(path).open("rb") as f:
            start = max(0, f.seek(0, 2) - TAIL_BYTES)
            f.seek(max(0, start - 1))
            data = f.read()
    except FileNotFoundError:
        return b""
    return data.partition(b"\n")[2] if start else data  # read one byte early, so only a cut line is dropped


def running(prompts_root: Path) -> dict[str, str]:
    """agent -> the active version in this image's registry (no hash check: a pin reports, the loaders enforce)."""
    try:
        names = json.loads((prompts_root / "registry.json").read_bytes())["agents"]
    except (OSError, ValueError, KeyError, TypeError):
        return {}
    out = {}
    for agent in names if isinstance(names, dict) else ():
        if isinstance(agent, str) and _NAME.fullmatch(agent) and (pin := prompt_pin(agent, prompts_root)):
            out[agent] = pin["prompt_version"]
    return out


def read_prompt_usage(path: Path, prompts_root: Path, ended_reason: Callable[[str], str | None],
                      handled: Callable[[str], bool], call_id: str | None = None) -> dict:
    """call_id: only that call's rows (the call page's "Prompts used")."""
    per: dict[tuple[str, str], dict] = {}
    for line in _tail(path).splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue  # a write in flight
        if not isinstance(row, dict):
            continue
        agent, version, cid = row.get("prompt_id"), row.get("prompt_version"), row.get("call_id")
        if not (isinstance(agent, str) and _NAME.fullmatch(agent) and isinstance(version, str) and _VERSION.fullmatch(version)
                and isinstance(cid, str) and _CALL_ID.fullmatch(cid)) or call_id not in (None, cid):
            continue
        v = per.setdefault((agent, version), {"calls": {}, "refused": 0, "handoffs": 0, "guard_flags": 0})
        marks = v["calls"].setdefault(cid, set())
        if row.get("outcome") == "refused":
            v["refused"] += 1
            marks.add("refused")
        if row.get("action") == "handoff" and row.get("outcome") == "allowed":
            v["handoffs"] += 1
        if row.get("action") == "guard_flag":
            v["guard_flags"] += 1
            marks.add("guard")
    items = []
    for (agent, version), v in sorted(per.items()):
        ended = {"hangup": 0, "closed": 0, "expired": 0}
        person, examples = 0, []
        for cid, marks in v["calls"].items():
            if (r := ended_reason(cid)) in END_REASONS:  # the panel's three counts: the caller, timed out, every other end
                ended["hangup" if END_REASONS[r] == "caller" else r if r == "expired" else "closed"] += 1
            if handled(cid):
                person += 1
                marks.add("person")
            if marks:
                examples.append({"call_id": cid, "marks": sorted(marks)})
        items.append({"agent": agent, "version": version, "calls": len(v["calls"]), "refused": v["refused"],
                      "handoffs": v["handoffs"], "guard_flags": v["guard_flags"], "to_person": person, "ended": ended,
                      "examples": examples[-EXAMPLES:], "call_ids": list(v["calls"])[-200:]})
    return {"running": running(prompts_root), "items": items}
