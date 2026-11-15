"""GET /staff/monitor: the supervisor wall's one read (presence, queues, waiting callers, alerts)."""
import re

from synapse.callstate import staff_monitor

from test_staff_escalation import CALL, World, err, w  # noqa: F401 (w is the fixture)

CALL2 = "d" * 31 + "7"


def mon(w):
    r = w.c.get("/staff/monitor", headers=w.h())
    assert r.status_code == 200, r.text
    return r.json()


def queue_one(w, call=CALL, reason="asked_for_person", trigger="caller_request"):
    eng = w.app.state.escalation
    w.c.put("/staff/presence", json={"state": "not_ready", "reason": "break"}, headers=w.h("zed"))  # signed in, nobody free: it queues
    eng.trigger(call, "front_door", trigger, reason)
    return eng.store.open_escalation_of(call)


def test_needs_the_staff_token(w):
    assert w.c.get("/staff/monitor", headers={"X-Staff-Token": "wrong" * 8}).status_code in (401, 403)


def test_members_map_presence_and_go_offline_on_a_stale_heartbeat(w):
    w.ready("ann")
    m = {x["id"]: x for x in mon(w)["members"]}
    assert m["ann"]["presence"] == "ready" and m["ann"]["name"] == "Ann" and m["ann"]["call_id"] is None
    w.t += 100  # past the 45 s heartbeat window
    assert {x["id"]: x["presence"] for x in mon(w)["members"]}["ann"] == "offline"


def test_an_offer_reads_as_on_call_with_its_call(w):
    w.offer("ann")
    m = {x["id"]: x for x in mon(w)["members"]}
    assert (m["ann"]["presence"], m["ann"]["call_id"]) == ("on_call", CALL)


def test_waiting_and_queue_counts_oldest_first_with_a_masked_label(w):
    e = queue_one(w, "1234" * 8)  # all digits: the label must not carry them
    w.t += 20
    out = mon(w)
    row = out["waiting"][0]
    assert row["call_id"] == "1234" * 8 and row["offered_to"] is None and row["reason"] == "asked_for_person"
    assert re.fullmatch(r"Call ref [A-Z]{4}", row["caller_label"]) and not re.search(r"\d{3}", row["caller_label"])
    q = next(x for x in out["queues"] if x["waiting"] == 1)
    assert q["oldest_wait_seconds"] == 20 and q["target_seconds"] > 0 and row["id"] == staff_monitor._id(e.eid, "wait")


def test_long_wait_alert_only_after_the_queue_target(w):
    e = queue_one(w)
    assert mon(w)["alerts"] == []
    w.t += e.snapshot.sl_target_s + 5
    a = mon(w)["alerts"]
    assert [(x["kind"], x["id"], x["detail_code"]) for x in a] == [("long_wait", staff_monitor._id(e.eid, "wait"), "waited_for_person")]
    assert a[0]["waited_seconds"] == e.snapshot.sl_target_s + 5 and a[0]["call_id"] == CALL


def test_guard_lock_alert_is_immediate_and_clears_when_the_call_leaves_the_queue(w):
    e = queue_one(w, CALL2, "account_locked", "account_locked")
    a = mon(w)["alerts"]
    assert [(x["kind"], x["detail_code"], x["waited_seconds"]) for x in a] == [("guard_lock", "policy_block", None)]
    w.app.state.escalation.cancel(CALL2)
    assert mon(w)["alerts"] == [] and e.eid


def test_alerts_are_capped_at_50_newest_first(w):
    for i in range(52):
        queue_one(w, f"{i:032x}", "account_locked", "account_locked")
        w.t += 1
    out = mon(w)
    assert len(out["alerts"]) == 50 and out["truncated"] is True
    assert out["alerts"][0]["raised_at"] >= out["alerts"][-1]["raised_at"]
