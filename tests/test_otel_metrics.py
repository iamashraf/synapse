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


def _call_app(provider, stored=None, authed=True, inside=None):
    from fastapi import FastAPI, Request

    from synapse import tracing
    app = FastAPI()

    @app.get("/calls/{call_id}/state")
    def state(call_id: str, request: Request):
        if authed:
            request.scope[tracing.CALL_AUTHED] = call_id
        if inside is not None:
            from opentelemetry import trace
            inside.append(trace.get_current_span().get_span_context().trace_id)
            tracing.emit_span("flow.node", {}, call_id)
        return {}

    tracing.trace_requests(app, "callstate", provider,
                           stored_trace=(lambda cid: (f"{CALL_TRACE:032x}", "d" * 16)) if stored else None)
    tracing.use_moments(provider)
    return otel.instrument(app)


def _get_call(app):
    import asyncio

    import httpx

    async def go():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://callstate") as c:
            return (await c.get(f"/calls/{CALL_ID}/state")).status_code
    return asyncio.run(go())


def _request_exemplar(t):
    [e] = exemplars(t.reader.get_metrics_data(), "http.server.request.duration")
    return e


def test_the_request_metric_exemplar_is_the_langfuse_trace(t, mem):
    provider, exp = mem
    assert _get_call(_call_app(provider)) == 200
    [span] = exp.get_finished_spans()
    assert _request_exemplar(t).trace_id == span.context.trace_id


def test_a_joined_call_request_exemplar_is_the_call_trace(t, mem):
    provider, exp = mem
    assert _get_call(_call_app(provider, stored=True)) == 200
    [span] = exp.get_finished_spans()
    assert span.context.trace_id == CALL_TRACE == _request_exemplar(t).trace_id


def test_work_inside_a_call_route_sees_the_call_trace(t, mem):
    provider, exp = mem
    inside = []
    assert _get_call(_call_app(provider, stored=True, inside=inside)) == 200
    assert inside == [CALL_TRACE]
    [moment] = [s for s in exp.get_finished_spans() if s.name == "flow.node"]
    assert moment.context.trace_id == CALL_TRACE


def test_an_unauthenticated_call_request_exports_nothing_into_the_call_trace(t, mem):
    provider, exp = mem
    inside = []
    assert _get_call(_call_app(provider, stored=True, authed=False, inside=inside)) == 200
    assert inside == [CALL_TRACE]  # the log line's trace id is the call's: see docs/tech/tracing.md
    [request] = [s for s in exp.get_finished_spans() if s.name != "flow.node"]
    assert request.context.trace_id != CALL_TRACE
    # the tradeoff: a span the handler emits joins the call trace before auth is known (callstate emits after auth only)
    [moment] = [s for s in exp.get_finished_spans() if s.name == "flow.node"]
    assert moment.context.trace_id == CALL_TRACE
    assert _request_exemplar(t).trace_id == request.context.trace_id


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
