"""The durable store: one SQLite file holding the bank tables and the calls table.

Tokens are stored as SHA-256 hashes only. A pending freeze keeps its card but never its confirmation, so a restart asks
the caller again (fails closed). The call dict's plain tokens, handles and clock readings are not stored: handles are
rebuilt from the customer's cards, the clock restarts."""
import json
import os
import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path

from synapse.callmemory import CallMemory

CALLS = """CREATE TABLE IF NOT EXISTS calls(
    id TEXT PRIMARY KEY, room TEXT, state TEXT, customer_id TEXT, keypad_hash TEXT, worker_hash TEXT,
    record TEXT, pending TEXT, pending_handoff TEXT, dispatches INT, agent_seen INT, caller_seen INT, created_at REAL, voice_attempts INT DEFAULT 0)"""


class Store:
    def __init__(self, path: str):
        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        os.close(os.open(p, os.O_RDWR | os.O_CREAT, 0o600))  # owner only; SQLite gives its journal the same mode
        os.chmod(p, 0o600)
        self.conn = sqlite3.connect(p, isolation_level=None, check_same_thread=False)
        for pragma in ("journal_mode=DELETE", "synchronous=FULL", "busy_timeout=5000"):
            self.conn.execute(f"PRAGMA {pragma}")
        self.conn.execute(CALLS)
        have = {r[1] for r in self.conn.execute("PRAGMA table_info(calls)")}
        for col, ddl in (("client", "TEXT"), ("caller_joined", "INT DEFAULT 0"),
                         ("voice_attempts", "INT DEFAULT 0")):  # added after the first schema shipped
            if col not in have:
                self.conn.execute(f"ALTER TABLE calls ADD COLUMN {col} {ddl}")
        self._tx = threading.RLock()  # one writer; the app's own lock already serialises, this guards direct use

    @contextmanager
    def tx(self):
        """BEGIN IMMEDIATE ... COMMIT, or ROLLBACK on any exception (which then propagates)."""
        with self._tx:
            self.conn.execute("BEGIN IMMEDIATE")
            try:
                yield
            except BaseException:
                self.conn.execute("ROLLBACK")
                raise
            self.conn.execute("COMMIT")

    def save_call(self, call: dict) -> None:
        pending = call.get("pending")
        if pending:
            pending = {"card_id": pending["card_id"], "confirmed_at": None}  # ruling 2: a confirmation is not durable
        ended = call["state"] == "ended"
        self.conn.execute(
            "INSERT OR REPLACE INTO calls(id,room,state,customer_id,keypad_hash,worker_hash,record,pending,pending_handoff,"
            "dispatches,agent_seen,caller_seen,created_at,client,caller_joined,voice_attempts) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (call["id"], call["room"], call["state"], call["customer_id"], call["keypad_hash"], call["worker_hash"],
             call["record"].model_dump_json(), None if ended or not pending else json.dumps(pending),
             None if ended else call["pending_handoff"], call["dispatches"], int(call["agent_seen"]),
             int(call["caller_seen"]), call["created_at"], call.get("client"), int(call.get("caller_joined", False)),
             call.get("voice_attempts", 0)))

    def delete_call(self, call_id: str) -> None:
        self.conn.execute("DELETE FROM calls WHERE id=?", (call_id,))

    def load_calls(self) -> dict[str, dict]:
        out = {}
        for (cid, room, state, cust, kh, wh, rec, pend, ph, disp, a, c, created, client, joined, va) in self.conn.execute(
                "SELECT id,room,state,customer_id,keypad_hash,worker_hash,record,pending,pending_handoff,dispatches,"
                "agent_seen,caller_seen,created_at,client,caller_joined,voice_attempts FROM calls WHERE state != 'ended' ORDER BY created_at").fetchall():
            handles = {}
            if cust:  # same order as verify builds them
                ids = [r[0] for r in self.conn.execute("SELECT card_id FROM cards WHERE customer_id=? ORDER BY card_id", (cust,))]
                handles = {f"card-{i}": card_id for i, card_id in enumerate(ids, 1)}
            out[cid] = {"id": cid, "room": room, "state": state, "customer_id": cust, "keypad_hash": kh,
                        "worker_hash": wh, "record": CallMemory.model_validate_json(rec),
                        "pending": json.loads(pend) if pend else None, "pending_handoff": ph, "pending_at": 0.0,
                        "handles": handles, "dispatches": disp, "agent_seen": bool(a), "caller_seen": bool(c),
                        "created_at": created, "client": client or "unknown", "caller_joined": bool(joined), "voice_attempts": va or 0}
        return out
