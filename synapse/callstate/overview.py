"""One call's row on the live wall, read from what the call story reads (observer signals, the interventions that landed, the
post-call review), so the wall and the story never disagree: the agents in order, the caller's mood per caller line, the
worst finding per watcher, the intervention counts, and the reviewer's score and one-sentence gist."""
import json

from synapse.versioned import iso_z

from . import store

# each watcher's values, calm first; a value above the first is raised (the story page's RAISED set)
RANK = {"guard": ("none", "low", "medium", "high"), "sentiment": ("calm", "frustrated", "angry", "distressed"),
        "quality": ("ok", "weak")}
KINDS = ("coach", "flag", "lock")


def build(call: dict, signals: list[dict], interventions: list[tuple], review: tuple | None, handled: bool) -> dict:
    """`signals` oldest first (store.signal_history); `interventions` (kind, at) oldest first; `review` (status, data json)."""
    newest: dict[tuple[str, int], dict] = {}  # a line judged again: its newest reading counts, as on the story page
    for s in signals:
        if s.get("value") in RANK.get(s.get("name"), ()) and type(s.get("turn")) is int:
            newest[(s["name"], s["turn"])] = s
    worst: dict[str, dict] = {}
    for (name, _), s in sorted(newest.items(), key=lambda kv: kv[1]["seq"]):
        rank = RANK[name].index(s["value"])
        if rank > 0 and rank >= RANK[name].index(worst.get(name, {"value": RANK[name][0]})["value"]):
            worst[name] = {"value": s["value"], "at": s.get("at")}
    raised = [s for (name, _), s in newest.items() if RANK[name].index(s["value"]) > 0]
    note = max(raised, key=lambda s: s["seq"], default=None)
    agents: list[str] = []
    for line in call.get("transcript") or []:
        agent = (line.get("by") or {}).get("agent") if line.get("who") == "agent" else None
        if isinstance(agent, str) and agent and agents[-1:] != [agent]:
            agents.append(agent)
    flags = [at for kind, at in interventions if kind == "flag"]
    status, data = review if review is not None else (None, "{}")
    body = json.loads(data) if status == "ok" else {}
    return {
        "agents": agents[-8:],
        "person": handled or any(line.get("who") == "person" for line in call.get("transcript") or []),
        "mood": [s["value"] for (name, _), s in sorted(newest.items(), key=lambda kv: kv[0][1]) if name == "sentiment"][-24:],
        "worst": worst,
        "note": None if note is None else {"watcher": note["name"], "value": note["value"], "reason": note.get("reason", "")},
        "interventions": {k: sum(kind == k for kind, _ in interventions) for k in KINDS},
        "flagged_at": iso_z(flags[0]) if flags else None,
        "score": body.get("quality"),
        "summary": body.get("summary") or None,
    }


def read(conn, call: dict, handled: bool) -> dict:
    """build() from the call's rows. Blocking: the caller holds the app lock over the shared connection."""
    cid = call["id"]
    ivs = conn.execute("SELECT kind, at FROM hitl_interventions WHERE call_id=? ORDER BY id", (cid,)).fetchall()
    review = conn.execute("SELECT status, data FROM observer_reviews WHERE call_id=?", (cid,)).fetchone()
    return build(call, store.signal_history(conn, cid), [tuple(r) for r in ivs], tuple(review) if review else None, handled)
