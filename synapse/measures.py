"""An agent's measures (the P in PEAS): the closed catalogue and the scorers over one agent version's calls. Pure.

A call is what call-state's health feed holds (callstate/health_calls.py): `agents` (what each agent version did on it),
`review_quality`, plus `errors` (when a tool failed or a loop was cut, from the worker's audit rows) added by the console."""
import math

WINDOW_DAYS = 7
MIN_CALLS = 20  # a target's default minimum; Target.min_calls sets its own
SUCCESS_QUALITY = 4  # the post-call reviewer's 1 to 5


def _share(hits: list) -> float | None:
    return sum(map(bool, hits)) / len(hits) if hits else None


def _mean(xs: list) -> float | None:
    return sum(xs) / len(xs) if xs else None


def p95(xs: list[float]) -> float | None:
    return sorted(xs)[math.ceil(0.95 * len(xs)) - 1] if xs else None


def _errored(c: dict, kind: str) -> bool:
    return any(k == kind for k, _ in c["errors"])


def succeeded(c: dict) -> bool | None:
    q = c.get("review_quality")
    return None if q is None else q >= SUCCESS_QUALITY


def _recovery(calls: list[tuple]) -> float | None:
    """Of calls with a tool error: no person was needed and an agent spoke again after it."""
    return _share([not any(a["escalated"] for a in c["agents"]) and any(t >= last[:19] for a in c["agents"] for t in a["ats"])
                   for c, _ in calls if (last := max((at for k, at in c["errors"] if k == "tool"), default=None))])


def _quality(calls: list[tuple]) -> float | None:
    n = sum(a["quality_n"] for _, a in calls)
    return sum(a["quality_ok"] for _, a in calls) / n if n else None


# id: (kind, "min" or "max", scorer over [(call, that call's entry for the version)])
CATALOGUE = {
    "task_success": ("judged", "min", lambda cs: _share([s for c, _ in cs if (s := succeeded(c)) is not None])),
    "output_quality": ("judged", "min", _quality),
    "tool_failure": ("code", "max", lambda cs: _share([_errored(c, "tool") for c, _ in cs])),
    "recovery_rate": ("code", "min", _recovery),
    "loop_rate": ("code", "max", lambda cs: _share([_errored(c, "loop") for c, _ in cs])),
    "human_escalation": ("code", "max", lambda cs: _share([a["escalated"] for _, a in cs])),
    "guardrail_violations": ("code", "max", lambda cs: _share([a["guard"] for _, a in cs])),
    "latency_p95": ("latency", "max", lambda cs: p95([s for _, a in cs for s in a["first_audio"]])),
    "tokens_per_call": ("cost", "max", lambda cs: _mean([a["tokens"] for _, a in cs if a["tokens"]])),
    "cost_per_call": ("cost", "max", lambda cs: _mean([a["cost_usd"] for _, a in cs if a["cost_usd"] is not None])),
}


def min_calls(targets: list[dict]) -> int:
    """The fewest calls any target is judged from (each sets its own, MIN_CALLS when unset)."""
    return min((t.get("min_calls", MIN_CALLS) for t in targets), default=MIN_CALLS)


def report(agent: str, calls: list[dict], targets: list[dict], costs: dict[str, float | None]) -> list[dict]:
    """One row per version of `agent` seen in `calls`. `costs`: the usage ledger's total per call, observers included."""
    versions: dict[str, list[tuple]] = {}
    for c in calls:
        for a in c.get("agents", []):
            if a["agent"] == agent and a["version"]:
                versions.setdefault(a["version"], []).append((c, a))
    want = {t["id"]: t for t in targets}
    out = []
    for version, cs in sorted(versions.items(), reverse=True):
        rows = []
        for mid, (kind, way, score) in CATALOGUE.items():
            value, t = score(cs), want.get(mid)
            least = (t or {}).get("min_calls", MIN_CALLS)
            missed = bool(t and value is not None and len(cs) >= least
                          and (value < t["target"] if way == "min" else value > t["target"]))
            rows.append({"id": mid, "kind": kind, "value": value, "target": t and t["target"],
                         "blocks": bool(t and t["blocks"]), "missed": missed, "min_calls": least, "enough": len(cs) >= least})
        won = [costs[c["call_id"]] for c, _ in cs if succeeded(c) and costs.get(c["call_id"]) is not None]
        out.append({"version": version, "calls": len(cs), "enough": len(cs) >= min_calls(targets),
                    "cost_per_success_usd": _mean(won), "measures": rows})
    return out
