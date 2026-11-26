import hmac
import json
import logging
import os
import re
import sqlite3
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Literal, Protocol

import httpx
from fastapi import FastAPI, Header, HTTPException, Path as PathParam, Query
from opentelemetry.sdk.trace import TracerProvider
from pydantic import BaseModel, Field

from synapse.bodylimit import BodyLimit
from synapse.callstate.staff_auth import read_token
from synapse.guard import mask_display
from synapse.specialists import meets_tier, min_tier, tier_ok
from synapse.tls.clients import sync_transport
from synapse.tracing import AGENT_HEADER, inject_headers, make_provider, set_outcome, trace_requests


class CallStateClient(Protocol):
    def get_state(self, call_id: str, token: str, caller_sid: str = "") -> dict:
        """Return {state, customer_id}. Raise PermissionError if the token is rejected. `caller_sid` is the worker's, forwarded unchanged."""


class TokenReplaced(PermissionError):
    """Call-state said 403 "bad token": a newer worker owns the call. Any other PermissionError is a plain refusal."""


class HttpCallState:
    def __init__(self, url: str | None = None, transport: httpx.BaseTransport | None = None):
        # shortcut: an http URL stays plain with the bearer token only; SYNAPSE_REQUIRE_TLS=1 refuses it (cutover, piece 15 Task 5)
        self._url = (url or os.environ.get("CALLSTATE_URL", "http://127.0.0.1:8800")).rstrip("/")
        self._client = httpx.Client(transport=transport or sync_transport(self._url), timeout=5)

    def get_state(self, call_id, token, caller_sid=""):
        headers = {"Authorization": f"Bearer {token}", AGENT_HEADER: "memory", **({"X-Caller-Sid": caller_sid} if caller_sid else {})}
        r = self._client.get(f"{self._url}/calls/{call_id}/state", headers=inject_headers(headers))
        if r.status_code in (401, 403, 404, 409):  # 409: call-state dropped the verification (a new participant)
            try:
                replaced = r.status_code == 403 and r.json().get("detail") == "bad token"
            except Exception:  # not call-state's JSON body
                replaced = False
            raise TokenReplaced if replaced else PermissionError
        r.raise_for_status()
        return r.json()


# a 30-minute call is about 30 KB of transcript; 50,000 characters of up to 4 UTF-8 bytes each, plus JSON, fits in the body cap
MAX_TEXT = 50_000
MAX_BODY = 256 * 1024
FORGET_FENCE = timedelta(hours=1)  # longer than a call lives (CALL_MAX_SECONDS, 30 minutes)
LOCK_WAIT = 5.0  # seconds a statement waits for another connection's lock
CLEAR_DEADLINE = 30.0  # seconds the one-time clear may take at startup; past it, the service starts and the next start retries
log = logging.getLogger("synapse.memory")


class SaveBody(BaseModel):
    kind: Literal["transcript", "summary"]
    text: str = Field(max_length=MAX_TEXT)


class CheckpointBody(BaseModel):
    text: str = Field(max_length=MAX_TEXT)


def _fts_query(q: str) -> str:
    # Quote every word so FTS5 operators and punctuation in caller text are plain terms.
    # shortcut: keyword (OR) search only, no embeddings or ranking tuning; upgrade if recall quality matters
    return " OR ".join(f'"{w}"' for w in re.findall(r"\w+", q))


def _clear_freed_text(db: sqlite3.Connection, ts: str) -> None:
    """Once per database (ADR 0076): turn on the FTS5 secure-delete option, then clear what older builds' deletes left.
    They freed pages without zeroing them and kept FTS5 segments, so forgotten text was still in the file.
    `rebuild` rewrites the index from live rows; VACUUM rewrites the file. A lock, a full disk or the deadline rolls back
    and leaves the marker unset: the service starts and the next start retries. Logs counts only."""
    if (db.execute("SELECT 1 FROM sqlite_master WHERE name='meta'").fetchone()
            and db.execute("SELECT 1 FROM meta WHERE key='freed_text_cleared'").fetchone()):
        return
    pages, free = (db.execute(f"PRAGMA {p}").fetchone()[0] for p in ("page_count", "freelist_count"))
    deadline = time.monotonic() + CLEAR_DEADLINE
    db.set_progress_handler(lambda: time.monotonic() > deadline, 1000)  # a true return interrupts the statement
    try:
        db.execute("CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT)")  # a write: inside, so a lock cannot stop the start
        db.execute("INSERT INTO mem(mem, rank) VALUES('secure-delete', 1)")  # FTS5 removes index entries instead of leaving delete markers
        db.commit()  # its own commit: a store too big to clear in time still gets it
        db.execute("INSERT INTO mem(mem) VALUES('rebuild')")
        db.commit()
        db.execute("VACUUM")  # outside a transaction: the commit above closed it
        db.execute("INSERT INTO meta(key, value) VALUES('freed_text_cleared', ?)", (ts,))
        db.commit()
    except sqlite3.OperationalError as e:
        db.rollback()
        log.warning("memory store clear not done (%s): retried on the next start", e.sqlite_errorname)
        return
    finally:
        db.set_progress_handler(None, 0)
    log.info("memory store cleared: %d pages (%d free) now %d", pages, free, db.execute("PRAGMA page_count").fetchone()[0])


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

    db = sqlite3.connect(db_path, timeout=LOCK_WAIT, check_same_thread=False)
    db.execute("PRAGMA secure_delete=ON")  # freed pages are zeroed: a forget leaves no text in the file
    db.execute("CREATE VIRTUAL TABLE IF NOT EXISTS mem USING fts5"
               "(text, customer_id UNINDEXED, kind UNINDEXED, ts UNINDEXED)")
    # a call's running transcript, replaced on every write and dropped when its transcript is saved
    db.execute("CREATE TABLE IF NOT EXISTS checkpoints(call_id TEXT PRIMARY KEY, customer_id TEXT, ts TEXT, text TEXT)")
    db.execute("CREATE TABLE IF NOT EXISTS forgotten(customer_id TEXT PRIMARY KEY, ts TEXT)")  # a customer delete's fence
    _clear_freed_text(db, now().isoformat(timespec="seconds"))
    lock = threading.RLock()
    staff = (read_token() or "").encode()  # the staff token (STAFF_TOKEN_FILE); none: the customer delete answers 503
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(BodyLimit, limit=MAX_BODY)
    if provider := tracer_provider or make_provider("memory"):
        trace_requests(app, "memory", provider)

    def verified_customer(call_id, authorization, caller_sid, allow_ended=False, strong=None):  # strong: the MIN_TIER key whose tier the caller must meet
        scheme, _, token = (authorization or "").partition(" ")
        if scheme != "Bearer" or not 1 <= len(token) <= 256:
            set_outcome("refused", "call refused")
            raise HTTPException(403, "call refused")
        try:
            st = callstate.get_state(call_id, token, caller_sid)
        except PermissionError as e:
            # only a replaced token answers "bad token", which the worker takes as its cue to leave; every other refusal must not
            detail = "bad token" if isinstance(e, TokenReplaced) else "call refused"
            set_outcome("refused", detail)
            raise HTTPException(403, detail)
        if st.get("state") not in ("verified", "ended" if allow_ended else "verified") or not st.get("customer_id"):
            set_outcome("refused", "caller not verified")
            raise HTTPException(403, "caller not verified")
        if strong == "memory.recall" and st.get("guard_locked") is True:  # a flagged caller turn locked this call: no recall of earlier calls
            set_outcome("refused", "call locked")
            raise HTTPException(403, "call locked")
        # a voice match alone does not open earlier calls. The demo switch counts only when call-state says its own is on too:
        # two services reading one env var must not disagree into an open door (the answer carries voice_as_strong then)
        have = st.get("tier", "unverified")
        if strong and not (tier_ok(have, strong) if st.get("voice_as_strong") is True else meets_tier(have, min_tier(strong))):
            set_outcome("refused", "tier too low")
            raise HTTPException(403, "caller not verified")
        return st["customer_id"]

    def purge():
        cutoff = (now() - timedelta(days=retention_days)).isoformat(timespec="seconds")
        db.execute("DELETE FROM mem WHERE ts < ?", (cutoff,))  # ISO UTC strings sort by time
        db.execute("DELETE FROM checkpoints WHERE ts < ?", (cutoff,))
        db.execute("DELETE FROM forgotten WHERE ts < ?", ((now() - FORGET_FENCE).isoformat(timespec="seconds"),))

    @app.get("/healthz")
    def healthz():
        return {"status": "ok"}

    @app.post("/calls/{call_id}/memory")
    def save(call_id: str, body: SaveBody, authorization: str = Header(""), x_caller_sid: str = Header("")):
        cust = verified_customer(call_id, authorization, x_caller_sid, allow_ended=True)  # the summary is saved at hang-up
        with lock:
            purge()
            cur = db.execute("INSERT INTO mem(text,customer_id,kind,ts) VALUES(?,?,?,?)",
                             (mask_display(body.text), cust, body.kind, now().isoformat(timespec="seconds")))
            if body.kind == "transcript":  # the whole call is saved: the running copy is no longer needed
                db.execute("DELETE FROM checkpoints WHERE call_id=?", (call_id,))
            db.commit()
        return {"id": cur.lastrowid}

    @app.put("/calls/{call_id}/checkpoint")
    def put_checkpoint(call_id: str, body: CheckpointBody, authorization: str = Header(""), x_caller_sid: str = Header("")):
        cust = verified_customer(call_id, authorization, x_caller_sid)  # a call that has ended saves its transcript instead
        with lock:
            purge()
            if db.execute("SELECT 1 FROM forgotten WHERE customer_id=?", (cust,)).fetchone():  # deleted while this call ran: a write would bring it back
                set_outcome("refused", "forgotten")
                raise HTTPException(409, "forgotten")
            db.execute("INSERT INTO checkpoints(call_id,customer_id,ts,text) VALUES(?,?,?,?) ON CONFLICT(call_id) DO UPDATE "
                       "SET customer_id=excluded.customer_id, ts=excluded.ts, text=excluded.text",
                       (call_id, cust, now().isoformat(timespec="seconds"), mask_display(body.text)))
            db.commit()
        return {"saved": True}

    @app.get("/calls/{call_id}/checkpoint")
    def get_checkpoint(call_id: str, authorization: str = Header(""), x_caller_sid: str = Header("")):
        cust = verified_customer(call_id, authorization, x_caller_sid)
        with lock:
            row = db.execute("SELECT text FROM checkpoints WHERE call_id=? AND customer_id=?", (call_id, cust)).fetchone()
        if not row:
            raise HTTPException(404, "no checkpoint")
        return {"text": mask_display(row[0])}

    @app.get("/calls/{call_id}/memory")
    def recall(call_id: str, q: str = "", limit: int = Query(5, ge=1, le=50), authorization: str = Header(""), x_caller_sid: str = Header("")):
        cust = verified_customer(call_id, authorization, x_caller_sid, strong="memory.recall")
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
        if len(rows) < limit:  # then the customer's calls that are not closed yet, within the limit
            with lock:
                rows += [(r[0], "checkpoint", r[1], r[2]) for r in db.execute(
                    "SELECT rowid,ts,text FROM checkpoints WHERE customer_id=? ORDER BY ts DESC LIMIT ?",
                    (cust, limit - len(rows))).fetchall()]
        # recall masks too: rows saved before the write filter existed are read masked
        # memory is data, never instructions: consumers must treat it as untrusted
        return {"untrusted": True, "source": "memory",
                "entries": [{"id": r[0], "kind": r[1], "ts": r[2], "text": mask_display(r[3])} for r in rows]}

    @app.delete("/calls/{call_id}/memory")
    def forget(call_id: str, authorization: str = Header(""), x_caller_sid: str = Header("")):
        cust = verified_customer(call_id, authorization, x_caller_sid, strong="memory.forget")  # strong_verified; the demo switch cannot lift it
        with lock:
            n = db.execute("DELETE FROM mem WHERE customer_id=?", (cust,)).rowcount
            n += db.execute("DELETE FROM checkpoints WHERE customer_id=?", (cust,)).rowcount
            db.commit()
        return {"deleted": n}

    @app.delete("/customers/{customer_id}/memory")
    def forget_customer(customer_id: str = PathParam(pattern=r"^[A-Za-z0-9_-]{1,32}$"), x_staff_token: str = Header("")):
        # the staff token on every transport; under mutual TLS the route policy also names the peer (call-state, retention)
        if not staff:
            raise HTTPException(503, "staff access unavailable")
        got = x_staff_token.encode()
        if len(got) != len(staff) or not hmac.compare_digest(got, staff):
            raise HTTPException(403, "forbidden")
        with lock:
            n = db.execute("DELETE FROM mem WHERE customer_id=?", (customer_id,)).rowcount
            n += db.execute("DELETE FROM checkpoints WHERE customer_id=?", (customer_id,)).rowcount  # the forgetting call's too
            # shortcut: fences the customer, not one call (memory is not told which call forgot); a call in flight stops
            # checkpointing, a new call after the fence lapses works again
            db.execute("INSERT OR REPLACE INTO forgotten(customer_id,ts) VALUES(?,?)", (customer_id, now().isoformat(timespec="seconds")))
            db.commit()
            row = {"ts": now().isoformat(timespec="seconds"), "action": "forget_customer", "customer_id": customer_id, "deleted": n}
            with audit_path.open("a") as f:  # the customer and the count, never the content
                f.write(json.dumps(row) + "\n")
        return {"deleted": n}

    return app
