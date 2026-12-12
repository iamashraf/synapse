"""GET /staff/monitor: the supervisor wall's one read (presence, queues, waiting callers, alerts)."""
import asyncio
import re

from synapse.callstate import pgconn, staff_monitor
from synapse.console.monitor_api import AlertView

from test_staff_escalation import CALL, World, err, w  # noqa: F401 (w is the fixture)
from test_watcher import FakeLister

CALL2 = "d" * 31 + "7"


def mon(w):
    r = w.c.get("/staff/monitor", headers=w.h())
    assert r.status_code == 200, r.text
    return r.json()


def queue_one(w, call=CALL, reason="asked_for_person", trigger="caller_request"):
    eng = w.app.state.escalation
    w.c.put("/staff/presence", json={"state": "not_ready", "reason": "break"}, headers=w.h("agent-0005"))  # signed in, nobody free: it queues
    eng.trigger(call, "front_door", trigger, reason)
    return eng.store.open_escalation_of(call)


def test_needs_the_staff_token(w):
    assert w.c.get("/staff/monitor", headers={"X-Staff-Token": "wrong" * 8}).status_code in (401, 403)


def test_members_map_presence_and_go_offline_on_a_stale_heartbeat(w):
    w.ready("agent-0001")
    m = {x["id"]: x for x in mon(w)["members"]}
    assert m["agent-0001"]["presence"] == "ready" and m["agent-0001"]["name"] == "Ann" and m["agent-0001"]["call_id"] is None
    w.t += 100  # past the 45 s heartbeat window
    assert {x["id"]: x["presence"] for x in mon(w)["members"]}["agent-0001"] == "offline"


def test_an_offer_reads_as_on_call_with_its_call(w):
    w.offer("agent-0001")
    m = {x["id"]: x for x in mon(w)["members"]}
    assert (m["agent-0001"]["presence"], m["agent-0001"]["call_id"]) == ("on_call", CALL)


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
    assert [a for a in mon(w)["alerts"] if a["kind"] == "long_wait"] == []
    w.t += e.snapshot.sl_target_s + 5
    a = [x for x in mon(w)["alerts"] if x["kind"] == "long_wait"]
    assert [(x["kind"], x["id"], x["detail_code"]) for x in a] == [("long_wait", staff_monitor._id(e.eid, "wait"), "waited_for_person")]
    assert a[0]["waited_seconds"] == e.snapshot.sl_target_s + 5 and a[0]["call_id"] == CALL


def test_guard_lock_alert_is_immediate_and_clears_when_the_call_leaves_the_queue(w):
    e = queue_one(w, CALL2, "account_locked", "account_locked")
    a = [x for x in mon(w)["alerts"] if x["kind"] != "nobody_ready"]
    assert [(x["kind"], x["detail_code"], x["waited_seconds"]) for x in a] == [("guard_lock", "policy_block", None)]
    w.app.state.escalation.cancel(CALL2)
    assert mon(w)["alerts"] == [] and e.eid


def test_alerts_are_capped_at_50_newest_first(w):
    for i in range(52):
        queue_one(w, f"{i:032x}", "account_locked", "account_locked")
        w.t += 1
    out = mon(w)
    calls = [a for a in out["alerts"] if a["call_id"]]
    assert len(calls) == 50 and out["truncated"] is True
    assert calls[0]["raised_at"] >= calls[-1]["raised_at"]
    # 52 callers in one queue is a backlog: the service alert comes first and is never cut by the call cap
    assert [a["kind"] for a in out["alerts"] if not a["call_id"]] == ["queue_backlog"] and out["alerts"][0]["kind"] == "queue_backlog"


# ---- the team tiles' windows (CC-13) ----------------------------------------------------------------------
from dataclasses import replace  # noqa: E402

from synapse.escalation.store import EscalationStore  # noqa: E402

DAY = 2_000_000_000.0 - 2_000_000_000.0 % 86400  # UTC midnight before the World's clock


def esc(w, n, **kw):
    """One escalation row with its times set by hand: queued `ago` seconds before now, and the rest relative to that."""
    store = w.app.state.escalation.store
    base = store.open_escalation_of(CALL)
    if base is None:
        base = queue_one(w)
        with w.app.state.lock, w.app.state.escalation.store.tx():
            store.put(replace(base, state="returned", queued_at=0.0))  # the template row itself lies outside every window
    q = w.t - kw.pop("ago")
    at = {k: (None if v is None else q + v) for k, v in kw.items() if k in ("accepted", "live", "ended")}
    return replace(base, eid=f"e{n}", call_id=f"{n:032x}", state=kw.get("state", "closed"), queued_at=q,
                   accepted_at=at.get("accepted"), live_at=at.get("live"), ended_at=at.get("ended"))


def test_windows_are_null_when_nothing_was_offered(w):
    m = mon(w)["metrics"]
    assert m["hour"] is None and m["today"] is None  # an empty window is no data, never zeros


def test_windows_count_service_level_speed_handle_time_and_returns(w):
    w.t = DAY + 10 * 3600  # 10:00 UTC
    rows = [esc(w, 1, ago=7200, accepted=10, live=12, ended=112),          # today, answered in target (30 s), 100 s live
            esc(w, 2, ago=10800, accepted=50, live=52, ended=352),         # today, answered late, 300 s live
            esc(w, 3, ago=300, state="returned"),                          # this hour, timed out: returned unanswered
            esc(w, 4, ago=120, accepted=20, live=21, state="live"),        # this hour, live now, in target
            esc(w, 5, ago=60, state="queued"),                             # this hour, still waiting, past target: a miss
            esc(w, 6, ago=25, state="queued"),                             # this hour, waiting, under target: not counted yet
            esc(w, 7, ago=11 * 3600)]                                      # yesterday: in neither window
    with w.app.state.lock, w.app.state.escalation.store.tx():
        for r in rows:
            w.app.state.escalation.store.put(r)
    hour, today = mon(w)["metrics"]["hour"], mon(w)["metrics"]["today"]
    assert hour["service_level"] == round(1 / 3, 4) and hour["asa_seconds"] == 20  # rows 3, 4, 5; only 4 answered
    assert today["service_level"] == 0.4 and today["asa_seconds"] == 27  # rows 1..5: 1 and 4 in target; ASA (10+50+20)/3
    assert today["handle_seconds"] == 200 and hour["handle_seconds"] is None  # ended live time only; a today-only measure
    assert today["returned_to_ai"] == 1 and hour["returned_to_ai"] is None
    for win in (hour, today):
        assert win["escalation_rate"] is None and win["containment_rate"] is None and win["consults"] is None


def test_a_window_with_offers_but_no_answer_has_no_speed(w):
    w.t += 7200
    row = esc(w, 8, ago=100, state="returned")  # before the lock: esc may call a route, which takes it on a worker thread
    with w.app.state.lock, w.app.state.escalation.store.tx():
        w.app.state.escalation.store.put(row)
    hour = mon(w)["metrics"]["hour"]
    assert hour["service_level"] == 0.0 and hour["asa_seconds"] is None  # 0 of 1 is a real 0; no answer is no ASA


def test_the_window_read_is_bounded_by_time(w):
    store = w.app.state.escalation.store
    query = "SELECT * FROM escalations WHERE queued_at >= 0"
    if pgconn.dialect(store.conn) == "postgres":
        store.conn.execute("SET enable_seqscan = off")  # an empty table is scanned whole: ask whether the index can serve it
        plan = " ".join(r[0] for r in store.conn.execute("EXPLAIN " + query))
    else:
        plan = " ".join(str(r[3]) for r in store.conn.execute("EXPLAIN QUERY PLAN " + query))
    assert "esc_queued_at" in plan and isinstance(store, EscalationStore)


def test_call_starts_that_get_no_agent_raise_one_service_alert_and_a_working_start_resolves_it(tmp_path, monkeypatch):
    """The 2026-11-30 incident: job processes never started, every customer start answered 503, and no alert was raised."""
    lister = FakeLister()
    w = World(tmp_path, monkeypatch, lister=lister, watch=False, dispatch_sleep=lambda s: None)
    works = w.lk.dispatch

    def down(*a):
        raise RuntimeError("no agent takes the job")
    w.lk.dispatch = down
    for _ in range(3):
        assert w.c.post("/calls").status_code == 502  # the call row is gone: no call alert can carry this
    out = mon(w)
    a = out["alerts"]
    assert [(x["kind"], x["detail_code"], x["call_id"], x["caller_label"], x["line"]) for x in a] == [
        ("agent_unavailable", "dispatch_failing", None, None, None)]
    AlertView.model_validate({"alerts": a, "truncated": out["truncated"], "server_time": out["server_time"]})  # the console takes it
    w.lk.dispatch = works
    cid = w.c.post("/calls").json()["call_id"]
    lister.set(cid)
    asyncio.run(w.app.state.watcher.tick())
    assert mon(w)["alerts"] == a  # recovered, held for the clear time: still one alert
    w.t += 60
    assert mon(w)["alerts"] == []



# ---- nobody ready, abandoned calls, unstaffed counts -------------------------------------------------------
def kinds(out):
    return [a["kind"] for a in out["alerts"]]


def test_nobody_ready_alert_names_the_queue_links_the_oldest_call_and_clears_when_someone_is_ready(w):
    e = queue_one(w)  # zed is signed in but not ready
    w.t += 7
    a = [x for x in mon(w)["alerts"] if x["kind"] == "nobody_ready"]
    assert len(a) == 1 and a[0]["call_id"] == CALL and a[0]["detail_code"] == "everyone_not_ready"
    assert a[0]["queue"] == next(q["name"] for q in mon(w)["queues"] if q["waiting"] == 1) and a[0]["waited_seconds"] == 7
    assert a[0]["id"] == staff_monitor._id(e.qid, "nobody_ready") and not re.search(r"\d{3}", a[0]["caller_label"])
    w.c.put("/staff/presence", json={"state": "ready"}, headers=w.h("agent-0005"))
    assert "nobody_ready" not in kinds(mon(w))


def test_nobody_ready_says_when_everyone_is_on_a_call(w):
    w.offer("agent-0001")  # ann is ringing for the first call
    w.app.state.escalation.trigger(CALL2, "front_door", "caller_request", "asked_for_person")
    w.app.state.escalation.tick()
    a = [x for x in mon(w)["alerts"] if x["kind"] == "nobody_ready"]
    assert [(x["call_id"], x["detail_code"]) for x in a] == [(CALL2, "everyone_busy")]


def test_a_caller_who_leaves_the_queue_is_abandoned_with_wait_and_queue_for_an_hour(w):
    e = queue_one(w)
    w.t += 12
    w.app.state.escalation.call_ended(CALL)
    out = mon(w)
    a = [x for x in out["alerts"] if x["kind"] == "call_abandoned"]
    assert len(a) == 1 and a[0]["call_id"] == CALL and a[0]["waited_seconds"] == 12 and a[0]["queue"]
    assert out["abandoned"] == [{"id": staff_monitor._id(e.eid, "abandoned"), "call_id": CALL, "caller_label": a[0]["caller_label"],
                                 "queue_name": a[0]["queue"], "waited_seconds": 12, "at": a[0]["raised_at"]}]
    assert "nobody_ready" not in kinds(out)  # nobody waits any more
    w.t += 3601
    out = mon(w)
    assert out["abandoned"] == [] and "call_abandoned" not in kinds(out)


def test_a_call_a_person_answered_is_not_abandoned(w):
    w.offer("agent-0001")
    eid = w.app.state.escalation.store.open_escalation_of(CALL).eid
    assert w.c.post(f"/staff/escalations/{eid}/accept", headers=w.h("agent-0001")).status_code == 200
    w.app.state.escalation.call_ended(CALL)
    assert mon(w)["abandoned"] == []


def test_unstaffed_calls_are_counted_today_by_why(w):
    eng = w.app.state.escalation
    eng.trigger(CALL, "front_door", "caller_request", "asked_for_person")  # nobody signed in at all: held first (R22)
    assert eng.store.open_escalation_of(CALL).state == "queued"
    w.t += eng.hold_s
    eng.tick()
    assert eng.store.open_escalation_of(CALL) is None
    assert mon(w)["unstaffed"] == {"nobody_signed_in": 1, "outside_hours": 0}
    base = [e for e in eng.store.queued_since(0) if e.state == "unstaffed"][0]
    with w.app.state.lock, eng.store.tx():
        eng.store.put(replace(base, eid="e9", call_id=CALL2, snapshot=replace(base.snapshot, hours_open=False)))
    assert mon(w)["unstaffed"] == {"nobody_signed_in": 1, "outside_hours": 1}


def test_a_live_call_whose_tool_result_crossed_its_limit_raises_one_alert_with_the_count_and_agent(w):
    cid = w.c.post("/calls").json()["call_id"]
    call = w.app.state.calls[cid]
    assert not [a for a in mon(w)["alerts"] if a["kind"] == "tool_over_limit"]
    call["over_limit"], call["over_limit_at"] = 2, w.t
    a = [x for x in mon(w)["alerts"] if x["kind"] == "tool_over_limit"]
    assert [(x["call_id"], x["count"], x["detail_code"]) for x in a] == [(cid, 2, "result_over_limit")]
    assert a[0]["agent"] == call["record"].active
    out = mon(w)
    AlertView.model_validate({"alerts": out["alerts"], "truncated": out["truncated"], "server_time": out["server_time"]})
