import importlib.util
import json
import os
import socket
import sqlite3
import stat
import subprocess
import threading
from datetime import datetime
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

from synapse.callstate.store import CALLS, EVENTS
from synapse.guard import mask_display

pytestmark = pytest.mark.usefixtures("operator_shell")  # an operator script, run in-process

spec = importlib.util.spec_from_file_location("remask_stored", Path(__file__).resolve().parent.parent / "scripts" / "remask_stored.py")
remask = importlib.util.module_from_spec(spec)
spec.loader.exec_module(remask)
REAL_RUNNING_CONTAINERS = remask.running_containers  # the autouse fixture below stubs the module attribute

CLEAR = "my pin is 482"  # a short PIN the older masker let through
ID = "a" * 32  # a call id: a 32-hex run that mask_display would rewrite if it were ever passed through it


@pytest.fixture(autouse=True)
def no_dotenv(monkeypatch, tmp_path):
    # the checkout's own .env may say postgres; a test that wants a persisted choice passes its own file
    real = remask.on_postgres
    monkeypatch.setattr(remask, "on_postgres", lambda env_file=None: real(env_file or tmp_path / "no.env"))


@pytest.fixture(autouse=True)
def no_live_services(monkeypatch):
    # the dev machine may really run call-state on 8800; tests that need a live service pass service_urls
    monkeypatch.setattr(remask, "service_urls_default", lambda: [])
    monkeypatch.setattr(remask, "running_containers", lambda: [])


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
    db.execute("INSERT INTO call_events(call_id, at, kind, data) VALUES(?,?,?,?)", (ID, "t", "call.transcript_update", json.dumps({"who": "caller", "seq": 1, "text": CLEAR})))
    db.execute("CREATE TABLE chat_inbound(id INTEGER PRIMARY KEY AUTOINCREMENT, call_id TEXT NOT NULL, text TEXT NOT NULL, channel TEXT NOT NULL DEFAULT 'chat', ts TEXT NOT NULL)")
    db.execute("INSERT INTO chat_inbound(call_id, text, ts) VALUES(?,?,?)", (ID, CLEAR, "t"))
    db.execute("INSERT INTO call_events(call_id, at, kind, data) VALUES(?,?,?,?)", (ID, "t", "call.feedback", json.dumps({"rating": 4, "comment": CLEAR})))
    db.execute("INSERT INTO call_events(call_id, at, kind, data) VALUES(?,?,?,?)", (ID, "t", "call.moved", json.dumps({"to": ID})))
    db.commit()
    db.close()
    db = sqlite3.connect(mem)
    db.execute("CREATE VIRTUAL TABLE mem USING fts5(text, customer_id UNINDEXED, kind UNINDEXED, ts UNINDEXED)")
    db.execute("INSERT INTO mem(text, customer_id, kind, ts) VALUES(?,?,?,?)", (CLEAR, "c1", "summary", "2026-01-01T00:00:00"))
    db.execute("CREATE TABLE checkpoints(call_id TEXT PRIMARY KEY, customer_id TEXT, ts TEXT, text TEXT)")
    db.execute("INSERT INTO checkpoints VALUES(?,?,?,?)", (ID, "c1", "2026-01-01T00:00:00", CLEAR))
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
    assert report["rows_changed"] == 7  # the call row, two transcript events, the feedback event, the chat row, the memory row, the checkpoint row
    assert (read(state, "SELECT * FROM calls"), read(mem, "SELECT * FROM mem")) == before
    assert "482" not in json.dumps(report)


def test_apply_masks_every_field_and_a_second_run_changes_nothing(dbs, tmp_path):
    state, mem = dbs
    bak = tmp_path / "bak"
    bak.mkdir(mode=0o700)
    remask.run(str(state), str(mem), apply=True, backup_dir=str(bak))
    blob = json.dumps(read(state, "SELECT transcript, record FROM calls") + read(state, "SELECT data FROM call_events") + read(state, "SELECT text FROM chat_inbound") + read(mem, "SELECT text FROM mem") + read(mem, "SELECT text FROM checkpoints"))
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
    state_bak, mem_bak = sorted(tmp_path.glob("state.db.*.bak")), sorted(tmp_path.glob("memory.db.*.bak"))
    assert len(state_bak) == len(mem_bak) == 1
    for b in (state_bak[0], mem_bak[0]):
        assert stat.S_IMODE(b.stat().st_mode) == 0o600
    assert "482" in json.dumps(read(state_bak[0], "SELECT transcript FROM calls"))

def test_apply_without_a_backup_dir_is_refused(dbs):
    with pytest.raises(SystemExit):
        remask.run(str(dbs[0]), None, apply=True)


def stub(status):
    class H(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(status)
            self.end_headers()

        def log_message(self, *a):
            pass

    srv = HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"http://127.0.0.1:{srv.server_port}/healthz"


@pytest.mark.parametrize("status", [200, 404])
def test_apply_refuses_when_a_service_answers_and_writes_nothing(dbs, tmp_path, status):
    srv, url = stub(status)
    before = read(dbs[0], "SELECT * FROM calls")
    bak = tmp_path / "bak"
    bak.mkdir(mode=0o700)
    try:
        with pytest.raises(SystemExit) as e:
            remask.run(str(dbs[0]), str(dbs[1]), apply=True, backup_dir=str(bak), service_urls=[url])
    finally:
        srv.shutdown()
    assert e.value.code not in (0, None)
    assert read(dbs[0], "SELECT * FROM calls") == before and list(bak.iterdir()) == []


def test_dry_run_ignores_live_services(dbs):
    srv, url = stub(200)
    try:
        assert remask.run(str(dbs[0]), str(dbs[1]), service_urls=[url])["rows_changed"] == 7
    finally:
        srv.shutdown()


def raw_bytes(path):
    return b"".join(p.read_bytes() for p in path.parent.glob(path.name + "*") if not p.name.endswith(".bak"))


def test_no_clear_secret_stays_in_the_raw_db_files(dbs, tmp_path):
    state, mem = dbs
    # churn so freed pages exist, as in a real db
    db = sqlite3.connect(mem)
    db.executemany("INSERT INTO mem(text, customer_id, kind, ts) VALUES(?,?,?,?)", [(f"filler {i} " * 20, "c", "k", "t") for i in range(50)])
    db.commit()
    db.close()
    assert b"482" in raw_bytes(state) and b"482" in raw_bytes(mem)
    bak = tmp_path / "bak"
    bak.mkdir(mode=0o700)
    remask.run(str(state), str(mem), apply=True, backup_dir=str(bak))
    assert b"482" not in raw_bytes(state) and b"482" not in raw_bytes(mem)


def test_rerun_keeps_the_first_backup(dbs, tmp_path):
    bak = tmp_path / "bak"
    bak.mkdir(mode=0o700)
    remask.run(str(dbs[0]), None, apply=True, backup_dir=str(bak))
    first = sorted(bak.iterdir())
    remask.run(str(dbs[0]), None, apply=True, backup_dir=str(bak))
    assert len(sorted(bak.iterdir())) == 2 and all(p in sorted(bak.iterdir()) for p in first)
    assert "482" in json.dumps(read(first[0], "SELECT transcript FROM calls"))
    assert stat.S_IMODE(bak.stat().st_mode) == 0o700


def test_a_crash_mid_apply_rolls_the_db_back(dbs, tmp_path, monkeypatch):
    state, _ = dbs
    before = read(state, "SELECT * FROM call_events")
    real = remask.fix_event
    def boom(raw, tally, key="text"):
        raise RuntimeError("injected")
    monkeypatch.setattr(remask, "fix_event", boom)
    with pytest.raises(RuntimeError):
        remask.run(str(state), None, apply=True, backup_dir=str(tmp_path))
    monkeypatch.setattr(remask, "fix_event", real)
    assert read(state, "SELECT * FROM call_events") == before
    assert "482" in json.dumps(read(state, "SELECT transcript FROM calls"))


def closed_port_url():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return f"http://127.0.0.1:{port}/healthz"


def test_both_transcript_event_kinds_and_chat_inbound_are_masked_and_counted(dbs, tmp_path):
    state, mem = dbs
    report = remask.run(str(state), None, apply=True, backup_dir=str(tmp_path))
    kinds = {k: json.loads(d)["text"] for k, d in read(state, "SELECT kind, data FROM call_events WHERE kind LIKE 'call.transcript%'")}
    assert set(kinds) == {"call.transcript", "call.transcript_update"} and all("482" not in t for t in kinds.values())
    assert "482" not in read(state, "SELECT text FROM chat_inbound")[0][0]
    assert report["state"]["chat_inbound.text"]["changed"] == 1


def test_a_connection_refused_lets_apply_proceed(dbs, tmp_path):
    remask.run(str(dbs[0]), None, apply=True, backup_dir=str(tmp_path), service_urls=[closed_port_url()])
    assert "482" not in json.dumps(read(dbs[0], "SELECT transcript FROM calls"))


def test_a_timeout_or_other_oserror_refuses(dbs, tmp_path, monkeypatch):
    for exc in (TimeoutError("t"), socket.timeout("t"), OSError("odd")):
        def boom(*a, **k):
            raise exc
        monkeypatch.setattr(remask.urllib.request, "urlopen", boom)
        with pytest.raises(SystemExit):
            remask.refuse_if_live(["http://127.0.0.1:1/healthz"])
    import urllib.error
    def slow(*a, **k):
        raise urllib.error.URLError(socket.timeout("t"))
    monkeypatch.setattr(remask.urllib.request, "urlopen", slow)
    with pytest.raises(SystemExit):
        remask.refuse_if_live(["http://127.0.0.1:1/healthz"])


def test_a_loose_backup_dir_is_refused_and_nothing_is_written(dbs, tmp_path):
    bak = tmp_path / "bak"
    bak.mkdir()
    os.chmod(bak, 0o755)
    before = read(dbs[0], "SELECT * FROM calls")
    with pytest.raises(SystemExit):
        remask.run(str(dbs[0]), None, apply=True, backup_dir=str(bak))
    assert list(bak.iterdir()) == [] and read(dbs[0], "SELECT * FROM calls") == before


def test_a_symlinked_backup_dir_is_refused(dbs, tmp_path):
    real = tmp_path / "real"
    real.mkdir(mode=0o700)
    link = tmp_path / "link"
    link.symlink_to(real)
    with pytest.raises(SystemExit):
        remask.run(str(dbs[0]), None, apply=True, backup_dir=str(link))
    assert list(real.iterdir()) == []


def test_a_typo_path_creates_no_file(tmp_path):
    bak = tmp_path / "bak"
    bak.mkdir(mode=0o700)
    ghost = tmp_path / "nope.db"
    with pytest.raises(SystemExit):
        remask.run(str(ghost), None, apply=True, backup_dir=str(bak))
    assert not ghost.exists() and list(bak.iterdir()) == []
    with pytest.raises(sqlite3.OperationalError):  # the rw open itself must not create it either
        remask.connect(str(ghost), "rw")
    assert not ghost.exists()


def test_a_path_with_uri_characters_works(dbs, tmp_path):
    odd = tmp_path / "we?ird#na%me"
    odd.mkdir()
    new = odd / "state.db"
    Path(dbs[0]).rename(new)
    assert remask.run(str(new), None)["rows_changed"] == 5
    bak = tmp_path / "bak"
    bak.mkdir(mode=0o700)
    remask.run(str(new), None, apply=True, backup_dir=str(bak))
    assert "482" in json.dumps(read(next(bak.iterdir()), "SELECT transcript FROM calls"))


def test_secure_delete_and_fts_optimize_are_issued(dbs, tmp_path, monkeypatch):
    seen = []
    real = remask.connect

    class Spy:
        def __init__(self, db):
            self.db = db

        def execute(self, sql, *a):
            seen.append(sql)
            return self.db.execute(sql, *a)

        def __getattr__(self, n):
            return getattr(self.db, n)

    monkeypatch.setattr(remask, "connect", lambda p, m: Spy(real(p, m)) if m == "rw" else real(p, m))
    remask.run(str(dbs[0]), str(dbs[1]), apply=True, backup_dir=str(tmp_path))
    assert seen.count("PRAGMA secure_delete=ON") == 2
    assert "INSERT INTO mem(mem) VALUES('optimize')" in seen


def test_record_limits_cut_intent_and_summary_and_value_limit_cuts_facts(dbs, tmp_path):
    state, _ = dbs
    big = "pin 482 " * 1000
    rec = memory_json(intent=big, summary=big, done=[big], pending=[big], facts={"k": big})
    db = sqlite3.connect(state)
    db.execute("UPDATE calls SET record=?", (rec,))
    db.commit()
    db.close()
    report = remask.run(str(state), None, apply=True, backup_dir=str(tmp_path))["state"]
    out = json.loads(read(state, "SELECT record FROM calls")[0][0])
    assert len(out["intent"]) == 200 and len(out["summary"]) == 4000
    assert len(out["done"][0]) == len(out["pending"][0]) == len(out["facts"]["k"]) == remask.MAX_VALUE
    assert report["calls.record.intent"]["cut"] == 1 and report["calls.record.facts"]["cut"] == 1


def test_null_done_and_facts_do_not_crash(dbs, tmp_path):
    db = sqlite3.connect(dbs[0])
    db.execute("UPDATE calls SET record=?", (json.dumps({"intent": "", "summary": "", "done": None, "facts": None}),))
    db.commit()
    db.close()
    remask.run(str(dbs[0]), None)


def test_a_backup_dir_owned_by_someone_else_is_refused(dbs, tmp_path, monkeypatch):
    bak = tmp_path / "bak"
    bak.mkdir(mode=0o700)
    other = os.geteuid() + 1
    monkeypatch.setattr(remask.os, "geteuid", lambda: other)
    with pytest.raises(SystemExit):
        remask.run(str(dbs[0]), None, apply=True, backup_dir=str(bak))


def test_an_existing_backup_name_is_never_overwritten(dbs, tmp_path, monkeypatch):
    bak = tmp_path / "bak"
    bak.mkdir(mode=0o700)

    class Fixed:
        @staticmethod
        def now(tz):
            return datetime(2026, 1, 1, tzinfo=tz)

    monkeypatch.setattr(remask, "datetime", Fixed)
    remask.run(str(dbs[0]), None, apply=True, backup_dir=str(bak))
    (first,) = bak.iterdir()
    size = first.stat().st_size
    with pytest.raises(FileExistsError):
        remask.backup(str(dbs[0]), str(bak))
    assert first.stat().st_size == size


def test_chat_text_is_cut_to_the_writers_limit(dbs, tmp_path):
    db = sqlite3.connect(dbs[0])
    db.execute("UPDATE chat_inbound SET text=?", (("pin 482 " * 100)[:500],))
    db.commit()
    db.close()
    remask.run(str(dbs[0]), None, apply=True, backup_dir=str(tmp_path))
    assert len(read(dbs[0], "SELECT text FROM chat_inbound")[0][0]) <= remask.MAX_TEXT


def test_lines_without_a_text_key_stay_without_it_and_do_not_count(dbs, tmp_path):
    state, mem = dbs
    db = sqlite3.connect(state)
    db.execute("UPDATE calls SET transcript=?, record=?", (json.dumps([{"seq": 1, "who": "agent"}]), memory_json()))
    db.execute("DELETE FROM call_events")
    db.execute("INSERT INTO call_events(call_id, at, kind, data) VALUES(?,?,?,?)", (ID, "t", "call.transcript", json.dumps({"who": "agent"})))
    db.execute("INSERT INTO call_events(call_id, at, kind, data) VALUES(?,?,?,?)", (ID, "t", "call.feedback", json.dumps({"rating": 5})))
    db.execute("DELETE FROM chat_inbound")
    db.commit()
    db.close()
    assert remask.run(str(state), None, apply=True, backup_dir=str(tmp_path))["rows_changed"] == 0
    assert "text" not in read(state, "SELECT transcript FROM calls")[0][0]
    assert all("null" not in d and "comment" not in d for (d,) in read(state, "SELECT data FROM call_events"))


def test_a_masked_feedback_comment_is_cut_to_500(dbs, tmp_path):
    state, mem = dbs
    db = sqlite3.connect(state)
    db.execute("UPDATE call_events SET data=? WHERE kind='call.feedback'", (json.dumps({"rating": 4, "comment": ("pin 482 " * 100)[:500]}),))
    db.commit()
    db.close()
    remask.run(str(state), None, apply=True, backup_dir=str(tmp_path))
    c = json.loads(read(state, "SELECT data FROM call_events WHERE kind='call.feedback'")[0][0])["comment"]
    assert len(c) <= 500 and "482" not in c


@pytest.mark.parametrize("how", ["shell", "persisted"])
def test_a_postgres_store_is_never_reported_as_remasked_from_its_old_file(tmp_path, monkeypatch, how):
    if how == "shell":
        monkeypatch.setenv("STORE_BACKEND", "postgres")
    else:
        monkeypatch.delenv("STORE_BACKEND", raising=False)
        env_file = tmp_path / ".env"
        env_file.write_text("STORE_BACKEND=postgres\n")
        real = remask.on_postgres
        monkeypatch.setattr(remask, "on_postgres", lambda: real(env_file))
    monkeypatch.delenv("CALLSTATE_PG_HOST", raising=False)
    db = tmp_path / "state.db"
    db.write_bytes(b"archived")
    with pytest.raises(SystemExit, match="remask_pg.sh"):
        remask.run(str(db), None, True, str(tmp_path / "bk"), service_urls=[])
    assert db.read_bytes() == b"archived" and not (tmp_path / "bk").exists()


def test_on_postgres_the_state_rows_are_masked_through_the_store(dbs, tmp_path, monkeypatch):
    """The Postgres path with the store on SQLite: the same tx, jobs and attachment count."""
    from synapse.callstate.store import Store
    state, _ = dbs
    before = read(state, "SELECT transcript FROM calls")
    monkeypatch.setenv("STORE_BACKEND", "postgres")
    monkeypatch.setenv("CALLSTATE_PG_HOST", "db.callstate")
    monkeypatch.setattr(remask, "Store", lambda path, backend: Store(str(state), backend="sqlite"))
    dry = remask.run("postgres", None)
    assert dry["rows_changed"] > 0 and read(state, "SELECT transcript FROM calls") == before
    done = remask.run("postgres", None, True, str(tmp_path / "bk"), service_urls=[])
    assert done["rows_changed"] == dry["rows_changed"] and read(state, "SELECT transcript FROM calls") != before
    assert remask.run("postgres", None)["rows_changed"] == 0


def test_a_real_postgres_store_is_masked_in_place(tmp_path, monkeypatch):
    """The Postgres path against the test's own Postgres schema: the rows call-state wrote, masked in one transaction."""
    if not os.environ.get("CALLSTATE_PG_SCHEMA"):
        pytest.skip("needs the postgres store backend (STORE_BACKENDS=postgres)")
    from synapse.callstate.store import Store
    monkeypatch.setenv("STORE_BACKEND", "postgres")  # the operator's shell on a Postgres stack
    tr = json.dumps([{"seq": 1, "at": "t", "who": "caller", "text": CLEAR}, {"seq": 2, "at": "t", "who": "agent", "text": "thanks"}])
    store = Store("unused", backend="postgres")
    try:
        with store.tx():
            store.conn.execute("INSERT INTO calls(id, room, state, transcript, record, worker_hash, keypad_hash) VALUES(?,?,?,?,?,?,?)",
                               (ID, "room", "ended", tr, memory_json(summary=CLEAR, facts={"k": CLEAR}), "wh", "kh"))
            store.conn.execute("INSERT INTO call_events(call_id, at, kind, data) VALUES(?,?,?,?)",
                               (ID, "t", "call.transcript", json.dumps({"who": "caller", "text": CLEAR})))
            store.conn.execute("INSERT INTO chat_inbound(call_id, text, ts) VALUES(?,?,?)", (ID, CLEAR, "t"))
    finally:
        store.close()
    dry = remask.run("postgres", None)
    assert dry["rows_changed"] == 3
    done = remask.run("postgres", None, True, str(tmp_path / "bk"), service_urls=[])
    assert done["rows_changed"] == 3 and remask.run("postgres", None)["rows_changed"] == 0
    store = Store("unused", backend="postgres")
    try:
        text = repr([store.conn.execute(q).fetchall() for q in ("SELECT transcript, record FROM calls", "SELECT data FROM call_events",
                                                                 "SELECT text FROM chat_inbound")])
    finally:
        store.close()
    assert "482" not in text and "thanks" in text


def test_apply_refuses_when_a_service_container_runs_and_writes_nothing(dbs, tmp_path, monkeypatch):
    """The services publish no host port, so the probe on 8800/8801 sees nothing: the container names must refuse."""
    monkeypatch.setattr(remask, "running_containers", lambda: ["synapse-postgres-1", "synapse-memory-1"])
    before = read(dbs[0], "SELECT * FROM calls")
    bak = tmp_path / "bak"
    bak.mkdir(mode=0o700)
    with pytest.raises(SystemExit) as e:
        remask.run(str(dbs[0]), str(dbs[1]), apply=True, backup_dir=str(bak), service_urls=[])
    assert e.value.code not in (0, None) and "synapse-memory-1" in str(e.value)
    assert read(dbs[0], "SELECT * FROM calls") == before and list(bak.iterdir()) == []


def test_a_failing_podman_ps_refuses(monkeypatch):
    monkeypatch.setattr(remask.shutil, "which", lambda n: "/x/podman")
    monkeypatch.setattr(remask.subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 1, "", "boom"))
    with pytest.raises(SystemExit):
        REAL_RUNNING_CONTAINERS()
