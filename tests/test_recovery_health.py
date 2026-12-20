import json
import math
import subprocess

import pytest

from synapse.recovery import health
from synapse.recovery.policy import MIN_BROKEN_S, PolicyState

T0 = 1_000_000.0
SWAP = "vm.swapusage: total = 2048.00M  used = 1024.00M  free = 1024.00M  (encrypted)"


def ctr(name, status="running", health_status=None, restarts=0):
    state = {"Status": status}
    if health_status:
        state["Health"] = {"Status": health_status}
    return {"Name": name, "State": state, "RestartCount": restarts}


def prom(*rows):
    return json.dumps({"status": "success", "data": {"result": [{"metric": {"job": j}, "value": [0, v]} for j, v in rows]}})


def alerts(*pairs):
    return json.dumps({"data": {"alerts": [{"labels": {"alertname": a, "job": j}, "state": "firing"} for a, j in pairs]}})


class Fake:
    def __init__(self, containers, error="", p95="", alert="", swap=SWAP):
        self.containers, self.calls = containers, []
        self.out = {"error": error, "p95": p95, "alert": alert, "swap": swap}

    def run(self, argv, timeout):
        self.calls.append(argv)
        assert isinstance(argv, list) and all(isinstance(a, str) for a in argv)
        if argv[:3] == ["podman", "ps", "-a"]:
            return 0, json.dumps([{"Names": [c["Name"]], "State": c["State"]["Status"]} for c in self.containers])
        if argv[:2] == ["podman", "inspect"]:
            return 0, json.dumps([c for c in self.containers if c["Name"] in argv])
        if argv[0] == "sysctl":
            return 0, self.out["swap"]
        if argv[:3] == ["podman", "exec", "synapse-prometheus-1"]:
            url = argv[-1]
            key = "alert" if "/alerts" in url else "p95" if "histogram_quantile" in _unq(url) else "error"
            return (0, self.out[key]) if self.out[key] else (1, "")
        raise AssertionError(argv)


def _unq(url):
    from urllib.parse import unquote
    return unquote(url)


@pytest.fixture
def st(tmp_path):
    return PolicyState.load(tmp_path / "policy.json")


def by_name(body):
    return {s["name"]: s for s in body["services"]}


def test_states_health_and_restarts_from_podman(st):
    f = Fake([ctr("synapse-knowledge-1", "running", "unhealthy", 3), ctr("synapse-redis-1", "running", "healthy")])
    body = health.collect(f, st, T0)
    k = by_name(body)["knowledge"]
    assert (k["state"], k["health"], k["restart_count"]) == ("running", "unhealthy", 3)
    assert by_name(body)["redis"]["health"] == "healthy"
    assert body["swap_gb"] == 1.0 and body["min_broken_seconds"] == MIN_BROKEN_S
    assert body["generated_at"] == "1970-01-12T13:46:40Z"


def test_foreign_and_watcher_names_never_appear(st):
    f = Fake([ctr("demo-x-1"), ctr("synapse-watcher-x-1"), ctr("synapse-watcher-1"), ctr("langfuse-web-1"),
              ctr("synapse-Bad-1"), ctr("synapse-knowledge-2"), ctr("synapse-knowledge-1")])
    names = set(by_name(health.collect(f, st, T0)))
    assert names == {"knowledge"}
    assert not any("demo" in a or "watcher" in a for argv in f.calls for a in argv)


def test_allowed_service_missing_from_podman_is_absent(st):
    body = health.collect(Fake([]), st, T0)
    k = by_name(body)["knowledge"]
    assert (k["state"], k["health"], k["restart_count"]) == ("absent", "none", 0)
    assert k["recoverable"] is True


def test_recoverable_only_for_allowed(st):
    body = health.collect(Fake([ctr("synapse-knowledge-1"), ctr("synapse-redis-1")]), st, T0)
    assert {n: s["recoverable"] for n, s in by_name(body).items()} == {"knowledge": True, "redis": False}


def test_created_container_is_starting(st):
    k = by_name(health.collect(Fake([ctr("synapse-knowledge-1", "created")]), st, T0))["knowledge"]
    assert k["state"] == "starting"


def test_prometheus_supplies_shares_and_alerts(st):
    f = Fake([ctr("synapse-knowledge-1")], error=prom(("knowledge", "0.25")), p95=prom(("knowledge", "412.5")),
             alert=alerts(("HttpServerErrorShare", "knowledge"), ("ServiceAbsent", "redis")))
    body = health.collect(f, st, T0)
    k = by_name(body)["knowledge"]
    assert (k["error_share"], k["p95_ms"], k["alerts"]) == (0.25, 412.5, ["HttpServerErrorShare"])


@pytest.mark.parametrize("out", ["", "not json", "[]", '{"data": 3}', json.dumps({"data": {"result": [{"metric": {"job": "knowledge"}, "value": [0, "NaN"]}]}})])
def test_bad_prometheus_output_gives_null_and_never_raises(st, out):
    f = Fake([ctr("synapse-knowledge-1")], error=out, p95=out, alert=out)
    k = by_name(health.collect(f, st, T0))["knowledge"]
    assert (k["error_share"], k["p95_ms"], k["alerts"]) == (None, None, [])


def test_wget_missing_or_runner_raising_is_null_not_an_error(st):
    class Boom(Fake):
        def run(self, argv, timeout):
            if argv[:3] == ["podman", "exec", "synapse-prometheus-1"]:
                raise OSError("wget: not found")
            return super().run(argv, timeout)

    k = by_name(health.collect(Boom([ctr("synapse-knowledge-1")]), st, T0))["knowledge"]
    assert (k["error_share"], k["p95_ms"]) == (None, None)


def test_podman_failure_marks_allowed_service_unknown_not_absent(st):
    class Down(Fake):
        def run(self, argv, timeout):
            return 125, "boom"

    body = health.collect(Down([]), st, T0)
    k = by_name(body)["knowledge"]
    assert (k["state"], k["broken_for_s"]) == ("unknown", None) and body["swap_gb"] is None
    assert st.broken == {}


def test_podman_hang_marks_unknown(st):
    class Hang(Fake):
        def run(self, argv, timeout):
            raise subprocess.TimeoutExpired(argv, timeout)

    assert by_name(health.collect(Hang([]), st, T0))["knowledge"]["state"] == "unknown"


@pytest.mark.parametrize("ps", ["not json", '["x"]', '{"a": 1}', ""])
def test_unparsable_ps_is_unknown(st, ps):
    class Odd(Fake):
        def run(self, argv, timeout):
            return (0, ps) if argv[:3] == ["podman", "ps", "-a"] else super().run(argv, timeout)

    assert by_name(health.collect(Odd([]), st, T0))["knowledge"]["state"] == "unknown"


@pytest.mark.parametrize("inspect", ["not json", '["x"]', "[]"])
def test_unparsable_inspect_is_unknown(st, inspect):
    class Odd(Fake):
        def run(self, argv, timeout):
            return (0, inspect) if argv[:2] == ["podman", "inspect"] else super().run(argv, timeout)

    assert by_name(health.collect(Odd([ctr("synapse-knowledge-1")]), st, T0))["knowledge"]["state"] == "unknown"


def test_bad_restart_count_is_unknown_not_a_raise(st):
    k = by_name(health.collect(Fake([ctr("synapse-knowledge-1", restarts="x")]), st, T0))["knowledge"]
    assert k["state"] == "unknown"


@pytest.mark.parametrize("status,want", [("restarting", "starting"), ("stopping", "starting"), ("removing", "starting"),
                                          ("stopped", "exited"), ("dead", "exited"), ("weird", "unknown")])
def test_transitional_and_unrecognised_podman_states(st, status, want):
    k = by_name(health.collect(Fake([ctr("synapse-knowledge-1", status)]), st, T0))["knowledge"]
    assert k["state"] == want
    assert (st.broken == {}) == (want != "exited")


def test_unknown_never_moves_first_broken(st):
    st.first_broken("knowledge", T0 - 100)
    health.collect(Fake([ctr("synapse-knowledge-1", "weird")]), st, T0)
    assert st.broken == {"knowledge": T0 - 100}


def test_healthy_snapshot_records_a_value_free_posture(st):
    c = ctr("synapse-knowledge-1", "running", "healthy")
    c |= {"Config": {"Env": ["B=secret-b", "A=secret-a"]}, "Image": "sha256:abc", "HostConfig": {"NetworkMode": "synapse_default"},
          "Mounts": [{"Source": "/s/b", "Destination": "/d/b", "Mode": "rw"}, {"Source": "/s/a", "Destination": "/d/a"}]}
    health.collect(Fake([c]), st, T0)
    assert st.postures["knowledge"] == {"env": ["A", "B"], "mounts": ["/s/a:/d/a", "/s/b:/d/b"], "network": "synapse_default", "image": "sha256:abc"}
    assert "secret" not in json.dumps(st.postures)


def test_unhealthy_snapshot_does_not_overwrite_the_posture(st):
    st.postures["knowledge"] = {"env": ["A"]}
    c = ctr("synapse-knowledge-1", "running", "unhealthy") | {"Config": {"Env": ["Z=1"]}}
    health.collect(Fake([c]), st, T0)
    assert st.postures["knowledge"] == {"env": ["A"]}


def test_min_broken_seconds_is_an_int(st):
    v = health.collect(Fake([]), st, T0)["min_broken_seconds"]
    assert v == 60 and isinstance(v, int)


def test_observation_can_be_taken_before_the_state_is_read(st):
    f = Fake([ctr("synapse-knowledge-1", "exited")])
    obs = health.observe(f)
    n = len(f.calls)
    body = health.collect(f, st, T0, obs)
    assert len(f.calls) == n and by_name(body)["knowledge"]["state"] == "exited"
    assert health.service_snapshot(f, "knowledge", st, T0, obs).state == "exited"


def test_recovery_observation_skips_prometheus(st):
    f = Fake([ctr("synapse-knowledge-1")])
    health.observe(f, prom=False)
    assert not any(a[:2] == ["podman", "exec"] for a in f.calls)


def test_prometheus_calls_are_argv_lists_to_the_prometheus_container(st):
    f = Fake([ctr("synapse-knowledge-1")])
    health.collect(f, st, T0)
    execs = [a for a in f.calls if a[:2] == ["podman", "exec"]]
    assert execs and all(a[:5] == ["podman", "exec", "synapse-prometheus-1", "wget", "-qO-"] for a in execs)
    assert all(a[5].startswith("http://localhost:9090/api/v1/") for a in execs)


def test_broken_for_counts_from_first_poll_and_resets_on_health(st):
    bad, good = [ctr("synapse-knowledge-1", "exited")], [ctr("synapse-knowledge-1", "running", "healthy")]
    k = lambda body: by_name(body)["knowledge"]
    assert k(health.collect(Fake(bad), st, T0))["broken_for_s"] == 0.0
    assert k(health.collect(Fake(bad), st, T0 + 75))["broken_for_s"] == 75.0
    assert k(health.collect(Fake(good), st, T0 + 80))["broken_for_s"] is None
    assert k(health.collect(Fake(bad), st, T0 + 90))["broken_for_s"] == 0.0


def test_broken_for_s_is_never_negative(st):
    bad = [ctr("synapse-knowledge-1", "exited")]
    k = lambda body: by_name(body)["knowledge"]
    mono = [100.0]  # a monotonic reading behind the first-seen one
    st.mono, st.mono_seen = lambda: mono[0], {}
    assert k(health.collect(Fake(bad), st, T0))["broken_for_s"] == 0.0
    mono[0] = 90.0
    assert k(health.collect(Fake(bad), st, T0 + 30))["broken_for_s"] == 0.0


def test_held_and_reason(st):
    st.hold("knowledge", "recovery_failed")
    k = by_name(health.collect(Fake([ctr("synapse-knowledge-1")]), st, T0))["knowledge"]
    assert (k["held"], k["held_reason"]) == (True, "recovery_failed")
    assert by_name(health.collect(Fake([ctr("synapse-redis-1")]), st, T0))["redis"]["held_reason"] is None


def test_service_snapshot_uses_policy_broken_and_swap(st):
    f = Fake([ctr("synapse-knowledge-1", "running", "unhealthy")])
    s = health.service_snapshot(f, "knowledge", st, T0)
    assert (s.state, s.health, s.broken_for_s, s.swap_gb, s.now) == ("running", "unhealthy", 0.0, 1.0, T0)
    assert health.service_snapshot(f, "knowledge", st, T0 + MIN_BROKEN_S).broken_for_s == MIN_BROKEN_S


def test_service_snapshot_unknown_swap_fails_closed(st):
    f = Fake([ctr("synapse-knowledge-1", "exited")], swap="nonsense")
    assert math.isinf(health.service_snapshot(f, "knowledge", st, T0).swap_gb)


def test_service_snapshot_absent_service(st):
    s = health.service_snapshot(Fake([]), "knowledge", st, T0)
    assert (s.state, s.health) == ("absent", "none")
