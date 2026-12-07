import sqlite3

import pytest

from synapse.callmemory import CallMemory
from synapse.callstate.store import Store


def call(cid="c1", **extra):
    return {"id": cid, "room": f"call-{cid}", "state": "unverified", "customer_id": None, "keypad_hash": "kh",
            "worker_hash": "wh", "record": CallMemory(), "pending": None, "pending_handoff": None, "dispatches": 1,
            "agent_seen": False, "caller_seen": False, "created_at": 1.0, **extra}


def ended(cid="c1", reason="hangup", at=5.0, **extra):
    return call(cid, state="ended", ended_reason=reason, ended_at=at, **extra)


def test_reason_and_time_survive_reopen(tmp_path):
    db = str(tmp_path / "s.db")
    s = Store(db)
    with s.tx():
        s.save_call(call("live"))
        s.save_call(ended("c1", "closed", 7.5))
    s.conn.close()
    s = Store(db)
    assert list(s.load_calls()) == ["live"]
    assert s.load_calls()["live"]["ended_reason"] is None and s.load_calls()["live"]["ended_at"] is None
    got = s.load_ended()
    assert [c["id"] for c in got] == ["c1"] and got[0]["ended_reason"] == "closed" and got[0]["ended_at"] == 7.5
    assert got[0]["record"] == CallMemory() and got[0]["created_at"] == 1.0
    assert s.get_ended("c1") == got[0]
    assert s.get_ended("live") is None and s.get_ended("nope") is None


@pytest.mark.parametrize("bad", ["", "bogus", "Hangup"])
def test_non_enum_reason_refused_and_nothing_written(tmp_path, bad):
    s = Store(str(tmp_path / "s.db"))
    with pytest.raises(ValueError):
        s.save_call(ended("c1", bad))
    assert s.load_ended() == [] and s.load_calls() == {}


@pytest.mark.parametrize("reason", ["hangup", "closed", "expired"])
def test_each_enum_value_accepted(tmp_path, reason):
    s = Store(str(tmp_path / "s.db"))
    with s.tx():
        s.save_call(ended("c1", reason))
    assert s.get_ended("c1")["ended_reason"] == reason


def test_ended_without_reason_is_allowed(tmp_path):
    s = Store(str(tmp_path / "s.db"))
    with s.tx():
        s.save_call(call("c1", state="ended"))
    got = s.get_ended("c1")
    assert got["ended_reason"] is None and got["ended_at"] is None


@pytest.mark.sqlite_only("upgrade of a hand-built old .db file")
def test_migration_keeps_live_rows(tmp_path):
    db = tmp_path / "old.db"
    old = sqlite3.connect(db)
    old.execute("""CREATE TABLE calls(id TEXT PRIMARY KEY, room TEXT, state TEXT, customer_id TEXT, keypad_hash TEXT,
        worker_hash TEXT, record TEXT, pending TEXT, pending_handoff TEXT, dispatches INT, agent_seen INT,
        caller_seen INT, created_at REAL, flow TEXT, transcript TEXT NOT NULL DEFAULT '[]', trace_id TEXT)""")
    for cid in ("a", "b"):
        old.execute("INSERT INTO calls VALUES(?,?,'unverified',NULL,'kh','wh',?,NULL,NULL,1,0,0,1.0,NULL,'[]','t')",
                    (cid, f"call-{cid}", CallMemory().model_dump_json()))
    old.commit()
    old.close()

    def cols(s):
        return [r[1] for r in s.conn.execute("PRAGMA table_info(calls)")]
    s = Store(str(db))
    assert cols(s).count("ended_reason") == 1 and cols(s).count("ended_at") == 1
    live = s.load_calls()
    assert sorted(live) == ["a", "b"] and all(c["ended_reason"] is None and c["ended_at"] is None for c in live.values())
    s.conn.close()
    again = Store(str(db))
    assert cols(again).count("ended_reason") == 1 and sorted(again.load_calls()) == ["a", "b"]


def test_reason_is_written_in_the_same_tx_as_the_state(tmp_path):
    s = Store(str(tmp_path / "s.db"))
    with s.tx():
        s.save_call(call("c1"))
    with pytest.raises(RuntimeError):
        with s.tx():
            s.save_call(ended("c1", "hangup"))
            raise RuntimeError("boom")
    assert list(s.load_calls()) == ["c1"] and s.load_ended() == []
    assert s.load_calls()["c1"]["ended_reason"] is None
    with s.tx():
        s.save_call(ended("c1", "hangup"))
    assert s.get_ended("c1")["ended_reason"] == "hangup" and s.load_calls() == {}


def test_load_ended_order_and_limit(tmp_path):
    s = Store(str(tmp_path / "s.db"))
    with s.tx():
        s.save_call(ended("old", at=1.0, created_at=0.5))
        s.save_call(ended("tie_a", at=9.0, created_at=2.0))
        s.save_call(ended("tie_b", at=9.0, created_at=3.0))
        s.save_call(ended("new", at=10.0, created_at=0.1))
    assert [c["id"] for c in s.load_ended()] == ["new", "tie_b", "tie_a", "old"]
    assert [c["id"] for c in s.load_ended(2)] == ["new", "tie_b"]
    assert len(s.load_ended(0)) == 1 and len(s.load_ended(-5)) == 1
    assert len(s.load_ended(10**9)) == 4


def test_planted_id_comes_back_unchanged(tmp_path):
    cid = "x'); DROP TABLE calls;--"
    s = Store(str(tmp_path / "s.db"))
    with s.tx():
        s.save_call(ended(cid))
    assert s.get_ended(cid)["id"] == cid and [c["id"] for c in s.load_ended()] == [cid]
