"""OpenTelemetry for operators: spans, metrics and logs to the collector at OTEL_EXPORTER_OTLP_ENDPOINT.

A second path next to Langfuse (synapse/tracing.py), with a stricter bar: an attribute leaves only when its key is on an
allow-list here, and every string it keeps is masked as Langfuse content is. Off when the endpoint is unset."""
import copy
import dataclasses
import gc
import logging
import os
import re
import threading
import time
import uuid
from collections.abc import Mapping

import httpx
import psutil
from opentelemetry import metrics, trace
from opentelemetry import context as otel_context
from opentelemetry.exporter.otlp.proto.http._log_exporter import OTLPLogExporter
from opentelemetry.exporter.otlp.proto.http.metric_exporter import OTLPMetricExporter
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.metrics import Observation
from opentelemetry.sdk._logs import LoggerProvider, LoggingHandler, LogRecordProcessor
from opentelemetry.sdk._logs.export import BatchLogRecordProcessor
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import MetricExporter, PeriodicExportingMetricReader
from opentelemetry.sdk.metrics.view import View
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import ReadableSpan, TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor, SpanExporter
from opentelemetry.trace import Link, SpanKind, Status, StatusCode

from synapse.errlog import warn_limited
from synapse.tracing import _SHAPE, mask_text, tls_files

# Span attributes that may leave, by exact key or prefix: methods, route templates, status codes, model names, counts,
# timings, codes. Never a call or customer id, a room, a participant, a URL, a query or any text the caller or model wrote.
SPAN_KEYS = frozenset({
    "http.request.method", "http.route", "http.response.status_code", "error.type", "exception.type",
    "server.address", "server.port", "gen_ai.operation.name", "gen_ai.provider.name", "gen_ai.system",
    "gen_ai.request.model", "gen_ai.response.model", "gen_ai.agent.name", "gen_ai.tool.name",
    "gen_ai.response.time_to_first_chunk", "lk.agent_name", "lk.generation_count", "lk.e2e_latency", "lk.response.ttft",
    "lk.retry_count", "lk.interrupted", "synapse.outcome", "synapse.refusal_reason", "synapse.llm_fallback",
    "synapse.flow", "synapse.flow.engine", "synapse.flow.step", "synapse.flow.event", "synapse.tool.name", "synapse.tool.outcome",
    "synapse.tool.latency_s", "synapse.tool.kind", "synapse.tool.reason", "synapse.tool.attempts", "synapse.handoff.from", "synapse.handoff.to",
    # one graph node run in call-state (graphhost.NodeRecord.span_attributes): ids, codes and timings, never the state delta
    "synapse.flow.node", "synapse.flow.node_status", "synapse.flow.node_ms", "synapse.flow.lg_step", "synapse.flow.agent",
    "synapse.flow.model", "synapse.prompt.id", "synapse.prompt.version", "synapse.prompt.sha"})
SPAN_PREFIXES = ("gen_ai.usage.", "synapse.turn.")
# keys matched by prefix take numbers only, except the turn's role, from livekit's closed set. Tool names: a short lower-case code.
TURN_ROLES = frozenset({"user", "assistant", "system", "developer"})
ENUM_KEYS = frozenset({"gen_ai.tool.name", "synapse.tool.name"})
HASH_KEYS = frozenset({"synapse.prompt.sha"})  # the prompt file's sha256: the join to the approved registry version
_HASH = re.compile(r"[0-9a-f]{64}")
_ENUM = re.compile(r"[a-z][a-z0-9_]{0,39}")
# Metric attributes, for every instrument in the process (ours, livekit's, any library's): the rest are dropped by a view.
METRIC_KEYS = frozenset({
    "http.request.method", "http.route", "http.response.status_code", "error.type", "server.address", "server.port",
    "gen_ai.operation.name", "gen_ai.provider.name", "gen_ai.request.model", "gen_ai.response.model",
    "gen_ai.token.type", "gen_ai.tool.name", "gen_ai.agent.name", "cpu.mode", "cpython.gc.generation",
    "synapse.observer", "synapse.observer.value", "synapse.prompt.version"})
# Domain label keys (count/observe), each with its value shape. The span shapes come from tracing so the two cannot drift.
DOMAIN_KEYS = {
    "synapse.call.event": re.compile(r"started|ended"), "synapse.outcome": _ENUM,
    "synapse.moment": re.compile(r"[a-z][a-z0-9_.]{0,39}"),
    **{k: _SHAPE[k] for k in ("synapse.tool.outcome", "synapse.tool.kind", "synapse.guard.verdict",
                              "synapse.flow.node_status", "synapse.handoff.from", "synapse.handoff.to")},
    "synapse.escalation.trigger": _ENUM, "synapse.budget.kind": _ENUM,
    "synapse.assistant.status": re.compile(r"said|limit|unavailable|ended"),
    "synapse.cert.identity": re.compile(r"[a-z][a-z0-9-]{0,39}"), "synapse.cert.kind": re.compile(r"server|client|ca")}
# value shapes for METRIC_KEYS entries; a key in neither table is capped only
_METRIC_SHAPES = {"gen_ai.tool.name": _ENUM, "gen_ai.agent.name": _ENUM,
                  "gen_ai.request.model": re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,79}")}
# distinct values kept per label key in this process; past it a value becomes "other"
CAPS = {"gen_ai.tool.name": 40, "gen_ai.agent.name": 30, "synapse.handoff.from": 30, "synapse.handoff.to": 30,
        "gen_ai.request.model": 20}
DEFAULT_CAP = 50
_seen: dict[str, set] = {}
_metric_lock = threading.Lock()
LOG_KEYS = frozenset({"exception.type"})  # not the message or stack trace: either can quote the caller
# Loggers whose line keeps a body: the format string only (record.msg, never its arguments), masked and cut to LOG_BODY_MAX.
# Synapse code logs with %-arguments, never f-strings (tests/test_otel.py), so the format string holds no caller data. Any
# other logger (livekit, httpx, a library) sends its level, logger name and ids with no body.
LOG_BODY_LOGGERS = ("synapse", "uvicorn.error")
LOG_BODY_MAX = 160
MAX_TEXT = 256

_METHODS = frozenset({"GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"})
_QUIET = frozenset({"/healthz", "/api/health", "/"})
_QUERY = re.compile(r"\?[^\n]+")
_BUCKETS = (0.005, 0.01, 0.025, 0.05, 0.075, 0.1, 0.25, 0.5, 0.75, 1, 2.5, 5, 7.5, 10)


def _allowed(key: str, value) -> bool:
    if not (key in SPAN_KEYS or key.startswith(SPAN_PREFIXES)):
        return False
    if key == "synapse.turn.role":
        return value in TURN_ROLES
    if key.startswith(SPAN_PREFIXES):
        return isinstance(value, int | float)
    if key in ENUM_KEYS:
        return isinstance(value, str) and bool(_ENUM.fullmatch(value))
    if key in HASH_KEYS:  # a hash, exported as written (the masker would take it for a token): exactly 64 hex or nothing
        return isinstance(value, str) and bool(_HASH.fullmatch(value))
    return not isinstance(value, str) or len(value) <= MAX_TEXT


class AllowListExporter(SpanExporter):
    """Drops every attribute off the allow-list, every event (an exception event carries its message), the status text
    and link attributes, masks the name and every string it keeps (mask_text, as Langfuse content is masked) and stamps this path's resource."""

    def __init__(self, inner: SpanExporter, resource: Resource):
        self._inner, self._resource = inner, resource

    def export(self, spans):
        return self._inner.export([ReadableSpan(
            name=mask_text(s.name, bare=False), context=s.context, parent=s.parent, resource=self._resource, kind=s.kind,
            links=tuple(Link(link.context) for link in s.links),  # the linked span only, never a link's attributes
            attributes={k: mask_text(v, bare=False) if isinstance(v, str) and k not in HASH_KEYS else v
                        for k, v in (s.attributes or {}).items() if _allowed(k, v)},
            status=Status(s.status.status_code), start_time=s.start_time, end_time=s.end_time,
            instrumentation_scope=s.instrumentation_scope) for s in spans])

    def shutdown(self):
        self._inner.shutdown()

    def force_flush(self, timeout_millis: int = 30000) -> bool:
        return self._inner.force_flush(timeout_millis)


def mask_log(text: str) -> str:
    """The span masker's chain (mask_text) after the query string goes: a URL in a log line can carry caller speech."""
    return mask_text(_QUERY.sub("?[query withheld]", text))


class MaskLogs(LogRecordProcessor):
    """Runs before the batch processor, on the same record: masks the body and drops every attribute off LOG_KEYS (the
    `extra` fields, code paths, exception message and stack trace)."""

    def on_emit(self, log_record) -> None:
        r = log_record.log_record
        try:
            r.body = mask_log(str(r.body))[:LOG_BODY_MAX] if r.body else None
            r.attributes = {k: v for k, v in (r.attributes or {}).items() if k in LOG_KEYS}
        except Exception as e:
            r.body, r.attributes = "[withheld]", {}
            warn_limited("otel log masking", e)

    def shutdown(self) -> None:
        pass

    def force_flush(self, timeout_millis: int = 30000) -> bool:
        return True


class _TemplateHandler(LoggingHandler):
    """Hands the SDK a copy of the record whose message is its format string (known loggers) or empty (any other), so a
    formatted argument never becomes the body. The other handlers see the record unchanged."""

    def emit(self, record: logging.LogRecord) -> None:
        r = copy.copy(record)
        known = record.name == LOG_BODY_LOGGERS[1] or record.name.split(".")[0] == LOG_BODY_LOGGERS[0]
        r.msg, r.args = (str(record.msg) if known else ""), None
        super().emit(r)


def _plain_points(points):
    return [dataclasses.replace(p, exemplars=[dataclasses.replace(e, filtered_attributes=None) for e in p.exemplars])
            for p in points]


class _PlainExemplars(MetricExporter):
    """Sends every exemplar with no filtered_attributes. The SDK keeps the record-time attributes a View drops (a
    call id passed to any instrument) on the exemplar, and the collector would export them as labels."""

    def __init__(self, inner: MetricExporter):
        super().__init__(preferred_temporality=inner._preferred_temporality,
                         preferred_aggregation=inner._preferred_aggregation)
        self._inner = inner

    def export(self, metrics_data, timeout_millis: float = 10_000, **kwargs):
        r = dataclasses.replace
        return self._inner.export(r(metrics_data, resource_metrics=[r(rm, scope_metrics=[r(sm, metrics=[
            r(m, data=r(m.data, data_points=_plain_points(m.data.data_points))) for m in sm.metrics])
            for sm in rm.scope_metrics]) for rm in metrics_data.resource_metrics]), timeout_millis, **kwargs)

    def force_flush(self, timeout_millis: float = 10_000) -> bool:
        return self._inner.force_flush(timeout_millis)

    def shutdown(self, timeout_millis: float = 30_000, **kwargs) -> None:
        self._inner.shutdown(timeout_millis, **kwargs)


def _own_record(record: logging.LogRecord) -> bool:
    # The exporter's own warnings are never sent: a collector outage would feed itself.
    return record.process == os.getpid() and not record.name.startswith("opentelemetry")


class Telemetry:
    """The three providers of one process and its instruments."""

    def __init__(self, resource: Resource, span_exporter: SpanExporter, metric_reader, log_exporter):
        self.resource = resource
        self.span_processor = BatchSpanProcessor(AllowListExporter(span_exporter, resource),
                                                 max_queue_size=2048, max_export_batch_size=256, schedule_delay_millis=1000)
        self.tracer_provider = TracerProvider(resource=resource, shutdown_on_exit=False)
        self.tracer_provider.add_span_processor(self.span_processor)
        self.tracer = self.tracer_provider.get_tracer("synapse.otel")
        self.meter_provider = MeterProvider(resource=resource, metric_readers=[metric_reader], shutdown_on_exit=False,
                                            views=[View(instrument_name="*", attribute_keys=set(METRIC_KEYS) | set(DOMAIN_KEYS))])
        self.instruments = {}  # (scope, name) -> instrument, for count/observe
        meter = self.meter_provider.get_meter("synapse.otel")
        self.server_duration = meter.create_histogram("http.server.request.duration", unit="s",
                                                      explicit_bucket_boundaries_advisory=_BUCKETS)
        self.client_duration = meter.create_histogram("http.client.request.duration", unit="s",
                                                      explicit_bucket_boundaries_advisory=_BUCKETS)
        self.token_usage = meter.create_histogram("gen_ai.client.token.usage", unit="{token}")
        self.operation_duration = meter.create_histogram("gen_ai.client.operation.duration", unit="s",
                                                         explicit_bucket_boundaries_advisory=_BUCKETS)
        self.observer_readings = meter.create_counter("synapse.observer.readings", unit="{reading}")
        _process_metrics(meter)
        self.logger_provider = LoggerProvider(resource=resource, shutdown_on_exit=False)
        self.logger_provider.add_log_record_processor(MaskLogs())  # first: the batch processor sees the masked record
        self.logger_provider.add_log_record_processor(BatchLogRecordProcessor(log_exporter))
        self.handler = self.log_handler()  # setup() attaches it to the root logger, bridge_logger() to others

    def log_handler(self) -> logging.Handler:
        h = _TemplateHandler(level=logging.INFO, logger_provider=self.logger_provider)
        h.addFilter(_own_record)
        return h

    def flush(self, timeout: float = 2.0) -> bool:
        """Bounded like tracing.flush: a collector that is down must not hold a job's exit."""
        def run():
            self.tracer_provider.force_flush()
            self.meter_provider.force_flush()
            self.logger_provider.force_flush()
        t = threading.Thread(target=run, daemon=True)
        t.start()
        t.join(timeout)
        return not t.is_alive()


def _process_metrics(meter) -> None:
    proc = psutil.Process()

    def cpu(_):
        t = proc.cpu_times()
        return [Observation(t.user, {"cpu.mode": "user"}), Observation(t.system, {"cpu.mode": "system"})]
    meter.create_observable_counter("process.cpu.time", unit="s", callbacks=[cpu])
    meter.create_observable_up_down_counter("process.memory.usage", unit="By", callbacks=[
        lambda _: [Observation(proc.memory_info().rss)]])
    meter.create_observable_up_down_counter("process.thread.count", unit="{thread}", callbacks=[
        lambda _: [Observation(threading.active_count())]])
    meter.create_observable_counter("cpython.gc.collections", unit="{collection}", callbacks=[lambda _: [
        Observation(s["collections"], {"cpython.gc.generation": i}) for i, s in enumerate(gc.get_stats())]])


_current: Telemetry | None = None
_lock = threading.Lock()


def setup(service: str, env=os.environ, *, global_meter: bool = False) -> Telemetry | None:
    """Once per process. OTEL_SERVICE_NAME (the compose service name) wins over `service`. TLS as for Langfuse: https
    presents TLS_CLIENT_DIR's certificate; plain http is refused under SYNAPSE_REQUIRE_TLS=1.

    No global provider is set unless `global_meter` (the agent worker, for livekit's own metrics): FastAPI records
    its own request metrics, spans and exception logs on any global provider, which would double ours and carry the path."""
    global _current
    endpoint = env.get("OTEL_EXPORTER_OTLP_ENDPOINT", "").rstrip("/")
    if not endpoint:
        return None
    with _lock:
        if _current is not None:
            return _current
        tls = tls_files(endpoint, env, "OTEL_EXPORTER_OTLP_ENDPOINT")
        resource = Resource.create({"service.name": env.get("OTEL_SERVICE_NAME") or service or "unknown_service",
                                    "service.instance.id": uuid.uuid4().hex})
        t = Telemetry(resource, OTLPSpanExporter(endpoint=f"{endpoint}/v1/traces", timeout=5, **tls),
                      PeriodicExportingMetricReader(
                          _PlainExemplars(OTLPMetricExporter(endpoint=f"{endpoint}/v1/metrics", timeout=5, **tls)),
                          export_interval_millis=15000),
                      OTLPLogExporter(endpoint=f"{endpoint}/v1/logs", timeout=5, **tls))
        if global_meter:
            metrics.set_meter_provider(t.meter_provider)
        logging.getLogger().addHandler(t.handler)
        _patch_httpx()
        _current = t
        return t


def bridge_logger(name: str) -> None:
    """Also bridge a logger that does not propagate to the root (uvicorn's, after uvicorn.Config has set them up)."""
    lg = logging.getLogger(name)
    if _current is not None and _current.handler not in lg.handlers:
        lg.addHandler(_current.handler)


def export_spans(provider: TracerProvider) -> None:
    """Also send `provider`'s spans (the worker's Langfuse provider, which livekit writes to) through this path's filter."""
    if _current is not None:
        provider.add_span_processor(_current.span_processor)


def flush(timeout: float = 2.0) -> bool:
    return _current.flush(timeout) if _current is not None else True


def instrument(app):
    """The ASGI app with request timing and a SERVER span per request; the app itself when telemetry is off."""
    return _Requests(app, _current) if _current is not None else app


def _method(m: str) -> str:
    return m if m in _METHODS else "_OTHER"


class _Requests:
    """Pure ASGI. Labels: method, route template (never the raw path, which carries ids), status. Every span is a fresh
    root: an incoming traceparent is not trusted (as in tracing._TraceRequests)."""

    def __init__(self, app, t: Telemetry):
        self.app, self.t = app, t

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        status, error = 500, None
        method = _method(scope.get("method", ""))

        async def send_wrapper(message):
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
            await send(message)

        span = None if scope.get("path") in _QUIET else self.t.tracer.start_span(
            method, kind=SpanKind.SERVER, context=otel_context.Context())
        token = otel_context.attach(trace.set_span_in_context(span)) if span else None
        started = time.perf_counter()
        try:
            await self.app(scope, receive, send_wrapper)
        except Exception as e:
            error = type(e).__name__
            raise
        finally:
            try:  # telemetry never fails a request or replaces its exception
                route = getattr(scope.get("route"), "path", None) or "unmatched"
                attrs = {"http.request.method": method, "http.route": route, "http.response.status_code": status}
                if error or status >= 500:
                    attrs["error.type"] = error or str(status)
                self.t.server_duration.record(time.perf_counter() - started, attrs)
                if span:
                    span.update_name(f"{method} {route}")
                    span.set_attributes(attrs)
                    if "error.type" in attrs:
                        span.set_status(Status(StatusCode.ERROR))
            except Exception as e:
                warn_limited("otel server metric", e)
            if span:
                span.end()
                otel_context.detach(token)


def _client_attrs(request: httpx.Request, status: int | None, error: str | None) -> dict:
    url = request.url
    attrs = {"http.request.method": _method(request.method), "server.address": url.host,
             "server.port": url.port or (443 if url.scheme == "https" else 80)}
    if status is not None:
        attrs["http.response.status_code"] = status
    if error or (status or 0) >= 500:
        attrs["error.type"] = error or str(status)
    return attrs


def _patch_httpx() -> None:
    """Every httpx client in the process (ours, the Anthropic and OpenAI SDKs'): method, host, port and status only."""
    if getattr(httpx.Client.send, "_synapse_otel", False):
        return
    sync_send, async_send = httpx.Client.send, httpx.AsyncClient.send

    def record(request, started, response, error):
        if (t := _current) is not None:
            try:
                t.client_duration.record(time.perf_counter() - started,
                                         _client_attrs(request, response.status_code if response else None, error))
            except Exception as e:
                warn_limited("otel client metric", e)

    def send(self, request, **kw):
        started, response, error = time.perf_counter(), None, None
        try:
            response = sync_send(self, request, **kw)
            return response
        except Exception as e:
            error = type(e).__name__
            raise
        finally:
            record(request, started, response, error)

    async def asend(self, request, **kw):
        started, response, error = time.perf_counter(), None, None
        try:
            response = await async_send(self, request, **kw)
            return response
        except Exception as e:
            error = type(e).__name__
            raise
        finally:
            record(request, started, response, error)

    send._synapse_otel = asend._synapse_otel = True
    httpx.Client.send, httpx.AsyncClient.send = send, asend


def genai(model: str, input_tokens: int, output_tokens: int, seconds: float | None = None) -> None:
    """gen_ai.client.token.usage and gen_ai.client.operation.duration for one model call: model, counts and time only.
    The voice path's calls are livekit's own (the same metric names); this covers the SDK calls (the Meter in BoundSDK.create)."""
    if (t := _current) is None:
        return
    try:
        attrs = {"gen_ai.operation.name": "chat", "gen_ai.request.model": model,
                 "gen_ai.provider.name": "anthropic" if model.startswith("claude") else "other"}
        t.token_usage.record(input_tokens, {**attrs, "gen_ai.token.type": "input"})
        t.token_usage.record(output_tokens, {**attrs, "gen_ai.token.type": "output"})
        if seconds is not None:
            t.operation_duration.record(seconds, attrs)
    except Exception as e:
        warn_limited("otel genai metric", e)


def observer_reading(observer: str, value: str, agent: str, prompt_version) -> None:
    """One observer reading (guard, sentiment, quality) as a count by observer, value, agent and prompt version. Never the call id."""
    if (t := _current) is None:
        return
    try:
        t.observer_readings.add(1, {"synapse.observer": observer, "synapse.observer.value": value,
                                    "gen_ai.agent.name": agent, "synapse.prompt.version": str(prompt_version or "")})
    except Exception as e:
        warn_limited("otel observer metric", e)


def metric_attrs(attrs: Mapping) -> dict:
    """Keys on METRIC_KEYS or DOMAIN_KEYS only. A string off its shape, or a value past its key's cap of distinct
    values seen in this process, becomes "other": no free text and no unbounded label."""
    out = {}
    with _metric_lock:
        for k, v in attrs.items():
            if k not in METRIC_KEYS and k not in DOMAIN_KEYS:
                continue
            shape = DOMAIN_KEYS.get(k) or _METRIC_SHAPES.get(k)
            if isinstance(v, str) and shape is not None and not shape.fullmatch(v):
                v = "other"
            if v != "other":
                seen = _seen.setdefault(k, set())
                if v not in seen:
                    if len(seen) >= CAPS.get(k, DEFAULT_CAP):
                        v = "other"
                    else:
                        seen.add(v)
            out[k] = v
    return out


def _instrument(t: Telemetry, scope: str, name: str, make):
    if (inst := t.instruments.get((scope, name))) is None:
        with _metric_lock:
            inst = t.instruments.get((scope, name)) or make(t.meter_provider.get_meter(scope))
            t.instruments[(scope, name)] = inst
    return inst


def count(scope: str, name: str, value: float = 1, attrs: Mapping | None = None, *, unit: str, context=None) -> None:
    """Adds to counter `name` of meter `scope` (the caller's __name__), with labels through metric_attrs."""
    if (t := _current) is None:
        return
    try:
        _instrument(t, scope, name, lambda m: m.create_counter(name, unit=unit)).add(
            value, metric_attrs(attrs or {}), context=context)
    except Exception as e:
        warn_limited("otel count", e)


def observe(scope: str, name: str, value: float, attrs: Mapping | None = None, *, unit: str,
            buckets: tuple[float, ...] | None = None, context=None) -> None:
    """Records into histogram `name` of meter `scope` (the caller's __name__), with labels through metric_attrs."""
    if (t := _current) is None:
        return
    try:
        _instrument(t, scope, name, lambda m: m.create_histogram(
            name, unit=unit, explicit_bucket_boundaries_advisory=buckets)).record(
            value, metric_attrs(attrs or {}), context=context)
    except Exception as e:
        warn_limited("otel observe", e)
