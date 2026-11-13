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


class FakeCallState:
    calls = {"abcdef01abcdef01abcdef01abcdef01": ("tok-a", "verified", "C1001"), "abcdef02abcdef02abcdef02abcdef02": ("tok-u", "unverified", None)}

    def get_state(self, call_id, token):
        tok, state, cust = self.calls.get(call_id, (None, None, None))
        if token != tok:
            raise PermissionError
        return {"state": state, "customer_id": cust}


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
    return c.post(f"/calls/{call['call_id']}/verify", json={"customer_id": cid, "pin": pin, "card_last4": last4},
                  headers={"X-Keypad-Token": call["keypad_token"]})


def test_create_call_span_has_session(traced):
    c, exp, _ = traced
    cid = c.post("/calls").json()["call_id"]
    s = by_route(exp, "/calls")[0]
    assert s.attributes["langfuse.session.id"] == cid and s.attributes["synapse.outcome"] == "allowed"
    assert s.attributes["langfuse.observation.metadata.agent"] == "caller"
    assert s.name == "callstate POST /calls"


def test_refused_action_records_reason_and_agent(traced):
    c, exp, app = traced
    call = c.post("/calls").json()
    tok = app.state.calls[call["call_id"]]["worker_token"]
    c.post(f"/calls/{call['call_id']}/action/list_cards", json={"card": ""},
           headers={"Authorization": f"Bearer {tok}", "X-Synapse-Agent": "lost_card"})
    s = by_route(exp, "/calls/{call_id}/action/list_cards")[0]
    assert s.attributes["synapse.outcome"] == "refused"
    assert s.attributes["synapse.refusal_reason"] == "state is unverified"
    assert s.attributes["langfuse.observation.metadata.agent"] == "lost_card"
    assert s.attributes["http.response.status_code"] == 403
    assert s.name == "callstate POST /calls/{call_id}/action/list_cards"


def test_wrong_pin_is_refused_bad_credentials(traced):
    c, exp, _ = traced
    call = c.post("/calls").json()
    assert verify(c, call, pin="0000").status_code == 401
    s = by_route(exp, "/calls/{call_id}/verify")[0]
    assert s.attributes["synapse.outcome"] == "refused" and s.attributes["synapse.refusal_reason"] == "bad credentials"


def test_unaudited_4xx_is_refused_with_http_status(traced):
    c, exp, _ = traced
    call = c.post("/calls").json()
    c.get(f"/calls/{call['call_id']}/state", headers={"Authorization": "Bearer wrong"})
    s = by_route(exp, "/calls/{call_id}/state")[0]
    assert s.attributes["synapse.outcome"] == "refused" and s.attributes["synapse.refusal_reason"] == "http 403"


@pytest.mark.parametrize("value", ["Lost Card!", "x" * 33, "../etc"])
def test_bad_agent_header_recorded_as_unknown(traced, value):
    c, exp, app = traced
    call = c.post("/calls").json()
    tok = app.state.calls[call["call_id"]]["worker_token"]
    c.get(f"/calls/{call['call_id']}/state", headers={"Authorization": f"Bearer {tok}", "X-Synapse-Agent": value})
    found = by_route(exp, "/calls/{call_id}/state")
    assert len(found) == 1
    assert found[0].attributes["langfuse.observation.metadata.agent"] == "unknown"
    assert value not in json.dumps(dict(found[0].attributes))


def test_newline_agent_header_is_unknown():
    from synapse.tracing import _agent
    assert _agent({"headers": [(b"x-synapse-agent", b"lost_card\nfoo")]}) == "unknown"


def test_health_and_static_not_traced(traced):
    c, exp, _ = traced
    c.get("/")
    c.get("/healthz")
    assert len(spans(exp)) == 0  # get_finished_spans returns a tuple


def test_parent_trace_is_continued(traced):
    c, exp, _ = traced
    tp = "00-0af7651916cd43dd8448eb211c80319c-b7ad6b7169203331-01"
    c.post("/calls", headers={"traceparent": tp, "Authorization": "Bearer x"})
    s = by_route(exp, "/calls")[0]
    assert format(s.context.trace_id, "032x") == "0af7651916cd43dd8448eb211c80319c"
    assert format(s.parent.span_id, "016x") == "b7ad6b7169203331"


def test_no_secret_in_service_spans(traced):
    c, exp, app = traced
    call = c.post("/calls").json()
    cid = call["call_id"]
    tok = app.state.calls[cid]["worker_token"]
    assert verify(c, call).status_code == 200
    c.post(f"/calls/{cid}/action/request_freeze", json={"card": "card-1"}, headers={"Authorization": f"Bearer {tok}"})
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
    assert s.attributes["langfuse.session.id"] == "abcdef02abcdef02abcdef02abcdef02" and s.attributes["langfuse.observation.metadata.agent"] == "lost_card"


def test_memory_bad_token_records_reason(tmp_path, mem):
    provider, exp = mem
    c = TestClient(create_memory_app(FakeCallState(), str(tmp_path / "m.db"), tracer_provider=provider))
    c.get("/calls/abcdef01abcdef01abcdef01abcdef01/memory", headers={"Authorization": "Bearer nope"})
    s = by_route(exp, "/calls/{call_id}/memory")[0]
    assert s.attributes["synapse.refusal_reason"] == "bad token"


def test_http_callstate_sends_agent_and_trace_headers(mem, monkeypatch):
    import httpx

    from synapse.memory.app import HttpCallState
    seen = {}

    def fake_get(url, headers, timeout):
        seen.update(headers)
        return httpx.Response(200, json={"state": "verified"}, request=httpx.Request("GET", url))
    monkeypatch.setattr(httpx, "get", fake_get)
    provider, _ = mem
    with provider.get_tracer("t").start_as_current_span("s"):
        HttpCallState().get_state("c1", "tok")
    assert seen["X-Synapse-Agent"] == "memory" and "traceparent" in seen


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


def test_unmatched_route_and_bad_call_id_are_not_recorded_raw(traced):
    c, exp, _ = traced
    c.get("/calls/" + "x" * 500 + "/nothing")
    c.get("/calls/" + "Z" * 300 + "/state", headers={"Authorization": "Bearer x"})
    assert len(spans(exp)) == 2
    for s in spans(exp):
        assert "x" * 50 not in json.dumps(dict(s.attributes)) + s.name and "Z" * 50 not in json.dumps(dict(s.attributes)) + s.name
        assert "langfuse.session.id" not in s.attributes
    assert spans(exp)[0].attributes["http.route"] == "unmatched"


def test_agent_header_ignored_without_bearer(traced):
    c, exp, _ = traced
    call = c.post("/calls", headers={"X-Synapse-Agent": "lost_card"}).json()
    c.post(f"/calls/{call['call_id']}/verify", json={"customer_id": "C1001", "pin": "0", "card_last4": "1"},
           headers={"X-Keypad-Token": call["keypad_token"], "X-Synapse-Agent": "lost_card"})
    assert all(s.attributes["langfuse.observation.metadata.agent"] == "caller" for s in spans(exp))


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
    app = (create_app(dispatcher=FakeDispatcher(), audit_path=str(tmp_path / "a.jsonl"), tracer_provider=provider)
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


def test_origin_refusal_span_has_the_audit_reason(traced, tmp_path):
    c, exp, _ = traced
    foreign = page_client(c.app, headers={"Origin": "http://evil.example"})
    assert foreign.post("/calls").status_code == 403
    assert foreign.post("/calls").status_code == 403  # folded into the first audit row, still a refused span
    rows = [json.loads(line) for line in (tmp_path / "a.jsonl").read_text().splitlines()]
    assert [r["reason"] for r in rows] == ["origin"]
    for s in by_route(exp, "/calls"):
        assert s.attributes["synapse.outcome"] == "refused" and s.attributes["synapse.refusal_reason"] == "origin"


def test_rate_limit_refusal_span_has_the_audit_reason(tmp_path, mem, monkeypatch):
    monkeypatch.setenv("CALL_RATE_LIMIT", "1")
    provider, exp = mem
    app = create_app(dispatcher=FakeDispatcher(), audit_path=str(tmp_path / "a.jsonl"), tracer_provider=provider)
    c = page_client(app)
    assert c.post("/calls").status_code == 200 and c.post("/calls").status_code == 429
    reason = json.loads((tmp_path / "a.jsonl").read_text().splitlines()[-1])["reason"]
    s = by_route(exp, "/calls")[1]
    assert s.attributes["synapse.outcome"] == "refused" and s.attributes["synapse.refusal_reason"] == reason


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
    assert s.attributes["langfuse.observation.metadata.agent"] == "front_door"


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
    h = {"Authorization": f"Bearer {app.state.calls[call['call_id']]['worker_token']}"}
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
    # tracing.py reads it for the span label; the clients (call-state and memory in common.py, knowledge) set it on their own requests; no handler touches it
    from pathlib import Path
    root = Path(__file__).resolve().parents[1] / "synapse"
    named = {p.relative_to(root).as_posix() for p in root.rglob("*.py") if "x-synapse-agent" in (t := p.read_text().lower()) or "agent_header" in t}
    assert named == {"tracing.py", "memory/app.py", "workers/common.py", "workers/knowledge.py"}
    memory = (root / "memory/app.py").read_text()
    assert memory.count("AGENT_HEADER") == 2 and "headers.get(AGENT_HEADER" not in memory  # import and the one outgoing call
