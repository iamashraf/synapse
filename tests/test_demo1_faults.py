"""Demo-1 failure paths: what the supervisor wall sees when things go wrong.

The staff/gateway surface is not built on this branch, so those cases are strict xfails written to the contract
(notes/sdd/tracks/slice-api-contract.md v1.3). They flip to a hard failure when the surface lands.
The world fixture comes from tests/contract_world.py (branch demo-1-contract), imported lazily in _world().
"""
import json
import logging
import time

import pytest
from fastapi.testclient import TestClient

from flow_registry_fixtures import v002_flows
from synapse.callstate.app import create_app

ORIGIN = "http://127.0.0.1:8800"
FAKE_SECRET = "fake-staff-secret-for-test"
FAKE_PIN, FAKE_CARD = "0000", "4000000000000002"


def _world(**kw):
    from contract_world import build_world  # absent here: the ImportError is the expected xfail
    return build_world(**kw)


def _assert_error(resp, status, code):
    assert resp.status_code == status
    err = resp.json()["error"]
    assert err["code"] == code and {"code", "message", "ref"} <= err.keys()


def _sse_events(resp):
    """Parse an SSE body into (id, event, data) triples."""
    out = []
    for block in resp.text.split("\n\n"):
        f = dict(line.split(": ", 1) for line in block.splitlines() if ": " in line)
        if f:
            out.append((f.get("id"), f.get("event"), f.get("data")))
    return out


# ---- surface not built: strict xfails -------------------------------------------------------------------------

@pytest.mark.xfail(strict=True, reason="gateway has no call-state client or GET /api/calls on this branch")
def test_calls_list_answers_503_dependency_down_when_callstate_is_down():
    def boom(*a, **k):
        raise ConnectionError("call-state down")
    w = _world(transport=boom)
    t0 = time.monotonic()
    r = w.client.get("/api/calls", headers=w.staff_headers)
    assert time.monotonic() - t0 < 5
    _assert_error(r, 503, "dependency_down")


@pytest.mark.xfail(strict=True, reason="gateway has no call-state client or GET /api/calls on this branch")
def test_calls_list_answers_503_dependency_down_when_callstate_hangs():
    w = _world(transport=lambda *a, **k: time.sleep(60))
    r = w.client.get("/api/calls", headers=w.staff_headers)
    _assert_error(r, 503, "dependency_down")


@pytest.mark.xfail(strict=True, reason="call-state has no staff routes and the gateway has no staff secret handling on this branch")
@pytest.mark.parametrize("secret", [None, "wrong-" + FAKE_SECRET])
def test_staff_secret_missing_or_wrong_is_refused_and_never_leaked(secret, caplog):
    caplog.set_level(logging.DEBUG)
    w = _world(staff_secret=FAKE_SECRET)
    headers = {"Authorization": f"Bearer {secret}"} if secret else {}
    r = w.client.get("/api/calls", headers=headers)
    assert r.status_code in (401, 403)
    assert "error" in r.json()
    assert FAKE_SECRET not in r.text and FAKE_SECRET not in caplog.text


@pytest.mark.xfail(strict=True, reason="no GET /api/events SSE route or event ids on this branch")
@pytest.mark.parametrize("how", ["header", "query"])
def test_sse_resume_loses_and_duplicates_nothing(how):
    w = _world()
    call = w.start_call()
    first = _sse_events(w.client.get("/api/events", headers=w.staff_headers))
    cut = first[1][0]  # drop the stream after the second event
    w.add_step(call)
    kw = {"headers": {**w.staff_headers, "Last-Event-ID": cut}} if how == "header" else \
         {"headers": w.staff_headers, "params": {"last_event_id": cut}}
    resumed = _sse_events(w.client.get("/api/events", **kw))
    ids = [e[0] for e in first] + [e[0] for e in resumed]
    assert [e[0] for e in resumed][0] != cut
    assert len(ids) == len(set(ids))  # none duplicated
    assert ids == sorted(ids, key=int)  # none lost or reordered


@pytest.mark.xfail(strict=True, reason="no GET /api/events SSE route or event ids on this branch")
def test_sse_resume_from_an_id_older_than_the_buffer_gets_reset():
    w = _world()
    for _ in range(2000):
        w.start_call()
    events = _sse_events(w.client.get("/api/events", headers={**w.staff_headers, "Last-Event-ID": "1"}))
    assert events[0][1] == "reset"


@pytest.mark.xfail(strict=True, reason="no GET /api/events SSE route or staff session on this branch")
def test_stream_ends_with_no_data_after_the_session_expires():
    w = _world()
    stream = w.client.stream("GET", "/api/events", headers=w.staff_headers)
    w.clock.advance(w.session_seconds + 1)
    w.start_call()
    assert _sse_events(stream)[-1][1] != "call.started"


@pytest.mark.xfail(strict=True, reason="no GET /api/events SSE route on this branch")
def test_two_supervisors_watching_one_call_get_the_same_events_in_order():
    w = _world()
    call = w.start_call()
    w.add_step(call)
    w.end_call(call)
    a = _sse_events(w.client.get("/api/events", headers=w.staff_headers))
    b = _sse_events(w.client.get("/api/events", headers=w.staff_headers))
    assert a and a == b
    assert [e[1] for e in a if e[1].startswith("call.")][-1] == "call.ended"


# ---- real call-state tests ------------------------------------------------------------------------------------

class Dispatcher:
    def dispatch(self, agent_name, room, metadata):
        pass


class Clock:
    t = 1000.0

    def __call__(self):
        return self.t


@pytest.fixture
def env(tmp_path):
    clk = Clock()
    app = create_app(dispatcher=Dispatcher(), audit_path=str(tmp_path / "audit.jsonl"), clock=clk,
                     flows_root=v002_flows(tmp_path))
    c = TestClient(app, base_url=ORIGIN, headers={"Origin": ORIGIN})
    return c, clk, tmp_path / "audit.jsonl"


def _new(c, joined=False):
    call = c.post("/calls").json()
    call["worker_token"] = c.app.state.calls[call["call_id"]]["worker_token"]
    if joined:
        r = c.post(f"/calls/{call['call_id']}/caller_joined", headers=_w(call))
        assert r.status_code == 200
    return call


def _w(call):
    return {"Authorization": f"Bearer {call['worker_token']}"}


def _state(c, call):
    return c.get(f"/calls/{call['call_id']}/state", headers=_w(call)).json()["state"]


def _expired_rows(audit, call):
    rows = [json.loads(x) for x in audit.read_text().splitlines()]
    return [r for r in rows if r["call_id"] == call["call_id"] and r["action"] == "expired"]


def test_unjoined_call_past_the_token_life_is_ended_expired(env):
    c, clk, audit = env
    call = _new(c)
    clk.t += 601  # CALL_TOKEN_TTL default 600
    c.post("/calls")  # any create reaps
    assert _state(c, call) == "ended"
    assert len(_expired_rows(audit, call)) == 1


@pytest.mark.xfail(strict=True, reason="joined call at the 30-minute limit is never marked ended with reason expired (call-state gap, sent to call-live)")
def test_joined_call_past_the_30_minute_limit_is_ended_expired(env):
    c, clk, audit = env
    call = _new(c, joined=True)
    clk.t += 1801  # CALL_MAX_SECONDS default 1800
    c.post("/calls")  # any create reaps
    assert _state(c, call) == "ended"
    assert len(_expired_rows(audit, call)) == 1


def test_fake_pin_card_and_tokens_never_reach_audit_rows_or_logs(env, caplog):
    c, _, audit = env
    caplog.set_level(logging.DEBUG)
    call = _new(c)
    r = c.post(f"/calls/{call['call_id']}/verify", json={"customer_id": "C1001", "pin": FAKE_PIN, "card_last4": FAKE_CARD},
               headers={"X-Keypad-Token": call["keypad_token"]})
    assert r.status_code in (200, 401, 403, 422)
    c.post(f"/calls/{call['call_id']}/action/freeze_card", json={"card": FAKE_CARD}, headers=_w(call))
    raw = audit.read_text()
    assert raw  # rows were written, so the check below is not vacuous
    for secret in (FAKE_PIN, FAKE_CARD, call["keypad_token"], call["worker_token"], call["token"]):
        assert secret not in raw
        assert secret not in caplog.text
