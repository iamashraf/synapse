"""Read-only view of the stack for the recovery gate: podman state plus Prometheus numbers, shaped as the /v1/health body."""
import json
import math
import re
import subprocess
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
    def run(self, argv: list[str], timeout: float) -> tuple[int, str]: ...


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


def _state(status: str) -> str:
    return {"running": "running", "exited": "exited", "paused": "paused", "created": "starting"}.get(status, "exited")


def _rows(runner: Runner) -> dict[str, dict]:
    """Short name -> state, health, restart_count. Allowed services missing from podman read as absent."""
    rows = {n: {"state": "absent", "health": "none", "restart_count": 0} for n in ALLOWED}
    listed = _json(_run(runner, ["podman", "ps", "-a", "--format", "json"]))
    names = []
    for item in listed if isinstance(listed, list) else []:
        for full in item.get("Names") or []:
            m = CONTAINER.match(full)
            if m:
                rows[m[1]] = {"state": _state(item.get("State", "")), "health": "none", "restart_count": 0}
                names.append(full)
    detail = _json(_run(runner, ["podman", "inspect", *names])) if names else None
    for c in detail if isinstance(detail, list) else []:
        m = CONTAINER.match(str(c.get("Name", "")).lstrip("/"))
        if not m or m[1] not in rows:
            continue
        status = c.get("State", {})
        h = (status.get("Health") or status.get("Healthcheck") or {}).get("Status")
        rows[m[1]] = {"state": _state(status.get("Status", "")), "restart_count": int(c.get("RestartCount") or 0),
                      "health": h if h in ("healthy", "unhealthy", "starting") else "none"}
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


def _broken_for(st: PolicyState, name: str, row: dict, now: float) -> float | None:
    if is_broken(row["state"], row["health"]):
        return now - st.first_broken(name, now)
    st.mark_healthy(name)
    return None


def service_snapshot(runner: Runner, name: str, st: PolicyState, now: float) -> Snapshot:
    row = _rows(runner).get(name, {"state": "absent", "health": "none"})
    swap = _swap(runner)
    # Unknown swap must not allow a recreate.
    return Snapshot(row["state"], row["health"], _broken_for(st, name, row, now) or 0.0,
                    math.inf if swap is None else swap, now)


def collect(runner: Runner, st: PolicyState, now: float) -> dict:
    shares, p95, alerts = _by_job(runner, ERROR_SHARE_QUERY), _by_job(runner, P95_MS_QUERY), _alerts(runner)
    services = [{
        "name": name, "state": row["state"], "health": row["health"], "restart_count": row["restart_count"],
        "error_share": shares.get(name), "p95_ms": p95.get(name), "alerts": alerts.get(name, []),
        "broken_for_s": _broken_for(st, name, row, now), "recoverable": name in ALLOWED,
        "held": st.is_held(name), "held_reason": st.held_reason(name)}
        for name, row in sorted(_rows(runner).items())]
    return {"generated_at": datetime.fromtimestamp(now, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "swap_gb": _swap(runner), "min_broken_seconds": MIN_BROKEN_S, "services": services}
