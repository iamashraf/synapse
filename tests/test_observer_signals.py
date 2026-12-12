"""The observer's write path into call-state: POST /calls/{id}/signals (observer identity only, fixed enums, a masked reason,
one history row per turn) and the two supervisor alerts it feeds from the newest row per name (observer_frustrated,
observer_weak_quality)."""
import pytest

from test_callstate_staff_wiring import H, build, new, peer_client

NAMES = {"sentiment": ("calm", "frustrated", "angry", "distressed"), "quality": ("ok", "weak"),
         "guard": ("none", "low", "medium", "high", "error")}


@pytest.fixture
def world(tmp_path, monkeypatch):
    monkeypatch.setenv("ESCALATION_HUMANS", "1")  # /staff/monitor exists only then
    app, c, clk = build(tmp_path, monkeypatch)
    call = new(c, app)
    return app, call["call_id"], peer_client(app, "observer"), peer_client(app, "console")


def sig(pc, cid, name="sentiment", value="angry", turn=1, **kw):
    return pc.post(f"/calls/{cid}/signals", json={"turn": turn, "name": name, "value": value, **kw})


def alerts(console):
    r = console.get("/staff/monitor", headers=H)
    assert r.status_code == 200, r.text
    return [(a["kind"], a["call_id"], a["detail_code"]) for a in r.json()["alerts"]]


@pytest.mark.parametrize("peer", ["agent", "console", "ops", "memory", "knowledge", "browser", "control", None])
def test_only_the_observer_identity_posts_signals(world, peer):
    app, cid, _, _ = world
    r = sig(peer_client(app, peer), cid)
    assert r.status_code == 403
    assert not [e for e in app.state.store.events_after(0)[0] if e["kind"] == "call.signal"]


def test_the_observer_signal_lands_in_the_feed_with_its_reason_masked_again(world):
    app, cid, obs, _ = world
    assert sig(obs, cid, reason="raised voice, my pin is 4821").status_code == 200
    [e] = [e for e in app.state.store.events_after(0)[0] if e["kind"] == "call.signal"]
    assert e["call_id"] == cid and e["data"]["name"] == "sentiment" and e["data"]["value"] == "angry" and e["data"]["turn"] == 1
    assert e["data"]["reason"].startswith("raised voice") and "4821" not in e["data"]["reason"]


def test_every_turn_keeps_its_own_row_and_reason(world):
    app, cid, obs, _ = world
    sig(obs, cid, "sentiment", "angry", turn=1, reason="shouting")
    sig(obs, cid, "sentiment", "calm", turn=2, reason="thanked the agent")
    sig(obs, cid, "quality", "weak", turn=2, reason="no next step")
    rows = [e["data"] for e in app.state.store.events_after(0)[0] if e["kind"] == "call.signal"]
    assert [(d["name"], d["value"], d["turn"], d["reason"]) for d in rows] == [
        ("sentiment", "angry", 1, "shouting"), ("sentiment", "calm", 2, "thanked the agent"), ("quality", "weak", 2, "no next step")]
    latest = sorted((n, v) for c, n, v, _ in app.state.store.latest_signals() if c == cid)
    assert latest == [("quality", "weak"), ("sentiment", "calm")]


def test_a_forgotten_call_takes_its_signal_history_with_it(world):
    app, cid, obs, _ = world
    sig(obs, cid, reason="shouting")
    with app.state.store.tx():
        app.state.store.delete_call(cid)
    assert not [e for e in app.state.store.events_after(0)[0] if e["kind"] == "call.signal"]


@pytest.mark.parametrize("body", [
    {"name": "sentiment", "value": "furious"}, {"name": "quality", "value": "angry"}, {"name": "nope", "value": "ok"},
    {"name": "sentiment", "value": "ok"}, {"name": "sentiment", "value": "angry", "extra": 1}, {"name": "sentiment"},
    {"name": "sentiment", "value": "angry", "turn": -1}, {"name": "sentiment", "value": "angry", "reason": "x" * 201}])
def test_a_value_outside_the_enums_is_refused(world, body):
    app, cid, obs, _ = world
    assert obs.post(f"/calls/{cid}/signals", json={"turn": 1, **body}).status_code == 422
    assert not [e for e in app.state.store.events_after(0)[0] if e["kind"] == "call.signal"]


@pytest.mark.parametrize("name,value", [(n, v) for n, vs in NAMES.items() for v in vs])
def test_every_enum_value_is_accepted(world, name, value):
    _, cid, obs, _ = world
    assert sig(obs, cid, name, value).status_code == 200


def test_unknown_call_and_ended_call(world):
    app, cid, obs, _ = world
    assert sig(obs, "f" * 32).status_code == 404
    app.state.calls[cid]["state"] = "ended"
    assert sig(obs, cid).status_code == 409


def test_the_observer_reads_events_with_the_staff_token_and_nothing_else_of_staff(world):
    _, cid, obs, _ = world
    assert obs.get("/staff/events?after=0", headers=H).status_code == 200
    assert obs.get("/staff/events?after=0").status_code == 403
    for path in ("/staff/calls", f"/staff/calls/{cid}", "/staff/monitor", f"/calls/{cid}/state"):
        assert obs.get(path, headers=H).status_code == 403, path
    assert obs.post("/calls").status_code == 403


def test_frustrated_sentiment_raises_an_alert_and_a_calm_one_clears_it(world):
    _, cid, obs, con = world
    assert alerts(con) == []
    sig(obs, cid, "sentiment", "frustrated")
    assert alerts(con) == [("observer_frustrated", cid, "frustrated")]
    sig(obs, cid, "sentiment", "distressed", turn=2)
    assert alerts(con) == [("observer_frustrated", cid, "distressed")]
    sig(obs, cid, "sentiment", "calm", turn=3)
    assert alerts(con) == []


def test_weak_quality_raises_an_alert_and_ok_clears_it(world):
    _, cid, obs, con = world
    sig(obs, cid, "quality", "weak")
    assert alerts(con) == [("observer_weak_quality", cid, "weak")]
    sig(obs, cid, "sentiment", "calm", turn=2)
    assert alerts(con) == [("observer_weak_quality", cid, "weak")]
    sig(obs, cid, "quality", "ok", turn=3)
    assert alerts(con) == []


def test_the_alert_shape_and_an_ended_call_drops_it(world):
    app, cid, obs, con = world
    sig(obs, cid, "sentiment", "angry")
    [a] = con.get("/staff/monitor", headers=H).json()["alerts"]
    assert a["id"] and len(a["id"]) == 32 and a["caller_label"].startswith("Call ref ") and a["waited_seconds"] is None
    assert a["raised_at"].endswith("Z") and "text" not in a
    app.state.calls[cid]["state"] = "ended"
    assert alerts(con) == []


def test_the_observer_feed_client_header_is_accepted_by_the_real_feed(tmp_path, monkeypatch):
    from synapse.control.service import feed_client
    app, _, _ = build(tmp_path, monkeypatch)
    pc = peer_client(app, "observer")
    good = dict(feed_client("http://callstate:8800", H["X-Staff-Token"]).headers)
    assert pc.get("/staff/events?after=0", headers=good).status_code == 200
    assert pc.get("/staff/events?after=0", headers={"Authorization": f"Bearer {H['X-Staff-Token']}"}).status_code == 403


def test_a_reading_counts_once_by_observer_value_agent_and_version_never_by_call(world, monkeypatch):
    from opentelemetry.sdk.metrics.export import InMemoryMetricReader
    from opentelemetry.sdk.resources import Resource
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
    from opentelemetry.sdk._logs.export import InMemoryLogRecordExporter
    from synapse import otel
    reader = InMemoryMetricReader()
    monkeypatch.setattr(otel, "_current", otel.Telemetry(Resource.create({"service.name": "callstate"}), InMemorySpanExporter(), reader,
                                                          InMemoryLogRecordExporter()))
    _, cid, obs, _ = world
    sig(obs, cid, "sentiment", "angry", turn=1)
    sig(obs, cid, "sentiment", "angry", turn=2)
    sig(obs, cid, "supervisor", "none", turn=2)  # a decision, not a reading
    pts = [p for rm in reader.get_metrics_data().resource_metrics for sm in rm.scope_metrics for m in sm.metrics
           if m.name == "synapse.observer.readings" for p in m.data.data_points]
    [(p,)] = [(p,) for p in pts]
    assert p.value == 2 and dict(p.attributes) == {"synapse.observer": "sentiment", "synapse.observer.value": "angry",
                                                   "gen_ai.agent.name": "front_door", "synapse.prompt.version": "v001"}
