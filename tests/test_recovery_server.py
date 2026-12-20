import http.client
import json
import threading
from pathlib import Path

import pytest

from synapse.audit.chain import AuditUnavailable
from synapse.audit.verify import verify_dir
from synapse.recovery import server
from synapse.recovery.execute import Outcome
from synapse.recovery.policy import PolicyState
from synapse.recovery.server import Deps, make_server, open_chain, trace_id_of

T0 = 1_000_000.0
SWAP = "vm.swapusage: total = 2048.00M  used = 1024.00M  free = 1024.00M  (encrypted)"
TRACE = "0af7651916cd43dd8448eb211c80319c"
TP = f"00-{TRACE}-b7ad6b7169203331-01"


class Runner:
    def __init__(self, containers, swap=SWAP):
        self.containers, self.swap, self.down, self.on_call = containers, swap, False, None

    def run(self, argv, timeout):
        if self.on_call:
            self.on_call(argv)
        if self.down:
            return 125, ""
        rows = [{"Name": n, "State": {"Status": s, **({"Health": {"Status": h}} if h else {})}, "RestartCount": 0}
                for n, s, h in self.containers]
        if argv[:3] == ["podman", "ps", "-a"]:
            return 0, json.dumps([{"Names": [r["Name"]], "State": r["State"]["Status"]} for r in rows])
        if argv[:2] == ["podman", "inspect"]:
            return 0, json.dumps(rows)
        if argv[0] == "sysctl":
            return 0, self.swap
        return 1, ""


class Clock:
    def __init__(self):
        self.t = T0

    def __call__(self):
        return self.t


class Rig:
    def __init__(self, tmp_path):
        self.clock, self.calls, self.outcome = Clock(), [], Outcome(True, 7, None, False)
        self.runner = Runner([("synapse-knowledge-1", "exited", None), ("demo-x-1", "exited", None)])
        self.chain = open_chain(tmp_path / "rec")
        self.stop = tmp_path / "STOP"
        self.state = tmp_path / "policy.json"
        self.deps = Deps(self.runner, self.clock, self.state, self.stop, self.chain, self.recover, False)
        self.identity = "recovery-agent"
        self.srv = make_server(None, 0, self.deps)
        self.srv.peer = lambda conn: self.identity
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def recover(self, service, dry_run):
        self.calls.append((service, dry_run))
        return self.outcome

    def break_for(self, seconds=60):
        self.get("/v1/health")  # first poll that sees it broken starts the clock
        self.clock.t += seconds

    def call(self, method, path, body=None, raw=None):
        c = http.client.HTTPConnection("127.0.0.1", self.srv.server_address[1], timeout=5)
        c.request(method, path, raw if raw is not None else (json.dumps(body) if body is not None else None))
        r = c.getresponse()
        out = json.loads(r.read() or b"{}")
        c.close()
        return r.status, out

    def get(self, path):
        return self.call("GET", path)

    def post(self, service="knowledge", reason="health_check", **extra):
        return self.call("POST", "/v1/recover", {"service": service, "reason_code": reason, "traceparent": TP, **extra})

    def rows(self):
        return [json.loads(x) for p in sorted(self.chain.log_dir.glob("audit-*.jsonl")) for x in p.read_text().splitlines() if x]


@pytest.fixture
def rig(tmp_path):
    r = Rig(tmp_path)
    yield r
    r.srv.shutdown()
    r.srv.server_close()
    r.chain.close()


def test_health_lists_only_gate_containers(rig):
    code, body = rig.get("/v1/health")
    assert code == 200
    assert [s["name"] for s in body["services"]] == ["knowledge"]
    assert body["services"][0]["broken_for_s"] == 0 and body["min_broken_seconds"] == 60


def test_health_with_dead_prometheus_is_200_with_nulls(rig):
    s = rig.get("/v1/health")[1]["services"][0]
    assert s["error_share"] is None and s["p95_ms"] is None


def test_recover_ok_200_with_audit_row_and_trace(rig):
    rig.break_for()
    code, body = rig.post()
    assert code == 200 and rig.calls == [("knowledge", False)]
    assert body["ok"] and body["result"] == "healthy" and body["seconds"] == 7 and body["trace_id"] == TRACE
    assert rig.rows()[-1]["seq"] == body["audit_row"]
    assert [r["decision"] for r in rig.rows()[-2:]] == ["allow", "ok"]
    assert verify_dir(rig.chain.log_dir, rig.chain.keys).ok


def test_dry_run_result(rig):
    rig.deps.dry_run = True
    rig.break_for()
    code, body = rig.post()
    assert code == 200 and body["result"] == "dry_run" and rig.calls == [("knowledge", True)]


def test_too_early_is_409_not_unhealthy_and_no_recreate(rig):
    rig.break_for(59)
    code, body = rig.post()
    assert (code, body) == (409, {"ok": False, "error": "not_unhealthy", "service": "knowledge", "state": "exited", "health": "none"})
    assert rig.calls == []


@pytest.mark.parametrize("name", ["demo-x", "nope", "knowledge-2", "UP;rm"])
def test_other_names_are_403_service_not_allowed(rig, name):
    assert rig.post(name) == (403, {"ok": False, "error": "service_not_allowed"})
    assert rig.calls == []


def test_other_identity_is_403_forbidden_identity_and_never_recovers(rig):
    rig.break_for()
    rig.identity = "ops"
    assert rig.post() == (403, {"ok": False, "error": "forbidden_identity"})
    assert rig.get("/v1/health") == (403, {"ok": False, "error": "forbidden_identity"})
    assert rig.calls == [] and rig.rows()[-1]["subject"]["identity"] == "ops"


def test_second_recover_after_success_is_429_cooldown(rig):
    rig.break_for()
    rig.post()
    rig.break_for()  # a success resets the broken clock; it has to be broken 60 s again
    assert rig.post() == (429, {"ok": False, "error": "escalate", "reason": "cooldown"})
    assert len(rig.calls) == 1


def test_hourly_cap_global_cap_held_swap_and_stop_file(rig):
    rig.break_for()
    rig.stop.write_text("")
    assert rig.post()[1]["reason"] == "stop_file"
    rig.stop.unlink()
    rig.runner.swap = SWAP.replace("used = 1024.00M", "used = 7000.00M")
    assert rig.post()[1]["reason"] == "swap_high"
    rig.runner.swap = SWAP
    st = PolicyState.load(rig.state)
    st.hold("knowledge")
    assert rig.post()[1]["reason"] == "held"
    st.clear("knowledge")
    st.record_attempt("knowledge", T0 - 1500)
    st.record_attempt("knowledge", T0 - 1200)
    rig.break_for()  # clear restarts the broken-for count
    assert rig.post() == (429, {"ok": False, "error": "escalate", "reason": "hourly_cap"})
    st = PolicyState.load(rig.state)
    st.attempts = {"a": [T0 - 100], "b": [T0 - 100], "c": [T0 - 100]}
    st._save()
    assert rig.post()[1]["reason"] == "global_cap"
    assert rig.calls == []


def test_busy_outcome_is_409_busy(rig):
    rig.break_for()
    rig.outcome = Outcome(False, 0, "busy", False)
    assert rig.post() == (409, {"ok": False, "error": "busy"})


@pytest.mark.parametrize("error", ["recovery_failed", "posture_mismatch"])
def test_failed_recovery_is_502_and_holds(rig, error):
    rig.break_for()
    rig.outcome = Outcome(False, 120, error, True)
    assert rig.post() == (502, {"ok": False, "error": "recovery_failed", "held": True})
    st = PolicyState.load(rig.state)
    assert st.is_held("knowledge") and st.held_reason("knowledge") == error
    assert rig.rows()[-1]["decision"] == "error"
    assert rig.post()[1]["reason"] == "held"


def test_concurrent_request_gets_busy_without_second_recreate(rig):
    rig.break_for()
    entered, release = threading.Event(), threading.Event()

    def slow(service, dry_run):
        rig.calls.append(service)
        entered.set()
        release.wait(5)
        return Outcome(True, 1, None, False)

    rig.deps.recover = slow
    first = []
    t = threading.Thread(target=lambda: first.append(rig.post()))
    t.start()
    assert entered.wait(5)
    assert rig.post() == (409, {"ok": False, "error": "busy"})
    release.set()
    t.join(5)
    assert first[0][0] == 200 and len(rig.calls) == 1


@pytest.mark.parametrize("body", [{"service": "knowledge", "reason_code": "because"}, {"reason_code": "latency"},
                                   {"service": 5, "reason_code": "latency"}, ["x"]])
def test_bad_body_is_400(rig, body):
    assert rig.call("POST", "/v1/recover", body) == (400, {"ok": False, "error": "bad_request"})


def test_invalid_json_and_big_body_and_empty_are_400(rig):
    assert rig.call("POST", "/v1/recover", raw="{nope")[0] == 400
    assert rig.call("POST", "/v1/recover", raw=json.dumps({"service": "knowledge", "reason_code": "latency", "x": "a" * 5000}))[0] == 400
    assert rig.call("POST", "/v1/recover")[0] == 400


def test_unknown_path_404_and_wrong_method_405(rig):
    assert rig.get("/v1/nope")[0] == 404
    assert rig.get("/v1/recover")[0] == 405
    assert rig.call("POST", "/v1/health", {})[0] == 405


def test_traceparent_missing_or_malformed_gets_fresh_id(rig):
    rig.break_for()
    rig.deps.recover = lambda s, d: Outcome(True, 1, None, False)
    code, body = rig.call("POST", "/v1/recover", {"service": "knowledge", "reason_code": "latency"})
    assert code == 200 and len(body["trace_id"]) == 32
    assert trace_id_of("garbage") != trace_id_of("garbage")
    assert trace_id_of(f"00-{'0' * 32}-b7ad6b7169203331-01") != "0" * 32
    assert trace_id_of(TP) == TRACE


def test_no_chain_still_serves(tmp_path):
    r = Rig(tmp_path)
    r.deps.chain = None
    try:
        r.break_for()
        code, body = r.post()
        assert code == 200 and body["audit_row"] is None
    finally:
        r.srv.shutdown()
        r.srv.server_close()
        r.chain.close()


def test_open_chain_key_dir_is_private_and_reopens(tmp_path):
    c = open_chain(tmp_path / "r")
    c.close()
    assert (tmp_path / "r" / "keys").stat().st_mode & 0o777 == 0o700
    open_chain(tmp_path / "r").close()


def _gate_rows(rig):
    return [r for r in rig.rows() if r["action"] == "recovery.recover"]


def _reasons(rig):
    return [(r["decision"], r["reason"]) for r in rig.rows()]


def test_corrupt_state_stays_held_across_polls_and_is_never_rewritten(rig):
    rig.state.write_text('{"attempts": {"knowledge": [1')
    before = rig.state.read_bytes()
    rig.get("/v1/health")
    rig.clock.t += 61
    assert rig.post() == (429, {"ok": False, "error": "escalate", "reason": "held"})
    assert rig.state.read_bytes() == before and rig.calls == []
    assert rig.get("/v1/health")[1]["services"][0]["held_reason"] == "state_corrupt"


def test_podman_failure_is_unknown_and_never_recovers(rig):
    rig.runner.down = True
    rig.break_for()
    assert rig.get("/v1/health")[1]["services"][0]["state"] == "unknown"
    assert rig.post() == (409, {"ok": False, "error": "not_unhealthy", "service": "knowledge", "state": "unknown", "health": "none"})
    assert rig.calls == [] and PolicyState.load(rig.state).broken == {}


def test_state_lock_is_not_held_while_podman_runs(rig):
    seen = []
    rig.runner.on_call = lambda argv: seen.append(rig.srv.state_lock.locked())
    rig.break_for()
    rig.post()
    rig.get("/v1/health")
    assert seen and not any(seen)


def test_pending_marker_exists_while_recovering_and_is_gone_after(rig):
    rig.break_for()
    during = []

    def slow(service, dry_run):
        during.append(PolicyState.load(rig.state).pending)
        return Outcome(True, 1, None, False)

    rig.deps.recover = slow
    assert rig.post()[0] == 200
    assert list(during[0]) == ["knowledge"] and PolicyState.load(rig.state).pending == {}


def test_unfinished_marker_from_a_dead_gate_holds_as_interrupted(rig):
    rig.break_for()
    PolicyState.load(rig.state).begin("knowledge", T0)
    rig.clock.t += 5000
    assert rig.post() == (429, {"ok": False, "error": "escalate", "reason": "held"})
    assert rig.get("/v1/health")[1]["services"][0]["held_reason"] == "interrupted" and rig.calls == []


def test_exception_in_recover_holds_and_writes_an_outcome_row(rig):
    rig.break_for()

    def boom(service, dry_run):
        raise AttributeError("odd podman json")

    rig.deps.recover = boom
    assert rig.post() == (502, {"ok": False, "error": "recovery_failed", "held": True})
    st = PolicyState.load(rig.state)
    assert st.held_reason("knowledge") == "recovery_failed" and st.pending == {}
    assert _reasons(rig)[-1] == ("error", "recovery failed")
    assert rig.post()[1]["reason"] == "held"


def test_precheck_refusal_is_502_not_held_with_its_own_reason(rig):
    rig.break_for()
    rig.outcome = Outcome(False, 0, "precheck_refused", False)
    assert rig.post() == (502, {"ok": False, "error": "recovery_failed", "held": False})
    assert not PolicyState.load(rig.state).is_held("knowledge")
    assert _reasons(rig)[-1] == ("error", "precheck refused")


def test_no_baseline_holds_with_its_reason(rig):
    rig.break_for()
    rig.outcome = Outcome(False, 0, "no_baseline", True)
    assert rig.post() == (502, {"ok": False, "error": "recovery_failed", "held": True})
    assert PolicyState.load(rig.state).held_reason("knowledge") == "no_baseline"
    assert _reasons(rig)[-1] == ("error", "no baseline")


def test_dry_run_writes_a_dry_run_row_and_spends_no_cap(rig):
    rig.deps.dry_run = True
    rig.break_for()
    assert rig.post()[0] == 200
    assert _reasons(rig)[-1] == ("ok", "dry run")
    assert rig.post()[0] == 200 and len(rig.calls) == 2
    assert PolicyState.load(rig.state).attempts == {}


def test_successful_recovery_resets_first_broken(rig):
    rig.break_for()
    assert PolicyState.load(rig.state).broken
    rig.post()
    assert PolicyState.load(rig.state).broken == {}


def test_busy_from_the_inflight_flag_writes_a_row(rig):
    rig.break_for()
    entered, release = threading.Event(), threading.Event()

    def slow(service, dry_run):
        entered.set()
        release.wait(5)
        return Outcome(True, 1, None, False)

    rig.deps.recover = slow
    t = threading.Thread(target=rig.post)
    t.start()
    assert entered.wait(5)
    assert rig.post()[1] == {"ok": False, "error": "busy"}
    release.set()
    t.join(5)
    assert ("deny", "lock busy") in _reasons(rig)


def test_identity_is_checked_before_the_body(rig):
    rig.identity = "ops"
    assert rig.call("POST", "/v1/recover", raw="{nope") == (403, {"ok": False, "error": "forbidden_identity"})
    assert _reasons(rig)[-1] == ("deny", "not allowed")


def test_forbidden_rows_are_rate_limited_per_identity(rig):
    rig.identity = "ops"
    for _ in range(5):
        rig.post()
    assert len(_gate_rows(rig)) == 1
    rig.identity = "studio"
    rig.post()
    rig.clock.t += 61
    rig.identity = "ops"
    rig.post()
    assert [r["subject"]["identity"] for r in _gate_rows(rig)] == ["ops", "studio", "ops"]


def test_audit_down_before_the_attempt_is_503_and_nothing_recovers(rig, monkeypatch):
    rig.break_for()

    def down(*a, **k):
        raise AuditUnavailable("disk full")

    monkeypatch.setattr(rig.chain, "write", down)
    assert rig.post() == (503, {"ok": False, "error": "audit_unavailable"})
    assert rig.calls == [] and rig.get("/v1/health")[0] == 200


def test_audit_failing_after_the_recreate_still_answers_with_the_result(rig, monkeypatch):
    rig.break_for()
    real = rig.chain.write
    n = []

    def flaky(ev):
        n.append(1)
        if len(n) > 1:
            raise AuditUnavailable("gone")
        return real(ev)

    monkeypatch.setattr(rig.chain, "write", flaky)
    code, body = rig.post()
    assert code == 200 and body["audit_row"] is None and len(rig.calls) == 1


def test_only_loopback_may_be_bound(tmp_path):
    r = Rig(tmp_path)
    try:
        r.deps.host = "0.0.0.0"
        with pytest.raises(ValueError, match="127.0.0.1"):
            make_server(None, 0, r.deps)
    finally:
        r.srv.shutdown()
        r.srv.server_close()
        r.chain.close()


def test_a_forward_wall_clock_jump_does_not_skip_the_wait(rig):
    mono = [500.0]
    rig.deps.mono = lambda: mono[0]
    rig.get("/v1/health")
    rig.clock.t += 3600
    mono[0] += 5
    assert rig.post()[0] == 409 and rig.calls == []
    mono[0] += 60
    assert rig.post()[0] == 200


def _foreign_marker(rig):
    st = json.loads(rig.state.read_text())
    st["pending"] = {"knowledge": {"t": T0, "owner": "dead-1"}}
    rig.state.write_text(json.dumps(st))


def test_health_during_a_live_recovery_is_not_held(rig):
    rig.break_for()
    during = []

    def slow(service, dry_run):
        during.append(rig.get("/v1/health")[1]["services"][0])
        return Outcome(True, 1, None, False)

    rig.deps.recover = slow
    assert rig.post()[0] == 200
    assert during[0]["held"] is False and during[0]["held_reason"] is None
    assert rig.get("/v1/health")[1]["services"][0]["held"] is False


def test_a_dead_owners_marker_still_shows_interrupted_during_a_live_recovery(rig):
    rig.break_for()
    during = []

    def slow(service, dry_run):
        _foreign_marker(rig)
        during.append(rig.get("/v1/health")[1]["services"][0]["held_reason"])
        return Outcome(True, 1, None, False)

    rig.deps.recover = slow
    rig.post()
    assert during == ["interrupted"]


def test_a_state_write_failure_before_the_recreate_is_503_and_nothing_recovers(rig, monkeypatch):
    rig.break_for()
    monkeypatch.setattr(PolicyState, "begin", lambda *a: (_ for _ in ()).throw(OSError(28, "No space left")))
    assert rig.post() == (503, {"ok": False, "error": "state_unavailable"})
    assert rig.calls == [] and [r["decision"] for r in rig.rows()][-2:] == ["allow", "error"]


def test_a_stuck_state_lock_is_503_not_a_hang(rig, monkeypatch):
    monkeypatch.setattr("synapse.recovery.policy.LOCK_WAIT_S", 0.2)
    import fcntl
    with open(rig.state.with_name(rig.state.name + ".lock"), "a") as held:
        fcntl.flock(held, fcntl.LOCK_EX)
        assert rig.get("/v1/health") == (503, {"ok": False, "error": "state_unavailable"})
        assert rig.post() == (503, {"ok": False, "error": "state_unavailable"})


def test_swap_limit_default_6_and_a_deps_override(rig):
    used = lambda gb: SWAP.replace("used = 1024.00M", f"used = {gb * 1024:.2f}M")
    rig.break_for()
    rig.runner.swap = used(6.1)
    assert rig.post()[1]["reason"] == "swap_high"
    rig.deps.max_swap_gb = 8.0
    rig.runner.swap = used(8.1)
    assert rig.post()[1]["reason"] == "swap_high"
    rig.runner.swap = used(7.5)  # last: a success resets the broken clock
    assert rig.post()[0] == 200



def test_every_row_of_a_recover_carries_the_client_trace_id(rig):
    rig.break_for()
    rig.post()
    rig.post()  # cooldown deny
    rows = [r for r in rig.rows() if r["action"] == "recovery.recover"]
    assert len(rows) >= 3 and {r["call_id"] for r in rows} == {TRACE}
    assert verify_dir(rig.chain.log_dir, rig.chain.keys).ok


def test_rows_carry_no_call_id_without_a_client_traceparent(rig):
    rig.break_for()
    rig.deps.recover = lambda s, d: Outcome(True, 1, None, False)
    rig.call("POST", "/v1/recover", {"service": "knowledge", "reason_code": "latency"})
    rig.call("POST", "/v1/recover", {"service": "knowledge", "reason_code": "latency", "traceparent": f"00-{'0' * 32}-b7ad6b7169203331-01"})
    rows = [r for r in rig.rows() if r["action"] == "recovery.recover"]
    assert rows and {r["call_id"] for r in rows} == {None}
