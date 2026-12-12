import statedb
from synapse.callstate import pgconn
import pytest
import json
import asyncio
import sqlite3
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
    with s.tx():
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
    assert s.purge_chat_text(NOW) == {"chat_inbound": 1, "transcript_lines": 1, "events": 2, "malformed": 0}
    assert [r[0] for r in s.conn.execute("SELECT text FROM chat_inbound")] == ["new chat"]
    lines = json.loads(s.conn.execute("SELECT transcript FROM calls WHERE id='c1'").fetchone()[0])
    assert lines[0] == {"seq": 0, "at": OLD, "who": "caller", "text": "", "final": True}
    assert lines[1]["text"] == "new text"
    ev = {r[0]: json.loads(r[1]) for r in s.conn.execute("SELECT seq, data FROM call_events ORDER BY seq")}
    assert [e.get("text") for e in ev.values()] == ["", "", None, "new event"]
    assert ev[1]["who"] == "caller" and ev[1]["seq"] == 0
    assert s.conn.execute("SELECT COUNT(*) FROM calls").fetchone()[0] == 1
    assert s.purge_chat_text(NOW) == {"chat_inbound": 0, "transcript_lines": 0, "events": 0, "malformed": 0}


def test_only_chat_text_goes_voice_and_per_turn_are_judged_by_channel(tmp_path):
    s = seed(tmp_path / "s.db")
    # untagged lines on a chat+voice call are kept; chat typed after the switch is purged only once the worker sends the
    # turn's channel (1a's 9a8d988 on demo2-seq-seed, not yet merged), so the tagged "chat" turn below stands in for it
    mixed = [{"seq": 0, "at": OLD, "who": "caller", "text": "chat turn", "final": True, "channel": "chat"},
             {"seq": 1, "at": OLD, "who": "agent", "text": "voice turn", "final": True, "channel": "voice"},
             {"seq": 2, "at": OLD, "who": "caller", "text": "untagged mixed", "final": True}]
    with s.tx():
        s.conn.execute("INSERT INTO calls(id, channel, transcript) VALUES('c2', 'chat+voice', ?)", (json.dumps(mixed),))
        s.conn.execute("INSERT INTO calls(id, channel, transcript) VALUES('c3', 'voice', ?)",
                       (json.dumps([{"seq": 0, "at": OLD, "who": "caller", "text": "old voice", "final": True}]),))
        for cid, ch, text in (("c2", "chat", "ev chat"), ("c2", "voice", "ev voice"), ("c3", "voice", "ev old voice")):
            s.conn.execute("INSERT INTO call_events(call_id, at, kind, data) VALUES(?, ?, 'call.transcript', ?)",
                           (cid, OLD, json.dumps({"who": "caller", "text": text, "channel": ch})))
        s.conn.execute("INSERT INTO call_events(call_id, at, kind, data) VALUES('c3', ?, 'call.transcript', ?)",
                       (OLD, json.dumps({"who": "caller", "text": "legacy voice event"})))  # no channel key: the call's own channel decides
    assert s.purge_chat_text(NOW) == {"chat_inbound": 1, "transcript_lines": 2, "events": 3, "malformed": 0}
    texts = {r[0]: [l["text"] for l in json.loads(r[1])] for r in s.conn.execute("SELECT id, transcript FROM calls")}
    assert texts["c2"] == ["", "voice turn", "untagged mixed"] and texts["c3"] == ["old voice"]
    ev = [json.loads(r[0]).get("text") for r in s.conn.execute("SELECT data FROM call_events WHERE call_id IN ('c2','c3') ORDER BY seq")]
    assert ev == ["", "ev voice", "ev old voice", "legacy voice event"]


@pytest.mark.sqlite_only("upgrade of a hand-built old .db file")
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
    assert Store(str(db)).purge_chat_text(NOW) == {"chat_inbound": 0, "transcript_lines": 0, "events": 0, "malformed": 0}


@pytest.mark.sqlite_only("secure_delete raw byte scan of the db file")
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
        asyncio.run(purge_loop(s, threading.RLock(), rows.extend, {}, now=lambda: NOW))
    except asyncio.CancelledError:
        pass
    assert sleeps == [86400, 86400]
    assert len(rows) == 1 and rows[0]["action"] == "chat_purge" and rows[0]["call_id"] is None  # the 2nd run found 0: no row
    assert rows[0]["reason"] == "chat_inbound=1 transcript_lines=1 events=2"
    assert s.conn.execute("SELECT COUNT(*) FROM chat_inbound").fetchone()[0] == 1


def run_once(store, calls, rows=None, now=NOW):
    import synapse.callstate.app as a

    async def stop(_):
        raise asyncio.CancelledError
    real, a.asyncio.sleep = a.asyncio.sleep, stop
    try:
        asyncio.run(a.purge_loop(store, threading.RLock(), (rows if rows is not None else []).extend, calls, now=lambda: now))
    except asyncio.CancelledError:
        pass
    finally:
        a.asyncio.sleep = real


def test_chat_then_voice_leg_purges_chat_turns_cache_and_db_and_a_later_save_keeps_them_gone(tmp_path):
    from test_callstate_chat_channel import LK
    from test_callstate_chat_inbound import W, chat_call
    from test_callstate_store import client, make_app
    app = make_app(tmp_path, dispatcher=LK())
    c = client(app)
    call = chat_call(app, c)
    cid = call["call_id"]
    app.state.calls[cid]["caller_sid"] = "PA_first"

    def post(seq, text, **kw):
        assert c.post(f"/calls/{cid}/transcript", json={"who": "caller", "text": text, "seq": seq, **kw}, headers={**W(call), "X-Caller-Sid": "PA_first"}).status_code == 204
    post(0, "chat before", channel="voice")  # a pure chat call: the call's channel wins
    assert c.post(f"/calls/{cid}/voice-leg", headers={"X-Keypad-Token": call["keypad_token"]}).status_code == 200
    post(1, "untagged after")
    post(2, "tagged voice", channel="voice")
    post(3, "tagged chat", channel="chat")
    later = datetime.now(timezone.utc) + timedelta(days=40)
    rows = []
    run_once(app.state.store, app.state.calls, rows, later)
    cached = [l["text"] for l in app.state.calls[cid]["transcript"]]
    stored = [l["text"] for l in json.loads(app.state.store.conn.execute("SELECT transcript FROM calls WHERE id=?", (cid,)).fetchone()[0])]
    assert cached == stored == ["", "untagged after", "tagged voice", ""]
    assert rows and "chat before" not in json.dumps(rows) and "tagged chat" not in json.dumps(rows)  # the audit row is counts only
    post(4, "a later save")
    stored = [l["text"] for l in json.loads(app.state.store.conn.execute("SELECT transcript FROM calls WHERE id=?", (cid,)).fetchone()[0])]
    assert stored == ["", "untagged after", "tagged voice", "", "a later save"]


def test_an_old_inbound_row_whose_call_is_gone_is_purged_and_counted(tmp_path):
    s = Store(str(tmp_path / "s.db"))
    with s.tx():
        s.conn.execute("INSERT INTO chat_inbound(call_id, text, ts) VALUES('gone', 'ORPHAN-text', ?)", (OLD,))
        s.conn.execute("INSERT INTO calls(id, channel) VALUES('live', 'chat')")
        s.conn.execute("INSERT INTO chat_inbound(call_id, text, ts) VALUES('live', 'young', ?)", (NEW,))
    rows = []
    run_once(s, {}, rows)
    assert [r[0] for r in s.conn.execute("SELECT text FROM chat_inbound")] == ["young"]
    assert rows[0]["reason"] == "chat_inbound=1 transcript_lines=0 events=0"


def test_a_failed_batch_is_retried_call_by_call_and_the_audit_counts_the_skipped(tmp_path, monkeypatch):
    import synapse.callstate.app as a
    s = Store(str(tmp_path / "s.db"))
    with s.tx():
        for i in range(120):
            s.conn.execute("INSERT INTO calls(id, channel, transcript) VALUES(?, 'chat', ?)",
                           (f"c{i}", json.dumps([{"seq": 0, "at": OLD, "who": "caller", "text": "t"}])))
    monkeypatch.setattr(a, "PURGE_BATCH", 50)
    real = s.purge_chat_text

    def flaky(now, days, ids):
        if "c60" in ids:
            raise sqlite3.OperationalError("disk full")
        return real(now, days, ids)
    monkeypatch.setattr(s, "purge_chat_text", flaky)
    rows = []
    run_once(s, {}, rows)
    assert len(rows) == 1 and rows[0]["reason"] == "chat_inbound=0 transcript_lines=119 events=0 failed=1"
    rows.clear()
    monkeypatch.setattr(s, "purge_chat_text", lambda *a, **k: (_ for _ in ()).throw(sqlite3.OperationalError("x")))
    run_once(s, {}, rows)
    assert len(rows) == 1 and rows[0]["reason"] == "chat_inbound=0 transcript_lines=0 events=0 failed=120"


def test_a_poison_row_does_not_stop_later_rows_or_the_orphan_sweep(tmp_path, caplog):
    s = Store(str(tmp_path / "s.db"))
    ok = json.dumps([{"seq": 0, "at": OLD, "who": "caller", "text": "SECRET-ok"}])
    with s.tx():
        for cid, raw in (("bad-json", "{not json"), ("bad-at", json.dumps([{"seq": 0, "at": 5, "who": "caller", "text": "POISON"}])), ("good", ok)):
            s.conn.execute("INSERT INTO calls(id, channel, transcript) VALUES(?, 'chat', ?)", (cid, raw))
        s.conn.execute("INSERT INTO chat_inbound(call_id, text, ts) VALUES('gone', 'ORPHAN', ?)", (OLD,))
    rows = []
    run_once(s, {}, rows)
    assert json.loads(s.conn.execute("SELECT transcript FROM calls WHERE id='good'").fetchone()[0])[0]["text"] == ""
    assert s.conn.execute("SELECT COUNT(*) FROM chat_inbound").fetchone()[0] == 0
    assert rows[0]["reason"] == "chat_inbound=1 transcript_lines=1 events=0 failed=1 malformed=1"
    assert "SECRET" not in caplog.text and "POISON" not in caplog.text


def test_a_huge_retention_is_clamped_not_an_overflow(tmp_path, monkeypatch):
    s = seed(tmp_path / "s.db")
    monkeypatch.setenv("CHAT_RETENTION_DAYS", str(10**7))
    rows = []
    run_once(s, {}, rows)
    assert rows == [] and s.conn.execute("SELECT COUNT(*) FROM chat_inbound").fetchone()[0] == 2  # ran, and kept everything


def test_a_line_exactly_at_the_cutoff_is_kept_and_one_second_older_goes(tmp_path):
    cut = NOW - timedelta(days=30)
    fmt = "%Y-%m-%dT%H:%M:%SZ"
    s = Store(str(tmp_path / "s.db"))
    lines = [{"seq": 0, "at": cut.strftime(fmt), "who": "caller", "text": "edge"},
             {"seq": 1, "at": (cut - timedelta(seconds=1)).strftime(fmt), "who": "caller", "text": "older"}]
    with s.tx():
        s.conn.execute("INSERT INTO calls(id, channel, transcript) VALUES('c1', 'chat', ?)", (json.dumps(lines),))
        for t, ts in (("edge", cut), ("older", cut - timedelta(seconds=1))):
            s.conn.execute("INSERT INTO chat_inbound(call_id, text, ts) VALUES('c1', ?, ?)", (t, ts.strftime(fmt)))
    s.purge_chat_text(NOW)
    assert [l["text"] for l in json.loads(s.conn.execute("SELECT transcript FROM calls").fetchone()[0])] == ["edge", ""]
    assert [r[0] for r in s.conn.execute("SELECT text FROM chat_inbound")] == ["edge"]
    assert s.purge_old_inbound(NOW) == 0  # the sweep keeps the edge row too


def test_a_line_without_at_is_skipped(tmp_path):
    s = Store(str(tmp_path / "s.db"))
    with s.tx():
        s.conn.execute("INSERT INTO calls(id, channel, transcript) VALUES('c1', 'chat', ?)",
                       (json.dumps([{"seq": 0, "who": "caller", "text": "no at"}, {"seq": 1, "at": OLD, "who": "caller", "text": "x"}]),))
    assert s.purge_chat_text(NOW)["transcript_lines"] == 1
    assert json.loads(s.conn.execute("SELECT transcript FROM calls").fetchone()[0])[0]["text"] == "no at"


def test_bad_retention_falls_back_to_30_days_and_a_read_only_db_does_not_stop_the_loop(tmp_path, monkeypatch):
    for bad in ("0", "-5", "abc"):
        statedb.fresh()
        s = seed(tmp_path / f"s{bad}.db")
        monkeypatch.setenv("CHAT_RETENTION_DAYS", bad)
        run_once(s, {})
        assert [r[0] for r in s.conn.execute("SELECT text FROM chat_inbound")] == ["new chat"]  # the 29-day row survives
    statedb.fresh()
    s = seed(tmp_path / "ro.db")
    s.conn.execute("SET default_transaction_read_only = on" if pgconn.dialect(s.conn) == "postgres" else "PRAGMA query_only=ON")
    rows = []
    monkeypatch.setenv("CHAT_RETENTION_DAYS", "30")
    run_once(s, {}, rows)
    assert [r["reason"] for r in rows] == ["chat_inbound=0 transcript_lines=0 events=0 failed=2"]  # the sweep and the one call, counted
    assert s.conn.execute("SELECT COUNT(*) FROM chat_inbound").fetchone()[0] == 2


def test_voice_leg_stamps_pre_switch_lines_once_and_a_repeat_leaves_voice_era_lines_alone(tmp_path):
    from test_callstate_chat_channel import LK
    from test_callstate_chat_inbound import W, chat_call
    from test_callstate_store import client, make_app
    app = make_app(tmp_path, dispatcher=LK())
    c = client(app)
    call = chat_call(app, c)
    cid = call["call_id"]
    live = app.state.calls[cid]
    live["caller_sid"] = "PA_first"
    live["transcript"] = [{"seq": 0, "at": OLD, "who": "caller", "text": "pre-switch", "final": True}]  # untagged, set up directly
    leg = lambda: c.post(f"/calls/{cid}/voice-leg", headers={"X-Keypad-Token": call["keypad_token"]})
    assert leg().status_code == 200
    assert app.state.calls[cid]["transcript"][0]["channel"] == "chat"  # fails if the stamp at the switch is removed
    assert c.post(f"/calls/{cid}/transcript", json={"who": "caller", "text": "voice era", "seq": 1}, headers={**W(call), "X-Caller-Sid": "PA_first"}).status_code == 204
    assert leg().status_code == 200  # a repeat (reconnect)
    assert "channel" not in app.state.calls[cid]["transcript"][1]
    run_once(app.state.store, app.state.calls, None, datetime.now(timezone.utc) + timedelta(days=40))
    assert [l["text"] for l in app.state.calls[cid]["transcript"]] == ["", "voice era"]


def test_batches_cover_every_call_and_release_the_lock_between_them(tmp_path, monkeypatch):
    import synapse.callstate.app as a
    s = Store(str(tmp_path / "s.db"))
    with s.tx():
        for i in range(120):
            s.conn.execute("INSERT INTO calls(id, channel, transcript) VALUES(?, 'chat', ?)",
                           (f"c{i}", json.dumps([{"seq": 0, "at": OLD, "who": "caller", "text": "t"}])))
    holds = []

    class Lock:
        def __enter__(self):
            holds.append(1)

        def __exit__(self, *e):
            pass
    monkeypatch.setattr(a, "PURGE_BATCH", 50)
    sizes, real = [], s.purge_chat_text
    monkeypatch.setattr(s, "purge_chat_text", lambda now, days, ids: (sizes.append(len(ids)), real(now, days, ids))[1])
    rows = []

    async def stop(_):
        raise asyncio.CancelledError
    monkeypatch.setattr(a.asyncio, "sleep", stop)
    try:
        asyncio.run(a.purge_loop(s, Lock(), rows.extend, {}, now=lambda: NOW))
    except asyncio.CancelledError:
        pass
    assert sizes == [50, 50, 20] and len(holds) >= 3 and rows[0]["reason"] == "chat_inbound=0 transcript_lines=120 events=0"


def cached_poison(tmp_path):
    s = Store(str(tmp_path / "s.db"))
    with s.tx():
        s.conn.execute("INSERT INTO calls(id, channel, transcript) VALUES('c1', 'chat', ?)",
                       (json.dumps([{"seq": 0, "at": OLD, "who": "caller", "text": "SECRET"}]),))
    return s, {"c1": {"channel": "chat", "transcript": [{"seq": 0, "at": 5, "who": "caller", "text": "SECRET"}]}}  # a bad `at` in the cached copy only


def test_a_bad_at_in_the_cached_copy_cannot_leave_purged_text_in_the_cache(tmp_path):
    s, calls = cached_poison(tmp_path)
    rows = []
    run_once(s, calls, rows)
    assert calls["c1"]["transcript"][0]["text"] == ""  # a later save writes nothing back
    assert rows[0]["reason"] == "chat_inbound=0 transcript_lines=1 events=0"  # counted, not skipped


def test_a_failing_cache_step_still_counts_the_db_purge(tmp_path, monkeypatch):
    import synapse.callstate.app as a
    s, calls = cached_poison(tmp_path)
    monkeypatch.setattr(a, "blank_cached", lambda *x: (_ for _ in ()).throw(TypeError("boom")))
    rows = []
    run_once(s, calls, rows)
    assert rows[0]["reason"] == "chat_inbound=0 transcript_lines=1 events=0 failed=1"


def test_a_malformed_at_is_never_purged_and_counts_as_skipped_in_db_and_cache(tmp_path):
    s = Store(str(tmp_path / "s.db"))
    lines = [{"seq": i, "at": at, "who": "caller", "text": f"KEEP{i}"} for i, at in enumerate(("", "0"))]
    with s.tx():
        s.conn.execute("INSERT INTO calls(id, channel, transcript) VALUES('c1', 'chat', ?)", (json.dumps(lines),))
        for at in ("", "0"):
            s.conn.execute("INSERT INTO call_events(call_id, at, kind, data) VALUES('c1', ?, 'call.transcript', ?)",
                           (at, json.dumps({"who": "caller", "text": "EVKEEP", "seq": 0})))
    cache = {"c1": {"channel": "chat", "transcript": json.loads(json.dumps(lines))}}
    rows = []
    run_once(s, cache, rows)
    assert [l["text"] for l in json.loads(s.conn.execute("SELECT transcript FROM calls").fetchone()[0])] == ["KEEP0", "KEEP1"]
    assert [json.loads(r[0])["text"] for r in s.conn.execute("SELECT data FROM call_events")] == ["EVKEEP", "EVKEEP"]
    assert [l["text"] for l in cache["c1"]["transcript"]] == ["KEEP0", "KEEP1"]
    assert rows[0]["reason"] == "chat_inbound=0 transcript_lines=0 events=0 malformed=4"


def test_outcome_is_error_when_a_batch_call_sweep_or_listing_failed_and_ok_for_malformed_only(tmp_path, monkeypatch):
    s, calls = cached_poison(tmp_path)
    monkeypatch.setattr(s, "purge_chat_text", lambda *a: (_ for _ in ()).throw(sqlite3.OperationalError("x")))
    rows = []
    run_once(s, calls, rows)  # a failed batch/call
    assert [r["outcome"] for r in rows] == ["error"] and rows[0]["reason"].endswith("failed=1")
    monkeypatch.undo()
    with s.tx():
        s.conn.execute("INSERT INTO chat_inbound(call_id, text, ts) VALUES('gone', 'ORPHAN', ?)", (OLD,))
    monkeypatch.setattr(s, "call_ids", lambda: (_ for _ in ()).throw(sqlite3.OperationalError("x")))
    rows.clear()
    run_once(s, calls, rows)  # the listing failed: the sweep's deletion is audited, and it is still an error
    assert rows[0]["reason"] == "chat_inbound=1 transcript_lines=0 events=0 failed=1" and rows[0]["outcome"] == "error"
    monkeypatch.undo()
    rows.clear()
    run_once(s, calls, rows)  # clean: the one old line is purged, nothing failed
    assert [r["outcome"] for r in rows] == ["ok"] and "failed" not in rows[0]["reason"]
    t = Store(str(tmp_path / "t.db"))
    t.conn.execute("INSERT INTO calls(id, channel, transcript) VALUES('m', 'chat', ?)", (json.dumps([{"seq": 0, "at": "0", "who": "caller", "text": "KEEP"}]),))
    rows.clear()
    run_once(t, {}, rows)  # a permanent malformed row: visible every day, never an error
    assert [r["outcome"] for r in rows] == ["ok"] and rows[0]["reason"].endswith("malformed=1")


def test_a_call_whose_cache_blank_failed_is_blanked_by_the_next_run(tmp_path, monkeypatch):
    import synapse.callstate.app as a
    s, calls = cached_poison(tmp_path)
    real = a.blank_cached
    monkeypatch.setattr(a, "blank_cached", lambda *x: (_ for _ in ()).throw(TypeError("boom")))
    run_once(s, calls, [])
    assert calls["c1"]["transcript"][0]["text"] == "SECRET"  # run 1: the DB purged, the cache did not
    monkeypatch.setattr(a, "blank_cached", real)
    rows = []
    run_once(s, calls, rows)  # run 2 picks the call up again: every run walks all DB calls, with no done marker
    assert calls["c1"]["transcript"][0]["text"] == "" and rows == []  # nothing left for the DB to count


def test_an_at_with_unicode_digits_is_never_purged(tmp_path):
    from synapse.callstate.store import valid_at
    arabic = "٢٠٢٦-٠١-٠١T٠٠:٠٠:٠٠Z"  # an old date in Arabic-Indic digits: \d would match it, the SQL GLOB does not
    assert not valid_at(arabic) and valid_at(OLD)
    s = Store(str(tmp_path / "s.db"))
    with s.tx():
        s.conn.execute("INSERT INTO calls(id, channel, transcript) VALUES('c1', 'chat', ?)", (json.dumps([{"seq": 0, "at": arabic, "who": "caller", "text": "KEEP"}]),))
        s.conn.execute("INSERT INTO call_events(call_id, at, kind, data) VALUES('c1', ?, 'call.transcript', ?)", (arabic, json.dumps({"text": "EVKEEP", "seq": 0})))
    n = s.purge_chat_text(NOW)
    assert n["transcript_lines"] == 0 and n["events"] == 0


def test_a_missing_or_null_at_is_kept_and_counted(tmp_path):
    s = Store(str(tmp_path / "s.db"))
    lines = [{"seq": 0, "who": "caller", "text": "KEEP0"}, {"seq": 1, "at": None, "who": "caller", "text": "KEEP1"}]  # call_events.at is NOT NULL: lines only
    with s.tx():
        s.conn.execute("INSERT INTO calls(id, channel, transcript) VALUES('c1', 'chat', ?)", (json.dumps(lines),))
    cache = {"c1": {"channel": "chat", "transcript": json.loads(json.dumps(lines))}}
    rows = []
    run_once(s, cache, rows)
    assert [l["text"] for l in json.loads(s.conn.execute("SELECT transcript FROM calls").fetchone()[0])] == ["KEEP0", "KEEP1"]
    assert [l["text"] for l in cache["c1"]["transcript"]] == ["KEEP0", "KEEP1"]
    assert rows[0]["reason"] == "chat_inbound=0 transcript_lines=0 events=0 malformed=2" and "KEEP" not in json.dumps(rows)


LOOKALIKES = ("2020-01-01T00:00:00Zx", "2020-01-01T00:00:00.123Z", "2020-01-01T00:00:00+00:00", "2020-01-01 00:00:00Z", "12020-01-01T00:00:00Z")


def test_lookalike_timestamps_are_never_valid_or_purged_in_lines_and_events(tmp_path):
    from synapse.callstate.store import valid_at
    assert not any(valid_at(x) for x in LOOKALIKES) and valid_at("2020-01-01T00:00:00Z")  # fullmatch: trailing junk is out
    s = Store(str(tmp_path / "s.db"))
    lines = [{"seq": i, "at": at, "who": "caller", "text": f"KEEP{i}"} for i, at in enumerate(LOOKALIKES)]
    with s.tx():
        s.conn.execute("INSERT INTO calls(id, channel, transcript) VALUES('c1', 'chat', ?)", (json.dumps(lines),))
        for at in LOOKALIKES:  # every one sorts below the cutoff as a string, so a loose GLOB would purge it
            s.conn.execute("INSERT INTO call_events(call_id, at, kind, data) VALUES('c1', ?, 'call.transcript', ?)", (at, json.dumps({"text": "EVKEEP", "seq": 0})))
    n = s.purge_chat_text(NOW)
    assert n == {"chat_inbound": 0, "transcript_lines": 0, "events": 0, "malformed": 10}
    assert all("KEEP" in l["text"] for l in json.loads(s.conn.execute("SELECT transcript FROM calls").fetchone()[0]))


def test_purge_removes_the_grounding_of_an_old_chat_line_and_keeps_a_new_one(tmp_path):  # mutant: l.pop("grounding") removed
    s = seed(tmp_path / "s.db")
    g = {"status": "answered", "gate_score": 0.9, "sources": [{"passage_id": "p1", "document": "Fees", "heading_path": "a", "effective_date": None}]}
    lines = [{"seq": 0, "at": OLD, "who": "agent", "text": "old", "final": True, "grounding": g},
             {"seq": 1, "at": NEW, "who": "agent", "text": "new", "final": True, "grounding": g}]
    with s.tx():
        s.conn.execute("UPDATE calls SET transcript=? WHERE id='c1'", (json.dumps(lines),))
    s.purge_chat_text(NOW)
    got = json.loads(s.conn.execute("SELECT transcript FROM calls WHERE id='c1'").fetchone()[0])
    assert got[0] == {"seq": 0, "at": OLD, "who": "agent", "text": "", "final": True} and got[1]["grounding"] == g


def test_the_daily_sweep_drops_call_tries_past_the_retention_window(tmp_path, monkeypatch):
    """call_tries has no time of its own: a try goes once its call is older than CHAT_RETENTION_DAYS, or its call is gone."""
    s = Store(str(tmp_path / "s.db"))
    with s.tx():
        for cid, age in (("old", 31), ("young", 29)):
            s.conn.execute("INSERT INTO calls(id, created_at) VALUES(?, ?)", (cid, (NOW - timedelta(days=age)).timestamp()))
        s.conn.executemany("INSERT INTO call_tries VALUES(?, 'C1001')", [("old",), ("young",), ("gone",)])
    monkeypatch.setenv("CHAT_RETENTION_DAYS", "30")
    rows = []
    run_once(s, {}, rows)
    assert s.conn.execute("SELECT call_id FROM call_tries").fetchall() == [("young",)]
    assert rows == []  # nothing chat-side changed: the audit row is unchanged in shape (counts of chat text only)


def test_purge_also_drops_tool_results_and_cited_sources_with_the_text(tmp_path):
    s = Store(str(tmp_path / "s.db"))
    line = {"seq": 0, "at": OLD, "who": "agent", "text": "your balance is low", "final": True, "grounding": {"sources": [{"document": "DOC-TITLE"}]},
            "timings": {"stt_s": 1.0, "tools": [{"name": "balance", "result": "BAL-PHRASE", "public": ["BAL-PHRASE"], "latency_s": 0.1}]}}
    ev = {"who": "agent", "text": "your balance is low", "seq": 0, "final": True, "tools": [{"name": "balance", "result": "BAL-PHRASE"}],
          "sources": [{"document": "DOC-TITLE"}]}
    with s.tx():
        s.conn.execute("INSERT INTO calls(id, channel, transcript) VALUES('c1', 'chat', ?)", (json.dumps([line]),))
        s.conn.execute("INSERT INTO call_events(call_id, at, kind, data) VALUES('c1', ?, 'call.transcript', ?)", (OLD, json.dumps(ev)))
    s.purge_chat_text(NOW)
    stored = s.conn.execute("SELECT transcript FROM calls WHERE id='c1'").fetchone()[0] + s.conn.execute("SELECT data FROM call_events").fetchone()[0]
    assert "BAL-PHRASE" not in stored and "DOC-TITLE" not in stored
    assert json.loads(s.conn.execute("SELECT transcript FROM calls").fetchone()[0])[0]["timings"]["tools"][0]["name"] == "balance"  # the shape stays
