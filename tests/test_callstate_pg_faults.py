"""B1.5 fault suite on Postgres (lock-design section 5): a kill with the write lock held, a session killed mid-handler, the idle
kill, a black-holed server and a database restart under load. Each ends in 503 at worst, never a hang or a wrong state, and the
next request works.

STORE_BACKENDS=postgres. The pause and restart tests also need CALLSTATE_PG_TEST_CONTAINER: the throwaway container's name."""
import asyncio
import os
import subprocess
import threading
import time

import httpx
import pytest
from fastapi.testclient import TestClient

from synapse.callstate import pgconn
from synapse.callstate.app import create_app
from synapse.callstate.limits import InMemoryCallLimiter
from synapse.callstate.store import Store
from test_callstate_store import action, crash, make_app, record, status

ORIGIN = "http://127.0.0.1:8800"
CONTAINER = os.environ.get("CALLSTATE_PG_TEST_CONTAINER")


@pytest.fixture(autouse=True)
def postgres_only():
    if os.environ.get("STORE_BACKEND") != "postgres":
        pytest.skip("Postgres faults: run with STORE_BACKENDS=postgres")


class Disp:
    def dispatch(self, agent_name, room, metadata):
        pass

    def delete_room(self, room):
        pass


def chat_call(app, c):
    r = c.post("/calls", json={"channel": "chat"})
    assert r.status_code == 200, r.text
    cid = r.json()["call_id"]
    return cid, {"Authorization": f"Bearer {app.state.calls[cid]['worker_token']}"}


def stuck_sessions() -> list:
    """Sessions idle in a transaction that hold this call-state's write lock: a store transaction takes K_WRITE first, and
    other tests on the same server (other schemas) hold transactions open of their own."""
    admin = pgconn.connect()
    try:
        return admin.execute("SELECT a.pid, a.state FROM pg_stat_activity a JOIN pg_locks l ON l.pid = a.pid "
                             "WHERE a.datname = current_database() AND a.state LIKE 'idle in transaction%%' AND a.pid <> pg_backend_pid() "
                             "AND l.locktype = 'advisory' AND l.classid = %s AND l.objid = %s AND l.granted",
                             pgconn.lock_key(pgconn.K_WRITE)).fetchall()
    finally:
        admin.close()


def k_write_is_free() -> bool:
    conn = pgconn.connect(limits={"lock_timeout": "1s"})
    try:
        conn.execute("BEGIN; SELECT pg_advisory_xact_lock(%d, %d); COMMIT" % pgconn.lock_key(pgconn.K_WRITE))
        return True
    except pgconn.psycopg.errors.LockNotAvailable:
        return False
    finally:
        conn.close()


def test_a_kill_with_the_write_lock_held_leaves_nothing_behind(tmp_path):
    call = crash(tmp_path, "after_claim")
    assert not stuck_sessions() and k_write_is_free()  # the server ended the dead process's transaction with its socket
    b = make_app(tmp_path)
    assert status(b, "CARD-1001-A") == "active" and record(b, call)["pending"] == ["freeze debit card"]
    assert action(b, call, "confirm_freeze").status_code == 200 and action(b, call, "freeze_card").status_code == 200
    assert status(b, "CARD-1001-A") == "frozen"


def once_inside_the_transaction(monkeypatch, do):
    """Run `do(store)` once, right after the next change claims its row (the write lock held, the handler not yet run)."""
    real = Store.claim

    def claim(self, *a):
        out = real(self, *a)
        monkeypatch.setattr(Store, "claim", real)
        do(self)
        return out
    monkeypatch.setattr(Store, "claim", claim)


def test_a_session_killed_mid_handler_is_503_and_the_next_request_works(tmp_path, monkeypatch):
    app = create_app(dispatcher=Disp(), audit_path=str(tmp_path / "a.jsonl"), watch=False)
    c = TestClient(app, base_url=ORIGIN, headers={"Origin": ORIGIN})
    cid, w = chat_call(app, c)

    def kill(store):
        admin = pgconn.connect()
        admin.execute("SELECT pg_terminate_backend(%s)", (store.conn._conn.info.backend_pid,))
        admin.close()
    once_inside_the_transaction(monkeypatch, kill)
    before = app.state.calls[cid]
    assert c.post(f"/calls/{cid}/caller_joined", headers=w, json={"sid": "PA_1"}).status_code == 503
    assert app.state.calls[cid] is before and k_write_is_free() and not app.state.lock._is_owned()
    assert c.post(f"/calls/{cid}/caller_joined", headers=w, json={"sid": "PA_1"}).status_code == 200  # a new connection


def test_a_handler_past_the_idle_limit_is_killed_and_frees_the_lock(tmp_path, monkeypatch):
    monkeypatch.setitem(pgconn.SESSION_LIMITS, "idle_in_transaction_session_timeout", "1s")
    app = create_app(dispatcher=Disp(), audit_path=str(tmp_path / "a.jsonl"), watch=False)
    c = TestClient(app, base_url=ORIGIN, headers={"Origin": ORIGIN})
    cid, w = chat_call(app, c)
    once_inside_the_transaction(monkeypatch, lambda store: time.sleep(1.6))
    assert c.post(f"/calls/{cid}/caller_joined", headers=w, json={"sid": "PA_1"}).status_code == 503
    assert k_write_is_free() and not stuck_sessions()
    assert c.post(f"/calls/{cid}/caller_joined", headers=w, json={"sid": "PA_1"}).status_code == 200


def test_a_statement_past_the_client_deadline_is_cut_and_frees_the_lock(monkeypatch, clock_bound):
    """The server still answers but too late (or never: frozen behind a proxy that ACKs). Before the deadline existed the
    caller waited for the server; now the socket is cut at the client's bound and the lock is free."""
    monkeypatch.setattr(pgconn, "DEADLINE_S", 1.0)
    lock = threading.RLock()
    conn = pgconn.PgConn(lambda: pgconn.connect(limits={"statement_timeout": "60s"}), lock)
    conn.execute("SELECT 1")
    monkeypatch.setattr(conn, "_deadline", 1.0)
    t0 = time.monotonic()
    with pytest.raises(pgconn.psycopg.OperationalError):
        conn.execute("SELECT pg_sleep(8)")
    took = time.monotonic() - t0
    assert not clock_bound or took < 3, took
    assert not lock._is_owned() and conn.execute("SELECT 2").fetchone() == (2,)  # a new connection
    conn.close()


def podman(*args):
    subprocess.run(["podman", *args, CONTAINER], check=True, capture_output=True, timeout=60)


def wait_ready(seconds=60):
    """Until the restarted server accepts connections (after its crash recovery), bounded."""
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        try:
            pgconn.connect().close()
            return
        except pgconn.psycopg.OperationalError:
            time.sleep(0.5)
    raise AssertionError("the server did not come back")


@pytest.mark.skipif(not CONTAINER, reason="needs CALLSTATE_PG_TEST_CONTAINER (the throwaway server)")
def test_a_black_holed_server_fails_within_the_socket_bound_and_recovers(tmp_path, clock_bound):
    app = create_app(dispatcher=Disp(), audit_path=str(tmp_path / "a.jsonl"), watch=False)
    c = TestClient(app, base_url=ORIGIN, headers={"Origin": ORIGIN})
    cid, w = chat_call(app, c)
    got = {}

    def request():
        t0 = time.monotonic()
        got["status"] = c.post(f"/calls/{cid}/caller_joined", headers=w, json={"sid": "PA_1"}).status_code
        got["took"] = time.monotonic() - t0
    podman("pause")
    try:
        t = threading.Thread(target=request, daemon=True)
        t.start()
        t.join(60)  # bounded here too: the unpause below must always run
    finally:
        podman("unpause")
    print(f"\nblack-holed: {got}")
    # the client deadline (15 s) cuts the socket, then one reconnect is bounded by connect_timeout (3 s)
    assert got.get("status") == 503, got
    assert not clock_bound or got["took"] < 25, got
    assert not app.state.lock._is_owned()
    for _ in range(3):  # the singleton probe may meet the dead socket once first
        if c.get("/healthz").status_code == 200:
            break
    assert c.get("/healthz").status_code == 200
    assert c.post(f"/calls/{cid}/caller_joined", headers=w, json={"sid": "PA_1"}).status_code == 200


@pytest.mark.skipif(not CONTAINER, reason="needs CALLSTATE_PG_TEST_CONTAINER (the throwaway server)")
def test_a_database_restart_under_load_gives_only_503s_and_everything_works_after(tmp_path):
    admin = pgconn.connect()
    deadlocks0 = admin.execute("SELECT deadlocks FROM pg_stat_database WHERE datname = current_database()").fetchone()[0]
    admin.close()
    app = create_app(dispatcher=Disp(), audit_path=str(tmp_path / "a.jsonl"), watch=False,
                     limiter=InMemoryCallLimiter(100000, 60.0, 20, 600.0, 100, 60))
    statuses: list[int] = []
    restarted = threading.Event()

    async def one(c, i):
        while not restarted.is_set() or len(statuses) < 400:
            r = await c.post("/calls", json={"channel": "chat"})
            statuses.append(r.status_code)
            if r.status_code != 200:
                await asyncio.sleep(0.05)
                continue
            cid, key = r.json()["call_id"], {"X-Keypad-Token": r.json()["keypad_token"]}
            for n in range(3):
                statuses.append((await c.post(f"/calls/{cid}/messages", json={"text": f"hi {n}"}, headers=key)).status_code)
            statuses.append((await c.post(f"/calls/{cid}/end", headers=key)).status_code)
            if restarted.is_set() and len(statuses) > 800:
                return

    def restart():
        time.sleep(1.0)
        podman("restart")
        wait_ready()
        restarted.set()

    async def run():
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=ORIGIN, headers={"Origin": ORIGIN},
                                         timeout=60) as c:
                t = threading.Thread(target=restart)
                t.start()
                await asyncio.wait_for(asyncio.gather(*(one(c, i) for i in range(20))), 180)
                t.join()
    asyncio.run(run())
    seen = {s: statuses.count(s) for s in set(statuses)}
    print(f"\nrestart under load: statuses {seen}")
    assert set(seen) <= {200, 409, 429, 503} and seen.get(503, 0) > 0  # the restart was felt, as 503 only
    c = TestClient(app, base_url=ORIGIN, headers={"Origin": ORIGIN})
    for _ in range(3):
        if c.get("/healthz").status_code == 200:
            break
    assert c.get("/healthz").status_code == 200
    live = [k for k, v in app.state.calls.items() if v["state"] != "ended"]  # hang-ups that met a 503 left these live: the cap is full
    assert live
    for cid in live:  # every call the outage left behind still answers and still ends
        w = {"Authorization": f"Bearer {app.state.calls[cid]['worker_token']}"}
        assert c.get(f"/calls/{cid}/state", headers=w).status_code == 200
        assert c.post(f"/calls/{cid}/closed", headers=w, json={"reason": "closed"}).status_code in (200, 204)
    cid, w = chat_call(app, c)  # a slot is free again
    assert c.post(f"/calls/{cid}/caller_joined", headers=w, json={"sid": "PA_9"}).status_code == 200
    admin = pgconn.connect()
    try:
        assert admin.execute("SELECT deadlocks FROM pg_stat_database WHERE datname = current_database()").fetchone()[0] == deadlocks0
    finally:
        admin.close()
