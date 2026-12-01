"""Scratch data for the operator demos PL07 and PL08. Run: .venv/bin/python e2e/demo/pl_scratch.py audit|stores DIR
Writes only under DIR (made fresh by the spec), never into a running service's data. Made-up values only.
  audit DIR   DIR/log and DIR/keys: a signed audit chain of 8 made-up rows (the same writer the services use)
  stores DIR  DIR/state.db and DIR/memory.db: two stores that hold a short PIN in clear (what remask_stored.py repairs)"""
import json
import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from synapse.audit.chain import Chain
from synapse.audit.keys import KeyRing, keygen
from synapse.audit.row import AuditEvent, SubjectRef
from synapse.callstate.store import CALLS, EVENTS


def audit(d: Path) -> None:
    keys = d / "keys"
    keygen(keys)
    chain = Chain("callstate", d / "log", KeyRing(keys))
    subject = SubjectRef(identity="browser", listener="public", audience="caller")
    for i in range(8):
        chain.write(AuditEvent(kind=("decision", "attempt", "outcome")[i % 3], action="call.verify", decision="deny", rule_id="P2",
                               reason="account locked", subject=subject, call_id=f"{i:032x}", customer="C9876", suppressed=i))
    chain.close()


def stores(d: Path) -> None:
    clear, cid = "my pin is 482", "a" * 32  # a short PIN the older masker let through
    state = sqlite3.connect(d / "state.db")
    state.execute(CALLS)
    state.execute(EVENTS)
    tr = json.dumps([{"seq": 1, "at": "t", "who": "caller", "text": clear}, {"seq": 2, "at": "t", "who": "agent", "text": "thanks"}])
    state.execute("INSERT INTO calls(id, room, state, transcript, record, worker_hash, keypad_hash) VALUES(?,?,?,?,?,?,?)", (cid, "room", "ended", tr, "{}", "wh", "kh"))
    state.execute("INSERT INTO call_events(call_id, at, kind, data) VALUES(?,?,?,?)", (cid, "t", "call.transcript", json.dumps({"who": "caller", "text": clear})))
    state.commit()
    state.close()
    mem = sqlite3.connect(d / "memory.db")
    mem.execute("CREATE VIRTUAL TABLE mem USING fts5(text, customer_id UNINDEXED, kind UNINDEXED, ts UNINDEXED)")
    mem.execute("INSERT INTO mem(text, customer_id, kind, ts) VALUES(?,?,?,?)", (clear, "c1", "summary", "2026-01-01T00:00:00"))
    mem.execute("CREATE TABLE checkpoints(call_id TEXT PRIMARY KEY, customer_id TEXT, ts TEXT, text TEXT)")
    mem.execute("INSERT INTO checkpoints VALUES(?,?,?,?)", (cid, "c1", "2026-01-01T00:00:00", clear))
    mem.commit()
    mem.close()


if __name__ == "__main__":
    what, dest = sys.argv[1], Path(sys.argv[2])
    dest.mkdir(parents=True, exist_ok=True)
    {"audit": audit, "stores": stores}[what](dest)
