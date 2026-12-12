"""One-off: run the stored caller-speech text through synapse.guard.mask_display again.

Why: text stored by an older masker may hold a short PIN or CVV in clear. Idempotent: a second run
changes nothing, so it can run again after the masker is narrowed.

  remask_stored.py --state-db P --memory-db P                       dry run: counts only, never values or ids
  remask_stored.py --state-db P --memory-db P --apply --backup-dir D  0600 backups (inside each db's lock), then one transaction per db; refused while call-state or memory runs

When the store is Postgres (STORE_BACKEND in the shell or in .env) the state rows are masked there, in one transaction through
call-state's own store, refused while call-state runs; --state-db then only asks for the state side. The server is not published,
so run scripts/remask_pg.sh, which dumps first. Old row versions and WAL can keep the clear text.

Not covered (also printed after --apply): escalations.attachment (counted, not rewritten), facts keys, `who`, other
event kinds (call.signal, call.speaking, call.step, call.moved: agent or flow values, not caller text).
calls.flow and calls.pending JSON columns hold no caller-typed or spoken text (flow: line, name, version, graph and a
step/event/time trace; pending: card_id, action, confirmed_at), so they are not rewritten.
Residual clear copies: call-state runs journal_mode=DELETE, so the old -journal file and VACUUM temp pages hold the
plaintext and are unlinked, not erased. secure_delete zeroes freed pages in the main file only. Secure-erase the disk
or rely on full-disk encryption; the backups are the intended (and only intended) clear copy.

Fields: calls.transcript[].text, calls.record (intent, summary, done, pending, facts values), call_events.data.text of
call.transcript and call.transcript_update rows,
call.feedback data.comment, chat_inbound.text, mem.text, checkpoints.text. Ids, hashes, keys and timestamps are never rewritten. A mask can lengthen text, so
each value is cut to the writer's limit after masking (a count of cut values is reported)."""
import argparse
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import urllib.error
import urllib.request
from urllib.parse import quote
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))  # run as a script
from synapse.callmemory import MAX_VALUE  # noqa: E402
from synapse.callstate import pgconn  # noqa: E402
from synapse.callstate.store import Store  # noqa: E402
from synapse.callstate.transcript import MAX_TEXT  # noqa: E402
from synapse.guard import mask_display  # noqa: E402

EVENT_FIELDS = {"call.transcript": "text", "call.transcript_update": "text", "call.feedback": "comment"}
NOT_COVERED = ("escalations.attachment (counted only)", "facts keys", "who", "call.signal / call.speaking / call.step / call.moved events")
RECORD_LIMITS = {"intent": 200, "summary": 4000}


class Tally(dict):
    def hit(self, field, changed, cut):
        t = self.setdefault(field, {"values": 0, "changed": 0, "cut": 0})
        t["values"] += 1
        t["changed"] += changed
        t["cut"] += cut


def fix(text, limit, tally, field):
    """Masked then cut: a half number cannot leak, and a cut value never goes past the writer's limit."""
    if not isinstance(text, str):
        return text
    new = mask_display(text)
    cut = limit is not None and len(new) > limit
    if cut:
        new = new[:limit]
    tally.hit(field, new != text, cut)
    return new


def fix_transcript(raw, tally):
    lines = json.loads(raw)
    for line in lines:
        if "text" in line:
            line["text"] = fix(line["text"], MAX_TEXT, tally, "calls.transcript")
    return json.dumps(lines)


def fix_record(raw, tally):
    rec = json.loads(raw)
    for k, limit in RECORD_LIMITS.items():
        rec[k] = fix(rec.get(k, ""), limit, tally, f"calls.record.{k}")
    for k in ("done", "pending"):
        rec[k] = [fix(x, MAX_VALUE, tally, f"calls.record.{k}") for x in rec.get(k) or []]
    rec["facts"] = {k: fix(v, MAX_VALUE, tally, "calls.record.facts") for k, v in (rec.get("facts") or {}).items()}
    return json.dumps(rec)


def fix_event(raw, tally, key="text"):
    data = json.loads(raw)
    if key in data:  # a line without the key stays without it
        data[key] = fix(data[key], 500 if key == "comment" else None, tally, "call_events.data")
    return json.dumps(data)


def rows(db, sql, args=()):
    return db.execute(sql, args).fetchall()


def state_jobs(db, tally):
    """(sql to update one row, params) for every changed row; the callers decide whether to run them."""
    out = []
    for cid, tr, rec in rows(db, "SELECT id, transcript, record FROM calls"):
        new_tr, new_rec = fix_transcript(tr, tally), fix_record(rec, tally)
        # compare as parsed JSON so key order or spacing alone never counts as a change
        if json.loads(new_tr) != json.loads(tr) or json.loads(new_rec) != json.loads(rec):
            out.append(("UPDATE calls SET transcript=?, record=? WHERE id=?", (new_tr, new_rec, cid)))
    for seq, kind, data in rows(db, f"SELECT seq, kind, data FROM call_events WHERE kind IN ({','.join('?' * len(EVENT_FIELDS))})", tuple(EVENT_FIELDS)):
        new = fix_event(data, tally, EVENT_FIELDS[kind])
        if json.loads(new) != json.loads(data):
            out.append(("UPDATE call_events SET data=? WHERE seq=?", (new, seq)))
    try:
        inbound = rows(db, "SELECT id, text FROM chat_inbound")
    except sqlite3.OperationalError:
        inbound = []
    for rid, text in inbound:
        new = fix(text, MAX_TEXT, tally, "chat_inbound.text")
        if new != text:
            out.append(("UPDATE chat_inbound SET text=? WHERE id=?", (new, rid)))
    return out


def memory_jobs(db, tally):
    out = []
    for rowid, text in rows(db, "SELECT rowid, text FROM mem"):
        new = fix(text, None, tally, "mem.text")
        if new != text:
            out.append(("UPDATE mem SET text=? WHERE rowid=?", (new, rowid)))
    try:
        cps = rows(db, "SELECT call_id, text FROM checkpoints")
    except sqlite3.OperationalError:
        cps = []
    for cid, text in cps:
        new = fix(text, None, tally, "checkpoints.text")
        if new != text:
            out.append(("UPDATE checkpoints SET text=? WHERE call_id=?", (new, cid)))
    return out


def attachments(db):
    """Counted only: nothing in the tree writes a non-null attachment yet, and its keys are not known."""
    if "escalations" not in pgconn.tables(db):  # asked first: a failed statement would abort a Postgres transaction
        return 0
    return db.execute("SELECT COUNT(*) FROM escalations WHERE attachment IS NOT NULL").fetchone()[0]


def on_postgres(env_file=None) -> bool:
    """The shell or the persisted choice says so; either one is enough, since masking the old file would report success."""
    path = env_file or Path(__file__).resolve().parent.parent / ".env"
    lines = path.read_text().splitlines() if path.is_file() else []
    persisted = next((x.split("=", 1)[1].strip("\"'") for x in lines if x.startswith("STORE_BACKEND=")), "")
    return "postgres" in (persisted, os.environ.get("STORE_BACKEND"))


def remask_postgres(tally, apply):
    """(rows to change, attachments). Opening the store takes call-state's singleton, so it refuses while call-state runs.
    shortcut: one transaction under the store's session limits (30 s); a store too big for that writes nothing, batch it then."""
    try:
        store = Store("unused", backend="postgres")
    except pgconn.SecondProcess as e:
        raise SystemExit(f"REFUSED: {e}. Stop call-state first; nothing was written.") from None
    try:
        with store.tx():
            todo = state_jobs(store.conn, tally)
            untouched = attachments(store.conn)
            for sql, params in todo if apply else ():
                store.conn.execute(sql, params)
        return len(todo), untouched
    finally:
        store.close()


def connect(path, mode):
    """Never creates a file: mode=ro / rw fail on a missing path. The path is percent-encoded, not string-built."""
    return sqlite3.connect(f"file:{quote(str(Path(path).resolve()))}?mode={mode}", uri=True)


def backup(path, backup_dir):
    """Copy of the locked db into a new 0600 file; never overwrites or follows a link."""
    d = Path(backup_dir)
    d.mkdir(mode=0o700, exist_ok=True)
    st = d.lstat()
    if d.is_symlink() or st.st_uid != os.geteuid() or st.st_mode & 0o077:
        raise SystemExit(f"backup dir {d} must be a real directory you own, mode 0700")
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    dest = d / f"{Path(path).name}.{stamp}.bak"
    os.close(os.open(dest, os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600))
    # a separate reader: the lock holder cannot back itself up (it hangs); readers are allowed until the first write
    src, dst = connect(path, "ro"), sqlite3.connect(dest)
    try:
        src.backup(dst)
    finally:
        src.close()
        dst.close()
    return dest


def service_urls_default():
    return [f"http://127.0.0.1:{os.environ.get('CALLSTATE_PORT', '8800')}/healthz",
            f"http://127.0.0.1:{os.environ.get('MEMORY_PORT', '8801')}/healthz"]


def refuse_if_live(urls):
    """Any HTTP answer (even 404) or an unclear failure counts as live; only a refused connection counts as stopped."""
    for url in urls:
        try:
            urllib.request.urlopen(url, timeout=2).close()
        except urllib.error.HTTPError:
            pass
        except OSError as e:
            if isinstance(getattr(e, "reason", e), ConnectionRefusedError):
                continue
        raise SystemExit(f"REFUSED: a service answers at {url}. Stop call-state and memory first; nothing was written.")


def running_containers():
    """Names of running podman containers; [] where podman is absent (a throwaway container, a host without it).
    A failing `podman ps` refuses: a service we cannot see may be live."""
    if not shutil.which("podman"):
        return []
    r = subprocess.run(["podman", "ps", "--format", "{{.Names}}"], capture_output=True, text=True, timeout=30)
    if r.returncode:
        raise SystemExit("REFUSED: podman ps failed, so a running call-state or memory cannot be ruled out; nothing was written.")
    return r.stdout.split()


def refuse_if_containers():
    """The services publish no port to the host, so the HTTP probe cannot see them; their container names (as scripts/remask_pg.sh) do."""
    for name in running_containers():
        if re.fullmatch(r"synapse-(callstate|memory)-[0-9]+", name):
            raise SystemExit(f"REFUSED: container {name} is running. Stop call-state and memory first; nothing was written.")


def check_exists(*paths):
    for p in paths:
        if p and not Path(p).is_file():
            raise SystemExit(f"no such db: {p}; nothing was written")


def run(state_db, memory_db, apply=False, backup_dir=None, service_urls=None):
    """Returns {"state": tally, "memory": tally, "rows_changed": n, "attachments_not_touched": n}."""
    pg = bool(state_db) and on_postgres()
    if pg and not os.environ.get("CALLSTATE_PG_HOST"):  # on the host: the server is not reachable from here
        raise SystemExit("REFUSED: the store is Postgres, so the state file is the old copy; nothing was written. "
                         "Run scripts/remask_pg.sh (for --memory-db alone, run without --state-db).")
    report = {"rows_changed": 0, "attachments_not_touched": 0}
    stores = ((state_db, "state", state_jobs), (memory_db, "memory", memory_jobs))
    if apply:
        if not backup_dir:
            raise SystemExit("--apply needs --backup-dir")
        check_exists(None if pg else state_db, memory_db)
        refuse_if_live(service_urls_default() if service_urls is None else service_urls)
        refuse_if_containers()
    for path, name, jobs in stores:
        if not path:
            continue
        tally = Tally()
        if pg and name == "state":
            n, report["attachments_not_touched"] = remask_postgres(tally, apply)
            report[name] = dict(tally)
            report["rows_changed"] += n
            continue
        db = connect(path, "rw" if apply else "ro")
        try:
            if apply:
                db.execute("PRAGMA secure_delete=ON")  # freed pages are zeroed, so masked text leaves the file
                db.execute("BEGIN IMMEDIATE")
                print("backup", backup(path, backup_dir))
            todo = jobs(db, tally)
            if name == "state":
                report["attachments_not_touched"] = attachments(db)
            for sql, params in todo if apply else ():
                db.execute(sql, params)
            if apply:
                if name == "memory":
                    db.execute("INSERT INTO mem(mem) VALUES('optimize')")
                db.commit()
                db.execute("VACUUM")
        finally:
            db.close()
        report[name] = dict(tally)
        report["rows_changed"] += len(todo)
    if apply:
        print("NOT rewritten: " + "; ".join(NOT_COVERED) + "; calls.flow and calls.pending hold no caller text (inspected).", file=sys.stderr)
        print(f"WARNING: the backups in {backup_dir} hold the CLEAR secrets. Delete them once the owner has verified the result.", file=sys.stderr)
    return report


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--state-db")
    ap.add_argument("--memory-db")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--backup-dir")
    a = ap.parse_args()
    if not (a.state_db or a.memory_db):
        ap.error("give --state-db and/or --memory-db")
    print(json.dumps(run(a.state_db, a.memory_db, a.apply, a.backup_dir), indent=2))  # counts only
