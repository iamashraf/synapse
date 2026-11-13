import asyncio
import copy
import hashlib
import hmac
import json
import logging
import math
import re
import os
import secrets
import sqlite3
import threading
import time
from contextlib import asynccontextmanager, contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Protocol

from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.exception_handlers import http_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
import aiohttp
from livekit import api
from opentelemetry.sdk.trace import TracerProvider
import numpy as np
from pydantic import BaseModel, Field, field_validator

from synapse.bodylimit import BodyLimit
from synapse.callmemory import CallMemory
from synapse.demo_secrets import DEMO_DOBS
from synapse.tls.clients import verify_only_context
from synapse.voiceprint import EMBEDDING_DIM
from .limits import HOST, ORIGIN, CallLimiter, InMemoryCallLimiter, env_list, env_setting
from .store import Store
from .voiceprints import (DEFAULT_THRESHOLD, REASON_CALL_ENDED, REASON_DOB_LOCKED, REASON_DOB_UNAVAILABLE, REASON_NO_MATCH,
                          REASON_TIER_TOO_LOW, REASON_TOO_MANY_ATTEMPTS, VoicePrints)
from .watcher import AgentWatcher, LiveKitRoomLister, RoomLister
from .policy import action_refusal, handoff_refusal, joined_refusal, pending_refusal
from synapse.specialists import FRONT_DOOR, get, meets_tier, names as specialist_names
from synapse.tracing import make_provider, set_call, set_outcome, trace_requests

log = logging.getLogger(__name__)

MAX_FAILURES = 3
MAX_VOICE_ATTEMPTS = 3  # per call
MAX_VOICE_FAILURES = 5  # per customer, across calls, inside VOICE_LOCK_WINDOW
MAX_DOB_FAILURES = 3
MAX_VOICE_BODY = 65536  # a probe is 256 floats; only the voice route gets this cap
VOICE_ROUTE = re.compile(r"/calls/[^/]+/voice/verify")
MAX_BODY = 4096  # the largest legitimate body is a verify of about 100 bytes
CONFIRM_TTL = 120  # seconds a confirmed freeze stays usable
INTERNAL_ROUTES = ("/calls/{call_id}/record",)  # piece 16 moves these off the public listener


REFUSED = {"rate_limit": "too many calls", "client_cap": "too many calls", "concurrent_cap": "all lines are busy"}


class Dispatcher(Protocol):
    def dispatch(self, agent_name: str, room: str, metadata: str) -> None: ...


class LiveKitDispatcher:
    def __init__(self, key: str, secret: str):
        self.key, self.secret = key, secret

    def dispatch(self, agent_name, room, metadata):
        async def go():
            url = os.environ.get("LIVEKIT_URL", "http://127.0.0.1:7880")
            kw = {}
            if url.startswith("https://"):  # verify-only: LiveKit's proxy listener is shared with browsers, so no client certificate
                kw["session"] = aiohttp.ClientSession(connector=aiohttp.TCPConnector(ssl=verify_only_context()),
                                                      timeout=aiohttp.ClientTimeout(total=10))
            lk = api.LiveKitAPI(url, self.key, self.secret, **kw)
            try:
                await lk.agent_dispatch.create_dispatch(
                    api.CreateAgentDispatchRequest(agent_name=agent_name, room=room, metadata=metadata)
                )
            finally:
                await lk.aclose()
                if kw:  # livekit's aclose leaves a session it was given
                    await kw["session"].close()

        asyncio.run(asyncio.wait_for(go(), 3.0))  # called from a threadpool worker, so no running loop here


def dispatch_with_retry(dispatcher, agent_name, room, metadata, *, attempts=3, sleeps=(0.3, 0.9), sleep=time.sleep) -> None:
    """Dispatch, retrying after each failure. `metadata` is a string or a function called once per attempt, so a caller can
    give every attempt its own token. Raises the last error after the final attempt."""
    for i in range(attempts):
        try:
            return dispatcher.dispatch(agent_name, room, metadata() if callable(metadata) else metadata)
        except Exception:
            if i == attempts - 1:
                raise
            sleep(sleeps[i])


def _scrypt(pin: str, salt: bytes) -> bytes:
    return hashlib.scrypt(pin.encode(), salt=salt, n=2**14, r=8, p=1)


def _dob_hash(dob_iso: str, salt: bytes, pepper: str) -> bytes:
    return hmac.new(pepper.encode(), _scrypt(dob_iso, salt), "sha256").digest()


def _migrate(db: sqlite3.Connection, pepper: str | None):
    """Idempotent. Adds the voice columns to a bank file from before voice login, and fills any missing date-of-birth hash
    for the demo customers when a pepper is given. A later start with a pepper fills what an earlier start without one left."""
    have = {r[1] for r in db.execute("PRAGMA table_info(customers)")}
    for col, decl in (("dob_salt", "BLOB"), ("dob_hash", "BLOB"), ("voice_failures", "INT DEFAULT 0"),
                      ("dob_failures", "INT DEFAULT 0"), ("voice_failure_at", "REAL"), ("dob_failure_at", "REAL")):
        if col not in have:
            db.execute(f"ALTER TABLE customers ADD COLUMN {col} {decl}")
    if pepper:
        for cid, dob in DEMO_DOBS.items():
            if db.execute("SELECT 1 FROM customers WHERE id=? AND dob_hash IS NULL", (cid,)).fetchone():
                salt = secrets.token_bytes(16)
                db.execute("UPDATE customers SET dob_salt=?, dob_hash=? WHERE id=?", (salt, _dob_hash(dob.isoformat(), salt, pepper), cid))


def _seed(db: sqlite3.Connection):
    db.execute("CREATE TABLE IF NOT EXISTS customers(id TEXT PRIMARY KEY, salt BLOB, pin_hash BLOB, failures INT DEFAULT 0)")
    db.execute("CREATE TABLE IF NOT EXISTS cards(card_id TEXT PRIMARY KEY, customer_id TEXT, last4 TEXT, kind TEXT, status TEXT)")
    if db.execute("SELECT COUNT(*) FROM customers").fetchone()[0]:  # a restart: the bank on disk is the bank
        return
    db.execute("BEGIN IMMEDIATE")
    _insert_seed(db)
    db.execute("COMMIT")


def _insert_seed(db: sqlite3.Connection):
    """The bank's seed rows, inside the caller's transaction: a fresh database and the test reset share them."""
    rows = []
    for cid, pin in [("C1001", "4821"), ("C1002", "7305")]:
        salt = secrets.token_bytes(16)
        rows.append((cid, salt, _scrypt(pin, salt)))
    db.executemany("INSERT INTO customers(id,salt,pin_hash) VALUES(?,?,?)", rows)
    db.executemany(
        "INSERT INTO cards VALUES(?,?,?,?,?)",
        [
            ("CARD-1001-A", "C1001", "1111", "debit", "active"),
            ("CARD-1001-B", "C1001", "2222", "credit", "active"),
            ("CARD-1002-A", "C1002", "3333", "debit", "active"),
        ],
    )


class VerifyBody(BaseModel):
    customer_id: str = Field(max_length=64)
    pin: str = Field(max_length=64)
    card_last4: str = Field(max_length=16)


class VoiceBody(BaseModel):
    customer_id: str = Field(pattern=r"^C[0-9]{4}$")
    embedding: list[float] = Field(min_length=EMBEDDING_DIM, max_length=EMBEDDING_DIM)

    @field_validator("embedding")
    @classmethod
    def _usable(cls, v):
        if not all(math.isfinite(x) for x in v) or not any(v):
            raise ValueError("invalid")  # the 422 handler answers with fixed text, never the value
        return v


class DobBody(BaseModel):
    dob: str = Field(pattern=r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")


class HandoffBody(BaseModel):
    to: str = Field(max_length=40)


class JoinedBody(BaseModel):
    agent: str = Field(max_length=40)


class ActionBody(BaseModel):
    # a per-call handle ("card-1"), checked against the call's own map, never the bank's card id; "" for list_cards
    card: str = Field("", max_length=64)  # wide enough that a probe is audited as an unknown card, not a 422


def token_ok(presented: str, stored_hash: str) -> bool:
    return hmac.compare_digest(hashlib.sha256(presented.encode()).hexdigest(), stored_hash)


def create_app(dispatcher: Dispatcher | None = None, audit_path: str | None = None,
               hop_limit: int | None = None, limiter: CallLimiter | None = None,
               clock: Callable[[], float] = time.monotonic,
               tracer_provider: TracerProvider | None = None, state_db: str | None = None,
               lister: RoomLister | None = None, watch: bool = True, dispatch_sleep: Callable[[float], None] = time.sleep,
               voiceprints: VoicePrints | None = None, voice_threshold: float | None = None,
               dob_pepper: str | None = None) -> FastAPI:
    lk_key, lk_secret = os.environ.get("LIVEKIT_API_KEY"), os.environ.get("LIVEKIT_API_SECRET")
    if not lk_key or not lk_secret:
        raise ValueError("LIVEKIT_API_KEY and LIVEKIT_API_SECRET must be set")
    if len(lk_secret) < 32:
        raise ValueError("LIVEKIT_API_SECRET must be at least 32 characters")
    dispatcher = dispatcher or LiveKitDispatcher(lk_key, lk_secret)
    audit_path = Path(audit_path or os.environ.get("AUDIT_LOG", "results/audit.jsonl"))
    audit_path.parent.mkdir(parents=True, exist_ok=True)
    if hop_limit is None:
        hop_limit = env_setting("HANDOFF_HOP_LIMIT", "6", int, 1)
    elif hop_limit < 1:
        raise ValueError("hop_limit must be at least 1")
    handoff_timeout = env_setting("HANDOFF_TIMEOUT", "10", float, 0)  # seconds a requested handoff may wait for its join

    if dob_pepper is not None and len(dob_pepper) < 32:
        raise ValueError("DOB_PEPPER must be at least 32 characters")  # the value is never echoed
    if voice_threshold is None:
        voice_threshold = float(os.environ.get("VOICEPRINT_THRESHOLD", DEFAULT_THRESHOLD))
    if not 0 < voice_threshold < 1:
        raise ValueError("the voiceprint threshold must be between 0 and 1")
    lock_window = env_setting("VOICE_LOCK_WINDOW", "900", float, 0)  # seconds until a failure count lapses
    if voiceprints is None:
        voiceprints = VoicePrints()  # fails closed: nobody is enrolled unless the sealed seed loads
        seed = os.environ.get("VOICEPRINT_SEED")
        if seed and Path(seed).exists():
            try:
                voiceprints = VoicePrints.load(Path(seed), os.environ.get("VOICEPRINT_KEY_FILE"))
            except Exception as e:
                log.error("voiceprint seed refused: %s", type(e).__name__)

    transport = os.environ.get("CALLER_TRANSPORT", "webrtc")
    if transport not in ("webrtc", "moq"):
        raise ValueError(f"CALLER_TRANSPORT must be webrtc or moq, got {transport!r}")

    rate = env_setting("CALL_RATE_LIMIT", "20", int, 1)
    window = env_setting("CALL_RATE_WINDOW", "60", float, 0)
    cap = env_setting("MAX_CONCURRENT_CALLS", "12", int, 1)
    max_seconds = env_setting("CALL_MAX_SECONDS", "1800", float, 0)
    max_clients = env_setting("CALL_LIMIT_MAX_CLIENTS", "10000", int, 1)
    per_client = env_setting("MAX_CALLS_PER_CLIENT", "3", int, 1)
    token_ttl = env_setting("CALL_TOKEN_TTL", "600", float, 60, 3600)
    port = env_setting("CALLSTATE_PORT", "8800", int, 1, 65535)
    names = ["127.0.0.1", "localhost"]
    # the call page is served by this app, so its origin is the loopback names and the port this service listens on
    origins, hosts = [f"http://{n}:{port}" for n in names], [f"{n}:{port}" for n in names] + [f"[::1]:{port}"]
    if os.environ.get("TLS_SERVER_DIR"):  # TLS mode: the browser listener's https names, and the internal listener's hosts
        iport = env_setting("CALLSTATE_INTERNAL_PORT", "8803", int, 1, 65535)
        origins += [f"https://{n}:{port}" for n in [*names, "call.localhost"]]
        hosts += [f"call.localhost:{port}", f"callstate:{iport}", f"127.0.0.1:{iport}"]
    allowed_origins = set(env_list("CALL_ALLOWED_ORIGINS", origins, ORIGIN))
    allowed_hosts = {h.lower() for h in env_list("CALL_ALLOWED_HOSTS", hosts, HOST)}
    # test posture: one switch, read once here, so no request can change it. Without it the reset route does not exist.
    test_posture = os.environ.get("SYNAPSE_TEST_POSTURE") == "1"
    reset_token = os.environ.get("TEST_RESET_TOKEN", "")
    if test_posture and len(reset_token) < 32:
        raise ValueError("TEST_RESET_TOKEN must be set to at least 32 characters when SYNAPSE_TEST_POSTURE=1")
    limiter = limiter or InMemoryCallLimiter(rate, window, cap, max_seconds, max_clients, per_client, token_ttl)

    lister = lister or LiveKitRoomLister(lk_key, lk_secret)

    @asynccontextmanager
    async def lifespan(_):
        task = asyncio.create_task(app.state.watcher.run()) if watch else None
        try:
            yield
        finally:
            if task:
                task.cancel()
            if hasattr(lister, "aclose"):
                await lister.aclose()

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(BodyLimit, limit=MAX_BODY, wide=(VOICE_ROUTE, MAX_VOICE_BODY))
    if provider := tracer_provider or make_provider("callstate"):
        trace_requests(app, "callstate", provider)

    @app.exception_handler(RequestValidationError)
    def invalid(request, exc):  # fixed text: a 422 never echoes the caller's or the model's input
        set_outcome("refused", "invalid request")
        return JSONResponse({"detail": "invalid request"}, status_code=422)

    @app.middleware("http")
    async def only_known_hosts(request: Request, call_next):
        # stops DNS rebinding: a rebound name reaches this service with its own Host. Starlette's TrustedHostMiddleware
        # drops the port before comparing, so it cannot check the port; this compares the whole header.
        if request.headers.get("host", "").lower() not in allowed_hosts:
            return JSONResponse({"detail": "forbidden"}, status_code=403)
        return await call_next(request)

    lock = threading.RLock()
    store = Store(state_db or os.environ.get("STATE_DB", "results/state.db"))
    bank = store.conn
    _seed(bank)
    _migrate(bank, dob_pepper)
    calls: dict[str, dict] = store.load_calls()  # a cache of the store; the store is the record
    for c in calls.values():  # a handoff that was waiting gets a fresh window: the old clock reading died with the process
        c["pending_at"] = clock()
    deferred: list[dict] | None = None  # audit rows held until the write that they describe has committed
    app.state.bank, app.state.calls, app.state.lock = bank, calls, lock  # exposed for tests
    # the limiter forgets a restart, so refill it from the stored calls, oldest first; each keeps its remaining life
    for c in calls.values():
        limiter.restore(c["id"], c["client"], clock() - max(0.0, time.time() - c["created_at"]), c["caller_joined"])

    def audit(call, action, outcome, reason="", card_id=None, suppressed=0):
        set_outcome(outcome, reason)
        row = {"ts": datetime.now(timezone.utc).isoformat(timespec="seconds"), "call_id": call["id"],
               "customer_id": call["customer_id"], "action": action, "outcome": outcome, "reason": reason}
        if card_id is not None:  # the bank's internal card id, never a card number
            row["card_id"] = card_id
        if suppressed:  # refusals folded into this row since the last one for the same client and reason
            row["suppressed"] = suppressed
        if deferred is not None:
            deferred.append(row)
            return
        write_rows([row])

    def write_rows(rows):
        with lock, audit_path.open("a") as f:
            f.writelines(json.dumps(r) + "\n" for r in rows)

    refusals: dict[tuple[str, str], list] = {}  # (client, reason) -> [window start, refusals folded since the last row]
    app.state.refusals = refusals  # exposed for tests

    def audit_refusal(client, reason):
        """One create_call refusal row per client per reason per window, so a flood cannot grow the log.

        Refusals inside a window are counted and carried by the next row for that key. A count whose key never
        refuses again is dropped with its entry. The table is bounded: past max_clients keys, new clients share one key."""
        set_outcome("refused", reason)  # also when the audit row is folded into an earlier one
        now = clock()
        with lock:
            while len(refusals) >= max_clients and next(iter(refusals.values()))[0] <= now - window:
                del refusals[next(iter(refusals))]
            key = (client, reason) if (client, reason) in refusals or len(refusals) < max_clients else ("*", reason)
            entry = refusals.get(key)
            if entry and now - entry[0] < window:
                entry[1] += 1
                return
            refusals.pop(key, None)
            refusals[key] = [now, 0]
            audit({"id": None, "customer_id": None}, "create_call", "refused", reason, suppressed=entry[1] if entry else 0)

    def get_call(call_id):
        call = calls.get(call_id)
        if not call:
            raise HTTPException(404)
        return call

    def worker_call(call_id, authorization):
        call = get_call(call_id)
        scheme, _, tok = (authorization or "").partition(" ")
        if scheme != "Bearer" or not 1 <= len(tok) <= 256 or not token_ok(tok, call["worker_hash"]):
            raise HTTPException(403, "bad token")
        return call

    @contextmanager
    def mutate(call_id):
        """Change a call and the bank in one transaction. The body works on a copy; the cache takes it only after the commit.

        A deliberate refusal (HTTPException) keeps the changes made before it, as the in-memory service did (a failed PIN
        counts, an expired handoff lapses). Any other error rolls everything back; a database error answers 503."""
        nonlocal deferred
        with lock:
            before = calls[call_id]
            work, deferred, refusal = copy.deepcopy(before), [], None
            try:
                with store.tx():
                    try:
                        yield work
                    except HTTPException as e:
                        refusal = e
                    if work != before:
                        store.save_call(work)
            except sqlite3.Error:
                set_outcome("refused", "state unavailable")
                raise HTTPException(503, "state unavailable") from None
            finally:
                rows, deferred = deferred, None
            calls[call_id] = work
            write_rows(rows)
            if refusal:
                raise refusal

    def reap():
        """End the calls nobody joined within the room token's life; their line is already free, and a late join must not use them."""
        for cid in limiter.take_lapsed(clock()):
            if (call := calls.get(cid)) and call["state"] != "ended":
                finish(call, "expired")

    @app.get("/healthz")
    def healthz():
        return {"status": "ok"}

    @app.post("/calls")
    def create_call(request: Request):
        client = request.client.host if request.client else "unknown"
        # a cross-site page can POST here with no preflight, so only the call page's own origin may create a call
        if request.headers.get("origin") not in allowed_origins:
            audit_refusal(client, "origin")
            raise HTTPException(403, "forbidden")
        cid = secrets.token_hex(16)
        while cid in calls:  # never overwrite a live call
            cid = secrets.token_hex(16)
        reap()
        # the peer address only: nothing trusted sits in front, so X-Forwarded-For would be caller-controlled
        refusal = limiter.admit(client, clock(), cid)
        if refusal:  # before any call, token or dispatch exists
            audit_refusal(client, refusal.reason)
            retry = str(max(1, math.ceil(min(refusal.retry_after, window))))  # a call-cap wait can be up to CALL_MAX_SECONDS; callers retry sooner
            raise HTTPException(429, REFUSED[refusal.reason], headers={"Retry-After": retry})
        try:
            return start_call(cid, client)
        except Exception:
            limiter.release(cid)
            raise

    def dispatch_call(cid, resume):
        """Dispatch the agent, a fresh worker token per attempt. Each attempt's hash is stored BEFORE its dispatch, so the
        worker's first request is never refused. An attempt that timed out may still have created its dispatch: the next
        attempt's hash replaces its hash, which fences it out. Returns the last attempt's token."""
        used = []

        def meta():
            used.append(secrets.token_urlsafe(24))
            with mutate(cid) as c:
                set_worker(c, used[-1])
            return json.dumps({"call_id": cid, "worker_token": used[-1], "resume": resume})

        dispatch_with_retry(dispatcher, "agent", f"call-{cid}", meta, sleep=dispatch_sleep)
        return used[-1]

    def set_worker(c, token):
        c["worker_token"], c["worker_hash"] = token, hashlib.sha256(token.encode()).hexdigest()

    def start_call(cid, client):
        keypad_token = secrets.token_urlsafe(24)
        # the plain tokens live in this process's dict only; the store keeps their hashes. Until a dispatch is attempted,
        # the worker hash is of a token nobody holds
        call = {"id": cid, "room": f"call-{cid}", "state": "unverified", "customer_id": None,
                "keypad_token": keypad_token, "worker_token": None,
                "keypad_hash": hashlib.sha256(keypad_token.encode()).hexdigest(),
                "worker_hash": hashlib.sha256(secrets.token_bytes(24)).hexdigest(),
                "record": CallMemory(), "pending": None, "pending_handoff": None, "pending_at": 0.0,
                "handles": {},  # "card-1" -> bank card id, this call only
                "dispatches": 1, "voice_attempts": 0, "agent_seen": False, "caller_seen": False, "caller_joined": False,
                "client": client, "created_at": time.time()}
        try:  # save first: a crash after the dispatch must not leave a worker for a call nobody stored
            with lock, store.tx():
                store.save_call(call)
        except sqlite3.Error:
            raise HTTPException(503, "state unavailable") from None
        calls[cid] = call
        try:
            dispatch_call(cid, False)
        except Exception:
            with lock:
                calls.pop(cid, None)
                try:
                    with store.tx():
                        store.delete_call(cid)
                except sqlite3.Error:
                    pass  # the row stays and the reaper ends it after token_ttl
            raise HTTPException(502, "dispatch failed")
        set_call(cid)
        jwt = (api.AccessToken(lk_key, lk_secret)
               .with_identity(f"caller-{cid}")
               .with_ttl(timedelta(seconds=token_ttl))
               # exactly what the call page does: join this room, publish the microphone, hear the agent. It sends no data
               # over LiveKit (the keypad uses HTTP), so no data publishing, metadata, admin, list or record rights.
               .with_grants(api.VideoGrants(room_join=True, room=call["room"], can_publish=True, can_subscribe=True,
                                            can_publish_data=False, can_publish_sources=["microphone"],
                                            can_update_own_metadata=False))
               .to_jwt())
        # worker_token stays server-side; workers get it only in dispatch metadata
        lk = {"ws_url": os.environ.get("LIVEKIT_WS_URL"), "wt_port": os.environ.get("LIVEKIT_WT_PORT"),
              "cert_hash": os.environ.get("LIVEKIT_WT_CERT_HASH"), "transport": transport}
        return {"call_id": cid, "room": call["room"], "token": jwt, "keypad_token": keypad_token,
                "livekit": lk}

    @app.post("/calls/{call_id}/verify")
    def verify(call_id: str, body: VerifyBody, x_keypad_token: str = Header("")):
        call = get_call(call_id)
        reap()
        # shortcut: per-call bearer tokens, not signed tickets; they cross plain HTTP on loopback until SYNAPSE_REQUIRE_TLS=1 at the cutover
        if not token_ok(x_keypad_token, call["keypad_hash"]):
            raise HTTPException(403, "bad token")
        with mutate(call_id) as call:  # end and closed take the lock too, so the state cannot change between this check and the assignment below
            if call["state"] == "ended":
                raise HTTPException(409, "call ended")
            if call["customer_id"] and call["customer_id"] != body.customer_id:
                # no PIN check is made, so nothing counts toward a lockout; the record and handles stay the first customer's
                audit(call, "verify", "refused", "already verified")
                raise HTTPException(409, "already verified")
            row = bank.execute("SELECT salt,pin_hash,failures FROM customers WHERE id=?",
                               (body.customer_id,)).fetchone()
            if row is None:
                # unknown account: same answer as a wrong PIN, nothing to count against
                audit(call, "verify", "refused", "bad credentials")
                raise HTTPException(401, "verification failed")
            salt, pin_hash, failures = row
            if failures >= MAX_FAILURES:
                audit({**call, "customer_id": None}, "verify", "refused", "account locked")
                raise HTTPException(403, "account locked")
            ok = hmac.compare_digest(_scrypt(body.pin, salt), pin_hash)
            ok &= bank.execute("SELECT 1 FROM cards WHERE customer_id=? AND last4=?",
                               (body.customer_id, body.card_last4)).fetchone() is not None
            if not ok:
                bank.execute("UPDATE customers SET failures=failures+1 WHERE id=?", (body.customer_id,))
                audit(call, "verify", "refused", "bad credentials")
                raise HTTPException(401, "verification failed")
            bank.execute("UPDATE customers SET failures=0, voice_failures=0, voice_failure_at=NULL WHERE id=?",
                         (body.customer_id,))  # the keypad is the honest customer's way past a voice lock
            call["state"], call["customer_id"] = "verified", body.customer_id
            call["record"].tier = "strong_verified"  # the keypad checked three factors
            ids = [r[0] for r in bank.execute("SELECT card_id FROM cards WHERE customer_id=? ORDER BY card_id", (body.customer_id,))]
            call["handles"] = {f"card-{i}": card_id for i, card_id in enumerate(ids, 1)}
            audit(call, "verify", "allowed")
        return {"state": "verified"}

    def live_failures(count, first_at):
        """A failure count lapses VOICE_LOCK_WINDOW seconds after its first failure, so a stranger cannot lock the honest
        customer out for good. A first_at in the future (the monotonic clock restarted) counts as lapsed."""
        now = clock()
        return 0 if not count or first_at is None or now < first_at or now - first_at >= lock_window else count

    def failures(cid, kind):  # kind is "voice" or "dob", never caller input
        row = bank.execute(f"SELECT {kind}_failures,{kind}_failure_at FROM customers WHERE id=?", (cid,)).fetchone()
        return live_failures(*row) if row else 0

    def note_failure(cid, kind):
        row = bank.execute(f"SELECT {kind}_failures,{kind}_failure_at FROM customers WHERE id=?", (cid,)).fetchone()
        live = live_failures(*row)
        bank.execute(f"UPDATE customers SET {kind}_failures=?,{kind}_failure_at=? WHERE id=?",
                     (live + 1, row[1] if live else clock(), cid))

    @app.post("/calls/{call_id}/voice/verify")
    def voice_verify(call_id: str, body: VoiceBody, authorization: str = Header("")):
        worker_call(call_id, authorization)
        with mutate(call_id) as call:
            if call["state"] == "ended":
                raise HTTPException(409, REASON_CALL_ENDED)
            if call["customer_id"] and call["customer_id"] != body.customer_id:
                audit(call, "voice_verify", "refused", "already verified")
                raise HTTPException(409, "already verified")
            if call["voice_attempts"] >= MAX_VOICE_ATTEMPTS:
                audit(call, "voice_verify", "refused", REASON_TOO_MANY_ATTEMPTS)
                raise HTTPException(403, REASON_TOO_MANY_ATTEMPTS)
            call["voice_attempts"] += 1
            known = bank.execute("SELECT 1 FROM customers WHERE id=?", (body.customer_id,)).fetchone() is not None
            locked = failures(body.customer_id, "voice") >= MAX_VOICE_FAILURES
            score = voiceprints.score(body.customer_id, np.asarray(body.embedding))
            if known and not locked and score is not None and score >= voice_threshold:
                bank.execute("UPDATE customers SET voice_failures=0, voice_failure_at=NULL WHERE id=?", (body.customer_id,))
                rec = call["record"]
                call["state"], call["customer_id"] = "verified", body.customer_id
                if not meets_tier(rec.tier, "voice_verified"):
                    rec.tier = "voice_verified"
                ids = [r[0] for r in bank.execute("SELECT card_id FROM cards WHERE customer_id=? ORDER BY card_id", (body.customer_id,))]
                call["handles"] = {f"card-{i}": card_id for i, card_id in enumerate(ids, 1)}
                audit(call, "voice_verify", "allowed")
                return {"verified": True}
            # a wrong probe, an unenrolled or unknown customer and a locked customer give the same answer and the same row
            if known and not locked:
                note_failure(body.customer_id, "voice")
            audit(call, "voice_verify", "refused", REASON_NO_MATCH)
            return {"verified": False, "attempts_left": MAX_VOICE_ATTEMPTS - call["voice_attempts"]}

    @app.post("/calls/{call_id}/dob")
    def dob(call_id: str, body: DobBody, authorization: str = Header("")):
        worker_call(call_id, authorization)
        with mutate(call_id) as call:
            if call["state"] == "ended":
                raise HTTPException(409, REASON_CALL_ENDED)
            cid = call["customer_id"]
            if not cid or not meets_tier(call["record"].tier, "voice_verified"):
                audit(call, "dob_verify", "refused", REASON_TIER_TOO_LOW)
                raise HTTPException(403, REASON_TIER_TOO_LOW)
            if failures(cid, "dob") >= MAX_DOB_FAILURES:
                audit(call, "dob_verify", "refused", REASON_DOB_LOCKED)
                raise HTTPException(403, REASON_DOB_LOCKED)
            salt, stored = bank.execute("SELECT dob_salt,dob_hash FROM customers WHERE id=?", (cid,)).fetchone()
            if dob_pepper is None or stored is None:  # no hash can exist: refuse closed in the wrong-date shape, count nothing
                audit(call, "dob_verify", "refused", REASON_DOB_UNAVAILABLE)
                return {"verified": False, "attempts_left": MAX_DOB_FAILURES - failures(cid, "dob")}
            if hmac.compare_digest(_dob_hash(body.dob, salt, dob_pepper), stored):
                bank.execute("UPDATE customers SET dob_failures=0, dob_failure_at=NULL WHERE id=?", (cid,))
                call["record"].tier = "strong_verified"
                audit(call, "dob_verify", "allowed")
                return {"verified": True}
            note_failure(cid, "dob")
            audit(call, "dob_verify", "refused", REASON_NO_MATCH)
            return {"verified": False, "attempts_left": MAX_DOB_FAILURES - failures(cid, "dob")}

    @app.post("/calls/{call_id}/reset_verification")
    def reset_verification(call_id: str, authorization: str = Header("")):
        worker_call(call_id, authorization)
        with mutate(call_id) as call:
            if call["state"] == "ended":  # a hang-up keeps the customer: the memory save at close needs it
                raise HTTPException(409, REASON_CALL_ENDED)
            audit(call, "reset_verification", "allowed")
            rec = call["record"]
            call["state"], call["customer_id"], rec.tier = "unverified", None, "unverified"
            call["pending"], rec.pending, call["handles"] = None, [], {}  # voice_attempts is kept
        return {"state": "unverified"}

    @app.delete("/calls/{call_id}/voiceprint")
    def forget_voiceprint(call_id: str, authorization: str = Header("")):
        worker_call(call_id, authorization)
        with mutate(call_id) as call:
            if not call["customer_id"] or not meets_tier(call["record"].tier, "strong_verified"):
                audit(call, "forget_voiceprint", "refused", REASON_TIER_TOO_LOW)
                raise HTTPException(403, REASON_TIER_TOO_LOW)
            deleted = voiceprints.delete(call["customer_id"])
            audit(call, "forget_voiceprint", "allowed")
        return {"deleted": deleted}

    @app.post("/calls/{call_id}/caller_joined")
    def caller_joined(call_id: str, authorization: str = Header("")):
        # the worker reports the caller is in the room, so the call keeps its line for CALL_MAX_SECONDS, not CALL_TOKEN_TTL
        call = worker_call(call_id, authorization)
        reap()
        first = False
        with mutate(call_id) as c:
            if c["state"] == "ended":
                raise HTTPException(409, "call ended")
            if not c["caller_joined"]:  # repeat reports change nothing and are not audited again
                c["caller_joined"] = first = True
                audit(c, "caller_joined", "allowed")
        if first:
            limiter.mark_joined(call_id)
        return {"joined": True}

    @app.get("/calls/{call_id}/state")
    def state(call_id: str, authorization: str = Header("")):
        call = worker_call(call_id, authorization)
        out = {"state": call["state"]}
        if call["customer_id"]:  # kept after hang-up so the summary can still be saved
            out["customer_id"] = call["customer_id"]
        return out

    def expire_handoff(call):
        """A requested handoff that was never joined lapses after HANDOFF_TIMEOUT. Its hop stays counted. Caller holds the lock."""
        if call["pending_handoff"] and clock() - call["pending_at"] > handoff_timeout:
            audit(call, "handoff", "expired", call["pending_handoff"])
            call["pending_handoff"] = None

    @app.get("/calls/{call_id}/record")
    def record(call_id: str, authorization: str = Header("")):
        call = worker_call(call_id, authorization)
        with lock:
            return call["record"].model_dump()

    @app.post("/calls/{call_id}/handoff")
    def handoff(call_id: str, body: HandoffBody, authorization: str = Header("")):
        call = worker_call(call_id, authorization)
        with mutate(call_id) as call:  # the check and the change are one step, so a refusal changes nothing and the hop count cannot race
            expire_handoff(call)
            if call["pending_handoff"] == body.to:  # a repeat is the same request: no extra hop
                set_outcome("allowed")
                return {"allowed": True}
            reason = pending_refusal(call, body.to) or handoff_refusal(call, call["record"], body.to, hop_limit)
            if reason:
                audit(call, "handoff", "refused", reason)  # the target is model input: never in the row
                raise HTTPException(409 if reason == "handoff pending" else 403, reason)
            call["record"].hops += 1  # counted at the request, so repeated interrupted attempts reach the limit
            call["pending_handoff"], call["pending_at"] = body.to, clock()
            audit(call, "handoff", "allowed", body.to)
        return {"allowed": True}

    @app.post("/calls/{call_id}/joined")
    def joined(call_id: str, body: JoinedBody, authorization: str = Header("")):
        worker_call(call_id, authorization)
        with mutate(call_id) as call:
            expire_handoff(call)
            # an unknown name is never echoed into the row or the answer; none can be pending, so it is always refused
            reason = joined_refusal(call, body.agent if body.agent in specialist_names() | {FRONT_DOOR} else "unknown")
            if reason:
                audit(call, "joined", "refused", reason)
                raise HTTPException(409, reason)
            rec = call["record"]
            rec.active, call["pending_handoff"] = body.agent, None
            rec.intent = "" if body.agent == FRONT_DOOR else get(body.agent).menu
            call["pending"], rec.pending = None, []  # a freeze the previous agent asked for does not follow the call
            audit(call, "joined", "allowed", body.agent)
            return rec.model_dump()

    def run_action(call_id, name, body, authorization):
        worker_call(call_id, authorization)
        with mutate(call_id) as call:
            # the handle map is per call, so another call's handle, a made-up one and the bank's own id all miss
            real = call["handles"].get(body.card)
            card = None if name == "list_cards" else (real or "unknown")  # the audit names a known bank card id, never model input

            def refuse(reason):
                audit(call, name, "refused", reason, card)
                raise HTTPException(403, reason)

            if call["state"] != "verified":  # ended or unverified; checked under the lock so an end cannot land after it
                refuse(f"state is {call['state']}")
            rec = call["record"]
            if reason := action_refusal(rec, name):
                refuse(reason)
            cust = call["customer_id"]
            if name == "list_cards":
                rows = bank.execute("SELECT card_id,kind,last4,status FROM cards WHERE customer_id=? ORDER BY card_id", (cust,)).fetchall()
                handle_of = {v: k for k, v in call["handles"].items()}
                # the last 4 is a keypad factor: it is given only here, after verification, and never stored (rec holds kind and status)
                result = {"cards": [{"card": handle_of[r[0]], "kind": r[1], "last4": r[2], "status": r[3]}
                                    for r in rows if r[0] in handle_of]}
            else:
                if real is None:
                    refuse("unknown card")
                owner = bank.execute("SELECT customer_id FROM cards WHERE card_id=?", (real,)).fetchone()
                if owner is None or owner[0] != cust:  # holds by construction; the second check
                    refuse("card does not belong to caller")
                kind, last4, status = bank.execute("SELECT kind,last4,status FROM cards WHERE card_id=?", (real,)).fetchone()
                pending = call.get("pending")
                if name == "request_freeze" and status == "frozen":
                    refuse("already frozen")  # no read-back, no second allowed freeze in the audit
                if name == "request_freeze":
                    call["pending"] = {"card_id": real, "confirmed_at": None}
                    rec.set_fact("card", f"{kind} card")
                    rec.set_pending(f"freeze {kind} card")
                    result = {"card": body.card, "kind": kind, "last4": last4}
                elif name == "confirm_freeze":
                    if not pending or pending["card_id"] != real:
                        refuse("no pending freeze for this card")
                    pending["confirmed_at"] = time.monotonic()
                    result = {"confirmed": True}
                else:  # freeze_card runs only on a confirmation that worker code recorded, once
                    ok = pending and pending["card_id"] == real and pending["confirmed_at"] is not None \
                        and time.monotonic() - pending["confirmed_at"] <= CONFIRM_TTL
                    if not ok:
                        refuse("not confirmed")
                    call["pending"] = None
                    bank.execute("UPDATE cards SET status='frozen' WHERE card_id=?", (real,))
                    rec.finish_pending(f"freeze {kind} card", f"froze {kind} card")
                    result = {"card": body.card, "status": "frozen"}
            audit(call, name, "allowed", card_id=card)
        return result

    @app.post("/calls/{call_id}/action/list_cards")
    def list_cards(call_id: str, body: ActionBody, authorization: str = Header("")):
        return run_action(call_id, "list_cards", body, authorization)

    @app.post("/calls/{call_id}/action/request_freeze")
    def request_freeze(call_id: str, body: ActionBody, authorization: str = Header("")):
        return run_action(call_id, "request_freeze", body, authorization)

    # worker code calls this after matching the caller's spoken yes; the model has no tool for it
    @app.post("/calls/{call_id}/action/confirm_freeze")
    def confirm_freeze(call_id: str, body: ActionBody, authorization: str = Header("")):
        return run_action(call_id, "confirm_freeze", body, authorization)

    @app.post("/calls/{call_id}/action/freeze_card")
    def freeze_card(call_id: str, body: ActionBody, authorization: str = Header("")):
        return run_action(call_id, "freeze_card", body, authorization)

    def finish(call, action, reason=""):
        with mutate(call["id"]) as c:
            c["state"] = "ended"
            c["pending_handoff"] = c["pending"] = None  # a join after the end is refused; a confirmation never outlives its call
            audit(c, action, "allowed", reason)
        limiter.release(call["id"])  # not reached when the write failed, so the line stays with the call that still exists
        return {"state": "ended"}

    @app.post("/calls/{call_id}/end")
    def end(call_id: str, authorization: str = Header(""), x_keypad_token: str = Header("")):
        # worker token or the browser's keypad token (hang-up) may end a call
        call = get_call(call_id)
        if not token_ok(x_keypad_token, call["keypad_hash"]):
            worker_call(call_id, authorization)
        return finish(call, "end")

    @app.post("/calls/{call_id}/closed")
    def closed(call_id: str, authorization: str = Header("")):
        # the worker reports the call is over, so an abandoned tab cannot hold a line; repeat reports change nothing
        call = worker_call(call_id, authorization)
        with lock:
            if call["state"] == "ended":
                return {"state": "ended"}
            return finish(call, "closed")

    if test_posture:
        @app.post("/test/reset_bank")
        def reset_bank(x_test_reset_token: str = Header("")):
            """Test posture only: the bank back to its seed data and no calls, in one transaction. Audit log and memory untouched."""
            if not hmac.compare_digest(x_test_reset_token.encode(), reset_token.encode()):
                raise HTTPException(403, "forbidden")
            with lock:
                try:
                    with store.tx():
                        for table in ("customers", "cards", "calls"):
                            bank.execute(f"DELETE FROM {table}")
                        _insert_seed(bank)
                except sqlite3.Error:
                    set_outcome("refused", "state unavailable")
                    raise HTTPException(503, "state unavailable") from None
                calls.clear()
                limiter.clear()
                refusals.clear()
                audit({"id": None, "customer_id": None}, "bank reset", "allowed", "test posture")
            return {"reset": True}
    else:
        @app.exception_handler(405)
        async def not_here(request: Request, exc):  # the call page's static mount answers 405 to a POST: here that path is simply absent
            if request.url.path == "/test/reset_bank":
                return JSONResponse({"detail": "Not Found"}, status_code=404)
            return await http_exception_handler(request, exc)

    def redispatch(call_id, resume):
        """Send a new agent. The new token's hash replaces the old one, so a stale worker is fenced out, and what the dead
        worker heard is void: its confirmation, and a handoff it was waiting on. Returns False when no dispatch got through."""
        call = calls.get(call_id)
        if not call or call["state"] == "ended":
            return True
        old = (call["worker_token"], call["worker_hash"])
        try:
            dispatch_call(call_id, resume)
        except Exception:
            with lock:
                try:
                    with mutate(call_id) as c:  # nothing got through: the worker that is still there keeps its token
                        c["worker_token"], c["worker_hash"] = old
                except Exception:
                    pass
                audit(call, "redispatch", "refused", "dispatch failed")
            return False
        with mutate(call_id) as c:
            if c["state"] == "ended":
                return True
            c["dispatches"] += 1
            c["agent_seen"] = c["agent_seen"] or resume
            if c["pending"]:
                c["pending"]["confirmed_at"] = None
            if c["pending_handoff"]:  # its hop stays counted
                audit(c, "handoff", "expired", c["pending_handoff"])
                c["pending_handoff"] = None
            audit(c, "redispatch", "allowed", str(c["dispatches"]))
        return True

    def end_call(call_id, reason):
        if (call := calls.get(call_id)) and call["state"] != "ended":
            finish(call, "end", reason)

    app.state.watcher = AgentWatcher(app.state, lister, redispatch, end_call, clock=clock)

    sdk = os.environ.get("SDK_DIST")
    if sdk and Path(sdk).is_dir():  # before the "/" mount, which would shadow it
        app.mount("/sdk", StaticFiles(directory=sdk))
    web = Path(__file__).resolve().parent.parent / "web"
    if web.is_dir():
        app.mount("/", StaticFiles(directory=web, html=True))
    return app
