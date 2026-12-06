import hashlib
import hmac
import json
import logging
import os
import re
import sqlite3
import threading
import time
import unicodedata
import uuid
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Literal, Protocol

import anyio.to_thread
import httpx
from fastapi import FastAPI, Header, HTTPException, Path as PathParam, Query
from opentelemetry.sdk.trace import TracerProvider
from pydantic import BaseModel, ConfigDict, Field

from synapse.bodylimit import BodyLimit
from synapse.callstate.staff_auth import read_token
from synapse.guard import mask_display, screen
from synapse.providers.secrets import SecretFileError, secret_from_env
from synapse.specialists import TIERS, meets_tier, min_tier, tier_ok
from synapse.tls.clients import sync_transport
from synapse.tracing import AGENT_HEADER, inject_headers, make_provider, set_outcome, trace_requests


class CallStateClient(Protocol):
    def get_state(self, call_id: str, token: str, caller_sid: str = "") -> dict:
        """Return {state, customer_id}. Raise PermissionError if the token is rejected. `caller_sid` is the worker's, forwarded unchanged."""


class TokenReplaced(PermissionError):
    """Call-state said 403 "bad token": a newer worker owns the call. Any other PermissionError is a plain refusal."""


class HttpCallState:
    def __init__(self, url: str | None = None, transport: httpx.BaseTransport | None = None):
        # shortcut: an http URL stays plain with the bearer token only; SYNAPSE_REQUIRE_TLS=1 refuses it (the TLS cutover)
        self._url = (url or os.environ.get("CALLSTATE_URL", "http://127.0.0.1:8800")).rstrip("/")
        self._client = httpx.Client(transport=transport or sync_transport(self._url), timeout=5)

    def get_state(self, call_id, token, caller_sid=""):
        headers = {"Authorization": f"Bearer {token}", AGENT_HEADER: "memory", **({"X-Caller-Sid": caller_sid} if caller_sid else {})}
        r = self._client.get(f"{self._url}/calls/{call_id}/state", headers=inject_headers(headers))
        if r.status_code in (401, 403, 404, 409):  # 409: call-state dropped the verification (a new participant)
            try:
                replaced = r.status_code == 403 and r.json().get("detail") == "bad token"
            except (ValueError, AttributeError):  # not call-state's JSON body (not JSON, not an object)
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

# episodic and semantic memory
FACT_MAX, FACTS_PER_CUSTOMER, RECALL_FACTS, RECALL_EPISODES, RECALL_ITEMS, RECALL_ITEM_MAX = 200, 50, 10, 5, 12, 300
FACT_TTL = timedelta(days=90)  # from the fact's last write: an update resets it
MAX_TRIES = 3
LEASE = timedelta(minutes=10)  # longer than one extraction (two model tries); a dead worker's job is claimed again after it
# cosine scores of bge-small-en-v1.5, set by tests/test_memory_calibration.py (40 labelled pairs, 5 queries)
NEAR_DUP = 0.95  # passage against passage: an add this close to a fact the call may change becomes an update of it
RECALL_MIN = 0.30  # query against passage: a floor under every measured fact score, so ranking, not the floor, picks the 10
Q_MAX = 200
TIER_RANK = "CASE tier " + " ".join(f"WHEN '{t}' THEN {i}" for i, t in enumerate(TIERS)) + " ELSE -1 END"  # TIERS: fixed names


# episodic: one code-written row per call. Semantic: the facts live in Mem0; fact_map is ours (owner, tier, dedup key,
# retention clock, erasure list) and holds no fact text. erased is the tombstone: never purged, never expired.
# The first start after the upgrade needs the write lock once to create them.
MEMORY_TABLES = (
    "CREATE TABLE IF NOT EXISTS episodes(call_id TEXT PRIMARY KEY, customer_id TEXT, ts TEXT, tier TEXT,"
    " intent TEXT, done TEXT, pending TEXT, outcome TEXT, summary TEXT DEFAULT '')",
    "CREATE TABLE IF NOT EXISTS fact_map(mem0_id TEXT PRIMARY KEY, customer_id TEXT NOT NULL, call_id TEXT, tier TEXT,"
    " text_hash TEXT NOT NULL, ts TEXT, expires_at TEXT, UNIQUE(customer_id, text_hash))",
    "CREATE TABLE IF NOT EXISTS jobs(call_id TEXT PRIMARY KEY, customer_id TEXT, tier TEXT, ts TEXT,"
    " mem_rowid INTEGER, lease TEXT, lease_until TEXT, tries INTEGER DEFAULT 0)",
    "CREATE TABLE IF NOT EXISTS erased(customer_id TEXT PRIMARY KEY, ts TEXT)",
)


class SaveBody(BaseModel):
    kind: Literal["transcript", "summary"]
    text: str = Field(max_length=MAX_TEXT)


class CheckpointBody(BaseModel):
    text: str = Field(max_length=MAX_TEXT)


class FactOp(BaseModel):  # the extractor's answer: model output, so closed keys and bounded values
    model_config = ConfigDict(extra="forbid")
    op: Literal["add", "update", "delete"]
    id: str = Field("", max_length=64)
    text: str = Field("", max_length=1000)


class ResultBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    lease: str = Field(max_length=64)
    ops: list[FactOp] = Field(max_length=20)


def _outcome(ep: dict) -> str:  # code-derived from the record, never model text
    if ep.get("ended_reason") in ("expired", "caller_left"):  # call-state's store.END_REASONS: the call was cut off, not finished
        return "dropped"
    return "open" if ep.get("pending") else "resolved" if ep.get("done") else "no action"


JOB_TOKEN_MIN = 32  # as the staff token (synapse/callstate/staff_auth.py)


def read_job_token() -> str | None:
    """MEMORY_JOB_TOKEN_FILE through the secrets reader. Unset, unusable, or shorter than JOB_TOKEN_MIN: None, so
    the job routes answer 503 and the extractor stays off; calls are unaffected. Logs the variable and why, never a value."""
    try:
        token = secret_from_env("MEMORY_JOB_TOKEN", required=False)
    except SecretFileError as e:
        log.warning("memory job token unusable: %s", e.why)
        return None
    value = token.reveal() if token else ""
    return value if len(value) >= JOB_TOKEN_MIN else None


def text_hash(text: str) -> str:
    """The exact-duplicate key: NFKC, lower case, punctuation stripped, spaces collapsed."""
    t = "".join(c for c in unicodedata.normalize("NFKC", text).lower() if not unicodedata.category(c).startswith("P"))
    return hashlib.sha256(" ".join(t.split()).encode()).hexdigest()


class _LazyBge:
    """bge-small from the read-only model mount, loaded on the first fact: a memory service with no facts pays nothing."""

    def __init__(self):
        self._e = None

    def embed(self, texts, *, query=False):
        if self._e is None:
            from synapse.knowledge.embed import BgeEmbedder, model_dir
            self._e = BgeEmbedder(Path(os.environ.get("MEMORY_MODEL_DIR") or model_dir()))
        return self._e.embed(texts, query=query)


def _fts_query(q: str) -> str:
    # Quote every word so FTS5 operators and punctuation in caller text are plain terms.
    # shortcut: keyword (OR) search only, no embeddings or ranking tuning; upgrade if recall quality matters
    return " OR ".join(f'"{w}"' for w in re.findall(r"\w+", q))


def _clear_freed_text(db: sqlite3.Connection, ts: str) -> None:
    """Once per database: turn on the FTS5 secure-delete option, then clear what older builds' deletes left.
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
               tracer_provider: TracerProvider | None = None, audit_path: str | None = None,
               embedder=None, job_token: str | None = None) -> FastAPI:
    callstate = callstate or HttpCallState()
    db_path = Path(db_path or os.environ.get("MEMORY_DB", "results/memory.db"))
    db_path.parent.mkdir(parents=True, exist_ok=True)
    if retention_days is None:
        retention_days = int(os.environ.get("RETENTION_DAYS", "90"))
    now = now or (lambda: datetime.now(timezone.utc))
    audit_path = Path(audit_path or db_path.parent / "audit.jsonl")
    mem0_root = db_path.parent / "mem0"  # Mem0's history.db and Qdrant's folder; MEM0_DIR (compose) is the same folder

    db = sqlite3.connect(db_path, timeout=LOCK_WAIT, check_same_thread=False)
    db.execute("PRAGMA secure_delete=ON")  # freed pages are zeroed: a forget leaves no text in the file
    db.execute("CREATE VIRTUAL TABLE IF NOT EXISTS mem USING fts5"
               "(text, customer_id UNINDEXED, kind UNINDEXED, ts UNINDEXED)")
    # a call's running transcript, replaced on every write and dropped when its transcript is saved
    db.execute("CREATE TABLE IF NOT EXISTS checkpoints(call_id TEXT PRIMARY KEY, customer_id TEXT, ts TEXT, text TEXT)")
    db.execute("CREATE TABLE IF NOT EXISTS forgotten(customer_id TEXT PRIMARY KEY, ts TEXT)")  # a customer delete's fence
    for ddl in MEMORY_TABLES:
        db.execute(ddl)
    db.commit()
    _clear_freed_text(db, now().isoformat(timespec="seconds"))
    lock = threading.RLock()
    health_limiter = anyio.CapacityLimiter(1)
    staff = (read_token() or "").encode()  # the staff token (STAFF_TOKEN_FILE); none: the customer delete answers 503
    if job_token is None:
        job_token = read_job_token()
    jobs_key = (job_token or "").encode()  # the extraction worker's bearer; none: the job routes answer 503
    _store = []
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(BodyLimit, limit=MAX_BODY)
    if provider := tracer_provider or make_provider("memory"):
        trace_requests(app, "memory", provider)

    def store():
        """Mem0, opened on first use and kept (Qdrant local allows one client per folder)."""
        if not _store:
            from synapse.memory.mem0_store import Mem0Store
            _store.append(Mem0Store(mem0_root, embedder or _LazyBge()))
        return _store[0]

    def stamp(t=None) -> str:
        return (t or now()).isoformat(timespec="seconds")

    def verified_customer(call_id, authorization, caller_sid, allow_ended=False, strong=None, state=False):  # strong: the MIN_TIER key whose tier the caller must meet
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
            raise HTTPException(403, detail) from e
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
        return st if state else st["customer_id"]

    def job_auth(authorization):
        scheme, _, token = (authorization or "").partition(" ")
        if not jobs_key:
            set_outcome("refused", "jobs unavailable")
            raise HTTPException(503, "jobs unavailable")
        if scheme != "Bearer" or len(token.encode()) != len(jobs_key) or not hmac.compare_digest(token.encode(), jobs_key):
            set_outcome("refused", "forbidden")
            raise HTTPException(403, "forbidden")

    def audit(row):
        with audit_path.open("a") as f:  # actions, call ids and counts; never fact or caller text
            f.write(json.dumps({"ts": stamp(), **row}) + "\n")

    def drop_facts(ids) -> None:
        """Mem0 first, then the map: a crash between leaves a map row whose point is gone, which recall skips and the
        next start's reconcile removes."""
        for fid in ids:
            store().delete(fid)
            db.execute("DELETE FROM fact_map WHERE mem0_id=?", (fid,))

    def reconcile() -> None:
        """At startup: Mem0 points no map row names (a crash between the Mem0 add and the map insert) are deleted, and map
        rows whose point is gone are dropped. One audit row with the counts."""
        if not mem0_root.exists():
            return
        with lock:
            points = store().ids()
            mapped = {r[0] for r in db.execute("SELECT mem0_id FROM fact_map")}
            for fid in points - mapped:
                store().delete(fid)
            db.executemany("DELETE FROM fact_map WHERE mem0_id=?", [(f,) for f in mapped - points])
            db.commit()
        if points ^ mapped:
            audit({"action": "memory.orphan", "points": len(points - mapped), "rows": len(mapped - points)})

    def compact() -> None:
        """VACUUM of Mem0's two files: the fallback under secure_delete, after erasure and the sweep, once the tombstone,
        fence and audit row are written. A failure (a lock, a full disk or /tmp) is logged and left: the zeroed pages
        already hold no text, and the next erasure or sweep retries."""
        if not _store:
            return
        try:
            store().vacuum()
        except sqlite3.OperationalError as e:
            log.warning("memory vacuum not done (%s): retried at the next erasure or sweep", getattr(e, "sqlite_errorname", "error"))

    def erase(cust, action: str) -> int:
        """Every layer of one customer, under the caller's lock. The tombstone and the job deletion commit first,
        so no late job can land while the rest runs. Then each mapped Mem0 point, then delete_all for any point the map
        lost (the store purges Mem0's history after each), then the rows here. The count is rows and facts, not jobs (a
        job points at a transcript counted already). Then the 1-hour fence and one audit row (`action`, the customer and the
        count, never content), for both DELETE routes. The caller runs compact() after."""
        db.execute("INSERT OR REPLACE INTO erased(customer_id,ts) VALUES(?,?)", (cust, stamp()))
        db.execute("DELETE FROM jobs WHERE customer_id=?", (cust,))
        db.commit()
        ids = [r[0] for r in db.execute("SELECT mem0_id FROM fact_map WHERE customer_id=?", (cust,))]
        if _store or mem0_root.exists():
            drop_facts(ids)
            store().delete_all(cust)
        n = len(ids) + sum(db.execute(f"DELETE FROM {t} WHERE customer_id=?", (cust,)).rowcount for t in ("mem", "checkpoints", "episodes"))
        db.execute("DELETE FROM fact_map WHERE customer_id=?", (cust,))
        # shortcut: fences the customer, not one call (memory is not told which call forgot); a call in flight stops
        # checkpointing and its later transcript queues nothing; a new call after the fence lapses works again
        db.execute("INSERT OR REPLACE INTO forgotten(customer_id,ts) VALUES(?,?)", (cust, stamp()))
        db.commit()
        audit({"action": action, "customer_id": cust, "deleted": n})
        return n

    def sweep() -> int:
        """Facts past their 90 days: at startup and every 24 hours (__main__). Ids from the map, never a scan of
        Mem0; one audit row with the count, no ids. Recall and claim already skip an expired fact, so the sweep's lag
        only delays the bytes going. The tombstone is never touched."""
        with lock:
            ids = [r[0] for r in db.execute("SELECT mem0_id FROM fact_map WHERE expires_at < ?", (stamp(),))]
            if not ids:
                return 0
            drop_facts(ids)
            db.commit()
            audit({"action": "memory.retention", "count": len(ids)})
            compact()
        return len(ids)

    def purge():
        cutoff = stamp(now() - timedelta(days=retention_days))
        db.execute("DELETE FROM mem WHERE ts < ?", (cutoff,))  # ISO UTC strings sort by time
        db.execute("DELETE FROM checkpoints WHERE ts < ?", (cutoff,))
        db.execute("DELETE FROM episodes WHERE ts < ?", (cutoff,))
        db.execute("DELETE FROM jobs WHERE ts < ?", (cutoff,))
        db.execute("DELETE FROM forgotten WHERE ts < ?", (stamp(now() - FORGET_FENCE),))

    def facts():
        # its own short read, never the app lock: an erasure's VACUUM holds that lock for as long as the files take
        try:
            with closing(sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=1)) as ro:
                return ro.execute("SELECT count(*) FROM fact_map").fetchone()[0]
        except sqlite3.OperationalError:
            return None

    @app.get("/healthz")
    async def healthz():
        # its own thread token: requests parked on the app lock can hold every token of the shared pool
        n = await anyio.to_thread.run_sync(facts, limiter=health_limiter)
        return {"status": "ok", "facts": n}  # alert over 15,000: Qdrant local keeps every point in memory

    @app.post("/calls/{call_id}/memory")
    def save(call_id: str, body: SaveBody, authorization: str = Header(""), x_caller_sid: str = Header("")):
        st = verified_customer(call_id, authorization, x_caller_sid, allow_ended=True, state=True)  # the summary is saved at hang-up
        cust, ts, tier = st["customer_id"], stamp(), st.get("tier", "unverified")
        with lock:
            purge()
            cur = db.execute("INSERT INTO mem(text,customer_id,kind,ts) VALUES(?,?,?,?)",
                             (mask_display(body.text), cust, body.kind, ts))
            fenced = db.execute("SELECT 1 FROM forgotten WHERE customer_id=?", (cust,)).fetchone()
            if body.kind == "transcript":  # the whole call is saved: the running copy is no longer needed
                db.execute("DELETE FROM checkpoints WHERE call_id=?", (call_id,))
                if not fenced:  # the extraction job and the episode commit with the transcript, once per call
                    db.execute("INSERT OR IGNORE INTO jobs(call_id,customer_id,tier,ts,mem_rowid) VALUES(?,?,?,?,?)",
                               (call_id, cust, tier, ts, cur.lastrowid))
                    if isinstance(ep := st.get("episode"), dict):
                        db.execute("INSERT OR IGNORE INTO episodes(call_id,customer_id,ts,tier,intent,done,pending,outcome)"
                                   " VALUES(?,?,?,?,?,?,?,?)", (call_id, cust, ts, tier, mask_display(str(ep.get("intent", ""))[:200]),
                                   json.dumps([mask_display(str(x))[:200] for x in ep.get("done", [])][-20:]),
                                   json.dumps([mask_display(str(x))[:200] for x in ep.get("pending", [])][-20:]), _outcome(ep)))
            elif not fenced:
                db.execute("UPDATE episodes SET summary=? WHERE call_id=? AND customer_id=?",
                           (mask_display(body.text)[:800], call_id, cust))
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
                       (call_id, cust, stamp(), mask_display(body.text)))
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
            n = erase(cust, "forget_call")
            compact()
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
            n = erase(customer_id, "forget_customer")  # the forgetting call's checkpoint, queued extractions and facts too
            compact()
        return {"deleted": n}

    @app.post("/jobs/claim")
    def claim(authorization: str = Header("")):
        """The post-call extractor takes the oldest job whose lease is free: the masked transcript and the facts it may change."""
        job_auth(authorization)
        t = now()
        with lock:
            purge()
            db.execute("DELETE FROM jobs WHERE tries >= ? AND lease_until < ?", (MAX_TRIES, stamp(t)))  # a poison job: given up
            row = db.execute("SELECT call_id,customer_id,mem_rowid FROM jobs WHERE lease_until IS NULL OR lease_until < ?"
                             " ORDER BY ts LIMIT 1", (stamp(t),)).fetchone()
            if not row:
                db.commit()
                return {}
            lease = uuid.uuid4().hex
            db.execute("UPDATE jobs SET lease=?, lease_until=?, tries=tries+1 WHERE call_id=?", (lease, stamp(t + LEASE), row[0]))
            text = db.execute("SELECT text FROM mem WHERE rowid=?", (row[2],)).fetchone()
            ids = [r[0] for r in db.execute("SELECT mem0_id FROM fact_map WHERE customer_id=? AND expires_at >= ?"
                                            " ORDER BY ts DESC LIMIT ?", (row[1], stamp(t), FACTS_PER_CUSTOMER))]
            db.commit()
            facts = [{"id": i, "text": mask_display(x)} for i in ids if (x := store().get(i)) is not None]
        return {"call_id": row[0], "lease": lease, "transcript": mask_display(text[0] if text else ""), "facts": facts}

    @app.post("/jobs/{call_id}/result")
    def job_result(call_id: str, body: ResultBody, authorization: str = Header("")):
        """The extractor's operations, re-masked and screened here, then the owner, tier and duplicate rules.
        A dropped op is counted, never explained: the reply says nothing about other customers' facts."""
        job_auth(authorization)
        applied = dropped = 0
        with lock:
            job = db.execute("SELECT customer_id,tier,ts FROM jobs WHERE call_id=? AND lease=?", (call_id, body.lease)).fetchone()
            gone = db.execute("SELECT ts FROM erased WHERE customer_id=?", (job[0],)).fetchone() if job else None
            if not job or (gone and gone[0] >= job[2]):  # done, re-leased, or forgotten since: nothing may land
                set_outcome("refused", "job gone")
                raise HTTPException(409, "job gone")
            cust, tier, ts = job
            ts, expires = stamp(), stamp(now() + FACT_TTL)

            def owned(fid):  # the fact's own row, when this customer owns it and this call's tier may change it
                row = db.execute("SELECT tier FROM fact_map WHERE mem0_id=? AND customer_id=?", (fid, cust)).fetchone()
                return row and meets_tier(tier, row[0])

            for op in body.ops:
                text = mask_display(op.text).strip()
                if op.op != "delete" and (not text or len(text) > FACT_MAX or screen(text).flagged):
                    dropped += 1
                    continue
                if op.op != "add" and not owned(op.id):  # a voice match cannot rewrite a strong fact, nor anyone another's
                    dropped += 1
                    continue
                if op.op == "delete":
                    drop_facts([op.id])
                    audit({"action": "fact_delete", "call_id": call_id, "fact": op.id})
                    applied += 1
                    continue
                h = text_hash(text)
                same = db.execute("SELECT mem0_id FROM fact_map WHERE customer_id=? AND text_hash=?", (cust, h)).fetchone()
                if same and same[0] != op.id:  # the customer already has this fact
                    if op.op == "update":  # the updated fact now says what another one does: one copy stays
                        drop_facts([op.id])
                    if owned(same[0]):  # restated by a call that may change it: its 90 days start again
                        db.execute("UPDATE fact_map SET ts=?, expires_at=? WHERE mem0_id=?", (ts, expires, same[0]))
                        db.commit()
                    audit({"action": "memory.dup", "call_id": call_id})
                    dropped += 1
                    continue
                fid = op.id if op.op == "update" else ""
                if not fid:  # a near duplicate of a fact this call may change is that fact, updated; a stronger one is kept
                    hit = store().near(cust, text, NEAR_DUP)
                    if hit and owned(hit["id"]):
                        fid = hit["id"]
                if fid:
                    store().update(fid, text, call_id, tier)
                    db.execute("UPDATE fact_map SET tier=?, text_hash=?, call_id=?, ts=?, expires_at=? WHERE mem0_id=?",
                               (tier, h, call_id, ts, expires, fid))
                    audit({"action": "fact_update", "call_id": call_id, "fact": fid})
                else:  # Mem0 first, then the map: a crash between leaves an orphan point the next start deletes
                    fid = store().add(cust, text, call_id, tier)
                    db.execute("INSERT INTO fact_map(mem0_id,customer_id,call_id,tier,text_hash,ts,expires_at) VALUES(?,?,?,?,?,?,?)",
                               (fid, cust, call_id, tier, h, ts, expires))
                    audit({"action": "fact_add", "call_id": call_id, "fact": fid})
                db.commit()
                applied += 1
            # over the cap: the weakest tier goes first, then the oldest within a tier (owner ruling 2026-11-27), so
            # voice-match calls can never push out what a strongly verified call recorded
            over = [r[0] for r in db.execute("SELECT mem0_id FROM fact_map WHERE customer_id=? ORDER BY " + TIER_RANK + " DESC,"
                                             " ts DESC, rowid DESC LIMIT -1 OFFSET ?", (cust, FACTS_PER_CUSTOMER))]
            drop_facts(over)
            db.execute("DELETE FROM jobs WHERE call_id=?", (call_id,))
            db.commit()
        return {"applied": applied, "dropped": dropped}

    @app.get("/calls/{call_id}/recall")
    def recall_pack(call_id: str, q: str = Query("", max_length=1000), authorization: str = Header(""), x_caller_sid: str = Header("")):
        """The one bounded fetch at the recall tier: the newest episodes and the customer's facts nearest the call's question,
        as untrusted data. The same shape for every account; nothing says whether a customer has memory."""
        cust = verified_customer(call_id, authorization, x_caller_sid, strong="memory.recall")
        q = mask_display(q).strip()[:Q_MAX]
        with lock:
            purge()
            db.commit()
            eps = db.execute("SELECT ts,tier,intent,done,pending,outcome,summary FROM episodes WHERE customer_id=?"
                             " ORDER BY ts DESC, rowid DESC LIMIT ?", (cust, RECALL_EPISODES)).fetchall()
            rows = {r[0]: r[1:] for r in db.execute("SELECT mem0_id,ts,tier FROM fact_map WHERE customer_id=? AND expires_at >= ?"
                                                    " ORDER BY ts DESC", (cust, stamp()))}  # an expired fact is never served
            hits = store().search(cust, q, top_k=RECALL_FACTS, threshold=RECALL_MIN) if q and rows else []
            facts = [(h["id"], h["text"]) for h in hits if h["id"] in rows]
            if not facts:  # no question, or nothing near it: the newest facts
                facts = [(i, x) for i in list(rows)[:RECALL_FACTS] if (x := store().get(i)) is not None]
        facts = [(i, x) for i, x in ((i, mask_display(x)[:RECALL_ITEM_MAX]) for i, x in facts) if x.strip() and not screen(x).flagged]
        return {"untrusted": True, "source": "memory",
                "episodes": [{"ts": e[0], "tier": e[1], "intent": mask_display(e[2]), "done": json.loads(e[3]),
                              "pending": json.loads(e[4]), "outcome": e[5], "summary": mask_display(e[6])} for e in eps],
                "facts": [{"id": i, "ts": rows[i][0], "tier": rows[i][1], "text": x} for i, x in facts][:RECALL_ITEMS - len(eps)]}

    reconcile()
    sweep()
    app.state.sweep, app.state.store = sweep, store
    app.state.close = lambda: _store and _store.pop().close()  # releases Qdrant's folder lock (tests, shutdown)
    return app
