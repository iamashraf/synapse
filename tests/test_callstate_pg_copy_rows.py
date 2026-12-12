"""pg_copy._rows: the read-back check compares the same order and the same text on both engines (no Postgres needed)."""
import sqlite3

from synapse.callstate import pg_copy


def test_rows_come_back_in_one_order_with_nul_stored_as_postgres_does():
    db = sqlite3.connect(":memory:")
    db.execute("CREATE TABLE t(a TEXT, b TEXT)")
    db.executemany("INSERT INTO t VALUES(?,?)", [(None, "x"), ("B", "y"), ("a", "n\x00ul")])
    rows = pg_copy._rows(db, "t", ["a", "b"])
    assert rows == sorted(rows, key=repr) and ("a", "n�ul") in rows and len(rows) == 3
