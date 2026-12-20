"""Read-only view of the stack for the recovery gate: podman state plus Prometheus numbers, shaped as the /v1/health body."""
import json
import math
import re
import subprocess
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Protocol
from urllib.parse import quote

from scripts.perf.sampler import swap_gb

from synapse.recovery.policy import ALLOWED, MIN_BROKEN_S, PolicyState, Snapshot, is_broken

# watcher sidecars match the pattern but are not stack services.
CONTAINER = re.compile(r"^synapse-(?!watcher-)([a-z-]+)-1$")
PROMETHEUS = "synapse-prometheus-1"
PROM_API = "http://localhost:9090/api/v1/"
ERROR_SHARE_QUERY = (
    'sum by (job) (increase(http_server_request_duration_seconds_count{http_response_status_code=~"5.."}[1m]))'
    " / sum by (job) (increase(http_server_request_duration_seconds_count[1m]))")
P95_MS_QUERY = "1000 * histogram_quantile(0.95, sum by (job, le) (rate(http_server_request_duration_seconds_bucket[1m])))"
TIMEOUT_S = 10.0


class Runner(Protocol):
    # `err`, when given, receives the last non-empty stderr line; only the gate's stack calls pass it.
    def run(self, argv: list[str], timeout: float, env=None, pass_fds=(), err: list[str] | None = None) -> tuple[int, str]: ...


def _run(runner: Runner, argv: list[str]) -> str | None:
    try:
        code, out = runner.run(argv, TIMEOUT_S)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return out if code == 0 else None


def _json(text: str | None):
    try:
        return json.loads(text) if text else None
    except ValueError:
        return None


def _container(name: str) -> str:
    return f"synapse-{name}-1"


_STATES = {"running": "running", "paused": "paused", "exited": "exited", "stopped": "exited", "dead": "exited",
           "created": "starting", "configured": "starting", "initialized": "starting", "restarting": "starting",
           "stopping": "starting", "removing": "starting"}


def _state(status: str) -> str:
    # An unrecognised word is unknown, never broken: the gate must not recreate on a state it cannot read.
    return _STATES.get(status, "unknown")


def _unknown() -> dict:
    return {"state": "unknown", "health": "none", "restart_count": 0, "posture": None}


def posture_of(c: dict) -> dict | None:
    """What the recreate must preserve, without a single value: env names, mount paths, network mode, image id."""
    try:
        env = sorted(e.split("=", 1)[0] for e in c["Config"]["Env"])
        mounts = sorted(f"{m['Source']}:{m['Destination']}" for m in c.get("Mounts") or [])
    except (KeyError, TypeError, AttributeError):
        return None
    return {"env": env, "mounts": mounts, "network": str((c.get("HostConfig") or {}).get("NetworkMode", "")),
            "image": str(c.get("Image", ""))}


def _rows(runner: Runner) -> dict[str, dict]:
    """Short name -> state, health, restart_count, posture. An allowed service missing from podman reads absent; one podman cannot answer for reads unknown."""
    listed = _json(_run(runner, ["podman", "ps", "-a", "--format", "json"]))
    if not isinstance(listed, list) or not all(isinstance(i, dict) for i in listed):
        return {n: _unknown() for n in ALLOWED}
    rows = {n: {"state": "absent", "health": "none", "restart_count": 0, "posture": None} for n in ALLOWED}
    names = {}
    for item in listed:
        for full in item.get("Names") if isinstance(item.get("Names"), list) else []:
            m = CONTAINER.match(str(full))
            if m:
                rows[m[1]] = {"state": _state(str(item.get("State", ""))), "health": "none", "restart_count": 0, "posture": None}
                names[full] = m[1]
    detail = _json(_run(runner, ["podman", "inspect", *names])) if names else None
    parsed = set()
    for c in detail if isinstance(detail, list) else []:
        try:
            full = str(c["Name"]).lstrip("/")
            status = c["State"]
            h = (status.get("Health") or status.get("Healthcheck") or {}).get("Status")
            row = {"state": _state(str(status.get("Status", ""))), "restart_count": int(c.get("RestartCount") or 0),
                   "health": h if h in ("healthy", "unhealthy", "starting") else "none", "posture": posture_of(c)}
        except (KeyError, TypeError, AttributeError, ValueError):
            continue
        if full in names:
            rows[names[full]] = row
            parsed.add(full)
    for full, short in names.items():
        if full not in parsed:
            rows[short] = _unknown()
    return rows


def _prom(runner: Runner, path: str):
    return _json(_run(runner, ["podman", "exec", PROMETHEUS, "wget", "-qO-", PROM_API + path]))


def _by_job(runner: Runner, query: str) -> dict[str, float]:
    body = _prom(runner, "query?query=" + quote(query))
    out = {}
    try:
        for r in body["data"]["result"]:
            v = float(r["value"][1])
            if math.isfinite(v):
                out[r["metric"]["job"]] = v
    except (KeyError, TypeError, ValueError, IndexError):
        return {}
    return out


def _alerts(runner: Runner) -> dict[str, list[str]]:
    body = _prom(runner, "alerts")
    out: dict[str, list[str]] = {}
    try:
        for a in body["data"]["alerts"]:
            if a["state"] == "firing" and "job" in a["labels"]:
                out.setdefault(a["labels"]["job"], []).append(a["labels"]["alertname"])
    except (KeyError, TypeError):
        return {}
    return out


def _swap(runner: Runner) -> float | None:
    out = _run(runner, ["sysctl", "vm.swapusage"])
    return swap_gb(out) if out else None


@dataclass
class Observed:
    """Everything read from podman, Prometheus and sysctl, taken before the state file is touched so no lock spans a subprocess."""
    rows: dict[str, dict]
    swap: float | None
    shares: dict[str, float] = field(default_factory=dict)
    p95: dict[str, float] = field(default_factory=dict)
    alerts: dict[str, list[str]] = field(default_factory=dict)


def observe(runner: Runner, prom: bool = True) -> Observed:
    obs = Observed(_rows(runner), _swap(runner))
    if prom:
        obs.shares, obs.p95, obs.alerts = _by_job(runner, ERROR_SHARE_QUERY), _by_job(runner, P95_MS_QUERY), _alerts(runner)
    return obs


def _broken_for(st: PolicyState, name: str, row: dict, now: float) -> float | None:
    if row["state"] == "unknown":
        return None
    if is_broken(row["state"], row["health"]):
        return st.broken_for(name, now)
    st.mark_healthy(name)
    if name in ALLOWED and (row["state"], row["health"]) == ("running", "healthy") and row.get("posture"):
        st.set_posture(name, row["posture"])
    return None


def _non_negative(seconds: float | None) -> float | None:
    # A wall reading taken before another call set first_broken, or a mono reading behind mono_seen, goes below 0; clamp rather than trust either clock.
    return None if seconds is None else max(0.0, seconds)


def service_snapshot(runner: Runner, name: str, st: PolicyState, now: float, obs: Observed | None = None) -> Snapshot:
    obs = obs or observe(runner, prom=False)
    row = obs.rows.get(name, {"state": "absent", "health": "none"})
    # Unknown swap must not allow a recreate.
    return Snapshot(row["state"], row["health"], _broken_for(st, name, row, now) or 0.0,
                    math.inf if obs.swap is None else obs.swap, now)


def collect(runner: Runner, st: PolicyState, now: float, obs: Observed | None = None) -> dict:
    obs = obs or observe(runner)
    services = [{
        "name": name, "state": row["state"], "health": row["health"], "restart_count": row["restart_count"],
        "error_share": obs.shares.get(name), "p95_ms": obs.p95.get(name), "alerts": obs.alerts.get(name, []),
        "broken_for_s": _non_negative(_broken_for(st, name, row, now)), "recoverable": name in ALLOWED,
        "held": st.is_held(name), "held_reason": st.held_reason(name)}
        for name, row in sorted(obs.rows.items())]
    return {"generated_at": datetime.fromtimestamp(now, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "swap_gb": obs.swap, "min_broken_seconds": int(MIN_BROKEN_S), "services": services}
