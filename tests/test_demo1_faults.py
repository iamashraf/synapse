"""Demo-1 failure paths: what the supervisor wall sees when things go wrong.

Written to the slice API contract (notes/sdd/tracks/slice-api-contract.md, v1.4). The gateway and call-state
surfaces are merged, so every case runs for real. The world comes from tests/contract_world.py.
"""
import json
import logging
import time
from collections import deque

import pytest
from fastapi.testclient import TestClient

from contract_world import DEFAULT_STAFF_SECRET, SID, Tap, build_world
from flow_registry_fixtures import v002_flows
from synapse.console.sessions import IDLE
from synapse.callstate.app import create_app

ORIGIN = "http://127.0.0.1:8800"
FAKE_SECRET = "fake-staff-secret-for-test"
FAKE_PIN, FAKE_CARD = "0000", "4000000000000002"


def _world(tmp_path, **kw):
    return build_world(tmp_path, **kw)


def _assert_error(resp, status, code):
    assert resp.status_code == status
    err = resp.json()["error"]
    assert err["code"] == code and {"code", "message", "ref"} <= err.keys()


# ---- surface not built: strict xfails -------------------------------------------------------------------------

def _events(tap, n):
    """The SSE events a Tap has read; the stream must exist (200) or the test fails here, on the missing route."""
    frames = tap.wait(n, timeout=1.0)
    for _ in range(40):  # the status arrives once the thread has connected
        if hasattr(tap, "status"):
            break
        time.sleep(0.05)
    assert tap.status == 200
    return [f for f in frames if "event" in f]


def test_calls_list_answers_503_dependency_down_when_callstate_is_down(tmp_path, monkeypatch):
    def boom(*a, **k):
        raise ConnectionError("call-state down")
    w = _world(tmp_path, monkeypatch=monkeypatch, transport=boom)  # missing: the gateway never calls w.transport yet
    t0 = time.monotonic()
    r = w.session().get("/api/calls")
    assert time.monotonic() - t0 < 5
    _assert_error(r, 503, "dependency_down")


def test_calls_list_answers_503_dependency_down_when_callstate_hangs(tmp_path, monkeypatch):
    w = _world(tmp_path, monkeypatch=monkeypatch, transport=lambda *a, **k: time.sleep(60))  # missing: the gateway never calls w.transport yet
    r = w.session().get("/api/calls")
    _assert_error(r, 503, "dependency_down")


@pytest.mark.parametrize("sent", [None, "wrong-" + FAKE_SECRET])
def test_staff_token_missing_or_wrong_is_refused_and_never_leaked(sent, caplog, tmp_path, monkeypatch):
    caplog.set_level(logging.DEBUG)
    w = _world(tmp_path, monkeypatch=monkeypatch)
    headers = {"X-Staff-Token": sent or ""}  # explicit: w.console carries the real token by default
    r = w.console.get("/staff/calls", headers=headers)
    assert r.status_code == 403  # call-state's own refusal; the gateway's mapping of it is not tested here
    for secret in (DEFAULT_STAFF_SECRET, sent):
        if secret:
            assert secret not in r.text and secret not in caplog.text


REPLAY = {"Last-Event-ID": "0"}  # a stream with no resume id only carries what happens after it opens


def _events_of(tap, n):
    """Wait for n events (the hub is polled by hand, so they are already in the ring) and check the stream answered 200."""
    frames = tap.wait(n, timeout=5.0)
    assert tap.status == 200
    return [f for f in frames if "event" in f]


def _run_call(w):
    """A whole call, polled after each step so each step is its own hub event."""
    call = w.start_call()
    w.poll()
    w.move_to_lost_card(call)
    w.poll()
    w.transcript(call, "caller", "I lost my card")
    w.poll()
    w.end(call)
    w.poll()


@pytest.mark.parametrize("how", ["header", "query"])
def test_sse_resume_loses_and_duplicates_nothing(how, tmp_path, monkeypatch):
    w = _world(tmp_path, monkeypatch=monkeypatch)
    _run_call(w)
    whole = Tap(w.session(), headers=REPLAY)
    every = [int(e["id"]) for e in _events_of(whole, 4)]
    whole.stop()
    assert len(every) >= 4
    cut = every[1]  # the first stream drops after the second event
    gw = w.session()
    again = Tap(gw, headers={"Last-Event-ID": str(cut)}) if how == "header" else Tap(gw, path=f"/api/events?last_event_id={cut}")
    resumed = [int(e["id"]) for e in _events_of(again, len(every) - 2)]
    again.stop()
    assert resumed == every[2:]  # nothing lost, nothing repeated, same order
    assert cut not in resumed


def test_sse_resume_from_an_id_older_than_the_buffer_gets_reset(tmp_path, monkeypatch):
    w = _world(tmp_path, monkeypatch=monkeypatch)
    w.gw.state.hub.ring = deque(maxlen=3)  # the console's ring_size (CallsConfig) is not a build_world arg: shrink the live ring
    for _ in range(5):
        w.start_call()
        w.poll()
    tap = Tap(w.session(), headers={"Last-Event-ID": "1"})
    events = _events_of(tap, 1)
    tap.stop()
    assert events[0]["event"] == "reset"


def test_stream_ends_with_no_data_after_the_session_expires(tmp_path, monkeypatch):
    w = _world(tmp_path, monkeypatch=monkeypatch)
    tap = Tap(w.session())
    call = w.start_call()
    w.poll()
    # control: while the session is valid the stream carries events (so the silence below is not vacuous)
    assert [e["event"] for e in _events(tap, 1)] == ["call.started"]
    w.clock.advance(IDLE + 1)  # the shared clock moves the gateway session past its idle limit
    w.move_to_lost_card(call)
    w.poll()
    w.transcript(call, "caller", "I lost my card")
    w.poll()
    tap.t.join(timeout=5)  # the stream ends because the session lapsed
    assert not tap.t.is_alive(), "stream still open after the session expired"
    tap.stop()
    assert [e["event"] for e in tap.frames() if "event" in e] == ["call.started"], "data followed the expiry"


def test_two_supervisors_watching_one_call_get_the_same_events_in_order(tmp_path, monkeypatch):
    w = _world(tmp_path, monkeypatch=monkeypatch)
    a, b = Tap(w.session()), Tap(w.session())
    for t in (a, b):  # both are subscribed before anything happens
        for _ in range(100):
            if hasattr(t, "status"):
                break
            time.sleep(0.05)
    time.sleep(0.3)
    _run_call(w)
    ea, eb = _events_of(a, 4), _events_of(b, 4)
    a.stop()
    b.stop()
    assert len(ea) >= 4 and ea == eb
    assert [e["event"] for e in ea if e["event"].startswith("call.")][-1] == "call.ended"
    assert [int(e["id"]) for e in ea] == sorted({int(e["id"]) for e in ea})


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
        r = c.post(f"/calls/{call['call_id']}/caller_joined", json={"sid": SID}, headers=_w(call))
        assert r.status_code == 200
    return call


def _w(call):
    return {"Authorization": f"Bearer {call['worker_token']}", "X-Caller-Sid": SID}


def _state(c, call):  # the store, not the route: the route refuses a call nobody joined
    return c.app.state.calls[call["call_id"]]["state"]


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
    call = _new(c, joined=True)  # verify needs a recorded participant
    r = c.post(f"/calls/{call['call_id']}/verify", json={"customer_id": "C1001", "pin": FAKE_PIN, "card_last4": FAKE_CARD},
               headers={"X-Keypad-Token": call["keypad_token"]})
    assert r.status_code in (200, 401, 403, 422)
    c.post(f"/calls/{call['call_id']}/action/freeze_card", json={"card": FAKE_CARD}, headers=_w(call))
    raw = audit.read_text()
    assert raw  # rows were written, so the check below is not vacuous
    for secret in (FAKE_PIN, FAKE_CARD, call["keypad_token"], call["worker_token"], call["token"]):
        assert secret not in raw
        assert secret not in caplog.text
