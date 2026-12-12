import json
import os
import re
import signal
import sqlite3
import stat
import subprocess
import sys
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from flow_registry_fixtures import v002_flows
import statedb
from synapse.callstate import pgconn
from synapse.callstate.app import create_app
from synapse.callmemory import CallMemory
from synapse.callstate.store import Store

ORIGIN = "http://127.0.0.1:8800"
ROOT = Path(__file__).resolve().parent.parent


class FakeDispatcher:
    def dispatch(self, agent_name, room, metadata):
        pass


def make_app(tmp_path, **kw):  # a new app on the same file is a restart
    kw.setdefault("flows_root", v002_flows(tmp_path))
    return create_app(dispatcher=kw.pop("dispatcher", FakeDispatcher()), audit_path=str(tmp_path / "audit.jsonl"),
                      state_db=str(tmp_path / "state.db"), **kw)


def client(app):
    return TestClient(app, base_url=ORIGIN, headers={"Origin": ORIGIN})


def mk(app):
    call = client(app).post("/calls").json()
    call["worker_token"] = app.state.calls[call["call_id"]]["worker_token"]
    client(app).post(f"/calls/{call['call_id']}/caller_joined", json={"sid": "PA_first"}, headers=worker(call))
    return call


def worker(call, sid="PA_first"):
    return {"Authorization": f"Bearer {call['worker_token']}", "X-Caller-Sid": sid}


def verify(app, call, pin="4821", cid="C1001", last4="1111"):
    client(app).post(f"/calls/{call['call_id']}/caller_joined", json={"sid": "PA_first"}, headers=worker(call))
    return client(app).post(f"/calls/{call['call_id']}/verify", json={"customer_id": cid, "pin": pin, "card_last4": last4},
                            headers={"X-Keypad-Token": call["keypad_token"]})


def action(app, call, name, card="card-1"):
    return client(app).post(f"/calls/{call['call_id']}/action/{name}", json={"card": card}, headers=worker(call))


def to_lost_card(app, call):
    c = client(app)
    assert verify(app, call).status_code == 200
    assert c.post(f"/calls/{call['call_id']}/handoff", json={"to": "lost_card"}, headers=worker(call)).status_code == 200
    assert c.post(f"/calls/{call['call_id']}/joined", json={"agent": "lost_card"}, headers=worker(call)).status_code == 200


def record(app, call):
    return client(app).get(f"/calls/{call['call_id']}/record", headers=worker(call)).json()


def status(app, card):
    return app.state.bank.execute("SELECT status FROM cards WHERE card_id=?", (card,)).fetchone()[0]


def test_delta_rows_have_their_own_cap_and_never_crowd_other_history(tmp_path, monkeypatch):
    """call.delta rows (about 3 per graph move) are trimmed against DELTA_CAP only; every other kind keeps EVENT_CAP rows
    of its own, and the feed's gap check ignores the deltas."""
    from synapse.callstate import store as store_mod
    monkeypatch.setattr(store_mod, "EVENT_CAP", 5)
    monkeypatch.setattr(store_mod, "DELTA_CAP", 3)
    monkeypatch.setattr(store_mod, "TRIM_EVERY", 1)  # trim on every write: the caps are exact
    s = Store(str(tmp_path / "state.db"))

    def row(kind, i):
        return {"call_id": "c1", "trace_id": None, "at": "2026-12-06T00:00:00Z", "kind": kind, "data": {"i": i}}
    with s.tx():
        s.add_events([row("call.step", i) for i in range(5)])
        s.add_events([row("call.delta", i) for i in range(50)])
    kinds = [k for (k,) in s.conn.execute("SELECT kind FROM call_events ORDER BY seq").fetchall()]
    assert kinds.count("call.step") == 5 and kinds.count("call.delta") == 3
    items, _, gap = s.events_after(1)  # the first step row was never trimmed: no gap, though older deltas are gone
    assert [i["data"]["i"] for i in items] == [1, 2, 3, 4] and gap is False
    with s.tx():
        s.add_events([row("call.step", 5), row("call.step", 6)])  # trims steps 0 and 1: a cursor at seq 1 missed step 1
    assert s.events_after(1)[2] is True and [i["data"]["i"] for i in s.events_after(0)[0]] == [2, 3, 4, 5, 6]


def test_restart_keeps_calls(tmp_path):
    a = make_app(tmp_path); call = mk(a); verify(a, call)
    b = make_app(tmp_path)
    assert client(b).get(f"/calls/{call['call_id']}/state", headers=worker(call)).json()["state"] == "verified"


def test_restart_keeps_bank(tmp_path):
    a = make_app(tmp_path); call = mk(a); to_lost_card(a, call)
    for step in ("request_freeze", "confirm_freeze", "freeze_card"):
        assert action(a, call, step).status_code == 200
    b = make_app(tmp_path)
    assert status(b, "CARD-1001-A") == "frozen"
    assert b.state.bank.execute("SELECT COUNT(*) FROM customers").fetchone()[0] == 2  # seeded once, not again


def test_restart_keeps_lockout(tmp_path):
    a = make_app(tmp_path)
    for _ in range(3):
        assert verify(a, mk(a), pin="0000").status_code == 401
    b = make_app(tmp_path, limiter=lim(per_client=10))  # the three reloaded calls still count toward the per-client cap
    r = verify(b, mk(b))
    assert r.status_code == 401 and r.json()["detail"] == "verification failed"


def test_restart_keeps_record_and_tier(tmp_path):
    a = make_app(tmp_path); call = mk(a); to_lost_card(a, call); action(a, call, "request_freeze")
    r = record(make_app(tmp_path), call)
    assert r["active"] == "lost_card" and r["tier"] == "strong_verified" and r["pending"] == ["freeze debit card"] and r["hops"] == 1


def test_restart_drops_confirmation(tmp_path):
    a = make_app(tmp_path); call = mk(a); to_lost_card(a, call)
    action(a, call, "request_freeze"); assert action(a, call, "confirm_freeze").status_code == 200
    b = make_app(tmp_path)
    r = action(b, call, "freeze_card")
    assert r.status_code == 403 and "not confirmed" in r.json()["detail"] and status(b, "CARD-1001-A") == "active"
    assert action(b, call, "confirm_freeze").status_code == 200  # the pending freeze survived: the caller says yes again
    assert action(b, call, "freeze_card").status_code == 200


def test_restart_keeps_pending_handoff_and_rebuilds_handles(tmp_path):
    a = make_app(tmp_path); call = mk(a); verify(a, call)
    client(a).post(f"/calls/{call['call_id']}/handoff", json={"to": "lost_card"}, headers=worker(call))
    b = make_app(tmp_path)
    assert b.state.calls[call["call_id"]]["pending_handoff"] == "lost_card"
    assert client(b).post(f"/calls/{call['call_id']}/joined", json={"agent": "lost_card"}, headers=worker(call)).status_code == 200
    assert action(b, call, "list_cards", "").json()["cards"][0]["card"] == "card-1"


def test_tokens_stored_as_hashes_only(tmp_path):
    a = make_app(tmp_path); call = mk(a); verify(a, call)
    dump = statedb.dump()
    assert call["worker_token"] not in dump and call["keypad_token"] not in dump
    assert not re.search(r"(?<![0-9A-Za-z])4821(?![0-9A-Za-z])", dump)  # the PIN is only ever a salted scrypt hash in the bank; a bare match, not 4821 inside random hex


def test_old_tokens_work_after_restart(tmp_path):
    a = make_app(tmp_path); call = mk(a)
    b = make_app(tmp_path)
    assert call["call_id"] in b.state.calls and "worker_token" not in b.state.calls[call["call_id"]]
    assert verify(b, call).status_code == 200
    assert client(b).get(f"/calls/{call['call_id']}/state", headers=worker(call)).status_code == 200
    assert client(b).get(f"/calls/{call['call_id']}/state", headers={"Authorization": "Bearer nope"}).status_code == 403


def test_ended_call_not_reloaded(tmp_path):
    a = make_app(tmp_path); call = mk(a); to_lost_card(a, call); action(a, call, "request_freeze")
    assert client(a).post(f"/calls/{call['call_id']}/end", headers=worker(call)).status_code == 200
    row = statedb.one("SELECT state, pending, pending_handoff FROM calls")
    assert row == ("ended", None, None)  # a confirmation never outlives its call
    assert call["call_id"] not in make_app(tmp_path).state.calls


def test_failed_write_refuses_and_changes_nothing(tmp_path, monkeypatch):
    a = make_app(tmp_path); call = mk(a); to_lost_card(a, call)
    action(a, call, "request_freeze"); action(a, call, "confirm_freeze")
    real = Store.save_call

    def boom(self, call, *a):
        raise sqlite3.OperationalError("disk full")
    monkeypatch.setattr(Store, "save_call", boom)
    r = action(a, call, "freeze_card")
    assert r.status_code == 503 and r.json() == {"detail": "state unavailable"}
    assert status(a, "CARD-1001-A") == "active"  # the bank update rolled back with the call row
    assert '"action": "freeze_card"' not in (tmp_path / "audit.jsonl").read_text()  # nothing is audited as done
    monkeypatch.setattr(Store, "save_call", real)
    assert action(a, call, "freeze_card").status_code == 200  # the confirmation was not consumed by the failure
    assert status(a, "CARD-1001-A") == "frozen"


def test_failed_create_is_503_and_registers_nothing(tmp_path, monkeypatch):
    a = make_app(tmp_path)

    def boom(self, c, *a):
        raise sqlite3.OperationalError("disk full")
    monkeypatch.setattr(Store, "save_call", boom)
    r = client(a).post("/calls")
    assert r.status_code == 503 and not a.state.calls


@pytest.mark.sqlite_only("file mode 0600")
def test_store_file_is_owner_only(tmp_path):
    a = make_app(tmp_path); mk(a)
    assert stat.S_IMODE(os.stat(tmp_path / "state.db").st_mode) == 0o600


def test_sigkill_mid_write_leaves_a_valid_database(tmp_path):
    db = tmp_path / "kill.db"
    script = ("import sys\nfrom synapse.callstate.store import Store\nfrom synapse.callmemory import CallMemory\n"
              "s = Store(sys.argv[1]); i = 0\nprint('ready', flush=True)\n"
              "while True:\n    i += 1\n    c = {'id': f'c{i}', 'room': 'r', 'state': 'unverified', 'customer_id': None, 'keypad_hash': 'k', "
              "'worker_hash': 'w', 'record': CallMemory(), 'pending': None, 'pending_handoff': None, 'dispatches': 1, "
              "'agent_seen': False, 'caller_seen': False, 'created_at': 0.0}\n"
              "    with s.tx():\n        s.save_call(c)\n")
    p = subprocess.Popen([sys.executable, "-c", script, str(db)], stdout=subprocess.PIPE, env={**os.environ, "PYTHONPATH": str(ROOT)})
    try:
        assert p.stdout.readline().strip() == b"ready"
        time.sleep(0.3)
    finally:
        os.kill(p.pid, signal.SIGKILL)  # by PID only
        p.wait(timeout=10)
    s = Store(str(db))
    if pgconn.dialect(s.conn) == "sqlite":  # a file check; on Postgres the reload below is the evidence
        assert s.conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    assert len(s.load_calls()) >= 1


def audit_rows(tmp_path):
    """The child's audit file and the restarted app's (make_app) together."""
    return [json.loads(x) for p in (tmp_path / "state.db.audit", tmp_path / "audit.jsonl") if p.exists() for x in p.read_text().splitlines()]


def crash(tmp_path, stop, **env):
    r = subprocess.run([sys.executable, str(ROOT / "tests" / "crash_child.py"), str(tmp_path / "state.db"), stop],
                       capture_output=True, text=True, timeout=60,
                       env={**os.environ, "PYTHONPATH": str(ROOT), "LIVEKIT_API_KEY": "k", "LIVEKIT_API_SECRET": "s" * 32,
                            "FLOWS_ROOT": str(v002_flows(tmp_path)), **env})
    assert r.returncode == 9, r.stderr
    lines = r.stdout.splitlines()
    return {**json.loads(lines[0]), "died": "mid-transaction" if "dying mid-transaction" in lines else ""}


def test_crash_after_request_keeps_the_pending_freeze_only(tmp_path):
    call = crash(tmp_path, "request")
    b = make_app(tmp_path)
    assert status(b, "CARD-1001-A") == "active" and record(b, call)["pending"] == ["freeze debit card"]
    assert action(b, call, "freeze_card").status_code == 403  # no confirmation yet


def test_crash_after_confirm_needs_a_new_confirmation(tmp_path):
    call = crash(tmp_path, "confirm")
    b = make_app(tmp_path)
    assert action(b, call, "freeze_card").status_code == 403 and status(b, "CARD-1001-A") == "active"


def test_crash_between_bank_update_and_commit_leaves_the_card_active_and_the_freeze_pending(tmp_path):
    call = crash(tmp_path, "mid_tx")  # the card row and the call row were both written, neither committed
    assert call["died"] == "mid-transaction"  # the freeze really reached its write; this is not a refusal
    b = make_app(tmp_path)
    assert status(b, "CARD-1001-A") == "active"
    r = record(b, call)
    assert r["pending"] == ["freeze debit card"] and r["done"] == []
    assert action(b, call, "freeze_card").status_code == 403  # the confirmation died with the process
    assert action(b, call, "confirm_freeze").status_code == 200 and action(b, call, "freeze_card").status_code == 200
    assert status(b, "CARD-1001-A") == "frozen"


def test_crash_after_commit_is_frozen_once_never_twice(tmp_path):
    call = crash(tmp_path, "post_commit")  # frozen and committed, the caller never heard
    assert not [r for r in audit_rows(tmp_path) if r["action"] == "freeze_card"]  # died before the rows reached the file
    b = make_app(tmp_path)
    # lock-design D5: the audit rows committed in the outbox with the freeze, so the restart writes them, once
    assert [(r["outcome"]) for r in audit_rows(tmp_path) if r["action"] == "freeze_card"] == ["allowed"]
    assert status(b, "CARD-1001-A") == "frozen"
    r = record(b, call)
    assert r["pending"] == [] and r["done"] == ["froze debit card"]
    again = action(b, call, "freeze_card")
    assert again.status_code == 403 and "not confirmed" in again.json()["detail"]  # nothing left to run
    assert record(b, call)["done"] == ["froze debit card"]  # one freeze in the record


OLD_CALLS = """CREATE TABLE calls(
    id TEXT PRIMARY KEY, room TEXT, state TEXT, customer_id TEXT, keypad_hash TEXT, worker_hash TEXT,
    record TEXT, pending TEXT, pending_handoff TEXT, dispatches INT, agent_seen INT, caller_seen INT, created_at REAL)"""


@pytest.mark.sqlite_only("upgrade of a hand-built old .db file")
def test_an_old_database_without_caller_sid_is_migrated_and_keeps_its_calls(tmp_path):
    from synapse.callmemory import CallMemory
    path = tmp_path / "state.db"
    con = sqlite3.connect(path)
    con.execute(OLD_CALLS)
    con.execute("INSERT INTO calls VALUES('old1','call-old1','unverified',NULL,'k','w',?,NULL,NULL,1,0,0,1.0)",
                (CallMemory().model_dump_json(),))
    con.commit(); con.close()
    for _ in range(2):  # opening twice: the migration is idempotent
        store = Store(str(path))
        assert [r[1] for r in store.conn.execute("PRAGMA table_info(calls)")].count("caller_sid") == 1
    call = store.load_calls()["old1"]
    assert call["caller_sid"] is None
    call["caller_sid"] = "PA_x"
    store.save_call(call)
    assert Store(str(path)).load_calls()["old1"]["caller_sid"] == "PA_x"


@pytest.mark.sqlite_only("upgrade of a hand-built old .db file")
def test_a_file_from_before_flows_gets_the_flow_column_once(tmp_path):
    db = tmp_path / "old.db"
    old = sqlite3.connect(db)
    old.execute("""CREATE TABLE calls(id TEXT PRIMARY KEY, room TEXT, state TEXT, customer_id TEXT, keypad_hash TEXT,
        worker_hash TEXT, record TEXT, pending TEXT, pending_handoff TEXT, dispatches INT, agent_seen INT,
        caller_seen INT, created_at REAL)""")
    record = CallMemory().model_dump_json()
    old.execute("INSERT INTO calls VALUES('c1','call-c1','unverified',NULL,'kh','wh',?,NULL,NULL,1,0,0,1.0)", (record,))
    old.commit()
    old.close()

    def columns(s):
        return [r[1] for r in s.conn.execute("PRAGMA table_info(calls)")]
    s = Store(str(db))
    assert columns(s).count("flow") == 1
    row = s.load_calls()["c1"]
    assert row["state"] == "unverified" and row["flow"] is None
    s.conn.close()
    again = Store(str(db))  # a second open is a no-op
    assert columns(again).count("flow") == 1 and list(again.load_calls()) == ["c1"]


# --- test posture: POST /test/reset_bank exists only when SYNAPSE_TEST_POSTURE=1 ---
RESET_TOKEN = "fake-reset-token-" + "x" * 20


def posture_app(tmp_path, monkeypatch, on="1", token=RESET_TOKEN):
    monkeypatch.setenv("SYNAPSE_TEST_POSTURE", on)
    if token is None:
        monkeypatch.delenv("TEST_RESET_TOKEN", raising=False)
    else:
        monkeypatch.setenv("TEST_RESET_TOKEN", token)
    return make_app(tmp_path)


def reset(app, token=RESET_TOKEN, **kw):
    headers = {} if token is None else {"X-Test-Reset-Token": token}
    return client(app).post("/test/reset_bank", headers=headers, **kw)


def test_product_posture_has_no_reset_route_and_no_request_turns_it_on(tmp_path, monkeypatch):
    monkeypatch.delenv("SYNAPSE_TEST_POSTURE", raising=False)
    monkeypatch.setenv("TEST_RESET_TOKEN", RESET_TOKEN)
    a = make_app(tmp_path)
    c = client(a)
    assert reset(a).status_code == 404
    for kw in ({"params": {"SYNAPSE_TEST_POSTURE": "1"}}, {"json": {"SYNAPSE_TEST_POSTURE": "1"}}):
        assert c.post("/test/reset_bank", headers={"X-Test-Reset-Token": RESET_TOKEN, "SYNAPSE_TEST_POSTURE": "1", "X-Synapse-Test-Posture": "1"}, **kw).status_code == 404
    assert "/test/reset_bank" not in {r.path for r in a.routes}
    assert reset(a).status_code == 404


def test_posture_is_on_only_for_the_exact_value_1(tmp_path, monkeypatch):
    for v in ("", "0", "true", "yes", "11", " 1"):
        assert reset(posture_app(tmp_path, monkeypatch, on=v)).status_code == 404


def test_posture_without_a_long_enough_token_refuses_to_start(tmp_path, monkeypatch):
    for token in (None, "", "short", "x" * 31):
        with pytest.raises(ValueError, match="TEST_RESET_TOKEN"):
            posture_app(tmp_path, monkeypatch, token=token)
    assert posture_app(tmp_path, monkeypatch, token="x" * 32)  # exactly 32 is accepted


def test_reset_needs_the_right_token_and_refuses_alike(tmp_path, monkeypatch):
    a = posture_app(tmp_path, monkeypatch)
    with a.state.lock, a.state.store.tx():
        a.state.bank.execute("UPDATE cards SET status='frozen' WHERE card_id='CARD-1001-A'")
    bodies = {reset(a, token=t).text for t in (None, "", "wrong", RESET_TOKEN[:-1], RESET_TOKEN + "x")}
    assert len(bodies) == 1 and RESET_TOKEN not in bodies.pop()
    assert all(reset(a, token=t).status_code == 403 for t in (None, "wrong"))
    assert status(a, "CARD-1001-A") == "frozen"


def test_reset_restores_the_seed_bank_and_clears_calls_and_limits(tmp_path, monkeypatch):
    a = posture_app(tmp_path, monkeypatch)
    live = mk(a)
    for _ in range(3):
        verify(a, live, pin="0000")  # locks C1001; three live calls is the per-client cap, so the limiter is full
    mk(a); mk(a)
    assert client(a).post("/calls").status_code == 429
    assert a.state.bank.execute("SELECT MAX(failures) FROM customers").fetchone()[0] > 0
    with a.state.lock, a.state.store.tx():
        a.state.bank.execute("UPDATE cards SET status='frozen' WHERE card_id='CARD-1001-A'")
    audit = tmp_path / "audit.jsonl"
    before = audit.read_text()
    assert before
    assert reset(a).status_code == 200
    assert status(a, "CARD-1001-A") == "active"
    assert a.state.bank.execute("SELECT SUM(failures) FROM customers").fetchone()[0] == 0
    assert client(a).get(f"/calls/{live['call_id']}/state", headers=worker(live)).status_code == 404
    assert a.state.calls == {}
    after = audit.read_text()
    assert after.startswith(before)  # the audit log only grew
    row = json.loads(after.splitlines()[-1])
    assert row["action"] == "bank reset" and row["outcome"] == "allowed" and row["call_id"] is None and row["reason"] == "ok" and RESET_TOKEN not in after
    fresh = mk(a)  # the limiter forgot the old calls, so a new call starts, and C1001 can verify again
    assert verify(a, fresh).status_code == 200


def test_reset_clears_the_per_customer_lock_and_code_rows(tmp_path, monkeypatch):
    a = posture_app(tmp_path, monkeypatch)
    with a.state.lock, a.state.store.tx():
        a.state.bank.execute("INSERT INTO dob_failure_log(customer_id, call_id, at) VALUES('C1001','c1',1)")
        a.state.bank.execute("INSERT INTO otp(call_id, customer_id, code_hash, expires_at) VALUES('c1','C1001',NULL,1)")
    assert reset(a).status_code == 200
    for table in ("dob_failure_log", "otp"):
        assert a.state.bank.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 0


def test_reset_is_durable_across_a_reopen(tmp_path, monkeypatch):
    a = posture_app(tmp_path, monkeypatch)
    call = mk(a)
    with a.state.lock, a.state.store.tx():
        a.state.bank.execute("UPDATE cards SET status='frozen' WHERE card_id='CARD-1001-A'")
    assert reset(a).status_code == 200
    b = make_app(tmp_path)
    assert status(b, "CARD-1001-A") == "active" and b.state.calls == {}
    assert statedb.one("SELECT COUNT(*) FROM calls")[0] == 0


def test_a_restart_preserves_a_frozen_card_even_in_test_posture(tmp_path, monkeypatch):
    a = posture_app(tmp_path, monkeypatch)
    with a.state.lock, a.state.store.tx():
        a.state.bank.execute("UPDATE cards SET status='frozen' WHERE card_id='CARD-1001-A'")
    assert status(posture_app(tmp_path, monkeypatch), "CARD-1001-A") == "frozen"  # only the route resets


def test_reset_body_is_size_limited(tmp_path, monkeypatch):
    a = posture_app(tmp_path, monkeypatch)
    assert reset(a, content=b"x" * 5000).status_code == 413


# --- task 2: new columns, limiter rebuild, save-then-dispatch ---

OLD_SCHEMA = """CREATE TABLE calls(
    id TEXT PRIMARY KEY, room TEXT, state TEXT, customer_id TEXT, keypad_hash TEXT, worker_hash TEXT,
    record TEXT, pending TEXT, pending_handoff TEXT, dispatches INT, agent_seen INT, caller_seen INT, created_at REAL)"""


@pytest.mark.sqlite_only("upgrade of a hand-built old .db file")
def test_a_database_with_the_old_thirteen_column_schema_loads_and_writes(tmp_path):
    from synapse.callmemory import CallMemory
    db = sqlite3.connect(tmp_path / "state.db"); db.execute(OLD_SCHEMA)
    db.execute("INSERT INTO calls VALUES('old1','call-old1','unverified',NULL,'k','w',?,NULL,NULL,1,0,0,?)",
               (CallMemory().model_dump_json(), time.time()))
    db.commit(); db.close()
    a = make_app(tmp_path)
    old = a.state.calls["old1"]
    assert old["client"] == "unknown" and old["caller_joined"] is False
    mk(a)  # a write with the new columns works on the migrated table
    b = make_app(tmp_path)
    assert {"old1", *[k for k in a.state.calls]} <= set(b.state.calls)


def test_repeat_caller_joined_is_audited_once_also_after_restart(tmp_path):
    a = make_app(tmp_path); call = mk(a)
    url = f"/calls/{call['call_id']}/caller_joined"
    assert client(a).post(url, json={"sid": "PA_first"}, headers=worker(call)).status_code == 200
    b = make_app(tmp_path)
    assert b.state.calls[call["call_id"]]["caller_joined"] is True
    assert client(b).post(url, json={"sid": "PA_first"}, headers=worker(call)).status_code == 200
    rows = [json.loads(x) for x in (tmp_path / "audit.jsonl").read_text().splitlines()]
    assert [r["action"] for r in rows].count("caller_joined") == 1


def lim(per_client=3, cap=12):
    from synapse.callstate.limits import InMemoryCallLimiter
    return InMemoryCallLimiter(100, 60.0, cap, 600.0, 100, per_client)


def age(tmp_path, call, seconds):
    statedb.one("UPDATE calls SET created_at=created_at-? WHERE id=? RETURNING id", (seconds, call["call_id"]))


def test_restart_keeps_the_concurrent_cap(tmp_path):
    a = make_app(tmp_path, limiter=lim(cap=1)); mk(a)
    b = make_app(tmp_path, limiter=lim(cap=1))
    r = client(b).post("/calls")
    assert r.status_code == 429 and r.json()["detail"] == "all lines are busy"


def test_restart_keeps_the_per_client_cap(tmp_path):
    a = make_app(tmp_path, limiter=lim(per_client=1)); mk(a)
    b = make_app(tmp_path, limiter=lim(per_client=1))
    assert client(b).post("/calls").status_code == 429


def test_restart_does_not_reap_a_joined_call_older_than_token_ttl(tmp_path):
    a = make_app(tmp_path); call = mk(a)
    client(a).post(f"/calls/{call['call_id']}/caller_joined", headers=worker(call))
    age(tmp_path, call, 700)
    b = make_app(tmp_path, limiter=lim())
    client(b).post("/calls")  # any request runs the reaper
    assert b.state.calls[call["call_id"]]["state"] == "unverified"


def test_restart_reaps_an_unjoined_call_past_token_ttl(tmp_path):
    a = make_app(tmp_path); call = client(a).post("/calls").json()  # not mk: that one joins the caller
    age(tmp_path, call, 700)
    b = make_app(tmp_path, limiter=lim())
    client(b).post("/calls")
    assert b.state.calls[call["call_id"]]["state"] == "ended"


def test_crash_after_the_row_is_saved_but_before_dispatch_is_reaped_later(tmp_path):
    class Killed(BaseException):
        pass

    class Dies:
        def dispatch(self, agent_name, room, metadata):
            raise Killed

    a = make_app(tmp_path, dispatcher=Dies())
    try:
        client(a).post("/calls")
    except BaseException:  # the app's server error handling wraps the kill in a group
        pass
    (cid,) = a.state.calls
    b = make_app(tmp_path, limiter=lim())
    assert b.state.calls[cid]["caller_seen"] is False and b.state.calls[cid]["state"] == "unverified"
    age(tmp_path, {"call_id": cid}, 700)
    c = make_app(tmp_path, limiter=lim())
    client(c).post("/calls")
    assert c.state.calls[cid]["state"] == "ended"


def test_failed_dispatch_deletes_the_row_and_frees_the_line(tmp_path):
    class Flaky:
        up = False

        def dispatch(self, *a):
            if not self.up:
                raise RuntimeError("down")

    d = Flaky()
    a = make_app(tmp_path, dispatcher=d, dispatch_sleep=lambda s: None, limiter=lim(cap=1))
    r = client(a).post("/calls")
    assert r.status_code == 502 and r.json() == {"detail": "dispatch failed"} and a.state.calls == {}
    assert statedb.one("SELECT COUNT(*) FROM calls")[0] == 0
    d.up = True
    assert client(a).post("/calls").status_code == 200  # the cap of one was released


def test_the_route_tables_are_total_with_the_posture_off_and_on(tmp_path, monkeypatch):
    from synapse.callstate.__main__ import policy_for
    from synapse.policy.routes import CALLSTATE_ROUTES
    from synapse.policy.service import check_alignment, check_routes
    from synapse.tls.asgi import check_policy
    monkeypatch.setenv("SDK_DIST", str(tmp_path))
    for on in ("", "1"):
        a = posture_app(tmp_path, monkeypatch, on=on)
        has = "POST /test/reset_bank" in a.state.routes
        assert has == (on == "1") and ("POST /test/reset_bank" in policy_for(a)) == has
        assert a.state.routes == {**CALLSTATE_ROUTES, **({"POST /test/reset_bank": a.state.routes["POST /test/reset_bank"]} if has else {})}
        check_routes(a, a.state.routes)
        check_policy(a, policy_for(a))
        check_alignment(a.state.routes, policy_for(a))
    spec = a.state.routes["POST /test/reset_bank"]
    assert (spec.action, spec.listeners, spec.static) == ("test.reset_bank", frozenset({"internal"}), True)


def test_the_reset_answers_unchanged_under_the_guard(tmp_path, monkeypatch):
    a = posture_app(tmp_path, monkeypatch)
    r = reset(a)
    assert (r.status_code, r.json()) == (200, {"reset": True})
    r = reset(a, token="wrong")
    assert (r.status_code, r.json()) == (403, {"detail": "forbidden"})


@pytest.mark.sqlite_only("secure_delete raw byte scan of the db files")
def test_a_delete_right_after_open_leaves_no_text_in_the_raw_files(tmp_path):
    """secure_delete is set when the store opens, not first by a retention purge: a forget's summary blank and the
    escalation store's directive purge share this connection and may run before any purge has."""
    canary = "zanzibarquokka"
    s = Store(tmp_path / "state.db")
    with s.tx():
        s.add_events([{"call_id": "c1", "trace_id": "t", "at": "2026-01-01T00:00:00Z", "kind": "call.transcript",
                       "data": {"text": f"caller: my dog is called {canary}. " * 200}}])
    assert any(canary.encode() in p.read_bytes() for p in tmp_path.glob("state.db*"))
    with s.tx():
        s.delete_call("c1")
    assert not any(canary.encode() in p.read_bytes() for p in tmp_path.glob("state.db*"))
    with s.tx():  # a blank by UPDATE, as the summary blank is: the old cell's bytes are zeroed too
        s.add_events([{"call_id": "c2", "trace_id": "t", "at": "2026-01-01T00:00:00Z", "kind": "call.transcript",
                       "data": {"text": f"caller: my cat is called {canary}. " * 200}}])
    with s.tx():
        s.conn.execute("UPDATE call_events SET data='{}' WHERE call_id='c2'")
    assert not any(canary.encode() in p.read_bytes() for p in tmp_path.glob("state.db*"))


def test_reset_token_and_livekit_secret_come_from_files(tmp_path, monkeypatch):
    for name, value in (("TEST_RESET_TOKEN", RESET_TOKEN), ("LIVEKIT_API_SECRET", "f" * 32)):
        p = tmp_path / name.lower()
        p.write_text(value)
        p.chmod(0o600)
        monkeypatch.delenv(name, raising=False)
        monkeypatch.setenv(f"{name}_FILE", str(p))
    monkeypatch.setenv("SYNAPSE_TEST_POSTURE", "1")
    monkeypatch.setenv("SYNAPSE_REQUIRE_SECRET_FILES", "1")
    a = make_app(tmp_path)
    assert reset(a, token="wrong-" + "x" * 30).status_code != 200
    assert reset(a).status_code == 200


def test_plain_livekit_secret_refused_under_strict(tmp_path, monkeypatch):
    monkeypatch.setenv("SYNAPSE_REQUIRE_SECRET_FILES", "1")  # conftest sets the plain LIVEKIT_API_SECRET
    with pytest.raises(ValueError, match="LIVEKIT_API_SECRET"):
        make_app(tmp_path)


def test_main_refuses_any_plain_credential_under_strict(monkeypatch):
    from synapse.callstate.__main__ import main
    monkeypatch.setenv("SYNAPSE_REQUIRE_SECRET_FILES", "1")
    with pytest.raises(ValueError, match="LIVEKIT_API_SECRET"):
        main([])


@pytest.mark.parametrize("stop, said", [("chain_torn", "dying mid chain row"), ("chain_no_head", "dying before the chain head")])
def test_a_kill_inside_the_chain_attempt_row_leaves_a_verified_chain_and_no_freeze(tmp_path, monkeypatch, stop, said):
    """The freeze's attempt row precedes every bank write: a kill while it is written leaves the card active, and the chain
    reopens verified (a torn tail is cut back; a durable row the head had not reached is adopted), then records the retry."""
    from synapse.audit.keys import KeyRing, keygen
    from synapse.audit.verify import verify_dir
    keys, chain = tmp_path / "keys", tmp_path / "chain"
    keygen(keys)
    secret = tmp_path / "lk-secret"
    secret.write_text("s" * 32)
    os.chmod(secret, 0o600)
    env = {"AUDIT_DIR": str(chain), "AUDIT_KEY_DIR": str(keys)}
    child = {k: v for k, v in os.environ.items() if k != "LIVEKIT_API_SECRET"}
    r = subprocess.run([sys.executable, str(ROOT / "tests" / "crash_child.py"), str(tmp_path / "state.db"), stop],
                       capture_output=True, text=True, timeout=60,
                       env={**child, "PYTHONPATH": str(ROOT), "LIVEKIT_API_KEY": "k", "LIVEKIT_API_SECRET_FILE": str(secret),
                            "FLOWS_ROOT": str(v002_flows(tmp_path)), **env})
    assert r.returncode == 9 and said in r.stdout, r.stderr
    call = json.loads(r.stdout.splitlines()[0])
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    b = make_app(tmp_path)
    assert status(b, "CARD-1001-A") == "active" and record(b, call)["done"] == []
    assert not list(chain.glob("*.broken"))  # reopened as one chain, never set aside
    assert action(b, call, "confirm_freeze").status_code == 200 and action(b, call, "freeze_card").status_code == 200
    assert status(b, "CARD-1001-A") == "frozen"
    b.state.chain.close()
    rep = verify_dir(chain, KeyRing(keys))
    assert rep.ok, rep.error


class _Clock:
    t = 1000.0

    def __call__(self):
        return self.t


def lapsing_handoff(tmp_path, monkeypatch):
    """A chained app and a verified call whose requested handoff lapses at the late join (`lapse`): that change defers a chain
    row (call.handoff expired) naming the customer to the audit outbox."""
    from synapse.audit.keys import keygen
    keys, chain = tmp_path / "keys", tmp_path / "chain"
    keygen(keys)
    monkeypatch.setenv("AUDIT_DIR", str(chain))
    monkeypatch.setenv("AUDIT_KEY_DIR", str(keys))
    clock = _Clock()
    a = make_app(tmp_path, clock=clock)
    call = mk(a)
    assert verify(a, call).status_code == 200
    assert client(a).post(f"/calls/{call['call_id']}/handoff", json={"to": "lost_card"}, headers=worker(call)).status_code == 200
    clock.t += 3600
    return a, call, chain, keys


def lapse(a, call):
    return client(a).post(f"/calls/{call['call_id']}/joined", json={"agent": "lost_card"}, headers=worker(call))


def lapse_rows(chain):
    return [r for p in sorted(chain.glob("audit-*.jsonl")) for r in map(json.loads, p.read_text().splitlines())
            if r.get("action") == "call.handoff" and r.get("reason") == "expired"]


def test_an_outbox_chain_row_carries_the_customers_ref_never_the_bank_id(tmp_path, monkeypatch):
    a, call, chain, _ = lapsing_handoff(tmp_path, monkeypatch)
    put, real = [], a.state.store.outbox_put
    monkeypatch.setattr(a.state.store, "outbox_put", lambda rows: (put.extend(rows), real(rows))[1])
    lapse(a, call)
    assert [r for k, r in put if k == "chain" and '"expired"' in r]
    assert not [r for _, r in put if "C1001" in r]
    (ref,) = a.state.bank.execute("SELECT ref FROM customer_refs WHERE customer_id='C1001'").fetchone()
    assert [r["customer"] for r in lapse_rows(chain)] == [ref]


def test_a_chain_row_the_drain_could_not_write_stays_for_the_next_drain(tmp_path, monkeypatch):
    """The chain down at drain time: the row is kept (never deleted with the batch) and lands, once, on the next drain."""
    from synapse.audit.keys import KeyRing
    from synapse.audit.verify import verify_dir
    a, call, chain, keys = lapsing_handoff(tmp_path, monkeypatch)
    ch, real = a.state.chain, a.state.chain._put

    def down(e):
        if e.action == "call.handoff" and e.reason == "expired":
            raise OSError("disk")
        return real(e)
    monkeypatch.setattr(ch, "_put", down)
    lapse(a, call)  # the lapse commits; its chain row cannot be written
    assert lapse_rows(chain) == [] and [k for _, k, _ in a.state.store.outbox_rows()][:1] == ["chain"]  # it, and the rows after it
    monkeypatch.setattr(ch, "_put", real)
    record(a, call)  # the next change drains it
    assert len(lapse_rows(chain)) == 1 and a.state.store.outbox_rows() == []
    assert [r["outcome"] for r in audit_rows(tmp_path) if r["action"] == "handoff"].count("expired") == 1
    ch.close()
    rep = verify_dir(chain, KeyRing(keys))
    assert rep.ok, rep.error
