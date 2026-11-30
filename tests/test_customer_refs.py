"""The customer reference store: opaque refs, one place for the readable identity, erase by tombstoning the mapping."""
import re
import sqlite3

from synapse.callstate import customer_refs as refs


def db():
    c = sqlite3.connect(":memory:", isolation_level=None)
    c.execute("CREATE TABLE customers(id TEXT PRIMARY KEY)")
    c.executemany("INSERT INTO customers VALUES(?)", [("C1001",), ("C1002",)])
    refs.create_table(c)
    return c


def test_ref_shape_is_letters_only_and_random():
    a, b = refs.new_ref(), refs.new_ref()
    assert re.fullmatch(r"cus_[bcdfghjklmnpqrstvwxz]{30}", a) and a != b
    assert refs.is_ref(a) and not refs.is_ref("C1001") and not refs.is_ref(None)


def test_ensure_backfills_each_customer_once_with_names():
    c = db()
    refs.ensure(c, {"C1001": "Marta"})
    r1 = refs.ref_of(c, "C1001")
    refs.ensure(c, {"C1001": "Other"})  # idempotent: the ref is stable
    assert refs.ref_of(c, "C1001") == r1 and refs.is_ref(refs.ref_of(c, "C1002"))
    assert refs.resolve(c, r1) == {"ref": r1, "customer_id": "C1001", "display_name": "Marta", "status": "active"}


def test_ref_of_never_returns_the_clear_id():
    c = db()
    assert refs.ref_of(c, "C9999") is None and refs.ref_of(c, None) is None
    r = refs.create(c, "C1001", "Marta")
    assert refs.ref_of(c, r) == r  # already a ref: passes through


def test_erase_tombstones_the_mapping_and_mints_a_fresh_ref():
    c = db()
    refs.ensure(c)
    old = refs.ref_of(c, "C1001")
    refs.erase(c, "C1001")
    assert refs.resolve(c, old) == {"ref": old, "customer_id": None, "display_name": None, "status": "erased"}
    new = refs.ref_of(c, "C1001")
    assert refs.is_ref(new) and new != old
    assert refs.resolve(c, "cus_" + "a" * 30) is None
