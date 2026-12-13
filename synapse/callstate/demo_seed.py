"""Seeds fake bank customers a person can call as. Credentials go only to the callers section of the seed file.

A reseed (existing rows replaced) does not touch the memory service: it still holds the old callers' call summaries.
Clear them in the memory container before the next demo call (see RESEED_NOTE).

Runbook: the seedfile holds plaintext credentials, so write it to /tmp inside the container (--out /tmp/seed.env), never
under /data (the persistent volume). Command: `python -m synapse.callstate seed-callers --out /tmp/seed.env [--reset]` with
SYNAPSE_DEMO_SEED=1 and DOB_PEPPER_FILE set. `seed-bank` does the same for C1001 and C1002 (section `bank`). How it is run on the shared machine (no `podman exec` here) is the owner's and
coordinator's choice of delivery method. `--add` seeds only the ids that do not exist yet (the fresh C2004..C2006) and
deletes only orphan rows keyed to those ids; `--reset` replaces C2001..C2003 only, and `--reset --all` replaces all six.

A seed without a DOB pepper leaves the C200x DOB NULL for good: call-state's _migrate does not fill it.
Only `--reset` with DOB_PEPPER_FILE set fixes it. C2002's stored hash is a decoy (DECOY_DOB), so the DOB in the seed file is refused.
"""
import datetime
import os
import re
import secrets
import sqlite3
import sys
import time
from pathlib import Path

from synapse import seedfile
from synapse.providers.secrets import SecretFileError, read_secret_file
from synapse.sqlsafe import ident

from synapse.demo_secrets import DEMO_DOBS

from . import bankdata
from . import customer_refs as refs
from . import pgconn
from .app import DEMO_CONTACTS, CUSTOMERS, _dob_hash, _insert_seed, _scrypt, new_seed_credentials
from .store import DB_ERRORS, Store



def caller_plan(rows: list[dict]) -> list[tuple[str, str, list[tuple[str, str]], bool]]:
    """(customer id, label, [(card id, kind)], decoy) per caller of callers.json."""
    return [(r["id"], r["label"], [(c["id"], c["kind"]) for c in r["cards"]], bool(r.get("decoy"))) for r in rows]


_CALLERS = bankdata.callers()  # seed/sample-bank/callers.json
IDS = tuple(r["id"] for r in _CALLERS)
NAMES = {r["id"]: r["label"] for r in _CALLERS}  # the demo plan's labels: an added customer may not take one
BASE_IDS = tuple(r["id"] for r in _CALLERS if r.get("base"))  # what a plain seed and --reset replace; the fresh ones are added once (--add) and replaced only with --all
_REFUSE_FLAG = "demo seed refused: set SYNAPSE_DEMO_SEED=1"
_REFUSE_TLS = "demo seed refused: the product posture (SYNAPSE_REQUIRE_TLS=1) never holds demo callers"
RESEED_NOTE = ("demo callers reseeded: the memory service still holds their old call summaries; clear them "
               "(DELETE FROM mem WHERE customer_id IN the reseeded ids, memory container) before the next demo call")
DECOY_DOB = "1949-12-31"  # outside the random range (1950..2000), so it never equals a file DOB


def require_demo(env) -> None:
    """The gates every demo write shares: the flag on, and never the product TLS posture."""
    if env.get("SYNAPSE_DEMO_SEED") != "1":
        raise ValueError(_REFUSE_FLAG)
    if env.get("SYNAPSE_REQUIRE_TLS", "") not in ("", "0"):  # same allowlist as console/seed.py: any other value, even "true", is a TLS posture
        raise ValueError(_REFUSE_TLS)


_NO_TABLES = "bank tables are missing: start call-state first so it creates them, then run the seed again"


def store_dob(db: sqlite3.Connection, customer_id: str, dob: str, pepper: str | None = None) -> bool:
    """Hashes the DOB with a fresh salt into the customer's row, in the caller's transaction. False when there is no pepper."""
    if not pepper:
        return False
    salt = secrets.token_bytes(16)
    db.execute("UPDATE customers SET dob_salt=?, dob_hash=? WHERE id=?", (salt, _dob_hash(dob, salt, pepper), customer_id))
    return True


def insert_customer(db: sqlite3.Connection, cid: str, label: str, cards, contact: str | None, pepper: str | None,
                    used: set, decoy: bool = False) -> list[tuple[str, str, str]]:
    """One bank customer, its cards, its DOB hash and its opaque ref, in the caller's transaction. Returns the seed-file
    entries (the only place the PIN, card endings and DOB are written in clear). The seed and add-customer share it."""
    dob = _random_dob()
    pin, salt = f"{secrets.randbelow(10000):04d}", secrets.token_bytes(16)
    db.execute("INSERT INTO customers(id,salt,pin_hash,failures,contact) VALUES(?,?,?,0,?)", (cid, salt, _scrypt(pin, salt), contact))
    entries = [("customer-id", label, cid), ("pin", label, pin)]
    for card_id, kind in cards:
        while (last4 := f"{secrets.randbelow(10000):04d}") in used:
            pass
        used.add(last4)
        db.execute("INSERT INTO cards VALUES(?,?,?,?,?)", (card_id, cid, last4, kind, "active"))
        entries.append(("card-last4", label, last4))
    stored = store_dob(db, cid, DECOY_DOB if decoy else dob, pepper)
    entries.append(("dob", label, "no DOB pepper" if decoy and not stored else dob))
    refs.create(db, cid, label)
    return entries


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


def _has_section(out_path: str) -> bool:
    p = Path(out_path)
    return p.exists() and "callers" in seedfile.read_section_names(p)


def _old_entries(out_path: str) -> list[tuple[str, ...]]:
    p = Path(out_path)
    return seedfile.read_section(p, "callers") if p.exists() else []


def seed_demo(db_path: str, out_path: str, *, reset: bool = False, add: bool = False, all_ids: bool = False,
              env=os.environ, write_section=None, callers: list[dict] = _CALLERS) -> bool:
    """True when existing rows were replaced (a reseed). `add` seeds only the missing ids and replaces nothing."""
    require_demo(env)
    if all_ids and not reset:
        raise ValueError("--all needs --reset")  # alone it would replace C2001..C2003 whenever a fresh caller is missing
    write_section = write_section or seedfile.write_section  # tests inject a recorder
    pepper = _pepper(env)
    plan_all = caller_plan(callers)
    IDS, BASE_IDS = tuple(p[0] for p in plan_all), tuple(r["id"] for r in callers if r.get("base"))
    db = pgconn.tool_conn(db_path)  # backend and server from the process environment, like call-state
    try:
        tables = pgconn.tables(db)
        if not {"customers", "cards"} <= tables:
            raise ValueError(_NO_TABLES)
        db.execute("BEGIN IMMEDIATE")
        try:
            present = {r[0] for r in db.execute(f"SELECT id FROM customers WHERE id IN ({','.join('?' * len(IDS))})", IDS)}
            scope = tuple(i for i in IDS if i not in present) if add else IDS if all_ids else BASE_IDS
            have = len(present & set(scope))
            if not scope or (have == len(scope) and not reset and _has_section(out_path)):
                db.execute("ROLLBACK")
                return False
            marks = ",".join("?" * len(scope))
            entries, used = [], set()
            db.execute(f"DELETE FROM cards WHERE customer_id IN ({marks})", scope)  # under --add the scope has no customer row: only orphans go
            db.execute(f"DELETE FROM customers WHERE id IN ({marks})", scope)
            for t in ("voice_consent", "dob_failure_log", "otp", "voice_optout", "card_orders", "call_tries"):  # stale state must not attach to the re-seeded person; only the scope
                if t in tables:
                    db.execute(f"DELETE FROM {t} WHERE customer_id IN ({marks})", scope)
            plan = [p for p in plan_all if p[0] in scope]
            labels = {p[1] for p in plan}
            # shortcut: read then write is two lock holds; fine for a one-shot container, lock across both if two seeds can race
            kept = [e for e in _old_entries(out_path) if len(e) < 2 or e[1] not in labels]  # other callers' credentials survive
            refs.create_table(db)
            for cid in scope:  # a replaced caller is a new person: rows holding the old ref must not lead to them
                refs.erase(db, cid, remint=False)
            for cid, label, cards, decoy in plan:
                entries += insert_customer(db, cid, label, cards, DEMO_CONTACTS[cid], pepper, used, decoy=decoy)
            write_section(Path(out_path), "callers", kept + entries)  # SeedFileError propagates (path-free text); the DB commits only after the file is written
            db.execute("COMMIT")
        except BaseException:
            if db.in_transaction:
                db.execute("ROLLBACK")
            raise
    finally:
        db.close()
    return have > 0


def seed_bank(db_path: str, out_path: str, *, rows: list[dict] = CUSTOMERS, env=os.environ, write_section=None) -> bool:
    """Inserts the sample customers that are missing, with random PINs and card endings, and writes them to the seed file's `bank`
    section. True when anything was inserted; all present means unchanged, and the file is not touched. The date of birth takes the
    path _migrate uses, so no restart is needed."""
    require_demo(env)
    write_section = write_section or seedfile.write_section
    pepper = _pepper(env)
    db = pgconn.tool_conn(db_path)
    try:
        if not {"customers", "cards"} <= pgconn.tables(db):
            raise ValueError(_NO_TABLES)
        db.execute("BEGIN IMMEDIATE")
        try:
            have = {r[0] for r in db.execute("SELECT id FROM customers")}
            new = [r for r in rows if r["id"] not in have]
            if not new:
                db.execute("ROLLBACK")
                return False
            ids = {r["id"] for r in new}
            kept = [e for e in (seedfile.read_section(Path(out_path), "bank") if Path(out_path).exists() else []) if len(e) < 2 or e[1] not in ids]
            refs.create_table(db)
            for cid in ids:  # an orphan mapping of a deleted row must not attach to the new person
                refs.erase(db, cid, remint=False)
            creds = new_seed_credentials(new)
            _insert_seed(db, creds, new)
            entries = []
            for r in new:
                cid = r["id"]
                db.execute("UPDATE customers SET contact=? WHERE id=?", (DEMO_CONTACTS.get(cid), cid))
                if cid in DEMO_DOBS:
                    store_dob(db, cid, DEMO_DOBS[cid].isoformat(), pepper)
                entries += [("customer-id", cid, cid), ("pin", cid, creds.pins[cid])]
                entries += [(f"{c['kind']}-last4", cid, creds.last4[c["id"]]) for c in r["cards"]]
            write_section(Path(out_path), "bank", kept + entries)  # the DB commits only after the file is written
            db.execute("COMMIT")
        except BaseException:
            if db.in_transaction:
                db.execute("ROLLBACK")
            raise
    finally:
        db.close()
    return True


NAME = re.compile(r"[A-Z][A-Za-z .'-]{1,39}")  # a display name, letters only: the seed file keys entries by it
ADD_FIRST = 3001  # added customers take C3001..C3999; the demo plan owns C1xxx and C2xxx
# ids remove-customer took: never given out again (memory keeps an erasure tombstone per id, for good)
REMOVED_DDL = "CREATE TABLE IF NOT EXISTS removed_customers(id TEXT PRIMARY KEY, at REAL)"


def added_contact(cid: str) -> str:
    """A made-up number the demo sender accepts (otp_sender.ADDED_CONTACT). Not unique past 700 ids: a code is keyed by its call."""
    return f"+44 7700 900{300 + (int(cid[1:]) - ADD_FIRST) % 700}"


def add_customer(db_path: str, out_path: str, name: str, *, env=os.environ, write_section=None) -> str:
    """An admin adds one bank customer: the next free C3xxx id, a random PIN, one debit card, a made-up contact, its ref, and the
    mark remove-customer needs. Same gates and the same insert as the demo seed; the credentials go to the seed file's callers
    section only. Returns the new id."""
    require_demo(env)
    if not NAME.fullmatch(name or ""):
        raise ValueError("the name must start with a capital and hold 2 to 40 letters, spaces, dots, apostrophes or dashes")
    old = _old_entries(out_path)
    if name in {e[1] for e in old if len(e) > 1} or name in NAMES.values():
        raise ValueError("a caller with that name already exists in the seed file")
    write_section = write_section or seedfile.write_section
    pepper = _pepper(env)
    db = pgconn.tool_conn(db_path)  # backend and server from the process environment, like call-state
    try:
        if not {"customers", "cards"} <= pgconn.tables(db):
            raise ValueError(_NO_TABLES)
        db.execute("BEGIN IMMEDIATE")
        try:
            db.execute(REMOVED_DDL)
            taken = {r[0] for r in db.execute("SELECT id FROM customers WHERE id LIKE 'C3%' UNION SELECT id FROM removed_customers")}
            cid = next((f"C{n}" for n in range(ADD_FIRST, 4000) if f"C{n}" not in taken), None)
            if cid is None:
                raise ValueError("no free customer id is left in C3001..C3999")
            refs.create_table(db)
            refs.erase(db, cid, remint=False)  # an orphan mapping of a deleted row must not attach to the new person
            entries = insert_customer(db, cid, name, [(f"CARD-{cid[1:]}-A", "debit")], added_contact(cid), pepper, set())
            db.execute("UPDATE customers SET added_demo=1 WHERE id=?", (cid,))
            write_section(Path(out_path), "callers", old + entries)  # the DB commits only after the file is written
            db.execute("COMMIT")
        except BaseException:
            if db.in_transaction:
                db.execute("ROLLBACK")
            raise
    finally:
        db.close()
    return cid


def grant_seed_consent(db_path: str, prints, ids=BASE_IDS) -> int:
    """The reseed's consent grant: call-state grants voice consent (call id "seed") to the enrolled demo callers only at its start,
    and a reseed clears it. One write transaction through the tools' connection; the template reads run before it, outside the
    write lock. Returns how many rows it added."""
    enrolled = [i for i in ids if prints.has(i)]
    db = pgconn.tool_conn(db_path)
    try:
        db.execute("BEGIN IMMEDIATE")
        try:
            n = 0
            for cid in enrolled:
                if not db.execute("SELECT 1 FROM voice_consent WHERE customer_id=?", (cid,)).fetchone():
                    db.execute("INSERT INTO voice_consent(customer_id, call_id, granted_at) VALUES (?,?,?)", (cid, "seed", time.time()))
                    n += 1
            db.execute("COMMIT")
        except BaseException:
            if db.in_transaction:
                db.execute("ROLLBACK")
            raise
    finally:
        db.close()
    return n


def consent_main(argv: list[str]) -> int:
    import argparse

    from .voiceprints import VoicePrints
    ap = argparse.ArgumentParser(prog="python -m synapse.callstate grant-consent")
    ap.add_argument("--store", required=True, help="the sealed voiceprint store")
    ap.add_argument("--key", required=True, help="its key file")
    ap.add_argument("--db", default=os.environ.get("STATE_DB", "results/state.db"))
    a = ap.parse_args(argv)
    try:
        n = grant_seed_consent(a.db, VoicePrints.load(Path(a.store), a.key))
    except DB_ERRORS as e:
        print(f"the state database refused the write ({type(e).__name__}); nothing was changed, run it again", file=sys.stderr)
        return 1
    print("consent rows granted", n)
    return 0


def demo_counts(db_path: str) -> dict:
    """The reseed's verify step: counts only."""
    q = ",".join("?" * len(IDS))
    db = pgconn.tool_conn(db_path)
    try:
        return {"cards": [tuple(r) for r in db.execute(f"SELECT customer_id,status,count(*) FROM cards WHERE customer_id IN ({q}) "
                                                      "GROUP BY 1,2 ORDER BY 1,2", IDS).fetchall()],
                "card_orders": [tuple(r) for r in db.execute(f"SELECT customer_id,count(*) FROM card_orders WHERE customer_id IN ({q}) "
                                                             "GROUP BY 1 ORDER BY 1", IDS).fetchall()]}
    finally:
        db.close()


def wipe_store(db_path: str, *, env=os.environ) -> int:
    """The demo wipe on Postgres: every table of call-state's database goes in one write transaction, and its next start builds
    them again. Opening the Store takes the singleton, so it refuses while call-state runs. Returns how many tables went."""
    require_demo(env)
    store = Store(db_path)
    try:
        cascade = " CASCADE" if store.backend == "postgres" else ""
        with store.tx():
            names = pgconn.tables(store.conn)
            drop = sorted(t for t in names if not t.startswith("sqlite_"))
            for t in drop:
                store.conn.execute(f"DROP TABLE IF EXISTS {ident(t, names)}{cascade}")
        return len(drop)
    finally:
        store.close()


def wipe_main(argv: list[str]) -> int:
    import argparse
    ap = argparse.ArgumentParser(prog="python -m synapse.callstate wipe-store")
    ap.add_argument("--db", default=os.environ.get("STATE_DB", "results/state.db"))
    a = ap.parse_args(argv)
    try:
        n = wipe_store(a.db)
    except (ValueError, pgconn.SecondProcess) as e:
        print(f"{e}; nothing was changed", file=sys.stderr)
        return 1
    except DB_ERRORS as e:
        print(f"the state database refused the write ({type(e).__name__}); nothing was changed, run it again", file=sys.stderr)
        return 1
    print("tables dropped", n)
    return 0


def counts_main(argv: list[str]) -> int:
    import argparse
    ap = argparse.ArgumentParser(prog="python -m synapse.callstate demo-counts")
    ap.add_argument("--db", default=os.environ.get("STATE_DB", "results/state.db"))
    for name, rows in demo_counts(ap.parse_args(argv).db).items():
        print(name, rows)
    return 0


def bank_count_main(argv: list[str]) -> int:
    """Prints the number of customers: what GET /staff/bank/counts answers, for the seed's plan (no staff identity needed)."""
    import argparse
    ap = argparse.ArgumentParser(prog="python -m synapse.callstate bank-count")
    ap.add_argument("--db", default=os.environ.get("STATE_DB", "results/state.db"))
    db = pgconn.tool_conn(ap.parse_args(argv).db)
    try:
        print(db.execute("SELECT COUNT(*) FROM customers").fetchone()[0])
    finally:
        db.close()
    return 0


def add_main(argv: list[str]) -> int:
    import argparse
    ap = argparse.ArgumentParser(prog="python -m synapse.callstate add-customer")
    ap.add_argument("--name", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--db", default=os.environ.get("STATE_DB", "results/state.db"))
    a = ap.parse_args(argv)
    try:
        cid = add_customer(a.db, a.out, a.name)
    except ValueError as e:
        print(e, file=sys.stderr)
        return 1
    except DB_ERRORS as e:  # call-state held the write lock past lock_timeout, or the database is down: nothing was written
        print(f"the state database refused the write ({type(e).__name__}); nothing was changed, run it again", file=sys.stderr)
        return 1
    print(f"customer {cid} added; credentials are in the seed file")
    return 0


def bank_main(argv: list[str]) -> int:
    import argparse
    ap = argparse.ArgumentParser(prog="python -m synapse.callstate seed-bank")
    ap.add_argument("--out", required=True)
    ap.add_argument("--db", default=os.environ.get("STATE_DB", "results/state.db"))
    ap.add_argument("--data", default=str(bankdata.DATA_DIR / "customers.json"))
    a = ap.parse_args(argv)
    try:
        added = seed_bank(a.db, a.out, rows=bankdata.customers(a.data))
    except (ValueError, OSError, KeyError, seedfile.SeedFileError) as e:  # a bad data file names itself; a SeedFileError is path-free text
        print(e, file=sys.stderr)
        return 1
    except DB_ERRORS as e:
        print(f"the state database refused the write ({type(e).__name__}); nothing was changed, run it again", file=sys.stderr)
        return 1
    print("bank seeded" if added else "bank unchanged")
    return 0


def main(argv: list[str]) -> int:
    import argparse
    ap = argparse.ArgumentParser(prog="python -m synapse.callstate seed-callers")
    ap.add_argument("--out", required=True)
    ap.add_argument("--db", default=os.environ.get("STATE_DB", "results/state.db"))
    ap.add_argument("--data", default=str(bankdata.DATA_DIR / "callers.json"))
    ap.add_argument("--reset", action="store_true", help="replace C2001..C2003 (with --all: every demo caller)")
    ap.add_argument("--all", action="store_true", help="with --reset: replace every demo caller, the fresh C2004..C2006 too")
    ap.add_argument("--add", action="store_true", help="seed only the demo callers that do not exist yet; replaces nothing")
    a = ap.parse_args(argv)
    if a.add and (a.reset or a.all):
        ap.error("--add cannot be combined with --reset or --all")
    if a.all and not a.reset:
        ap.error("--all needs --reset")
    try:
        reseeded = seed_demo(a.db, a.out, reset=a.reset, add=a.add, all_ids=a.all, callers=bankdata.callers(a.data))
    except ValueError as e:
        print(e, file=sys.stderr)
        return 1
    except DB_ERRORS as e:  # call-state held the write lock past lock_timeout, or the database is down: nothing was written
        print(f"the state database refused the write ({type(e).__name__}); nothing was changed, run it again", file=sys.stderr)
        return 1
    if reseeded:
        print(RESEED_NOTE, file=sys.stderr)
    print("demo callers seeded")
    return 0
