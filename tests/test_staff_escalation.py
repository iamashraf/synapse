"""Call-state /staff escalation routes (piece 22, T7): agent presence, offers, accept, decline, wrap-up."""
import json
import os
import threading
import time

import pytest
from fastapi.testclient import TestClient
from livekit import api

from synapse.callstate.app import create_app
from synapse.escalation.model import DISPOSITIONS
from synapse.escalation.presence import HEARTBEAT_TTL

ORIGIN = "http://127.0.0.1:8800"
STAFF = "stAffT0kenZ9xQ2mLpV7sWd4Yc8Zr1AbCdE"
CALL = "c" * 32


class Dispatcher:
    def __init__(self):
        self.removed, self.fail, self.rooms = [], False, {}

    def dispatch(self, agent_name, room, metadata):
        pass

    def remove_participant(self, room, identity):
        if self.fail:
            raise RuntimeError("livekit down")
        self.removed.append((room, identity))
        self.rooms.get(room, set()).discard(identity)

    def list_participants(self, room):
        if self.fail:
            raise RuntimeError("livekit down")
        return sorted(self.rooms.get(room, set()))




class World:
    def __init__(self, tmp_path, monkeypatch, humans=True, **app_kw):
        f = tmp_path / "staff"
        f.write_text(STAFF + "\n")
        os.chmod(f, 0o600)
        monkeypatch.setenv("STAFF_TOKEN_FILE", str(f))
        if humans:
            monkeypatch.setenv("ESCALATION_HUMANS", "1")
        self.t = 2_000_000_000.0
        monkeypatch.setattr(time, "time", lambda: self.t)
        self.audit_path = tmp_path / "audit.jsonl"
        self.lk = Dispatcher()
        self.app = create_app(dispatcher=self.lk, audit_path=str(self.audit_path), **app_kw)
        self.c = TestClient(self.app, base_url=ORIGIN, headers={"Origin": ORIGIN})

    def h(self, user="agent-0001", token=STAFF):
        return {"X-Staff-Token": token, "X-Staff-Id": user}

    def ready(self, user="agent-0001"):
        r = self.c.put("/staff/presence", json={"state": "ready"}, headers=self.h(user))
        assert r.status_code == 200, r.text

    def offer(self, user="agent-0001", call=CALL):
        self.ready(user)
        eng = self.app.state.escalation
        eng.trigger(call, "front_door", "caller_request", "asked_for_person",
                    attachment={"summary": "card 4111 1111 1111 1111 lost"})
        eng.tick()
        return eng.store.open_escalation_of(call).eid

    def rows(self):
        return [json.loads(x) for x in self.audit_path.read_text().splitlines()] if self.audit_path.exists() else []


@pytest.fixture
def w(tmp_path, monkeypatch):
    return World(tmp_path, monkeypatch)


@pytest.mark.parametrize("klass,label", [("id not verified", "ID not verified"), ("account locked", "account locked"), ("id verified", "ID verified")])
def test_a_keypad_escalation_shows_its_class_to_staff_in_the_offer(w, klass, label):
    w.ready()
    w.app.state.escalation.trigger(CALL, "front_door", "account_locked", "account_locked", attachment={"keypad_misses": klass})
    w.app.state.escalation.tick()
    o = w.c.get("/staff/escalations/offers", headers=w.h("agent-0001")).json()["offers"][0]
    assert o["verification"] == "Keypad misses: " + label
    assert "C1001" not in json.dumps(o)


def err(r, status, code):
    assert r.status_code == status, r.text
    e = r.json()["error"]
    assert e["code"] == code and e["message"] and e["ref"]


def test_off_unless_the_flag_is_set(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch, humans=False)
    assert w.c.put("/staff/presence", json={"state": "ready"}, headers=w.h()).status_code in (404, 405)


@pytest.mark.parametrize("method,path", [("PUT", "/staff/presence"), ("POST", "/staff/heartbeat"),
                                         ("GET", "/staff/escalations/offers"), ("POST", "/staff/escalations/x/accept"),
                                         ("POST", "/staff/escalations/x/decline"), ("POST", "/staff/wrapup"),
                                         ("POST", "/staff/leaving"), ("GET", "/staff/escalations/x/transfer_targets"),
                                         ("POST", "/staff/escalations/x/transfer")])
def test_wrong_or_missing_staff_token_is_403(w, method, path):
    for headers in ({}, {"X-Staff-Token": "wrong" * 8, "X-Staff-Id": "agent-0001"}):
        assert w.c.request(method, path, json={}, headers=headers).status_code == 403


def test_missing_or_bad_user_header_is_refused(w):
    err(w.c.post("/staff/heartbeat", headers={"X-Staff-Token": STAFF}), 400, "bad_request")
    err(w.c.post("/staff/heartbeat", headers={"X-Staff-Token": STAFF, "X-Staff-Id": "caller-x"}), 400, "bad_request")


def test_presence_move_validated_and_heartbeat(w):
    w.ready()
    err(w.c.put("/staff/presence", json={"state": "ready", "skills": ["cards", "no_such_skill"]}, headers=w.h()), 400, "bad_request")
    err(w.c.put("/staff/presence", json={"state": "on_call"}, headers=w.h()), 422, "move_not_allowed")
    err(w.c.put("/staff/presence", json={"state": "not_ready"}, headers=w.h()), 422, "move_not_allowed")
    assert w.c.put("/staff/presence", json={"state": "not_ready", "reason": "break"}, headers=w.h()).status_code == 200
    assert w.c.post("/staff/heartbeat", headers=w.h()).status_code == 200


def test_heartbeat_returns_state_and_reason(w):
    eid = w.offer()
    assert w.c.post("/staff/heartbeat", headers=w.h()).json() == {"ok": True, "presence": "reserved", "reason": None}
    w.t += 21
    w.app.state.escalation.tick()  # RingExpired: the missed offer
    assert w.app.state.escalation.store.get(eid).state == "queued"
    w.t += 1
    assert w.c.post("/staff/heartbeat", headers=w.h()).json() == {"ok": True, "presence": "not_ready", "reason": "missed_offer"}


def test_heartbeat_without_presence_is_null(w):
    assert w.c.post("/staff/heartbeat", headers=w.h("agent-0098")).json() == {"ok": True, "presence": None, "reason": None}


def test_presence_takes_no_name(w):
    # call-state keys people by staff id only; the console names them for each viewer
    assert w.c.put("/staff/presence", json={"state": "ready", "display_name": "Ann"}, headers=w.h()).status_code == 422
    assert w.app.state.escalation.store.presence("agent-0001") is None


PAGE, PAGE2 = "a" * 32, "b" * 32


def test_leaving_sends_the_offer_back_and_the_closing_page_beat_does_not_count(w):
    eid = w.offer()
    eng = w.app.state.escalation
    assert w.c.post("/staff/leaving", json={"page": PAGE}, headers=w.h()).json() == {"ok": True}
    assert (eng.store.get(eid).state, eng.store.get(eid).declined_by) == ("queued", ())
    w.t += 2
    assert w.c.post("/staff/heartbeat", json={"page": PAGE}, headers=w.h()).json()["presence"] == "ready"
    w.t += HEARTBEAT_TTL - 2  # the closing page's beat did not count: the heartbeat ttl runs from before it
    eng.tick()
    p = eng.store.presence("agent-0001")
    assert (p.state, p.reason) == ("not_ready", "connection_lost")
    assert w.c.post("/staff/leaving", headers=w.h("agent-0098")).json() == {"ok": True}  # no body, no presence row


def test_a_beat_from_the_reloaded_page_keeps_the_agent_ready(w):
    w.ready()
    w.c.post("/staff/leaving", json={"page": PAGE}, headers=w.h())
    w.t += 2
    w.c.post("/staff/heartbeat", json={"page": PAGE2}, headers=w.h())
    w.t += 18
    w.app.state.escalation.tick()
    assert w.app.state.escalation.store.presence("agent-0001").state == "ready"


@pytest.mark.parametrize("path", ["/staff/leaving", "/staff/heartbeat"])
@pytest.mark.parametrize("body", [{"page": "x"}, {"page": "A" * 32}, {"page": PAGE, "x": 1}, {"page": 5}])
def test_a_bad_page_id_is_refused(w, path, body):
    w.ready()
    assert w.c.post(path, json=body, headers=w.h()).status_code == 422


def test_ann_leaving_leaves_bobs_chat_and_carols_offer_alone(w):
    eng = w.app.state.escalation
    w.ready("agent-0002")
    eng.trigger(CALL, "front_door", "caller_request", "asked_for_person", kind="chat")
    eng.tick()
    chat = eng.store.open_escalation_of(CALL).eid
    eng.accept("agent-0002", chat)
    eng.track_seen(CALL)
    offer = w.offer("agent-0007", "d" * 32)
    w.ready("agent-0001")
    assert w.c.post("/staff/leaving", json={"page": PAGE}, headers=w.h("agent-0001")).status_code == 200
    assert (eng.store.get(chat).state, eng.store.get(chat).media_lost_since) == ("live", None)
    assert (eng.store.get(offer).state, eng.store.get(offer).offered_to) == ("offered", "agent-0007")


def test_offers_list_is_for_that_agent_and_summary_is_masked(w):
    eid = w.offer("agent-0001")
    w.ready("agent-0002")
    mine = w.c.get("/staff/escalations/offers", headers=w.h("agent-0001")).json()["offers"]
    assert [o["eid"] for o in mine] == [eid]
    assert "4111" not in json.dumps(mine) and mine[0]["call_id"] == CALL
    assert w.c.get("/staff/escalations/offers", headers=w.h("agent-0002")).json()["offers"] == []


def test_accept_returns_a_60s_agent_token_for_the_call_room(w):
    eid = w.offer()
    r = w.c.post(f"/staff/escalations/{eid}/accept", headers=w.h())
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["state"] == "connecting" and body["room"] == f"call-{CALL}"
    claims = api.TokenVerifier("test-key", "t" * 32).verify(body["token"])
    assert claims.identity == "agent-human-agent-0001" and claims.video.room == f"call-{CALL}"
    import jwt
    d = jwt.decode(body["token"], options={"verify_signature": False})
    assert d["exp"] - d["nbf"] <= 60


def test_voice_accept_names_the_livekit_server_from_the_environment(w, monkeypatch):
    monkeypatch.setenv("LIVEKIT_WS_URL", "ws://call.example.test:9980")
    eid = w.offer()
    assert w.c.post(f"/staff/escalations/{eid}/accept", headers=w.h()).json()["ws_url"] == "ws://call.example.test:9980"


def test_accept_by_another_agent_is_refused(w):
    eid = w.offer("agent-0001")
    w.ready("agent-0002")
    err(w.c.post(f"/staff/escalations/{eid}/accept", headers=w.h("agent-0002")), 403, "not_offered_to_you")


def test_two_agents_accept_at_once_exactly_one_wins(w):
    eid = w.offer("agent-0001")
    codes = []
    go = threading.Barrier(2)

    def acc(user):
        go.wait()
        codes.append(w.c.post(f"/staff/escalations/{eid}/accept", headers=w.h(user)).status_code)
    w.ready("agent-0002")
    ts = [threading.Thread(target=acc, args=(u,)) for u in ("agent-0001", "agent-0002")]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert sorted(codes)[0] == 200 and 200 not in sorted(codes)[1:]


def test_same_agent_accepting_twice_at_once_only_one_token(w):
    eid = w.offer()
    codes = []
    go = threading.Barrier(2)

    def acc():
        go.wait()
        codes.append(w.c.post(f"/staff/escalations/{eid}/accept", headers=w.h()).status_code)
    ts = [threading.Thread(target=acc) for _ in range(2)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert codes.count(200) == 1


def test_accept_after_offer_timeout_is_refused(w):
    eid = w.offer()
    w.t += 21  # ring_s is 20
    w.app.state.escalation.tick()
    assert w.app.state.escalation.store.get(eid).state == "queued"
    err(w.c.post(f"/staff/escalations/{eid}/accept", headers=w.h()), 403, "not_offered_to_you")


def test_accept_after_decline_is_refused(w):
    eid = w.offer()
    assert w.c.post(f"/staff/escalations/{eid}/decline", headers=w.h()).json()["state"] == "queued"
    err(w.c.post(f"/staff/escalations/{eid}/accept", headers=w.h()), 403, "not_offered_to_you")


def test_stale_presence_cannot_accept(w):
    eid = w.offer()
    w.t += HEARTBEAT_TTL + 1  # past the heartbeat ttl, ring 20 not yet ticked
    err(w.c.post(f"/staff/escalations/{eid}/accept", headers=w.h()), 409, "session_expired")
    assert w.app.state.escalation.store.get(eid).state == "offered"


def test_media_unavailable_is_503_and_the_offer_goes_back_to_the_queue(w, monkeypatch):
    eid = w.offer()
    from synapse.escalation.model import MediaUnavailable
    def boom(*a, **k):
        raise MediaUnavailable("x")
    monkeypatch.setattr(w.app.state.escalation.hooks, "mint_token", boom)
    err(w.c.post(f"/staff/escalations/{eid}/accept", headers=w.h()), 503, "media_unavailable")
    assert w.app.state.escalation.store.get(eid).state == "queued"


def _live_and_back(w):
    eid = w.offer()
    w.c.post(f"/staff/escalations/{eid}/accept", headers=w.h())
    eng = w.app.state.escalation
    eng.track_seen(CALL)
    return eid, eng


def test_wrapup_stores_disposition_and_agent_returns_to_ready(w):
    eid, eng = _live_and_back(w)
    eng.hand_back(CALL)
    r = w.c.post("/staff/wrapup", json={"disposition": "callback_needed"}, headers=w.h())
    assert r.status_code == 200, r.text
    assert eng.store.get(eid).outcome == "callback_needed"
    assert eng.store.presence("agent-0001").state == "ready"


def test_disposition_outside_the_enum_is_refused(w):
    _, eng = _live_and_back(w)
    eng.hand_back(CALL)
    err(w.c.post("/staff/wrapup", json={"disposition": "banana"}, headers=w.h()), 422, "invalid_disposition")
    assert eng.store.presence("agent-0001").state == "wrap_up"
    assert DISPOSITIONS == ("resolved", "callback_needed", "transferred", "no_answer")


def test_transferred_on_a_call_that_was_not_transferred_is_422(w):
    eid, eng = _live_and_back(w)
    eng.hand_back(CALL)
    err(w.c.post("/staff/wrapup", json={"disposition": "transferred"}, headers=w.h()), 422, "invalid_disposition")
    assert eng.store.presence("agent-0001").state == "wrap_up" and eng.store.get(eid).outcome == "handed_back"


def test_the_receiving_person_sees_the_same_context_after_a_transfer(w):
    from synapse.escalation.model import Queue
    eid, eng = _live_and_back(w)
    with eng.store.tx():
        eng.store.put_queues([*eng.store.queues(), Queue("spec", "Specialists", (), 0, 20, 180, 30, 120, "always", "UTC", "", 0.0)],
                             eng.store.queue_map())
    w.ready("agent-0002")
    w.app.state.escalation.tick()
    before = {k: v for k, v in eng.store.get(eid).attachment.items()}
    new = eng.transfer("agent-0001", eid, "spec").eid
    eng.tick()
    r = w.c.get("/staff/escalations/offers", headers=w.h("agent-0002"))
    assert r.status_code == 200, r.text
    (o,) = r.json()["offers"]
    assert (o["eid"], o["trigger"], o["kind"]) == (new, "transfer", eng.store.get(eid).kind)
    assert o["summary"] == before["summary"] and o["verification"] == before.get("verification", "")
    assert "4111" not in json.dumps(o)


def test_a_worker_cannot_send_the_transfer_trigger(w):
    call = w.c.post("/calls", json={"channel": "chat"}).json()
    cid = call["call_id"]
    h = {"Authorization": f"Bearer {w.app.state.calls[cid]['worker_token']}"}
    r = w.c.post(f"/calls/{cid}/escalate", headers=h, json={"trigger": "transfer", "reason": "asked_for_person"})
    assert r.status_code == 422
    assert w.app.state.escalation.store.open_escalation_of(cid) is None


def test_a_wrapup_saved_after_the_wrap_up_ran_out_is_kept_and_answers_the_real_presence(w):
    eid, eng = _live_and_back(w)
    eng.hand_back(CALL)
    w.t += 121
    w.c.post("/staff/heartbeat", headers=w.h())
    eng.tick()  # the wrap-up ran out: ready again, the form still open
    w.c.put("/staff/presence", json={"state": "not_ready", "reason": "break"}, headers=w.h())
    r = w.c.post("/staff/wrapup", json={"disposition": "callback_needed"}, headers=w.h())
    assert r.status_code == 200, r.text
    assert r.json() == {"state": "not_ready", "disposition": "callback_needed"}
    assert eng.store.get(eid).outcome == "callback_needed" and eng.store.presence("agent-0001").state == "not_ready"
    err(w.c.post("/staff/wrapup", json={"disposition": "resolved"}, headers=w.h()), 409, "not_in_wrap_up")  # once


def test_a_wrapup_saved_after_the_header_toggle_left_wrap_up_is_kept(w):
    eid, eng = _live_and_back(w)
    eng.hand_back(CALL)
    assert w.c.put("/staff/presence", json={"state": "ready"}, headers=w.h()).status_code < 300  # the form is still open
    r = w.c.post("/staff/wrapup", json={"disposition": "callback_needed"}, headers=w.h())
    assert r.status_code == 200, r.text
    assert r.json() == {"state": "ready", "disposition": "callback_needed"}
    assert eng.store.get(eid).outcome == "callback_needed"
    err(w.c.post("/staff/wrapup", json={"disposition": "resolved"}, headers=w.h()), 409, "not_in_wrap_up")  # once


@pytest.mark.parametrize("channel", ["chat", "voice"])
def test_hand_back_leaves_the_call_open_with_the_ai_and_the_person_in_wrap_up(w, channel):
    cid = w.c.post("/calls", json={"channel": channel}).json()["call_id"]
    w.ready()
    eng = w.app.state.escalation
    eng.trigger(cid, "front_door", "caller_request", "asked_for_person", kind=channel)
    eng.tick()
    eid = eng.store.open_escalation_of(cid).eid
    assert w.c.post(f"/staff/escalations/{eid}/accept", headers=w.h()).status_code == 200
    if channel == "voice":
        eng.track_seen(cid)
    r = w.c.post(f"/staff/escalations/{eid}/hand_back", headers=w.h())
    assert r.status_code == 200 and r.json() == {"eid": eid, "state": "returned"}
    e = eng.store.get(eid)
    assert (e.state, e.outcome, eng.mode(cid)) == ("returned", "handed_back", "active")  # the AI has the call again
    assert w.app.state.ctx.fresh(cid)["state"] != "ended"  # handed back, not hung up
    assert eng.store.presence("agent-0001").state == "wrap_up"


def test_wrapup_when_not_wrapping_up_is_409(w):
    w.ready()
    err(w.c.post("/staff/wrapup", json={"disposition": "resolved"}, headers=w.h()), 409, "not_in_wrap_up")


def test_media_lost_returns_the_call_to_the_ai(w):
    eid, eng = _live_and_back(w)
    eng.media_lost(CALL, w.t)
    w.t += 21
    eng.tick()
    e = eng.store.get(eid)
    assert e.state == "returned" and e.outcome == "media_lost"


def test_audit_rows_have_the_fixed_reasons_the_esc_resource_and_no_pii(w):
    eid = w.offer()
    w.c.post(f"/staff/escalations/{eid}/accept", headers=w.h())
    eng = w.app.state.escalation
    eng.track_seen(CALL)
    eng.hand_back(CALL)
    w.c.post("/staff/wrapup", json={"disposition": "resolved"}, headers=w.h())
    rows = [r for r in w.rows() if r.get("resource") == f"esc:{eid}"]
    reasons = {r["reason"] for r in rows}
    assert {"escalation offer accepted", "escalation wrap-up saved"} <= reasons
    assert "4111" not in w.audit_path.read_text()


def test_a_failed_database_write_is_503(w, monkeypatch):
    eid = w.offer()
    from synapse.escalation.store import EscalationUnavailable
    def boom(*a, **k):
        raise EscalationUnavailable("OperationalError")
    monkeypatch.setattr(w.app.state.escalation, "decline", boom)
    err(w.c.post(f"/staff/escalations/{eid}/decline", headers=w.h()), 503, "unavailable")


def _wait(cond, secs=3.0):
    end = time.monotonic() + secs
    while time.monotonic() < end and not cond():
        time.sleep(0.01)
    return cond()


def test_ticker_moves_an_unanswered_offer_without_any_route_call(w):
    from synapse.callstate.staff_escalation import start_ticker
    eid = w.offer()
    eng = w.app.state.escalation
    stop = start_ticker(eng, 0.01)
    try:
        w.t += 3600
        assert _wait(lambda: eng.store.get(eid).state != "offered")
    finally:
        stop()


def test_ticker_survives_a_tick_exception_and_stops(w, caplog):
    from synapse.callstate.staff_escalation import start_ticker
    calls = []
    class Eng:
        def tick(self):
            calls.append(1)
            if len(calls) == 1:
                raise RuntimeError("card 4111 1111 1111 1111")
    stop = start_ticker(Eng(), 0.01)
    assert _wait(lambda: len(calls) >= 3)
    stop()
    n = len(calls)
    time.sleep(0.05)
    assert len(calls) == n
    assert "RuntimeError" in caplog.text and "4111" not in caplog.text


def test_startup_and_the_first_purge_write_only_inside_a_transaction(w, caplog):
    """Postgres only can fail: the guard logs (and in strict mode raises) on a bare write; the ticker would swallow the raise."""
    from synapse.callstate.pgconn import PgConn
    caplog.set_level("INFO")
    before = PgConn.bare_writes
    with TestClient(w.app, base_url=ORIGIN):
        assert _wait(lambda: "chat text purge blanked" in caplog.text or "escalation tick failed" in caplog.text)
    assert PgConn.bare_writes == before and "outside a transaction" not in caplog.text


def test_app_starts_the_ticker_at_startup_and_stops_it_at_shutdown(w):
    assert not hasattr(w.app.state, "stop_ticker")
    with TestClient(w.app, base_url=ORIGIN):
        assert any(t.name == "escalation-tick" for t in threading.enumerate())
    assert not any(t.name == "escalation-tick" for t in threading.enumerate())


def test_the_console_identity_route_that_forced_live_is_gone(w):
    r = w.c.post("/staff/escalations/media", json={"call_id": CALL, "identity": "agent-human-agent-0001", "event": "track_published"},
                 headers={"X-Staff-Token": STAFF})
    assert r.status_code in (404, 405)


def _real_call(w):
    return w.c.post("/calls").json()


def test_ending_a_live_escalated_call_puts_the_agent_in_wrap_up(w):
    call = _real_call(w)
    cid = call["call_id"]
    w.ready()
    eng = w.app.state.escalation
    eng.trigger(cid, "front_door", "caller_request", "asked_for_person")
    eng.tick()
    eid = eng.store.open_escalation_of(cid).eid
    w.c.post(f"/staff/escalations/{eid}/accept", headers=w.h())
    eng.track_seen(cid)
    assert eng.store.get(eid).state == "live"
    r = w.c.post(f"/calls/{cid}/end", headers={"X-Keypad-Token": call["keypad_token"]})
    assert r.status_code == 200, r.text
    assert eng.store.presence("agent-0001").state == "wrap_up"
    assert w.c.post("/staff/wrapup", json={"disposition": "resolved"}, headers=w.h()).status_code == 200


def test_closing_a_call_with_a_queued_escalation_closes_it(w):
    call = _real_call(w)
    cid = call["call_id"]
    w.ready()
    eng = w.app.state.escalation
    eng.trigger(cid, "front_door", "caller_request", "asked_for_person")
    eid = eng.store.open_escalation_of(cid).eid
    token = w.app.state.calls[cid]["worker_token"]
    assert w.c.post(f"/calls/{cid}/closed", headers={"Authorization": f"Bearer {token}"}).status_code == 200
    assert eng.store.open_escalation_of(cid) is None
    assert eng.store.get(eid).state == "closed"


def _say(w, eid, text, user="agent-0001"):
    return w.c.post(f"/staff/escalations/{eid}/say", json={"text": text}, headers=w.h(user))


def _transcript_rows(w):
    return w.app.state.escalation.store.conn.execute("SELECT COUNT(*) FROM call_events WHERE kind LIKE '%transcript%'").fetchone()[0]


@pytest.mark.parametrize("live", [False, True])
def test_owner_say_in_connecting_and_live_reaches_the_worker_poll_masked(w, live):
    eid = w.offer()
    assert w.c.post(f"/staff/escalations/{eid}/accept", headers=w.h()).status_code == 200
    eng = w.app.state.escalation
    if live:
        eng.track_seen(CALL)
    assert eng.store.get(eid).state == ("live" if live else "connecting")
    before = _transcript_rows(w)
    assert _say(w, eid, "your card 4111 1111 1111 1111 pin 123456 ok").status_code == 200
    (d,) = [x for x in eng.directive_json(CALL, 0) if x["key"] == "person_say"]
    assert set(d) == {"seq", "key", "text"} and "4111 1111 1111 1111" not in d["text"] and "123456" not in d["text"]
    assert all(set(x) == {"seq", "key"} for x in eng.directive_json(CALL, 0) if x["key"] != "person_say")  # no name reaches the worker
    assert _transcript_rows(w) == before
    assert "4111" not in w.audit_path.read_text() and "123456" not in w.audit_path.read_text()
    assert {"escalation person turn"} <= {r["reason"] for r in w.rows() if r.get("resource") == f"esc:{eid}"}


def test_say_by_a_non_owner_or_unknown_escalation_is_409(w):
    eid = w.offer()
    w.c.post(f"/staff/escalations/{eid}/accept", headers=w.h())
    w.ready("agent-0002")
    err(_say(w, eid, "hi", "agent-0002"), 409, "conflict")
    err(_say(w, "nope", "hi"), 409, "conflict")


def test_say_is_refused_in_queued_offered_and_wrap_up(w):
    w.ready()
    eng = w.app.state.escalation
    eng.trigger(CALL, "front_door", "caller_request", "asked_for_person")  # no free agent in this test's queue? then queued/offered
    e = eng.store.open_escalation_of(CALL)
    err(_say(w, e.eid, "hi"), 409, "conflict")  # queued or offered, never owned
    eng.tick()
    e = eng.store.open_escalation_of(CALL)
    assert e.state == "offered"
    err(_say(w, e.eid, "hi"), 409, "conflict")
    w.c.post(f"/staff/escalations/{e.eid}/accept", headers=w.h())
    eng.track_seen(CALL)
    eng.hand_back(CALL)
    assert eng.store.get(e.eid).state != "live"
    err(_say(w, e.eid, "hi"), 409, "conflict")


def test_say_text_must_be_1_to_1000_chars_and_nothing_else(w):
    eid = w.offer()
    w.c.post(f"/staff/escalations/{eid}/accept", headers=w.h())
    assert _say(w, eid, "").status_code == 422
    assert _say(w, eid, "x" * 1001).status_code == 422
    assert _say(w, eid, "x" * 1000).status_code == 200
    r = w.c.post(f"/staff/escalations/{eid}/say", json={"text": "hi", "extra": 1}, headers=w.h())
    assert r.status_code == 422
    assert w.c.post(f"/staff/escalations/{eid}/say", json={"text": "hi"}, headers={"X-Staff-Id": "agent-0001"}).status_code == 403


def _hand_back(w, eid, user="agent-0001"):
    return w.c.post(f"/staff/escalations/{eid}/hand_back", headers=w.h(user))


def test_owner_hand_back_returns_the_call_and_moves_the_agent_to_wrap_up(w):
    eid = w.offer()
    w.c.post(f"/staff/escalations/{eid}/accept", headers=w.h())
    eng = w.app.state.escalation
    eng.track_seen(CALL)
    r = _hand_back(w, eid)
    assert r.status_code == 200 and r.json() == {"eid": eid, "state": "returned"}
    assert eng.store.presence("agent-0001").state == "wrap_up" and eng.mode(CALL) == "active"
    assert {"escalation handed back"} <= {x["reason"] for x in w.rows() if x.get("resource") == f"esc:{eid}"}
    assert w.c.post("/staff/wrapup", json={"disposition": "resolved"}, headers=w.h()).status_code == 200
    err(_hand_back(w, eid), 409, "conflict")  # already returned


def test_hand_back_by_a_non_owner_unknown_or_not_live_is_409(w):
    eid = w.offer()
    err(_hand_back(w, eid), 409, "conflict")  # offered, not yet owned
    w.c.post(f"/staff/escalations/{eid}/accept", headers=w.h())
    eng = w.app.state.escalation
    w.ready("agent-0002")
    err(_hand_back(w, eid, "agent-0002"), 409, "conflict")
    err(_hand_back(w, "nope"), 409, "conflict")
    assert eng.store.get(eid).state == "connecting"
    err(_hand_back(w, eid), 409, "conflict")  # connecting: no person is live yet
    eng.track_seen(CALL)
    err(_hand_back(w, eid, "agent-0002"), 409, "conflict")
    assert eng.store.get(eid).state == "live"


def test_hand_back_needs_the_staff_token_and_a_user(w):
    eid = w.offer()
    w.c.post(f"/staff/escalations/{eid}/accept", headers=w.h())
    assert w.c.post(f"/staff/escalations/{eid}/hand_back", headers={"X-Staff-Id": "agent-0001"}).status_code == 403
    assert w.c.post(f"/staff/escalations/{eid}/hand_back", headers=w.h(token="wrong" * 8)).status_code == 403
    assert w.app.state.escalation.store.get(eid).state == "connecting"


def test_staff_refusals_are_logged_as_refusals_not_ok(w):
    w.ready()
    err(w.c.put("/staff/presence", json={"state": "on_call"}, headers=w.h()), 422, "move_not_allowed")
    assert (w.rows()[-1]["outcome"], w.rows()[-1]["reason"]) == ("refused", "move not allowed")
    eid = w.offer()
    w.t += HEARTBEAT_TTL + 1  # past the heartbeat ttl: the session expired
    err(w.c.post(f"/staff/escalations/{eid}/accept", headers=w.h()), 409, "session_expired")
    assert (w.rows()[-1]["outcome"], w.rows()[-1]["reason"], w.rows()[-1]["resource"]) == ("refused", "expired", f"esc:{eid}")


def test_every_staff_attempt_gets_one_terminal_row_under_P4D_and_the_legacy_log_agrees(tmp_path, monkeypatch):
    from tests.test_callstate_policy import all_text, chain_rows, make_chain
    chain = make_chain(tmp_path)
    w = World(tmp_path, monkeypatch, audit_chain=chain)
    w.ready()  # ok
    w.c.put("/staff/presence", json={"state": "on_call"}, headers=w.h())  # refused in the handler
    w.c.put("/staff/presence", json={"state": "ready"}, headers={"X-Staff-Token": STAFF})  # no user: refused
    w.c.put("/staff/presence", json={"state": "ready"}, headers=w.h(token="wrong" * 8))  # bad staff token
    w.c.put("/staff/presence", json={"state": "ready", "x": 1}, headers=w.h())  # bad body
    eid = w.offer()
    w.t += HEARTBEAT_TTL + 1
    w.c.post(f"/staff/escalations/{eid}/accept", headers=w.h())  # session expired
    w.c.post("/staff/heartbeat", headers=w.h())
    w.c.post(f"/staff/escalations/{eid}/decline", headers=w.h())
    w.c.post("/staff/wrapup", json={"disposition": "banana"}, headers=w.h())
    staff = [r for r in chain_rows(chain) if r["action"].startswith("staff.")]
    by = {}
    for r in staff:
        by.setdefault(r["action"], []).append((r["kind"], r["decision"], r["reason"]))
        assert r["rule_id"] == "P4D" and r["subject"]["identity"] == "console"
    kinds = {a: [k for k, _, _ in rows] for a, rows in by.items()}
    for a in ("staff.presence_set", "staff.escalation_accept", "staff.escalation_decline", "staff.wrapup"):
        assert kinds[a] == ["attempt", "outcome"] * (len(kinds[a]) // 2) and kinds[a], (a, by[a])
    assert [o for k, *o in by["staff.presence_set"] if k == "outcome"] == [
        ["ok", "ok"], ["error", "move not allowed"], ["error", "invalid request"], ["error", "forbidden"], ["error", "invalid request"],
        ["ok", "ok"]]  # the offer's own ready
    assert [o for k, *o in by["staff.escalation_accept"] if k == "outcome"] == [["error", "expired"]]
    assert "staff.heartbeat" not in by
    legacy = {(r["action"], r["outcome"], r["reason"]) for r in w.rows() if "action" in r and r["action"].startswith(("staff.", "presence.", "escalation."))}
    assert {a for a, _, _ in legacy} <= {"staff.presence_set", "staff.escalation_accept", "staff.escalation_decline", "staff.wrapup"}
    assert ("staff.presence_set", "refused", "move not allowed") in legacy and ("staff.escalation_accept", "refused", "expired") in legacy
    assert "P-ESC-STF" not in all_text(chain) and "staff-gateway" not in all_text(chain) and not chain.degraded


SID = "PA_caller"


def _escalated_chat(w, channel):
    """A chat or chat+voice call that a person has accepted. Returns (call, worker client, eid); the client is the real
    CallStateClient, its HTTP going through the app in-process."""
    import httpx

    from synapse.workers.common import CallStateClient
    call = w.c.post("/calls", json={"channel": "chat"}).json()
    w.app.state.calls[call["call_id"]]["channel"] = channel  # chat+voice is made by the voice-leg route, which needs LiveKit
    cid, token = call["call_id"], w.app.state.calls[call["call_id"]]["worker_token"]
    if channel != "chat":  # chat+voice keeps the participant check on worker requests
        assert w.c.post(f"/calls/{cid}/caller_joined", json={"sid": SID}, headers={"Authorization": f"Bearer {token}"}).status_code == 200
    client = CallStateClient(cid, token, agent="front_door", base_url=ORIGIN,
                             transport=httpx.ASGITransport(app=w.app))
    client.caller_sid = SID if channel != "chat" else None
    w.ready()
    eng = w.app.state.escalation
    eng.trigger(cid, "front_door", "caller_request", "asked_for_person")
    eng.tick()
    eid = eng.store.open_escalation_of(cid).eid
    assert w.c.post(f"/staff/escalations/{eid}/accept", headers=w.h()).status_code == 200
    return call, client, eid


class _Flaky:
    """Wraps the app transport. fail: the first `n` person-line POSTs answer 500 without reaching call-state;
    lose: the first `n` reach call-state, then the answer is lost (the worker sees an error)."""

    def __init__(self, inner, fail=0, lose=0):
        self.inner, self.fail, self.lose = inner, fail, lose

    async def handle_async_request(self, request):
        import httpx
        if request.method == "POST" and request.url.path.endswith("/transcript"):
            if self.fail:
                self.fail -= 1
                return httpx.Response(500, request=request)
            if self.lose:
                self.lose -= 1
                await self.inner.handle_async_request(request)
                raise httpx.ReadError("answer lost", request=request)
        return await self.inner.handle_async_request(request)

    async def aclose(self):
        await self.inner.aclose()


def _worker(w, cid, **flaky):
    import httpx

    from synapse.workers.common import CallStateClient
    inner = httpx.ASGITransport(app=w.app)
    c = CallStateClient(cid, w.app.state.calls[cid]["worker_token"], agent="front_door", base_url=ORIGIN,
                        transport=_Flaky(inner, **flaky) if flaky else inner)
    c.caller_sid = w.app.state.calls[cid].get("caller_sid")
    return c


async def _pump_until(client, after, posted, want, catch_up=False):
    """A real DirectivePump on a real client, as agent.py builds it; stops once `want` person lines are delivered."""
    import asyncio

    from synapse.workers.waiting import DirectivePump

    async def person(seq, text):
        done = await client.person_line(seq, text)
        if done:
            posted.append(text)
        return done

    pump = DirectivePump(client, lambda t: asyncio.sleep(0), lambda m: None, person=person, wait=0, backoff=0.01, catch_up=catch_up)
    pump.consumed(after)
    task = asyncio.create_task(pump.run())
    while len(posted) < want:
        await asyncio.sleep(0.01)
    await asyncio.sleep(0.2)
    task.cancel()
    return pump


def _lines(w, call):
    assert w.c.post(f"/calls/{call['call_id']}/end", headers={"X-Keypad-Token": call["keypad_token"]}).status_code in (200, 204)
    text = w.c.get(f"/calls/{call['call_id']}/chat/stream", headers={"X-Keypad-Token": call["keypad_token"]}).text  # ends after `ended`
    return [json.loads(b.split("data: ", 1)[1].split("\n")[0]) for b in text.split("\n\n") if b.startswith("event: message")]


def _record(w, cid):
    return w.c.get(f"/calls/{cid}/record", headers={"Authorization": f"Bearer {w.app.state.calls[cid]['worker_token']}"}).json()


def _run(coro):
    import asyncio
    return asyncio.run(asyncio.wait_for(coro, 10))


@pytest.mark.parametrize("channel", ["chat", "chat+voice"])
def test_person_reply_end_to_end_through_real_routes(w, channel):
    """C1: every hop is real, the worker's own client included."""
    call, client, eid = _escalated_chat(w, channel)
    assert _say(w, eid, "your card 4111 1111 1111 1111 is on its way").status_code == 200
    posted = []
    _run(_pump_until(client, 0, posted, 1))
    msgs = _lines(w, call)
    assert [m["role"] for m in msgs] == ["person"] and "4111 1111 1111 1111" not in msgs[0]["text"] and "on its way" in msgs[0]["text"]
    assert msgs[0]["seq"] == 0  # the worker numbers from 0 and the stream shows it


def test_a_failed_post_is_retried_until_it_lands_once(w):
    call, _, eid = _escalated_chat(w, "chat")
    assert _say(w, eid, "please hold").status_code == 200
    client, posted = _worker(w, call["call_id"], fail=2, lose=1), []
    _run(_pump_until(client, 0, posted, 1))  # two 500s, then a post whose answer is lost, then the retry
    assert posted == ["please hold"] and [m["text"] for m in _lines(w, call)] == ["please hold"]


def test_worker_dies_between_the_poll_and_the_post_a_new_worker_delivers_it(w):
    call, _, eid = _escalated_chat(w, "chat")
    cid = call["call_id"]
    assert _say(w, eid, "typed just before the crash").status_code == 200
    got = _run(_worker(w, cid).directives(0, 0))  # worker A polled and died before it posted
    assert [d["key"] for d in got["directives"]][-1] == "person_say"
    posted = []
    _run(_pump_until(_worker(w, cid), _record(w, cid)["directive_after"], posted, 1, catch_up=True))
    assert posted == ["typed just before the crash"] and len(_lines(w, call)) == 1


def test_worker_dies_after_the_post_before_the_next_poll_nothing_is_posted_twice(w):
    call, _, eid = _escalated_chat(w, "chat")
    cid = call["call_id"]
    assert _say(w, eid, "once only").status_code == 200
    seq = [d["seq"] for d in _run(_worker(w, cid).directives(0, 0))["directives"] if d["key"] == "person_say"][0]
    assert _run(_worker(w, cid).person_line(seq, "once only")) is True  # worker A posted, then died
    posted = []
    _run(_pump_until(_worker(w, cid), _record(w, cid)["directive_after"], posted, 1, catch_up=True))
    assert [m["text"] for m in _lines(w, call)] == ["once only"]


def test_a_person_line_without_a_caller_sid_on_chat_voice_is_not_settled(w):
    call, _, eid = _escalated_chat(w, "chat+voice")
    cid = call["call_id"]
    assert _say(w, eid, "x").status_code == 200
    nosid = _worker(w, cid)
    nosid.caller_sid = None
    assert _run(nosid.person_line(3, "x")) is False and w.app.state.escalation.directive_state(cid, 3) == "open"  # 403 caller sid required


def _stub_client(status, body):
    import httpx

    from synapse.workers.common import CallStateClient
    calls = []

    def handler(request):
        calls.append(request.url.path)
        return httpx.Response(status, json=body, request=request) if body is not None else httpx.Response(status, text="no", request=request)
    return CallStateClient("c" * 32, "t", agent="front_door", base_url=ORIGIN, transport=httpx.MockTransport(handler)), calls


@pytest.mark.parametrize("status,body", [(403, {"detail": "bad token"}), (403, {"detail": "denied by policy"}), (403, None),
                                         (409, {"detail": "call ended"}), (422, {"detail": "no such person turn"}), (404, {"detail": "x"}),
                                         (403, {"detail": "caller sid required"}), (409, {"detail": "reverify"})])  # words alone are not a code
def test_a_refusal_that_will_not_change_settles_the_person_turn_without_a_retry(status, body, caplog):
    client, calls = _stub_client(status, body)
    assert _run(client.person_line(3, "secret words")) is True and len(calls) == 1
    assert "secret words" not in caplog.text and str(status) in caplog.text


@pytest.mark.parametrize("status,body", [(403, {"detail": "caller sid required", "code": "caller_sid_required"}), (409, {"detail": "reverify", "reverify": True}),
                                         (429, {"detail": "slow"}), (503, {"detail": "seq repeat"})])
def test_a_refusal_that_can_clear_is_retried(status, body):
    client, calls = _stub_client(status, body)
    assert _run(client.person_line(3, "x")) is False and len(calls) == 1


def test_the_sid_refusal_codes_the_worker_retries_on_are_what_call_state_sends(w):
    call, _, eid = _escalated_chat(w, "chat+voice")
    cid = call["call_id"]
    assert _say(w, eid, "x").status_code == 200
    wh = {"Authorization": f"Bearer {w.app.state.calls[cid]['worker_token']}"}
    body = {"who": "person", "text": "x", "seq": 0, "directive": 3}
    r = w.c.post(f"/calls/{cid}/transcript", json=body, headers=wh)
    assert (r.status_code, r.json().get("code")) == (403, "caller_sid_required")
    r = w.c.post(f"/calls/{cid}/transcript", json=body, headers={**wh, "X-Caller-Sid": "PA_other"})
    assert (r.status_code, r.json().get("reverify")) == (409, True)


def test_a_worker_that_can_never_deliver_gives_up_after_the_cap_and_the_turn_stays_open_for_the_next_worker(w):
    import asyncio

    from synapse.workers.waiting import DirectivePump
    call, _, eid = _escalated_chat(w, "chat+voice")
    cid = call["call_id"]
    assert _say(w, eid, "stuck").status_code == 200
    assert _say(w, eid, "later").status_code == 200
    nosid = _worker(w, cid)
    nosid.caller_sid = None
    tries = []

    async def person(seq, text):
        tries.append(seq)
        return await nosid.person_line(seq, text)

    async def go():
        pump = DirectivePump(nosid, lambda t: asyncio.sleep(0), lambda m: None, person=person, wait=0, backoff=0, person_tries=4)
        task = asyncio.create_task(pump.run())
        while pump.after < 4:
            await asyncio.sleep(0.01)
        task.cancel()
        return pump
    pump = _run(go())
    assert 4 <= tries.count(3) <= 5 and 4 not in tries and pump.after == 4  # four fast tries plus at most one wake; the second waits behind it unattempted
    eng = w.app.state.escalation
    assert eng.directive_state(cid, 3) == "open" and eng.directive_state(cid, 4) == "open"
    posted = []
    _run(_pump_until(_worker(w, cid), eng.directive_cursor(cid), posted, 2, catch_up=True))  # the next worker has the sid
    assert posted == ["stuck", "later"]


async def _until(cond, limit=8.0):
    """Wait for a condition, not for a fixed time: a loaded machine only makes it later."""
    import asyncio
    loop = asyncio.get_running_loop()
    end = loop.time() + limit
    while not cond():
        assert loop.time() < end, "condition not reached"
        await asyncio.sleep(0.01)


def _parked_run(client, done, **kw):
    """A real pump on `client` until `done(pump)`; returns the pump and its task."""
    import asyncio

    from synapse.workers.waiting import DirectivePump

    async def go():
        pump = DirectivePump(client, lambda t: asyncio.sleep(0), lambda m: None, person=client.person_line, wait=0, backoff=0,
                             person_tries=2, park_tick=0.01, park_interval=0.1, park_jitter=0.0, **kw)
        task = asyncio.create_task(pump.run())
        await _until(lambda: done(pump))
        return pump, task
    return go


def test_a_parked_person_turn_is_delivered_when_the_caller_sid_arrives_later(w):
    """chat+voice: the person typed before the caller joined the voice leg; the worker gets the sid a minute later."""
    import asyncio
    call, _, eid = _escalated_chat(w, "chat+voice")
    cid = call["call_id"]
    assert _say(w, eid, "typed early").status_code == 200
    late = _worker(w, cid)
    late.caller_sid = None

    async def go():
        pump, task = await _parked_run(late, lambda p: p._parked)()
        assert w.app.state.escalation.directive_state(cid, 3) == "open"  # parked, not abandoned
        late.caller_sid = SID  # the participant joined
        await _until(lambda: w.app.state.escalation.directive_state(cid, 3) == "taken" and not pump._parked)
        task.cancel()
        return pump
    pump = _run(go())
    assert w.app.state.escalation.directive_state(cid, 3) == "taken" and pump._parked == {}
    assert [m["text"] for m in _lines(w, call)] == ["typed early"]


def test_a_parked_person_turn_is_delivered_after_a_call_state_outage_longer_than_the_fast_cap(w):
    import asyncio
    call, _, eid = _escalated_chat(w, "chat")
    cid = call["call_id"]
    assert _say(w, eid, "through the outage").status_code == 200
    client = _worker(w, cid, fail=5)  # five 500s: the two fast tries fail and the first slow ones too

    async def go():
        pump, task = await _parked_run(client, lambda p: w.app.state.escalation.directive_state(cid, 3) == "taken" and not p._parked)()
        task.cancel()
        return pump
    pump = _run(go())
    assert pump.after >= 3 and w.app.state.escalation.directive_state(cid, 3) == "taken" and pump._parked == {}
    assert [m["text"] for m in _lines(w, call)] == ["through the outage"]


def test_two_person_turns_typed_during_an_outage_land_in_the_order_they_were_typed(w):
    import asyncio
    call, _, eid = _escalated_chat(w, "chat")
    cid = call["call_id"]
    assert _say(w, eid, "turn one").status_code == 200
    assert _say(w, eid, "turn two").status_code == 200
    client = _worker(w, cid, fail=2)  # turn one fails its two fast tries and is parked; call-state is back for turn two

    async def go():
        pump, task = await _parked_run(client, lambda p: not p._parked and _lines_so_far(w, cid) == 2)()
        task.cancel()
        return pump
    pump = _run(go())
    assert pump._parked == {} and [m["text"] for m in _lines(w, call)] == ["turn one", "turn two"]


def test_person_line_on_an_ended_call_gives_up_instead_of_retrying_forever(w):
    call, client, eid = _escalated_chat(w, "chat")
    assert _say(w, eid, "too late").status_code == 200
    assert w.c.post(f"/calls/{call['call_id']}/end", headers={"X-Keypad-Token": call["keypad_token"]}).status_code in (200, 204)
    assert _run(client.person_line(3, "too late")) is True  # a 4xx is final


def test_a_person_line_names_a_real_person_turn_of_the_call(w):
    call, client, eid = _escalated_chat(w, "chat")
    assert _say(w, eid, "hello").status_code == 200
    wh = {"Authorization": f"Bearer {w.app.state.calls[call['call_id']]['worker_token']}"}
    body = {"who": "person", "text": "x", "seq": 0, "directive": 1}  # directive 1 is the 'queued' line, not a person turn
    assert w.c.post(f"/calls/{call['call_id']}/transcript", json=body, headers=wh).status_code == 422
    assert w.c.post(f"/calls/{call['call_id']}/transcript", json={**body, "who": "agent", "directive": 3}, headers=wh).status_code == 422
    assert w.c.post(f"/calls/{call['call_id']}/transcript", json={**body, "directive": 2**63}, headers=wh).status_code == 422


def _stale_refused(w, cid, seq=3):
    assert w.app.state.escalation.directive_state(cid, seq) == "taken"  # taken: the worker never retries it
    assert _lines_so_far(w, cid) == 0
    assert any(r.get("outcome") == "refused" and r.get("reason") == "person turn not current" for r in w.rows())


def test_a_person_turn_after_its_author_handed_back_is_refused_for_good(w):
    call, client, eid = _escalated_chat(w, "chat")
    cid = call["call_id"]
    assert _say(w, eid, "typed before the hand-back").status_code == 200
    w.app.state.escalation.track_seen(cid)
    w.app.state.escalation.hand_back(cid)
    wh = {"Authorization": f"Bearer {w.app.state.calls[cid]['worker_token']}"}
    r = w.c.post(f"/calls/{cid}/transcript", json={"who": "person", "text": "typed before the hand-back", "seq": 5, "directive": 3}, headers=wh)
    assert r.status_code == 409 and r.json()["detail"] == "person turn not current"
    assert _run(client.person_line(3, "typed before the hand-back")) is True  # settled: the 409 is final
    _stale_refused(w, cid)


def test_a_person_turn_of_an_author_who_no_longer_owns_the_row_is_refused(w):
    call, client, eid = _escalated_chat(w, "chat")
    cid = call["call_id"]
    eng = w.app.state.escalation
    eng.track_seen(cid)
    assert _say(w, eid, "ann typed this").status_code == 200
    w.ready("sup-0001")
    eng.take_over(cid, "sup-0001")  # the same row, a new owner
    assert set(eng.directive_json(cid, 2)[0]) == {"seq", "key", "text"}  # neither the author's nor the new owner's name or id
    assert _run(client.person_line(3, "ann typed this")) is True
    _stale_refused(w, cid)
    assert _say(w, eid, "sue typed this", user="sup-0001").status_code == 200
    assert set(eng.directive_json(cid, 3)[-1]) == {"seq", "key", "text"}
    assert _run(client.person_line(4, "sue typed this")) is True
    assert [m["text"] for m in _lines(w, call)] == ["sue typed this"]


def test_directive_poll_after_is_bounded_and_the_poll_writes_nothing(w):
    call, client, eid = _escalated_chat(w, "chat")
    cid = call["call_id"]
    wh = {"Authorization": f"Bearer {w.app.state.calls[cid]['worker_token']}"}
    assert w.c.get(f"/calls/{cid}/directives", params={"after": 2**63}, headers=wh).status_code == 422
    assert _say(w, eid, "x").status_code == 200
    eng = w.app.state.escalation
    with w.app.state.lock, eng.store.tx():
        eng.store.add_directive(cid, eid, "reassure", 1.0)  # the person turn (3) is no longer the newest row
    w.c.get(f"/calls/{cid}/directives", params={"after": 0}, headers=wh)
    w.c.get(f"/calls/{cid}/directives", params={"after": 99}, headers=wh)
    assert eng.directive_state(cid, 3) == "open" and _record(w, cid)["directive_after"] == 2  # only a transcript post takes it


def test_a_person_turn_refused_for_its_caller_sid_is_not_settled_and_lands_once_when_the_sid_is_accepted(w):
    call, _, eid = _escalated_chat(w, "chat+voice")
    cid = call["call_id"]
    assert _say(w, eid, "for the right worker").status_code == 200
    other = _worker(w, cid)
    other.caller_sid = "PA_someone_else"  # a new participant: call-state answers 409 reverify and binds it
    assert _run(other.person_line(3, "for the right worker")) is False
    assert w.app.state.escalation.directive_state(cid, 3) == "open" and _lines_so_far(w, cid) == 0
    assert _run(other.person_line(3, "for the right worker")) is True  # the retry carries the bound sid
    assert w.app.state.escalation.directive_state(cid, 3) == "taken" and [m["text"] for m in _lines(w, call)] == ["for the right worker"]


def _lines_so_far(w, cid):
    return len([l for l in w.app.state.calls[cid].get("transcript") or [] if l["who"] == "person"])


def test_person_turn_typed_while_the_worker_is_down_is_posted_after_resume_once(w):
    """I2: a new worker starts at call-state's cursor."""
    call, client, eid = _escalated_chat(w, "chat")
    cid = call["call_id"]
    assert _record(w, cid)["directive_after"] == 1  # queued, accepted: the newest is said once more at most
    assert _say(w, eid, "old turn").status_code == 200
    posted = []
    _run(_pump_until(client, 0, posted, 1))
    assert posted == ["old turn"]
    assert _say(w, eid, "typed while the worker was down").status_code == 200  # no worker is polling
    posted2 = []
    _run(_pump_until(_worker(w, cid), _record(w, cid)["directive_after"], posted2, 1, catch_up=True))
    assert posted2 == ["typed while the worker was down"]  # the old turn is replayed to call-state, which already holds it
    assert [m["text"] for m in _lines(w, call)] == ["old turn", "typed while the worker was down"]


# ---- transfer to another queue (flow fixes Task 7) ---------------------------------------------------------------

def _spec_queue(eng, **kw):
    import dataclasses

    from synapse.escalation.model import Queue
    q = dataclasses.replace(Queue("spec", "Specialists", (), 0, 20, 180, 30, 120, "always", "UTC", "", 0.0), **kw)
    with eng.store.tx():
        eng.store.put_queues([*(x for x in eng.store.queues() if x.qid != q.qid), q], eng.store.queue_map())


def _transferable(w):
    """ann live on CALL in `general`, bob ready, the `spec` queue exists."""
    eid, eng = _live_and_back(w)
    _spec_queue(eng)
    w.ready("agent-0002")
    return eid, eng


def _targets(w, eid, user="agent-0001"):
    return w.c.get(f"/staff/escalations/{eid}/transfer_targets", headers=w.h(user))


def _transfer(w, eid, qid="spec", user="agent-0001", **kw):
    return w.c.post(f"/staff/escalations/{eid}/transfer", json={"qid": qid, **kw}, headers=w.h(user))


def _esc_dump(eng):
    q = lambda sql: eng.store.conn.execute(sql).fetchall()
    return q("SELECT * FROM escalations ORDER BY eid"), q("SELECT * FROM presence ORDER BY user"), q("SELECT * FROM directives ORDER BY seq")


def test_transfer_targets_list_the_other_queues_by_name_for_the_owner(w):
    eid, eng = _transferable(w)
    from synapse.escalation.model import Queue
    with eng.store.tx():
        eng.store.put_queues([*eng.store.queues(), Queue("aaa", "Billing", (), 0, 20, 180, 30, 120, {"mon": [["09:00", "09:01"]]}, "UTC", "", 0.0)],
                             eng.store.queue_map())
    r = _targets(w, eid)
    assert r.status_code == 200, r.text
    assert r.json() == {"queues": [{"qid": "aaa", "name": "Billing", "open": False, "staffed": True},
                                   {"qid": "spec", "name": "Specialists", "open": True, "staffed": True}]}  # not general, sorted by name


def test_transfer_targets_staffed_uses_the_reachable_rule(w):
    eid, eng = _transferable(w)
    assert w.c.post("/staff/leaving", json={"page": PAGE}, headers=w.h("agent-0002")).status_code == 200  # bob's page closed
    assert _targets(w, eid).json()["queues"] == [{"qid": "spec", "name": "Specialists", "open": True, "staffed": False}]
    err(_transfer(w, eid), 409, "target_unavailable")  # the same rule refuses the transfer (the engine's other_left case)


@pytest.mark.parametrize("state", ["not_ready", "wrap_up", "on_call"])
def test_transfer_targets_are_not_staffed_by_someone_who_cannot_take_an_offer(w, state):
    eid, eng = _transferable(w)
    import dataclasses
    with eng.store.tx():  # bob is signed in and his page is open, but he is not ready
        eng.store.put_presence(dataclasses.replace(eng.store.presence("agent-0002"), state=state, reason="break" if state == "not_ready" else None))
    assert _targets(w, eid).json()["queues"] == [{"qid": "spec", "name": "Specialists", "open": True, "staffed": False}]
    err(_transfer(w, eid), 409, "target_unavailable")


def test_transfer_targets_are_staffed_per_queue_by_its_skills(w):
    eid, eng = _transferable(w)
    _spec_queue(eng, skills=("lending",))
    assert _targets(w, eid).json()["queues"] == [{"qid": "spec", "name": "Specialists", "open": True, "staffed": False}]
    err(_transfer(w, eid), 409, "target_unavailable")
    eng.set_presence("agent-0002", "ready", skills=["lending"])
    assert _targets(w, eid).json()["queues"] == [{"qid": "spec", "name": "Specialists", "open": True, "staffed": True}]
    assert _transfer(w, eid).status_code == 200


def test_transfer_targets_refuse_a_non_owner_an_unknown_eid_and_a_call_not_live(w):
    eid, eng = _transferable(w)
    for r in (_targets(w, eid, "agent-0002"), _targets(w, "f" * 12), _targets(w, "nope")):
        err(r, 409, "conflict")
        assert "Specialists" not in r.text
    eng.hand_back(CALL)
    err(_targets(w, eid), 409, "conflict")
    err(w.c.get(f"/staff/escalations/{eid}/transfer_targets", headers={"X-Staff-Token": STAFF, "X-Staff-Id": "caller-x"}), 400, "bad_request")


def test_owner_transfer_moves_the_call_and_answers_the_new_row(w):
    eid, eng = _transferable(w)
    r = _transfer(w, eid)
    assert r.status_code == 200, r.text
    new = eng.store.open_escalation_of(CALL)
    assert r.json() == {"eid": new.eid, "state": "queued", "qid": "spec", "name": "Specialists"}
    old = eng.store.get(eid)
    assert (old.state, old.outcome) == ("closed", "transferred") and eng.store.presence("agent-0001").state == "wrap_up"
    assert "escalation transferred" in {x["reason"] for x in w.rows() if x.get("resource") == f"esc:{eid}"}


def test_a_repeated_transfer_answers_the_same_and_writes_only_its_repeat_row(tmp_path, monkeypatch):
    from tests.test_callstate_policy import chain_rows, make_chain
    chain = make_chain(tmp_path)
    w = World(tmp_path, monkeypatch, audit_chain=chain)
    eid, eng = _transferable(w)
    first = _transfer(w, eid)
    before, legacy, chained = _esc_dump(eng), len(w.rows()), len(chain_rows(chain))
    again = _transfer(w, eid)
    assert again.status_code == 200 and again.json() == first.json()
    assert _esc_dump(eng) == before and eng.store.transfers_of(CALL) == 1
    new_legacy = w.rows()[legacy:]
    assert [(r["action"], r["outcome"], r["reason"], r["resource"]) for r in new_legacy] == [
        ("staff.escalation_transfer", "ok", "escalation transfer repeat", f"esc:{eid}")]
    new_chain = chain_rows(chain)[chained:]
    assert [(r["kind"], r.get("reason")) for r in new_chain if r["kind"] == "outcome"] == [("outcome", "escalation transfer repeat")]
    assert len(new_chain) == 2  # the attempt and its outcome, nothing else
    every = [r for r in w.rows() if r.get("action") == "staff.escalation_transfer"]
    assert [r["reason"] for r in every] == ["escalation transferred", "escalation transfer repeat"]


def _end_new_row(w, eng, how):
    """The clock moves on and the transfer's new row ends: taken and handed back, the customer hangs up, or the wait runs out."""
    new = eng.store.open_escalation_of(CALL)
    w.t += 5
    if how == "accept_end":
        eng.tick()
        assert w.c.post(f"/staff/escalations/{new.eid}/accept", headers=w.h("agent-0002")).status_code == 200
        eng.track_seen(CALL)
        w.t += 5
        assert w.c.post(f"/staff/escalations/{new.eid}/hand_back", headers=w.h("agent-0002")).status_code == 200
    elif how == "customer_end":
        eng.call_ended(CALL)
    else:
        assert w.c.put("/staff/presence", json={"state": "not_ready", "reason": "break"}, headers=w.h("agent-0002")).status_code == 200
        w.t += 181  # the target queue's max wait
        eng.tick()
    assert eng.store.get(new.eid).state not in ("queued", "offered", "connecting", "live")
    w.t += 5


@pytest.mark.parametrize("how", ["accept_end", "customer_end", "expiry"])
def test_a_retry_after_the_new_row_ended_answers_transferred_and_writes_only_its_repeat_row(w, how):
    eid, eng = _transferable(w)
    assert _transfer(w, eid).status_code == 200
    _end_new_row(w, eng, how)
    before, legacy = _esc_dump(eng), len(w.rows())
    r = _transfer(w, eid)  # the first answer was lost; the call has moved on since
    assert r.status_code == 200, r.text
    assert r.json() == {"eid": eid, "state": "transferred", "qid": "spec", "name": "Specialists"}
    assert _esc_dump(eng) == before
    assert [(x["action"], x["outcome"], x["reason"], x["resource"]) for x in w.rows()[legacy:]] == [
        ("staff.escalation_transfer", "ok", "escalation transfer repeat", f"esc:{eid}")]


@pytest.mark.parametrize("how", ["accept_end", "customer_end", "expiry"])
@pytest.mark.parametrize("user,qid", [("agent-0002", "spec"), ("agent-0001", "general")])
def test_after_the_new_row_ended_another_agent_or_queue_is_still_a_conflict(w, how, user, qid):
    eid, eng = _transferable(w)
    assert _transfer(w, eid).status_code == 200
    _end_new_row(w, eng, how)
    before = _esc_dump(eng)
    err(_transfer(w, eid, qid=qid, user=user), 409, "conflict")
    assert _esc_dump(eng) == before


def test_another_agent_replaying_a_finished_transfer_gets_the_same_409_as_no_row(w):
    eid, eng = _transferable(w)
    assert _transfer(w, eid).status_code == 200
    a, b = _transfer(w, eid, user="agent-0002"), _transfer(w, "f" * 12, user="agent-0002")
    err(a, 409, "conflict")
    err(b, 409, "conflict")
    assert {k: v for k, v in a.json()["error"].items() if k != "ref"} == {k: v for k, v in b.json()["error"].items() if k != "ref"}


@pytest.mark.parametrize("case,status,code,text", [
    ("not_owner", 409, "conflict", "The request conflicts with the current state."),
    ("unknown_eid", 409, "conflict", "The request conflicts with the current state."),
    ("unknown_queue", 422, "bad_target", "That queue cannot take a transfer."),
    ("same_queue", 422, "bad_target", "That queue cannot take a transfer."),
    ("closed_queue", 409, "target_unavailable", "That queue cannot take the call right now."),
    ("nobody_else", 409, "target_unavailable", "That queue cannot take the call right now."),
    ("limit", 409, "transfer_limit", "This call cannot be transferred again.")])
def test_a_refused_transfer_has_fixed_text_and_changes_nothing(w, monkeypatch, case, status, code, text):
    eid, eng = _transferable(w)
    user, qid = "agent-0001", "spec"
    if case == "not_owner":
        user = "agent-0002"
    elif case == "unknown_eid":
        eid = "f" * 12
    elif case == "unknown_queue":
        qid = "nope"
    elif case == "same_queue":
        qid = "general"
    elif case == "closed_queue":
        _spec_queue(eng, hours={"mon": [["09:00", "09:01"]]})  # 2033-05-18 is a Wednesday
    elif case == "nobody_else":
        assert w.c.put("/staff/presence", json={"state": "offline"}, headers=w.h("agent-0002")).status_code == 200
    elif case == "limit":
        monkeypatch.setattr(eng.store, "transfers_of", lambda call_id: 3)
    before = _esc_dump(eng)
    r = _transfer(w, eid, qid, user)
    err(r, status, code)
    assert r.json()["error"]["message"] == text
    assert _esc_dump(eng) == before
    row = w.rows()[-1]
    assert (row["action"], row["outcome"]) == ("staff.escalation_transfer", "refused")
    if code != "conflict":
        assert (row["reason"], row["resource"]) == ("escalation transfer refused", f"esc:{eid}")


@pytest.mark.parametrize("body", [{"qid": "Spec"}, {"qid": "a b"}, {"qid": ""}, {"qid": "x" * 33}, {"qid": "spec/../x"}])
def test_a_bad_queue_id_is_400_before_any_lookup(w, monkeypatch, body):
    eid, eng = _transferable(w)
    monkeypatch.setattr(eng, "transfer", lambda *a: pytest.fail("looked up"))
    err(w.c.post(f"/staff/escalations/{eid}/transfer", json=body, headers=w.h()), 400, "bad_request")


def test_a_transfer_body_with_an_extra_field_is_refused(w):
    eid, eng = _transferable(w)
    assert _transfer(w, eid, user_name="agent-0002").status_code == 422
    assert eng.store.get(eid).state == "live"


def test_transfers_are_rate_limited_per_user(w, monkeypatch):
    eid, eng = _transferable(w)
    from synapse.escalation.engine import EscalationRefused

    def refuse(*a):
        raise EscalationRefused("bad_target")
    monkeypatch.setattr(eng, "transfer", refuse)
    codes = [_transfer(w, eid).json()["error"]["code"] for _ in range(11)]
    assert codes[:10] == ["bad_target"] * 10 and codes[10] == "transfer_rate_limited"
    r = _transfer(w, eid)
    assert r.status_code == 429 and r.json()["error"]["message"] == "Too many transfer requests. Try again in a minute."
    assert _transfer(w, eid, user="agent-0002").json()["error"]["code"] == "bad_target"  # per user


def test_wrapup_after_a_transfer_must_say_transferred(w):
    eid, eng = _transferable(w)
    assert _transfer(w, eid).status_code == 200
    err(w.c.post("/staff/wrapup", json={"disposition": "resolved"}, headers=w.h()), 422, "invalid_disposition")
    assert w.c.post("/staff/wrapup", json={"disposition": "transferred"}, headers=w.h()).status_code == 200
    assert eng.store.get(eid).outcome == "transferred"


def test_the_offer_after_a_transfer_names_the_queue_it_came_from(w):
    eid, eng = _transferable(w)
    assert _transfer(w, eid).status_code == 200
    eng.tick()
    (o,) = w.c.get("/staff/escalations/offers", headers=w.h("agent-0002")).json()["offers"]
    assert o["transferred_from"] == "General" and o["trigger"] == "transfer"
    assert "transfer_of" not in json.dumps(o) and eid not in json.dumps(o)


def test_an_offer_not_transferred_has_no_transferred_from(w):
    w.offer()
    (o,) = w.c.get("/staff/escalations/offers", headers=w.h()).json()["offers"]
    assert o["transferred_from"] is None


def test_the_transfer_link_never_reaches_the_caller_or_the_worker(w):
    call, _client, eid = _escalated_chat(w, "chat")
    cid, eng = call["call_id"], w.app.state.escalation
    if eng.store.get(eid).state != "live":  # the helper raises the escalation as voice: live once the track is seen
        eng.track_seen(cid)
    _spec_queue(eng)
    w.ready("agent-0002")
    assert _transfer(w, eid).status_code == 200
    eng.tick()
    assert (eng.store.open_escalation_of(cid).attachment or {}).get("transfer_of") == eid  # the link is there, staff side
    keypad = {"X-Keypad-Token": w.app.state.calls[cid]["keypad_token"]}
    worker = {"Authorization": f"Bearer {w.app.state.calls[cid]['worker_token']}"}
    seen = [w.c.get(f"/calls/{cid}/caller/verification", headers=keypad), w.c.get(f"/calls/{cid}/transcript/export", headers=keypad),
            w.c.get(f"/calls/{cid}/directives", headers=worker)]
    for r in seen:
        assert r.status_code == 200, r.text
        assert "transfer_of" not in r.text and eid not in r.text
    events = w.app.state.escalation.store.conn.execute("SELECT data FROM call_events WHERE call_id = ?", (cid,)).fetchall()
    assert events and not any("transfer_of" in d for (d,) in events)


def test_transfer_chain_rows_name_the_action_under_P4D(tmp_path, monkeypatch):
    from tests.test_callstate_policy import chain_rows, make_chain
    chain = make_chain(tmp_path)
    w = World(tmp_path, monkeypatch, audit_chain=chain)
    eid, _ = _transferable(w)
    assert _targets(w, eid).status_code == 200
    assert _transfer(w, eid).status_code == 200
    rows = [r for r in chain_rows(chain) if r["action"] == "staff.escalation_transfer"]
    assert [r["kind"] for r in rows] == ["attempt", "outcome"]
    out = rows[-1]
    assert (out["rule_id"], out["reason"], out["resource"]) == ("P4D", "escalation transferred", f"esc:{eid}")
    assert not [r for r in chain_rows(chain) if r["action"] == "staff.transfer_targets" and r["kind"] == "outcome"]  # a read: no outcome row


@pytest.mark.parametrize("seed", ["1", None])
def test_the_demo_seed_adds_a_second_queue_at_start(tmp_path, monkeypatch, seed):
    db = str(tmp_path / "state.db")
    World(tmp_path, monkeypatch, state_db=db)  # an existing store: only general
    if seed:
        monkeypatch.setenv("SYNAPSE_DEMO_SEED", seed)
    w = World(tmp_path, monkeypatch, state_db=db)
    qs = {q.qid: q for q in w.app.state.escalation.store.queues()}
    assert sorted(qs) == (["default", "general"] if seed else ["general"])
    if seed:
        from synapse.escalation.model import Queue
        assert qs["default"] == Queue("default", "Default", (), 0, 20, 180, 30, 120, "always", "UTC", "", 0.0)
        assert "default" not in w.app.state.escalation.store.queue_map().values()  # only a transfer reaches it
        World(tmp_path, monkeypatch, state_db=db)  # a second start adds nothing


def test_the_transfer_routes_are_wired_to_P4D_and_the_console_identity_only(w):
    from synapse.policy.routes import ESCALATION_ROUTES
    from synapse.policy.rules import RULES
    from synapse.tls.policies import CALLSTATE
    p4d = next(r for r in RULES if r.id == "P4D")
    for key, action in (("GET /staff/escalations/{eid}/transfer_targets", "staff.transfer_targets"),
                        ("POST /staff/escalations/{eid}/transfer", "staff.escalation_transfer")):
        assert ESCALATION_ROUTES[key].action == action and ESCALATION_ROUTES[key].listeners == {"internal"}
        assert action in p4d.actions and p4d.identities == {"console"} and CALLSTATE[key] == {"console"}
        assert all(r.identities == {"console"} for r in RULES if action in r.actions and r.effect != "deny"), action  # no second grant
        method, path = key.split(" ", 1)
        assert any(getattr(r, "path", None) == path and method in getattr(r, "methods", ()) for r in w.app.routes), key


def test_every_staff_row_reaches_explain_with_the_session_person(w):
    from synapse.callstate.explain import read_call_explain
    eid = w.offer("agent-0001")
    w.c.post(f"/staff/escalations/{eid}/accept", headers=w.h("agent-0001"))
    eng = w.app.state.escalation
    eng.track_seen(CALL)
    w.c.post(f"/staff/escalations/{eid}/hand_back", headers=w.h("agent-0001"))
    eid2 = w.offer("agent-0002")
    w.c.post(f"/staff/escalations/{eid2}/decline", headers={**w.h("agent-0002"), "Content-Type": "application/json"}, json={"by": "agent-0099"})
    items = read_call_explain(w.audit_path, CALL)["items"]
    assert [(i["action"], i["by"]) for i in items if i["action"].startswith("staff.")] == [
        ("staff.escalation_accept", "agent-0001"), ("staff.escalation_hand_back", "agent-0001"), ("staff.escalation_decline", "agent-0002")]


def test_a_persons_spoken_line_is_stored_masked_and_named_by_who_holds_the_call(w):
    call = _real_call(w)
    cid = call["call_id"]
    wh = {"Authorization": f"Bearer {w.app.state.calls[cid]['worker_token']}"}
    assert w.c.post(f"/calls/{cid}/caller_joined", json={"sid": SID}, headers=wh).status_code == 200
    wh["X-Caller-Sid"] = SID
    line = {"who": "person", "text": "your card ending 4821 is safe", "seq": 0, "channel": "voice", "person": "agent-0001"}
    r = w.c.post(f"/calls/{cid}/transcript", json=line, headers=wh)
    assert (r.status_code, r.json()["detail"]) == (409, "no person has the call")
    w.ready()
    eng = w.app.state.escalation
    eng.trigger(cid, "front_door", "caller_request", "asked_for_person")
    eng.tick()
    eid = eng.store.open_escalation_of(cid).eid
    w.c.post(f"/staff/escalations/{eid}/accept", headers=w.h())
    eng.track_seen(cid)
    r = w.c.post(f"/calls/{cid}/transcript", json=line, headers=wh)
    assert r.status_code == 204, r.text
    stored = w.app.state.calls[cid]["transcript"][-1]
    assert stored["who"] == "person" and stored["by"] == {"person": "agent-0001"} and "4821" not in stored["text"]
    shown = w.c.get(f"/staff/calls/{cid}", headers=w.h()).json()["transcript"][-1]
    assert shown["who"] == "person" and shown["person"] == "agent-0001" and "4821" not in shown["text"]


def test_a_late_spoken_line_keeps_the_name_of_the_person_who_said_it(w):
    call = _real_call(w)
    cid = call["call_id"]
    wh = {"Authorization": f"Bearer {w.app.state.calls[cid]['worker_token']}"}
    assert w.c.post(f"/calls/{cid}/caller_joined", json={"sid": SID}, headers=wh).status_code == 200
    wh["X-Caller-Sid"] = SID
    w.ready()
    eng = w.app.state.escalation
    eng.trigger(cid, "front_door", "caller_request", "asked_for_person")
    eng.tick()
    eid = eng.store.open_escalation_of(cid).eid
    w.c.post(f"/staff/escalations/{eid}/accept", headers=w.h())
    eng.track_seen(cid)
    w.ready("sup-0001")
    eng.take_over(cid, "sup-0001")  # ann held it first, sue holds it now
    def say(seq, user):
        return w.c.post(f"/calls/{cid}/transcript", json={"who": "person", "text": "hello", "seq": seq, "channel": "voice", "person": user}, headers=wh)
    assert say(0, "agent-0001").status_code == 204  # ann's late line
    assert say(1, "sup-0001").status_code == 204  # the holder
    r = say(2, "eve")  # never held it
    assert (r.status_code, r.json()["detail"]) == (409, "that person never held this call")
    assert w.c.post(f"/calls/{cid}/transcript", json={"who": "person", "text": "x", "seq": 3, "channel": "voice"}, headers=wh).status_code == 422
    assert [l["by"] for l in w.app.state.calls[cid]["transcript"] if l["who"] == "person"] == [{"person": "agent-0001"}, {"person": "sup-0001"}]
