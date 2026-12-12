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


def sup(w, user="sup-0001", role="supervisor"):
    return {**w.h(user), "X-Staff-Role": role}


def mon(w, cid, mode, user="sup-0001", role="supervisor", method="post"):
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
    assert c["sub"].startswith("monitor-sup-0001-") and c["exp"] - c["nbf"] <= 60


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
    assert mon(w, cid, "listen", "sup-0011").status_code == 200
    assert mon(w, cid, "listen", "sup-0012").status_code == 200
    err(mon(w, cid, "listen", "sup-0013"), 409, "monitor_busy")
    assert mon(w, cid, "listen", "sup-0011").status_code == 200
    assert mon(w, cid, "listen", "sup-0011", method="delete").status_code == 200
    assert mon(w, cid, "listen", "sup-0013").status_code == 200


def test_start_rate_limit_per_supervisor(w):
    cid = new_call(w)
    for _ in range(staff_listen.START_LIMIT):
        assert mon(w, cid, "listen").status_code == 200
    err(mon(w, cid, "listen"), 429, "rate_limited")
    assert mon(w, cid, "listen", "sup-0014").status_code == 200  # another supervisor has their own budget
    w.t += staff_listen.START_WINDOW + 1
    assert mon(w, cid, "listen").status_code == 200


def aside(w, user="agent-0001"):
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
    assert jwt.decode(a["token"], options={"verify_signature": False})["sub"] == "agent-human-agent-0001"
    assert aside(w, "agent-0002").json() == {"aside": None}  # another person gets nothing
    assert mon(w, cid, "whisper", method="delete").status_code == 200
    assert aside(w).json() == {"aside": None}


def test_a_later_agent_does_not_inherit_a_whisper(w):
    cid = new_call(w, human=True)
    assert mon(w, cid, "whisper").status_code == 200
    eng = w.app.state.escalation
    w.c.post(f"/staff/escalations/{eng.store.open_escalation_of(cid).eid}/hand_back", headers=w.h())
    assert aside(w).json() == {"aside": None}
    w.ready("agent-0002")  # a second person takes the same call
    eng.trigger(cid, "front_door", "caller_request", "asked_for_person")
    eng.tick()
    assert w.c.post(f"/staff/escalations/{eng.store.open_escalation_of(cid).eid}/accept", headers=w.h("agent-0002")).status_code == 200
    eng.track_seen(cid)
    assert eng.store.open_owned_by("agent-0002").state == "live"
    assert aside(w, "agent-0002").json() == {"aside": None}


def test_aside_requires_the_staff_token(w):
    assert w.c.get("/staff/escalations/aside", headers={"X-Staff-Id": "agent-0001"}).status_code == 403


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


def renew(w, cid, user="sup-0001", role="supervisor"):
    return w.c.post(f"/staff/calls/{cid}/monitor/renew", headers=sup(w, user, role))


def listening(w, cid, user="sup-0001", mode="listen"):
    assert mon(w, cid, mode, user).status_code == 200


# revocation and lease: a token only limits joining, the session is ended on the server -----------------------------
def test_stop_removes_the_monitor_from_the_call_room_and_the_aside_room(w):
    cid = new_call(w, human=True)
    listening(w, cid, mode="whisper")
    assert mon(w, cid, "x", method="delete").status_code == 200
    ident = next(i for _, i in w.lk.removed)
    assert ident.startswith("monitor-sup-0001-")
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
    listening(w, cid, "sup-0012")  # the slot of the one that could not be removed still counts
    err(mon(w, cid, "listen", "sup-0013"), 409, "monitor_busy")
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
    listening(w, cid, "sup-0011", "whisper")
    listening(w, cid, "sup-0012")
    w.t += staff_listen.LEASE + 1
    assert aside(w).json() == {"aside": None}  # before any sweep: an expired whisper already issues nothing
    listening(w, cid, "sup-0013")  # start sweeps first: the dead browsers' slots are free
    assert aside(w).json() == {"aside": None}


def test_renew_is_supervisor_only_and_needs_an_entry(w):
    cid = new_call(w)
    err(renew(w, cid, role="admin"), 403, "forbidden")
    err(renew(w, cid), 409, "not_monitorable")
    assert renew(w, cid, user="sup-0030").status_code == 409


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
    w.app.state.escalation.sweep_monitors()
    assert [r for r, _ in w.lk.removed] == [f"call-{cid}"]


def test_a_new_start_by_the_same_supervisor_removes_the_old_session(w):
    cid = new_call(w)
    listening(w, cid)
    first = jwt.decode(mon(w, cid, "listen").json()["listen"], options={"verify_signature": False})["sub"]
    w.app.state.escalation.sweep_monitors()
    assert w.lk.removed and w.lk.removed[0][1].startswith("monitor-sup-0001-") and w.lk.removed[0][1] != first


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


# concurrency, failure handling and the LiveKit call itself ------------------------------------------------------------
import threading
import time as _time


def bare(revoke=None, ended=lambda c: False, clock=None, lister=None, recent=lambda: []):
    t = [1000.0]
    gone = []
    rooms = {}
    def rv(room, ident):
        if revoke:
            revoke(room, ident)
        gone.append((room, ident))
        rooms.get(room, set()).discard(ident)
    def ls(room):
        if lister:
            lister(room)
        return sorted(rooms.get(room, set()))
    m = staff_listen.Monitors("k", "s" * 32, clock or (lambda: t[0]), revoke=rv, ended=ended, list_room=ls, recent=recent)
    m.rooms = rooms
    return m, t, gone


def go(m, staff, cid="c" * 32, mode="listen"):
    return m.start(cid, staff, mode, role="supervisor", live=True, human=None)


def test_concurrent_starts_by_one_supervisor_never_orphan_a_session():
    m, t, gone = bare()
    bar, real = threading.Barrier(2), m.lock

    class Widen:  # a second acquisition inside start (the old registration step) waits for the other thread: the old race window
        def __init__(self): self.n = threading.local()
        def __enter__(self):
            k = getattr(self.n, "k", 0)
            self.n.k = k + 1
            if k == 1:
                try:
                    bar.wait(1)
                except threading.BrokenBarrierError:
                    pass
            real.acquire()
        def __exit__(self, *a):
            real.release()
            self.n.k = 0
    m.lock = Widen()
    out = []
    ts = [threading.Thread(target=lambda: out.append(go(m, "sup-0001"))) for _ in range(2)]
    [x.start() for x in ts]; [x.join() for x in ts]
    minted = {jwt.decode(o["tokens"]["call-" + "c" * 32], options={"verify_signature": False})["sub"] for o in out}
    tracked = {f"monitor-sup-0001-{e['n']}" for e in m.open["c" * 32].values()}
    owed = {p["ident"] for p in m.pending}
    assert len(m.open["c" * 32]) == 1 and minted == tracked | owed and len(tracked) == 1  # every other session is owed a removal


def test_the_monitor_cap_holds_under_concurrent_starts():
    m, t, gone = bare()
    res = []
    def run(i):
        try:
            go(m, f"sup-{i:04d}")
            res.append("ok")
        except staff_listen.Denied as d:
            res.append(d.code)
    ts = [threading.Thread(target=run, args=(i,)) for i in range(5)]
    [x.start() for x in ts]; [x.join() for x in ts]
    assert res.count("ok") == staff_listen.MAX_MONITORS and len(m.open["c" * 32]) == staff_listen.MAX_MONITORS


def test_a_failed_sweep_removal_keeps_the_entry_and_the_next_sweep_retries():
    state = {"fail": True}
    def rv(room, ident):
        if state["fail"]:
            raise RuntimeError("down")
    m, t, gone = bare(rv)
    go(m, "sup-0001")
    t[0] += staff_listen.LEASE + 1
    m.sweep()
    assert m.open["c" * 32]["sup-0001"] and gone == []  # kept: the participant may still be in the room
    state["fail"] = False
    m.sweep()
    assert m.open["c" * 32]["sup-0001"]  # backoff: not retried in the same second
    t[0] += 40
    m.sweep()
    assert "c" * 32 not in m.open and [r for r, _ in gone] == ["call-" + "c" * 32]


def test_one_failing_entry_does_not_block_the_others_and_a_pass_is_budgeted():
    def rv(room, ident):
        if "sup-0066" in ident:
            raise RuntimeError("down")
    m, t, gone = bare(rv)
    go(m, "sup-0066", "a" * 32)
    go(m, "sup-0067", "b" * 32)
    t[0] += staff_listen.LEASE + 1
    m.sweep()
    assert [r for r, _ in gone] == ["call-" + "b" * 32] and "a" * 32 in m.open
    calls = []
    m2, t2, _ = bare(lambda r, i: calls.append(i) or (_ for _ in ()).throw(RuntimeError("down")))
    for i in range(10):
        go(m2, f"sup-{i + 100:04d}", f"{i:032d}")
    t2[0] += staff_listen.LEASE + 1
    m2.sweep()
    assert len(calls) == staff_listen.BUDGET


def test_a_sweep_never_raises_even_when_the_call_lookup_does():
    def boom(c):
        raise OSError("store")
    m, t, gone = bare(ended=boom)
    go(m, "sup-0001")
    m.sweep()  # an unreadable call is treated as over: the monitor is removed, and nothing escapes
    assert [r for r, _ in gone] == ["call-" + "c" * 32]


def test_a_failed_stop_is_not_renewable_and_is_retried_by_the_next_sweep(w):
    cid = new_call(w)
    listening(w, cid)
    w.lk.fail = True
    err(mon(w, cid, "x", method="delete"), 503, "unavailable")
    w.lk.fail = False
    err(renew(w, cid), 409, "not_monitorable")
    w.app.state.escalation.sweep_monitors()
    assert [r for r, _ in w.lk.removed] == [f"call-{cid}"]


def test_a_stopping_whisper_issues_no_aside_token(w):
    cid = new_call(w, human=True)
    listening(w, cid, mode="whisper")
    w.lk.fail = True
    mon(w, cid, "x", method="delete")
    assert aside(w).json() == {"aside": None}


class FakeLK:
    def __init__(self, err=None):
        self.err, self.calls = err, []
        self.room = self

    async def remove_participant(self, req):
        self.calls.append((req.room, req.identity))
        if self.err:
            raise self.err


def dispatcher_with(lk):
    import asyncio
    from synapse.callstate.app import LiveKitDispatcher
    d = LiveKitDispatcher.__new__(LiveKitDispatcher)
    d._run = lambda use: asyncio.run(use(lk))
    return d


def test_remove_participant_sends_the_room_and_identity():
    lk = FakeLK()
    dispatcher_with(lk).remove_participant("call-x", "monitor-sup-0001-3")
    assert lk.calls == [("call-x", "monitor-sup-0001-3")]


def test_remove_participant_treats_only_not_found_as_success():
    from livekit import api
    dispatcher_with(FakeLK(api.TwirpError("not_found", "no such room", status=404))).remove_participant("r", "i")
    for code in ("unauthenticated", "permission_denied", "internal", "unavailable"):
        with pytest.raises(api.TwirpError):
            dispatcher_with(FakeLK(api.TwirpError(code, "x", status=500))).remove_participant("r", "i")
    with pytest.raises(RuntimeError):
        dispatcher_with(FakeLK(RuntimeError("boom"))).remove_participant("r", "i")


def test_the_owed_removals_are_bounded(monkeypatch):
    monkeypatch.setattr(staff_listen, "MAX_PENDING", 1)
    m, t, gone = bare()
    go(m, "sup-0001")
    go(m, "sup-0001")  # replaces the first: one removal owed
    with pytest.raises(staff_listen.Denied) as d:
        go(m, "sup-0001")
    assert d.value.code == "unavailable"


def test_a_lapsed_monitor_deleted_by_another_supervisors_start_is_still_removed():
    m, t, gone = bare()
    go(m, "sup-0021")
    first = f"monitor-sup-0021-{m.open['c' * 32]['sup-0021']['n']}"
    t[0] += staff_listen.LEASE + 1
    go(m, "sup-0022")  # a's slot is freed here ...
    m.sweep()  # ... and the removal it owes happens
    assert ("call-" + "c" * 32, first) in gone


def test_the_sweep_runs_even_when_the_escalation_tick_always_fails(w):
    import threading
    from synapse.callstate import staff_escalation as se
    hit, eng = threading.Event(), w.app.state.escalation
    eng.sweep_monitors = hit.set
    def bad():
        raise RuntimeError("tick")
    eng.tick = bad
    stop = se.start_ticker(eng, interval=0.01)
    try:
        assert hit.wait(3)
    finally:
        stop()


def test_sessions_that_could_not_be_removed_still_count_against_the_cap():
    def rv(room, ident):
        raise RuntimeError("down")
    m, t, gone = bare(rv)
    go(m, "sup-0021")
    go(m, "sup-0022")
    t[0] += staff_listen.LEASE + 1
    go(m, "sup-0023")  # a and b lapse: their slots free, removal owed
    m.sweep()  # fails: both are still in the room
    for who in ("sup-0024", "sup-0025"):
        with pytest.raises(staff_listen.Denied) as d:
            go(m, who)
        assert d.value.code == "monitor_busy"
    with pytest.raises(staff_listen.Denied):
        go(m, "sup-0023")  # nor can the registered one pile another session on top while removals are failing


def test_a_supervisor_cannot_pile_up_sessions_by_restarting_during_an_outage():
    def rv(room, ident):
        raise RuntimeError("down")
    m, t, gone = bare(rv)
    outcomes = []
    for _ in range(6):
        try:
            go(m, "sup-0001")
            outcomes.append("ok")
        except staff_listen.Denied as d:
            outcomes.append(d.code)
        t[0] += 3
        m.sweep()
    assert outcomes.count("ok") <= 3 and "monitor_busy" in outcomes


def test_both_rooms_are_tried_when_the_first_removal_fails():
    seen = []
    def rv(room, ident):
        seen.append(room)
        if not room.endswith("-aside"):
            raise RuntimeError("down")
    m, t, gone = bare(rv)
    m.start("c" * 32, "sup-0001", "whisper", role="supervisor", live=True, human="agent-0001")
    with pytest.raises(staff_listen.Denied):
        m.stop("c" * 32, "sup-0001")
    assert seen == ["call-" + "c" * 32, "call-" + "c" * 32 + "-aside"]


# the rejoin watch: a removed participant comes back with its join or reconnect token ----------------------------------
C = "c" * 32
CALLROOM, ASIDE = "call-" + C, "call-" + C + "-aside"


def joined(m, room, ident):
    m.rooms.setdefault(room, set()).add(ident)


def ident_of(m, staff="sup-0001"):
    return f"monitor-{staff}-{m.open[C][staff]['n']}"


def test_a_participant_that_rejoins_after_a_stop_is_removed_within_one_poll():
    m, t, gone = bare()
    go(m, "sup-0001")
    me = ident_of(m)
    joined(m, CALLROOM, me)
    m.stop(C, "sup-0001")
    gone.clear()
    for later in (4, 72, 700):  # the join token, the reconnect token, and past the old 660 s mark
        t[0] = 1000.0 + later
        joined(m, CALLROOM, me)
        m.sweep()
        assert (CALLROOM, me) in gone and me not in m.rooms[CALLROOM], later
        gone.clear()


def test_the_rejoin_is_removed_in_the_aside_room_too():
    m, t, gone = bare()
    m.start(C, "sup-0001", "whisper", role="supervisor", live=True, human="agent-0001")
    me = ident_of(m)
    m.stop(C, "sup-0001")
    t[0] += 30
    joined(m, ASIDE, me)
    m.sweep()
    assert (ASIDE, me) in gone


def test_a_live_registered_monitor_is_left_alone_and_a_stranger_monitor_identity_is_removed():
    m, t, gone = bare()
    go(m, "sup-0001")
    me = ident_of(m)
    for room, ident in ((CALLROOM, me), (CALLROOM, "monitor-ghost-1"), (CALLROOM, "agent-human-agent-0001"), (CALLROOM, "caller-" + C), (ASIDE, me)):
        joined(m, room, ident)
    m.sweep()
    assert sorted(gone) == sorted([(CALLROOM, "monitor-ghost-1"), (ASIDE, me)])  # a listener has no business in the aside room


def test_a_whisper_monitor_keeps_its_aside_seat():
    m, t, gone = bare()
    m.start(C, "sup-0001", "whisper", role="supervisor", live=True, human="agent-0001")
    me = ident_of(m)
    joined(m, CALLROOM, me)
    joined(m, ASIDE, me)
    m.sweep()
    assert gone == []


def test_polls_are_spaced_by_the_interval():
    calls = []
    m, t, gone = bare(lister=lambda room: calls.append(room))
    go(m, "sup-0001")
    m.sweep()
    n = len(calls)
    m.sweep()
    assert len(calls) == n
    t[0] += staff_listen.POLL
    m.sweep()
    assert len(calls) > n


def test_the_watch_outlasts_the_reconnect_token_chain_and_is_then_dropped():
    assert staff_listen.WATCH >= 15 * 60  # the measured chain is about 12.1 minutes
    m, t, gone = bare()
    go(m, "sup-0001")
    m.stop(C, "sup-0001")
    for _ in range(200):  # polls every POLL seconds until the deadline
        t[0] += staff_listen.POLL
        m.sweep()
        if C not in m.watch:
            break
    assert C not in m.watch and t[0] - 1000.0 >= staff_listen.WATCH  # bounded, and only after the deadline
    gone.clear()
    joined(m, CALLROOM, "monitor-late-1")
    m.sweep()
    assert gone == []  # past the deadline nothing is looked at any more


def test_a_failing_list_or_removal_keeps_the_watch_past_its_deadline():
    state = {"list": True, "rm": False}
    def lister(room):
        if state["list"]:
            raise RuntimeError("down")
    def rv(room, ident):
        if state["rm"]:
            raise RuntimeError("down")
    m, t, gone = bare(rv, lister=lister)
    go(m, "sup-0001")
    m.stop(C, "sup-0001")
    t[0] += staff_listen.WATCH + 10
    m.sweep()
    assert C in m.watch  # the list failed: nothing was checked, so it is still enforced
    state["list"], state["rm"] = False, True
    joined(m, CALLROOM, "monitor-sup-0001-1")
    t[0] += staff_listen.POLL
    m.sweep()
    assert C in m.watch and "monitor-sup-0001-1" in m.rooms[CALLROOM]  # removal failed: kept
    state["rm"] = False
    t[0] += staff_listen.POLL
    m.sweep()
    assert "monitor-sup-0001-1" not in m.rooms[CALLROOM]


def test_the_watch_survives_the_end_of_the_call_and_its_entry():
    ended = {"v": False}
    m, t, gone = bare(ended=lambda c: ended["v"])
    go(m, "sup-0001")
    me = ident_of(m)
    ended["v"] = True
    m.sweep()
    assert C not in m.open and C in m.watch
    t[0] += 100
    joined(m, CALLROOM, me)
    m.sweep()
    assert (CALLROOM, me) in gone


def test_a_lapsed_monitor_that_returns_is_removed():
    m, t, gone = bare()
    go(m, "sup-0001")
    me = ident_of(m)
    t[0] += staff_listen.LEASE + 1
    m.sweep()
    joined(m, CALLROOM, me)
    t[0] += staff_listen.POLL
    m.sweep()
    assert gone.count((CALLROOM, me)) >= 1 and me not in m.rooms[CALLROOM]


def test_the_number_of_watched_calls_is_bounded(monkeypatch):
    monkeypatch.setattr(staff_listen, "MAX_WATCH", 1)
    m, t, gone = bare()
    go(m, "sup-0021", "a" * 32)
    with pytest.raises(staff_listen.Denied) as d:
        go(m, "sup-0022", "b" * 32)
    assert d.value.code == "unavailable"


def test_identities_do_not_repeat_after_a_restart():
    a, ta, _ = bare(clock=lambda: 1000.0)
    b, tb, _ = bare(clock=lambda: 1060.0)  # call-state restarted a minute later
    go(a, "sup-0001")
    go(b, "sup-0001")
    assert a.open[C]["sup-0001"]["n"] != b.open[C]["sup-0001"]["n"]


def test_the_dispatcher_lists_participants_and_treats_a_missing_room_as_empty():
    from livekit import api
    class P:
        def __init__(self, i): self.identity = i
    class R:
        participants = [P("monitor-sup-0001-1"), P("caller-x")]
    class LK:
        def __init__(self, e=None): self.e, self.room, self.args = e, self, []
        async def list_participants(self, req):
            self.args.append(req.room)
            if self.e:
                raise self.e
            return R()
    lk = LK()
    assert dispatcher_with(lk).list_participants("call-x") == ["monitor-sup-0001-1", "caller-x"] and lk.args == ["call-x"]
    assert dispatcher_with(LK(api.TwirpError("not_found", "x", status=404))).list_participants("r") == []
    with pytest.raises(api.TwirpError):
        dispatcher_with(LK(api.TwirpError("internal", "x", status=500))).list_participants("r")


def test_a_start_without_a_way_to_list_rooms_is_refused(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch)
    w.lk.list_participants = None
    err(mon(w, new_call(w), "listen"), 503, "media_unavailable")


def test_the_audit_chain_names_the_supervisor_on_start_and_stop(tmp_path, monkeypatch):
    from tests.test_callstate_policy import chain_rows, make_chain
    chain = make_chain(tmp_path)
    w = World(tmp_path, monkeypatch, audit_chain=chain)
    cid = new_call(w)
    mon(w, cid, "listen", user="sup-0001")
    mon(w, cid, "listen", user="adm-0002", role="admin")  # refused, and still named
    mon(w, cid, "x", user="sup-0001", method="delete")
    rows = [r for r in chain_rows(chain) if r["action"] in ("staff.monitor_start", "staff.monitor_stop") and r["kind"] == "outcome"]
    assert [(r["action"], r["decision"], r["subject"].get("user"), r["subject"].get("role")) for r in rows] == [
        ("staff.monitor_start", "ok", "sup-0001", "supervisor"), ("staff.monitor_start", "error", "adm-0002", "admin"),
        ("staff.monitor_stop", "ok", "sup-0001", "supervisor")]
    assert all(r["subject"]["identity"] == "console" for r in rows) and not chain.degraded


def test_a_rejoin_of_a_stopping_entrys_identity_is_removed_by_the_watch_not_only_the_retry():
    state = {"fail": True}
    def rv(room, ident):
        if state["fail"]:
            raise RuntimeError("down")
    m, t, gone = bare(rv)
    go(m, "sup-0001")
    me = ident_of(m)
    with pytest.raises(staff_listen.Denied):
        m.stop(C, "sup-0001")  # stopping, its own retry is backed off
    state["fail"] = False
    joined(m, CALLROOM, me)
    m.open[C]["sup-0001"]["retry"] = t[0] + 1000  # the entry's own retry is far away
    m.sweep()
    assert (CALLROOM, me) in gone


def test_a_call_with_an_open_monitor_is_watched_however_long_it_lasts():
    m, t, gone = bare()
    go(m, "sup-0001")
    for _ in range(staff_listen.WATCH // 60 + 2):
        t[0] += 60
        m.renew(C, "sup-0001", role="supervisor")
        m.sweep()
    assert C in m.watch
    joined(m, CALLROOM, "monitor-ghost-1")
    t[0] += staff_listen.POLL
    m.sweep()
    assert (CALLROOM, "monitor-ghost-1") in gone


def test_the_watch_runs_from_the_last_stop_not_from_the_start():
    m, t, gone = bare()
    go(m, "sup-0001")
    for _ in range(9):
        t[0] += 60
        m.renew(C, "sup-0001", role="supervisor")
    m.stop(C, "sup-0001")
    t[0] += staff_listen.WATCH - 10
    joined(m, CALLROOM, "monitor-sup-0001-1")
    m.sweep()
    assert C in m.watch and (CALLROOM, "monitor-sup-0001-1") in gone


# restart: nothing in memory survives, so a stray found after boot is removed -----------------------------------------------
def test_after_a_restart_a_monitor_found_in_a_recent_calls_room_is_removed_on_the_first_pass():
    m, t, gone = bare(recent=lambda: [C])  # empty registry, as after a restart
    joined(m, CALLROOM, "monitor-sup-0001-5")  # a monitor that was live at the restart, or a pre-restart token coming back
    joined(m, ASIDE, "monitor-sup-0001-5")
    m.sweep()
    assert sorted(gone) == sorted([(ASIDE, "monitor-sup-0001-5"), (CALLROOM, "monitor-sup-0001-5")])
    t[0] += 700
    joined(m, CALLROOM, "monitor-sup-0001-5")  # the reconnect token, minutes later
    t[0] += staff_listen.POLL
    m.sweep()
    assert (CALLROOM, "monitor-sup-0001-5") in gone[2:]


def test_the_boot_watch_is_retried_until_the_call_list_can_be_read_and_never_before_the_first_sweep():
    state = {"fail": True}
    def recent():
        if state["fail"]:
            raise RuntimeError("store")
        return [C]
    m, t, gone = bare(recent=recent)
    assert not m.booted and not m.watch
    m.sweep()
    assert not m.booted and not m.watch
    state["fail"] = False
    joined(m, CALLROOM, "monitor-old-1")
    m.sweep()
    assert m.booted and (CALLROOM, "monitor-old-1") in gone


def test_boot_watches_do_not_use_up_the_slots_for_new_monitors(monkeypatch):
    monkeypatch.setattr(staff_listen, "MAX_WATCH", 1)
    m, t, gone = bare(recent=lambda: ["a" * 32, "b" * 32, "d" * 32])
    m.sweep()
    assert len(m.watch) == 3
    go(m, "sup-0001")  # a new call may still be monitored


def test_a_monitor_registered_before_the_first_sweep_survives_it():
    m, t, gone = bare(recent=lambda: [C])
    go(m, "sup-0001")
    joined(m, CALLROOM, ident_of(m))
    m.sweep()
    assert gone == []


def test_the_first_sweep_in_the_app_watches_the_calls_it_knows(w):
    cid = new_call(w)
    w.lk.rooms[f"call-{cid}"] = {"monitor-sup-0001-1", "agent-human-agent-0001"}
    w.app.state.escalation.sweep_monitors()
    assert w.lk.rooms[f"call-{cid}"] == {"agent-human-agent-0001"}


def test_a_call_that_ended_long_ago_is_not_watched_at_boot(w):
    call = w.c.post("/calls").json()
    w.c.post(f"/calls/{call['call_id']}/end", headers={"X-Keypad-Token": call["keypad_token"]})
    w.t += staff_listen.WATCH + 50
    w.lk.rooms[f"call-{call['call_id']}"] = {"monitor-sup-0001-1"}
    w.app.state.escalation.sweep_monitors()
    assert w.lk.rooms[f"call-{call['call_id']}"] == {"monitor-sup-0001-1"}


def test_the_per_pass_poll_budget_is_pinned():
    seen = []
    m, t, gone = bare(recent=lambda: [f"{i:032d}" for i in range(staff_listen.POLL_BUDGET + 7)], lister=lambda room: seen.append(room))
    m.sweep()
    assert len({r for r in seen if not r.endswith("-aside")}) == staff_listen.POLL_BUDGET
    seen.clear()
    m.sweep()  # same instant: those polled are not due again, the rest are
    assert len({r for r in seen if not r.endswith("-aside")}) == 7


def test_names_the_audit_would_refuse_leave_the_row_written_and_unnamed(tmp_path, monkeypatch):
    from tests.test_callstate_policy import chain_rows, make_chain
    chain = make_chain(tmp_path)
    w = World(tmp_path, monkeypatch, audit_chain=chain)
    cid = new_call(w)
    for user in ("sup-12345678", "agent-87654321"):
        mon(w, cid, "listen", user=user)
        mon(w, cid, "x", user=user, method="delete")
    rows = [r for r in chain_rows(chain) if r["action"] in ("staff.monitor_start", "staff.monitor_stop") and r["kind"] == "outcome"]
    assert len(rows) == 4 and all(r["subject"].get("user") is None for r in rows) and not chain.degraded


def test_a_call_that_ended_recently_is_watched_at_boot(w):
    call = w.c.post("/calls").json()
    cid = call["call_id"]
    w.c.post(f"/calls/{cid}/end", headers={"X-Keypad-Token": call["keypad_token"]})
    w.t += staff_listen.WATCH - 100
    w.lk.rooms[f"call-{cid}"] = {"monitor-sup-0001-1"}
    w.app.state.escalation.sweep_monitors()
    assert w.lk.rooms[f"call-{cid}"] == set()


def test_a_monitor_started_after_the_room_was_listed_is_not_removed_as_a_stray():
    started = []
    def lister(room):  # the supervisor starts and joins while the list is being taken
        if not started and not room.endswith("-aside"):
            started.append(go(m, "sup-0001"))
            joined(m, CALLROOM, f"monitor-sup-0001-{m.open[C]['sup-0001']['n']}")
    m, t, gone = bare(lister=lister, recent=lambda: [C])
    m.sweep()
    assert started and gone == []
