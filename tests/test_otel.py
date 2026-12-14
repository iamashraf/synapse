"""The operators' OpenTelemetry path: what may leave, and the request, client, log and GenAI signals."""
import asyncio
import logging
import os
from types import SimpleNamespace

import anthropic
import httpx
import pytest
from fastapi import FastAPI
from fastapi.responses import Response
from opentelemetry import trace
from opentelemetry.sdk._logs.export import InMemoryLogRecordExporter
from opentelemetry.sdk.metrics.export import InMemoryMetricReader
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import StatusCode

from synapse import otel
from synapse.providers.factory import make_sdk

CALL = "a" * 32


@pytest.fixture
def t(monkeypatch):
    spans, reader, logs = InMemorySpanExporter(), InMemoryMetricReader(), InMemoryLogRecordExporter()
    tel = otel.Telemetry(Resource.create({"service.name": "memory", "service.instance.id": "i1"}), spans, reader, logs)
    tel.spans, tel.reader, tel.logs, tel.loggers = spans, reader, logs, []
    monkeypatch.setattr(otel, "_current", tel)
    yield tel
    for lg, handlers, propagate, level in reversed(tel.loggers):  # _logger's changes: loggers outlive the test
        lg.handlers, lg.propagate = handlers, propagate
        lg.setLevel(level)  # not `lg.level =`: setLevel also drops the isEnabledFor cache
    tel.tracer_provider.shutdown()
    tel.logger_provider.shutdown()


def exported(tel):
    tel.tracer_provider.force_flush()
    return tel.spans.get_finished_spans()


def points(tel, name):
    data = tel.reader.get_metrics_data()
    return [p for rm in data.resource_metrics for sm in rm.scope_metrics for m in sm.metrics if m.name == name
            for p in m.data.data_points]


def test_off_without_an_endpoint():
    assert otel.setup("memory", env={}) is None


def test_instrument_is_the_app_itself_when_off(monkeypatch):
    monkeypatch.setattr(otel, "_current", None)
    app = object()
    assert otel.instrument(app) is app


def test_only_allow_listed_attributes_leave_and_no_event_or_status_text(t):
    with t.tracer.start_as_current_span("llm_node") as span:
        span.set_attributes({"gen_ai.request.model": "claude-haiku-5-5", "gen_ai.usage.input_tokens": 12,
                             "langfuse.session.id": CALL, "gen_ai.conversation.id": CALL, "lk.room_name": "room-x",
                             "lk.participant_identity": "caller-7", "gen_ai.prompt": "my pin is 4821",
                             "synapse.customer_id": "C12345678", "http.route": "x" * 300})
        span.add_event("exception", {"exception.message": "pin 4821"})
        span.set_status(trace.Status(StatusCode.ERROR, "caller said 4821"))
    (s,) = exported(t)
    assert dict(s.attributes) == {"gen_ai.request.model": "claude-haiku-5-5", "gen_ai.usage.input_tokens": 12}
    assert s.events == () and s.status.status_code == StatusCode.ERROR and not s.status.description


def test_span_name_is_masked_and_a_link_keeps_its_context_only(t):
    other = trace.SpanContext(int("ab" * 16, 16), int("cd" * 8, 16), is_remote=True)
    with t.tracer.start_as_current_span("verify pin 4821", links=[trace.Link(other, {"lk.user_transcript": "hello"})]):
        pass
    (s,) = exported(t)
    assert "4821" not in s.name
    (link,) = s.links
    assert link.context.trace_id == other.trace_id and not link.attributes


def test_prefix_and_tool_keys_take_numbers_or_short_codes_only(t):
    with t.tracer.start_as_current_span("x") as span:
        span.set_attributes({"synapse.turn.ms": 120, "synapse.turn.role": "assistant", "gen_ai.tool.name": "freeze_card",
                             "synapse.turn.text": "my name is Alice Smith", "gen_ai.usage.note": "C1234 said hi",
                             "gen_ai.tool.name.x": "Alice", "synapse.turn.list": ["a", "b"], "synapse.turn.word": "alice",
                             "synapse.turn.role.x": "user", "gen_ai.usage.kind": "input", "synapse.turn.llm_errors": ["503"]})
    (s,) = exported(t)
    assert dict(s.attributes) == {"synapse.turn.ms": 120, "synapse.turn.role": "assistant", "gen_ai.tool.name": "freeze_card"}
    with t.tracer.start_as_current_span("y") as span:
        span.set_attribute("synapse.turn.role", "alice")
    assert dict(exported(t)[-1].attributes) == {}


def test_allowed_text_is_still_masked(t):
    with t.tracer.start_as_current_span("x") as span:
        span.set_attribute("synapse.refusal_reason", "pin 4821")
    (s,) = exported(t)
    assert "4821" not in s.attributes["synapse.refusal_reason"]


def test_another_providers_spans_leave_under_this_resource_through_the_same_filter(t):
    worker = TracerProvider(resource=Resource.create({"service.name": "synapse-worker"}))
    otel.export_spans(worker)
    with worker.get_tracer("lk").start_as_current_span("agent_turn") as span:
        span.set_attributes({"lk.agent_name": "front_door", "lk.user_transcript": "my card is 4111"})
    (s,) = exported(t)
    assert s.resource.attributes["service.name"] == "memory" and dict(s.attributes) == {"lk.agent_name": "front_door"}


def _app():
    app = FastAPI()

    @app.get("/customers/{customer_id}/memory")
    def ok(customer_id: str):
        return {"ok": True}

    @app.get("/fail")
    def fail():
        return Response(status_code=503)

    @app.get("/boom")
    def boom():
        raise RuntimeError("caller said 4821")

    @app.get("/healthz")
    def health():
        return {}
    return app


def _get(t, path):
    async def go():
        transport = httpx.ASGITransport(app=otel._Requests(_app(), t), raise_app_exceptions=False)
        async with httpx.AsyncClient(transport=transport, base_url="http://memory") as c:
            return (await c.get(path)).status_code
    return asyncio.run(go())


def test_server_duration_labels_the_route_template_never_the_path(t):
    assert _get(t, "/customers/C12345678/memory?q=my+pin") == 200
    (p,) = points(t, "http.server.request.duration")
    assert dict(p.attributes) == {"http.request.method": "GET", "http.route": "/customers/{customer_id}/memory",
                                  "http.response.status_code": 200}
    assert tuple(p.explicit_bounds) == otel._BUCKETS
    (s,) = exported(t)
    assert s.name == "GET /customers/{customer_id}/memory" and s.kind == trace.SpanKind.SERVER
    assert s.status.status_code == StatusCode.UNSET


@pytest.mark.parametrize("path, error", [("/fail", "503"), ("/boom", "RuntimeError")])
def test_a_5xx_or_an_exception_is_an_error_span_with_its_type_only(t, path, error):
    assert _get(t, path) in (500, 503)
    (s,) = exported(t)
    assert s.status.status_code == StatusCode.ERROR and s.attributes["error.type"] == error
    assert not s.status.description and s.events == ()
    (p,) = points(t, "http.server.request.duration")
    assert p.attributes["error.type"] == error


def test_health_probes_are_timed_but_never_a_span(t):
    _get(t, "/healthz")
    assert exported(t) == () and points(t, "http.server.request.duration")


def test_client_duration_has_method_host_port_status_and_never_the_url(t):
    otel._patch_httpx()
    otel._patch_httpx()
    handler = httpx.MockTransport(lambda r: httpx.Response(200))
    with httpx.Client(transport=handler) as c:
        c.get("http://memory:8801/customers/C12345678/memory?q=my+pin+4821")
    (p,) = points(t, "http.client.request.duration")
    assert dict(p.attributes) == {"http.request.method": "GET", "server.address": "memory", "server.port": 8801,
                                  "http.response.status_code": 200}
    assert p.count == 1
    attrs = otel._client_attrs(httpx.Request("GET", "https://memory/customers/C1?q=x"), 200, None)
    assert attrs == {"http.request.method": "GET", "server.address": "memory", "server.port": 443,
                     "http.response.status_code": 200}


def test_async_client_failure_records_the_error_type(t):
    otel._patch_httpx()

    def refuse(r):
        raise httpx.ConnectError("no route")

    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(refuse)) as c:
            with pytest.raises(httpx.ConnectError):
                await c.post("https://api.anthropic.com/v1/messages")
    asyncio.run(go())
    (p,) = points(t, "http.client.request.duration")
    assert dict(p.attributes) == {"http.request.method": "POST", "server.address": "api.anthropic.com",
                                  "server.port": 443, "error.type": "ConnectError"}


def test_a_librarys_metric_keeps_only_allow_listed_labels(t):
    t.meter_provider.get_meter("livekit-agents").create_counter("lk.agents.usage.llm_input_tokens").add(
        5, {"room_id": "RM_x", "job_id": "AJ_y", "lk.participant_identity": "caller", "gen_ai.request.model": "m"})
    (p,) = points(t, "lk.agents.usage.llm_input_tokens")
    assert dict(p.attributes) == {"gen_ai.request.model": "m"}


def test_process_metrics_are_reported(t):
    names = {m.name for rm in t.reader.get_metrics_data().resource_metrics for sm in rm.scope_metrics for m in sm.metrics}
    assert {"process.cpu.time", "process.memory.usage", "process.thread.count", "cpython.gc.collections"} <= names


def test_genai_metrics_carry_model_counts_and_time_only(t, monkeypatch):
    usage = type("U", (), {"input_tokens": 10, "cache_read_input_tokens": 5, "cache_creation_input_tokens": 0,
                           "output_tokens": 7})()
    for var in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setattr(anthropic, "Anthropic", lambda **kw: SimpleNamespace(messages=SimpleNamespace(
        create=lambda **k: SimpleNamespace(content=[], usage=usage))))
    sdk = make_sdk("summariser")  # the Meter in BoundSDK.create sends the sample
    sdk.messages.create(max_tokens=5, messages=[])
    base = {"gen_ai.operation.name": "chat", "gen_ai.request.model": sdk.resolved.model, "gen_ai.provider.name": "anthropic"}
    got = {p.attributes["gen_ai.token.type"]: (p.sum, dict(p.attributes)) for p in points(t, "gen_ai.client.token.usage")}
    role = {"synapse.role": "summariser"}
    assert got == {"input": (15, {**base, **role, "gen_ai.token.type": "input"}), "output": (7, {**base, **role, "gen_ai.token.type": "output"}),
                   "cache_read": (5, {**base, **role, "gen_ai.token.type": "cache_read"})}
    (d,) = points(t, "gen_ai.client.operation.duration")
    assert dict(d.attributes) == base and d.sum >= 0


def test_the_token_metric_splits_cache_types_and_names_the_role(t):
    otel.genai("claude-haiku-5-5", 130, 5, 0.1, cache_read=100, cache_write=20, role="builder")  # input is the total; the cache types are subsets
    got = {(p.attributes["gen_ai.token.type"], p.attributes["synapse.role"]): p.sum
           for p in points(t, "gen_ai.client.token.usage")}
    assert got == {("input", "builder"): 130, ("output", "builder"): 5, ("cache_read", "builder"): 100, ("cache_creation", "builder"): 20}


def _logger(t, name="synapse.test"):
    lg = logging.getLogger(name)
    t.loggers.append((lg, lg.handlers, lg.propagate, lg.level))
    lg.handlers, lg.propagate = [t.log_handler()], False
    lg.setLevel(logging.INFO)
    return lg


def finished_logs(t):
    t.logger_provider.force_flush()
    return t.logs.get_finished_logs()


def test_a_known_loggers_line_keeps_its_format_string_only_with_the_span_ids(t):
    lg = _logger(t)
    with t.tracer.start_as_current_span("req") as span:
        try:
            raise ValueError("caller said 4821")
        except ValueError:
            lg.exception("lookup failed for %s at %s", "C12345678", "/customers/C1/memory?q=my pin 4821",
                         extra={"user_text": "my pin is 4821"})
    (r,) = finished_logs(t)
    assert r.log_record.body == "lookup failed for %s at %s"
    assert dict(r.log_record.attributes) == {"exception.type": "ValueError"}
    ctx = span.get_span_context()
    assert (r.log_record.trace_id, r.log_record.span_id) == (ctx.trace_id, ctx.span_id)


def test_any_other_loggers_line_has_no_body(t):
    _logger(t, "livekit.agents").warning("user said: hello, I am Alice Smith")
    (r,) = finished_logs(t)
    assert r.log_record.body is None and r.log_record.severity_text == "WARN"


def test_a_known_body_is_masked_cut_at_the_query_and_short(t):
    _logger(t).warning("pin 4821 at /calls/x?q=my name is Alice Smith and more " + "x" * 400)
    (r,) = finished_logs(t)
    assert r.log_record.body == "pin [number withheld] at /calls/x?[query withheld]"
    _logger(t, "synapse.long").warning("y" * 400)
    assert len(finished_logs(t)[-1].log_record.body) == otel.LOG_BODY_MAX
    assert otel.mask_log("GET /x?q=a b c\nnext line") == "GET /x?[query withheld]\nnext line"


def test_synapse_code_never_logs_an_f_string():
    """The format string is the log body (_TemplateHandler): an f-string would put the caller's data into it."""
    import re
    from pathlib import Path
    call = re.compile(r"\b(?:log|logger|_log|LOG|logging)\.(?:debug|info|warning|error|exception|critical)\(\s*f[\"']")
    root = Path(otel.__file__).parent
    hits = [f"{p}:{n}" for p in root.rglob("*.py") for n, line in enumerate(p.read_text().splitlines(), 1) if call.search(line)]
    assert hits == []


def test_a_line_from_another_process_or_the_exporter_itself_is_not_sent(t):
    lg = _logger(t)
    forwarded = lg.makeRecord(lg.name, logging.WARNING, __file__, 1, "from a job process", None, None)
    forwarded.process = os.getpid() + 1
    lg.handle(forwarded)
    _logger(t, "opentelemetry.exporter.otlp.proto.http").warning("Failed to export batch")
    assert finished_logs(t) == ()


def test_setup_in_a_service_leaves_the_global_providers_alone(monkeypatch):
    """FastAPI records its own request metrics, spans (with url.path) and exception logs on any global provider."""
    from opentelemetry import _logs, metrics

    monkeypatch.setattr(otel, "_current", None)
    before = (metrics.get_meter_provider(), trace.get_tracer_provider(), _logs.get_logger_provider())
    root = logging.getLogger()
    handlers = list(root.handlers)
    try:
        t = otel.setup("knowledge", env={"OTEL_EXPORTER_OTLP_ENDPOINT": "http://127.0.0.1:9", "OTEL_SERVICE_NAME": "knowledge"})
        assert t is otel._current and t.resource.attributes["service.name"] == "knowledge"
        assert otel.setup("other", env={"OTEL_EXPORTER_OTLP_ENDPOINT": "http://127.0.0.1:9"}) is t
        assert (metrics.get_meter_provider(), trace.get_tracer_provider(), _logs.get_logger_provider()) == before
    finally:
        root.handlers = handlers
        t.meter_provider.shutdown(timeout_millis=100)


def test_https_endpoint_needs_the_client_folder_and_plain_is_refused_under_require_tls(monkeypatch):
    monkeypatch.setattr(otel, "_current", None)
    with pytest.raises(ValueError, match="TLS_CLIENT_DIR"):
        otel.setup("memory", env={"OTEL_EXPORTER_OTLP_ENDPOINT": "https://otel-collector:4318"})
    with pytest.raises(ValueError, match="SYNAPSE_REQUIRE_TLS"):
        otel.setup("memory", env={"OTEL_EXPORTER_OTLP_ENDPOINT": "http://otel-collector:4318", "SYNAPSE_REQUIRE_TLS": "1"})
    assert otel._current is None
