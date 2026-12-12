"""Removes one throwaway demo customer that add-customer made, for the operator's CLI only (no HTTP route reaches this).

Takes: memory (through the memory service's own erase), the voiceprint, every call of that customer with its rows, every row
keyed to the customer id, the bank row and cards, and the seed-file credentials. The ref is tombstoned. Keeps: the audit logs and
chains (they name the ref only) and traces. The removal is itself written to its own chain, <AUDIT_DIR>/demo-admin: call-state
holds the writer lock on its own directory.
"""
import os
import sqlite3
import sys
import time
from pathlib import Path

from synapse import seedfile
from synapse.audit.chain import Chain
from synapse.audit.keys import KeyRing
from synapse.audit.row import AuditEvent, SubjectRef
from synapse.sqlsafe import ident, marks

from . import customer_refs as refs
from . import graphexec, pgconn
from .app import http_memory_delete
from .demo_seed import _REFUSE_FLAG, _REFUSE_TLS, IDS, REMOVED_DDL, _old_entries
from .otp_sender import DEMO_CONTACTS
from .voiceprints import VoicePrints

class RemovedUnaudited(RuntimeError):
    """The bank change committed but the chain took no outcome row: the caller must keep the removal (seed file included)."""


PROTECTED = frozenset(IDS) | frozenset(DEMO_CONTACTS)  # the demo plan: refused even if a row were marked
SERVICE = "demo-admin"
EXIT_UNAUDITED = 3  # scripts/demo_customer.sh keeps the new seed file on 0 and on this
_KEEP = {"customer_refs"}  # tombstoned, not deleted: audit rows keep pointing at an erased ref


def _check(db: sqlite3.Connection, cid: str) -> None:
    if cid in PROTECTED:
        raise ValueError("refused: that customer belongs to the demo plan")
    columns = set(pgconn.columns(db, "customers"))
    row = db.execute("SELECT added_demo FROM customers WHERE id=?", (cid,)).fetchone() if "added_demo" in columns else None
    if not row or row[0] != 1:
        raise ValueError("refused: that customer was not made by add-customer")
    if db.execute("SELECT 1 FROM calls WHERE customer_id=? AND state!='ended'", (cid,)).fetchone():
        raise ValueError("refused: that customer has a live call; end it first")


def _delete_rows(db: sqlite3.Connection, cid: str) -> None:
    """By column, not a table list: a new table keyed by customer_id or call_id is covered without a change here."""
    call_ids = [r[0] for r in db.execute("SELECT id FROM calls WHERE customer_id=?", (cid,))]
    tables = pgconn.tables(db)
    for table in tables - _KEEP:
        columns = set(pgconn.columns(db, table))
        if "customer_id" in columns:
            db.execute(f"DELETE FROM {ident(table, tables)} WHERE customer_id=?", (cid,))
        # by call only where the row names nobody: a call may have typed another customer's id, and that row is their lockout's
        if call_ids and "call_id" in columns:
            unowned = " AND customer_id IS NULL" if "customer_id" in columns else ""
            db.execute(f"DELETE FROM {ident(table, tables)} WHERE call_id IN ({marks(len(call_ids))})" + unowned, call_ids)
    for call_id in call_ids:  # the graph engine's checkpoints key by thread_id, which no column scan above sees
        graphexec.delete_threads(db, call_id)
    db.execute("DELETE FROM customers WHERE id=?", (cid,))


def remove_customer(db_path: str, out_path: str, cid: str, *, chain: Chain, memory_delete, voiceprints=None,
                    env=os.environ) -> None:
    """Refuses (ValueError) before any change. Order: memory, voiceprint, then the bank in one transaction; every step is
    idempotent, so a run that failed part way is simply run again. RemovedUnaudited: removed, but the outcome row is missing."""
    if env.get("SYNAPSE_DEMO_SEED") != "1":
        raise ValueError(_REFUSE_FLAG)
    if env.get("SYNAPSE_REQUIRE_TLS", "") not in ("", "0"):
        raise ValueError(_REFUSE_TLS)
    db = pgconn.tool_conn(db_path)  # backend and server from the process environment, like call-state
    try:
        _check(db, cid)
        ref = refs.ref_of(db, cid)

        def record(kind: str, decision: str) -> None:
            chain.write(AuditEvent(kind=kind, action="demo.remove_customer", decision=decision, rule_id="P-SYS",
                                   reason="ok" if decision != "error" else "", subject=SubjectRef(identity=SERVICE), customer=ref))

        try:
            chain.open()
            record("attempt", "allow")
        except Exception as e:
            raise ValueError(f"refused: the audit chain cannot be written ({type(e).__name__}); nothing was changed") from None
        step = "memory"
        try:
            memory_delete(cid)
            step = "voiceprint"
            if voiceprints is not None:
                voiceprints.delete(cid)
            step = "bank"
            db.execute("BEGIN IMMEDIATE")
            _check(db, cid)  # again, under the write lock: a call may have started meanwhile
            _delete_rows(db, cid)
            refs.erase(db, cid, remint=False)
            db.execute(REMOVED_DDL)
            db.execute("INSERT INTO removed_customers VALUES(?,?) ON CONFLICT DO NOTHING", (cid, time.time()))
            old = _old_entries(out_path)
            names = {e[1] for e in old if len(e) > 2 and e[0] == "customer-id" and e[2] == cid}
            seedfile.write_section(Path(out_path), "callers", [e for e in old if len(e) < 2 or e[1] not in names])
            db.execute("COMMIT")
        except Exception as e:
            if db.in_transaction:
                db.execute("ROLLBACK")
            lost = ""
            try:
                record("outcome", "error")
            except Exception as audit_error:  # never in place of the step that failed
                lost = f"; the audit outcome row is missing too ({type(audit_error).__name__})"
            raise ValueError(f"removal failed at the {step} step ({type(e).__name__}); run it again{lost}") from None
        try:
            record("outcome", "ok")
        except Exception as e:
            raise RemovedUnaudited(f"customer removed, but the audit outcome row is missing ({type(e).__name__}): the chain "
                                   "holds the attempt only. Do not run it again; record this by hand") from None
    finally:
        db.close()


def main(argv: list[str]) -> int:
    import argparse
    ap = argparse.ArgumentParser(prog="python -m synapse.callstate remove-customer")
    ap.add_argument("--id", required=True)
    ap.add_argument("--out", required=True, help="the seed file whose callers section drops this customer")
    ap.add_argument("--db", default=os.environ.get("STATE_DB", "results/state.db"))
    a = ap.parse_args(argv)
    chain = None
    try:
        audit_dir, key_dir = os.environ.get("AUDIT_DIR"), os.environ.get("AUDIT_KEY_DIR")
        if not (audit_dir and key_dir):
            raise ValueError("refused: AUDIT_DIR and AUDIT_KEY_DIR must name the audit chain and its key; nothing was changed")
        chain = Chain(SERVICE, Path(audit_dir) / SERVICE, KeyRing(Path(key_dir)))
        seed, prints = os.environ.get("VOICEPRINT_SEED"), None
        if seed and Path(seed).exists():  # no store: nobody is enrolled
            prints = VoicePrints.load(Path(seed), os.environ.get("VOICEPRINT_KEY_FILE"))
        remove_customer(a.db, a.out, a.id, chain=chain, memory_delete=http_memory_delete(), voiceprints=prints)
    except RemovedUnaudited as e:
        print(e, file=sys.stderr)
        return EXIT_UNAUDITED
    except (ValueError, OSError) as e:
        print(e, file=sys.stderr)
        return 1
    finally:
        if chain is not None:
            try:
                chain.close()
            except Exception as e:  # must not turn a finished removal into a failed one
                print(f"the audit chain did not close cleanly ({type(e).__name__}): verify it", file=sys.stderr)
    print(f"customer {a.id} removed")
    return 0
