"""OpenTelemetry for operators: metrics and logs to the collector at OTEL_EXPORTER_OTLP_ENDPOINT. Off when the endpoint is unset.

Spans go to Langfuse only (synapse/tracing.py), so a log line, a metric exemplar and Langfuse share one trace id. A label or
log attribute leaves only when its key is on an allow-list here, and a log body is masked as Langfuse content is."""
import copy
import dataclasses
import fnmatch
import gc
import json
import logging
import math
import os
import re
import threading
import time
import uuid
from collections.abc import Mapping
from pathlib import Path

import httpx
import psutil
from opentelemetry import metrics, trace
from opentelemetry.exporter.otlp.proto.http._log_exporter import OTLPLogExporter
from opentelemetry.exporter.otlp.proto.http.metric_exporter import OTLPMetricExporter
from opentelemetry.metrics import Observation
from opentelemetry.sdk._logs import LoggerProvider, LoggingHandler, LogRecordProcessor
from opentelemetry.sdk._logs.export import BatchLogRecordProcessor
from opentelemetry.sdk.metrics import Histogram, MeterProvider, TraceBasedExemplarFilter
from opentelemetry.sdk.metrics.export import MetricExporter, PeriodicExportingMetricReader
from opentelemetry.sdk.metrics.view import Aggregation, DefaultAggregation, ExplicitBucketHistogramAggregation, View
from opentelemetry.sdk.resources import Resource

from synapse.errlog import warn_limited
from synapse.logtrace import UNEXPORTED, exported_trace
from synapse.providers.config import ENTRY_NAME
from synapse.tls.certdates import validity
from synapse.tracing import PENDING_SCOPE, REQUEST_CONTEXT, _SHAPE, mask_text, tls_files

_ENUM = re.compile(r"[a-z][a-z0-9_]{0,39}")
# Metric attributes, for every instrument in the process (ours, livekit's, any library's): the rest are dropped by a view.
METRIC_KEYS = frozenset({
    "http.request.method", "http.route", "http.response.status_code", "error.type", "server.address", "server.port",
    "gen_ai.operation.name", "gen_ai.provider.name", "gen_ai.request.model", "gen_ai.response.model",
    "gen_ai.token.type", "gen_ai.tool.name", "gen_ai.agent.name", "cpu.mode", "cpython.gc.generation",
    "synapse.cap", "synapse.observer", "synapse.observer.value", "synapse.prompt.version", "synapse.role"})
# Domain label keys (count/observe), each with its value shape. The span shapes come from tracing so the two cannot drift.
DOMAIN_KEYS = {
    "synapse.call.event": re.compile(r"started|ended"), "synapse.outcome": _ENUM,
    "synapse.moment": re.compile(r"[a-z][a-z0-9_.]{0,39}"),
    **{k: _SHAPE[k] for k in ("synapse.tool.outcome", "synapse.tool.kind", "synapse.guard.verdict",
                              "synapse.flow.node_status", "synapse.handoff.from", "synapse.handoff.to")},
    "synapse.tool.reason": _ENUM,  # a registered audit reason on the span; on a metric any bounded name, capped
    "synapse.escalation.trigger": _ENUM, "synapse.budget.kind": ENTRY_NAME,  # a budget name, as the config validates it
    "synapse.assistant.status": re.compile(r"said|limit|unavailable|ended"),
    "synapse.cert.identity": re.compile(r"[a-z][a-z0-9-]{0,39}"), "synapse.cert.kind": re.compile(r"server|client|ca"),
    # synapse.turn.stage (workers/turn_trace.py): the stage, the turn's class, and how the end of the caller's turn was decided
    "synapse.turn.stage": re.compile(r"e2e|eot|stt|turn_hook|llm1|llm2|tts_ttfb|tool|handoff_span|handoff_switch|handoff_callstate"
                                     r"|transfer_line_gap|new_agent_gap|filler_silence"),
    "synapse.turn.class": re.compile(r"opening|no_tool|tool|knowledge|handoff"),
    "synapse.turn.eot": re.compile(r"fast|held|silence"),
    # the route template that took call-state's lock, and the policy action a gate decided
    "synapse.lock.outcome": re.compile(r"got|timeout"),
    "synapse.lock.site": re.compile(r"(?:[A-Z]{3,7} /[A-Za-z0-9_./{}-]{0,120}|background|unrouted)"),
    "synapse.gate.action": re.compile(r"[a-z][a-z0-9_.]{0,39}"),
    # the knowledge service's provider calls (knowledge/ground/telemetry.py): a provider and a route name as the grounding file validates them ("-" is an unnamed route)
    "synapse.knowledge.provider": ENTRY_NAME, "synapse.knowledge.route": re.compile(rf"{ENTRY_NAME.pattern}|-"),
    "synapse.knowledge.outcome": re.compile(r"found|none|unavailable"), "synapse.knowledge.code": _ENUM,
    "synapse.knowledge.wait_outcome": _ENUM}   # a busy wait's end: ok, the code its retry failed with, or cancelled
# value shapes for METRIC_KEYS entries; a key in neither table is capped only
_METRIC_SHAPES = {"gen_ai.tool.name": _ENUM, "gen_ai.agent.name": _ENUM, "synapse.observer": _ENUM,
                  "synapse.observer.value": _ENUM, "synapse.prompt.version": re.compile(r"(?:v[0-9]{3})?"),
                  "gen_ai.request.model": re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,79}"),
                  "synapse.role": re.compile(r"[a-z][a-z0-9._-]{0,39}"),  # a providers.toml role: observer.quality, eval.judge
                  "synapse.cap": re.compile(r"session_turns|session_tokens|daily_tokens_per_admin|turn_tool_calls|wall_s")}
# distinct values kept per label key in this process; past it a value becomes "other"
CAPS = {"gen_ai.tool.name": 40, "gen_ai.agent.name": 30, "synapse.handoff.from": 30, "synapse.handoff.to": 30,
        "gen_ai.request.model": 20, "synapse.lock.site": 150, "synapse.gate.action": 80}
DEFAULT_CAP = 50
_seen: dict[str, set] = {}
_metric_lock = threading.Lock()
LOG_KEYS = frozenset({"exception.type"})  # not the message or stack trace: either can quote the caller
# Loggers whose line keeps a body: the format string only (record.msg, never its arguments), masked and cut to LOG_BODY_MAX.
# Synapse code logs a literal with %-arguments or a json.dumps event line, whose body is its event name only (tests/test_otel.py),
# so the body holds no caller data. Any
# other logger (livekit, httpx, a library) sends its level, logger name and ids with no body.
LOG_BODY_LOGGERS = ("synapse", "uvicorn.error")
LOG_BODY_MAX = 160

_METHODS = frozenset({"GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"})
_QUERY = re.compile(r"\?[^\n]+")
# 1 ms to 10 s: lock waits and holds, gate time, fsync and COMMIT (call-state's lock wait is bounded at 10 s)
FAST_BUCKETS = (0.001, 0.0025, 0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10)
_BUCKETS = (0.005, 0.01, 0.025, 0.05, 0.075, 0.1, 0.25, 0.5, 0.75, 1, 2.5, 5, 7.5, 10)
# Latency histograms that bring no buckets of their own (livekit's, the tool latency) take _BUCKETS: the SDK default starts
# at 5 s, so every p95 under 5 s would read about 4.75 s. A tool slower than 10 s lands in +Inf. Longer work
# (synapse.call.duration) keeps the default.
LATENCY_HISTOGRAMS = ("lk.agents.turn.*", "gen_ai.client.operation.duration", "synapse.tool.duration")
# A caller turn's stages and dead air: 2, 2.5 and 4 are edges, so the shares over 2 s, the 2.5 s ceiling and 4 s are exact.
TURN_BUCKETS = (0.05, 0.1, 0.25, 0.5, 0.75, 1, 1.5, 2, 2.5, 3, 4, 5, 7.5, 10)


def mask_log(text: str) -> str:
    """The span masker's chain (mask_text) after the query string goes: a URL in a log line can carry caller speech."""
    return mask_text(_QUERY.sub("?[query withheld]", text))


class MaskLogs(LogRecordProcessor):
    """Runs before the batch processor, on the same record: masks the body and drops every attribute off LOG_KEYS (the
    `extra` fields, code paths, exception message and stack trace)."""

    def on_emit(self, log_record) -> None:
        r = log_record.log_record
        # a span nothing exports (one UNDER_CALL drops, an unknown call's request): no ids, never a trace Langfuse lacks
        if not exported_trace(trace.get_current_span(r.context).get_span_context(), UNEXPORTED.get()):
            r.trace_id, r.span_id, r.trace_flags = 0, 0, trace.TraceFlags(0)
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


def _template(record: logging.LogRecord) -> str:
    """The format string. A line built whole as json.dumps of an event is data, not a format string: its event name only.
    A message that is not a string (an exception, an object) has none."""
    if not isinstance(msg := record.msg, str):
        return ""
    if record.args or not msg.startswith(("{", "[")):
        return msg
    try:
        event = json.loads(msg).get("event")
    except (ValueError, AttributeError):
        return ""
    return event if isinstance(event, str) and _ENUM.fullmatch(event) else ""


class _TemplateHandler(LoggingHandler):
    """Hands the SDK a copy of the record whose message is its format string (known loggers) or empty (any other), so a
    formatted argument never becomes the body. The other handlers see the record unchanged."""

    def emit(self, record: logging.LogRecord) -> None:
        r = copy.copy(record)
        known = record.name == LOG_BODY_LOGGERS[1] or record.name.split(".")[0] == LOG_BODY_LOGGERS[0]
        r.msg, r.args = (_template(record) if known else ""), None
        super().emit(r)


def _plain_points(points):
    return [dataclasses.replace(p, exemplars=[dataclasses.replace(e, filtered_attributes=None) for e in p.exemplars])
            for p in points]


class _Buckets(Aggregation):
    """The SDK default, except a LATENCY_HISTOGRAMS histogram with no advisory buckets takes _BUCKETS. It sits on the one
    View: a second View matching the same instrument would export a second stream of the same name. Not a
    DefaultAggregation subclass: the SDK skips a View's aggregation of that type."""

    def _create_aggregation(self, instrument, *args, **kwargs):
        if isinstance(instrument, Histogram) \
                and not getattr(getattr(instrument, "_advisory", None), "explicit_bucket_boundaries", None) \
                and any(fnmatch.fnmatchcase(instrument.name, p) for p in LATENCY_HISTOGRAMS):
            return ExplicitBucketHistogramAggregation(_BUCKETS)._create_aggregation(instrument, *args, **kwargs)
        return DefaultAggregation()._create_aggregation(instrument, *args, **kwargs)


class _ExportedSpans(TraceBasedExemplarFilter):
    """A sampled span, as the SDK default, but never a creation request's span: whether it exports is known only at the
    request's end, so a measurement inside it (a dispatch call) could name a span Langfuse never gets."""

    def should_sample(self, value, time_unix_nano, attributes, context) -> bool:
        span = trace.get_current_span(context)
        return super().should_sample(value, time_unix_nano, attributes, context) and \
            getattr(getattr(span, "instrumentation_scope", None), "name", None) != PENDING_SCOPE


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


class _Shaped:
    """A histogram recorded outside count/observe (the httpx patch, genai) whose labels still pass metric_attrs. The server
    histogram is not one: its route is a template from code, and a cap would fold real routes into other."""

    def __init__(self, inner):
        self._inner = inner

    def record(self, value, attributes=None, context=None) -> None:
        self._inner.record(value, metric_attrs(attributes or {}), context=context)


class Telemetry:
    """The meter and logger providers of one process and its instruments."""

    def __init__(self, resource: Resource, metric_reader, log_exporter):
        self.resource = resource
        self.meter_provider = MeterProvider(resource=resource, metric_readers=[metric_reader], shutdown_on_exit=False,
                                            exemplar_filter=_ExportedSpans(),
                                            views=[View(instrument_name="*", attribute_keys=set(METRIC_KEYS) | set(DOMAIN_KEYS),
                                                         aggregation=_Buckets())])
        self.instruments = {}  # (scope, name) -> instrument, for count/observe/gauge
        meter = self.meter_provider.get_meter("synapse.otel")
        self.server_duration = meter.create_histogram("http.server.request.duration", unit="s",
                                                      explicit_bucket_boundaries_advisory=_BUCKETS)
        self.client_duration = _Shaped(meter.create_histogram("http.client.request.duration", unit="s",
                                                              explicit_bucket_boundaries_advisory=_BUCKETS))
        self.token_usage = _Shaped(meter.create_histogram("gen_ai.client.token.usage", unit="{token}"))
        self.operation_duration = _Shaped(meter.create_histogram("gen_ai.client.operation.duration", unit="s",
                                                                 explicit_bucket_boundaries_advisory=_BUCKETS))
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


def _cert_expiry(meter, service: str, env: Mapping) -> None:
    """synapse.cert.expiry: seconds left on the leaf (tls.crt, kind client or server) and the CA (ca.crt) of the
    TLS_CLIENT_DIR and TLS_SERVER_DIR folders, read on each collection. An absent or unreadable file gives no point;
    the CA of two folders gives the nearer end. A bundle is read at its first certificate only (during a CA roll, a
    two-CA ca.crt reports whichever comes first)."""
    def read(_):
        left: dict[str, float] = {}
        for var, leaf in (("TLS_CLIENT_DIR", "client"), ("TLS_SERVER_DIR", "server")):
            for name, kind in (("tls.crt", leaf), ("ca.crt", "ca")):
                try:
                    end = validity(Path(env.get(var) or "/nonexistent", name).read_bytes())[1]
                except (OSError, ValueError):
                    continue
                left[kind] = min(left.get(kind, math.inf), end - time.time())
        return [Observation(v, metric_attrs({"synapse.cert.identity": service, "synapse.cert.kind": k}))
                for k, v in left.items()]
    meter.create_observable_gauge("synapse.cert.expiry", unit="s", callbacks=[read])


_current: Telemetry | None = None
_lock = threading.Lock()


def setup(service: str, env=os.environ, *, global_meter: bool = False) -> Telemetry | None:
    """Once per process. OTEL_SERVICE_NAME (the compose service name) wins over `service`. TLS as for Langfuse: https
    presents TLS_CLIENT_DIR's certificate; plain http is refused under SYNAPSE_REQUIRE_TLS=1.

    No global provider is set unless `global_meter` (the agent worker, for livekit's own metrics): FastAPI records
    its own request metrics, spans and exception logs on any global provider, which would double ours and carry the path.
    No span exporter: Langfuse is the only trace store."""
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
        t = Telemetry(resource, PeriodicExportingMetricReader(
                          _PlainExemplars(OTLPMetricExporter(endpoint=f"{endpoint}/v1/metrics", timeout=5, **tls)),
                          export_interval_millis=15000),
                      OTLPLogExporter(endpoint=f"{endpoint}/v1/logs", timeout=5, **tls))
        if global_meter:
            metrics.set_meter_provider(t.meter_provider)
        logging.getLogger().addHandler(t.handler)
        _cert_expiry(t.meter_provider.get_meter(__name__), resource.attributes["service.name"], env)
        _patch_httpx()
        _current = t
        for name in list(_gauges):
            _make_gauge(t, name)
        return t


def bridge_logger(name: str) -> None:
    """Also bridge a logger that does not propagate to the root (uvicorn's, after uvicorn.Config has set them up)."""
    lg = logging.getLogger(name)
    if _current is not None and _current.handler not in lg.handlers:
        lg.addHandler(_current.handler)


def flush(timeout: float = 2.0) -> bool:
    return _current.flush(timeout) if _current is not None else True


def instrument(app):
    """The ASGI app with request timing; the app itself when telemetry is off."""
    return _Requests(app, _current) if _current is not None else app


def _method(m: str) -> str:
    return m if m in _METHODS else "_OTHER"


class _Requests:
    """Pure ASGI. Labels: method, route template (never the raw path, which carries ids), status. Opens no span: the
    exemplar is the Langfuse request span that tracing._TraceRequests left in scope[REQUEST_CONTEXT], if any."""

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
                self.t.server_duration.record(time.perf_counter() - started, attrs, context=scope.get(REQUEST_CONTEXT))
            except Exception as e:
                warn_limited("otel server metric", e)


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


def genai(model: str, input_tokens: int, output_tokens: int, seconds: float | None = None, *, cache_read: int = 0,
          cache_write: int = 0, role: str | None = None) -> None:
    """gen_ai.client.token.usage (token types input, output, and cache_read and cache_creation, which are subsets of input)
    and gen_ai.client.operation.duration for one model call: model, counts and time only, and role on the token series only. input_tokens is the total input,
    as livekit's voice points report it.
    The voice path's calls are livekit's own (the same metric names); this covers the SDK calls (the Meter in BoundSDK.create)."""
    if (t := _current) is None:
        return
    try:
        attrs = {"gen_ai.operation.name": "chat", "gen_ai.request.model": model,
                 "gen_ai.provider.name": "anthropic" if model.startswith("claude") else "other"}
        if role:
            attrs["synapse.role"] = role
        for kind, n in (("input", input_tokens), ("output", output_tokens)):
            t.token_usage.record(n, {**attrs, "gen_ai.token.type": kind})
        for kind, n in (("cache_read", cache_read), ("cache_creation", cache_write)):
            if n:
                t.token_usage.record(n, {**attrs, "gen_ai.token.type": kind})
        if seconds is not None:
            # no synapse.role: the duration series keeps the GenAI semconv attributes it had.
            # Role is on the token series, where cost is read by role.
            t.operation_duration.record(seconds, {k: v for k, v in attrs.items() if k != "synapse.role"})
    except Exception as e:
        warn_limited("otel genai metric", e)


def assistant_soft_limit(cap: str) -> None:
    """One builder soft limit crossed (cap names it: session_tokens or daily_tokens_per_admin). Never the session or admin."""
    count(__name__, "synapse.assistant.soft_limit", attrs={"synapse.cap": cap}, unit="{crossing}")


def observer_reading(observer: str, value: str, agent: str, prompt_version) -> None:
    """One observer reading (guard, sentiment, quality) as a count by observer, value, agent and prompt version. Never the call id."""
    count(__name__, "synapse.observer.readings", attrs={
        "synapse.observer": observer, "synapse.observer.value": value, "gen_ai.agent.name": agent,
        "synapse.prompt.version": str(prompt_version or "")}, unit="{reading}")


def metric_attrs(attrs: Mapping) -> dict:
    """Keys on METRIC_KEYS or DOMAIN_KEYS only. A value off its shape (a string that does not match, or no string), or a value past its key's cap of distinct
    values seen in this process, becomes "other": no free text and no unbounded label."""
    out = {}
    with _metric_lock:
        for k, v in attrs.items():
            if k not in METRIC_KEYS and k not in DOMAIN_KEYS:
                continue
            shape = DOMAIN_KEYS.get(k) or _METRIC_SHAPES.get(k)
            if shape is not None and not (isinstance(v, str) and shape.fullmatch(v)):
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


def count(scope: str, name: str, value: float = 1, attrs: Mapping | None = None, *, unit: str, context=None,
          description: str = "") -> None:
    """Adds to counter `name` of meter `scope` (the caller's __name__), with labels through metric_attrs."""
    if (t := _current) is None:
        return
    try:
        _instrument(t, scope, name, lambda m: m.create_counter(name, unit=unit, description=description)).add(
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


_gauges: dict[str, tuple[str, str, object]] = {}  # name -> (scope, unit, read) of every gauge() call; the newest read wins


def gauge(scope: str, name: str, read, *, unit: str) -> None:
    """Observable gauge `name` of meter `scope`, no labels: read() gives its value at each export, None for none. Kept until
    setup() when telemetry is not on yet (call-state builds its app before serving sets it up). A later call replaces read."""
    _gauges[name] = (scope, unit, read)
    if (t := _current) is not None:
        _make_gauge(t, name)


def _make_gauge(t: Telemetry, name: str) -> None:
    scope, unit, _ = _gauges[name]

    def observe_now(_):
        try:
            v = _gauges[name][2]()
        except Exception as e:  # telemetry never fails an export
            warn_limited("otel gauge", e)
            return []
        return [] if v is None else [Observation(v)]

    try:
        _instrument(t, scope, name, lambda m: m.create_observable_gauge(name, unit=unit, callbacks=[observe_now]))
    except Exception as e:
        warn_limited("otel gauge", e)
