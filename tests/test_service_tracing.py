import json
import os

import pytest
from fastapi.testclient import TestClient

from synapse.callstate.app import create_app
from synapse.memory.app import create_app as create_memory_app
from synapse.tracing import _TraceRequests

ORIGIN = "http://127.0.0.1:8800"  # the call page's origin: POST /calls needs it as Origin, every route needs it as Host


def page_client(app, headers=None):
    return TestClient(app, base_url=ORIGIN, headers={"Origin": ORIGIN, **(headers or {})})


CALL_TRACE, CALL_ROOT = "c0" * 16, "d1" * 8  # the call's stored trace, as call-state's /state answer names it


class FakeCallState:
    calls = {"abcdef01abcdef01abcdef01abcdef01": ("tok-a", "verified", "C1001"), "abcdef02abcdef02abcdef02abcdef02": ("tok-u", "unverified", None)}

    def get_state(self, call_id, token, caller_sid=""):
        tok, state, cust = self.calls.get(call_id, (None, None, None))
        if token != tok:
            raise PermissionError
        return {"state": state, "customer_id": cust, "traceparent": f"00-{CALL_TRACE}-{CALL_ROOT}-01"}


def in_call_trace(s):
    return format(s.context.trace_id, "032x") == CALL_TRACE and format(s.parent.span_id, "016x") == CALL_ROOT


class FakeDispatcher:
    def dispatch(self, agent_name, room, metadata):
        pass


@pytest.fixture
def traced(tmp_path, mem):
    provider, exp = mem
    app = create_app(dispatcher=FakeDispatcher(), audit_path=str(tmp_path / "a.jsonl"), tracer_provider=provider)
    return page_client(app), exp, app


def spans(exp):
    return exp.get_finished_spans()


def by_route(exp, route):
    return [s for s in spans(exp) if s.attributes.get("http.route") == route]


def verify(c, call, pin="4821", cid="C1001", last4="1111"):
    c.post(f"/calls/{call['call_id']}/caller_joined", json={"sid": "PA_first"}, headers={"Authorization": f"Bearer {c.app.state.calls[call['call_id']]['worker_token']}"})
    return c.post(f"/calls/{call['call_id']}/verify", json={"customer_id": cid, "pin": pin, "card_last4": last4},
                  headers={"X-Keypad-Token": call["keypad_token"]})


def test_create_call_span_has_session(traced):
    c, exp, _ = traced
    cid = c.post("/calls").json()["call_id"]
    s = by_route(exp, "/calls")[0]
    assert s.attributes["langfuse.session.id"] == cid and s.attributes["synapse.outcome"] == "allowed"
    assert s.attributes["langfuse.observation.metadata.agent"] == "caller"
    assert s.name == "callstate POST /calls"


def test_refused_action_records_reason_and_no_label_from_the_header(traced):
    c, exp, app = traced
    call = c.post("/calls").json()
    tok = app.state.calls[call["call_id"]]["worker_token"]
    c.post(f"/calls/{call['call_id']}/caller_joined", json={"sid": "PA_first"}, headers={"Authorization": f"Bearer {tok}"})
    c.post(f"/calls/{call['call_id']}/action/list_cards", json={"card": ""},
           headers={"Authorization": f"Bearer {tok}", "X-Synapse-Agent": "lost_card", "X-Caller-Sid": "PA_first"})
    s = by_route(exp, "/calls/{call_id}/action/list_cards")[0]
    assert s.attributes["synapse.outcome"] == "refused"
    assert s.attributes["synapse.refusal_reason"] == "state is unverified"
    assert "langfuse.observation.metadata.agent" not in s.attributes  # X-Synapse-Agent is forgeable: it never labels a span
    assert s.attributes["http.response.status_code"] == 403
    assert s.name == "callstate POST /calls/{call_id}/action/list_cards"


def test_wrong_pin_is_refused_bad_credentials(traced):
    c, exp, _ = traced
    call = c.post("/calls").json()
    assert verify(c, call, pin="0000").status_code == 401
    s = by_route(exp, "/calls/{call_id}/verify")[0]
    assert s.attributes["synapse.outcome"] == "refused" and s.attributes["synapse.refusal_reason"] == "bad credentials"


def test_unaudited_4xx_is_refused_with_http_status(traced):
    c, exp, app = traced
    call = c.post("/calls").json()
    cid = call["call_id"]
    wk = {"Authorization": f"Bearer {app.state.calls[cid]['worker_token']}", "X-Caller-Sid": "PA_first"}
    assert c.post(f"/calls/{cid}/caller_joined", json={"sid": "PA_first"}, headers=wk).status_code == 200
    assert c.patch(f"/calls/{cid}/transcript/99", json={"text": "x", "final": False}, headers=wk).status_code == 404
    s = by_route(exp, "/calls/{call_id}/transcript/{seq}")[0]
    assert s.attributes["synapse.outcome"] == "refused" and s.attributes["synapse.refusal_reason"] == "http 404"
    # a request with no valid credential for the call exports no span at all (owner rule: every span belongs to a call)
    c.get(f"/calls/{cid}/state", headers={"Authorization": "Bearer wrong"})
    assert by_route(exp, "/calls/{call_id}/state") == []


@pytest.mark.parametrize("value", ["Lost Card!", "x" * 33, "../etc"])
def test_agent_header_value_never_reaches_the_span(traced, value):
    c, exp, app = traced
    call = c.post("/calls").json()
    tok = app.state.calls[call["call_id"]]["worker_token"]
    c.get(f"/calls/{call['call_id']}/state", headers={"Authorization": f"Bearer {tok}", "X-Synapse-Agent": value})
    found = by_route(exp, "/calls/{call_id}/state")
    assert len(found) == 1
    assert "langfuse.observation.metadata.agent" not in found[0].attributes
    assert value not in json.dumps(dict(found[0].attributes))


def test_health_and_static_not_traced(traced):
    c, exp, _ = traced
    c.get("/")
    c.get("/healthz")
    assert len(spans(exp)) == 0  # get_finished_spans returns a tuple


def test_no_secret_in_service_spans(traced):
    c, exp, app = traced
    call = c.post("/calls").json()
    cid = call["call_id"]
    tok = app.state.calls[cid]["worker_token"]
    assert verify(c, call).status_code == 200
    c.post(f"/calls/{cid}/action/request_freeze", json={"card": "card-1"},
           headers={"Authorization": f"Bearer {tok}", "X-Caller-Sid": "PA_first"})
    blob = json.dumps([{"n": s.name, "a": dict(s.attributes), "e": [dict(e.attributes) for e in s.events],
                        "st": s.status.description} for s in spans(exp)])
    secrets = {"pin": "4821", "keypad_token": call["keypad_token"], "worker_token": tok, "room_token": call["token"],
               "livekit_secret": os.environ["LIVEKIT_API_SECRET"]}
    leaked = [name for name, v in secrets.items() if v in blob]
    assert leaked == []


def test_memory_refusal_records_reason(tmp_path, mem):
    provider, exp = mem
    c = TestClient(create_memory_app(FakeCallState(), str(tmp_path / "m.db"), tracer_provider=provider))
    r = c.get("/calls/abcdef02abcdef02abcdef02abcdef02/memory", headers={"Authorization": "Bearer tok-u", "X-Synapse-Agent": "lost_card"})
    assert r.status_code == 403
    s = by_route(exp, "/calls/{call_id}/memory")[0]
    assert s.attributes["synapse.outcome"] == "refused" and s.attributes["synapse.refusal_reason"] == "caller not verified"
    assert s.attributes["langfuse.session.id"] == "abcdef02abcdef02abcdef02abcdef02" and "langfuse.observation.metadata.agent" not in s.attributes
    assert in_call_trace(s)  # call-state accepted the token: an authenticated refusal stays in the call's trace


@pytest.mark.parametrize("auth", ["Bearer nope", "", "Basic tok-a"])
def test_memory_a_refused_or_missing_token_exports_nothing(tmp_path, mem, auth):
    provider, exp = mem
    c = TestClient(create_memory_app(FakeCallState(), str(tmp_path / "m.db"), tracer_provider=provider))
    assert c.get("/calls/abcdef01abcdef01abcdef01abcdef01/memory", headers={"Authorization": auth}).status_code == 403
    c.post("/calls", headers={"Authorization": auth})  # only call-state starts a call's trace: no fresh root here
    assert spans(exp) == ()


def test_an_unsampled_span_is_never_propagated(mem):
    from opentelemetry.sdk.trace import TracerProvider

    from synapse.tracing import _RecordOnly, inject_headers
    with TracerProvider(sampler=_RecordOnly()).get_tracer("scratch").start_as_current_span("s"):
        assert inject_headers({}) == {}  # a call request's scratch span: the receiver's link would point at nothing
    with mem[0].get_tracer("t").start_as_current_span("s"):
        assert "traceparent" in inject_headers({})


MEMORY_ROUTES = [("POST", "/memory", {"kind": "summary", "text": "x"}), ("GET", "/memory", None), ("DELETE", "/memory", None),
                 ("PUT", "/checkpoint", {"text": "x"}), ("GET", "/checkpoint", None), ("GET", "/recall", None)]


@pytest.mark.parametrize("method, tail, body", MEMORY_ROUTES)
def test_every_memory_call_route_joins_the_call_trace_through_the_state_lookup(tmp_path, mem, method, tail, body):
    """Memory keeps no trace of its own: call-state's answer to the credential check names the call's root span. Joined
    only with that answer; no credential, a refused one, an unknown call: nothing is exported."""
    provider, exp = mem
    c = TestClient(create_memory_app(FakeCallState(), str(tmp_path / "m.db"), tracer_provider=provider))
    known, unknown = "abcdef01abcdef01abcdef01abcdef01", "e" * 32
    for cid, auth in ((known, "Bearer nope"), (known, ""), (unknown, "Bearer tok-a")):
        c.request(method, f"/calls/{cid}{tail}", json=body, headers={"Authorization": auth})
    assert spans(exp) == ()
    c.request(method, f"/calls/{known}{tail}", json=body, headers={"Authorization": "Bearer tok-a"})
    (s,) = spans(exp)
    assert in_call_trace(s) and s.attributes["langfuse.session.id"] == known


def test_http_callstate_sends_agent_and_trace_headers(mem, monkeypatch):
    import httpx

    from synapse.memory.app import HttpCallState
    seen = {}

    def handler(request):
        seen.update(request.headers)
        return httpx.Response(200, json={"state": "verified"})
    provider, _ = mem
    with provider.get_tracer("t").start_as_current_span("s"):
        HttpCallState(transport=httpx.MockTransport(handler)).get_state("c1", "tok")
    assert seen["x-synapse-agent"] == "memory" and "traceparent" in seen


def test_services_run_untraced_without_endpoint(tmp_path, monkeypatch):
    monkeypatch.delenv("LANGFUSE_HOST", raising=False)
    app = create_app(dispatcher=FakeDispatcher(), audit_path=str(tmp_path / "a.jsonl"))
    assert page_client(app).post("/calls").status_code == 200
    assert not any(m.cls is _TraceRequests for m in app.user_middleware)
    assert not any(m.cls is _TraceRequests for m in create_memory_app(FakeCallState(), str(tmp_path / "m.db")).user_middleware)


TP_UNSAMPLED = "00-0af7651916cd43dd8448eb211c80319c-b7ad6b7169203331-00"
TP_SAMPLED = "00-0af7651916cd43dd8448eb211c80319c-b7ad6b7169203331-01"


def test_unsampled_traceparent_without_bearer_is_ignored_and_recorded(traced):
    c, exp, _ = traced  # TestClient raises server exceptions by default
    assert c.post("/calls", headers={"traceparent": TP_UNSAMPLED}).status_code == 200
    s = by_route(exp, "/calls")[0]
    assert s.parent is None and format(s.context.trace_id, "032x") != "0af7651916cd43dd8448eb211c80319c"


def test_sampled_traceparent_without_bearer_is_ignored(traced):
    c, exp, _ = traced
    c.post("/calls", headers={"traceparent": TP_SAMPLED})
    assert by_route(exp, "/calls")[0].parent is None


def test_unsampled_traceparent_with_bearer_never_fails_the_request(traced):
    c, exp, _ = traced
    assert c.post("/calls", headers={"traceparent": TP_UNSAMPLED, "Authorization": "Bearer x"}).status_code == 200


def test_handler_exception_propagates_not_a_tracing_error(mem):
    from fastapi import FastAPI

    from synapse.tracing import trace_requests
    provider, _ = mem
    app = FastAPI()

    @app.get("/calls/{call_id}/boom")
    def boom(call_id: str):
        raise RuntimeError("boom")
    trace_requests(app, "svc", provider)
    with pytest.raises(RuntimeError, match="boom"):
        TestClient(app).get("/calls/abcdef01abcdef01abcdef01abcdef01/boom", headers={"traceparent": TP_UNSAMPLED, "Authorization": "Bearer x"})


def test_unmatched_route_and_bad_call_id_are_not_recorded_raw(traced, tmp_path, mem):
    c, exp, _ = traced
    c.get("/calls/" + "x" * 500 + "/nothing")
    c.get("/calls/" + "Z" * 300 + "/state", headers={"Authorization": "Bearer x"})
    assert not spans(exp)  # call-state: no stored call, nothing exported
    c = TestClient(create_memory_app(FakeCallState(), str(tmp_path / "m.db"), tracer_provider=mem[0]))
    c.get("/calls/" + "x" * 500 + "/nothing")
    c.get("/calls/" + "Z" * 300 + "/state", headers={"Authorization": "Bearer x"})
    assert not spans(exp)  # memory: no call vouched for by call-state, nothing exported


def test_agent_header_never_labels_a_span(traced):
    c, exp, _ = traced
    call = c.post("/calls", headers={"X-Synapse-Agent": "lost_card"}).json()
    c.post(f"/calls/{call['call_id']}/verify", json={"customer_id": "C1001", "pin": "0", "card_last4": "1"},
           headers={"X-Keypad-Token": call["keypad_token"], "X-Synapse-Agent": "lost_card"})
    created = by_route(exp, "/calls")[0]
    assert created.attributes["langfuse.observation.metadata.agent"] == "caller"  # the creation route is the caller's, whatever the header says
    assert all("langfuse.observation.metadata.agent" not in s.attributes for s in spans(exp) if s is not created)


def test_exception_status_is_masked_on_export():
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

    from synapse.tracing import MaskingExporter
    inner = InMemorySpanExporter()
    p = TracerProvider()
    p.add_span_processor(SimpleSpanProcessor(MaskingExporter(inner)))
    with pytest.raises(RuntimeError):
        with p.get_tracer("t").start_as_current_span("s"):
            raise RuntimeError("caller said my pin is 4821")
    d = inner.get_finished_spans()[0].status.description
    assert "4821" not in d and "RuntimeError" in d


@pytest.mark.parametrize("which", ["callstate", "memory"])
def test_shutdown_flushes_the_provider(tmp_path, mem, monkeypatch, which):
    import synapse.tracing as tr
    calls = []
    monkeypatch.setattr(tr, "flush", lambda provider, timeout=2.0: calls.append((provider, timeout)) or True)
    provider, _ = mem
    app = (create_app(dispatcher=FakeDispatcher(), audit_path=str(tmp_path / "a.jsonl"), tracer_provider=provider, watch=False)
           if which == "callstate" else create_memory_app(FakeCallState(), str(tmp_path / "m.db"), tracer_provider=provider))
    with (page_client(app) if which == "callstate" else TestClient(app)):
        assert calls == []
    assert calls == [(provider, 2.0)]


def test_forbidden_host_is_refused_before_any_span(traced):
    c, exp, _ = traced
    bad = page_client(c.app, headers={"Origin": ORIGIN, "Host": "rebind.example:8800", "X-Synapse-Agent": "lost_card"})
    assert bad.post("/calls").status_code == 403
    assert bad.get("/calls/" + "a" * 32 + "/state", headers={"Authorization": "Bearer x"}).status_code == 403
    assert spans(exp) == ()


def test_an_origin_refusal_exports_nothing_and_keeps_the_audit_reason(traced, tmp_path):
    c, exp, _ = traced
    foreign = page_client(c.app, headers={"Origin": "http://evil.example"})
    assert foreign.post("/calls").status_code == 403
    assert foreign.post("/calls").status_code == 403  # folded into the first audit row, still a refused span
    rows = [json.loads(line) for line in (tmp_path / "a.jsonl").read_text().splitlines()]
    assert [r["reason"] for r in rows] == ["origin"]
    assert by_route(exp, "/calls") == []  # a refusal is not a call: no root that belongs to no call; the audit row keeps it


def test_a_rate_limit_refusal_exports_nothing_and_keeps_the_audit_reason(tmp_path, mem, monkeypatch):
    monkeypatch.setenv("CALL_RATE_LIMIT", "1")
    provider, exp = mem
    app = create_app(dispatcher=FakeDispatcher(), audit_path=str(tmp_path / "a.jsonl"), tracer_provider=provider)
    c = page_client(app)
    assert c.post("/calls").status_code == 200 and c.post("/calls").status_code == 429
    assert json.loads((tmp_path / "a.jsonl").read_text().splitlines()[-1])["reason"] == "rate_limit"
    [s] = by_route(exp, "/calls")  # only the created call: the refusal is not a call and exports nothing
    assert s.attributes["synapse.outcome"] == "allowed" and s.attributes["langfuse.session.id"] in app.state.calls


def test_closed_is_traced_like_the_other_worker_routes(traced):
    c, exp, app = traced
    call = c.post("/calls").json()
    tok = app.state.calls[call["call_id"]]["worker_token"]
    assert c.post(f"/calls/{call['call_id']}/closed",
                  headers={"Authorization": f"Bearer {tok}", "X-Synapse-Agent": "front_door"}).status_code == 200
    s = by_route(exp, "/calls/{call_id}/closed")[0]
    assert s.name == "callstate POST /calls/{call_id}/closed"
    assert s.attributes["synapse.outcome"] == "allowed"
    assert s.attributes["langfuse.session.id"] == call["call_id"]
    assert "langfuse.observation.metadata.agent" not in s.attributes


@pytest.mark.parametrize("which", ["callstate", "memory"])
def test_app_started_through_serving_flushes_on_shutdown(tmp_path, mem, monkeypatch, which):
    import threading
    import time

    import uvicorn

    import synapse.tracing as tr
    from synapse.serving import server_config
    calls = []
    monkeypatch.setattr(tr, "flush", lambda provider, timeout=2.0: calls.append((provider, timeout)) or True)
    provider, _ = mem
    app = (create_app(dispatcher=FakeDispatcher(), audit_path=str(tmp_path / "a.jsonl"), tracer_provider=provider)
           if which == "callstate" else create_memory_app(FakeCallState(), str(tmp_path / "m.db"), tracer_provider=provider))
    server = uvicorn.Server(server_config(app, "127.0.0.1", 0))  # ephemeral loopback port
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    try:
        deadline = time.monotonic() + 10
        while not server.started and time.monotonic() < deadline:
            time.sleep(0.02)
        assert server.started, "server did not start within 10 s"
        assert calls == []
    finally:
        server.should_exit = True
        thread.join(timeout=10)
    assert not thread.is_alive()
    assert calls == [(provider, 2.0)]


def test_refused_handoff_and_join_record_the_audit_reason(traced):
    c, exp, app = traced
    call = c.post("/calls").json()
    h = {"Authorization": f"Bearer {app.state.calls[call['call_id']]['worker_token']}", "X-Caller-Sid": "PA_first"}
    c.post(f"/calls/{call['call_id']}/caller_joined", json={"sid": "PA_first"}, headers=h)
    c.post(f"/calls/{call['call_id']}/handoff", json={"to": "balance"}, headers=h)
    c.post(f"/calls/{call['call_id']}/joined", json={"agent": "lost_card"}, headers=h)
    s = by_route(exp, "/calls/{call_id}/handoff")[0]
    assert (s.attributes["synapse.outcome"], s.attributes["synapse.refusal_reason"]) == ("refused", "unknown target")
    s = by_route(exp, "/calls/{call_id}/joined")[0]
    assert (s.attributes["synapse.outcome"], s.attributes["synapse.refusal_reason"]) == ("refused", "no handoff pending for lost_card")


def test_agent_header_is_a_label_never_a_decision(traced):
    # the same requests under every label (and a forged one) get the same status and body
    c, _, app = traced
    call = c.post("/calls").json()
    tok = app.state.calls[call["call_id"]]["worker_token"]
    answers = set()
    for label in ("front_door", "lost_card", "summariser", "memory", "caller", "unknown", "forged!"):
        h = {"Authorization": f"Bearer {tok}", "X-Synapse-Agent": label}
        r = c.post(f"/calls/{call['call_id']}/action/list_cards", json={"card": ""}, headers=h)
        s = c.get(f"/calls/{call['call_id']}/state", headers=h)
        answers.add((r.status_code, r.text, s.status_code, s.text))
    assert len(answers) == 1


def test_only_the_label_code_names_the_agent_header():
    # tracing.py reads it for the span label; the clients (call-state and memory in common.py, knowledge, control, the memory extractor) set it on their own requests; no handler touches it
    from pathlib import Path
    root = Path(__file__).resolve().parents[1] / "synapse"
    named = {p.relative_to(root).as_posix() for p in root.rglob("*.py") if "x-synapse-agent" in (t := p.read_text().lower()) or "agent_header" in t}
    # call-state reads it for one purpose: the identity check of the agent a worker request claims (policy/agent_identity.py)
    assert named == {"tracing.py", "memory/app.py", "memory/extract.py", "workers/common.py", "workers/knowledge.py", "control/client.py",
                     "callstate/app.py", "policy/agent_identity.py",
                     "workers/mcp_tools.py", "mcpserver/app.py"}  # the bank relay passes it on to call-state untouched (MCP slice 6)
    memory = (root / "memory/app.py").read_text()
    assert memory.count("AGENT_HEADER") == 2 and "headers.get(AGENT_HEADER" not in memory  # import and the one outgoing call


# ---- make_provider: the key in the Authorization header, client cert re-read per new connection ----
import datetime as _dt
import http.server
import ssl
import threading

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest

from synapse.tracing import flush, make_provider

LF = {"LANGFUSE_HOST": "http://127.0.0.1:1", "LANGFUSE_PUBLIC_KEY": "pk-lf-x", "LANGFUSE_SECRET_KEY": "sk-lf-y"}


def capture_server(tls: ssl.SSLContext | None = None, keep_alive: bool = True):
    """Records (path, headers, body, client-cert serial) per request; keep-alive on, like a real server."""
    seen = []

    class H(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_POST(self):
            body = self.rfile.read(int(self.headers["Content-Length"]))
            der = self.connection.getpeercert(binary_form=True) if tls else None
            seen.append((self.path, {k.lower(): v for k, v in self.headers.items()}, body, x509.load_der_x509_certificate(der).serial_number if der else None))
            self.send_response(200)
            self.send_header("Content-Length", "0")
            if not keep_alive:
                self.send_header("Connection", "close")
            self.end_headers()

        def log_message(self, *a):
            pass

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    if tls:
        srv.socket = tls.wrap_socket(srv.socket, server_side=True)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, seen


def export_one(env, name="call.turn", **attrs):
    provider = make_provider("svc", env=env)
    provider.get_tracer("t").start_span(name, attributes=attrs).end()
    assert flush(provider, timeout=5)
    provider.shutdown()


def span_attrs(body):
    req = ExportTraceServiceRequest.FromString(body)
    return {s.name: sorted((a.key, a.value.string_value) for a in s.attributes)
            for r in req.resource_spans for ss in r.scope_spans for s in ss.spans}


def test_direct_mode_posts_to_langfuse_with_the_key():
    direct, seen = capture_server()
    try:
        export_one({**LF, "LANGFUSE_HOST": f"http://127.0.0.1:{direct.server_port}"}, "call.turn", **{"synapse.outcome": "allowed"})
    finally:
        direct.shutdown()
    path, headers, body, _ = seen[0]
    assert path == "/api/public/otel/v1/traces" and headers["authorization"].startswith("Basic ")
    assert "call.turn" in span_attrs(body)


def test_https_langfuse_needs_tls_client_dir():
    with pytest.raises(ValueError, match="TLS_CLIENT_DIR"):
        make_provider("svc", env={**LF, "LANGFUSE_HOST": "https://langfuse:3000"})


def _cert(subject, issuer, key, issuer_key, serial, *, ca=False, usage=None):
    now = _dt.datetime.now(_dt.UTC)
    b = (x509.CertificateBuilder().subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, subject)]))
         .issuer_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, issuer)])).public_key(key.public_key())
         .serial_number(serial).not_valid_before(now - _dt.timedelta(minutes=1)).not_valid_after(now + _dt.timedelta(hours=1))
         .add_extension(x509.BasicConstraints(ca=ca, path_length=None), True)
         .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(issuer_key.public_key()), False)
         .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), False)
         .add_extension(x509.SubjectAlternativeName([x509.IPAddress(__import__("ipaddress").ip_address("127.0.0.1"))]), False))
    if ca:
        b = b.add_extension(x509.KeyUsage(False, False, False, False, False, True, True, False, False), True)
    if usage:
        b = b.add_extension(x509.ExtendedKeyUsage([usage]), False)
    return b.sign(issuer_key, hashes.SHA256())


# Finding: the exporter's requests session pools the connection, so while the server keeps it alive the old leaf
# stays in use (expected [100, 100]); only a NEW connection (the server closed the old one) presents the rotated leaf.
@pytest.mark.parametrize("keep_alive, expected", [(True, [100, 100]), (False, [100, 200])])
def test_rotated_client_leaf_is_used_by_the_next_new_connection(tmp_path, keep_alive, expected):
    from cryptography.x509.oid import ExtendedKeyUsageOID as EKU
    pem, raw = serialization.Encoding.PEM, dict(format=serialization.PrivateFormat.PKCS8, encryption_algorithm=serialization.NoEncryption())
    ca_key, srv_key = ec.generate_private_key(ec.SECP256R1()), ec.generate_private_key(ec.SECP256R1())
    ca = _cert("ca", "ca", ca_key, ca_key, 1, ca=True)
    srv = _cert("srv", "ca", srv_key, ca_key, 2, usage=EKU.SERVER_AUTH)
    (tmp_path / "ca.crt").write_bytes(ca.public_bytes(pem))
    (tmp_path / "srv.crt").write_bytes(srv.public_bytes(pem))
    (tmp_path / "srv.key").write_bytes(srv_key.private_bytes(pem, **raw))
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(tmp_path / "srv.crt", tmp_path / "srv.key")
    ctx.load_verify_locations(tmp_path / "ca.crt")
    ctx.verify_mode = ssl.CERT_REQUIRED
    srv_, seen = capture_server(ctx, keep_alive)

    def rotate(serial):
        key = ec.generate_private_key(ec.SECP256R1())
        (tmp_path / "tls.crt").write_bytes(_cert("c", "ca", key, ca_key, serial, usage=EKU.CLIENT_AUTH).public_bytes(pem))
        (tmp_path / "tls.key").write_bytes(key.private_bytes(pem, **raw))

    rotate(100)
    provider = make_provider("svc", env={**LF, "LANGFUSE_HOST": f"https://127.0.0.1:{srv_.server_port}", "TLS_CLIENT_DIR": str(tmp_path)})
    try:
        for serial in (100, 200):
            if serial == 200:
                rotate(200)
            provider.get_tracer("t").start_span("s").end()
            assert flush(provider, timeout=5)
    finally:
        provider.shutdown()
        srv_.shutdown()
    assert [s[3] for s in seen] == expected


FORGED_ID = "0af7651916cd43dd8448eb211c80319c"


def test_memory_junk_bearer_and_forged_traceparent_exports_nothing(tmp_path, mem):
    provider, exp = mem
    c = TestClient(create_memory_app(FakeCallState(), str(tmp_path / "m.db"), tracer_provider=provider))
    r = c.get("/calls/abcdef01abcdef01abcdef01abcdef01/memory",
              headers={"Authorization": "Bearer junk", "X-Synapse-Agent": "lost_card", "traceparent": TP_SAMPLED})
    assert r.status_code == 403
    assert spans(exp) == ()


def test_memory_a_forged_traceparent_with_a_good_token_is_a_link_only(tmp_path, mem):
    provider, exp = mem
    c = TestClient(create_memory_app(FakeCallState(), str(tmp_path / "m.db"), tracer_provider=provider))
    c.get("/calls/abcdef01abcdef01abcdef01abcdef01/checkpoint", headers={"Authorization": "Bearer tok-a", "traceparent": TP_SAMPLED})
    (s,) = spans(exp)
    assert in_call_trace(s) and [format(l.context.trace_id, "032x") for l in s.links] == [FORGED_ID]


def test_callstate_junk_bearer_and_forged_traceparent_exports_nothing(traced):
    c, exp, _ = traced
    cid = c.post("/calls").json()["call_id"]
    r = c.get(f"/calls/{cid}/state", headers={"Authorization": "Bearer junk", "traceparent": TP_SAMPLED})
    assert r.status_code in (401, 403)
    assert by_route(exp, "/calls/{call_id}/state") == []


@pytest.mark.parametrize("joined", [False, True])
def test_a_service_without_the_hook_never_adopts_a_header_even_with_a_valid_credential(mem, joined):
    from fastapi import FastAPI

    from synapse.tracing import join_call, trace_requests
    provider, exp = mem
    app = FastAPI()

    @app.get("/calls/{call_id}/state")
    def state(call_id: str):
        if joined:  # what memory does once call-state accepted the credential
            join_call(call_id, f"00-{CALL_TRACE}-{CALL_ROOT}-01")
        return {}
    trace_requests(app, "svc", provider)
    for tp in (TP_SAMPLED, TP_UNSAMPLED):  # an unsampled claim does not switch recording off
        TestClient(app).get("/calls/" + "a" * 32 + "/state", headers={"Authorization": "Bearer ok", "traceparent": tp})
    found = by_route(exp, "/calls/{call_id}/state")
    assert len(found) == (2 if joined else 0)
    for s in found:
        assert in_call_trace(s) and [format(l.context.trace_id, "032x") for l in s.links] == [FORGED_ID]
        assert s.context.trace_flags.sampled


def test_a_malformed_traceparent_gives_no_link(tmp_path, mem):
    provider, exp = mem
    c = TestClient(create_memory_app(FakeCallState(), str(tmp_path / "m.db"), tracer_provider=provider))
    c.get("/calls/abcdef01abcdef01abcdef01abcdef01/checkpoint", headers={"Authorization": "Bearer tok-a", "traceparent": "00-xyz-1-01"})
    assert by_route(exp, "/calls/{call_id}/checkpoint")[0].links == ()


@pytest.mark.parametrize("stored", [False, True])  # True: call-state's stored-trace path, re-exported from a scratch span
@pytest.mark.parametrize("path", ["boom", "fail", "ok"])
def test_a_5xx_or_an_exception_marks_the_span_error_with_no_text(mem, path, stored):
    """Issue 3: a 5xx or an exception sets status ERROR; the status carries no description (it could quote the caller)."""
    from fastapi import FastAPI, Request
    from fastapi.responses import Response
    from opentelemetry.trace import StatusCode

    from synapse.tracing import CALL_AUTHED, join_call, trace_requests
    provider, exp = mem
    app = FastAPI()

    @app.get("/calls/{call_id}/{what}")
    def route(call_id: str, what: str, request: Request):
        request.scope[CALL_AUTHED] = call_id  # as call-state's credential check does: only then does a stored-trace span export
        if not stored:
            join_call(call_id, f"00-{CALL_TRACE}-{CALL_ROOT}-01")  # as memory does after call-state's check
        if what == "boom":
            raise RuntimeError("caller said 4821")
        return Response(status_code=503 if what == "fail" else 200)
    trace_requests(app, "svc", provider, stored_trace=(lambda cid: ("ab" * 16, "cd" * 8)) if stored else None)
    TestClient(app, raise_server_exceptions=False).get(f"/calls/abcdef01abcdef01abcdef01abcdef01/{path}")
    provider.force_flush()
    (s,) = spans(exp)
    assert s.status.status_code == (StatusCode.UNSET if path == "ok" else StatusCode.ERROR) and not s.status.description


def test_the_scratch_provider_records_whatever_sampler_the_environment_sets(monkeypatch):
    from opentelemetry.sdk.trace import TracerProvider
    monkeypatch.setenv("OTEL_TRACES_SAMPLER", "always_off")
    mw = _TraceRequests(lambda *a: None, "callstate", TracerProvider())
    with mw.scratch.start_as_current_span("x") as span:
        assert span.is_recording()


# --- knowledge, mcp and studio: a request exports only inside a call's or a chat's stored trace

HOSTILE_TP = "00-0af7651916cd43dd8448eb211c80319c-b7ad6b7169203331-01"
HOSTILE_TRACE = "0af7651916cd43dd8448eb211c80319c"
KNOW_CALL = "abcdef01abcdef01abcdef01abcdef01"


@pytest.fixture
def knowledge(tmp_path, mem, monkeypatch):
    from knowledge_fakes import FakeEmbedder, count_words, drop_floor_for_fake_scores, write
    from synapse.knowledge import search
    from synapse.knowledge.app import create_app as create_knowledge
    from synapse.knowledge.index import Index
    from synapse.knowledge.passages import load_corpus

    write(tmp_path, "fees-x", "public", "# Fees\n## Abroad\nA SWIFT payment costs 15 pounds and arrives in two days.")
    monkeypatch.setattr(search, "METHOD", "fused")
    monkeypatch.setattr(search, "GATE_SIGNAL", "cosine_top")
    drop_floor_for_fake_scores(monkeypatch)
    index = Index.build(load_corpus(tmp_path, count_words), FakeEmbedder())
    app = create_knowledge(index=index, callstate=FakeCallState(), tracer_provider=mem[0], read_token="r" * 20, write_token="w" * 20)
    return TestClient(app), mem[1]


def search_for(client, call=KNOW_CALL, token="tok-a", **headers):
    return client.post("/search", json={"call_id": call, "query": "swift payment", "tier": "unverified"},
                       headers={"Authorization": f"Bearer {token}", **headers})


def test_studio_knowledge_and_mcp_open_a_server_span_when_langfuse_is_set(knowledge, mem):
    client, exp = knowledge
    assert search_for(client).status_code == 200
    [s] = spans(exp)
    assert s.name == "knowledge POST /search" and in_call_trace(s)
    assert s.attributes["langfuse.session.id"] == KNOW_CALL and s.attributes["http.response.status_code"] == 200
    assert not any(a in s.attributes for a in ("http.url", "url.full", "http.request.body", "http.request.header.authorization"))


def _studio(tmp_path, monkeypatch, provider, handlers=None):
    from synapse.studio import routes as R
    from synapse.studio.api.staff import TestStaff
    from test_studio_api_foundation import Peer
    from tests.test_studio_assistant_routes import ALICE, BASE, Env

    env = Env(tmp_path, monkeypatch)
    app = R.build_app(env.studio, TestStaff(), decider=R.studio_decider(env.chain), routes=R.ROUTES,
                      handlers={**R.HANDLERS, **(handlers or {})}, ports={80: "internal"}, assistant=env.svc, tracer_provider=provider)
    http = TestClient(Peer(app), raise_server_exceptions=False)
    headers = {"x-peer": "staff-gateway", "x-test-staff": ALICE, "traceparent": HOSTILE_TP}
    sid = http.post(BASE + "/sessions", headers=headers).json()["id"]
    return app, http, headers, f"{BASE}/sessions/{sid}"


def test_the_three_services_trace_only_with_a_langfuse_host(tmp_path, monkeypatch):
    from synapse.mcpserver.app import Runner, create_app as create_mcp

    traced = lambda app: any(m.cls is _TraceRequests for m in app.user_middleware)
    (tmp_path / "a").mkdir(), (tmp_path / "b").mkdir()
    monkeypatch.delenv("LANGFUSE_HOST", raising=False)
    assert not traced(create_mcp(Runner(None, {}, None))) and not traced(_studio(tmp_path / "a", monkeypatch, None)[0])
    monkeypatch.setenv("LANGFUSE_HOST", "http://langfuse.invalid:3000")
    monkeypatch.setenv("LANGFUSE_PUBLIC_KEY", "pk")
    monkeypatch.setenv("LANGFUSE_SECRET_KEY", "sk")
    assert traced(create_mcp(Runner(None, {}, None))) and traced(_studio(tmp_path / "b", monkeypatch, None)[0])


def test_a_search_with_no_valid_credential_or_no_call_exports_nothing(knowledge):
    client, exp = knowledge
    assert search_for(client, token="wrong").status_code == 403
    assert search_for(client, call="e" * 32).status_code == 403  # a call nobody knows
    assert client.post("/search", json={"call_id": KNOW_CALL, "query": "x"}).status_code in (401, 403)  # no bearer at all
    assert client.get("/healthz").status_code == 200
    assert spans(exp) == ()


def test_an_incoming_traceparent_is_a_link_never_a_parent_on_knowledge(knowledge):
    client, exp = knowledge
    assert search_for(client, traceparent=HOSTILE_TP).status_code == 200
    [s] = spans(exp)
    assert in_call_trace(s) and format(s.context.trace_id, "032x") != HOSTILE_TRACE
    assert [format(link.context.trace_id, "032x") for link in s.links] == [HOSTILE_TRACE]


def test_an_incoming_traceparent_is_a_link_never_a_parent_on_studio(tmp_path, mem, monkeypatch):
    """A Builder chat route that joins a stored trace exports under its root, with the claimed traceparent only as a link.
    One that joins nothing, and every other studio route, exports nothing."""
    from synapse.studio import routes as R
    from synapse.tracing import join_call

    real = R.HANDLERS["assistant_session_get"]

    def joined(call):
        join_call(KNOW_CALL, f"00-{CALL_TRACE}-{CALL_ROOT}-01")
        return real(call)
    app, http, headers, session = _studio(tmp_path, monkeypatch, mem[0], {"assistant_session_get": joined})
    assert http.get(session.rsplit("/sessions/", 1)[0] + "/status", headers=headers).status_code < 500
    assert http.get(session + "/messages", headers=headers).status_code < 500  # a chat route that joined nothing
    assert spans(mem[1]) == ()
    assert http.get(session, headers=headers).status_code == 200
    [s] = spans(mem[1])
    assert s.name == "studio GET /internal/studio/v1/assistant/sessions/{sid}" and in_call_trace(s)
    assert [format(link.context.trace_id, "032x") for link in s.links] == [HOSTILE_TRACE]


from tests.test_mcp_server import env as mcp_env  # noqa: E402,F401 (fixture: the real call-state, MCP server and demo apps)


@pytest.fixture
def mcp_traced(mem, monkeypatch):
    """Call-state and the MCP server both export into one in-memory exporter; set before the env fixture builds them."""
    monkeypatch.setattr("synapse.callstate.app.make_provider", lambda service: mem[0])
    monkeypatch.setattr("synapse.mcpserver.app.make_provider", lambda service: mem[0])
    return mem[1]


def test_an_mcp_tool_hop_exports_under_its_calls_root_and_only_once_granted(mcp_traced, mcp_env):
    from tests.test_mcp_server import PROFILE

    env = mcp_env

    exp = mcp_traced
    cid = env.h.call_id
    assert env.run(PROFILE["name"], {"version": "v001", "args": {}})["ok"] is True
    tid, root = env.h.app.state.store.trace_of(cid)
    [hop] = [s for s in spans(exp) if s.name == "mcp POST /mcp"]
    assert (format(hop.context.trace_id, "032x"), format(hop.parent.span_id, "016x")) == (tid, root)
    assert hop.attributes["langfuse.session.id"] == cid
    before = len(spans(exp))
    assert env.run(PROFILE["name"], {"version": "v001", "args": {}}, call_id="e" * 32)["ok"] is False  # no such call: nothing joins
    assert env.run("not_a_tool", {"version": "v001", "args": {}})["ok"] is False  # a tool the call does not hold
    assert [s.name for s in spans(exp)[before:] if s.name.startswith("mcp ")] == []
