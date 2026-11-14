"""One-off: run the stored caller-speech text through synapse.guard.mask_display again.

Why: text stored before the masker hotfix (f294962) may hold a short PIN or CVV in clear. Idempotent: a second run
changes nothing, so it can run again after the masker is narrowed.

  remask_stored.py --state-db P --memory-db P                       dry run: counts only, never values or ids
  remask_stored.py --state-db P --memory-db P --apply --backup-dir D  0600 backups first, then one transaction per db

Fields: calls.transcript[].text, calls.record (intent, summary, done, pending, facts values), call_events.data.text of
call.transcript rows, mem.text. Ids, hashes, keys and timestamps are never rewritten. A mask can lengthen text, so
each value is cut to the writer's limit after masking (a count of cut values is reported)."""
import argparse
import json
import os
import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))  # run as a script
from synapse.callmemory import MAX_VALUE  # noqa: E402
from synapse.callstate.transcript import MAX_TEXT  # noqa: E402
from synapse.guard import mask_display  # noqa: E402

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
        line["text"] = fix(line.get("text"), MAX_TEXT, tally, "calls.transcript")
    return json.dumps(lines)


def fix_record(raw, tally):
    rec = json.loads(raw)
    for k, limit in RECORD_LIMITS.items():
        rec[k] = fix(rec.get(k, ""), limit, tally, f"calls.record.{k}")
    for k in ("done", "pending"):
        rec[k] = [fix(x, MAX_VALUE, tally, f"calls.record.{k}") for x in rec.get(k, [])]
    rec["facts"] = {k: fix(v, MAX_VALUE, tally, "calls.record.facts") for k, v in rec.get("facts", {}).items()}
    return json.dumps(rec)


def fix_event(raw, tally):
    data = json.loads(raw)
    data["text"] = fix(data.get("text"), None, tally, "call_events.data")
    return json.dumps(data)


def rows(db, sql):
    return db.execute(sql).fetchall()


def state_jobs(db, tally):
    """(sql to update one row, params) for every changed row; the callers decide whether to run them."""
    out = []
    for cid, tr, rec in rows(db, "SELECT id, transcript, record FROM calls"):
        new_tr, new_rec = fix_transcript(tr, tally), fix_record(rec, tally)
        # compare as parsed JSON so key order or spacing alone never counts as a change
        if json.loads(new_tr) != json.loads(tr) or json.loads(new_rec) != json.loads(rec):
            out.append(("UPDATE calls SET transcript=?, record=? WHERE id=?", (new_tr, new_rec, cid)))
    for seq, data in rows(db, "SELECT seq, data FROM call_events WHERE kind='call.transcript'"):
        new = fix_event(data, tally)
        if json.loads(new) != json.loads(data):
            out.append(("UPDATE call_events SET data=? WHERE seq=?", (new, seq)))
    return out


def memory_jobs(db, tally):
    out = []
    for rowid, text in rows(db, "SELECT rowid, text FROM mem"):
        new = fix(text, None, tally, "mem.text")
        if new != text:
            out.append(("UPDATE mem SET text=? WHERE rowid=?", (new, rowid)))
    return out


def attachments(db):
    """Counted only: nothing in the tree writes a non-null attachment yet, and its keys are not known."""
    try:
        return db.execute("SELECT COUNT(*) FROM escalations WHERE attachment IS NOT NULL").fetchone()[0]
    except sqlite3.OperationalError:
        return 0


def backup(path, backup_dir):
    dest = Path(backup_dir) / (Path(path).name + ".bak")
    os.close(os.open(dest, os.O_RDWR | os.O_CREAT | os.O_TRUNC, 0o600))
    with sqlite3.connect(f"file:{path}?mode=ro", uri=True) as src, sqlite3.connect(dest) as dst:
        src.backup(dst)
    os.chmod(dest, 0o600)
    return dest


def run(state_db, memory_db, apply=False, backup_dir=None):
    """Returns {"state": tally, "memory": tally, "rows_changed": n, "attachments_not_touched": n}."""
    report = {"rows_changed": 0, "attachments_not_touched": 0}
    stores = ((state_db, "state", state_jobs), (memory_db, "memory", memory_jobs))
    if apply:
        if not backup_dir:
            raise SystemExit("--apply needs --backup-dir")
        for path, _, _ in stores:
            if path:
                print("backup", backup(path, backup_dir))
    for path, name, jobs in stores:
        if not path:
            continue
        tally = Tally()
        db = sqlite3.connect(path) if apply else sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        try:
            db.execute("BEGIN IMMEDIATE") if apply else None
            todo = jobs(db, tally)
            if name == "state":
                report["attachments_not_touched"] = attachments(db)
            for sql, params in todo if apply else ():
                db.execute(sql, params)
            if apply:
                db.commit()
        finally:
            db.close()
        report[name] = dict(tally)
        report["rows_changed"] += len(todo)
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
