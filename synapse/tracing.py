"""Langfuse tracing shared by the services and the workers: one OTLP provider, call attributes, masking."""
import asyncio
import base64
import os
import re
import threading
from contextlib import asynccontextmanager
from collections.abc import Callable, Mapping, Sequence
from typing import Literal

from synapse.tls.clients import _check
from livekit.agents.telemetry.pii import is_pii_attribute
from opentelemetry import context as otel_context
from opentelemetry import trace
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.propagate import extract, inject
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import Event, ReadableSpan, SpanProcessor, TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor, SpanExporter, SpanExportResult
from opentelemetry.trace import SpanKind, Status

from synapse.guard import _ITEM_RE, _RUN, _weight, mask_output

AGENT_KEY = "langfuse.observation.metadata.agent"
AGENT_HEADER = "X-Synapse-Agent"
_AGENT_RE = re.compile(r"[a-z_]{1,32}")
_CALL_ID_RE = re.compile(r"[0-9a-f]{32}")  # what call-state's create_call generates (token_hex(16))

# Transcript-bearing keys that is_pii_attribute() does not cover (checked against livekit trace_types.py):
# exception text can quote what the model or a caller said.
CONTENT_KEYS = frozenset({"exception.message", "exception.stacktrace"})


def exporter_headers(public_key: str, secret_key: str) -> dict[str, str]:
    token = base64.b64encode(f"{public_key}:{secret_key}".encode()).decode()
    return {"Authorization": f"Basic {token}", "x-langfuse-ingestion-version": "4"}


def call_attributes(call_id: str, agent: str) -> dict[str, str]:
    return {"langfuse.session.id": call_id, "gen_ai.conversation.id": call_id, AGENT_KEY: agent}


class CallSpanProcessor(SpanProcessor):
    """Stamps call ID and agent on every span, root or child."""

    def __init__(self, resolve: Callable[[], tuple[str, str] | None]):
        self._resolve = resolve

    def on_start(self, span, parent_context=None) -> None:
        try:
            found = self._resolve()
        except Exception:
            return
        if not found:
            return
        attrs = call_attributes(*found)
        if AGENT_KEY in (span.attributes or {}):
            del attrs[AGENT_KEY]
        span.set_attributes(attrs)


_WORD = r"(?:zero|one|two|three|four|five|six|seven|eight|nine)"
# the last four of a card as the code writes them: "card ending 1111" and the read-back "card ending one one one one"
_LAST4 = re.compile(rf"(\bending\s+)(?:\d{{4}}(?!\d)|{_WORD}(?:[\s,.-]+{_WORD}){{3}}\b)", re.I)


def mask_text(text: str) -> str:
    """mask_output plus spoken digit words: a run of 8 or more digits in words ("four zero one one ...") is masked
    like the digits, keeping the last four digits' worth of words. Only runs that contain a word are touched here;
    digit runs and dates are mask_output's, so an ISO date survives. A card's last four after "ending" are masked in both
    forms the code writes (the model still sees them; only the export is masked)."""
    text = _LAST4.sub(r"\1[last four masked]", mask_output(text))

    def mask(m: re.Match) -> str:
        items = list(_ITEM_RE.finditer(m.group()))
        if sum(_weight(i.group()) for i in items) < 8 or not any(not i.group()[0].isdigit() for i in items):
            return m.group()
        keep, start = 0, len(items)
        while start and keep + _weight(items[start - 1].group()) <= 4:
            start -= 1
            keep += _weight(items[start].group())
        return "[number masked]" + (" " + m.group()[items[start].start():] if start < len(items) else "")
    return _RUN.sub(mask, text)


def _is_content(key: str) -> bool:
    return key in CONTENT_KEYS or is_pii_attribute(key)


def _mask_status(status: Status) -> Status:
    # an exception text can quote the caller; OTel and LiveKit put it in the status description
    if not status.description:
        return status
    return Status(status.status_code, mask_text(status.description))


def _mask(attrs: Mapping | None) -> dict:
    return {k: mask_text(v) if isinstance(v, str) and _is_content(k) else v for k, v in (attrs or {}).items()}


class MaskingExporter(SpanExporter):
    """Last line of defence: masks PINs and long digit runs in content attributes before export.

    Only content keys are masked; mask_output's number rule would corrupt ISO dates and long IDs elsewhere.
    """

    def __init__(self, inner: SpanExporter):
        self._inner = inner

    def export(self, spans: Sequence[ReadableSpan]) -> SpanExportResult:
        return self._inner.export([self._copy(s) for s in spans])

    @staticmethod
    def _copy(s: ReadableSpan) -> ReadableSpan:
        events = tuple(Event(e.name, _mask(e.attributes), e.timestamp) for e in s.events)
        return ReadableSpan(name=s.name, context=s.context, parent=s.parent, resource=s.resource,
                            attributes=_mask(s.attributes), events=events, links=s.links, kind=s.kind,
                            status=_mask_status(s.status), start_time=s.start_time, end_time=s.end_time,
                            instrumentation_scope=s.instrumentation_scope)

    def shutdown(self) -> None:
        self._inner.shutdown()

    def force_flush(self, timeout_millis: int = 30000) -> bool:
        return self._inner.force_flush(timeout_millis)


def make_provider(service: str, env: Mapping[str, str] = os.environ) -> TracerProvider | None:
    # Relay mode (TRACE_RELAY_URL) wins over direct Langfuse: no key, no Authorization header; the relay holds the key.
    # Spans, masking and the traceparent/call-attributes path are the same in both modes.
    relay = env.get("TRACE_RELAY_URL", "")
    host = relay or env.get("LANGFUSE_HOST", "")
    if not host:
        return None
    headers = None
    if not relay:
        public, secret = env.get("LANGFUSE_PUBLIC_KEY", ""), env.get("LANGFUSE_SECRET_KEY", "")
        if not public or not secret:
            raise ValueError("LANGFUSE_PUBLIC_KEY and LANGFUSE_SECRET_KEY must be set")
        headers = exporter_headers(public, secret)
    # shutdown_on_exit=False: the default exit hook drains the whole queue, and with Langfuse down that stalls exit
    provider = TracerProvider(resource=Resource.create({"service.name": service}), shutdown_on_exit=False)
    tls = {}
    if _check(host, env):  # https; plain http is refused under SYNAPSE_REQUIRE_TLS=1  # mutual TLS; urllib3 reads the files per new connection, so a renewal is picked up
        folder = env.get("TLS_CLIENT_DIR")
        if not folder:
            raise ValueError("TLS_CLIENT_DIR is required for an https " + ("TRACE_RELAY_URL" if relay else "LANGFUSE_HOST"))
        tls = {"certificate_file": f"{folder}/ca.crt", "client_certificate_file": f"{folder}/tls.crt",
               "client_key_file": f"{folder}/tls.key"}
    path = "/v1/traces" if relay else "/api/public/otel/v1/traces"
    exporter = OTLPSpanExporter(endpoint=f"{host.rstrip('/')}{path}", headers=headers, timeout=5, **tls)
    provider.add_span_processor(BatchSpanProcessor(
        MaskingExporter(exporter), max_queue_size=2048, max_export_batch_size=256, schedule_delay_millis=1000))
    return provider


def flush(provider: TracerProvider, timeout: float = 2.0) -> bool:
    """force_flush ignores its own timeout in this SDK, so the join is the bound."""
    t = threading.Thread(target=provider.force_flush, daemon=True)
    t.start()
    t.join(timeout)
    return not t.is_alive()


def inject_headers(headers: dict[str, str]) -> dict[str, str]:
    inject(headers)
    return headers


def set_outcome(outcome: Literal["allowed", "refused", "error"], reason: str = "") -> None:
    span = trace.get_current_span()
    span.set_attribute("synapse.outcome", outcome)
    if reason and outcome == "refused":
        span.set_attribute("synapse.refusal_reason", reason)


def set_call(call_id: str) -> None:
    span = trace.get_current_span()
    agent = (getattr(span, "attributes", None) or {}).get(AGENT_KEY, "caller")
    span.set_attributes(call_attributes(call_id, agent))


def _agent(scope) -> str:
    for k, v in scope["headers"]:
        if k == AGENT_HEADER.lower().encode():
            value = v.decode("latin-1")
            return value if _AGENT_RE.fullmatch(value) else "unknown"
    return "caller"


def _has_bearer(scope) -> bool:
    return any(k == b"authorization" and v[:7].lower() == b"bearer " for k, v in scope["headers"])


class _TraceRequests:
    """Pure ASGI middleware: one SERVER span per /calls request. Never records headers, queries or bodies.

    Only a request with a bearer token (service to service) may name an agent or join a trace; anyone else is
    `caller` on a fresh root span, so an anonymous client cannot forge a label or switch sampling off.
    """

    def __init__(self, app, service: str, provider: TracerProvider):
        self.app, self.service, self.tracer = app, service, provider.get_tracer("synapse.service")

    async def __call__(self, scope, receive, send):
        path = scope.get("path", "")
        if scope["type"] != "http" or not (path == "/calls" or path.startswith("/calls/")):
            return await self.app(scope, receive, send)
        trusted = _has_bearer(scope)
        carrier = {k.decode("latin-1"): v.decode("latin-1") for k, v in scope["headers"] if k == b"traceparent"}
        agent = _agent(scope) if trusted else "caller"
        status = 500

        async def send_wrapper(message):
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
            await send(message)

        with self.tracer.start_as_current_span(
                f"{self.service} {scope['method']} unmatched", kind=SpanKind.SERVER,
                context=extract(carrier) if trusted else otel_context.Context(),
                attributes={AGENT_KEY: agent}, record_exception=False, set_status_on_exception=False) as span:
            failed = False
            try:
                await self.app(scope, receive, send_wrapper)
            except Exception:
                failed = True
                raise
            finally:
                try:  # tracing must never fail a request or replace the handler's own exception
                    self._finish(span, scope, agent, status, failed)
                except Exception:
                    pass

    def _finish(self, span, scope, agent: str, status: int, failed: bool) -> None:
        if not span.is_recording():
            return
        route = getattr(scope.get("route"), "path", "unmatched")  # never the raw caller-controlled path
        span.update_name(f"{self.service} {scope['method']} {route}")
        span.set_attributes({"http.request.method": scope["method"], "http.route": route,
                             "http.response.status_code": status})
        call_id = scope.get("path_params", {}).get("call_id")
        if isinstance(call_id, str) and _CALL_ID_RE.fullmatch(call_id):
            span.set_attributes(call_attributes(call_id, agent))
        if "synapse.outcome" not in span.attributes:
            outcome = "error" if failed or status >= 500 else "refused" if status >= 400 else "allowed"
            span.set_attribute("synapse.outcome", outcome)
            if outcome == "refused":
                span.set_attribute("synapse.refusal_reason", f"http {status}")


def trace_requests(app, service: str, provider: TracerProvider) -> None:
    app.add_middleware(_TraceRequests, service=service, provider=provider)
    inner = app.router.lifespan_context

    @asynccontextmanager
    async def lifespan(a):
        async with inner(a) as state:
            yield state
        await asyncio.to_thread(flush, provider, 2.0)  # bounded: the join inside flush is the limit

    app.router.lifespan_context = lifespan
