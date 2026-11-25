"""GET /staff/escalations/mine: the calling staff user's own open escalation, to restore the Desk after a reload."""
import json
from dataclasses import replace

import jwt
import pytest

from tests.test_flow_person_line import chat_accepted
from tests.test_staff_escalation import CALL, STAFF, World, err

MINE = "/staff/escalations/mine"


@pytest.fixture
def w(tmp_path, monkeypatch):
    return World(tmp_path, monkeypatch)


def get(w, user="ann", **kw):
    return w.c.get(MINE, headers=w.h(user, **kw))


def accept(w, user="ann"):
    eid = w.offer(user)
    assert w.c.post(f"/staff/escalations/{eid}/accept", headers=w.h(user)).status_code == 200
    return eid


def test_none_open_is_200_open_null_with_the_presence(w):
    w.ready()
    assert get(w).json() == {"open": None, "presence": "ready", "reason": None}
    assert get(w, "nobody").json() == {"open": None, "presence": None, "reason": None}  # same shape: no oracle on who exists


def test_the_away_reason_comes_back_with_the_presence(w):
    w.ready()
    assert w.c.put("/staff/presence", json={"state": "not_ready", "reason": "meal"}, headers=w.h()).status_code == 200
    assert get(w).json() == {"open": None, "presence": "not_ready", "reason": "meal"}


def test_offered_or_queued_is_not_open_for_the_desk(w):
    w.offer()
    assert get(w).json()["open"] is None


def test_connecting_voice_returns_a_fresh_token_and_ws_url(w, monkeypatch):
    monkeypatch.setenv("LIVEKIT_WS_URL", "ws://call.example.test:9980")
    eid = accept(w)
    b = get(w).json()
    o = b["open"]
    assert set(o) >= {"eid", "call_id", "state", "kind", "room", "identity", "token", "ws_url", "history", "history_dropped"}
    assert (o["eid"], o["call_id"], o["state"], o["kind"]) == (eid, CALL, "connecting", "voice")
    assert o["room"] == f"call-{CALL}" and o["identity"] == "agent-human-ann" and o["ws_url"] == "ws://call.example.test:9980"
    d = jwt.decode(o["token"], options={"verify_signature": False})
    assert d["sub"] == "agent-human-ann" and d["video"]["room"] == f"call-{CALL}" and d["exp"] - d["nbf"] <= 60
    assert b["presence"] == "reserved"
    assert get(w).json()["open"]["token"] != "" and w.app.state.escalation.store.get(eid).state == "connecting"  # a read moves nothing


def test_reconnect_mints_no_second_owner(w):
    eid = accept(w)
    get(w), get(w)
    e = w.app.state.escalation.store.get(eid)
    assert e.owner == "ann" and w.app.state.escalation.store.open_escalation_of(CALL).eid == eid
    assert w.app.state.escalation.hooks.tokens == {}  # nothing left in the mint cache


def test_live_voice_returns_a_token(w):
    eid = accept(w)
    w.app.state.escalation.track_seen(CALL)
    o = get(w).json()["open"]
    assert o["state"] == "live" and o["token"]


def test_chat_live_returns_masked_history_and_no_token(tmp_path, monkeypatch):
    w, cid, eid, eng = chat_accepted(tmp_path, monkeypatch)
    o = get(w).json()["open"]
    assert (o["eid"], o["state"], o["kind"], o["token"]) == (eid, "live", "chat", None)
    assert o["history"] and "4111" not in json.dumps(o)
    w.app.state.calls[cid]["transcript"] = [  # stored raw, past the write-time mask: the read masks it again
        {"seq": 0, "at": "2025-01-01T00:00:00Z", "who": "caller", "text": "my card is 4111 1111 1111 1111", "final": True}]
    t = json.dumps(get(w).json())
    assert "4111" not in t and "withheld" in t


def test_wrap_up_returns_the_returned_escalation_without_a_token(w):
    eid = accept(w)
    eng = w.app.state.escalation
    eng.track_seen(CALL)
    assert w.c.post(f"/staff/escalations/{eid}/hand_back", headers=w.h()).status_code == 200
    b = get(w).json()
    assert b["presence"] == "wrap_up"
    assert {k: b["open"][k] for k in ("eid", "call_id", "state")} == {"eid": eid, "call_id": CALL, "state": "wrap_up"}
    assert b["open"]["token"] is None and b["open"]["ws_url"] is None
    assert w.c.post("/staff/wrapup", json={"disposition": "resolved"}, headers=w.h()).status_code == 200
    assert get(w).json()["open"] is None  # wrap-up saved: nothing to restore


def test_wrap_up_after_a_transfer_says_transferred_and_names_the_queue(w):
    from tests.test_staff_escalation import _spec_queue
    eid = accept(w)
    eng = w.app.state.escalation
    eng.track_seen(CALL)
    o = get(w).json()["open"]
    assert (o["transferred"], o["transferred_to"]) == (False, None)  # live: not transferred
    _spec_queue(eng)
    w.ready("bob")
    assert w.c.post(f"/staff/escalations/{eid}/transfer", json={"qid": "spec"}, headers=w.h()).status_code == 200
    o = get(w).json()["open"]
    assert (o["eid"], o["state"], o["transferred"], o["transferred_to"]) == (eid, "wrap_up", True, "Specialists")
    assert "transfer_of" not in json.dumps(o)


def _ann_transfers_bob_lives(w):
    from tests.test_staff_escalation import _spec_queue
    eid = accept(w)
    eng = w.app.state.escalation
    eng.track_seen(CALL)
    _spec_queue(eng)
    w.ready("bob")
    assert w.c.post(f"/staff/escalations/{eid}/transfer", json={"qid": "spec"}, headers=w.h()).status_code == 200
    eng.tick()
    new = eng.store.open_escalation_of(CALL).eid
    assert w.c.post(f"/staff/escalations/{new}/accept", headers=w.h("bob")).status_code == 200
    eng.track_seen(CALL)
    assert get(w).json()["open"]["transferred_to"] == "Specialists"
    return eng, new


def test_each_wrap_up_names_only_its_own_hop_along_a_chain(w):
    from tests.test_staff_escalation import _spec_queue
    eng, new = _ann_transfers_bob_lives(w)
    _spec_queue(eng, qid="third", name="Third")
    w.ready("carol")  # ann is in wrap-up: someone ready must staff the target
    assert w.c.post(f"/staff/escalations/{new}/transfer", json={"qid": "third"}, headers=w.h("bob")).status_code == 200
    assert get(w).json()["open"]["transferred_to"] is None  # ann never chose Third
    assert (get(w, "bob").json()["open"]["transferred"], get(w, "bob").json()["open"]["transferred_to"]) == (True, "Third")


def test_a_fresh_escalation_after_the_receiver_hands_back_is_not_the_first_persons_hop(w):
    eng, new = _ann_transfers_bob_lives(w)
    assert w.c.post(f"/staff/escalations/{new}/hand_back", headers=w.h("bob")).status_code == 200
    eng.trigger(CALL, "front_door", "caller_request", "asked_for_person")  # the AI raises a new one
    assert eng.store.open_escalation_of(CALL) is not None
    assert get(w).json()["open"]["transferred_to"] is None


def test_wrap_up_after_a_hand_back_is_not_transferred(w):
    eid = accept(w)
    eng = w.app.state.escalation
    eng.track_seen(CALL)
    assert w.c.post(f"/staff/escalations/{eid}/hand_back", headers=w.h()).status_code == 200
    o = get(w).json()["open"]
    assert (o["transferred"], o["transferred_to"]) == (False, None)


def test_ended_escalation_returns_no_token(w):
    eid = accept(w)
    eng = w.app.state.escalation
    eng.track_seen(CALL)
    eng.call_ended(CALL)
    assert eng.store.get(eid).state == "closed"
    o = get(w).json()["open"]  # the agent is in wrap-up: restore that, with no way back into the room
    assert o["state"] == "wrap_up" and o["token"] is None and o["ws_url"] is None


def test_another_agent_never_sees_it(w):
    eid = accept(w, "ann")
    w.ready("bob")
    t = get(w, "bob").text
    assert get(w, "bob").json()["open"] is None
    assert eid not in t and CALL not in t and "token" not in t.replace('"open"', "")
    assert get(w, "ann").json()["open"]["eid"] == eid


def test_other_agent_accepting_leaves_each_with_their_own(w):
    a = accept(w, "ann")
    w.ready("bob")
    w.app.state.escalation.trigger("d" * 32, "front_door", "caller_request", "asked_for_person")
    w.app.state.escalation.tick()
    offers = w.c.get("/staff/escalations/offers", headers=w.h("bob")).json()["offers"]
    assert offers and w.c.post(f"/staff/escalations/{offers[0]['eid']}/accept", headers=w.h("bob")).status_code == 200
    assert get(w, "ann").json()["open"]["eid"] == a and get(w, "bob").json()["open"]["call_id"] == "d" * 32


def test_staff_token_and_user_required(w):
    accept(w)
    assert get(w, token="wrong" * 8).status_code == 403
    assert w.c.get(MINE, headers={}).status_code == 403
    err(w.c.get(MINE, headers={"X-Staff-Token": STAFF}), 400, "bad_request")
    err(w.c.get(MINE, headers={"X-Staff-Token": STAFF, "X-Staff-User": "caller-x"}), 400, "bad_request")


def test_the_token_is_not_logged_and_the_rows_carry_no_text(w):
    eid = accept(w)
    tok = get(w).json()["open"]["token"]
    rows = w.audit_path.read_text()
    assert tok not in rows and "4111" not in rows
    mine = [r for r in w.rows() if r.get("action") == "staff.escalation_mine"]
    assert mine and all(r["resource"] == f"esc:{eid}" for r in mine) and {r["outcome"] for r in mine} == {"ok"}


def test_a_wrap_up_agent_never_gets_another_agents_returned_escalation(w):
    eid = accept(w, "ann")
    w.app.state.escalation.track_seen(CALL)
    assert w.c.post(f"/staff/escalations/{eid}/hand_back", headers=w.h("ann")).status_code == 200  # ann's is now returned
    w.ready("bob")
    store = w.app.state.escalation.store
    store.put_presence(replace(store.presence("bob"), state="wrap_up"))
    b = get(w, "bob")
    assert b.json() == {"open": None, "presence": "wrap_up", "reason": None} and eid not in b.text and CALL not in b.text


def test_a_mint_failure_is_503_media_unavailable_not_a_bare_500(w, monkeypatch):
    accept(w)
    def boom(call_id, user):
        from synapse.escalation.engine import MediaUnavailable
        raise MediaUnavailable("x")
    monkeypatch.setattr(w.app.state.escalation.hooks, "mint_token", boom)
    err(get(w), 503, "media_unavailable")
