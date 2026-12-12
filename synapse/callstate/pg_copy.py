"""One-shot copy of the bank's customer and caller rows from call-state's SQLite file into its new, empty Postgres database (the
cutover, lock-design B1.6). Call history (calls, events, chat, reviews, escalations) stays in the archived SQLite file.

Run it with call-state stopped: it takes call-state's singleton lock on the target and refuses while call-state holds it. The
source is opened read-only. Every row goes in one transaction, so a failure leaves the target as it was. It never deletes, and
it refuses a target that already holds bank rows. Before the commit each table's rows are read back from both sides and compared."""
import hashlib
import sqlite3
import time
from pathlib import Path

from . import hitl, pgconn
from .app import _bank_tables, _migrate_in_tx
from .demo_seed import REMOVED_DDL
from .store import Store

# the customers and what belongs to them; identity columns get their sequence moved past the copied ids
TABLES = ("customers", "cards", "accounts", "transactions", "disputes", "card_orders", "customer_refs", "voice_consent", "voice_optout",
          "removed_customers")
IDENTITY = {"disputes": "dispute_id", "card_orders": "order_id"}


class CopyRefused(ValueError):
    pass


def _rows(conn, table: str, cols: list[str]) -> list[tuple]:
    """Sorted here, not by the engine: SQLite and Postgres order text and NULL differently. A NUL becomes U+FFFD, as Postgres stores it."""
    out = [tuple(v.replace("\x00", "\ufffd") if isinstance(v, str) else v for v in r)
           for r in conn.execute(f"SELECT {', '.join(cols)} FROM {table}").fetchall()]
    return sorted(out, key=repr)


def digest(rows: list[tuple]) -> str:
    return hashlib.sha256(repr(rows).encode()).hexdigest()


def copy_bank(sqlite_path: str) -> dict[str, dict]:
    """Copy TABLES into the Postgres database the CALLSTATE_PG_* keys name. Returns {table: {rows, sha256}}; CopyRefused before
    any write when the source is missing, a source column has no place in the target, or the target already holds bank rows."""
    if not Path(sqlite_path).is_file():
        raise CopyRefused("no SQLite file at that path")
    src = sqlite3.connect(f"file:{sqlite_path}?mode=ro", uri=True)
    store = Store("unused", backend="postgres")  # SecondProcess while call-state runs on the target
    try:
        db = store.conn
        with store.migrating(), store.tx():  # the bank schema as call-state builds it, without its seed rows
            hitl.init(db)
            _bank_tables(db)
            _migrate_in_tx(db, None, time.time())
            db.execute(REMOVED_DDL)
        have = pgconn.tables(src)
        plan = {}
        for t in TABLES:
            if t not in have:
                continue
            cols, target = pgconn.columns(src, t), set(pgconn.columns(db, t))
            if lost := [c for c in cols if c not in target]:
                raise CopyRefused(f"{t}: the target has no column for {', '.join(lost)}")
            if db.execute(f"SELECT 1 FROM {t} LIMIT 1").fetchone():
                raise CopyRefused(f"{t}: the target already holds rows; the copy goes into a new database only")
            plan[t] = (cols, _rows(src, t, cols))
        with store.tx():
            for t, (cols, rows) in plan.items():
                if rows:
                    db.executemany(f"INSERT INTO {t}({', '.join(cols)}) VALUES({','.join('?' * len(cols))})", rows)
                if (col := IDENTITY.get(t)) and rows:
                    db.execute(f"SELECT setval(pg_get_serial_sequence('{t}', '{col}'), (SELECT MAX({col}) FROM {t}))")
            report = {}
            for t, (cols, rows) in plan.items():  # before the COMMIT: a mismatch rolls every row back
                back = _rows(db, t, cols)
                if back != rows:
                    raise CopyRefused(f"{t}: the rows read back differ from the source ({len(back)} against {len(rows)})")
                report[t] = {"rows": len(rows), "sha256": digest(rows)}
        return report
    finally:
        store.close()
        src.close()


def main(argv: list[str]) -> int:
    import argparse
    import json
    import sys
    ap = argparse.ArgumentParser(prog="python -m synapse.callstate copy-to-postgres",
                                 description="copy the customers and callers of an archived SQLite state file into call-state's new Postgres")
    ap.add_argument("--from", dest="src", required=True, help="the archived SQLite state file (opened read-only)")
    a = ap.parse_args(argv)
    try:
        report = copy_bank(a.src)
    except (CopyRefused, pgconn.SecondProcess) as e:
        print(f"refused: {e}", file=sys.stderr)
        return 1
    print(json.dumps(report, indent=1, sort_keys=True))
    return 0
