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


def test_a_budget_refusal_counts_the_budget_name_and_a_stray_key_becomes_other(t, tmp_path):
    store = UsageStore(str(tmp_path / "u.db"), lambda: 1_800_000_000.0)
    store.ensure_budgets({"daily-admin": (10, "day"), "cap": (10, "lifetime"), "alice@bank": (10, "day")})
    with pytest.raises(BudgetExceeded):
        store.reserve(["daily-admin"], 50)
    store.reserve(["cap"], 50, enforce=False)  # shadow: would refuse, sends
    with pytest.raises(BudgetExceeded):
        store.reserve(["alice@bank"], 50)  # not a config name: never a label
    got = series(t, "synapse.budget.refusals")
    assert set(got) == {(("synapse.budget.kind", "daily-admin"),), (("synapse.budget.kind", "other"),),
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
    for k in series(t, "synapse.cert.expiry"):
        assert all(otel.DOMAIN_KEYS[name].fullmatch(v) for name, v in k), k


def test_the_cert_labels_keep_their_shapes(t):
    """The gauge's labels come from code today; the shapes keep a stray value (a renamed kind, a path, a SPIFFE id) off Prometheus."""
    for kind in ("server", "client", "ca"):
        assert otel.metric_attrs({"synapse.cert.kind": kind}) == {"synapse.cert.kind": kind}
    for kind in ("leaf", "CA", "ca ", "", "server|client"):
        assert otel.metric_attrs({"synapse.cert.kind": kind}) == {"synapse.cert.kind": "other"}, kind
    for ident in ("memory", "otel-collector", "a" + "b" * 39):
        assert otel.metric_attrs({"synapse.cert.identity": ident}) == {"synapse.cert.identity": ident}
    for ident in ("Memory", "otel_collector", "a" * 41, "1x", "spiffe://synapse/memory", ""):
        assert otel.metric_attrs({"synapse.cert.identity": ident}) == {"synapse.cert.identity": "other"}, ident


def test_the_observer_reading_label_is_bounded(t):
    for i in range(200):
        otel.observer_reading("guard", "ok", f"agent_{i}", "v001")
    otel.observer_reading("sentiment", "angry", "Fraud Desk", None)
    got = points(t, "synapse.observer.readings")
    agents = {p.attributes["gen_ai.agent.name"] for p in got}
    assert len(agents - {"other"}) == otel.CAPS["gen_ai.agent.name"] and "other" in agents
    assert sum(p.value for p in got) == 201
    assert {p.attributes["synapse.prompt.version"] for p in got} == {"v001", ""}


def test_role_and_cap_are_metric_keys_with_their_shapes():
    assert {"synapse.cap", "synapse.role"} <= otel.METRIC_KEYS and not {"synapse.cap", "synapse.role"} & set(otel.DOMAIN_KEYS)
    assert otel.metric_attrs({"synapse.cap": "session_tokens", "synapse.role": "builder"}) == {
        "synapse.cap": "session_tokens", "synapse.role": "builder"}
    assert otel.metric_attrs({"synapse.cap": "alice@bank"}) == {"synapse.cap": "other"}
    # the observer's and the judge's roles keep their names (cost by role), free text does not
    assert otel.metric_attrs({"synapse.role": "observer.quality"}) == {"synapse.role": "observer.quality"}
    assert otel.metric_attrs({"synapse.role": "eval.judge"}) == {"synapse.role": "eval.judge"}
    assert otel.metric_attrs({"synapse.role": "Alice Smith"}) == {"synapse.role": "other"}


def test_a_soft_limit_crossing_counts_through_the_cap_shape(t):
    otel.assistant_soft_limit("session_tokens")
    otel.assistant_soft_limit("alice@bank")
    assert sorted((p.attributes["synapse.cap"], p.value) for p in points(t, "synapse.assistant.soft_limit")) == [
        ("other", 1), ("session_tokens", 1)]


# --- fix round: review of ae51b201 ---

def _events(t):
    return {k: p.value for k, p in series(t, "synapse.call.events").items()}


def test_a_rolled_back_end_counts_once_when_the_retry_commits(t, call_env, monkeypatch):
    app, c, _, _ = call_env
    call = c.post("/calls").json()
    store, real = app.state.store, app.state.store.save_call
    boom = {"on": True}

    def flaky(*a, **k):
        if boom["on"]:
            raise store_error()
        return real(*a, **k)

    def store_error():
        import sqlite3
        import psycopg
        return sqlite3.OperationalError("gone") if store.backend == "sqlite" else psycopg.OperationalError("gone")
    monkeypatch.setattr(store, "save_call", flaky)
    assert _call_ends(c, call["call_id"], call).status_code == 503
    boom["on"] = False
    assert _call_ends(c, call["call_id"], call).status_code == 200
    assert _events(t)[(("synapse.call.event", "ended"), ("synapse.outcome", "hangup"))] == 1
    assert only(t, "synapse.call.duration").count == 1


def test_a_failed_dispatch_counts_no_start_and_leaves_no_exemplar(t, call_env):
    app, c, _, cap = call_env

    def boom(*a):
        raise RuntimeError("down")
    cap.dispatch = boom
    assert c.post("/calls").status_code == 502
    assert _events(t) == {}
    assert all(not p.exemplars for p in points(t, "synapse.call.events"))


class _Bud:
    def __init__(self, mode=None):
        self.mode, self.cap_usd, self.period = mode, 0.0001, "lifetime"

    def matches(self, mode, role, cloud):
        return self.mode in (None, mode)


def _req(model="claude-haiku-5-5"):
    return SimpleNamespace(role="observer", model=model, data_leaves_machine=True)


@pytest.mark.parametrize("enforce,outcome", [("on", None), ("shadow", "shadow")])
def test_a_live_refusal_counts_its_budget_name(t, tmp_path, monkeypatch, enforce, outcome):
    from synapse.usage_store import Ledger
    monkeypatch.setattr(usage, "_PROCESS", usage.UsageScope(usage.ExecMode.LIVE, "control"))
    led = Ledger(str(tmp_path / "l.db"), {"Live-Obs": _Bud("live")}, enforce)
    led.gate(_req(), {"max_tokens": 10, "messages": []}).settle(500)
    led.flush()
    led.refresh_live()
    if enforce == "on":
        with pytest.raises(BudgetExceeded):
            led.gate(_req(), {"max_tokens": 10})
    else:
        led.gate(_req(), {"max_tokens": 10})
    want = (("synapse.budget.kind", "Live-Obs"),) + ((("synapse.outcome", outcome),) if outcome else ())
    assert {k: p.value for k, p in series(t, "synapse.budget.refusals").items()} == {want: 1}


def test_an_unpriced_model_refusal_counts_once_per_budget(t, tmp_path):
    from synapse.usage_store import Ledger
    led = Ledger(str(tmp_path / "l.db"), {"a": _Bud(), "b": _Bud()}, "on")
    with pytest.raises(BudgetExceeded):
        led.gate(_req("no-such-model"), {"max_tokens": 10})
    assert {k: p.value for k, p in series(t, "synapse.budget.refusals").items()} == {
        (("synapse.budget.kind", "a"),): 1, (("synapse.budget.kind", "b"),): 1}


def test_a_moment_label_outside_the_moment_list_is_dropped(t, mem, monkeypatch):
    provider, _ = mem
    monkeypatch.setattr(tracing, "_moments", provider.get_tracer("synapse.moments"))
    attrs = {"synapse.tool.outcome": "ok"}
    span = provider.get_tracer("x").start_span("s")
    tracing._count_moment("tool.call", attrs | {"gen_ai.agent.name": "front_door", "gen_ai.tool.name": "x"}, span)
    assert dict(only(t, "synapse.moments").attributes) == {"synapse.moment": "tool.call", "synapse.tool.outcome": "ok"}


def test_an_escalation_rolled_back_after_its_commit_counts_nothing(t, tmp_path):
    e = Env(tmp_path / "e.db", hooks=Hooks())
    e.sign_in("u1", "not_ready", "break")
    real = e.eng._queue_event

    def boom(qid):
        raise RuntimeError("after the put")
    e.eng._queue_event = boom
    with pytest.raises(RuntimeError):
        e.trigger()
    e.eng._queue_event = real
    assert points(t, "synapse.escalation.to_human") == []


def test_a_supervisor_takeover_from_the_ai_counts_as_an_escalation(t, tmp_path):
    e = Env(tmp_path / "e.db", hooks=Hooks())
    e.sign_in("sup", "ready")
    e.eng.take_over(CALL, "sup", ai=("front_door", "voice", {}))
    got = {k: p.value for k, p in series(t, "synapse.escalation.to_human").items()}
    assert got == {(("synapse.escalation.trigger", "supervisor_flag"),): 1}


def test_the_cert_ca_gauge_reports_the_nearer_end(t, tmp_path):
    now = datetime.now(timezone.utc)
    near, far = LocalCA.create(tmp_path / "ca1", now), LocalCA.create(tmp_path / "ca2", now + timedelta(days=30))
    assert near.not_after != far.not_after
    for name, ca in (("srv", far), ("cli", near)):  # last-wins would pick the near CA, so order both ways
        d = tmp_path / name
        d.mkdir()
        (d / "ca.crt").write_bytes(ca.issue(IDENTITIES["memory"], "server", now).ca_pem)
    env = {"TLS_SERVER_DIR": str(tmp_path / "srv"), "TLS_CLIENT_DIR": str(tmp_path / "cli")}
    otel._cert_expiry(t.meter_provider.get_meter("test"), "memory", env)
    [p] = points(t, "synapse.cert.expiry")
    assert p.value == pytest.approx(near.not_after.timestamp() - now.timestamp(), abs=5)
    env["TLS_SERVER_DIR"], env["TLS_CLIENT_DIR"] = env["TLS_CLIENT_DIR"], env["TLS_SERVER_DIR"]  # the other order
    [p] = points(t, "synapse.cert.expiry")
    assert p.value == pytest.approx(near.not_after.timestamp() - now.timestamp(), abs=5)


def test_the_budget_kind_shape_is_the_configs_budget_name_shape():
    from synapse.providers.config import ENTRY_NAME
    assert otel.DOMAIN_KEYS["synapse.budget.kind"] is ENTRY_NAME
    assert otel.metric_attrs({"synapse.budget.kind": "Daily-Cap_2"}) == {"synapse.budget.kind": "Daily-Cap_2"}
    assert otel.metric_attrs({"synapse.budget.kind": "a:b@c"}) == {"synapse.budget.kind": "other"}


def test_a_moment_dropped_before_it_is_built_is_no_moment(t, mem, monkeypatch):
    provider, exporter = mem
    monkeypatch.setattr(tracing, "_moments", provider.get_tracer("synapse.moments"))
    monkeypatch.setattr(tracing, "_stored", lambda _: None)  # a call with no stored root: emit_span returns before any span exists
    tracing.emit_span("tool.call", {"synapse.tool.outcome": "ok"}, call_id="c" * 32)
    assert exporter.get_finished_spans() == () and points(t, "synapse.moments") == []


def test_stored_root_gives_a_context_only_for_two_valid_ids():
    ctx = tracing.stored_root("a" * 32, "b" * 16)
    sc = tracing.trace.get_current_span(ctx).get_span_context()
    assert (format(sc.trace_id, "032x"), format(sc.span_id, "016x")) == ("a" * 32, "b" * 16)
    for bad in (("a" * 32, ""), ("a" * 32, None), ("a" * 32, "0" * 16), ("", "b" * 16), ("0" * 32, "b" * 16), ("zz", "b" * 16)):
        assert tracing.stored_root(*bad) == tracing.otel_context.Context()


def test_stored_root_never_falls_back_to_the_ambient_span(t, mem):
    """An old row's end inside a sampled request span records its duration with no exemplar: the ambient span is the finishing
    request's, not the call's trace."""
    provider, _ = mem
    with provider.get_tracer("t").start_as_current_span("request") as ambient:
        assert ambient.get_span_context().trace_flags.sampled
        for bad in (("a" * 32, ""), ("a" * 32, None), ("", "b" * 16)):
            assert tracing.trace.get_current_span(tracing.stored_root(*bad)) is tracing.trace.INVALID_SPAN
        otel.observe(__name__, "synapse.call.duration", 1.0, {"synapse.outcome": "hangup"}, unit="s",
                     context=tracing.stored_root("a" * 32, ""))
    assert only(t, "synapse.call.duration").count == 1 and only(t, "synapse.call.duration").exemplars == []


def test_an_old_row_with_no_span_id_gives_the_end_no_exemplar(t, call_env):
    app, c, _, _ = call_env
    call = c.post("/calls").json()
    app.state.calls[call["call_id"]]["trace_span"] = ""
    _call_ends(c, call["call_id"], call)
    assert only(t, "synapse.call.duration").exemplars == []


def test_an_unexported_moment_counts_once_with_no_exemplar_and_an_exported_one_has_its_trace(t, mem, monkeypatch):
    provider, _ = mem
    monkeypatch.setattr(tracing, "_moments", None)  # no provider: the global tracer's span is a no-op, nothing exported
    tracing.emit_span("tool.call", {"synapse.tool.outcome": "error", "synapse.tool.latency_s": 0.1}, call_id="c" * 32)
    monkeypatch.setattr(tracing, "_moments", provider.get_tracer("synapse.moments"))
    tracing.emit_span("tool.call", {"synapse.tool.outcome": "ok", "synapse.tool.latency_s": 0.1}, call_id="c" * 32)
    got = {dict(p.attributes)["synapse.tool.outcome"]: p for p in points(t, "synapse.moments")}
    assert {k: p.value for k, p in got.items()} == {"ok": 1, "error": 1} and not got["error"].exemplars and got["ok"].exemplars
    assert sum(p.count for p in points(t, "synapse.tool.duration")) == 2  # the tool time counts for both


def test_a_takeover_from_the_ai_rolled_back_after_its_commit_counts_nothing(t, tmp_path):
    e = Env(tmp_path / "e.db", hooks=Hooks())
    e.sign_in("sup", "ready")

    def boom(qid):
        raise RuntimeError("after the put")
    e.eng._queue_event = boom
    with pytest.raises(RuntimeError):
        e.eng.take_over(CALL, "sup", ai=("front_door", "voice", {}))
    assert points(t, "synapse.escalation.to_human") == []


def _counts(t):
    return {k: p.value for k, p in series(t, "synapse.budget.refusals").items()}


@pytest.mark.parametrize("enforce,outcome", [("on", None), ("shadow", "shadow")])
def test_an_unusable_ledger_counts_one_unavailable_refusal(t, tmp_path, enforce, outcome):
    from synapse.usage_store import Ledger, StoreUnreadable
    want = {(("synapse.budget.kind", "unavailable"),) + ((("synapse.outcome", outcome),) if outcome else ()): 1}
    led = Ledger(None, {"a": _Bud(), "b": _Bud()}, enforce)  # no path: no store
    if enforce == "on":
        with pytest.raises(StoreUnreadable):
            led.gate(_req(), {"max_tokens": 10})
    else:
        led.gate(_req(), {"max_tokens": 10})
    assert _counts(t) == want


def test_a_ledger_that_raises_sqlite_counts_one_unavailable_refusal(t, tmp_path, monkeypatch):
    import sqlite3
    from synapse.usage_store import Ledger, StoreUnreadable, UsageStore
    led = Ledger(str(tmp_path / "l.db"), {"a": _Bud()}, "on")

    def boom(*a, **k):
        raise sqlite3.OperationalError("locked")
    monkeypatch.setattr(UsageStore, "reserve", boom)
    with pytest.raises(StoreUnreadable):
        led.gate(_req(), {"max_tokens": 10})
    assert _counts(t) == {(("synapse.budget.kind", "unavailable"),): 1}


@pytest.mark.parametrize("enforce,outcome", [("on", None), ("shadow", "shadow")])
def test_live_with_unknown_status_counts_unavailable_once_not_a_budget_name(t, tmp_path, monkeypatch, enforce, outcome):
    from synapse.usage_store import Ledger, StoreUnreadable
    monkeypatch.setattr(usage, "_PROCESS", usage.UsageScope(usage.ExecMode.LIVE, "control"))
    led = Ledger(str(tmp_path / "l.db"), {"a": _Bud("live"), "b": _Bud("live")}, enforce)
    led._ensure_thread()
    led._live, led._live_at = {"a": None, "b": None}, 1.0
    if enforce == "on":
        with pytest.raises(StoreUnreadable):
            led.gate(_req(), {"max_tokens": 10})
    else:
        led.gate(_req(), {"max_tokens": 10})
    assert _counts(t) == {(("synapse.budget.kind", "unavailable"),) + ((("synapse.outcome", outcome),) if outcome else ()): 1}


@pytest.mark.parametrize("enforce,outcome", [("on", None), ("shadow", "shadow")])
def test_overlapping_live_budgets_each_count_one_refusal_of_one_request(t, tmp_path, monkeypatch, enforce, outcome):
    from synapse.usage_store import Ledger
    monkeypatch.setattr(usage, "_PROCESS", usage.UsageScope(usage.ExecMode.LIVE, "control"))
    led = Ledger(str(tmp_path / "l.db"), {"a": _Bud("live"), "b": _Bud("live"), "c": _Bud("live")}, enforce)
    led._ensure_thread()
    led._live, led._live_at = {"a": True, "b": True, "c": False}, 1.0
    if enforce == "on":
        with pytest.raises(BudgetExceeded):
            led.gate(_req(), {"max_tokens": 10})
    else:
        led.gate(_req(), {"max_tokens": 10})
    extra = (("synapse.outcome", outcome),) if outcome else ()
    assert _counts(t) == {(("synapse.budget.kind", "a"),) + extra: 1, (("synapse.budget.kind", "b"),) + extra: 1}


def test_a_budget_cannot_take_the_name_the_unavailable_refusal_uses(tmp_path):
    from synapse.providers.config import ConfigError, load_config
    p = tmp_path / "providers.toml"
    p.write_text('default="a"\n[providers.a]\nkind="openai-compatible"\nmodel="m"\nbase_url="http://127.0.0.1:11434/v1"\n'
                 '[budgets.unavailable]\ncap_usd=1\n')
    with pytest.raises(ConfigError, match="unavailable"):
        load_config(p)


@pytest.mark.parametrize("name", ["Unavailable", "UNAVAILABLE", "unavailable ", " unavailable", "unavailable\n"])
def test_no_case_or_space_variant_of_unavailable_is_a_budget_name(tmp_path, name):
    from synapse.providers.config import ConfigError, load_config
    p = tmp_path / "providers.toml"
    p.write_text('default="a"\n[providers.a]\nkind="openai-compatible"\nmodel="m"\nbase_url="http://127.0.0.1:11434/v1"\n'
                 f'[budgets."{name.replace(chr(10), chr(92) + "n")}"]\ncap_usd=1\n')
    with pytest.raises(ConfigError):
        load_config(p)


def test_a_reservation_over_two_budgets_in_enforce_counts_both_and_still_refuses_on_the_first(t, tmp_path):
    store = UsageStore(str(tmp_path / "u.db"), lambda: 1_800_000_000.0)
    store.ensure_budgets({"a": (10, "day"), "b": (10, "day"), "c": (1000, "day")})
    with pytest.raises(BudgetExceeded, match="budget a "):
        store.reserve(["a", "b", "c"], 50)
    assert _counts(t) == {(("synapse.budget.kind", "a"),): 1, (("synapse.budget.kind", "b"),): 1}
    assert store.status(["c"])["c"][1] == 0  # nothing reserved


def test_a_refused_moment_counts_its_reason(t, mem, monkeypatch):
    """A flow step's refusal has no latency, so only the moment counts it; its reason is a bounded label."""
    provider, _ = mem
    monkeypatch.setattr(tracing, "_moments", provider.get_tracer("synapse.moments"))
    tracing.emit_span("tool.refused", {"synapse.tool.name": "x", "synapse.tool.outcome": "refused",
                                       "synapse.tool.reason": "tool_not_in_step"})
    assert dict(only(t, "synapse.moments").attributes) == {
        "synapse.moment": "tool.refused", "synapse.tool.outcome": "refused", "synapse.tool.reason": "tool_not_in_step"}
    assert otel.DOMAIN_KEYS["synapse.tool.reason"].fullmatch("tool_bad_params")
