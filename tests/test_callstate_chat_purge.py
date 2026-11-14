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
    c.execute("INSERT INTO calls(id, transcript) VALUES('c1', ?)", (json.dumps(lines),))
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
    sleeps = []

    async def fake_sleep(n):
        sleeps.append(n)
        if len(sleeps) == 2:
            raise asyncio.CancelledError
    monkeypatch.setattr("synapse.callstate.app.asyncio.sleep", fake_sleep)
    try:
        asyncio.run(purge_loop(s, threading.RLock(), now=lambda: NOW))
    except asyncio.CancelledError:
        pass
    assert sleeps == [86400, 86400]
    assert s.conn.execute("SELECT COUNT(*) FROM chat_inbound").fetchone()[0] == 1
