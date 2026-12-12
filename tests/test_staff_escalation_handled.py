"""GET /staff/escalations/handled: the calling staff user's own handled escalations, newest first, paged (the desk's My calls)."""
import json

import pytest

from tests.test_staff_escalation import World
from tests.test_staff_listen import new_call, sup

HANDLED = "/staff/escalations/handled"


@pytest.fixture
def w(tmp_path, monkeypatch):
    monkeypatch.setenv("LIVEKIT_WS_URL", "ws://lk.test:7880")
    return World(tmp_path, monkeypatch)


def get(w, who="agent-0001", **params):
    return w.c.get(HANDLED, headers=w.h(who), params=params)


def finished(w, disposition="resolved"):
    """A call ann accepted, handed back and wrapped up with `disposition`."""
    cid = new_call(w, human=True)
    w.t += 95
    w.app.state.escalation.hand_back(cid)
    assert w.c.post("/staff/wrapup", json={"disposition": disposition}, headers=w.h()).status_code == 200
    w.t += 5
    return cid


def test_nobody_and_a_new_user_get_the_same_empty_page(w):
    assert get(w).json() == get(w, "agent-0098").json() == {"items": [], "total": 0, "offset": 0, "limit": 20}


def test_a_wrapped_up_call_shows_tail_channel_time_length_disposition_and_no_customer_text(w):
    cid = finished(w)
    with w.app.state.store.tx():
        w.app.state.escalation.store.conn.execute("UPDATE calls SET flow=? WHERE id=?", (json.dumps({"line": "lost_card_line"}), cid))
    body = get(w).json()
    assert body["total"] == 1
    item = body["items"][0]
    assert item == {"call": cid[-4:], "channel": "voice", "line": "lost_card_line", "at": item["at"], "seconds": 95, "state": "ended",
                    "disposition": "resolved", "taken_over": False, "not_connected": False, "summary": False, "transferred_to": None}
    assert item["at"].endswith("Z") and cid not in json.dumps(body)


def test_only_the_callers_own_rows_whatever_else_is_sent(w):
    finished(w)
    assert get(w, "agent-0003").json()["items"] == []
    assert get(w, "agent-0003", user="agent-0001", owner="agent-0001").json()["items"] == []  # no parameter names another person
    assert w.c.get(HANDLED, headers={"X-Staff-Id": "agent-0001"}).status_code in (401, 403)


def test_a_call_lost_to_a_take_over_is_marked_and_has_no_length(w):
    cid = new_call(w, human=True)
    assert w.c.post(f"/staff/calls/{cid}/take_over", headers=sup(w, "sup-0001", "supervisor"), json={"display_name": "Sue"}).status_code == 200
    mine = get(w).json()["items"]
    assert [(i["call"], i["taken_over"], i["seconds"]) for i in mine] == [(cid[-4:], True, None)]
    theirs = get(w, "sup-0001").json()["items"]
    assert [(i["call"], i["taken_over"], i["state"]) for i in theirs] == [(cid[-4:], False, "live")]
    w.t += 30
    w.app.state.escalation.hand_back(cid)
    assert [(i["taken_over"], i["seconds"]) for i in get(w).json()["items"]] == [(True, None)]  # the ended row's length is not ann's
    assert isinstance(get(w, "sup-0001").json()["items"][0]["seconds"], int)


def test_an_unknown_outcome_is_never_shown_as_a_disposition(w):
    cid = finished(w)
    store = w.app.state.escalation.store
    with store.tx():
        store.conn.execute("UPDATE escalations SET outcome='free text 4111 1111 1111 1111' WHERE call_id=?", (cid,))
    assert get(w).json()["items"][0]["disposition"] is None


def test_newest_first_and_paged(w, monkeypatch):
    from synapse.callstate import staff_escalation
    assert get(w).json()["limit"] == 20
    monkeypatch.setattr(staff_escalation, "HANDLED_PAGE", 2)  # three calls make two pages
    cids = [finished(w) for _ in range(3)]
    first, second = get(w).json(), get(w, offset=2).json()
    assert first["total"] == 3 and len(first["items"]) == 2 and (second["offset"], len(second["items"])) == (2, 1)
    assert [i["call"] for i in first["items"] + second["items"]] == [c[-4:] for c in reversed(cids)]
    for bad in ("-1", "10001", "x"):
        assert get(w, offset=bad).status_code == 422


def test_a_transfer_names_the_queue_only_for_the_person_who_transferred(w):
    from tests.test_staff_escalation import _spec_queue
    cid = new_call(w, human=True)
    eng = w.app.state.escalation
    _spec_queue(eng)
    w.ready("agent-0002")
    eid = eng.store.open_escalation_of(cid).eid
    assert w.c.post(f"/staff/escalations/{eid}/transfer", json={"qid": "spec"}, headers=w.h()).status_code == 200
    assert w.c.post("/staff/wrapup", json={"disposition": "transferred"}, headers=w.h()).status_code == 200
    [row] = get(w).json()["items"]
    assert (row["disposition"], row["transferred_to"], row["taken_over"]) == ("transferred", "Specialists", False)
    assert all(i["transferred_to"] is None for i in get(w, "agent-0002").json()["items"])


def test_a_call_taken_over_and_then_transferred_names_the_queue_only_to_the_taker(w):
    from tests.test_staff_escalation import _spec_queue
    cid = new_call(w, human=True)
    eng = w.app.state.escalation
    _spec_queue(eng)
    w.ready("agent-0002")
    assert w.c.post(f"/staff/calls/{cid}/take_over", headers=sup(w, "sup-0001", "supervisor"), json={"display_name": "Sue"}).status_code == 200
    eid = eng.store.open_escalation_of(cid).eid
    assert w.c.post(f"/staff/escalations/{eid}/transfer", json={"qid": "spec"}, headers=w.h("sup-0001")).status_code == 200
    assert [(i["taken_over"], i["transferred_to"]) for i in get(w).json()["items"]] == [(True, None)]
    assert [i["transferred_to"] for i in get(w, "sup-0001").json()["items"]] == ["Specialists"]


def test_summary_says_whether_one_went_with_the_offer_never_its_text(w):
    eid = w.offer()  # the offer carries a summary with a card number in it
    assert w.c.post(f"/staff/escalations/{eid}/accept", headers=w.h()).status_code == 200
    body = get(w).json()
    assert body["items"][0]["summary"] is True and "4111" not in json.dumps(body)


def test_an_accept_whose_connect_ran_out_is_not_connected_never_taken_over(w):
    eid = w.offer()
    assert w.c.post(f"/staff/escalations/{eid}/accept", headers=w.h()).status_code == 200
    eng = w.app.state.escalation
    w.t += 600  # the connect deadline lapses with no media: back to the queue
    eng.tick()
    assert eng.store.get(eid).owner != "agent-0001"
    [row] = get(w).json()["items"]
    assert (row["taken_over"], row["not_connected"], row["state"], row["seconds"]) == (False, True, "ended", None)


def test_take_over_is_per_person_a_lapsed_connect_is_not_taken_over_and_the_takers_length_starts_at_the_take_over(w):
    """A accepts, the connect runs out (R9 requeues the same row); B accepts and goes live; a supervisor takes it from B."""
    eng = w.app.state.escalation
    eid = w.offer("agent-0004")
    assert w.c.post(f"/staff/escalations/{eid}/accept", headers=w.h("agent-0004")).status_code == 200
    w.t = eng.store.get(eid).connect_deadline + 1  # the connect runs out, well inside the queue's max wait
    eng.tick()
    assert eng.store.get(eid).state == "queued" and eng.store.presence("agent-0004").state == "not_ready"  # R9: amy is Away, not offered it again
    w.ready("agent-0002")
    eng.tick()
    assert eng.store.get(eid).offered_to == "agent-0002"
    assert w.c.post(f"/staff/escalations/{eid}/accept", headers=w.h("agent-0002")).status_code == 200
    eng.track_seen(eng.store.get(eid).call_id)
    w.t += 100
    assert w.c.post(f"/staff/calls/{eng.store.get(eid).call_id}/take_over", headers=sup(w, "sup-0001", "supervisor"), json={"display_name": "Sue"}).status_code == 200
    w.t += 40
    eng.hand_back(eng.store.get(eid).call_id)
    pick = lambda who: [(i["taken_over"], i["not_connected"], i["seconds"]) for i in get(w, who).json()["items"]]  # noqa: E731
    assert pick("agent-0004") == [(False, True, None)]
    assert pick("agent-0002") == [(True, False, None)]
    assert pick("sup-0001") == [(False, False, 40)]


def test_a_second_take_over_keeps_the_first_person_taken_over(w):
    cid = new_call(w, human=True)
    assert w.c.post(f"/staff/calls/{cid}/take_over", headers=sup(w, "sup-0001", "supervisor"), json={"display_name": "Sue"}).status_code == 200
    with w.app.state.lock, w.app.state.store.tx():
        w.app.state.store.conn.execute("UPDATE hitl_reviews SET lease_until = 0 WHERE kind='takeover'")  # past the first taker's claim lease
    assert w.c.post(f"/staff/calls/{cid}/take_over", headers=sup(w, "agent-0003", "supervisor"), json={"display_name": "Tom"}).status_code == 200
    assert [(i["taken_over"], i["not_connected"]) for i in get(w).json()["items"]] == [(True, False)]
    assert [(i["taken_over"], i["not_connected"]) for i in get(w, "sup-0001").json()["items"]] == [(True, False)]


def test_after_a_take_over_and_a_transfer_the_new_rows_person_is_timed_from_their_own_call(w):
    from tests.test_staff_escalation import _spec_queue
    cid = new_call(w, human=True)
    eng = w.app.state.escalation
    _spec_queue(eng)
    assert w.c.post(f"/staff/calls/{cid}/take_over", headers=sup(w, "sup-0001", "supervisor"), json={"display_name": "Sue"}).status_code == 200
    w.ready("agent-0002")
    old = eng.store.open_escalation_of(cid).eid
    assert w.c.post(f"/staff/escalations/{old}/transfer", json={"qid": "spec"}, headers=w.h("sup-0001")).status_code == 200
    new = eng.store.open_escalation_of(cid)
    assert "taken_over_at" not in (new.attachment or {})  # the marks stay on the row they were made on
    eng.tick()
    assert w.c.post(f"/staff/escalations/{new.eid}/accept", headers=w.h("agent-0002")).status_code == 200
    eng.track_seen(cid)
    w.t += 70
    eng.hand_back(cid)
    assert [(i["taken_over"], i["seconds"]) for i in get(w, "agent-0002").json()["items"]] == [(False, 70)]
