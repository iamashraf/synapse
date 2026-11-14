"""Demo-1 failure paths: what the supervisor wall sees when things go wrong.

The staff/gateway surface is not built on this branch, so those cases are strict xfails written to the contract
(notes/sdd/tracks/slice-api-contract.md v1.3). They flip to a hard failure when the surface lands.
The world comes from tests/contract_world.py.
"""
import json
import logging
import time

import pytest
from fastapi.testclient import TestClient

from contract_world import Tap, build_world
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


@pytest.mark.xfail(strict=True, reason="gateway has no call-state client or GET /api/calls on this branch")
def test_calls_list_answers_503_dependency_down_when_callstate_is_down(tmp_path):
    def boom(*a, **k):
        raise ConnectionError("call-state down")
    w = _world(tmp_path, transport=boom)  # missing: the gateway never calls w.transport yet
    t0 = time.monotonic()
    r = w.session().get("/api/calls")
    assert time.monotonic() - t0 < 5
    _assert_error(r, 503, "dependency_down")


@pytest.mark.xfail(strict=True, reason="gateway has no call-state client or GET /api/calls on this branch")
def test_calls_list_answers_503_dependency_down_when_callstate_hangs(tmp_path):
    w = _world(tmp_path, transport=lambda *a, **k: time.sleep(60))  # missing: the gateway never calls w.transport yet
    r = w.session().get("/api/calls")
    _assert_error(r, 503, "dependency_down")


@pytest.mark.xfail(strict=True, reason="call-state has no staff routes and the gateway has no staff secret handling on this branch")
@pytest.mark.parametrize("secret", [None, "wrong-" + FAKE_SECRET])
def test_staff_secret_missing_or_wrong_is_refused_and_never_leaked(secret, caplog, tmp_path):
    caplog.set_level(logging.DEBUG)
    w = _world(tmp_path, staff_secret=FAKE_SECRET)  # missing: call-state does not check w.staff_secret on /staff/*
    headers = {"Authorization": f"Bearer {secret}"} if secret else {}
    r = w.console.get("/staff/calls", headers=headers)
    assert r.status_code in (401, 403)
    assert "error" in r.json()
    assert FAKE_SECRET not in r.text and FAKE_SECRET not in caplog.text


@pytest.mark.xfail(strict=True, reason="no GET /api/events SSE route or event ids on this branch")
@pytest.mark.parametrize("how", ["header", "query"])
def test_sse_resume_loses_and_duplicates_nothing(how, tmp_path):
    w = _world(tmp_path)
    tap = Tap(w.session())
    call = w.start_call()
    w.move_to_lost_card(call)
    first = _events(tap, 2)
    tap.stop()
    cut = first[1]["id"]  # drop the stream after the second event
    w.transcript(call, "caller", "I lost my card")  # missing: call-state has no POST /transcript
    gw = w.session()
    again = Tap(gw, headers={"Last-Event-ID": cut}) if how == "header" else Tap(gw, path=f"/api/events?last_event_id={cut}")
    resumed = _events(again, 1)
    again.stop()
    ids = [int(e["id"]) for e in first + resumed]
    assert resumed[0]["id"] != cut
    assert len(ids) == len(set(ids))  # none duplicated
    assert ids == sorted(ids)  # none lost or reordered


@pytest.mark.xfail(strict=True, reason="no GET /api/events SSE route or event ids on this branch")
def test_sse_resume_from_an_id_older_than_the_buffer_gets_reset(tmp_path):
    w = _world(tmp_path)
    _events(Tap(w.session()), 0)  # the stream exists before the buffer is overrun
    for _ in range(2000):
        w.start_call()
    tap = Tap(w.session(), headers={"Last-Event-ID": "1"})
    events = _events(tap, 1)
    tap.stop()
    assert events[0]["event"] == "reset"


@pytest.mark.xfail(strict=True, reason="no GET /api/events SSE route or staff session on this branch")
def test_stream_ends_with_no_data_after_the_session_expires(tmp_path):
    w = _world(tmp_path)
    tap = Tap(w.session())
    _events(tap, 0)
    w.clock.advance(IDLE + 1)  # the shared clock moves the gateway session past its idle limit
    w.start_call()
    events = _events(tap, 1)
    tap.stop()
    assert not events or events[-1]["event"] != "call.started"


@pytest.mark.xfail(strict=True, reason="no GET /api/events SSE route on this branch")
def test_two_supervisors_watching_one_call_get_the_same_events_in_order(tmp_path):
    w = _world(tmp_path)
    a, b = Tap(w.session()), Tap(w.session())
    call = w.start_call()
    w.move_to_lost_card(call)
    w.end(call)
    ea, eb = _events(a, 3), _events(b, 3)
    a.stop()
    b.stop()
    assert ea and ea == eb
    assert [e["event"] for e in ea if e["event"].startswith("call.")][-1] == "call.ended"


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
