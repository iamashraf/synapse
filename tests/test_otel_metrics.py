"""otel.count / otel.observe: the label allow-list, value shapes and caps, and exemplars without dropped attributes."""
import pytest
from opentelemetry.exporter.otlp.proto.common.metrics_encoder import encode_metrics
from opentelemetry.sdk._logs.export import InMemoryLogRecordExporter
from opentelemetry.sdk.metrics.export import InMemoryMetricReader, MetricExporter, MetricExportResult
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider

from synapse import otel


@pytest.fixture
def t(monkeypatch):
    reader = InMemoryMetricReader()
    tel = otel.Telemetry(Resource.create({"service.name": "memory", "service.instance.id": "i1"}),
                         reader, InMemoryLogRecordExporter())
    tel.reader = reader
    monkeypatch.setattr(otel, "_current", tel)
    monkeypatch.setattr(otel, "_seen", {})  # distinct values seen are per process: each test starts empty
    yield tel
    tel.logger_provider.shutdown()


def points(tel, name):
    data = tel.reader.get_metrics_data()
    return [p for rm in data.resource_metrics for sm in rm.scope_metrics for m in sm.metrics if m.name == name
            for p in m.data.data_points]


class Captured(MetricExporter):
    def __init__(self):
        super().__init__(preferred_temporality={int: "delta"}, preferred_aggregation={int: "agg"})
        self.batches, self.calls = [], []

    def export(self, metrics_data, timeout_millis=10_000, **kwargs):
        self.batches.append(metrics_data)
        return MetricExportResult.SUCCESS

    def force_flush(self, timeout_millis=10_000):
        self.calls.append(("force_flush", timeout_millis))
        return True

    def shutdown(self, timeout_millis=30_000, **kwargs):
        self.calls.append(("shutdown", timeout_millis))


def exemplars(data, name):
    return [e for rm in data.resource_metrics for sm in rm.scope_metrics for m in sm.metrics if m.name == name
            for p in m.data.data_points for e in p.exemplars]


def test_count_and_observe_do_nothing_when_off(monkeypatch):
    monkeypatch.setattr(otel, "_current", None)
    otel.count("t", "synapse.x", attrs={"synapse.outcome": "ok"}, unit="1")
    otel.observe("t", "synapse.y", 1.5, unit="s")


def test_unknown_keys_are_dropped(t):
    otel.count("t", "synapse.x", attrs={"call_id": "abc", "synapse.outcome": "ok"}, unit="1")
    [p] = points(t, "synapse.x")
    assert dict(p.attributes) == {"synapse.outcome": "ok"} and p.value == 1


def test_domain_keys_take_the_span_shapes_from_tracing():
    from synapse import tracing
    for key in ("synapse.tool.outcome", "synapse.tool.kind", "synapse.guard.verdict", "synapse.flow.node_status",
                "synapse.handoff.from", "synapse.handoff.to"):
        assert otel.DOMAIN_KEYS[key] is tracing._SHAPE[key]
    assert not set(otel.DOMAIN_KEYS) & otel.METRIC_KEYS


def test_a_value_must_match_its_whole_shape(t):
    assert otel.metric_attrs({"synapse.tool.outcome": "okay", "synapse.call.event": "started",
                              "synapse.cert.kind": "ca", "http.response.status_code": 200}) == {
        "synapse.tool.outcome": "other", "synapse.call.event": "started", "synapse.cert.kind": "ca",
        "http.response.status_code": 200}


def test_free_text_and_overflow_values_become_other(t):
    assert otel.metric_attrs({"gen_ai.agent.name": "Fraud Desk"}) == {"gen_ai.agent.name": "other"}
    for i in range(35):
        otel.count("t", "synapse.agent.runs", attrs={"gen_ai.agent.name": f"agent_{i}"}, unit="1")
    values = {p.attributes["gen_ai.agent.name"] for p in points(t, "synapse.agent.runs")}
    assert len(values - {"other"}) == otel.CAPS["gen_ai.agent.name"] == 30 and "other" in values
    # a value already seen keeps its label after the cap is reached; any other key is capped at DEFAULT_CAP
    assert otel.metric_attrs({"gen_ai.agent.name": "agent_0"}) == {"gen_ai.agent.name": "agent_0"}
    kept = {otel.metric_attrs({"synapse.moment": f"m{i}"})["synapse.moment"] for i in range(60)}
    assert len(kept - {"other"}) == otel.DEFAULT_CAP


def test_an_exemplar_carries_the_trace_id_and_no_dropped_attribute(t):
    tracer = TracerProvider().get_tracer("test")
    with tracer.start_as_current_span("turn") as span:
        otel.observe("t", "synapse.turn.seconds", 0.2, attrs={"synapse.outcome": "ok", "call_id": "c1"}, unit="s")
        # a raw instrument (livekit's, a library's) passes its own attributes: the View drops call_id from the point
        t.server_duration.record(0.1, {"http.route": "/x", "call_id": "c1"})
    data = t.reader.get_metrics_data()
    # the SDK keeps the record-time attributes the View dropped as the exemplar's filtered_attributes
    [raw] = exemplars(data, "http.server.request.duration")
    assert raw.filtered_attributes == {"call_id": "c1"}

    inner = Captured()
    assert otel._PlainExemplars(inner).export(data) is MetricExportResult.SUCCESS
    [out] = inner.batches
    [mine] = exemplars(out, "synapse.turn.seconds")
    [theirs] = exemplars(out, "http.server.request.duration")
    assert mine.trace_id == theirs.trace_id == span.get_span_context().trace_id
    assert not mine.filtered_attributes and not theirs.filtered_attributes
    assert "c1" not in str(encode_metrics(out))  # what the OTLP exporter would send


def test_plain_exemplars_passes_the_inner_exporter_through():
    inner = Captured()
    plain = otel._PlainExemplars(inner)
    assert plain._preferred_temporality == {int: "delta"} and plain._preferred_aggregation == {int: "agg"}
    assert plain.force_flush(5) is True
    plain.shutdown(7)
    assert inner.calls == [("force_flush", 5), ("shutdown", 7)]


def test_helpers_never_raise(t, monkeypatch):
    warned = []
    monkeypatch.setattr(otel, "warn_limited", lambda site, e: warned.append(type(e).__name__))

    def broken(*a, **kw):
        raise RuntimeError("no meter")
    monkeypatch.setattr(t.meter_provider, "get_meter", broken)
    otel.count("t", "synapse.x", attrs={"synapse.outcome": "ok"}, unit="1")
    otel.observe("t", "synapse.y", 1.0, unit="s", buckets=(1.0, 2.0))
    assert warned == ["RuntimeError", "RuntimeError"]


def test_instruments_are_cached_by_scope_and_name(t):
    otel.observe("t", "synapse.y", 1.0, unit="s", buckets=(1.0, 2.0))
    otel.observe("t", "synapse.y", 3.0, unit="s", buckets=(1.0, 2.0))
    [p] = points(t, "synapse.y")
    assert p.count == 2 and list(p.explicit_bounds) == [1.0, 2.0]
    assert set(t.instruments) == {("t", "synapse.y")}


# ---- one span set per request: the request metric's exemplar is the Langfuse trace

CALL_ID = "b" * 32
CALL_TRACE = int("c" * 32, 16)
STORED_SPAN = int("d" * 16, 16)


def _call_app(provider, stored=None, authed=True, inside=None, emit_first=False, staff=False):
    """authed: True marks this call authenticated, a string marks that call id instead, False marks nothing."""
    from fastapi import FastAPI, Request

    from synapse import tracing
    app = FastAPI()

    @app.get("/calls/{call_id}/state")
    @app.get("/staff/calls/{call_id}/state")
    @app.post("/staff/calls/{call_id}/state")  # a staff action: a read exports no request span
    def state(call_id: str, request: Request):
        def emit():
            if inside is not None:
                from opentelemetry import trace
                inside.append(trace.get_current_span().get_span_context().trace_id)
                tracing.emit_span("flow.node", {}, call_id)
                otel._current.client_duration.record(0.1, {})  # as the httpx patch records an outgoing call here
        if emit_first:
            emit()
        if staff:
            tracing.staff_authed()
        elif authed and stored is None:  # a service with no stored trace (memory): call-state named the call's root
            tracing.join_call(call_id, f"00-{CALL_TRACE:032x}-{STORED_SPAN:016x}-01")
        elif authed:
            request.scope[tracing.CALL_AUTHED] = call_id if authed is True else authed
        if not emit_first:
            emit()
        return {}

    tracing.trace_requests(app, "callstate", provider,
                           stored_trace=(lambda cid: None) if stored == "unknown" else
                           (lambda cid: (f"{CALL_TRACE:032x}", "d" * 16)) if stored else None)
    tracing.use_moments(provider)
    return otel.instrument(app)


def _get_call(app, prefix="", method="get"):
    import asyncio

    import httpx

    async def go():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://callstate") as c:
            return (await getattr(c, method)(f"{prefix}/calls/{CALL_ID}/state")).status_code
    return asyncio.run(go())


def _request_exemplar(t):
    [e] = exemplars(t.reader.get_metrics_data(), "http.server.request.duration")
    return e


def test_the_request_metric_exemplar_is_the_langfuse_trace(t, mem):
    provider, exp = mem
    assert _get_call(_call_app(provider)) == 200
    [span] = exp.get_finished_spans()
    assert _request_exemplar(t).trace_id == span.context.trace_id == CALL_TRACE


def test_a_joined_call_request_exemplar_is_the_call_trace(t, mem):
    provider, exp = mem
    assert _get_call(_call_app(provider, stored=True)) == 200
    [span] = exp.get_finished_spans()
    assert span.context.trace_id == CALL_TRACE == _request_exemplar(t).trace_id


def _moments(exp):
    return [s for s in exp.get_finished_spans() if s.name == "flow.node"]


def test_work_inside_a_call_route_sees_the_call_trace(t, mem):
    provider, exp = mem
    inside = []
    assert _get_call(_call_app(provider, stored=True, inside=inside)) == 200
    assert inside == [CALL_TRACE]
    [moment] = _moments(exp)
    # on the call's stored root span, never on the request's unexported scratch span
    assert moment.context.trace_id == CALL_TRACE and moment.parent.span_id == STORED_SPAN


def test_a_client_metric_inside_a_call_route_never_points_at_an_unexported_span(t, mem):
    provider, exp = mem
    assert _get_call(_call_app(provider, stored=True, inside=[])) == 200
    ids = {(s.context.trace_id, s.context.span_id) for s in exp.get_finished_spans()}
    seen = [(e.trace_id, e.span_id) for e in exemplars(t.reader.get_metrics_data(), "http.client.request.duration")]
    assert [e for e in seen if e not in ids] == []


def test_an_unauthenticated_call_request_exports_nothing(t, mem):
    provider, exp = mem
    inside = []
    assert _get_call(_call_app(provider, stored=True, authed=False, inside=inside)) == 200
    assert inside == [CALL_TRACE]  # the log line's trace id is the call's: see docs/tech/tracing.md
    assert exp.get_finished_spans() == ()  # neither the request span nor the moment, not even as a throwaway root
    [p] = points(t, "http.server.request.duration")
    assert p.exemplars == []


def test_a_moment_emitted_before_the_credential_check_is_not_exported(t, mem):
    provider, exp = mem
    assert _get_call(_call_app(provider, stored=True, inside=[], emit_first=True)) == 200
    [request] = exp.get_finished_spans()
    assert request.context.trace_id == CALL_TRACE  # the request itself authenticated afterwards and joined
    assert _moments(exp) == []


@pytest.mark.parametrize("staff", [False, True])
def test_a_request_for_a_call_with_no_stored_trace_exports_nothing_even_marked(t, mem, staff):
    provider, exp = mem
    inside = []
    assert _get_call(_call_app(provider, stored="unknown", inside=inside, staff=staff), "/staff" if staff else "") == 200
    assert inside != [] and exp.get_finished_spans() == ()


def test_a_marker_for_another_call_does_not_authorise_this_one(t, mem):
    provider, exp = mem
    assert _get_call(_call_app(provider, stored=True, inside=[], authed="a" * 32)) == 200
    assert exp.get_finished_spans() == ()


def test_a_moment_for_another_call_inside_an_authenticated_route_is_not_exported(t, mem):
    from opentelemetry import context as otel_context

    from synapse import tracing
    provider, exp = mem
    tracing.use_moments(provider)
    scope = {tracing.CALL_AUTHED: CALL_ID, tracing.CALL_ROOT: (otel_context.Context(), None)}
    token = tracing._REQUEST_CALL.set((scope, CALL_ID))
    try:
        tracing.emit_span("flow.node", {}, "a" * 32)
        assert _moments(exp) == []
        tracing.emit_span("flow.node", {}, CALL_ID)
        assert len(_moments(exp)) == 1
    finally:
        tracing._REQUEST_CALL.reset(token)


@pytest.mark.parametrize("method", ["get", "post"])
def test_a_staff_checked_request_puts_its_moments_in_the_call_trace_and_its_span_stays_out(t, mem, method):
    provider, exp = mem
    assert _get_call(_call_app(provider, stored=True, inside=[], staff=True), "/staff", method) == 200
    requests = [s for s in exp.get_finished_spans() if s.name != "flow.node"]
    if method == "get":
        assert requests == []  # a staff read: no request span, so no second trace in the call's session
    else:
        [request] = requests
        assert request.context.trace_id != CALL_TRACE and request.parent is None  # a staff action: a root linked to the call
        assert [link.context.trace_id for link in request.links] == [CALL_TRACE]
    [moment] = _moments(exp)
    assert moment.context.trace_id == CALL_TRACE and moment.parent.span_id == STORED_SPAN


def test_a_staff_route_without_the_staff_check_exports_nothing(t, mem):
    provider, exp = mem
    assert _get_call(_call_app(provider, stored=True, inside=[], authed=False), "/staff") == 200
    assert exp.get_finished_spans() == ()


def test_the_staff_token_check_marks_the_request(tmp_path, monkeypatch):
    from synapse import tracing
    from synapse.callstate.staff_auth import staff_auth
    f = tmp_path / "staff"
    f.write_text("s" * 40 + "\n")
    f.chmod(0o600)
    monkeypatch.setenv("STAFF_TOKEN_FILE", str(f))
    check = staff_auth(type("C", (), {"wall": staticmethod(lambda: 0.0), "audit": staticmethod(lambda *a: None)})())
    scope = {}
    token = tracing._REQUEST_CALL.set((scope, CALL_ID))
    try:
        with pytest.raises(Exception):
            check("wrong")
        assert tracing.STAFF_AUTHED not in scope
        check("s" * 40)
        assert scope[tracing.STAFF_AUTHED] == CALL_ID
    finally:
        tracing._REQUEST_CALL.reset(token)
    check("s" * 40)  # outside a call request: nothing to mark, never raises


def test_setup_exports_no_spans(monkeypatch):
    import logging

    from opentelemetry import trace
    monkeypatch.setattr(otel, "_current", None)
    monkeypatch.setattr(otel.metrics, "set_meter_provider", lambda p: None)  # the global meter is set once per process
    before, handlers, tel = trace.get_tracer_provider(), list(logging.getLogger().handlers), None
    try:
        tel = otel.setup("agent", env={"OTEL_EXPORTER_OTLP_ENDPOINT": "http://127.0.0.1:9"}, global_meter=True)
        assert trace.get_tracer_provider() is before
        assert not hasattr(tel, "tracer_provider") and not hasattr(tel, "span_processor") and not hasattr(tel, "tracer")
        assert not hasattr(otel, "export_spans")
    finally:
        logging.getLogger().handlers = handlers
        if tel is not None:
            tel.meter_provider.shutdown(timeout_millis=100)
            tel.logger_provider.shutdown()


@pytest.mark.parametrize("made", [False, True])
def test_a_client_metric_inside_a_call_creation_never_points_at_an_unexported_span(t, mem, made):
    """A creation request's span exports only if it made a call, known at its end; an outgoing call measured inside it
    (a dispatch that then failed, say) gets no exemplar either way, so none can name a span that never exported."""
    from fastapi import FastAPI, Response

    from synapse import tracing
    provider, exp = mem
    app, stored = FastAPI(), {}

    @app.post("/calls")
    def create():
        from opentelemetry import trace
        sc = trace.get_current_span().get_span_context()
        tracing.set_call(CALL_ID)
        otel._current.client_duration.record(0.1, {})  # as the httpx patch records the dispatch call here
        if made:
            stored[CALL_ID] = (format(sc.trace_id, "032x"), format(sc.span_id, "016x"))
        return Response(status_code=200 if made else 502)

    tracing.trace_requests(app, "callstate", provider, stored_trace=stored.get)
    import asyncio

    import httpx

    async def go():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=otel.instrument(app)), base_url="http://callstate") as c:
            return (await c.post("/calls")).status_code
    assert asyncio.run(go()) == (200 if made else 502)
    assert len(exp.get_finished_spans()) == (1 if made else 0)
    assert exemplars(t.reader.get_metrics_data(), "http.client.request.duration") == []


def _bounds(tel, scope_name, name):
    data = tel.reader.get_metrics_data()
    found = [p.explicit_bounds for rm in data.resource_metrics for sm in rm.scope_metrics for m in sm.metrics
             if m.name == name and sm.scope.name == scope_name for p in m.data.data_points]
    assert len(found) == 1, found  # one stream: no second View matched the instrument
    return tuple(found[0])


def test_latency_histograms_without_buckets_take_the_latency_buckets(t):
    """livekit's turn and model latencies and the tool latency bring no buckets: the SDK default starts at 5 s, so a p95
    under 5 s would interpolate inside [0, 5]. livekit's and Synapse's model latency share a name: one bucket set."""
    lk = t.meter_provider.get_meter("livekit-agents")
    for name in ("lk.agents.turn.e2e_latency", "lk.agents.turn.llm_ttft", "lk.agents.turn.tts_ttfb",
                 "gen_ai.client.operation.duration"):
        lk.create_histogram(name, unit="s").record(0.3)
        assert _bounds(t, "livekit-agents", name) == otel._BUCKETS, name
    otel.genai("m", 1, 1, 0.3)
    assert _bounds(t, "synapse.otel", "gen_ai.client.operation.duration") == otel._BUCKETS
    otel.observe("synapse.tracing", "synapse.tool.duration", 0.2, unit="s")
    assert _bounds(t, "synapse.tracing", "synapse.tool.duration") == otel._BUCKETS


def test_other_histograms_keep_their_own_or_the_default_buckets(t):
    otel.observe("synapse.callstate.app", "synapse.call.duration", 90, unit="s")  # calls run for minutes
    assert _bounds(t, "synapse.callstate.app", "synapse.call.duration")[:3] == (0.0, 5.0, 10.0)
    otel.observe("x", "synapse.assistant.counted_tokens", 900, unit="{token}", buckets=(100, 1000))
    assert _bounds(t, "x", "synapse.assistant.counted_tokens") == (100, 1000)
    rounds = (0, 1, 2, 3, 4, 6, 8, 12, 16)  # the assistant worker's
    otel.observe("x", "synapse.assistant.tool_rounds", 2, unit="{call}", buckets=rounds)
    assert _bounds(t, "x", "synapse.assistant.tool_rounds") == rounds
    otel.observe("y", "synapse.tool.duration", 0.2, unit="s", buckets=(1, 2))  # a latency name with its own buckets keeps them
    assert _bounds(t, "y", "synapse.tool.duration") == (1, 2)


def test_client_and_genai_labels_pass_the_shapes_and_caps(t):
    """The httpx patch and genai() record on their own instruments, not through count/observe: their labels still pass
    metric_attrs, so 60 hosts give at most DEFAULT_CAP values plus other, and an off-shape model or role is other."""
    import httpx
    otel._patch_httpx()
    with httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200))) as c:
        for i in range(60):
            c.get(f"http://host{i}:8801/x")
    hosts = {p.attributes["server.address"] for p in points(t, "http.client.request.duration")}
    assert len(hosts - {"other"}) == otel.DEFAULT_CAP and "other" in hosts
    otel.genai("my model\nJane Doe", 1, 1, 0.5, role="Voice Role")
    [*usage] = points(t, "gen_ai.client.token.usage")
    assert {(p.attributes["gen_ai.request.model"], p.attributes["synapse.role"]) for p in usage} == {("other", "other")}
    [d] = points(t, "gen_ai.client.operation.duration")
    assert d.attributes["gen_ai.request.model"] == "other"


def test_a_value_that_is_not_a_string_on_a_shaped_key_is_other(t):
    assert otel.metric_attrs({"synapse.call.event": 7, "synapse.outcome": b"ok", "http.response.status_code": 200}) == {
        "synapse.call.event": "other", "synapse.outcome": "other", "http.response.status_code": 200}


def test_a_handoff_side_is_a_lowercase_agent_name_on_the_span_and_the_label():
    """Agent names are lowercase (the studio's NAME_ID; livekit's class-derived ids are snake case): a capital or a space
    is never an agent, so the span drops it and the label is other."""
    from synapse import tracing
    for key in ("synapse.handoff.from", "synapse.handoff.to"):
        assert tracing._span_value_ok(key, "fraud_desk") and tracing._span_value_ok(key, "agent2")
        assert tracing._span_value_ok(key, "none")
        assert not tracing._span_value_ok(key, "Fraud_Desk") and not tracing._span_value_ok(key, "fraud desk")
        assert otel.metric_attrs({key: "Fraud_Desk"}) == {key: "other"}
