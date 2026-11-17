"""Supervisor listen-in and whisper in call-state: role gate, call state gate, token routing, limits, audit."""
import json

import jwt
import pytest

from tests.test_staff_escalation import STAFF, World, err
from synapse.callstate import staff_listen

SECRET_FILE_KEYS = None


@pytest.fixture
def w(tmp_path, monkeypatch):
    monkeypatch.setenv("LIVEKIT_WS_URL", "ws://lk.test:7880")
    return World(tmp_path, monkeypatch)


def sup(w, user="sue", role="supervisor"):
    return {**w.h(user), "X-Staff-Role": role}


def mon(w, cid, mode, user="sue", role="supervisor", method="post"):
    f = getattr(w.c, method)
    return f(f"/staff/calls/{cid}/monitor", headers=sup(w, user, role), **({"json": {"mode": mode}} if method == "post" else {}))


def new_call(w, human=False):
    cid = w.c.post("/calls").json()["call_id"]
    if human:
        w.ready()
        eng = w.app.state.escalation
        eng.trigger(cid, "front_door", "caller_request", "asked_for_person")
        eng.tick()
        eid = eng.store.open_escalation_of(cid).eid
        assert w.c.post(f"/staff/escalations/{eid}/accept", headers=w.h()).status_code == 200
        eng.track_seen(cid)
    return cid


def video(tok, secret=None):
    return jwt.decode(tok, options={"verify_signature": False})["video"]


def test_listen_token_is_hidden_subscribe_only_for_the_call_room(w):
    cid = new_call(w)
    r = mon(w, cid, "listen")
    assert r.status_code == 200, r.text
    b = r.json()
    assert b["aside"] is None and b["ws_url"] == "ws://lk.test:7880" and b["expires_in"] == 60
    v = video(b["listen"])
    assert v["room"] == f"call-{cid}" and v["hidden"] is True and v["canSubscribe"] is True
    assert not v.get("canPublish") and not v.get("canPublishSources") and not v.get("canPublishData")
    c = jwt.decode(b["listen"], options={"verify_signature": False})
    assert c["sub"].startswith("monitor-sue-") and c["exp"] - c["nbf"] <= 60


@pytest.mark.parametrize("role", ["admin", "agent", "superuser", "", "SUPERVISOR"])
def test_only_a_supervisor_role_may_start_or_stop(w, role):
    cid = new_call(w)
    err(mon(w, cid, "listen", role=role), 403, "forbidden")
    err(mon(w, cid, "listen", role=role, method="delete"), 403, "forbidden")
    err(mon(w, "f" * 32, "listen", role=role), 403, "forbidden")  # same answer for a call that does not exist: no oracle


def test_wrong_staff_token_is_403(w):
    cid = new_call(w)
    r = w.c.post(f"/staff/calls/{cid}/monitor", json={"mode": "listen"}, headers={**sup(w), "X-Staff-Token": "x" * 40})
    assert r.status_code == 403


@pytest.mark.parametrize("mode", ["barge", "", "LISTEN", "listen "])
def test_unknown_mode_is_refused_not_widened(w, mode):
    cid = new_call(w)
    err(mon(w, cid, mode), 400, "bad_request")


def test_unknown_and_ended_calls_get_one_answer(w):
    err(mon(w, "f" * 32, "listen"), 409, "not_monitorable")
    err(mon(w, "not-an-id", "listen"), 409, "not_monitorable")
    call = w.c.post("/calls").json()
    assert w.c.post(f"/calls/{call['call_id']}/end", headers={"X-Keypad-Token": call["keypad_token"]}).status_code == 200
    err(mon(w, call["call_id"], "listen"), 409, "not_monitorable")


def test_whisper_needs_a_live_human_and_ai_only_is_refused(w):
    cid = new_call(w)
    err(mon(w, cid, "whisper"), 409, "no_human_agent")
    assert mon(w, cid, "listen").status_code == 200  # listening is not whispering


def test_whisper_tokens_publish_only_into_the_aside_room(w):
    cid = new_call(w, human=True)
    r = mon(w, cid, "whisper")
    assert r.status_code == 200, r.text
    b = r.json()
    lv, av = video(b["listen"]), video(b["aside"])
    assert lv["room"] == f"call-{cid}" and lv["hidden"] is True and not lv.get("canPublish") and not lv.get("canPublishSources")
    assert av["room"] == f"call-{cid}-aside" and av["canPublish"] is True and av["canPublishSources"] == ["microphone"]
    assert av["room"] != lv["room"]
    for v in (lv, av):
        assert not v.get("canPublishData") and not v.get("roomAdmin") and not v.get("roomCreate")


def test_whisper_refused_after_the_person_hands_back(w):
    cid = new_call(w, human=True)
    eid = w.app.state.escalation.store.open_escalation_of(cid).eid
    assert w.c.post(f"/staff/escalations/{eid}/hand_back", headers=w.h()).status_code == 200
    err(mon(w, cid, "whisper"), 409, "no_human_agent")


def test_an_accepted_but_not_yet_live_person_is_not_a_person_on_the_call(w):
    cid = new_call(w)
    w.ready()
    eng = w.app.state.escalation
    eng.trigger(cid, "front_door", "caller_request", "asked_for_person")
    eng.tick()
    assert w.c.post(f"/staff/escalations/{eng.store.open_escalation_of(cid).eid}/accept", headers=w.h()).status_code == 200
    assert eng.store.open_escalation_of(cid).state == "connecting"
    err(mon(w, cid, "whisper"), 409, "no_human_agent")


def test_chat_calls_are_not_monitorable(w):
    cid = new_call(w)
    w.app.state.calls[cid]["channel"] = "chat"
    err(mon(w, cid, "listen"), 409, "not_monitorable")


def test_at_most_two_supervisors_per_call_and_a_restart_by_the_same_one_is_fine(w):
    cid = new_call(w)
    assert mon(w, cid, "listen", "s1").status_code == 200
    assert mon(w, cid, "listen", "s2").status_code == 200
    err(mon(w, cid, "listen", "s3"), 409, "monitor_busy")
    assert mon(w, cid, "listen", "s1").status_code == 200
    assert mon(w, cid, "listen", "s1", method="delete").status_code == 200
    assert mon(w, cid, "listen", "s3").status_code == 200


def test_start_rate_limit_per_supervisor(w):
    cid = new_call(w)
    for _ in range(staff_listen.START_LIMIT):
        assert mon(w, cid, "listen").status_code == 200
    err(mon(w, cid, "listen"), 429, "rate_limited")
    assert mon(w, cid, "listen", "other").status_code == 200  # another supervisor has their own budget
    w.t += staff_listen.START_WINDOW + 1
    assert mon(w, cid, "listen").status_code == 200


def aside(w, user="ann"):
    return w.c.get("/staff/escalations/aside", headers=w.h(user))


def test_the_agent_hears_only_a_whisper_opened_toward_them(w):
    cid = new_call(w, human=True)
    assert aside(w).json() == {"aside": None}
    assert mon(w, cid, "listen").status_code == 200
    assert aside(w).json() == {"aside": None}  # a listener opens no aside for the agent
    assert mon(w, cid, "whisper").status_code == 200
    a = aside(w).json()["aside"]
    v = video(a["token"])
    assert v["room"] == f"call-{cid}-aside" and v["canSubscribe"] is True and not v.get("canPublish") and not v.get("canPublishSources")
    assert jwt.decode(a["token"], options={"verify_signature": False})["sub"] == "agent-human-ann"
    assert aside(w, "bob").json() == {"aside": None}  # another person gets nothing
    assert mon(w, cid, "whisper", method="delete").status_code == 200
    assert aside(w).json() == {"aside": None}


def test_a_later_agent_does_not_inherit_a_whisper(w):
    cid = new_call(w, human=True)
    assert mon(w, cid, "whisper").status_code == 200
    eng = w.app.state.escalation
    w.c.post(f"/staff/escalations/{eng.store.open_escalation_of(cid).eid}/hand_back", headers=w.h())
    assert aside(w).json() == {"aside": None}
    w.ready("bob")  # a second person takes the same call
    eng.trigger(cid, "front_door", "caller_request", "asked_for_person")
    eng.tick()
    assert w.c.post(f"/staff/escalations/{eng.store.open_escalation_of(cid).eid}/accept", headers=w.h("bob")).status_code == 200
    eng.track_seen(cid)
    assert eng.store.open_owned_by("bob").state == "live"
    assert aside(w, "bob").json() == {"aside": None}


def test_aside_requires_the_staff_token(w):
    assert w.c.get("/staff/escalations/aside", headers={"X-Staff-User": "ann"}).status_code == 403


def test_audit_rows_for_start_stop_and_refusal_carry_no_token_or_text(w):
    cid = new_call(w)
    tok = mon(w, cid, "listen").json()["listen"]
    mon(w, cid, "listen", role="admin")
    mon(w, cid, "whisper")
    mon(w, cid, "listen", method="delete")
    rows = [r for r in w.rows() if r["action"].startswith("staff.monitor")]
    assert [(r["action"], r["outcome"], r["reason"]) for r in rows] == [
        ("staff.monitor_start", "ok", "monitor started"),
        ("staff.monitor_start", "refused", "role not allowed"),
        ("staff.monitor_start", "refused", "no human agent"),
        ("staff.monitor_stop", "ok", "monitor stopped")]
    assert all(r["call_id"] == cid for r in rows)
    assert tok not in w.audit_path.read_text() and STAFF not in w.audit_path.read_text()
    assert not any("mic" in json.dumps(r) for r in rows)


def renew(w, cid, user="sue", role="supervisor"):
    return w.c.post(f"/staff/calls/{cid}/monitor/renew", headers=sup(w, user, role))


def listening(w, cid, user="sue", mode="listen"):
    assert mon(w, cid, mode, user).status_code == 200


# revocation and lease: a token only limits joining, the session is ended on the server -----------------------------
def test_stop_removes_the_monitor_from_the_call_room_and_the_aside_room(w):
    cid = new_call(w, human=True)
    listening(w, cid, mode="whisper")
    assert mon(w, cid, "x", method="delete").status_code == 200
    ident = next(i for _, i in w.lk.removed)
    assert ident.startswith("monitor-sue-")
    assert {r for r, _ in w.lk.removed} == {f"call-{cid}", f"call-{cid}-aside"}


def test_stop_for_a_listener_removes_only_from_the_call_room(w):
    cid = new_call(w)
    listening(w, cid)
    mon(w, cid, "x", method="delete")
    assert [r for r, _ in w.lk.removed] == [f"call-{cid}"]


def test_a_failed_removal_fails_closed_keeps_the_entry_and_is_audited(w):
    cid = new_call(w)
    listening(w, cid)
    w.lk.fail = True
    err(mon(w, cid, "x", method="delete"), 503, "unavailable")
    assert [r["outcome"] for r in w.rows() if r["action"] == "staff.monitor_stop"] == ["error"]
    listening(w, cid, "s2")  # the slot of the one that could not be removed still counts
    err(mon(w, cid, "listen", "s3"), 409, "monitor_busy")
    w.lk.fail = False
    assert mon(w, cid, "x", method="delete").status_code == 200  # and a retry works


def test_a_start_that_cannot_be_ended_is_not_started(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch)
    w.lk.remove_participant = None  # a dispatcher with no way to remove a participant
    cid = new_call(w)
    err(mon(w, cid, "listen"), 503, "media_unavailable")


def test_the_lease_lapses_without_renewal_and_the_participant_is_removed(w):
    cid = new_call(w)
    listening(w, cid)
    w.t += staff_listen.LEASE - 1
    assert renew(w, cid).status_code == 200
    w.t += staff_listen.LEASE - 1  # renewed, so still inside the lease
    w.app.state.escalation.sweep_monitors()
    assert w.lk.removed == []
    w.t += 2
    w.app.state.escalation.sweep_monitors()
    assert [r for r, _ in w.lk.removed] == [f"call-{cid}"]
    err(renew(w, cid), 409, "not_monitorable")
    assert [r["reason"] for r in w.rows() if r["action"] == "staff.monitor_stop"] == ["monitor stopped"]


def test_a_lapsed_whisper_stops_issuing_aside_tokens_and_frees_the_slot(w):
    cid = new_call(w, human=True)
    listening(w, cid, "s1", "whisper")
    listening(w, cid, "s2")
    w.t += staff_listen.LEASE + 1
    assert aside(w).json() == {"aside": None}  # before any sweep: an expired whisper already issues nothing
    listening(w, cid, "s3")  # start sweeps first: the dead browsers' slots are free
    assert aside(w).json() == {"aside": None}


def test_renew_is_supervisor_only_and_needs_an_entry(w):
    cid = new_call(w)
    err(renew(w, cid, role="admin"), 403, "forbidden")
    err(renew(w, cid), 409, "not_monitorable")
    assert renew(w, cid, user="x").status_code == 409


def test_a_call_that_ends_removes_its_monitors_on_the_next_sweep(w):
    call = w.c.post("/calls").json()
    cid = call["call_id"]
    listening(w, cid)
    assert w.c.post(f"/calls/{cid}/end", headers={"X-Keypad-Token": call["keypad_token"]}).status_code == 200
    w.app.state.escalation.sweep_monitors()
    assert [r for r, _ in w.lk.removed] == [f"call-{cid}"]
    err(renew(w, cid), 409, "not_monitorable")


def test_a_renew_after_the_call_ended_removes_it(w):
    call = w.c.post("/calls").json()
    cid = call["call_id"]
    listening(w, cid)
    w.c.post(f"/calls/{cid}/end", headers={"X-Keypad-Token": call["keypad_token"]})
    err(renew(w, cid), 409, "not_monitorable")
    assert [r for r, _ in w.lk.removed] == [f"call-{cid}"]


def test_a_new_start_by_the_same_supervisor_removes_the_old_session(w):
    cid = new_call(w)
    listening(w, cid)
    first = jwt.decode(mon(w, cid, "listen").json()["listen"], options={"verify_signature": False})["sub"]
    assert w.lk.removed and w.lk.removed[0][1].startswith("monitor-sue-") and w.lk.removed[0][1] != first


def test_the_token_that_could_still_join_after_a_stop_is_removed_again(w):
    cid = new_call(w)
    listening(w, cid)
    mon(w, cid, "x", method="delete")
    assert len(w.lk.removed) == 1
    w.app.state.escalation.sweep_monitors()
    assert len(w.lk.removed) == 1  # too early: the token could still be used
    w.t += staff_listen.TOMBSTONE + 1
    w.app.state.escalation.sweep_monitors()
    assert len(w.lk.removed) == 2


def test_registry_is_bounded(w, monkeypatch):
    monkeypatch.setattr(staff_listen, "MAX_CALLS", 1)
    a, b = new_call(w), new_call(w)
    listening(w, a)
    err(mon(w, b, "listen"), 409, "monitor_busy")


def test_the_ticker_runs_the_monitor_sweep(w):
    import threading
    from synapse.callstate import staff_escalation as se
    hit, eng = threading.Event(), w.app.state.escalation
    eng.sweep_monitors = hit.set
    stop = se.start_ticker(eng, interval=0.01)
    try:
        assert hit.wait(3)
    finally:
        stop()


def test_an_expired_lease_cannot_be_renewed_even_before_a_sweep(w):
    cid = new_call(w)
    listening(w, cid)
    w.t += staff_listen.LEASE + 1
    err(renew(w, cid), 409, "not_monitorable")
