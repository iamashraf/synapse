"""The domain metrics at today's sites: each test reads the series the in-memory reader would export."""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from synapse import otel, tracing, usage
from synapse.evals.client import BudgetExceeded
from synapse.pki.local_ca import LocalCA
from synapse.pki.spec import IDENTITIES
from synapse.usage_store import UsageStore
from tests.test_escalation_engine import CALL, Env, Hooks
from tests.test_callstate_call_trace import env as call_env  # noqa: F401 (fixture)
from tests.test_otel_metrics import points, t  # noqa: F401 (fixtures)


def series(tel, name):
    return {tuple(sorted(p.attributes.items())): p for p in points(tel, name)}


def only(tel, name):
    [p] = points(tel, name)
    return p


def test_cost_counts_micro_usd_by_role_and_model(t):
    e = usage.event_of(role="builder", entry="e", model="claude-haiku-5-5", kind="anthropic-key",
                       input=100, cache_read=0, cache_write=0, output=20)
    usage.emit(e)
    usage.emit(usage.event_of(role="builder", entry="e", model="claude-haiku-5-5", kind="anthropic-key", input=1,
                              cache_read=0, cache_write=0, output=1, outcome="error"))  # an error costs nothing
    usage.emit(usage.event_of(role="voice", entry="e", model="no-such-model", kind="x", input=1, cache_read=0,
                              cache_write=0, output=1))  # unpriced: no cost
    p = only(t, "synapse.cost")
    assert p.value == e.cost_micro > 0
    assert dict(p.attributes) == {"synapse.role": "builder", "gen_ai.request.model": "claude-haiku-5-5"}
    assert t.instruments[(usage.__name__, "synapse.cost")]  # the meter scope is the caller's module


def test_a_budget_refusal_counts_the_kind_never_the_key(t, tmp_path):
    store = UsageStore(str(tmp_path / "u.db"), lambda: 1_800_000_000.0)
    store.ensure_budgets({"daily_admin:alice@bank": (10, "day"), "cap": (10, "lifetime")})
    with pytest.raises(BudgetExceeded):
        store.reserve(["daily_admin:alice@bank"], 50)
    store.reserve(["cap"], 50, enforce=False)  # shadow: would refuse, sends
    got = series(t, "synapse.budget.refusals")
    assert set(got) == {(("synapse.budget.kind", "daily_admin"),),
                        (("synapse.budget.kind", "cap"), ("synapse.outcome", "shadow"))}
    assert all(p.value == 1 for p in got.values()) and "alice" not in str(got)


def _call_ends(c, cid, call):
    return c.post(f"/calls/{cid}/end", headers={"X-Keypad-Token": call["keypad_token"]})


def test_call_start_and_end_count_once_each_with_the_reason(t, call_env):
    app, c, _, _ = call_env
    call = c.post("/calls").json()
    assert _call_ends(c, call["call_id"], call).status_code == 200
    assert _call_ends(c, call["call_id"], call).status_code == 200  # a second end changes nothing
    got = series(t, "synapse.call.events")
    assert {k: p.value for k, p in got.items()} == {
        (("synapse.call.event", "started"),): 1,
        (("synapse.call.event", "ended"), ("synapse.outcome", "hangup")): 1}
    assert only(t, "synapse.call.duration").count == 1


def test_call_duration_exemplar_is_the_call_trace(t, call_env):
    app, c, _, _ = call_env
    call = c.post("/calls").json()
    stored = app.state.calls[call["call_id"]]
    _call_ends(c, call["call_id"], call)
    [ex] = only(t, "synapse.call.duration").exemplars
    assert format(ex.trace_id, "032x") == stored["trace_id"]
    assert dict(only(t, "synapse.call.duration").attributes) == {"synapse.outcome": "hangup"}


def test_every_moment_span_also_counts_and_keeps_only_allowed_labels(t, mem, monkeypatch):
    provider, _ = mem
    monkeypatch.setattr(tracing, "_moments", provider.get_tracer("synapse.moments"))
    tracing.emit_span("tool.call", {"synapse.tool.name": "check_balance", "synapse.tool.outcome": "ok",
                                    "synapse.tool.latency_s": 0.2}, call_id="c" * 32)
    moment, tool = only(t, "synapse.moments"), only(t, "synapse.tool.duration")
    assert dict(moment.attributes) == {"synapse.moment": "tool.call", "synapse.tool.outcome": "ok"} and moment.value == 1
    assert dict(tool.attributes) == {"gen_ai.tool.name": "check_balance", "synapse.tool.outcome": "ok"}
    assert tool.count == 1 and tool.sum == pytest.approx(0.2)
    assert "c" * 32 not in str([dict(p.attributes) for p in points(t, "synapse.moments") + points(t, "synapse.tool.duration")])
    [ex] = moment.exemplars
    assert ex.trace_id  # the moment's own span is the exemplar's trace


def test_moments_are_silent_when_telemetry_is_off(monkeypatch, mem):
    provider, exporter = mem
    monkeypatch.setattr(otel, "_current", None)
    monkeypatch.setattr(tracing, "_moments", provider.get_tracer("synapse.moments"))
    tracing.emit_span("tool.call", {"synapse.tool.name": "check_balance", "synapse.tool.latency_s": 0.2}, call_id="c" * 32)
    assert [s.name for s in exporter.get_finished_spans()] == ["tool.call"]


def test_a_new_escalation_counts_its_trigger_and_a_moved_one_does_not(t, tmp_path):
    e = Env(tmp_path / "e.db", hooks=Hooks())
    e.sign_in("u1", "not_ready", "break")  # nobody ready: the row stays open
    e.trigger()
    e.trigger(trigger="ai_flag", reason="guard_flag")  # the call has an open row: a move, not a new escalation
    e.trigger(call="b" * 32, trigger="ai_flag", reason="cannot_help")
    got = {k: p.value for k, p in series(t, "synapse.escalation.to_human").items()}
    assert got == {(("synapse.escalation.trigger", "caller_request"),): 1, (("synapse.escalation.trigger", "ai_flag"),): 1}


def test_a_fault_handoff_counts_once(t):
    from synapse.workers import human
    deps = SimpleNamespace(client=None, call_id="c1", mode="active", pump=None, engine=None, fault=None, fault_tries=0,
                           staff=None, fault_hold=True)
    human.start_fault_handoff(deps, SimpleNamespace())
    human.start_fault_handoff(deps, SimpleNamespace())
    p = only(t, "synapse.call.faults")
    assert p.value == 1 and dict(p.attributes) == {}


def test_cert_expiry_reports_seconds_left_per_kind(t, tmp_path):
    now = datetime.now(timezone.utc)
    ca = LocalCA.create(tmp_path / "ca", now)
    leaf = ca.issue(IDENTITIES["memory"], "server", now)
    client = ca.issue(IDENTITIES["memory"], "client", now - timedelta(hours=1))
    srv, cli = tmp_path / "srv", tmp_path / "cli"
    for d, issued in ((srv, leaf), (cli, client)):
        d.mkdir()
        (d / "tls.crt").write_bytes(issued.cert_pem)
        (d / "ca.crt").write_bytes(issued.ca_pem)
    env = {"TLS_SERVER_DIR": str(srv), "TLS_CLIENT_DIR": str(cli)}
    otel._cert_expiry(t.meter_provider.get_meter("test"), "memory", env)
    got = {dict(k)["synapse.cert.kind"]: p.value for k, p in series(t, "synapse.cert.expiry").items()}
    assert set(got) == {"server", "client", "ca"}
    assert got["server"] == pytest.approx(leaf.not_after.timestamp() - now.timestamp(), abs=5)
    assert got["client"] == pytest.approx(client.not_after.timestamp() - now.timestamp(), abs=5)
    assert got["client"] < got["server"]
    assert got["ca"] == pytest.approx(ca.not_after.timestamp() - now.timestamp(), abs=5)
    assert {dict(k)["synapse.cert.identity"] for k in series(t, "synapse.cert.expiry")} == {"memory"}
    env["TLS_CLIENT_DIR"] = str(tmp_path / "gone")  # a missing folder gives no point for it
    assert {dict(k)["synapse.cert.kind"] for k in series(t, "synapse.cert.expiry")} == {"server", "ca"}


def test_the_observer_reading_label_is_bounded(t):
    for i in range(200):
        otel.observer_reading("guard", "ok", f"agent_{i}", "v001")
    otel.observer_reading("sentiment", "angry", "Fraud Desk", None)
    got = points(t, "synapse.observer.readings")
    agents = {p.attributes["gen_ai.agent.name"] for p in got}
    assert len(agents - {"other"}) == otel.CAPS["gen_ai.agent.name"] and "other" in agents
    assert sum(p.value for p in got) == 201
    assert {p.attributes["synapse.prompt.version"] for p in got} == {"v001", ""}


def test_role_and_cap_are_domain_keys_with_their_shapes():
    assert otel.metric_attrs({"synapse.cap": "session_tokens", "synapse.role": "builder"}) == {
        "synapse.cap": "session_tokens", "synapse.role": "builder"}
    assert otel.metric_attrs({"synapse.cap": "alice@bank"}) == {"synapse.cap": "other"}
