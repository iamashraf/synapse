"""Supervisor take-over in call-state (CC-05, ADR 0098): role gate, one refusal for any call it cannot take, rate limit,
the taker's presence, token and room, audit, and what the taker and the previous person can do afterwards."""
import time

import jwt
import pytest

from tests.test_staff_escalation import World, err
from tests.test_staff_listen import new_call, sup


@pytest.fixture
def w(tmp_path, monkeypatch):
    monkeypatch.setenv("LIVEKIT_WS_URL", "ws://lk.test:7880")
    return World(tmp_path, monkeypatch)


def take(w, cid, user="sue", role="supervisor", body=None):
    return w.c.post(f"/staff/calls/{cid}/take_over", headers=sup(w, user, role), json=body if body is not None else {"display_name": "Sue", "team": "Cards"})


def same(*rs):
    bodies = [(r.status_code, {k: v for k, v in r.json()["error"].items() if k != "ref"}) for r in rs]
    assert all(b == bodies[0] for b in bodies), bodies
    return bodies[0]


def test_a_supervisor_takes_a_live_voice_call_and_gets_the_accept_handoff(w):
    cid = new_call(w, human=True)
    eng = w.app.state.escalation
    eid = eng.store.open_escalation_of(cid).eid
    r = take(w, cid)
    assert r.status_code == 200, r.text
    b = r.json()
    assert (b["eid"], b["state"], b["kind"], b["room"], b["identity"], b["ws_url"]) == (eid, "live", "voice", f"call-{cid}", "agent-human-sue", "ws://lk.test:7880")
    claims = jwt.decode(b["token"], options={"verify_signature": False})
    assert claims["sub"] == "agent-human-sue" and claims["video"]["room"] == f"call-{cid}"
    p = eng.store.presence("sue")
    assert (p.state, p.display_name, p.team) == ("on_call", "Sue", "Cards")
    assert (eng.store.get(eid).owner, eng.store.presence("ann").state) == ("sue", "wrap_up")
    assert (f"call-{cid}", "agent-human-ann") in w.lk.removed  # the previous person leaves the room


def test_a_failed_room_removal_still_hands_over(w):
    cid = new_call(w, human=True)
    w.lk.fail = True
    assert take(w, cid).status_code == 200
    assert w.app.state.escalation.store.open_escalation_of(cid).owner == "sue"


def test_a_chat_take_over_carries_the_history_and_no_token(w):
    call = w.c.post("/calls", json={"channel": "chat"}).json()
    cid = call["call_id"]
    w.ready()
    eng = w.app.state.escalation
    eng.trigger(cid, "front_door", "caller_request", "asked_for_person", kind="chat")
    eng.tick()
    assert w.c.post(f"/staff/escalations/{eng.store.open_escalation_of(cid).eid}/accept", headers=w.h()).status_code == 200
    r = take(w, cid)
    assert r.status_code == 200, r.text
    b = r.json()
    assert b["kind"] == "chat" and b["token"] is None and "history" in b and b["state"] == "live"
    assert w.lk.removed == []  # a chat has no room to leave


def test_every_call_it_cannot_take_gets_one_answer(w):
    unknown = take(w, "f" * 32)
    junk = take(w, "not-an-id")
    gone = w.c.post("/calls").json()
    assert w.c.post(f"/calls/{gone['call_id']}/end", headers={"X-Keypad-Token": gone["keypad_token"]}).status_code == 200
    ai_only = take(w, gone["call_id"])  # an ended call with no escalation (a live AI-only call can be taken: R21)
    live = new_call(w, human=True)  # before the queued one: the router must not offer ann the queued call instead
    queued = new_call(w)
    w.app.state.escalation.trigger(queued, "front_door", "caller_request", "asked_for_person")  # ann is on a call: it waits
    assert w.app.state.escalation.store.open_escalation_of(queued).state == "queued"
    not_live = take(w, queued)
    assert take(w, live, user="tom").status_code == 200
    err(take(w, live, user="tom"), 409, "take_over_busy")  # tom owns it now: busy, its own line
    same(take(w, live, user="tom"), take(w, "f" * 32, user="tom"), take(w, "x", user="tom"))  # busy says nothing about the call
    owned = take(w, live, user="ann")  # ann is in wrap-up: busy too
    err(owned, 409, "take_over_busy")
    status, body = same(unknown, junk, ai_only, not_live)
    assert status == 409 and body["code"] == "take_over_refused"


@pytest.mark.parametrize("role", ["admin", "agent", "superuser", "", "SUPERVISOR"])
def test_only_a_supervisor_may_take_over_and_the_answer_is_the_same_for_any_call(w, role):
    cid = new_call(w, human=True)
    same(take(w, cid, role=role), take(w, "f" * 32, role=role))
    err(take(w, cid, role=role), 403, "take_over_forbidden")
    assert w.app.state.escalation.store.open_escalation_of(cid).owner == "ann"


def test_take_overs_are_rate_limited_per_supervisor(w, monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(time, "monotonic", lambda: now[0])
    for _ in range(5):
        err(take(w, "f" * 32), 409, "take_over_refused")
    err(take(w, "f" * 32), 429, "take_over_rate_limited")
    err(take(w, "f" * 32, user="tom"), 409, "take_over_refused")  # per supervisor
    now[0] += 61
    err(take(w, "f" * 32), 409, "take_over_refused")


def test_a_bad_body_is_refused(w):
    for body in ({"display_name": "x" * 65}, {"team": "x" * 33}, {"extra": 1}):
        assert take(w, "f" * 32, body=body).status_code == 422  # the staff routes' validation answer


def test_one_audit_row_per_take_over_and_per_refusal(w):
    cid = new_call(w, human=True)
    eid = w.app.state.escalation.store.open_escalation_of(cid).eid
    take(w, "f" * 32)
    take(w, cid)
    rows = [(r["action"], r["outcome"], r["reason"], r["resource"]) for r in w.rows() if r.get("action") == "staff.take_over"]
    assert rows == [("staff.take_over", "refused", "take-over refused", None), ("staff.take_over", "ok", "escalation taken over", f"esc:{eid}")]
    assert not any("ann" in str(r) or "Sue" in str(r) for r in w.rows() if r.get("action") == "staff.take_over")


def test_the_audit_chain_names_the_supervisor(tmp_path, monkeypatch):
    from tests.test_callstate_policy import chain_rows, make_chain
    chain = make_chain(tmp_path)
    w = World(tmp_path, monkeypatch, audit_chain=chain)
    cid = new_call(w, human=True)
    assert take(w, cid).status_code == 200
    rows = [r for r in chain_rows(chain) if r["action"] == "staff.take_over" and r["kind"] == "outcome"]
    assert [(r["decision"], r["subject"].get("user"), r["subject"].get("role")) for r in rows] == [("ok", "sue", "supervisor")]


def test_the_previous_persons_late_save_never_touches_the_taken_call(w):
    cid = new_call(w, human=True)
    eng = w.app.state.escalation
    eid = eng.store.open_escalation_of(cid).eid
    assert take(w, cid).status_code == 200
    eng.media_ok(cid)  # the room saw agent-human-sue join (the worker's relay)
    for _ in range(14):  # ann's wrap-up runs out while she beats
        w.t += 10
        w.c.post("/staff/heartbeat", headers=w.h())
        w.c.post("/staff/heartbeat", headers=w.h("sue"))
        eng.tick()
    assert eng.store.presence("ann").state == "ready"
    err(w.c.post("/staff/wrapup", json={"disposition": "resolved"}, headers=w.h()), 409, "not_in_wrap_up")
    e = eng.store.get(eid)
    assert (e.state, e.owner, e.outcome) == ("live", "sue", None)


def test_the_taker_hands_back_to_the_ai_then_saves_the_wrap_up_and_goes_offline(w):
    cid = new_call(w, human=True)
    eng = w.app.state.escalation
    eid = eng.store.open_escalation_of(cid).eid
    assert take(w, cid).status_code == 200
    assert w.c.get("/staff/escalations/mine", headers=w.h("sue")).json()["open"]["eid"] == eid  # the desk restores the call
    r = w.c.post(f"/staff/escalations/{eid}/hand_back", headers=w.h("sue"))
    assert r.status_code == 200, r.text
    assert eng.mode(cid) == "active" and w.app.state.ctx.fresh(cid)["state"] != "ended"  # the call stays open with the AI
    assert eng.store.presence("sue").state == "wrap_up"
    r = w.c.post("/staff/wrapup", json={"disposition": "resolved"}, headers=w.h("sue"))
    assert r.json() == {"state": "offline", "disposition": "resolved"}
    assert eng.store.get(eid).outcome == "resolved"


def test_the_route_is_wired_to_P4D_and_the_console_identity_only(w):
    from synapse.policy.routes import ESCALATION_ROUTES
    from synapse.policy.rules import ACTIONS, RULES
    from synapse.tls.policies import CALLSTATE
    key, action = "POST /staff/calls/{call_id}/take_over", "staff.take_over"
    p4d = next(r for r in RULES if r.id == "P4D")
    assert ESCALATION_ROUTES[key].action == action and ESCALATION_ROUTES[key].listeners == {"internal"}
    assert action in p4d.actions and p4d.identities == {"console"} and CALLSTATE[key] == {"console"}
    assert all(r.identities == {"console"} for r in RULES if action in r.actions and r.effect != "deny")
    assert ACTIONS[action].state_changing and ACTIONS[action].audit_allow


def wrapup_rows(w):
    return [(r["outcome"], r["call_id"], r["resource"]) for r in w.rows() if r.get("action") == "staff.wrapup"]


def test_an_in_time_save_after_a_take_over_writes_nothing_and_its_row_names_no_call(w):
    eng = w.app.state.escalation
    first = new_call(w, human=True)
    eng.hand_back(first)
    assert w.c.post("/staff/wrapup", json={"disposition": "resolved"}, headers=w.h()).status_code == 200
    w.t += 1
    cid = new_call(w, human=True)
    assert take(w, cid).status_code == 200  # ann goes to wrap-up, owning no row of this call
    r = w.c.post("/staff/wrapup", json={"disposition": "no_answer"}, headers=w.h())
    assert r.status_code == 200 and eng.store.last_of_call(first).outcome == "resolved"
    eid = eng.store.last_of_call(first).eid
    assert wrapup_rows(w) == [("ok", first, f"esc:{eid}"), ("ok", None, None)]


def test_a_late_save_row_names_the_row_it_wrote(w):
    eng = w.app.state.escalation
    cid = new_call(w, human=True)
    eid = eng.store.open_escalation_of(cid).eid
    eng.hand_back(cid)
    assert w.c.put("/staff/presence", json={"state": "not_ready", "reason": "break"}, headers=w.h()).status_code < 300
    assert w.c.post("/staff/wrapup", json={"disposition": "resolved"}, headers=w.h()).status_code == 200
    assert wrapup_rows(w) == [("ok", cid, f"esc:{eid}")]


# --- the taker's own monitor (fix round 2, item 4)


def monitoring(w, cid, mode="whisper", user="sue"):
    from tests.test_staff_listen import mon
    r = mon(w, cid, mode, user=user)
    assert r.status_code == 200, r.text
    return jwt.decode(r.json()["listen"], options={"verify_signature": False})["sub"]


def renew(w, cid, user="sue"):
    from tests.test_staff_listen import sup
    return w.c.post(f"/staff/calls/{cid}/monitor/renew", headers=sup(w, user))


def test_a_taker_who_was_whispering_leaves_both_rooms_as_a_monitor_and_frees_the_slot(w):
    cid = new_call(w, human=True)
    ident = monitoring(w, cid)
    assert take(w, cid).status_code == 200
    assert {(f"call-{cid}", ident), (f"call-{cid}-aside", ident)} <= set(w.lk.removed)
    from tests.test_staff_listen import mon
    assert [mon(w, cid, "listen", user=u).status_code for u in ("bob", "cat")] == [200, 200]  # sue's slot is free: two others fit


def test_the_takers_late_stop_and_renew_are_answered_ok_and_bring_nothing_back(w):
    cid = new_call(w, human=True)
    monitoring(w, cid)
    assert take(w, cid).status_code == 200
    removed = len(w.lk.removed)
    assert renew(w, cid).status_code == 200  # the page's lease tick after the move: no error shown
    from tests.test_staff_listen import mon
    assert mon(w, cid, None, method="delete").status_code == 200  # its own stop on leaving the page
    assert len(w.lk.removed) == removed  # nothing more to remove: the stop found no monitor
    w.t += 1
    w.app.state.escalation.sweep_monitors()
    assert [mon(w, cid, "listen", user=u).status_code for u in ("bob", "cat")] == [200, 200]  # the renew resurrected no slot


def test_a_failed_monitor_removal_still_hands_over_and_the_sweep_removes_it_later(w):
    cid = new_call(w, human=True)
    ident = monitoring(w, cid, mode="listen")
    w.lk.fail = True
    assert take(w, cid).status_code == 200
    w.lk.fail = False
    w.t += 1
    w.app.state.escalation.sweep_monitors()
    assert (f"call-{cid}", ident) in w.lk.removed


def test_a_refused_take_over_leaves_the_monitor_as_it_was(w):
    cid = new_call(w, human=True)
    ident = monitoring(w, cid, mode="listen")
    assert take(w, cid, role="agent").status_code == 403
    assert take(w, "f" * 32).status_code == 409  # another call: this monitor is untouched
    assert renew(w, cid).status_code == 200 and all(i != ident for _, i in w.lk.removed)
