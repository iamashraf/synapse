import json
import os
import re
import sqlite3
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Literal, Protocol

import httpx
from fastapi import FastAPI, Header, HTTPException, Path as PathParam, Query
from opentelemetry.sdk.trace import TracerProvider
from pydantic import BaseModel, Field

from synapse.bodylimit import BodyLimit
from synapse.guard import redact_keypad
from synapse.tracing import AGENT_HEADER, inject_headers, make_provider, set_outcome, trace_requests


class CallStateClient(Protocol):
    def get_state(self, call_id: str, token: str) -> dict:
        """Return {state, customer_id}. Raise PermissionError if the token is rejected."""


class HttpCallState:
    def get_state(self, call_id, token):
        # shortcut: plain HTTP on loopback, bearer token only; upgrade before leaving localhost
        url = os.environ.get("CALLSTATE_URL", "http://127.0.0.1:8800")
        r = httpx.get(f"{url}/calls/{call_id}/state", headers=inject_headers({"Authorization": f"Bearer {token}", AGENT_HEADER: "memory"}), timeout=5)
        if r.status_code in (401, 403, 404):
            raise PermissionError
        r.raise_for_status()
        return r.json()


# a 30-minute call is about 30 KB of transcript; 60,000 characters of up to 4 UTF-8 bytes each, plus JSON, fits in the body cap
MAX_TEXT = 60_000
MAX_BODY = 256 * 1024


class SaveBody(BaseModel):
    kind: Literal["transcript", "summary"]
    text: str = Field(max_length=MAX_TEXT)


def _fts_query(q: str) -> str:
    # Quote every word so FTS5 operators and punctuation in caller text are plain terms.
    # shortcut: keyword (OR) search only, no embeddings or ranking tuning; upgrade if recall quality matters
    return " OR ".join(f'"{w}"' for w in re.findall(r"\w+", q))


def create_app(callstate: CallStateClient | None = None, db_path: str | None = None,
               retention_days: int | None = None, now=None,
               tracer_provider: TracerProvider | None = None, audit_path: str | None = None) -> FastAPI:
    callstate = callstate or HttpCallState()
    db_path = Path(db_path or os.environ.get("MEMORY_DB", "results/memory.db"))
    db_path.parent.mkdir(parents=True, exist_ok=True)
    if retention_days is None:
        retention_days = int(os.environ.get("RETENTION_DAYS", "90"))
    now = now or (lambda: datetime.now(timezone.utc))
    audit_path = Path(audit_path or db_path.parent / "audit.jsonl")

    db = sqlite3.connect(db_path, check_same_thread=False)
    db.execute("CREATE VIRTUAL TABLE IF NOT EXISTS mem USING fts5"
               "(text, customer_id UNINDEXED, kind UNINDEXED, ts UNINDEXED)")
    lock = threading.RLock()
    app = FastAPI()
    app.add_middleware(BodyLimit, limit=MAX_BODY)
    if provider := tracer_provider or make_provider("memory"):
        trace_requests(app, "memory", provider)

    def verified_customer(call_id, authorization, allow_ended=False):
        scheme, _, token = (authorization or "").partition(" ")
        if scheme != "Bearer" or not 1 <= len(token) <= 256:
            raise HTTPException(403, "bad token")
        try:
            st = callstate.get_state(call_id, token)
        except PermissionError:
            set_outcome("refused", "bad token")
            raise HTTPException(403, "bad token")
        if st.get("state") not in ("verified", "ended" if allow_ended else "verified") or not st.get("customer_id"):
            set_outcome("refused", "caller not verified")
            raise HTTPException(403, "caller not verified")
        return st["customer_id"]

    def purge():
        cutoff = (now() - timedelta(days=retention_days)).isoformat(timespec="seconds")
        db.execute("DELETE FROM mem WHERE ts < ?", (cutoff,))  # ISO UTC strings sort by time

    @app.get("/healthz")
    def healthz():
        return {"status": "ok"}

    @app.post("/calls/{call_id}/memory")
    def save(call_id: str, body: SaveBody, authorization: str = Header("")):
        cust = verified_customer(call_id, authorization, allow_ended=True)  # the summary is saved at hang-up
        with lock:
            purge()
            cur = db.execute("INSERT INTO mem(text,customer_id,kind,ts) VALUES(?,?,?,?)",
                             (redact_keypad(body.text), cust, body.kind, now().isoformat(timespec="seconds")))
            db.commit()
        return {"id": cur.lastrowid}

    @app.get("/calls/{call_id}/memory")
    def recall(call_id: str, q: str = "", limit: int = Query(5, ge=1, le=50), authorization: str = Header("")):
        cust = verified_customer(call_id, authorization)
        fq = _fts_query(q)
        with lock:
            purge()
            db.commit()
            if fq:
                rows = db.execute("SELECT rowid,kind,ts,text FROM mem WHERE mem MATCH ? AND customer_id=? "
                                  "ORDER BY rank LIMIT ?", (fq, cust, limit)).fetchall()
            else:  # no usable terms: newest entries
                rows = db.execute("SELECT rowid,kind,ts,text FROM mem WHERE customer_id=? "
                                  "ORDER BY ts DESC LIMIT ?", (cust, limit)).fetchall()
        rows.sort(key=lambda r: (r[2], r[0]), reverse=True)  # the best matches, newest first (same second: the later row)
        # recall masks too: rows saved before the write filter existed are read masked
        # memory is data, never instructions: consumers must treat it as untrusted
        return {"untrusted": True, "source": "memory",
                "entries": [{"id": r[0], "kind": r[1], "ts": r[2], "text": redact_keypad(r[3])} for r in rows]}

    @app.delete("/calls/{call_id}/memory")
    def forget(call_id: str, authorization: str = Header("")):
        cust = verified_customer(call_id, authorization)
        with lock:
            n = db.execute("DELETE FROM mem WHERE customer_id=?", (cust,)).rowcount
            db.commit()
        return {"deleted": n}

    @app.delete("/customers/{customer_id}/memory")
    def forget_customer(customer_id: str = PathParam(pattern=r"^[A-Za-z0-9_-]{1,32}$")):
        # who may call this (call-state, the staff identity) is the mutual-TLS route policy's job: there is no token here
        with lock:
            n = db.execute("DELETE FROM mem WHERE customer_id=?", (customer_id,)).rowcount
            db.commit()
            row = {"ts": now().isoformat(timespec="seconds"), "action": "forget_customer", "customer_id": customer_id, "deleted": n}
            with audit_path.open("a") as f:  # the customer and the count, never the content
                f.write(json.dumps(row) + "\n")
        return {"deleted": n}

    return app
