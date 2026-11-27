"""scripts/backup_store.py: the per-store snapshot and the restore that re-applies every erasure (decision 0120).
Everything runs on tmp_path fixtures; nothing here reaches a container, a volume or the live stores."""
import json
import os
import shutil
import sqlite3
import subprocess
import sys
from datetime import timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from synapse.memory.app import create_app
from tests.test_memory import Clock, FakeCallState, auth, save
from tests.test_memory_layers import claim, result
from tests.test_mem0_store import WordEmbedder, scan

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import backup_store  # noqa: E402

SECRET = "SECRETVALUE-7f3a9c"  # planted in every file a backup must never carry
STAFF = {"X-Staff-Token": "s" * 40}
CANARY = "zanzibarquokka"  # no digits: masking must not be what removes it


def files_bytes(d: Path) -> bytes:
    return b"".join(p.read_bytes() for p in sorted(d.rglob("*")) if p.is_file())


# --- snapshot ---

def test_snapshot_copies_sqlite_without_free_pages_and_other_files(tmp_path):
    src, out = tmp_path / "src", tmp_path / "out"
    (src / "approved").mkdir(parents=True)
    db = sqlite3.connect(src / "answers.db")
    db.execute("CREATE TABLE t(x)")
    db.execute("INSERT INTO t VALUES ('kept'), ('FREEDTEXT-gone')")
    db.commit()
    db.execute("DELETE FROM t WHERE x LIKE 'FREED%'")  # no secure_delete: the text stays in a free page of the source
    db.commit()
    db.close()
    assert b"FREEDTEXT-gone" in (src / "answers.db").read_bytes()
    (src / "approved" / "doc.md").write_text("a document")
    got = backup_store.snapshot(src, out)
    assert got == {"databases": 1, "files": 1, "skipped": 0}
    assert sqlite3.connect(out / "answers.db").execute("SELECT x FROM t").fetchall() == [("kept",)]
    assert b"FREEDTEXT-gone" not in (out / "answers.db").read_bytes()  # VACUUM INTO, not a page copy
    assert (out / "approved" / "doc.md").read_text() == "a document"
    assert oct((out / "answers.db").stat().st_mode & 0o777) == "0o600" and oct(out.stat().st_mode & 0o777) == "0o700"


def test_snapshot_refuses_a_source_under_secrets_pki_or_an_env_file(tmp_path):
    for bad in (tmp_path / ".secrets" / "demo", tmp_path / ".pki" / "live", tmp_path / ".env"):
        bad.mkdir(parents=True)
        with pytest.raises(SystemExit, match="refused"):
            backup_store.snapshot(bad, tmp_path / f"out-{bad.name}")


def test_snapshot_never_carries_a_credential_inside_a_store(tmp_path):
    # mutation: dropping the skip rule (or following symlinks) puts the planted value into the backup
    src, out = tmp_path / "src", tmp_path / "out"
    (src / ".secrets").mkdir(parents=True)
    (src / ".secrets" / "x").write_text(SECRET)
    (src / ".env").write_text(f"K={SECRET}\n")
    (src / "staff_token").write_text(SECRET)
    (src / "tls.key").write_text(SECRET)
    outside = tmp_path / "outside"
    outside.write_text(SECRET)
    (src / "link").symlink_to(outside)
    (src / "audit.jsonl").write_text('{"a":1}\n')
    got = backup_store.snapshot(src, out)
    assert got["files"] == 1 and got["skipped"] == 6  # .secrets and its file, .env, staff_token, tls.key, link
    assert SECRET.encode() not in files_bytes(out)


def test_snapshot_drops_console_sessions(tmp_path):
    # sessions carry the csrf value in clear: a restored session must not sign anyone in
    src, out = tmp_path / "src", tmp_path / "out"
    src.mkdir()
    db = sqlite3.connect(src / "console.sqlite3")
    db.execute("CREATE TABLE sessions(id_hash TEXT, user_id INT, csrf TEXT, created_at REAL, last_seen REAL)")
    db.execute("CREATE TABLE users(id INT, name TEXT)")
    db.execute("INSERT INTO sessions VALUES ('h', 1, ?, 0, 0)", (SECRET,))
    db.execute("INSERT INTO users VALUES (1, 'ana')")
    db.commit()
    db.close()
    backup_store.snapshot(src, out)
    c = sqlite3.connect(out / "console.sqlite3")
    assert c.execute("SELECT count(*) FROM sessions").fetchone() == (0,) and c.execute("SELECT name FROM users").fetchall() == [("ana",)]
    assert SECRET.encode() not in (out / "console.sqlite3").read_bytes()


def test_snapshot_reads_a_wal_database_mid_write(tmp_path):
    src, out = tmp_path / "src", tmp_path / "out"
    src.mkdir()
    w = sqlite3.connect(src / "studio.db")
    w.execute("PRAGMA journal_mode=WAL")
    w.execute("CREATE TABLE t(x)")
    w.execute("INSERT INTO t VALUES (1)")
    w.commit()
    w.execute("BEGIN IMMEDIATE")
    w.execute("INSERT INTO t VALUES ('uncommitted')")
    backup_store.snapshot(src, out)
    w.rollback()
    assert sqlite3.connect(out / "studio.db").execute("SELECT x FROM t").fetchall() == [(1,)]
    assert not list(out.glob("*-wal")) and not list(out.glob("*-shm"))


def test_a_wal_store_that_will_not_open_read_only_is_read_from_a_private_copy(tmp_path, monkeypatch):
    # a stopped service leaves its -wal on a :ro mount, and an older SQLite may refuse a read-only open with no -shm it can
    # write. Mutation: without the fallback the store fails; reading the source rw would write next to it
    stopped, src, out = tmp_path / "live", tmp_path / "src", tmp_path / "out"
    stopped.mkdir()
    w = sqlite3.connect(stopped / "studio.db")
    w.execute("PRAGMA journal_mode=WAL")
    w.execute("PRAGMA wal_autocheckpoint=0")
    w.execute("CREATE TABLE t(x)")
    w.execute("INSERT INTO t VALUES ('only in the wal')")
    w.commit()
    shutil.copytree(stopped, src)  # what the stopped service left: the db, its -wal and -shm
    w.close()
    before = {p.name: p.read_bytes() for p in src.iterdir()}
    assert "studio.db-wal" in before

    def refuse_ro(path):
        raise sqlite3.OperationalError("unable to open database file")
    monkeypatch.setattr(backup_store, "open_ro", refuse_ro)
    assert backup_store.snapshot(src, out)["databases"] == 1
    assert sqlite3.connect(out / "studio.db").execute("SELECT x FROM t").fetchall() == [("only in the wal",)]
    assert {p.name: p.read_bytes() for p in src.iterdir()} == before  # the source was never written
    assert sorted(p.name for p in out.iterdir()) == ["studio.db"]


def test_the_cli_prints_counts_only(tmp_path):
    src = tmp_path / "src"
    src.mkdir()
    (src / "audit.jsonl").write_text('{"customer_id":"C1234"}\n')
    r = subprocess.run([sys.executable, str(ROOT / "scripts" / "backup_store.py"), "snapshot", str(src), str(tmp_path / "out")],
                       capture_output=True, text=True, timeout=30)
    assert r.returncode == 0 and json.loads(r.stdout) == {"databases": 0, "files": 1, "skipped": 0}
    assert "C1234" not in r.stdout + r.stderr


# --- restore: erasures re-applied (decision 0120) ---

@pytest.fixture
def live(tmp_path, monkeypatch):
    """The memory service on tmp_path/live/memory (the stack's layout: memory.db, mem0/, audit.jsonl) and a call-state
    state.db with voice consent rows. FakeCallState: calls a and e are C1001 (e has ended), b is C1002."""
    (tmp_path / "staff").write_text("s" * 40)
    (tmp_path / "staff").chmod(0o600)
    monkeypatch.setenv("STAFF_TOKEN_FILE", str(tmp_path / "staff"))
    clock, mem = Clock(), tmp_path / "live" / "memory"
    app = create_app(FakeCallState(), str(mem / "memory.db"), retention_days=3650, now=clock, embedder=WordEmbedder(), job_token="job-token")
    c = TestClient(app)
    st = tmp_path / "live" / "state" / "state.db"
    state_db(st, [("C1001", clock().timestamp()), ("C1002", clock().timestamp())])
    yield c, clock, mem, st
    app.state.close()


def plant(c, call="e", text=CANARY):
    """A transcript, its episode and job, and a Mem0 fact for the call's customer."""
    assert save(c, call, f"caller: my dog is called {text}").status_code == 200
    assert result(c, claim(c).json(), [{"op": "add", "text": f"Has a dog called {text}"}]).json()["applied"] == 1


def state_db(path: Path, consent, optout=()):
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path)
    db.execute("CREATE TABLE IF NOT EXISTS voice_consent(customer_id TEXT, call_id TEXT, granted_at REAL, revoked_at REAL)")
    db.execute("CREATE TABLE IF NOT EXISTS voice_optout(customer_id TEXT PRIMARY KEY, status TEXT, at REAL)")
    db.executemany("INSERT INTO voice_consent VALUES (?, 'k', ?, NULL)", consent)
    db.executemany("INSERT OR REPLACE INTO voice_optout VALUES (?,?,?)", optout)
    db.commit()
    db.close()


def take(root: Path, name: str, mem: Path, st: Path) -> Path:
    """One backup folder in the layout scripts/backup.sh writes."""
    b = root / name
    backup_store.snapshot(mem, b / "memory")
    backup_store.snapshot(st.parent, b / "callstate-state")
    (b / "manifest.json").write_text(json.dumps({"status": "ok"}))
    return b


def mem_rows(staging: Path, sql: str):
    return sqlite3.connect(staging / "memory" / "memory.db").execute(sql).fetchall()


@pytest.mark.parametrize("ledger", ["audit.jsonl", "memory.db"])  # the live audit lines, or the live tombstone table
def test_restore_reapplies_a_forget_made_after_the_backup(tmp_path, live, ledger):
    c, clock, mem, st = live
    plant(c)
    plant(c, "b", "leedsterrier")  # C1002: must survive
    state_db(st, [], [("C1001", "declined", clock().timestamp())])
    old = take(tmp_path / "backups", "20261101-000000", mem, st)
    assert "memory/mem0/qdrant/collection/facts/storage.sqlite" in scan(old, CANARY)  # what the restore must not bring back
    clock.t += timedelta(days=1)
    assert c.delete("/customers/C1001/memory", headers=STAFF).status_code == 200
    out = tmp_path / "staging"
    got = backup_store.restore(old, out, ledgers=[mem / ledger])
    assert got == {"erasures": 1, "memory_rows_removed": 1, "facts_removed": 1, "consent_rows_removed": 0}  # the transcript; its job is done
    assert scan(out, CANARY) == []  # mutation: skip reapply_memory, or the Mem0 orphan delete, and the canary stays
    assert "memory/mem0/qdrant/collection/facts/storage.sqlite" in scan(out, "leedsterrier")
    assert mem_rows(out, "SELECT customer_id FROM fact_map") == [("C1002",)]
    assert mem_rows(out, "SELECT customer_id FROM erased") == [("C1001",)]  # the tombstone travels with the restored file
    # a memory forget alone proves no voice erase (the retention peer uses this route too): the voice rows stay as they were
    s = sqlite3.connect(out / "callstate-state" / "state.db")
    assert sorted(s.execute("SELECT customer_id FROM voice_consent").fetchall()) == [("C1001",), ("C1002",)]
    assert s.execute("SELECT customer_id, status FROM voice_optout").fetchall() == [("C1001", "declined")]


def test_restore_keeps_what_a_returning_customer_said_after_the_forget(tmp_path, live):
    # mutation: dropping the `ts <=` bound deletes everything the customer said after coming back
    c, clock, mem, st = live
    plant(c)
    clock.t += timedelta(hours=1)
    c.delete("/customers/C1001/memory", headers=STAFF)
    clock.t += timedelta(hours=2)  # past the 1-hour fence: a new call saves again
    plant(c, "e", "cameback")
    state_db(st, [("C1001", clock().timestamp())])  # consent granted again after the forget
    b = take(tmp_path / "backups", "20261101-040000", mem, st)
    got = backup_store.restore(b, tmp_path / "staging", no_newer_source=True)
    assert got["memory_rows_removed"] == 0 and got["facts_removed"] == 0
    assert scan(tmp_path / "staging", "cameback") and len(mem_rows(tmp_path / "staging", "SELECT 1 FROM fact_map")) == 1
    assert sqlite3.connect(tmp_path / "staging" / "callstate-state" / "state.db").execute(
        "SELECT count(*) FROM voice_consent WHERE customer_id='C1001'").fetchone() == (2,)  # no newer backup proves a voice erase


def test_restore_takes_erasures_from_newer_backups_when_the_live_store_is_gone(tmp_path, live):
    c, clock, mem, st = live
    plant(c)
    backups = tmp_path / "backups"
    old = take(backups, "20261101-000000", mem, st)
    clock.t += timedelta(days=1)
    c.delete("/calls/a/memory", headers=auth("a"))  # the caller's own forget
    db = sqlite3.connect(st)  # what call-state's voice-only erase does: consent rows gone, an `erased` tombstone kept
    db.execute("DELETE FROM voice_consent WHERE customer_id='C1002'")
    db.execute("INSERT INTO voice_optout VALUES ('C1002', 'erased', ?)", (clock().timestamp(),))
    db.commit()
    db.close()
    take(backups, "20261102-000000", mem, st)
    got = backup_store.restore(old, tmp_path / "staging")  # no --ledger: the newer backup is the only source
    assert got["erasures"] == 1 and got["consent_rows_removed"] == 1 and got["facts_removed"] == 1
    s = sqlite3.connect(tmp_path / "staging" / "callstate-state" / "state.db")
    assert s.execute("SELECT customer_id FROM voice_consent").fetchall() == [("C1001",)]  # the call route forgets memory only
    assert s.execute("SELECT customer_id, status FROM voice_optout").fetchall() == [("C1002", "erased")]
    assert scan(tmp_path / "staging", CANARY) == []
    assert '"forget_call"' in (tmp_path / "staging" / "memory" / "audit.jsonl").read_text()  # the restored ledger is the union


def full_forget_in_callstate(st: Path, cid: str) -> None:
    """What call-state's full forget does after the memory delete: every consent row and the opt-out row go."""
    db = sqlite3.connect(st)
    db.execute("DELETE FROM voice_consent WHERE customer_id=?", (cid,))
    db.execute("DELETE FROM voice_optout WHERE customer_id=?", (cid,))
    db.commit()
    db.close()


def test_a_full_forget_proved_by_a_newer_backup_removes_the_voice_rows(tmp_path, live):
    # mutation: ignoring the newer backup's rows keeps the consent; dropping the proof check removes them on a memory-only forget
    c, clock, mem, st = live
    plant(c)
    state_db(st, [], [("C1001", "declined", clock().timestamp()), ("C1002", "declined", clock().timestamp())])
    backups = tmp_path / "backups"
    old = take(backups, "20261101-000000", mem, st)
    clock.t += timedelta(days=1)
    c.delete("/customers/C1001/memory", headers=STAFF)
    full_forget_in_callstate(st, "C1001")
    take(backups, "20261102-000000", mem, st)
    got = backup_store.restore(old, tmp_path / "staging")
    assert got["consent_rows_removed"] == 1
    s = sqlite3.connect(tmp_path / "staging" / "callstate-state" / "state.db")
    assert s.execute("SELECT customer_id FROM voice_consent").fetchall() == [("C1002",)]
    assert s.execute("SELECT customer_id, status FROM voice_optout").fetchall() == [("C1002", "declined")]  # another customer's stays


def test_a_memory_only_forget_keeps_consent_and_a_declined_opt_out(tmp_path, live):
    # the retention peer's forget_customer: memory goes, call-state's rows stay live, so the newer backup still holds them
    c, clock, mem, st = live
    plant(c)
    state_db(st, [], [("C1001", "declined", clock().timestamp())])
    backups = tmp_path / "backups"
    old = take(backups, "20261101-000000", mem, st)
    clock.t += timedelta(days=1)
    c.delete("/customers/C1001/memory", headers=STAFF)
    take(backups, "20261102-000000", mem, st)
    got = backup_store.restore(old, tmp_path / "staging")
    assert got["consent_rows_removed"] == 0 and got["facts_removed"] == 1
    s = sqlite3.connect(tmp_path / "staging" / "callstate-state" / "state.db")
    assert sorted(s.execute("SELECT customer_id FROM voice_consent").fetchall()) == [("C1001",), ("C1002",)]
    assert s.execute("SELECT customer_id, status FROM voice_optout").fetchall() == [("C1001", "declined")]


def test_the_proof_is_the_first_backup_taken_after_the_forget(tmp_path, live):
    # mutation: reading a backup taken before the forget finds the rows still there and keeps them
    c, clock, mem, st = live
    plant(c)
    backups = tmp_path / "backups"
    old = take(backups, "20250101-000000", mem, st)
    take(backups, "20250601-000000", mem, st)  # nothing changed yet; Clock starts 2026-01-01
    c.delete("/customers/C1001/memory", headers=STAFF)
    full_forget_in_callstate(st, "C1001")
    take(backups, "20261102-000000", mem, st)
    assert backup_store.restore(old, tmp_path / "staging")["consent_rows_removed"] == 1


def test_a_call_route_forget_proves_no_voice_erase(tmp_path, live):
    # the caller's own memory forget, then a re-enrol (the opt-out row goes live, a new consent row comes): not an erasure, so the
    # restored rows stay. Mutation: treating forget_call as call-state's full forget removes them
    c, clock, mem, st = live
    plant(c)
    state_db(st, [], [("C1001", "declined", clock().timestamp())])
    backups = tmp_path / "backups"
    old = take(backups, "20261101-000000", mem, st)
    clock.t += timedelta(days=1)
    c.delete("/calls/a/memory", headers=auth("a"))
    db = sqlite3.connect(st)
    db.execute("DELETE FROM voice_optout WHERE customer_id='C1001'")
    db.commit()
    db.close()
    take(backups, "20261102-000000", mem, st)
    backup_store.restore(old, tmp_path / "staging")
    s = sqlite3.connect(tmp_path / "staging" / "callstate-state" / "state.db")
    assert s.execute("SELECT customer_id, status FROM voice_optout").fetchall() == [("C1001", "declined")]


def test_restore_without_a_newer_erasure_source_is_refused(tmp_path, live):
    _, _, mem, st = live
    b = take(tmp_path / "backups", "20261101-000000", mem, st)
    with pytest.raises(SystemExit, match="no erasure source newer"):
        backup_store.restore(b, tmp_path / "staging")
    assert not (tmp_path / "staging").exists()


def test_a_newer_backup_without_memory_files_is_no_erasure_source(tmp_path, live):
    # S2: a failed or partial run leaves a manifest and nothing else; it proves nothing about forgets made since
    _, _, mem, st = live
    b = take(tmp_path / "backups", "20261101-000000", mem, st)
    (tmp_path / "backups" / "20261102-000000").mkdir()
    (tmp_path / "backups" / "20261102-000000" / "manifest.json").write_text('{"status":"failed"}')
    with pytest.raises(SystemExit, match="no erasure source newer"):
        backup_store.restore(b, tmp_path / "staging")


def test_a_ledger_that_does_not_exist_is_refused(tmp_path, live):
    # S3: a mistyped --ledger path must not quietly pass the newer-source gate
    _, _, mem, st = live
    b = take(tmp_path / "backups", "20261101-000000", mem, st)
    with pytest.raises(SystemExit, match="does not exist"):
        backup_store.restore(b, tmp_path / "staging", ledgers=[tmp_path / "typo" / "audit.jsonl"])
    assert not (tmp_path / "staging").exists() and not (tmp_path / "staging.partial").exists()


def test_restore_refuses_a_ledger_line_it_cannot_read(tmp_path, live):
    # a line it skipped could be the one erasure that matters: fail closed, name the line, never its content
    _, _, mem, st = live
    b = take(tmp_path / "backups", "20261101-000000", mem, st)
    bad = tmp_path / "ledger.jsonl"
    bad.write_text('{"action":"forget_customer","customer_id":"C1001","ts":"2026-11-02T00:00:00+00:00"}\n{"action":"forget_cust')
    with pytest.raises(SystemExit, match=r"ledger.jsonl:2") as e:
        backup_store.restore(b, tmp_path / "staging", ledgers=[bad])
    assert "C1001" not in str(e.value)


def test_restore_refuses_a_staging_folder_that_holds_files(tmp_path, live):
    _, _, mem, st = live
    b = take(tmp_path / "backups", "20261101-000000", mem, st)
    (tmp_path / "staging").mkdir()
    (tmp_path / "staging" / "x").write_text("x")
    with pytest.raises(SystemExit, match="not empty"):
        backup_store.restore(b, tmp_path / "staging", no_newer_source=True)


def test_a_restore_that_fails_midway_leaves_no_staging_folder(tmp_path, live, monkeypatch):
    # mutation: building in place leaves a staging folder with memory re-applied but consent and the ledger not
    c, clock, mem, st = live
    plant(c)
    old = take(tmp_path / "backups", "20261101-000000", mem, st)

    def broken(*a, **k):
        raise RuntimeError("mem0 seam moved")
    monkeypatch.setattr("synapse.memory.mem0_store.Mem0Store.__init__", broken)
    with pytest.raises(RuntimeError):
        backup_store.restore(old, tmp_path / "staging", no_newer_source=True)
    assert not (tmp_path / "staging").exists() and (tmp_path / "staging.partial").is_dir()
    with pytest.raises(SystemExit, match="failed restore"):
        backup_store.restore(old, tmp_path / "staging", no_newer_source=True)


def test_the_runbook_command_restores_in_a_fresh_process(tmp_path, live):
    # the CLI path: sys.path, MEM0_DIR and the Mem0 import happen here, not in the test process
    c, clock, mem, st = live
    plant(c)
    old = take(tmp_path / "backups", "20261101-000000", mem, st)
    clock.t += timedelta(days=1)
    c.delete("/customers/C1001/memory", headers=STAFF)
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    env = {k: v for k, v in os.environ.items() if k not in ("MEM0_DIR", "MEMORY_DB")}
    r = subprocess.run([sys.executable, str(ROOT / "scripts" / "backup_store.py"), "restore", str(old), str(tmp_path / "staging"),
                        "--ledger", str(mem / "audit.jsonl")], capture_output=True, text=True, timeout=120, cwd=cwd, env=env)
    assert r.returncode == 0, r.stderr[-2000:]
    assert json.loads(r.stdout)["facts_removed"] == 1 and "C1001" not in r.stdout + r.stderr
    assert scan(tmp_path / "staging", CANARY) == []
    assert list(cwd.rglob("*")) == []  # Mem0 wrote nothing (config.json) outside the staged folder


def test_restore_erases_the_call_tries_of_a_forgotten_customer_up_to_the_forget(tmp_path, live):
    """call_tries (ADR 0081) names customers a call typed and missed. A forget_customer erasure takes the customer's tries of
    calls that started by then; a call after the forget, and another customer, keep theirs. A backup from before the table restores."""
    c, clock, mem, st = live
    plant(c)
    db = sqlite3.connect(st)
    db.execute("CREATE TABLE calls(id TEXT PRIMARY KEY, created_at REAL)")
    db.execute("CREATE TABLE call_tries(call_id TEXT, customer_id TEXT, PRIMARY KEY(call_id, customer_id))")
    db.execute("INSERT INTO calls VALUES('early', ?)", (clock().timestamp(),))
    db.executemany("INSERT INTO call_tries VALUES('early', ?)", [("C1001",), ("C1002",)])  # a row the live forget missed
    clock.t += timedelta(hours=1)
    assert c.delete("/customers/C1001/memory", headers=STAFF).status_code == 200
    clock.t += timedelta(hours=1)
    db.execute("INSERT INTO calls VALUES('late', ?)", (clock().timestamp(),))
    db.execute("INSERT INTO call_tries VALUES('late', 'C1001')")
    db.commit()
    db.close()
    old = take(tmp_path / "backups", "20261101-000000", mem, st)
    backup_store.restore(old, tmp_path / "staging", ledgers=[mem / "audit.jsonl"])
    s = sqlite3.connect(tmp_path / "staging" / "callstate-state" / "state.db")
    assert sorted(s.execute("SELECT call_id, customer_id FROM call_tries").fetchall()) == [("early", "C1002"), ("late", "C1001")]
