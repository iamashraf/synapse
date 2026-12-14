"""The real OTLP exporters, end to end on loopback: serving.server_config and the worker's setup_tracing send
metrics and logs to OTEL_EXPORTER_OTLP_ENDPOINT and no spans; spans go to the Langfuse provider's own URL only."""
import asyncio
import logging
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import httpx
import pytest
from fastapi import FastAPI
from opentelemetry.proto.collector.logs.v1.logs_service_pb2 import ExportLogsServiceRequest
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest

from synapse import otel, tracing
from synapse.serving import server_config


@pytest.fixture
def sink(monkeypatch):
    got: dict[str, list[bytes]] = {}

    class H(BaseHTTPRequestHandler):
        def do_POST(self):
            got.setdefault(self.path, []).append(self.rfile.read(int(self.headers["Content-Length"])))
            self.send_response(200)
            self.end_headers()

        def log_message(self, *a):
            pass

    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    root = logging.getLogger()
    handlers, level = list(root.handlers), root.level
    monkeypatch.setattr(otel, "_current", None)
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_ENDPOINT", f"http://127.0.0.1:{srv.server_port}")
    yield got, f"http://127.0.0.1:{srv.server_port}"
    if otel._current is not None:
        otel._current.meter_provider.shutdown(timeout_millis=1000)
        otel._current.logger_provider.shutdown()
    root.handlers, root.level = handlers, level
    srv.shutdown()


def _service_names(body: bytes) -> set[str]:
    req = ExportTraceServiceRequest.FromString(body)
    return {a.value.string_value for rs in req.resource_spans for a in rs.resource.attributes if a.key == "service.name"}


def test_a_service_started_through_serving_exports_metrics_and_logs_and_no_spans(sink, monkeypatch):
    got, _ = sink
    monkeypatch.setenv("OTEL_SERVICE_NAME", "knowledge")
    app = FastAPI()

    @app.get("/documents/{doc_id}")
    def doc(doc_id: str):
        return {}

    config = server_config(app, "127.0.0.1", 0)

    async def go():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=config.app), base_url="http://knowledge") as c:
            assert (await c.get("/documents/d1")).status_code == 200
    asyncio.run(go())
    logging.getLogger().setLevel(logging.INFO)
    canaries = ("C1234", "alice@example.com", "Alice Smith", "call-" + "a" * 32, "4821", "hello")
    logging.getLogger("synapse.e2e").warning("caller %s %s %s in %s pin %s said %s", *canaries)
    logging.getLogger("livekit.agents").warning("caller C1234 alice@example.com Alice Smith in call-%s said hello" % ("a" * 32))
    logging.getLogger("synapse.e2e").warning("lookup at /customers/x/memory?q=Alice Smith alice@example.com")
    logging.getLogger("uvicorn.error").error("Exception in ASGI application")
    assert otel.flush(10)
    assert {"/v1/metrics", "/v1/logs"} <= set(got) and "/v1/traces" not in got
    logs = [r for b in got["/v1/logs"] for rl in ExportLogsServiceRequest.FromString(b).resource_logs
            for sl in rl.scope_logs for r in sl.log_records]
    bodies = [r.body.string_value for r in logs]
    raw = b"".join(got["/v1/logs"])
    assert not [c for c in canaries if c.encode() in raw], "a canary reached /v1/logs"
    assert "caller %s %s %s in %s pin %s said %s" in bodies and "lookup at /customers/x/memory?[query withheld]" in bodies
    assert "Exception in ASGI application" in bodies
    assert b"http.server.request.duration" in got["/v1/metrics"][-1]


def test_langfuse_keeps_its_own_url_and_service_name_next_to_the_otel_env(sink, monkeypatch, tmp_path):
    got, base = sink
    monkeypatch.setenv("OTEL_SERVICE_NAME", "callstate")
    key = tmp_path / "sk"
    key.write_text("sk-test\n")
    env = {"LANGFUSE_HOST": base, "LANGFUSE_PUBLIC_KEY": "pk", "LANGFUSE_SECRET_KEY_FILE": str(key),
           "OTEL_EXPORTER_OTLP_ENDPOINT": base, "OTEL_SERVICE_NAME": "callstate"}
    provider = tracing.make_provider("synapse-worker", env)
    with provider.get_tracer("t").start_as_current_span("s"):
        pass
    assert tracing.flush(provider, 10)
    assert _service_names(got["/api/public/otel/v1/traces"][0]) == {"synapse-worker"}
    assert "/v1/traces" not in got
    provider.shutdown()


def test_the_worker_sends_its_spans_to_langfuse_only(sink, monkeypatch, tmp_path):
    from synapse.workers.common import setup_tracing
    got, base = sink
    key = tmp_path / "sk"
    key.write_text("sk-test\n")
    for k, v in {"LANGFUSE_HOST": base, "LANGFUSE_PUBLIC_KEY": "pk", "LANGFUSE_SECRET_KEY_FILE": str(key),
                 "OTEL_SERVICE_NAME": "agent"}.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setattr(otel.metrics, "set_meter_provider", lambda p: None)  # the global meter is set once per process
    proc = type("P", (), {"userdata": {}})()
    setup_tracing(proc)
    provider = proc.userdata["tracer_provider"]
    try:
        from opentelemetry.propagate import extract
        # under the call's root, as a real job is (adopt_call_trace): the worker exports nothing outside a call's trace
        with provider.get_tracer("lk").start_as_current_span("agent_turn", context=extract({"traceparent": f"00-{'a' * 32}-{'b' * 16}-01"})) as span:
            span.set_attributes({"lk.agent_name": "front_door", "lk.user_transcript": "my pin is 4821"})
        assert tracing.flush(provider, 10) and otel.flush(10)
        assert "/v1/traces" not in got
        assert _service_names(got["/api/public/otel/v1/traces"][0]) == {"synapse-worker"}
        assert b"4821" not in got["/api/public/otel/v1/traces"][0]
    finally:
        provider.shutdown()
