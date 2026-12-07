"""B1.6: the one-shot copy of customers and callers from an archived SQLite state file into call-state's new Postgres.

Runs only with STORE_BACKENDS=postgres (tests/conftest.py): the source is built on SQLite in the same test."""
import os
import sqlite3
import subprocess
import sys

import pytest

from synapse.callstate import demo_seed, pg_copy, store
from synapse.callstate.app import create_app

ENV = {"SYNAPSE_DEMO_SEED": "1"}


@pytest.fixture(autouse=True)
def postgres_only():
    if os.environ.get("STORE_BACKEND") != "postgres":
        pytest.skip("the copy targets Postgres: run with STORE_BACKENDS=postgres")


class Disp:
    def dispatch(self, agent_name, room, metadata):
        pass

    def delete_room(self, room):
        pass


@pytest.fixture
def source(tmp_path, monkeypatch):
    """A SQLite state file as the live demo has it: seed customers, demo callers, added customers, and bank changes."""
    src, out = str(tmp_path / "state.db"), str(tmp_path / "seed")
    monkeypatch.setenv("STORE_BACKEND", "sqlite")
    app = create_app(dispatcher=Disp(), audit_path=str(tmp_path / "a.jsonl"), state_db=src, watch=False)
    demo_seed.seed_demo(src, out, env=ENV, write_section=lambda *a: None)
    added = [demo_seed.add_customer(src, out, name, env=ENV, write_section=lambda *a: None) for name in ("Ida Demo", "Jo Demo", "Kai Demo")]
    app.state.store.close()
    with sqlite3.connect(src) as c:
        c.execute("UPDATE cards SET status='frozen' WHERE card_id='CARD-1001-A'")
        c.execute("INSERT INTO card_orders(card_id, customer_id) VALUES('CARD-1001-A','C1001')")
        c.execute("INSERT INTO disputes(txn_id, customer_id, reason) VALUES('TXN-1001','C1001','not me')")
        c.execute("INSERT INTO voice_consent(customer_id, call_id, granted_at) VALUES('C2001','seed',1.5)")
        c.execute("INSERT INTO voice_optout(customer_id, status, at) VALUES('C2003','declined',2.5)")
        c.execute("INSERT INTO calls(id, state) VALUES('old-call','ended')")  # history: stays in the archive
    monkeypatch.setenv("STORE_BACKEND", "postgres")
    return src, added


def counts(conn, tables):
    return {t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in tables}


def test_copy_moves_every_customer_row_once_and_call_state_then_starts_on_it(source, tmp_path):
    src, added = source
    report = pg_copy.copy_bank(src)
    with sqlite3.connect(src) as s:
        want = counts(s, report)
    assert {t: r["rows"] for t, r in report.items()} == want and want["customers"] == 2 + 3 + 3  # seed, demo callers, added
    app = create_app(dispatcher=Disp(), audit_path=str(tmp_path / "b.jsonl"), watch=False)  # call-state on the copy: no reseed
    db = app.state.store.conn
    assert counts(db, report) == want
    ids = {r[0] for r in db.execute("SELECT id FROM customers").fetchall()}
    assert {"C1001", "C1002", "C2001", "C2002", "C2003", *added} <= ids
    with sqlite3.connect(src) as s:
        archived = s.execute("SELECT salt, pin_hash FROM customers WHERE id='C1001'").fetchone()
    assert db.execute("SELECT salt, pin_hash FROM customers WHERE id='C1001'").fetchone() == archived  # not a fresh seed
    assert db.execute("SELECT status FROM cards WHERE card_id='CARD-1001-A'").fetchone() == ("frozen",)
    assert db.execute("SELECT COUNT(*) FROM calls").fetchone() == (0,)  # call history stays in the archive
    with app.state.lock, app.state.store.tx():  # the identity moved past the copied ids
        assert db.execute("INSERT INTO disputes(txn_id, customer_id, reason) VALUES('TXN-1002','C1001','x') RETURNING dispute_id").fetchone() == (2,)


def test_a_second_copy_is_refused_and_changes_nothing(source):
    src, _ = source
    first = pg_copy.copy_bank(src)
    with pytest.raises(pg_copy.CopyRefused, match="already holds rows"):
        pg_copy.copy_bank(src)
    s = store.Store("unused")
    try:
        assert counts(s.conn, first) == {t: r["rows"] for t, r in first.items()}
    finally:
        s.close()


def test_the_copy_is_refused_while_call_state_runs(source, tmp_path):
    src, _ = source
    app = create_app(dispatcher=Disp(), audit_path=str(tmp_path / "b.jsonl"), watch=False)
    r = subprocess.run([sys.executable, "-m", "synapse.callstate", "copy-to-postgres", "--from", src], env=os.environ.copy(),
                       capture_output=True, text=True, timeout=60)
    assert r.returncode == 1 and "refused" in r.stderr and "K_SINGLETON" in r.stderr
    assert app.state.store.ready()


def test_a_read_back_mismatch_rolls_the_copy_back_so_a_rerun_can_go_in(source, monkeypatch):
    src, _ = source
    real = pg_copy._rows

    def rows(conn, table, cols):  # the target reads back one row fewer (a NULL sorted the other way, say)
        got = real(conn, table, cols)
        return got[:-1] if table == "customers" and not isinstance(conn, sqlite3.Connection) else got
    monkeypatch.setattr(pg_copy, "_rows", rows)
    with pytest.raises(pg_copy.CopyRefused, match="customers: the rows read back differ"):
        pg_copy.copy_bank(src)
    monkeypatch.setattr(pg_copy, "_rows", real)
    assert pg_copy.copy_bank(src)["customers"]["rows"] == 8
