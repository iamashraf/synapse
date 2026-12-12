"""Snapshot one store folder into a backup, or restore a backup into a staging folder with every erasure re-applied.
`snapshot` is standard library only: scripts/backup.sh runs it inside a throwaway app-image container. Prints counts, never content.

  backup_store.py snapshot SRC OUT
      SQLite files by VACUUM INTO (a consistent copy with no free pages, so no freed text), other regular files copied.
  backup_store.py restore BACKUP STAGING [--ledger FILE]... [--no-newer-source]
      Copies BACKUP into a new STAGING folder and re-applies every forget it can find. Never writes a live store.

Credentials never enter a backup: a source under .secrets or .pki, or named .env, is refused, and inside a store
those names, key files, the staff token and symlinks are skipped.
"""
import argparse
import json
import os
import re
import shutil
import sqlite3
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))  # restore uses the memory service's Mem0 store (host venv only)
REFUSED = {".secrets", ".pki", ".env"}
SKIP_NAMES = {"staff_token"}
SKIP_SUFFIXES = (".key", ".pem", "-wal", "-shm", "-journal")  # the sidecars: VACUUM INTO already folds in committed WAL pages
SCRUB = {"console.sqlite3": ("sessions",)}  # sessions hold the csrf value in clear; a restore signs everyone out
MAGIC = b"SQLite format 3\x00"
BUSY_MS = 30000


def refuse(msg: str):
    raise SystemExit(f"refused: {msg}")


def is_sqlite(p: Path) -> bool:
    with p.open("rb") as f:
        return f.read(16) == MAGIC


def open_ro(path: Path) -> sqlite3.Connection:
    return sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=BUSY_MS / 1000)


def _vacuum(c: sqlite3.Connection, dst: Path) -> None:
    try:
        c.execute("VACUUM INTO ?", (str(dst),))
    finally:
        c.close()


BACKUP_NAME = re.compile(r"\d{8}-\d{6}")  # backup.sh's folder name; anything else beside it is not a backup


def vacuum_into(src: Path, dst: Path) -> None:
    try:
        _vacuum(open_ro(src), dst)
    except sqlite3.OperationalError:
        # a WAL store of a stopped service on a :ro mount: SQLite may refuse a read-only open when it cannot write the -shm.
        # Read a private copy of the file with its -wal and -shm instead; the source is never written. With the service
        # running the read-only open works, so this copy never races a writer.
        dst.unlink(missing_ok=True)
        with tempfile.TemporaryDirectory() as t:
            for side in ("", "-wal", "-shm"):
                if (f := src.with_name(src.name + side)).is_file():
                    shutil.copyfile(f, Path(t) / f.name)
            _vacuum(sqlite3.connect(Path(t) / src.name, timeout=BUSY_MS / 1000), dst)
    d = sqlite3.connect(dst)
    try:
        for table in SCRUB.get(src.name, ()):
            if d.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone():
                d.execute(f'DELETE FROM "{table}"')
                d.commit()
                d.execute("VACUUM")
        if d.execute("PRAGMA quick_check").fetchone()[0] != "ok":
            raise SystemExit(f"backup of {src.name} failed its integrity check")
    finally:
        d.close()


def snapshot(src: Path, out: Path) -> dict:
    src = Path(src)
    if REFUSED & set(src.resolve().parts) or REFUSED & set(src.parts):
        refuse("a source under .secrets, .pki or .env is never backed up (decision 0110)")
    out = Path(out)
    out.mkdir(mode=0o700, parents=True, exist_ok=True)
    out.chmod(0o700)
    if any(out.iterdir()):
        refuse(f"{out} is not empty")
    n = {"databases": 0, "files": 0, "skipped": 0}
    # chain.head first: a row written during the copy then leaves the log ahead of the head (accepted), never behind it
    for p in sorted(src.rglob("*"), key=lambda p: (p.parent, p.name != "chain.head", p)):
        rel = p.relative_to(src)
        if p.is_symlink() or REFUSED & set(rel.parts) or p.name in SKIP_NAMES or p.name.endswith(SKIP_SUFFIXES):
            n["skipped"] += 1
            continue
        dst = out / rel
        if p.is_dir():
            dst.mkdir(mode=0o700, exist_ok=True)
            continue
        if not p.is_file():
            n["skipped"] += 1
            continue
        dst.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        if is_sqlite(p):
            vacuum_into(p, dst)
            n["databases"] += 1
        else:
            shutil.copyfile(p, dst)
            n["files"] += 1
        dst.chmod(0o600)
    return n


# --- restore ---

def utc(ts: str) -> datetime:
    t = datetime.fromisoformat(ts.replace("Z", "+00:00"))
    if t.tzinfo is None:
        raise ValueError("no zone")
    return t.astimezone(timezone.utc)


FORGETS = {"forget_customer", "forget_call"}  # the memory service's two erasure routes (synapse/memory/app.py erase)
MEMORY_DB = "memory.db"


def read_ledger(path: Path) -> tuple[list[str], dict[str, datetime], dict[str, datetime]]:
    """Erasures from one source: the memory service's signed audit folder, its older audit.jsonl (a forget line per erasure) or a memory.db (its `erased`
    tombstone table). A line it cannot read refuses the restore: the skipped line could be the erasure that matters.
    Returns the lines, every memory erasure, and the `forget_customer` ones (the route call-state's full forget uses)."""
    lines, forgets, staff = [], {}, {}

    def add(cid, ts, into=forgets):
        t = utc(ts)
        into[str(cid)] = max(t, into.get(str(cid), t))
    if path.is_dir():   # the signed chain (memory/audit): its erasure rows, read without checking the MAC (the legacy file never had one)
        for seg in sorted(path.glob("audit-*.jsonl")):
            for i, line in enumerate(seg.read_text().splitlines(), 1):
                if not line.strip():
                    continue
                try:
                    row = json.loads(line)
                    action = row["action"].removeprefix("memory.")
                    if action in FORGETS:
                        add(row["customer"], row["ts"])
                        if action == "forget_customer":
                            add(row["customer"], row["ts"], staff)
                        lines.append(json.dumps({"ts": row["ts"], "action": action, "customer_id": row["customer"]}))   # the legacy shape: the restored ledger stays readable
                except (ValueError, KeyError, TypeError, AttributeError):
                    raise SystemExit(f"refused: {seg}:{i} is not a readable ledger line; fix or remove it, then restore again") from None
        return lines, forgets, staff
    if is_sqlite(path):
        c = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
        try:
            if c.execute("SELECT 1 FROM sqlite_master WHERE name='erased'").fetchone():
                for cid, ts in c.execute("SELECT customer_id, ts FROM erased"):
                    add(cid, ts)
        finally:
            c.close()
        return lines, forgets, staff
    for i, line in enumerate(path.read_text().splitlines(), 1):
        if not line.strip():
            continue
        try:
            row = json.loads(line)
            if row.get("action") in FORGETS:
                add(row["customer_id"], row["ts"])
                if row["action"] == "forget_customer":
                    add(row["customer_id"], row["ts"], staff)
        except (ValueError, KeyError, TypeError, AttributeError):
            raise SystemExit(f"refused: {path}:{i} is not a readable ledger line; fix or remove it, then restore again") from None
        lines.append(line)
    return lines, forgets, staff


def voice_rows(state_db: Path) -> tuple[set, set]:
    """(voice_consent rows, voice_optout rows) of one state.db, as tuples."""
    c = sqlite3.connect(state_db.resolve().as_uri() + "?mode=ro", uri=True)
    try:
        have = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        consent = set(c.execute("SELECT customer_id, call_id, granted_at FROM voice_consent")) if "voice_consent" in have else set()
        optout = set(c.execute("SELECT customer_id, status, at FROM voice_optout")) if "voice_optout" in have else set()
        return consent, optout
    finally:
        c.close()


PG_VOICE = Path("callstate-pg") / "voice.json"  # written beside the dump (callstate_pg.sh voice): the dump itself is not readable here


def pg_voice_rows(path: Path) -> tuple[set, set]:
    got = json.loads(path.read_text())
    return {tuple(r) for r in got["consent"]}, {tuple(r) for r in got["optout"]}


def backup_voice(d: Path) -> tuple[set, set]:
    """The live voice rows when the backup was taken. On a Postgres stack state.db is the stale copy, so voice.json wins."""
    return pg_voice_rows(d / PG_VOICE) if (d / PG_VOICE).is_file() else voice_rows(d / "callstate-state" / "state.db")


def literal(v) -> str:
    return "NULL" if v is None else "'" + v.replace("'", "''") + "'" if isinstance(v, str) else repr(float(v))


def reapply_voice_pg(folder: Path, staff: dict[str, datetime], newer: list[Path]) -> int:
    """The same erasures for a Postgres dump: run reapply_voice over a scratch copy of its voice rows and write what changed
    as reapply.sql, which callstate_pg.sh restore runs in the restored database. Returns the consent rows removed."""
    consent, optout = pg_voice_rows(folder / "voice.json")
    scratch = folder / "voice.scratch.db"
    c = sqlite3.connect(scratch)
    c.execute("CREATE TABLE voice_consent(customer_id TEXT, call_id TEXT, granted_at REAL)")
    c.execute("CREATE TABLE voice_optout(customer_id TEXT PRIMARY KEY, status TEXT, at REAL)")
    c.executemany("INSERT INTO voice_consent VALUES(?,?,?)", consent)
    c.executemany("INSERT INTO voice_optout VALUES(?,?,?)", optout)
    c.commit()
    c.close()
    removed = reapply_voice(scratch, staff, newer)
    left, tombs = voice_rows(scratch)
    scratch.unlink()
    sql = [f"DELETE FROM voice_consent WHERE customer_id={literal(cid)} AND call_id IS NOT DISTINCT FROM {literal(call)} "
           f"AND granted_at={literal(at)};" for cid, call, at in sorted(consent - left, key=repr)]
    sql += [f"DELETE FROM voice_optout WHERE customer_id={literal(cid)};"
            for cid in sorted({r[0] for r in optout} - {r[0] for r in tombs})]
    sql += [f"INSERT INTO voice_optout(customer_id, status, at) VALUES({', '.join(map(literal, row))}) ON CONFLICT(customer_id) "
            "DO UPDATE SET status=excluded.status, at=excluded.at;" for row in sorted(tombs - optout, key=repr)]
    sql += [f"DELETE FROM call_tries WHERE customer_id={literal(cid)} AND call_id NOT IN (SELECT id FROM calls WHERE created_at > "
            f"{literal(t.timestamp())});" for cid, t in sorted(staff.items())]
    out = folder / "reapply.sql"
    out.write_text("".join(line + "\n" for line in sql))
    out.chmod(0o600)
    return removed


def stamp_of(d: Path) -> datetime:
    return datetime.strptime(d.name, "%Y%m%d-%H%M%S").replace(tzinfo=timezone.utc)  # backup.sh names a folder by its start, UTC


def reapply_voice(st: Path, staff: dict[str, datetime], newer: list[Path]) -> int:
    """Call-state's voice rows mirror the live voice erasures only, each proved by a newer backup's state.db:
    - a voice-only erase leaves an `erased` opt-out tombstone there: consent rows up to it go, the tombstone is written;
    - call-state's full forget writes `forget_customer` to the memory ledger, then deletes the consent and opt-out rows.
      A row of that customer is removed only when the first backup taken after the forget no longer holds it. A
      memory-only forget (the call route, or the retention peer on the staff route) leaves the rows in that backup, so they stay.
    Returns the consent rows removed."""
    snaps = [(stamp_of(d), *backup_voice(d)) for d in newer]
    c = open_rw(st)
    removed = 0
    for _, _, optout in snaps:
        for cid, status, at in optout:
            if status == "erased":
                removed += c.execute("DELETE FROM voice_consent WHERE customer_id=? AND granted_at<=?", (cid, at)).rowcount
                c.execute("INSERT INTO voice_optout(customer_id, status, at) VALUES(?, 'erased', ?) ON CONFLICT(customer_id) "
                          "DO UPDATE SET status='erased', at=excluded.at WHERE excluded.at > at", (cid, at))
    for cid, t in staff.items():
        after = next(((consent, optout) for when, consent, optout in snaps if when > t), None)
        if after is None:
            continue  # no backup since the forget: nothing proves the voice step ran
        consent, optout = after
        for row in c.execute("SELECT customer_id, call_id, granted_at FROM voice_consent WHERE customer_id=?", (cid,)).fetchall():
            if row not in consent and row[2] <= t.timestamp():
                removed += c.execute("DELETE FROM voice_consent WHERE customer_id=? AND call_id IS ? AND granted_at=?", row).rowcount
        for row in c.execute("SELECT customer_id, status, at FROM voice_optout WHERE customer_id=?", (cid,)).fetchall():
            if row not in optout and row[2] <= t.timestamp():
                c.execute("DELETE FROM voice_optout WHERE customer_id=?", (cid,))
    if c.execute("SELECT 1 FROM sqlite_master WHERE name='call_tries'").fetchone():  # a backup from before the table has none
        for cid, t in staff.items():  # no proof needed: a try only feeds a guard, so erasing one more is safe
            c.execute("DELETE FROM call_tries WHERE customer_id=? AND call_id NOT IN (SELECT id FROM calls WHERE created_at > ?)",
                      (cid, t.timestamp()))
    c.execute("VACUUM")
    c.close()
    return removed


def open_rw(path: Path) -> sqlite3.Connection:
    c = sqlite3.connect(path, isolation_level=None)
    for pragma in ("secure_delete=ON", "journal_mode=MEMORY", "temp_store=MEMORY"):  # no journal or temp file holds old pages on disk
        c.execute(f"PRAGMA {pragma}")
    return c


ROWS = ("mem", "checkpoints", "episodes", "jobs")  # every memory.db table keyed by customer and time (docs/runbooks/memory.md)


def reapply_memory(mem: Path, forgets: dict[str, datetime]) -> tuple[int, int]:
    """Each erasure on a restored memory folder: the rows and facts of the customer up to the erasure time (what the customer
    said after coming back stays), the tombstone kept, then every Mem0 point no map row names deleted (the service's own
    startup reconcile), then VACUUM of all three files. Returns (rows, facts) removed."""
    c = open_rw(mem)
    c.execute("INSERT INTO mem(mem, rank) VALUES('secure-delete', 1)")  # FTS5 drops the terms from its segments too
    rows = facts = 0
    for cid, t in forgets.items():
        ts = t.isoformat(timespec="seconds")
        for table in ROWS:
            rows += c.execute(f"DELETE FROM {table} WHERE customer_id=? AND ts<=?", (cid, ts)).rowcount
        facts += c.execute("DELETE FROM fact_map WHERE customer_id=? AND ts<=?", (cid, ts)).rowcount
        c.execute("INSERT INTO erased(customer_id, ts) VALUES(?,?) ON CONFLICT(customer_id) DO UPDATE SET ts=excluded.ts "
                  "WHERE excluded.ts > ts", (cid, ts))
    left = sum(c.execute(f"SELECT count(*) FROM {table} WHERE customer_id=? AND ts<=?", (cid, t.isoformat(timespec="seconds"))).fetchone()[0]
               for cid, t in forgets.items() for table in (*ROWS, "fact_map"))
    mapped = {r[0] for r in c.execute("SELECT mem0_id FROM fact_map")}
    c.execute("VACUUM")
    c.close()
    if left:
        raise SystemExit(f"restore check failed: {left} erased memory rows remain in {mem.parent}; do not use it")
    root = mem.parent / "mem0"
    if (root / "qdrant").is_dir():
        os.environ["MEM0_DIR"] = str(root)  # read once at mem0 import: its config.json stays in the staged folder
        from synapse.memory.mem0_store import Mem0Store  # the service's own store: Qdrant's file format is not ours to edit
        s = Mem0Store(root, embedder=None)  # a delete embeds nothing
        try:
            for fid in s.ids() - mapped:
                s.delete(fid)
            s.vacuum()
            if s.ids() - mapped:
                raise SystemExit(f"restore check failed: unmapped facts remain in {root}; do not use it")
        finally:
            s.close()
    return rows, facts


def restore(backup: Path, staging: Path, ledgers: list[Path] = (), no_newer_source: bool = False) -> dict:
    backup, staging = Path(backup), Path(staging)
    if not (backup / "manifest.json").is_file():
        refuse(f"{backup} is not a finished backup (no manifest.json)")
    ledgers = [Path(f) for f in ledgers]
    for f in ledgers:
        if not (f.is_file() or f.is_dir()):
            refuse(f"--ledger {f} does not exist")
    # a newer backup counts only for what it holds: a failed run with a manifest alone proves nothing
    newer = sorted(p for p in backup.parent.iterdir() if p.is_dir() and BACKUP_NAME.fullmatch(p.name) and p.name > backup.name and (p / "manifest.json").is_file()
                   and any((p / "memory" / name).exists() for name in ("audit.jsonl", "audit", MEMORY_DB)))
    if not newer and not ledgers and not no_newer_source:
        refuse("no erasure source newer than this backup (a newer backup or --ledger with the live memory audit.jsonl). "
               "A forget made since the backup would come back; --no-newer-source accepts that")
    if staging.exists() and any(staging.iterdir()):
        refuse(f"{staging} is not empty")
    final, staging = staging, staging.with_name(staging.name + ".partial")  # renamed only once every step passed
    if staging.exists():
        refuse(f"{staging} is left from a failed restore; delete it first")
    dumped = any((backup / "callstate-pg").glob("*.dump"))
    if dumped and not (backup / PG_VOICE).is_file():
        refuse(f"{backup} has a Postgres dump but no {PG_VOICE}: later voice erasures could not be re-applied to it")
    lines, forgets, staff = [], {}, {}
    for f in [*(d / "memory" / name for d in (backup, *newer) for name in ("audit.jsonl", "audit", MEMORY_DB)), *ledgers]:
        if f.is_file() or f.is_dir():
            got, fg, sf = read_ledger(f)
            lines += got
            for into, part in ((forgets, fg), (staff, sf)):
                for cid, t in part.items():
                    into[cid] = max(t, into.get(cid, t))
    newer_state = sorted(p for p in backup.parent.iterdir() if p.is_dir() and BACKUP_NAME.fullmatch(p.name) and p.name > backup.name and (p / "manifest.json").is_file()
                         and ((p / "callstate-state" / "state.db").is_file() or (p / PG_VOICE).is_file()))

    shutil.copytree(backup, staging, dirs_exist_ok=True)
    staging.chmod(0o700)
    n = {"erasures": len(forgets), "memory_rows_removed": 0, "facts_removed": 0, "consent_rows_removed": 0}
    mem = staging / "memory" / MEMORY_DB
    if mem.is_file():
        n["memory_rows_removed"], n["facts_removed"] = reapply_memory(mem, forgets)
    st = staging / "callstate-state" / "state.db"
    if st.is_file():
        n["consent_rows_removed"] = reapply_voice(st, staff, newer_state)
    if dumped:
        n["postgres_consent_rows_removed"] = reapply_voice_pg(staging / "callstate-pg", staff, newer_state)
    if lines:  # the restored ledger is the union, so a later restore of this one re-applies the newer forgets too
        led = staging / "memory" / "audit.jsonl"
        led.parent.mkdir(mode=0o700, exist_ok=True)
        uniq = sorted(set(lines), key=lambda s: (json.loads(s).get("ts", ""), s))
        led.write_text("\n".join(uniq) + "\n")
        led.chmod(0o600)
    if final.exists():
        final.rmdir()  # empty, checked above
    staging.rename(final)
    return n


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("snapshot")
    s.add_argument("src", type=Path)
    s.add_argument("out", type=Path)
    r = sub.add_parser("restore")
    r.add_argument("backup", type=Path)
    r.add_argument("staging", type=Path)
    r.add_argument("--ledger", type=Path, action="append", default=[])
    r.add_argument("--no-newer-source", action="store_true")
    a = ap.parse_args(argv)
    got = snapshot(a.src, a.out) if a.cmd == "snapshot" else restore(a.backup, a.staging, a.ledger, a.no_newer_source)
    print(json.dumps(got, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
