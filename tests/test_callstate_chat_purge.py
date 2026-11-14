import json
import asyncio
import threading
from datetime import datetime, timedelta, timezone

from synapse.callstate.store import Store

NOW = datetime(2026, 6, 1, tzinfo=timezone.utc)
OLD = (NOW - timedelta(days=31)).strftime("%Y-%m-%dT%H:%M:%SZ")
NEW = (NOW - timedelta(days=29)).strftime("%Y-%m-%dT%H:%M:%SZ")


def seed(db):
    s = Store(str(db))
    c = s.conn
    lines = [{"seq": 0, "at": OLD, "who": "caller", "text": "OLDSECRET-xyz", "final": True},
             {"seq": 1, "at": NEW, "who": "agent", "text": "new text", "final": True}]
    c.execute("INSERT INTO calls(id, channel, transcript) VALUES('c1', 'chat', ?)", (json.dumps(lines),))
    for ts, text in ((OLD, "OLDCHAT-abc"), (NEW, "new chat")):
        c.execute("INSERT INTO chat_inbound(call_id, text, ts) VALUES('c1', ?, ?)", (text, ts))
    for at, kind, data in ((OLD, "call.transcript", {"who": "caller", "text": "OLDEVENT-qrs", "seq": 0, "final": True}),
                           (OLD, "call.transcript_update", {"who": "caller", "text": "OLDUPD-tuv", "seq": 0, "final": True}),
                           (OLD, "call.started", {"channel": "chat", "line": "x"}),
                           (NEW, "call.transcript", {"who": "agent", "text": "new event", "seq": 1, "final": True})):
        c.execute("INSERT INTO call_events(call_id, at, kind, data) VALUES('c1', ?, ?, ?)", (at, kind, json.dumps(data)))
    return s


def test_purge_blanks_old_text_keeps_the_rest_and_is_idempotent(tmp_path):
    s = seed(tmp_path / "s.db")
    assert s.purge_chat_text(NOW) == {"chat_inbound": 1, "transcript_lines": 1, "events": 2}
    assert [r[0] for r in s.conn.execute("SELECT text FROM chat_inbound")] == ["new chat"]
    lines = json.loads(s.conn.execute("SELECT transcript FROM calls WHERE id='c1'").fetchone()[0])
    assert lines[0] == {"seq": 0, "at": OLD, "who": "caller", "text": "", "final": True}
    assert lines[1]["text"] == "new text"
    ev = {r[0]: json.loads(r[1]) for r in s.conn.execute("SELECT seq, data FROM call_events")}
    assert [e.get("text") for e in ev.values()] == ["", "", None, "new event"]
    assert ev[1]["who"] == "caller" and ev[1]["seq"] == 0
    assert s.conn.execute("SELECT COUNT(*) FROM calls").fetchone()[0] == 1
    assert s.purge_chat_text(NOW) == {"chat_inbound": 0, "transcript_lines": 0, "events": 0}


def test_only_chat_text_goes_voice_and_per_turn_are_judged_by_channel(tmp_path):
    s = seed(tmp_path / "s.db")
    mixed = [{"seq": 0, "at": OLD, "who": "caller", "text": "chat turn", "final": True, "channel": "chat"},
             {"seq": 1, "at": OLD, "who": "agent", "text": "voice turn", "final": True, "channel": "voice"},
             {"seq": 2, "at": OLD, "who": "caller", "text": "untagged mixed", "final": True}]
    s.conn.execute("INSERT INTO calls(id, channel, transcript) VALUES('c2', 'chat+voice', ?)", (json.dumps(mixed),))
    s.conn.execute("INSERT INTO calls(id, channel, transcript) VALUES('c3', 'voice', ?)",
                   (json.dumps([{"seq": 0, "at": OLD, "who": "caller", "text": "old voice", "final": True}]),))
    for cid, ch, text in (("c2", "chat", "ev chat"), ("c2", "voice", "ev voice"), ("c3", "voice", "ev old voice")):
        s.conn.execute("INSERT INTO call_events(call_id, at, kind, data) VALUES(?, ?, 'call.transcript', ?)",
                       (cid, OLD, json.dumps({"who": "caller", "text": text, "channel": ch})))
    s.conn.execute("INSERT INTO call_events(call_id, at, kind, data) VALUES('c3', ?, 'call.transcript', ?)",
                   (OLD, json.dumps({"who": "caller", "text": "legacy voice event"})))  # no channel key: the call's own channel decides
    assert s.purge_chat_text(NOW) == {"chat_inbound": 1, "transcript_lines": 2, "events": 3}
    texts = {r[0]: [l["text"] for l in json.loads(r[1])] for r in s.conn.execute("SELECT id, transcript FROM calls")}
    assert texts["c2"] == ["", "voice turn", "untagged mixed"] and texts["c3"] == ["old voice"]
    ev = [json.loads(r[0]).get("text") for r in s.conn.execute("SELECT data FROM call_events WHERE call_id IN ('c2','c3') ORDER BY seq")]
    assert ev == ["", "ev voice", "ev old voice", "legacy voice event"]


def test_old_schema_file_purges_to_zeros(tmp_path):
    import sqlite3
    db = tmp_path / "old.db"
    c = sqlite3.connect(db)
    c.execute("CREATE TABLE calls(id TEXT PRIMARY KEY, room TEXT, state TEXT, record TEXT)")
    c.execute("INSERT INTO calls(id) VALUES('x')")
    c.execute("CREATE TABLE call_events(seq INTEGER PRIMARY KEY AUTOINCREMENT, call_id TEXT NOT NULL, trace_id TEXT, at TEXT NOT NULL, kind TEXT NOT NULL, data TEXT NOT NULL)")
    c.execute("INSERT INTO call_events(call_id, at, kind, data) VALUES('x', ?, 'call.transcript', '{\"text\": \"hi\"}')", (OLD,))
    c.commit()
    c.close()
    assert Store(str(db)).purge_chat_text(NOW) == {"chat_inbound": 0, "transcript_lines": 0, "events": 0}


def test_purged_text_is_gone_from_the_file(tmp_path):
    db = tmp_path / "s.db"
    s = seed(db)
    assert b"OLDSECRET-xyz" in db.read_bytes()
    s.purge_chat_text(NOW)
    raw = db.read_bytes()
    for t in (b"OLDSECRET-xyz", b"OLDCHAT-abc", b"OLDEVENT-qrs", b"OLDUPD-tuv"):
        assert t not in raw
    assert b"new chat" in raw


def test_daily_task_purges_with_env_days(tmp_path, monkeypatch):
    from synapse.callstate.app import purge_loop
    s = seed(tmp_path / "s.db")
    monkeypatch.setenv("CHAT_RETENTION_DAYS", "30")
    sleeps, rows = [], []

    async def fake_sleep(n):
        sleeps.append(n)
        if len(sleeps) == 2:
            raise asyncio.CancelledError
    monkeypatch.setattr("synapse.callstate.app.asyncio.sleep", fake_sleep)
    try:
        asyncio.run(purge_loop(s, threading.RLock(), rows.extend, now=lambda: NOW))
    except asyncio.CancelledError:
        pass
    assert sleeps == [86400, 86400]
    assert len(rows) == 1 and rows[0]["action"] == "chat_purge" and rows[0]["call_id"] is None  # the 2nd run found 0: no row
    assert rows[0]["reason"] == "chat_inbound=1 transcript_lines=1 events=2"
    assert s.conn.execute("SELECT COUNT(*) FROM chat_inbound").fetchone()[0] == 1
