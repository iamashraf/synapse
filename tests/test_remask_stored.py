import importlib.util
import json
import sqlite3
import stat
from pathlib import Path

import pytest

from synapse.callstate.store import CALLS, EVENTS
from synapse.guard import mask_display

spec = importlib.util.spec_from_file_location("remask_stored", Path(__file__).resolve().parent.parent / "scripts" / "remask_stored.py")
remask = importlib.util.module_from_spec(spec)
spec.loader.exec_module(remask)

CLEAR = "my pin is 482"  # a short PIN the older masker let through
ID = "a" * 32  # a call id: a 32-hex run that mask_display would rewrite if it were ever passed through it


def memory_json(**kw):
    base = {"intent": "", "facts": {}, "done": [], "pending": [], "tier": "unverified", "active": "front_door", "hops": 0, "summary": ""}
    return json.dumps({**base, **kw})


@pytest.fixture
def dbs(tmp_path):
    state, mem = tmp_path / "state.db", tmp_path / "memory.db"
    db = sqlite3.connect(state)
    db.execute(CALLS)
    db.execute(EVENTS)
    tr = json.dumps([{"seq": 1, "at": "t", "who": "caller", "text": CLEAR}, {"seq": 2, "at": "t", "who": "agent", "text": "thanks"}])
    rec = memory_json(intent="cvv 482", summary=CLEAR, done=[CLEAR], facts={"k": CLEAR})
    db.execute("INSERT INTO calls(id, room, state, transcript, record, worker_hash, keypad_hash) VALUES(?,?,?,?,?,?,?)",
               (ID, "room", "ended", tr, rec, "wh", "kh"))
    db.execute("INSERT INTO call_events(call_id, at, kind, data) VALUES(?,?,?,?)", (ID, "t", "call.transcript", json.dumps({"who": "caller", "text": CLEAR})))
    db.execute("INSERT INTO call_events(call_id, at, kind, data) VALUES(?,?,?,?)", (ID, "t", "call.moved", json.dumps({"to": ID})))
    db.commit()
    db.close()
    db = sqlite3.connect(mem)
    db.execute("CREATE VIRTUAL TABLE mem USING fts5(text, customer_id UNINDEXED, kind UNINDEXED, ts UNINDEXED)")
    db.execute("INSERT INTO mem(text, customer_id, kind, ts) VALUES(?,?,?,?)", (CLEAR, "c1", "summary", "2026-01-01T00:00:00"))
    db.commit()
    db.close()
    return state, mem


def read(path, sql):
    with sqlite3.connect(path) as db:
        return db.execute(sql).fetchall()


def test_the_fixture_text_really_is_changed_by_the_masker():
    assert mask_display(CLEAR) != CLEAR


def test_dry_run_counts_and_changes_nothing_and_prints_no_values(dbs):
    state, mem = dbs
    before = (read(state, "SELECT * FROM calls"), read(mem, "SELECT * FROM mem"))
    report = remask.run(str(state), str(mem))
    assert report["rows_changed"] == 3  # the call row, the transcript event, the memory row
    assert (read(state, "SELECT * FROM calls"), read(mem, "SELECT * FROM mem")) == before
    assert "482" not in json.dumps(report)


def test_apply_masks_every_field_and_a_second_run_changes_nothing(dbs, tmp_path):
    state, mem = dbs
    bak = tmp_path / "bak"
    bak.mkdir()
    remask.run(str(state), str(mem), apply=True, backup_dir=str(bak))
    blob = json.dumps(read(state, "SELECT transcript, record FROM calls") + read(state, "SELECT data FROM call_events") + read(mem, "SELECT text FROM mem"))
    assert "482" not in blob
    again = remask.run(str(state), str(mem), apply=True, backup_dir=str(bak))
    assert again["rows_changed"] == 0
    assert remask.run(str(state), str(mem))["rows_changed"] == 0


def test_ids_hashes_and_other_events_are_never_touched(dbs, tmp_path):
    state, mem = dbs
    remask.run(str(state), str(mem), apply=True, backup_dir=str(tmp_path))
    assert read(state, "SELECT id, room, worker_hash, keypad_hash FROM calls") == [(ID, "room", "wh", "kh")]
    assert read(state, "SELECT call_id, data FROM call_events WHERE kind='call.moved'") == [(ID, json.dumps({"to": ID}))]
    assert read(mem, "SELECT customer_id, kind, ts FROM mem") == [("c1", "summary", "2026-01-01T00:00:00")]


def test_masked_text_is_cut_to_the_writers_limit(dbs):
    state, mem = dbs
    long = ("pin 482 " * 100)[:500]  # 500 chars; each mask "[number withheld]" is longer than "482"
    db = sqlite3.connect(state)
    db.execute("UPDATE calls SET transcript=?", (json.dumps([{"seq": 1, "at": "t", "who": "caller", "text": long}]),))
    db.commit()
    db.close()
    report = remask.run(str(state), None, apply=True, backup_dir=str(state.parent))
    text = json.loads(read(state, "SELECT transcript FROM calls")[0][0])[0]["text"]
    assert len(text) <= remask.MAX_TEXT and "482" not in text
    assert report["state"]["calls.transcript"]["cut"] == 1


def test_apply_writes_0600_backups_that_hold_the_old_data(dbs, tmp_path):
    state, mem = dbs
    remask.run(str(state), str(mem), apply=True, backup_dir=str(tmp_path))
    for name in ("state.db.bak", "memory.db.bak"):
        assert stat.S_IMODE((tmp_path / name).stat().st_mode) == 0o600
    assert "482" in json.dumps(read(tmp_path / "state.db.bak", "SELECT transcript FROM calls"))


def test_apply_without_a_backup_dir_is_refused(dbs):
    with pytest.raises(SystemExit):
        remask.run(str(dbs[0]), None, apply=True)
