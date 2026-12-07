"""B1.4 on Postgres: each constraint refuses a write that breaks the lock rule on purpose, the calls.ver tripwire refuses a stale
cache, and a lost COMMIT reply converges (the change applied once, or not at all) with its audit rows written once.

Runs only with STORE_BACKENDS=postgres (tests/conftest.py)."""
import json
import os

import psycopg
import pytest
from fastapi.testclient import TestClient

from synapse.callstate import pgconn
from synapse.callstate.app import create_app

ORIGIN = "http://127.0.0.1:8800"


@pytest.fixture(autouse=True)
def postgres_only():
    if os.environ.get("STORE_BACKEND") != "postgres":
        pytest.skip("Postgres constraints: run with STORE_BACKENDS=postgres")


class Disp:
    def dispatch(self, agent_name, room, metadata):
        pass

    def delete_room(self, room):
        pass


@pytest.fixture
def world(tmp_path, monkeypatch):
    monkeypatch.setenv("ESCALATION_HUMANS", "1")
    app = create_app(dispatcher=Disp(), audit_path=str(tmp_path / "a.jsonl"), watch=False)
    return app, TestClient(app, base_url=ORIGIN, headers={"Origin": ORIGIN}), tmp_path / "a.jsonl"


def refused(app, sql, params=()):
    """Write in a transaction of call-state's own connection; the database's answer."""
    store = app.state.store
    with pytest.raises(psycopg.IntegrityError) as e:
        with app.state.lock, store.tx():
            store.conn.execute(sql, params)
    return type(e.value).__name__


@pytest.mark.parametrize("sql, params, why", [
    ("INSERT INTO card_orders(card_id, customer_id) VALUES('CARD-1001-A','C1001'),('CARD-1001-A','C1001')", (), "UniqueViolation"),
    ("INSERT INTO otp(call_id, customer_id, code_hash, expires_at) VALUES('c1','C1001',NULL,1),('c1','C1001',NULL,2)", (), "UniqueViolation"),
    ("INSERT INTO otp(call_id, customer_id, code_hash, expires_at, attempts) VALUES('c2','C1001',NULL,1,-1)", (), "CheckViolation"),
    ("UPDATE customers SET failures=-1 WHERE id='C1001'", (), "CheckViolation"),
    ("UPDATE customers SET voice_failures=-1 WHERE id='C1001'", (), "CheckViolation"),
    ("UPDATE customers SET dob_failures=-1 WHERE id='C1001'", (), "CheckViolation"),
])
def test_bank_constraints_refuse(world, sql, params, why):
    app, _, _ = world
    assert refused(app, sql, params) == why


def test_two_used_codes_of_one_call_are_allowed(world):
    app, _, _ = world
    with app.state.lock, app.state.store.tx():  # only a live code is unique: the history of used ones stays
        app.state.store.conn.execute("INSERT INTO otp(call_id, customer_id, expires_at, used) VALUES('c1','C1001',1,1),('c1','C1001',2,1)")


def esc_row(eid, call_id, state, offered_to=None):
    return (f"INSERT INTO escalations(eid, call_id, state, offered_to, snapshot, declined_by) "
            f"VALUES('{eid}','{call_id}','{state}',{'NULL' if offered_to is None else repr(offered_to)},'{{}}','[]')")


def test_escalation_constraints_refuse(world):
    app, _, _ = world
    assert refused(app, esc_row("e1", "c1", "queued") + ";" + esc_row("e2", "c1", "live")) == "UniqueViolation"
    assert refused(app, esc_row("e3", "c2", "offered", "ann") + ";" + esc_row("e4", "c3", "offered", "ann")) == "UniqueViolation"
    with app.state.lock, app.state.store.tx():  # a closed row and an open one of the same call: a transfer's result
        app.state.store.conn.execute(esc_row("e5", "c4", "closed") + ";" + esc_row("e6", "c4", "queued"))


def test_one_open_takeover_row_per_call(world):
    app, _, _ = world
    cols = "id, call_id, kind, tool, args, approvers, edit, opened_at, deadline, lease_s, version, state"
    row = "('{}','c1','takeover','takeover','{{}}','[]','[]',1,1,30,1,'claimed')"
    assert refused(app, f"INSERT INTO hitl_reviews({cols}) VALUES{row.format('r1')},{row.format('r2')}") == "UniqueViolation"


def new_call(app, c):
    call = c.post("/calls", json={"channel": "chat"}).json()
    return call["call_id"], {"Authorization": f"Bearer {app.state.calls[call['call_id']]['worker_token']}"}


def test_a_row_changed_behind_the_cache_is_refused_and_changes_nothing(world):
    app, c, _ = world
    cid, w = new_call(app, c)
    other = pgconn.connect()  # another writer: a second process, or a tool that should not touch calls
    try:
        other.execute("UPDATE calls SET ver = ver + 1, state = 'ended' WHERE id = %s", (cid,))
    finally:
        other.close()
    before = app.state.store.conn.execute("SELECT state, ver FROM calls WHERE id=?", (cid,)).fetchone()
    for _ in range(2):  # the cache is stale until a restart: every change of this call is refused
        assert c.get(f"/calls/{cid}/state", headers=w).status_code == 503
    assert app.state.store.conn.execute("SELECT state, ver FROM calls WHERE id=?", (cid,)).fetchone() == before


def lose_commit_reply(monkeypatch, landed: bool):
    """The next COMMIT on call-state's connection: run it (landed) or not, then the socket dies before the reply is read."""
    real = pgconn.PgConn.execute

    def execute(self, sql, params=()):
        if pgconn._word(sql) != "COMMIT":
            return real(self, sql, params)
        monkeypatch.setattr(pgconn.PgConn, "execute", real)
        if landed:
            real(self, sql, params)
        else:
            self._conn.close()  # the server rolls the open transaction back
            self._settle(True)
        if not self._conn.closed:
            self._conn.close()
        raise pgconn.CommitUnknown("connection lost after COMMIT was sent")
    monkeypatch.setattr(pgconn.PgConn, "execute", execute)


@pytest.mark.parametrize("landed", [True, False])
def test_a_lost_commit_reply_converges_and_audits_once(world, monkeypatch, landed):
    app, c, audit = world
    cid, w = new_call(app, c)
    ver0 = app.state.vers[cid]
    lose_commit_reply(monkeypatch, landed)
    r = c.post(f"/calls/{cid}/caller_joined", headers=w, json={"sid": "PA_1"})
    assert r.status_code == 503
    stored = app.state.store.ver_of(cid)
    assert stored == (ver0 + 1 if landed else ver0)
    sid = {"X-Caller-Sid": "PA_1"} if landed else {}  # a landed join bound the caller's sid
    assert c.get(f"/calls/{cid}/state", headers={**w, **sid}).status_code == 200  # the next change resolves it first, then runs
    assert app.state.vers[cid] == app.state.store.ver_of(cid)
    lines = [json.loads(l) for l in audit.read_text().splitlines() if l.strip()]
    joins = [l for l in lines if l.get("call_id") == cid and l.get("action") == "caller_joined"]
    assert len(joins) == (1 if landed else 0)  # written once when it landed, never when it did not


def test_nul_in_caller_text_neither_fails_the_write_nor_poisons_json_reads(world):
    app, _, _ = world
    store = app.state.store
    with app.state.lock, store.tx():
        store.add_events([{"call_id": "c1", "trace_id": "t\x00", "at": "2026-12-06T00:00:00Z", "kind": "call.signal",
                           "data": {"name": "risk\x00", "value": "high\x00"}}])
        store.add_events([{"call_id": "c1", "trace_id": None, "at": "2026-12-06T00:00:01Z", "kind": "call.signal",
                           "data": {"name": "risk\x00", "value": "low"}, "replaces": "name"}])  # json_extract over a \u0000 row
    assert store.latest_signals() == [("c1", "risk�", "low", "2026-12-06T00:00:01Z")]
    assert store.events_after(0)[0][0]["data"] == {"name": "risk\x00", "value": "low"}  # the JSON text keeps its escape


def test_the_purge_transaction_gets_its_60_s_cap_and_nothing_after_it_does(world):
    app, _, _ = world
    store = app.state.store
    with store._long_tx(), store.tx():
        assert store.conn.execute("SHOW transaction_timeout").fetchone() == ("1min",)
    assert store.conn.execute("SHOW transaction_timeout").fetchone() == ("30s",)
