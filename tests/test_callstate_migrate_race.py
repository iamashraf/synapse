"""Two call-state processes starting on one bank file at once (a restart overlap): the schema upgrade and the seed run
once, never a duplicate-column or duplicate-row crash. Each thread has its own connection, as each process would."""
import sqlite3
import threading

import pytest

from synapse.callstate import app as cs
from synapse.callstate.store import Store
from synapse.demo_secrets import DEMO_DOBS
from synapse.escalation.store import EscalationStore
from synapse.sim.seed import FIXTURE

PEPPER = "p" * 32
OLD = ["CREATE TABLE customers(id TEXT PRIMARY KEY, salt BLOB, pin_hash BLOB, failures INT DEFAULT 0)",
       "CREATE TABLE cards(card_id TEXT PRIMARY KEY, customer_id TEXT, last4 TEXT, kind TEXT, status TEXT)",
       """CREATE TABLE calls(id TEXT PRIMARY KEY, room TEXT, state TEXT, customer_id TEXT, keypad_hash TEXT, worker_hash TEXT,
       record TEXT, pending TEXT, pending_handoff TEXT, dispatches INT, agent_seen INT, caller_seen INT, created_at REAL)""",
       "CREATE TABLE presence(user TEXT PRIMARY KEY, state TEXT, reason TEXT, since REAL, last_heartbeat REAL, last_idle_at REAL, "
       "skills TEXT, team TEXT, display_name TEXT, wrapup_until REAL, wrapup_extended INT)",
       "CREATE TABLE directives(call_id TEXT, seq INT, eid TEXT, key TEXT, ts REAL, PRIMARY KEY(call_id, seq))",
       "INSERT INTO customers VALUES('C1001', x'01', x'02', 2)", "INSERT INTO customers VALUES('C1002', x'03', x'04', 0)"]


def _conn(path):
    c = sqlite3.connect(path, isolation_level=None, check_same_thread=False)
    c.execute("PRAGMA busy_timeout=5000")
    return c


def _start_together(path, n=4):
    errors, gate = [], threading.Barrier(n)

    def start():  # what create_app does to the file, in its order: the calls table, the bank, the escalation tables
        c = None
        try:
            gate.wait()
            c = Store(path).conn
            cs._seed(c, FIXTURE)
            cs._migrate(c, PEPPER, 1000.0)
            EscalationStore(c)
        except Exception as e:  # noqa: BLE001 - every failure is the finding
            errors.append(repr(e))
        finally:
            if c is not None:
                c.close()
    threads = [threading.Thread(target=start) for _ in range(n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(30)
    return errors


@pytest.mark.sqlite_only("starters racing on one SQLite file; on Postgres a second starter is refused (K_SINGLETON, test_callstate_pg_locks)")
@pytest.mark.parametrize("old", [True, False], ids=["old_file", "new_file"])
def test_concurrent_starts_upgrade_and_seed_once(tmp_path, old):
    for run in range(30):
        path = str(tmp_path / f"bank{run}.db")
        if old:
            c = _conn(path)
            for stmt in OLD:
                c.execute(stmt)
            c.close()
        assert _start_together(path) == []
        c = _conn(path)
        cols = [r[1] for r in c.execute("PRAGMA table_info(customers)")]
        assert len(cols) == len(set(cols)) and "pin_failure_at" in cols
        for table, col in (("calls", "voice_attempts"), ("presence", "left_page"), ("directives", "author")):
            assert col in [r[1] for r in c.execute(f"PRAGMA table_info({table})")]
        assert c.execute("SELECT COUNT(*) FROM customers").fetchone()[0] == 2
        hashed = c.execute("SELECT id, dob_salt, dob_hash FROM customers WHERE dob_hash IS NOT NULL").fetchall()
        assert {r[0] for r in hashed} == set(DEMO_DOBS) & {"C1001", "C1002"}
        for cid, salt, h in hashed:  # the hash that is stored is the one its stored salt makes: no start overwrote half of it
            assert h == cs._dob_hash(DEMO_DOBS[cid].isoformat(), salt, PEPPER)
        c.close()


def test_a_column_another_opener_added_first_is_not_a_crash(tmp_path):
    path = str(tmp_path / "bank.db")
    c = _conn(path)
    cs._seed(c, FIXTURE)
    cs._migrate(c, PEPPER, 1000.0)

    class StaleSchema:  # reads the column list as it was before another opener added the columns
        in_transaction = property(lambda self: c.in_transaction)

        def execute(self, sql, *a):
            return iter(()) if sql.startswith("PRAGMA table_info") else c.execute(sql, *a)
    cs._migrate(StaleSchema(), PEPPER, 1000.0)

    class BrokenDisk(StaleSchema):
        def execute(self, sql, *a):
            if sql.startswith("ALTER"):
                raise sqlite3.OperationalError("disk I/O error")
            return super().execute(sql, *a)
    with pytest.raises(sqlite3.OperationalError):  # any other ALTER failure still stops the start
        cs._migrate(BrokenDisk(), PEPPER, 1000.0)


def test_the_upgrade_blanks_typed_unknown_ids_in_an_old_dob_failure_log(tmp_path):
    """Before the fix a typed id no customer has was stored as typed: the upgrade keeps the row (it still counts) but not the id."""
    path = str(tmp_path / "bank.db")
    c = _conn(path)
    cs._seed(c, FIXTURE)
    c.execute("CREATE TABLE dob_failure_log(customer_id TEXT, call_id TEXT, at REAL)")
    c.executemany("INSERT INTO dob_failure_log VALUES(?, 'call', 1.0)", [("C1001",), ("C9999",), ("hello 4111",), (None,)])
    cs._migrate(c, PEPPER, 1000.0)
    cs._migrate(c, PEPPER, 1000.0)  # idempotent
    assert sorted(c.execute("SELECT customer_id FROM dob_failure_log").fetchall(), key=str) == sorted([("C1001",), (None,), (None,), (None,)], key=str)
