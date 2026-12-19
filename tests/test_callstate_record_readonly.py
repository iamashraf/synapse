"""A record read opens no write transaction while nothing is due, and is still a change the moment something is: an overdue
flow step, a refusal to audit, a review past its deadline, a row version the cache does not hold."""
import copy
import sqlite3
from contextlib import contextmanager

from test_callstate_store import audit_rows, client, make_app, mk, to_lost_card, worker
from test_reviews import make as make_reviews, requested, w


def count_tx(app):
    """Every store.tx() opened from here on (mutate's transaction, add_events' own, the outbox delete)."""
    store, real, n = app.state.store, app.state.store.tx, [0]

    @contextmanager
    def tx():
        n[0] += 1
        with real():
            yield
    store.tx = tx
    return n


def read(app, call, headers=None):
    return client(app).get(f"/calls/{call['call_id']}/record", headers=headers or worker(call))


def test_a_read_with_nothing_due_opens_no_transaction_and_changes_nothing(tmp_path):
    app = make_app(tmp_path)
    call = mk(app)
    cid = call["call_id"]
    to_lost_card(app, call)
    cached, ver, rows, n = app.state.calls[cid], app.state.store.ver_of(cid), audit_rows(tmp_path), count_tx(app)
    r = read(app, call)
    assert r.status_code == 200 and r.json()["tier"] == "strong_verified" and r.json()["active"] == "lost_card"
    assert n[0] == 0 and app.state.store.ver_of(cid) == ver == app.state.vers[cid]
    assert app.state.calls[cid] is cached and audit_rows(tmp_path) == rows
    # the change path agrees that nothing was due: the same call through a transaction writes no row and no audit line
    before = copy.deepcopy(cached)
    with app.state.ctx.mutate(cid):
        pass
    assert app.state.calls[cid] == before and audit_rows(tmp_path) == rows


def test_the_read_that_finds_a_step_overdue_writes_the_move_and_the_next_one_does_not(tmp_path):
    now = [1000.0]
    app = make_app(tmp_path, clock=lambda: now[0])
    call = mk(app)
    cid = call["call_id"]
    to_lost_card(app, call)
    n = count_tx(app)
    now[0] += 1790  # inside the step's window
    assert read(app, call).status_code == 200 and n[0] == 0
    assert app.state.calls[cid]["flow"]["pos"]["step"] != "bye"
    now[0] += 11  # past it: this read is the one that moves the position
    rows = len(audit_rows(tmp_path))
    assert read(app, call).status_code == 200 and n[0] >= 1
    assert app.state.calls[cid]["flow"]["pos"]["step"] == "bye"
    assert [(r["action"], r["outcome"], r["reason"]) for r in audit_rows(tmp_path)[rows:]] == [("flow", "enter", "bye")]
    done = n[0]
    assert read(app, call).status_code == 200 and n[0] == done  # the move is made: reads are quiet again


def test_a_read_without_the_callers_sid_is_still_refused_and_audited(tmp_path):
    app = make_app(tmp_path)
    call = mk(app)
    rows, n = len(audit_rows(tmp_path)), count_tx(app)
    r = read(app, call, {"Authorization": f"Bearer {call['worker_token']}"})
    assert (r.status_code, r.json()["detail"]) == (403, "caller sid required") and n[0] >= 1
    assert [(x["action"], x["outcome"], x["reason"]) for x in audit_rows(tmp_path)[rows:]] == [("caller_check", "refused", "caller sid required")]
    r = read(app, call, worker(call, "PA_other"))  # another participant's read binds nothing and changes nothing
    assert (r.status_code, r.json()["detail"]) == (403, "caller sid mismatch")
    assert app.state.calls[call["call_id"]]["caller_sid"] == "PA_first"


def test_a_read_settles_a_review_past_its_deadline(tmp_path, monkeypatch):
    app, c = make_reviews(tmp_path, monkeypatch)
    call, rid = requested(app, c)
    cid = call["call_id"]
    n = count_tx(app)
    assert c.get(f"/calls/{cid}/record", headers=w(call)).status_code == 200 and n[0] >= 1  # an open review: never the quiet path
    with app.state.store.tx():
        app.state.store.conn.execute("UPDATE hitl_reviews SET deadline = 0")
    assert c.get(f"/calls/{cid}/record", headers=w(call)).status_code == 200
    assert app.state.calls[cid]["pending"] is None
    reasons = [r["reason"] for r in audit_rows(tmp_path)]
    assert "review timeout" in reasons and "callback needed" in reasons
    done = n[0]
    assert c.get(f"/calls/{cid}/record", headers=w(call)).status_code == 200 and n[0] == done  # settled: quiet again


def test_a_row_written_outside_the_cache_still_refuses_the_read(tmp_path):
    app = make_app(tmp_path)
    call = mk(app)
    with app.state.store.tx():
        app.state.store.conn.execute("UPDATE calls SET ver=ver+1 WHERE id=?", (call["call_id"],))
    r = read(app, call)
    assert r.status_code == 503 and r.json() == {"detail": "state unavailable"}


def test_a_store_fault_in_the_due_check_falls_back_to_the_change_path(tmp_path, monkeypatch):
    app = make_app(tmp_path)
    call = mk(app)
    n = count_tx(app)

    def boom(call_id):
        raise sqlite3.OperationalError("disk I/O error")
    monkeypatch.setattr(app.state.store, "ver_of", boom)
    assert read(app, call).status_code == 200 and n[0] >= 1


def test_the_reads_of_a_scripted_call_add_no_write_transactions(tmp_path):
    """The counter: a call's writes cost what they did, and its 20 reads (one per caller turn) cost none; each was one before."""
    app = make_app(tmp_path)
    c, n = client(app), count_tx(app)
    call = mk(app)
    cid = call["call_id"]
    for _ in range(10):
        assert read(app, call).status_code == 200
    to_lost_card(app, call)
    assert c.post(f"/calls/{cid}/speaking", json={"who": "caller", "on": True}, headers=worker(call)).status_code == 204
    writes = n[0]
    for _ in range(10):
        assert read(app, call).status_code == 200
    assert n[0] == writes
    print(f"write transactions in the scripted call: {writes} with 20 reads")
