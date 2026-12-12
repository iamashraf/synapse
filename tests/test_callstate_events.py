import inspect
import os
import sqlite3

import pytest

from synapse.callmemory import CallMemory
from synapse.callstate import store as store_mod
from synapse.callstate.store import Store


def ev(i=1, call_id="c1", trace_id="t1", kind="k", data=None):
    return {"call_id": call_id, "trace_id": trace_id, "at": f"2026-01-01T00:00:{i % 60:02d}Z", "kind": kind,
            "data": data if data is not None else {"i": i}}


def call(cid="c1", **extra):
    return {"id": cid, "room": f"call-{cid}", "state": "unverified", "customer_id": None, "keypad_hash": "kh",
            "worker_hash": "wh", "record": CallMemory(), "pending": None, "pending_handoff": None, "dispatches": 1,
            "agent_seen": False, "caller_seen": False, "created_at": 1.0, **extra}


@pytest.mark.sqlite_only("upgrade of a hand-built old .db file")
def test_old_file_migrates_once_and_old_rows_load_empty(tmp_path):
    db = tmp_path / "old.db"
    old = sqlite3.connect(db)
    old.execute("""CREATE TABLE calls(id TEXT PRIMARY KEY, room TEXT, state TEXT, customer_id TEXT, keypad_hash TEXT,
        worker_hash TEXT, record TEXT, pending TEXT, pending_handoff TEXT, dispatches INT, agent_seen INT,
        caller_seen INT, created_at REAL, flow TEXT)""")
    old.execute("INSERT INTO calls VALUES('c1','call-c1','unverified',NULL,'kh','wh',?,NULL,NULL,1,0,0,1.0,NULL)",
                (CallMemory().model_dump_json(),))
    old.commit()
    old.close()

    def shape(s):
        cols = [r[1] for r in s.conn.execute("PRAGMA table_info(calls)")]
        tables = [r[0] for r in s.conn.execute("SELECT name FROM sqlite_master WHERE name='call_events'")]
        return cols.count("transcript"), cols.count("trace_id"), tables
    s = Store(str(db))
    assert shape(s) == (1, 1, ["call_events"])
    row = s.load_calls()["c1"]
    assert row["transcript"] == [] and row["trace_id"] is None
    s.conn.close()
    again = Store(str(db))
    assert shape(again) == (1, 1, ["call_events"]) and list(again.load_calls()) == ["c1"]


def test_transcript_and_trace_id_round_trip(tmp_path):
    s = Store(str(tmp_path / "s.db"))
    with s.tx():
        s.save_call(call("a"))
        s.save_call(call("b", transcript=[{"who": "caller", "text": "hi"}], trace_id="tr-b"))
    got = s.load_calls()
    assert got["a"]["transcript"] == [] and got["a"]["trace_id"] is None
    assert got["b"]["transcript"] == [{"who": "caller", "text": "hi"}] and got["b"]["trace_id"] == "tr-b"


def test_add_events_standalone_and_read_back(tmp_path):
    s = Store(str(tmp_path / "s.db"))
    assert s.last_seq() == 0
    s.add_events([ev(1), ev(2, trace_id=None)])
    items, nxt, gap = s.events_after(0)
    assert [i["seq"] for i in items] == [1, 2] and nxt == 2 and gap is False and s.last_seq() == 2
    assert items[0] == {"seq": 1, "call_id": "c1", "trace_id": "t1", "at": "2026-01-01T00:00:01Z", "kind": "k",
                        "data": {"i": 1}}
    assert items[1]["trace_id"] is None


def test_add_events_rolls_back_with_the_tx(tmp_path):
    s = Store(str(tmp_path / "s.db"))
    with pytest.raises(RuntimeError):
        with s.tx():
            s.save_call(call("c1"))
            s.add_events([ev(1)])
            raise RuntimeError("boom")
    assert s.load_calls() == {} and s.last_seq() == 0
    with s.tx():
        s.save_call(call("c1"))
        s.add_events([ev(1)])
    assert list(s.load_calls()) == ["c1"] and [e["seq"] for e in s.events_after(0)[0]] == [s.last_seq()]
    # SQLite reuses the rolled-back seq (1); a Postgres identity does not (2): a gap a cursor never waits on (lock-design 3)
    assert s.last_seq() == (2 if os.environ.get("STORE_BACKEND") == "postgres" else 1)


def test_add_events_validates_rows(tmp_path):
    s = Store(str(tmp_path / "s.db"))
    good = ev(1)
    for bad in ({**good, "extra": 1}, {k: v for k, v in good.items() if k != "kind"}):
        with pytest.raises(ValueError):
            s.add_events([good, bad])
    assert s.last_seq() == 0  # the good row before a bad one did not land


def test_cap_keeps_the_newest_20000(tmp_path, monkeypatch):
    monkeypatch.setattr(store_mod, "TRIM_EVERY", 1)  # trim on every write: the cap is exact
    s = Store(str(tmp_path / "s.db"))
    s.add_events([ev(i) for i in range(20005)])
    assert s.last_seq() == 20005
    n, lo = s.conn.execute("SELECT COUNT(*), MIN(seq) FROM call_events").fetchone()
    assert n == 20000 and lo == 6


def test_paging_next_seq_and_gap(tmp_path):
    s = Store(str(tmp_path / "s.db"))
    s.add_events([ev(i) for i in range(1, 11)])
    items, nxt, gap = s.events_after(0, limit=4)
    assert [i["seq"] for i in items] == [1, 2, 3, 4] and nxt == 4 and not gap
    items, nxt, gap = s.events_after(4, limit=0)  # clamped up to 1
    assert [i["seq"] for i in items] == [5] and nxt == 5
    items, nxt, gap = s.events_after(10)
    assert items == [] and nxt == 10 and not gap
    assert len(s.events_after(0, limit=5000)[0]) == 10  # clamped to 1000, only 10 exist
    with s.tx():
        s.conn.execute("DELETE FROM call_events WHERE seq <= 5")  # as the cap would
    assert s.events_after(0)[2] is False  # seq 0 never gaps
    assert s.events_after(5)[2] is False  # oldest retained is 6: nothing missed
    items, nxt, gap = s.events_after(4)
    assert gap is True and items[0]["seq"] == 6 and nxt == 10


def test_seq_order_is_stable_across_reopen(tmp_path):
    p = str(tmp_path / "s.db")
    s = Store(p)
    s.add_events([ev(1), ev(2)])
    s.conn.close()
    s = Store(p)
    s.add_events([ev(3)])
    assert [i["seq"] for i in s.events_after(0)[0]] == [1, 2, 3]


def test_delete_call_removes_the_call_and_only_its_events(tmp_path):
    s = Store(str(tmp_path / "s.db"))
    with s.tx():
        s.save_call(call("c1"))
        s.save_call(call("c2"))
    s.add_events([ev(1, call_id="c1"), ev(2, call_id="c2")])
    with s.tx():
        s.delete_call("c1")
    assert list(s.load_calls()) == ["c2"]
    assert [i["call_id"] for i in s.events_after(0)[0]] == ["c2"]


def test_delete_call_removes_only_that_calls_tries(tmp_path):
    s = Store(str(tmp_path / "s.db"))  # a bare store has the table: delete_call must not raise "no such table"
    with s.tx():
        s.save_call(call("c1"))
        s.save_call(call("c2"))
        s.conn.executemany("INSERT INTO call_tries VALUES(?,?)", [("c1", "C1001"), ("c2", "C1001")])
    with s.tx():
        s.delete_call("c1")
    assert s.conn.execute("SELECT call_id FROM call_tries").fetchall() == [("c2",)]


def test_the_retention_sweep_drops_tries_of_old_and_missing_calls(tmp_path):
    from datetime import datetime, timezone
    now = datetime(2026, 6, 1, tzinfo=timezone.utc)
    s = Store(str(tmp_path / "s.db"))
    with s.tx():
        s.save_call(call("old", created_at=now.timestamp() - 30 * 86400 - 1))
        s.save_call(call("edge", created_at=now.timestamp() - 30 * 86400))  # exactly at the cutoff: kept
        s.save_call(call("new", created_at=now.timestamp() - 86400))
        s.conn.executemany("INSERT INTO call_tries VALUES(?,'C1001')", [("old",), ("edge",), ("new",), ("gone",)])
    s.purge_old_tries(now, 30)
    assert sorted(s.conn.execute("SELECT call_id FROM call_tries").fetchall()) == [("edge",), ("new",)]


def test_odd_ids_come_out_unchanged_and_are_not_sql(tmp_path):
    s = Store(str(tmp_path / "s.db"))
    cid = "x'); DROP TABLE calls;--é\n\"" + "z" * 5000
    tid = "t\x00'\\%_;" + "q" * 3000
    with s.tx():
        s.save_call(call(cid, trace_id=tid))
    s.add_events([ev(1, call_id=cid, trace_id=tid, kind="k'--", data={"s": cid})])
    item = s.events_after(0)[0][0]
    if os.environ.get("STORE_BACKEND") == "postgres":  # Postgres text cannot hold NUL: it is stored as U+FFFD (pgconn._NulSafeStr)
        tid = tid.replace("\x00", "\ufffd")
    assert (item["call_id"], item["trace_id"], item["kind"], item["data"]) == (cid, tid, "k'--", {"s": cid})
    assert s.load_calls()[cid]["trace_id"] == tid
    with s.tx():
        s.delete_call(cid)
    assert s.load_calls() == {} and s.events_after(0)[0] == []


def test_no_sql_is_formatted_from_caller_values():
    src = inspect.getsource(store_mod.Store.add_events) + inspect.getsource(store_mod.Store.events_after) \
        + inspect.getsource(store_mod.Store.delete_call)
    assert "f\"" not in src and "f'" not in src and ".format(" not in src and "%s" not in src
