import json
import os

import pytest
from fastapi.testclient import TestClient

from synapse.callstate.app import create_app
from synapse.memory.app import create_app as create_memory_app


class FakeCallState:
    calls = {"a": ("tok-a", "verified", "C1001"), "u": ("tok-u", "unverified", None)}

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
    return TestClient(app), exp, app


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
    c.post(f"/calls/{call['call_id']}/action/list_cards", json={"card_id": ""},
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


@pytest.mark.parametrize("value", ["Lost Card!", "x" * 33, "lost_card\nfoo", "../etc"])
def test_bad_agent_header_recorded_as_unknown(traced, value):
    c, exp, app = traced
    call = c.post("/calls").json()
    tok = app.state.calls[call["call_id"]]["worker_token"]
    try:
        c.get(f"/calls/{call['call_id']}/state", headers={"Authorization": f"Bearer {tok}", "X-Synapse-Agent": value})
    except Exception:
        pass  # the client may refuse to send a newline header at all
    for s in by_route(exp, "/calls/{call_id}/state"):
        assert s.attributes["langfuse.observation.metadata.agent"] == "unknown"
        assert value not in json.dumps(dict(s.attributes))


def test_health_and_static_not_traced(traced):
    c, exp, _ = traced
    c.get("/")
    c.get("/healthz")
    assert len(spans(exp)) == 0  # get_finished_spans returns a tuple


def test_parent_trace_is_continued(traced):
    c, exp, _ = traced
    tp = "00-0af7651916cd43dd8448eb211c80319c-b7ad6b7169203331-01"
    c.post("/calls", headers={"traceparent": tp})
    s = by_route(exp, "/calls")[0]
    assert format(s.context.trace_id, "032x") == "0af7651916cd43dd8448eb211c80319c"
    assert format(s.parent.span_id, "016x") == "b7ad6b7169203331"


def test_no_secret_in_service_spans(traced):
    c, exp, app = traced
    call = c.post("/calls").json()
    cid = call["call_id"]
    tok = app.state.calls[cid]["worker_token"]
    assert verify(c, call).status_code == 200
    c.post(f"/calls/{cid}/action/request_freeze", json={"card_id": "CARD-1001-A"}, headers={"Authorization": f"Bearer {tok}"})
    blob = json.dumps([{"n": s.name, "a": dict(s.attributes), "e": [dict(e.attributes) for e in s.events]} for s in spans(exp)])
    secrets = {"pin": "4821", "keypad_token": call["keypad_token"], "worker_token": tok, "room_token": call["token"],
               "livekit_secret": os.environ["LIVEKIT_API_SECRET"]}
    leaked = [name for name, v in secrets.items() if v in blob]
    assert leaked == []


def test_memory_refusal_records_reason(tmp_path, mem):
    provider, exp = mem
    c = TestClient(create_memory_app(FakeCallState(), str(tmp_path / "m.db"), tracer_provider=provider))
    r = c.get("/calls/u/memory", headers={"Authorization": "Bearer tok-u", "X-Synapse-Agent": "lost_card"})
    assert r.status_code == 403
    s = by_route(exp, "/calls/{call_id}/memory")[0]
    assert s.attributes["synapse.outcome"] == "refused" and s.attributes["synapse.refusal_reason"] == "caller not verified"
    assert s.attributes["langfuse.session.id"] == "u" and s.attributes["langfuse.observation.metadata.agent"] == "lost_card"


def test_memory_bad_token_records_reason(tmp_path, mem):
    provider, exp = mem
    c = TestClient(create_memory_app(FakeCallState(), str(tmp_path / "m.db"), tracer_provider=provider))
    c.get("/calls/a/memory", headers={"Authorization": "Bearer nope"})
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
    assert TestClient(app).post("/calls").status_code == 200
    assert app.user_middleware == []
    assert create_memory_app(FakeCallState(), str(tmp_path / "m.db")).user_middleware == []
