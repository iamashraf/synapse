"""Separation of duties (fix round 2): a supervisor cannot unlock a customer whose call they handled, nor
score a call they handled. "Handled" is any escalation row of the call the user ever owned, by accept or by take-over,
so a taker taken over in turn still counts. Call-state holds the record; a lookup it cannot make refuses."""
from tests.test_callstate import verify, worker
from tests.test_staff_escalation import STAFF, World
from tests.test_staff_listen import new_call
from tests.test_staff_take_over import take

import pytest

from synapse.callstate.customer_refs import ref_of


@pytest.fixture
def w(tmp_path, monkeypatch):
    monkeypatch.setenv("LIVEKIT_WS_URL", "ws://lk.test:7880")
    return World(tmp_path, monkeypatch)


def lapse(w):
    with w.app.state.store.tx():
        w.app.state.store.conn.execute("UPDATE hitl_reviews SET lease_until = 0 WHERE kind='takeover'")


def handled(w, cid):
    r = w.c.get(f"/staff/calls/{cid}", headers=w.h())
    assert r.status_code == 200, r.text
    return r.json()["handled_by"]


def test_every_owner_of_the_call_is_remembered_across_take_overs(w):
    cid = new_call(w, human=True)  # ann accepts
    assert take(w, cid, user="sup-0001").status_code == 200  # sue takes over from ann
    lapse(w)  # past sue's claim lease: a second supervisor's take-over is a deliberate move
    assert take(w, cid, user="agent-0002").status_code == 200  # bob takes over from sue: R14 replaces the owner on the same row
    assert sorted(handled(w, cid)) == ["agent-0001", "agent-0002", "sup-0001"]


def test_an_accept_that_never_went_live_still_counts(w):
    cid = new_call(w)
    w.ready()
    eng = w.app.state.escalation
    eng.trigger(cid, "front_door", "caller_request", "asked_for_person")
    eng.tick()
    eid = eng.store.open_escalation_of(cid).eid
    assert w.c.post(f"/staff/escalations/{eid}/accept", headers=w.h()).status_code == 200
    assert eng.store.open_escalation_of(cid).state == "connecting"
    eng.call_ended(cid)  # the caller hangs up before the person's audio arrived
    assert handled(w, cid) == ["agent-0001"]


def test_a_call_nobody_took_has_no_handlers(w):
    assert handled(w, new_call(w)) == []


def test_owners_from_before_the_history_table_are_kept(tmp_path):
    import sqlite3
    from synapse.escalation.store import EscalationStore
    conn = sqlite3.connect(tmp_path / "old.db")
    EscalationStore(conn)
    conn.execute("INSERT INTO escalations(eid, call_id, owner, state) VALUES('e1', 'c1', 'agent-0001', 'closed')")
    conn.execute("DROP TABLE escalation_owners")
    conn.commit()
    assert EscalationStore(conn).handlers_of("c1") == ["agent-0001"]


def test_the_handler_reads_use_their_indexes(tmp_path):
    import sqlite3
    from synapse.escalation.store import EscalationStore
    s = EscalationStore(sqlite3.connect(tmp_path / "s.db"))
    plan = lambda sql, *a: " ".join(str(r[3]) for r in s.conn.execute("EXPLAIN QUERY PLAN " + sql, a))  # noqa: E731
    assert "esc_owner_call" in plan("SELECT DISTINCT user FROM escalation_owners WHERE call_id = ? ORDER BY user", "c1")
    assert "esc_owner_user" in plan("SELECT 1 FROM escalation_owners WHERE user = ?", "agent-0001")


# --- unlock


def unlock(w, user=None, kind="pin", cid="C1001", peer="console"):
    """The console (or retention) identity behind the real mTLS route policy, as the unlock routes require."""
    from fastapi.testclient import TestClient
    from synapse.tls.policies import CALLSTATE
    from tests.test_forget_me import as_peer
    from tests.test_staff_escalation import ORIGIN
    c = TestClient(as_peer(w.app, CALLSTATE, peer), base_url=ORIGIN, headers={"Origin": ORIGIN})
    h = {"X-Staff-Token": STAFF, **({"X-Staff-Id": user} if user else {})}
    return c.post(f"/admin/customers/{cid}/{kind}_unlock", headers=h)


def verified_call_taken_by(w, user):
    """A call verified as C1001, escalated and accepted by `user`."""
    call = w.c.post("/calls").json()
    call["worker_token"] = w.app.state.calls[call["call_id"]]["worker_token"]
    assert verify(w.c, call).status_code == 200
    w.ready(user)
    eng = w.app.state.escalation
    eng.trigger(call["call_id"], "front_door", "caller_request", "asked_for_person")
    eng.tick()
    eid = eng.store.open_escalation_of(call["call_id"]).eid
    assert w.c.post(f"/staff/escalations/{eid}/accept", headers=w.h(user)).status_code == 200
    return call


def lock_pin(w, cid="C1001"):
    with w.app.state.store.tx():
        w.app.state.store.conn.execute("UPDATE customers SET failures=3, pin_failure_at=? WHERE id=?", (w.t, cid))


def test_a_supervisor_cannot_unlock_a_customer_whose_call_they_handled(w):
    verified_call_taken_by(w, "sup-0001")
    lock_pin(w)
    r = unlock(w, "sup-0001")
    assert (r.status_code, r.json()["error"]["code"]) == (403, "separation_of_duties")
    assert w.app.state.store.conn.execute("SELECT failures FROM customers WHERE id='C1001'").fetchone()[0] == 3  # still locked
    row = [x for x in w.rows() if x["action"] == "pin_unlock"][-1]
    assert (row["outcome"], row["reason"], row["customer_id"]) == ("refused", "own call unlock refused", ref_of(w.app.state.bank, "C1001"))
    assert unlock(w, "agent-0002").json() == {"unlocked": True}  # another supervisor may


def test_a_login_name_form_never_passes_the_check_it_fails_closed(w):
    """The check refuses on a match, so a name that does not match the stored staff id must not slip through: a form that is
    not a staff id is refused before the lookup, and nothing is unlocked."""
    verified_call_taken_by(w, "sup-0001")
    lock_pin(w)
    for form in ("sue", "Sue", "SUP-0001", "sup-1", "sup-0001 ", "caller-x"):
        r = unlock(w, form)
        assert (r.status_code, r.json()["error"]["code"]) == (400, "bad_request"), form
    assert w.app.state.store.conn.execute("SELECT failures FROM customers WHERE id='C1001'").fetchone()[0] == 3


def test_the_same_holds_for_the_date_of_birth_unlock(w):
    verified_call_taken_by(w, "sup-0001")
    assert unlock(w, "sup-0001", kind="dob").json()["error"]["code"] == "separation_of_duties"


def test_a_taker_taken_over_in_turn_still_cannot_unlock(w):
    call = verified_call_taken_by(w, "agent-0001")
    w.app.state.escalation.track_seen(call["call_id"])
    assert take(w, call["call_id"], user="sup-0001").status_code == 200
    lapse(w)
    assert take(w, call["call_id"], user="agent-0002").status_code == 200
    lock_pin(w)
    assert [unlock(w, u).status_code for u in ("agent-0001", "sup-0001", "agent-0002")] == [403, 403, 403]


def test_an_unknown_or_unhandled_customer_answers_as_before(w):
    verified_call_taken_by(w, "sup-0001")
    assert unlock(w, "sup-0001", cid="C9999").json() == {"unlocked": False}  # unknown: today's answer, no oracle
    assert unlock(w, "sup-0001", cid="C1002").json() == {"unlocked": False}  # known, not handled, not locked
    lock_pin(w)
    assert unlock(w, peer="retention").json() == {"unlocked": True}  # the retention identity names no user: today's route
    assert unlock(w).json()["error"]["code"] == "bad_request"  # the console always names its user


def test_a_lookup_that_fails_refuses_and_unlocks_nothing(w, monkeypatch):
    verified_call_taken_by(w, "agent-0002")
    lock_pin(w)
    def boom(*a):
        raise RuntimeError("db gone")
    monkeypatch.setattr(w.app.state.escalation.store, "handled_customer", boom)
    r = unlock(w, "agent-0002")
    assert (r.status_code, r.json()["error"]["code"]) == (503, "unavailable")
    assert w.app.state.store.conn.execute("SELECT failures FROM customers WHERE id='C1001'").fetchone()[0] == 3


# --- a call that never verified: the caller's typed ids bind it (fix round 3)


def locked_out_call(w, cid="C1001", user="sup-0001"):
    """Three wrong PINs for `cid` on a fresh call: account_locked brings a person, `user` accepts."""
    call = w.c.post("/calls").json()
    call["worker_token"] = w.app.state.calls[call["call_id"]]["worker_token"]
    w.ready(user)
    bodies = [verify(w.c, call, pin="0000", cid=cid) for _ in range(3)]
    assert {(r.status_code, r.text) for r in bodies} == {(401, bodies[0].text)}
    eng = w.app.state.escalation
    eng.tick()
    e = eng.store.open_escalation_of(call["call_id"])
    assert e is not None and e.trigger == "account_locked"
    assert w.c.post(f"/staff/escalations/{e.eid}/accept", headers=w.h(user)).status_code == 200
    return call


def tried(w, call_id):
    return w.app.state.store.conn.execute("SELECT customer_id FROM call_tries WHERE call_id=?", (call_id,)).fetchall()


def test_the_supervisor_who_took_the_lockout_call_cannot_unlock_that_customer(w):
    call = locked_out_call(w)
    assert w.app.state.calls[call["call_id"]]["customer_id"] is None  # never verified
    r = unlock(w, "sup-0001")
    assert (r.status_code, r.json()["error"]["code"]) == (403, "separation_of_duties")
    row = [x for x in w.rows() if x["action"] == "pin_unlock"][-1]
    assert (row["outcome"], row["reason"], row["customer_id"]) == ("refused", "own call unlock refused", ref_of(w.app.state.bank, "C1001"))
    assert unlock(w, "sup-0001", kind="dob").json()["error"]["code"] == "separation_of_duties"
    assert unlock(w, "agent-0002").json() == {"unlocked": True}  # another supervisor may


def test_a_take_over_of_the_lockout_call_binds_the_taker(w):
    call = locked_out_call(w, user="agent-0001")
    w.app.state.escalation.track_seen(call["call_id"])
    assert take(w, call["call_id"], user="sup-0001").status_code == 200
    assert [unlock(w, u).status_code for u in ("agent-0001", "sup-0001")] == [403, 403]
    assert unlock(w, "agent-0002").json() == {"unlocked": True}


def test_a_customer_already_locked_binds_the_call_that_tries_them(w):
    lock_pin(w)  # locked on an earlier call: every try on this one meets the lock, no PIN is checked
    locked_out_call(w)
    assert unlock(w, "sup-0001").json()["error"]["code"] == "separation_of_duties"


def test_an_unknown_id_leaves_no_trace(w):
    call = locked_out_call(w, cid="C9999")
    assert tried(w, call["call_id"]) == []
    lock_pin(w)
    assert unlock(w, "sup-0001").json() == {"unlocked": True}  # nothing binds sue to C1001


def test_a_call_that_typed_a_known_id_records_it_once(w):
    call = locked_out_call(w)
    assert tried(w, call["call_id"]) == [("C1001",)]


def test_the_rows_current_owner_counts_without_its_history(w):
    """A call handled before the owners table: only the escalation row's owner names the supervisor."""
    call = verified_call_taken_by(w, "sup-0001")
    with w.app.state.store.tx():
        w.app.state.store.conn.execute("DELETE FROM escalation_owners WHERE call_id=?", (call["call_id"],))
    lock_pin(w)
    assert unlock(w, "sup-0001").json()["error"]["code"] == "separation_of_duties"


def forget_c1001(w):
    from fastapi.testclient import TestClient
    from synapse.tls.policies import CALLSTATE
    from tests.test_forget_me import as_peer
    from tests.test_staff_escalation import ORIGIN
    c = TestClient(as_peer(w.app, CALLSTATE, "console"), base_url=ORIGIN, headers={"Origin": ORIGIN})
    assert c.post("/admin/customers/C1001/forget", headers={"X-Staff-Token": STAFF}).json() == {"done": True}


def test_a_forget_erases_the_tries_so_a_missed_try_binds_no_more(tmp_path, monkeypatch):
    monkeypatch.setenv("LIVEKIT_WS_URL", "ws://lk.test:7880")
    w = World(tmp_path, monkeypatch, memory_delete=lambda cid: 0)
    call = locked_out_call(w)
    forget_c1001(w)
    assert tried(w, call["call_id"]) == []
    assert unlock(w, "sup-0001").json() == {"unlocked": True}  # the tries went with the customer


def test_a_forget_leaves_the_verified_call_binding(tmp_path, monkeypatch):
    monkeypatch.setenv("LIVEKIT_WS_URL", "ws://lk.test:7880")
    w = World(tmp_path, monkeypatch, memory_delete=lambda cid: 0)
    verified_call_taken_by(w, "sup-0001")
    forget_c1001(w)
    lock_pin(w)
    assert unlock(w, "sup-0001").json()["error"]["code"] == "separation_of_duties"  # calls.customer_id is not erased by a forget
