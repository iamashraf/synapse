"""The customer reference store: the one place that maps an opaque ref (cus_ + 30 random consonants) to the readable bank id.

Audit rows and the chain carry the ref. Erasing tombstones the mapping (id and name cleared), so those rows no longer lead to
a person. Refs are random, never derived from the id: an HMAC of the id could be recomputed by anyone holding the key.
Letters only: the maskers and the chain's secret scan treat digit runs and long digit-bearing tokens as secrets.
Every function runs in the caller's transaction and lock."""
import re
import secrets
import sqlite3
import time

REF = re.compile(r"cus_[a-z]{30}")
CONSONANTS = "bcdfghjklmnpqrstvwxz"  # no vowels (and no y): a random ref never spells a word; 30 of 20 letters is about 130 bits
DDL = ("CREATE TABLE IF NOT EXISTS customer_refs(ref TEXT PRIMARY KEY, customer_id TEXT, display_name TEXT, "
       "created_at REAL NOT NULL, status TEXT NOT NULL DEFAULT 'active', erased_at REAL)")
ACTIVE = "CREATE UNIQUE INDEX IF NOT EXISTS customer_refs_active ON customer_refs(customer_id) WHERE status='active'"


def create_table(db: sqlite3.Connection) -> None:
    db.execute(DDL)
    db.execute(ACTIVE)


def new_ref() -> str:
    return "cus_" + "".join(secrets.choice(CONSONANTS) for _ in range(30))


def is_ref(v) -> bool:
    return isinstance(v, str) and REF.fullmatch(v) is not None


def create(db: sqlite3.Connection, customer_id: str, display_name: str | None = None) -> str:
    """A fresh active ref for an id that has none (the unique index refuses a second active one)."""
    ref = new_ref()
    db.execute("INSERT INTO customer_refs(ref, customer_id, display_name, created_at) VALUES(?,?,?,?)",
               (ref, customer_id, display_name, time.time()))
    return ref


def ensure(db: sqlite3.Connection, names: dict[str, str] | None = None) -> None:
    """Backfill: every bank customer without an active ref gets one. Existing refs are never changed."""
    names = names or {}
    for (cid,) in db.execute("SELECT id FROM customers WHERE id NOT IN "
                             "(SELECT customer_id FROM customer_refs WHERE status='active')").fetchall():
        create(db, cid, names.get(cid))


def ref_of(db: sqlite3.Connection, customer_id) -> str | None:
    """The active ref for a bank id, the value itself when it is already a ref, else None: never the clear id."""
    if customer_id is None or is_ref(customer_id):
        return customer_id
    row = db.execute("SELECT ref FROM customer_refs WHERE customer_id=? AND status='active'", (customer_id,)).fetchone()
    return row[0] if row else None


def resolve(db: sqlite3.Connection, ref: str) -> dict | None:
    row = db.execute("SELECT ref, customer_id, display_name, status FROM customer_refs WHERE ref=?", (ref,)).fetchone()
    return dict(zip(("ref", "customer_id", "display_name", "status"), row)) if row else None


def erase(db: sqlite3.Connection, customer_id: str, remint: bool = True) -> None:
    """Tombstone the active mapping (id and name cleared). With `remint` the surviving bank row gets a new, unlinked ref."""
    db.execute("UPDATE customer_refs SET customer_id=NULL, display_name=NULL, status='erased', erased_at=? "
               "WHERE customer_id=? AND status='active'", (time.time(), customer_id))
    if remint and db.execute("SELECT 1 FROM customers WHERE id=?", (customer_id,)).fetchone():
        create(db, customer_id)
