"""Seeds three fake bank customers a person can call as. Credentials go only to the callers section of the seed file.

A reseed (existing rows replaced) does not touch the memory service: it still holds the old callers' call summaries.
Clear them in the memory container before the next demo call (see RESEED_NOTE).

Runbook: the seedfile holds plaintext credentials, so write it to /tmp inside the container (--out /tmp/seed.env), never
under /data (the persistent volume). Command: `python -m synapse.callstate seed-callers --out /tmp/seed.env [--reset]` with
SYNAPSE_DEMO_SEED=1 and DOB_PEPPER_FILE set. How it is run on the shared machine (no `podman exec` here) is the owner's and
coordinator's choice of delivery method.

A seed without a DOB pepper leaves the C200x DOB NULL for good: call-state's _migrate does not fill it.
Only `--reset` with DOB_PEPPER_FILE set fixes it. C2002's stored hash is a decoy (DECOY_DOB), so the DOB in the seed file is refused.
"""
import datetime
import os
import secrets
import sqlite3
import sys
from pathlib import Path

from synapse import seedfile
from synapse.providers.secrets import SecretFileError, read_secret_file

from .app import DEMO_CONTACTS, _dob_hash, _scrypt

IDS = ("C2001", "C2002", "C2003")
_REFUSE_FLAG = "demo seed refused: set SYNAPSE_DEMO_SEED=1"
_REFUSE_TLS = "demo seed refused: the product posture (SYNAPSE_REQUIRE_TLS=1) never holds demo callers"
RESEED_NOTE = ("demo callers reseeded: the memory service still holds their old call summaries; clear them "
               "(DELETE FROM mem WHERE customer_id IN the three ids, memory container) before the next demo call")
DECOY_DOB = "1949-12-31"  # outside the random range (1950..2000), so it never equals a file DOB
_NO_TABLES = "bank tables are missing: start call-state first so it creates them, then run the seed again"


def store_dob(db: sqlite3.Connection, customer_id: str, dob: str, pepper: str | None = None) -> bool:
    """Hashes the DOB with a fresh salt into the customer's row, in the caller's transaction. False when there is no pepper."""
    if not pepper:
        return False
    salt = secrets.token_bytes(16)
    db.execute("UPDATE customers SET dob_salt=?, dob_hash=? WHERE id=?", (salt, _dob_hash(dob, salt, pepper), customer_id))
    return True


def _pepper(env) -> str | None:
    """The DOB pepper the way call-state reads it (file only, at least 32 characters); None when no file is configured."""
    path = env.get("DOB_PEPPER_FILE")
    if not path:
        return None
    try:
        pepper = read_secret_file(path, entry="DOB_PEPPER_FILE").reveal()
    except SecretFileError as e:
        raise ValueError(f"DOB_PEPPER_FILE is unusable: {e.why}") from None  # the reason, never the content
    if len(pepper) < 32:
        raise ValueError("DOB_PEPPER_FILE must hold at least 32 characters")
    return pepper


def _random_dob() -> str:
    start = datetime.date(1950, 1, 1).toordinal()
    return datetime.date.fromordinal(start + secrets.randbelow(datetime.date(2000, 12, 31).toordinal() - start + 1)).isoformat()


def _plan() -> list[tuple[str, str, str, list[tuple[str, str]]]]:
    """(customer id, label, dob, [(card id, kind)]) with fake labels only."""
    return [
        ("C2001", "Ana Demo", _random_dob(), [("CARD-2001-A", "debit")]),
        ("C2002", "Bo Demo (DOB check fails)", _random_dob(), [("CARD-2002-A", "debit")]),
        ("C2003", "Cy Demo", _random_dob(), [("CARD-2003-A", "debit"), ("CARD-2003-B", "credit")]),
    ]


def _has_section(out_path: str) -> bool:
    p = Path(out_path)
    return p.exists() and "callers" in seedfile.read_section_names(p)


def seed_demo(db_path: str, out_path: str, *, reset: bool = False, env=os.environ, write_section=None) -> bool:
    """True when existing C2001..C2003 rows were replaced (a reseed)."""
    if env.get("SYNAPSE_DEMO_SEED") != "1":
        raise ValueError(_REFUSE_FLAG)
    if env.get("SYNAPSE_REQUIRE_TLS", "") not in ("", "0"):  # same allowlist as console/seed.py: any other value, even "true", is a TLS posture
        raise ValueError(_REFUSE_TLS)
    write_section = write_section or seedfile.write_section  # tests inject a recorder
    pepper = _pepper(env)
    db = sqlite3.connect(db_path, timeout=10, isolation_level=None)
    try:
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if not {"customers", "cards"} <= tables:
            raise ValueError(_NO_TABLES)
        db.execute("BEGIN IMMEDIATE")
        try:
            marks = ",".join("?" * len(IDS))
            have = db.execute(f"SELECT COUNT(*) FROM customers WHERE id IN ({marks})", IDS).fetchone()[0]
            if have == len(IDS) and not reset and _has_section(out_path):
                db.execute("ROLLBACK")
                return False
            entries, used = [], set()
            db.execute(f"DELETE FROM cards WHERE customer_id IN ({marks})", IDS)
            db.execute(f"DELETE FROM customers WHERE id IN ({marks})", IDS)
            for t in ("voice_consent", "dob_failure_log", "otp", "voice_optout", "card_orders", "call_tries"):  # stale state must not attach to the re-seeded person; only C2001..C2003
                if t in tables:
                    db.execute(f"DELETE FROM {t} WHERE customer_id IN ({marks})", IDS)
            for cid, label, dob, cards in _plan():
                pin, salt = f"{secrets.randbelow(10000):04d}", secrets.token_bytes(16)
                db.execute("INSERT INTO customers(id,salt,pin_hash,failures,contact) VALUES(?,?,?,0,?)", (cid, salt, _scrypt(pin, salt), DEMO_CONTACTS[cid]))
                entries += [("customer-id", label, cid), ("pin", label, pin)]
                for card_id, kind in cards:
                    while (last4 := f"{secrets.randbelow(10000):04d}") in used:
                        pass
                    used.add(last4)
                    db.execute("INSERT INTO cards VALUES(?,?,?,?,?)", (card_id, cid, last4, kind, "active"))
                    entries.append(("card-last4", label, last4))
                stored = store_dob(db, cid, DECOY_DOB if cid == "C2002" else dob, pepper)
                entries.append(("dob", label, dob if stored or cid != "C2002" else "no DOB pepper"))
            write_section(Path(out_path), "callers", entries)  # SeedFileError propagates (path-free text); the DB commits only after the file is written
            db.execute("COMMIT")
        except BaseException:
            if db.in_transaction:
                db.execute("ROLLBACK")
            raise
    finally:
        db.close()
    return have > 0


def main(argv: list[str]) -> int:
    import argparse
    ap = argparse.ArgumentParser(prog="python -m synapse.callstate seed-callers")
    ap.add_argument("--out", required=True)
    ap.add_argument("--db", default=os.environ.get("STATE_DB", "results/state.db"))
    ap.add_argument("--reset", action="store_true")
    a = ap.parse_args(argv)
    try:
        reseeded = seed_demo(a.db, a.out, reset=a.reset)
    except ValueError as e:
        print(e, file=sys.stderr)
        return 1
    if reseeded:
        print(RESEED_NOTE, file=sys.stderr)
    print("demo callers seeded")
    return 0
