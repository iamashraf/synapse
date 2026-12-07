"""The one shared SQLite connection under many threads: route reads, observer signal writes, chat inbound and a raw
transaction (as EscalationStore opens one) must not interleave on it."""
import random
import sys
import threading

from synapse.callmemory import CallMemory
from synapse.callstate.store import Store

THREADS, ROUNDS = 16, 150


def test_store_survives_concurrent_reads_and_writes(tmp_path, monkeypatch):
    monkeypatch.delenv("CALLSTATE_STRICT_TX", raising=False)  # its raw statements outside a transaction are the point
    store = Store(str(tmp_path / "s.db"))
    rec = CallMemory().model_dump_json()
    store.conn.execute("INSERT INTO calls(id, room, state, record, dispatches, agent_seen, caller_seen, created_at) "
                       "VALUES('live','r','active',?,0,0,0,1.0)", (rec,))
    for i in range(30):
        store.conn.execute("INSERT INTO calls(id, room, state, record, dispatches, agent_seen, caller_seen, created_at, ended_at) "
                           "VALUES(?,'r','ended',?,0,0,0,?,?)", (f"e{i}", rec, float(i), float(i)))
    store.conn.execute("CREATE TABLE side(n INT)")
    for i in range(40):
        store.add_events([{"call_id": "live", "trace_id": "t", "at": "2026-01-01T00:00:00Z", "kind": "k", "data": {"i": i}}])
    errors, sent, side = [], [], []
    start = threading.Barrier(THREADS)

    def signal(n):
        store.add_events([{"call_id": "live", "trace_id": "t", "at": "2026-01-01T00:00:01Z", "kind": "call.signal",
                           "data": {"name": f"s{n % 4}", "value": str(n)}, "replaces": "name"}])

    def inbound(n):
        try:
            sent.append(store.add_inbound_chat("live", f"m{n}")["id"])
        except ValueError as e:
            assert str(e) == "too many messages"

    def raw_tx(n):  # EscalationStore.tx's shape: a savepoint inside a transaction this thread holds, else its own
        nested = store.conn.in_transaction
        store.conn.execute("SAVEPOINT x" if nested else "BEGIN IMMEDIATE")
        store.conn.execute("INSERT INTO side VALUES(?)", (n,))
        store.conn.execute("RELEASE x" if nested else "COMMIT")
        side.append(n)

    def check_events(n):
        items, last, _ = store.events_after(0, 1000)
        assert len(items) >= 40 and last == items[-1]["seq"]

    def check_ended(n):
        assert len(store.load_ended()) == 30

    ops = [check_events, check_ended, lambda n: store.latest_signals(), lambda n: store.latest_interventions(),
           lambda n: store.last_seq(), lambda n: store.inbound_after("live", 0), lambda n: store.load_calls(),
           lambda n: store.conn.execute("SELECT COUNT(*) FROM calls").fetchone()[0], signal, inbound, raw_tx]

    def run(t):
        rnd = random.Random(t)
        try:
            start.wait()
            for i in range(ROUNDS):
                rnd.choice(ops)(t * ROUNDS + i)
        except BaseException as e:  # noqa: BLE001 - collected and asserted below
            errors.append(repr(e))

    old = sys.getswitchinterval()
    sys.setswitchinterval(1e-5)
    try:
        threads = [threading.Thread(target=run, args=(t,), daemon=True) for t in range(THREADS)]
        for th in threads:
            th.start()
        for th in threads:
            th.join(60)
    finally:
        sys.setswitchinterval(old)
    assert not any(th.is_alive() for th in threads), "deadlock"
    assert errors == [], errors[:5]
    assert not store.conn.in_transaction
    assert store.conn.execute("SELECT COUNT(*) FROM chat_inbound").fetchone()[0] == len(sent)
    assert sorted(r[0] for r in store.conn.execute("SELECT n FROM side")) == sorted(side)
    assert len(store.latest_signals()) == 4  # one row per name: each write replaced its older one
