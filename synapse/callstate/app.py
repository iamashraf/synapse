import asyncio
import copy
import hashlib
import hmac
import json
import math
import os
import secrets
import sqlite3
import threading
import time
from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Protocol

from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.exception_handlers import http_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException
import aiohttp
from livekit import api
from opentelemetry.sdk.trace import TracerProvider
from pydantic import BaseModel, Field

from synapse.audit.chain import AuditUnavailable, Chain
from synapse.audit.keys import KeyRing
from synapse.audit.row import AuditEvent, SubjectRef
from synapse.bodylimit import BodyLimit
from synapse.callmemory import CallMemory
from synapse.policy.model import CallFacts, Resource
from synapse.policy.routes import CALLSTATE_ROUTES, RouteSpec
from synapse.policy.service import Decider, DecisionGuard, check_alignment, check_routes
from synapse.tls import policies
from synapse.tls.clients import _check, verify_only_context
from .limits import HOST, ORIGIN, CallLimiter, InMemoryCallLimiter, env_list, env_setting
from .store import Store
from .policy import action_refusal
from synapse.specialists import FRONT_DOOR, get, names as specialist_names
from synapse.tracing import make_provider, set_call, set_outcome, trace_requests

MAX_FAILURES = 3
MAX_BODY = 4096  # the largest legitimate body is a verify of about 100 bytes
CONFIRM_TTL = 120  # seconds a confirmed freeze stays usable
INTERNAL_ROUTES = ("/calls/{call_id}/record",)  # piece 16 moves these off the public listener


REFUSED = {"rate_limit": "too many calls", "client_cap": "too many calls", "concurrent_cap": "all lines are busy"}
# a denied decision's reason -> today's status and detail; any other reason answers 403 with the reason itself
HTTP = {"origin": (403, "forbidden"), **{k: (429, v) for k, v in REFUSED.items()}, "bad token": (403, "bad token"),
        "call ended": (409, "call ended"), "already verified": (409, "already verified"), "account locked": (403, "account locked")}


class Dispatcher(Protocol):
    def dispatch(self, agent_name: str, room: str, metadata: str) -> None: ...


LIVEKIT_DEFAULT = "http://127.0.0.1:7880"


class LiveKitDispatcher:
    def __init__(self, key: str, secret: str):
        _check(os.environ.get("LIVEKIT_URL", LIVEKIT_DEFAULT))
        self.key, self.secret = key, secret

    def dispatch(self, agent_name, room, metadata):
        async def go():
            url = os.environ.get("LIVEKIT_URL", LIVEKIT_DEFAULT)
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

        asyncio.run(go())  # called from a threadpool worker, so no running loop here


def _scrypt(pin: str, salt: bytes) -> bytes:
    return hashlib.scrypt(pin.encode(), salt=salt, n=2**14, r=8, p=1)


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


class Reverify(HTTPException):
    """A request carried a new participant's sid: the verification is dropped and the answer says so."""


class VerifyBody(BaseModel):
    customer_id: str = Field(max_length=64)
    pin: str = Field(max_length=64)
    card_last4: str = Field(max_length=16)


class HandoffBody(BaseModel):
    to: str = Field(max_length=40)


class JoinedBody(BaseModel):
    agent: str = Field(max_length=40)


class CallerJoined(BaseModel):
    sid: str = Field(min_length=1, max_length=64)  # the LiveKit participant sid the worker saw


class ActionBody(BaseModel):
    # a per-call handle ("card-1"), checked against the call's own map, never the bank's card id; "" for list_cards
    card: str = Field("", max_length=64)  # wide enough that a probe is audited as an unknown card, not a 422


def call_facts(call: dict) -> CallFacts:
    return CallFacts(call["state"], call["customer_id"], call["pending_handoff"], call["pending"], call["handles"], call["record"])


def token_ok(presented: str, stored_hash: str) -> bool:
    return hmac.compare_digest(hashlib.sha256(presented.encode()).hexdigest(), stored_hash)


def policy_for(app) -> dict:
    """The shared table, minus a MOUNT entry for a mount this app does not have (no SDK_DIST) and the test-posture route when absent."""
    mounts = {f"MOUNT {r.path or '/'}" for r in app.routes if type(r).__name__ == "Mount"}
    posture = "POST /test/reset_bank" in app.state.routes
    return {k: v for k, v in policies.CALLSTATE.items()
            if (not k.startswith("MOUNT ") or k in mounts) and (k != "POST /test/reset_bank" or posture)}


def check_registered(app) -> None:
    """Startup refuses a route with no policy row (or a row with no route), in every mode; names the routes."""
    present = policy_for(app)
    check_routes(app, {k: v for k, v in app.state.routes.items() if k in present or not k.startswith("MOUNT ")})
    check_alignment({k: v for k, v in app.state.routes.items() if k in present}, present)


def create_app(dispatcher: Dispatcher | None = None, audit_path: str | None = None,
               hop_limit: int | None = None, limiter: CallLimiter | None = None,
               clock: Callable[[], float] = time.monotonic,
               tracer_provider: TracerProvider | None = None, state_db: str | None = None, *,
               audit_chain: Chain | None = None, strict_identity: bool = False) -> FastAPI:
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

    key_dir, audit_dir = os.environ.get("AUDIT_KEY_DIR"), os.environ.get("AUDIT_DIR")
    if audit_chain is None and (key_dir or audit_dir):
        for var, v in (("AUDIT_DIR", audit_dir), ("AUDIT_KEY_DIR", key_dir)):
            if not v:
                raise ValueError(f"{var} must be set when the other of AUDIT_DIR and AUDIT_KEY_DIR is")
        try:
            keys = KeyRing(Path(key_dir))
        except (ValueError, OSError):
            raise ValueError("AUDIT_KEY_DIR is missing, empty, unreadable or holds no valid key") from None
        audit_chain = Chain("callstate", Path(audit_dir), keys)
        try:
            audit_chain.open()  # refuses a second writer of the directory
        except (AuditUnavailable, OSError):
            raise ValueError("AUDIT_DIR cannot be locked or opened (another writer, or no write access)") from None
    decider = Decider("callstate", chain=audit_chain, strict_identity=strict_identity)

    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    app.state.decider, app.state.chain = decider, audit_chain  # exposed for tests
    routes = {**CALLSTATE_ROUTES, **({"POST /test/reset_bank": RouteSpec("test.reset_bank", frozenset({"internal"}), static=True)} if test_posture else {})}
    app.state.routes = routes  # the shared table plus the posture route only while it exists
    app.add_middleware(DecisionGuard, starlette_app=app, routes=routes, decider=decider)
    app.add_middleware(BodyLimit, limit=MAX_BODY)
    if provider := tracer_provider or make_provider("callstate"):
        trace_requests(app, "callstate", provider)

    @app.exception_handler(RequestValidationError)
    def invalid(request, exc):  # fixed text: a 422 never echoes the caller's or the model's input
        set_outcome("refused", "invalid request")
        return JSONResponse({"detail": "invalid request"}, status_code=422)

    @app.exception_handler(Reverify)
    def reverify(request, exc):
        return JSONResponse({"detail": "reverify", "reverify": True}, status_code=409)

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
    calls: dict[str, dict] = store.load_calls()  # a cache of the store; the store is the record
    for c in calls.values():  # a handoff that was waiting gets a fresh window: the old clock reading died with the process
        c["pending_at"] = clock()
    deferred: list[dict] | None = None  # audit rows held until the write that they describe has committed
    app.state.bank, app.state.calls, app.state.lock = bank, calls, lock  # exposed for tests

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
            f.writelines(json.dumps(r) + "\n" for r in rows if isinstance(r, dict))
        for r in rows:  # chain rows held with the legacy ones; the act is committed, so a failed write degrades the chain and raises nothing
            if not isinstance(r, dict) and audit_chain is not None:
                try:
                    audit_chain.write(r)
                except Exception as e:
                    decider._degrade(e)

    def system(call, action, reason):
        """A chain row for a change no request made (a lapse). Held with the legacy rows until the write it describes commits."""
        row = AuditEvent(kind="system", action=action, decision="ok", rule_id="P-SYS", reason=reason,
                         subject=SubjectRef(listener="internal"), call_id=call["id"], customer=call["customer_id"])
        deferred.append(row) if deferred is not None else write_rows([row])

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
                return None
            refusals.pop(key, None)
            refusals[key] = [now, 0]
            carried = entry[1] if entry else 0
            audit({"id": None, "customer_id": None}, "create_call", "refused", reason, suppressed=carried)
            return carried  # the chain row carries the same count; None above means it is folded and gets no row

    def get_call(call_id):
        call = calls.get(call_id)
        if not call:
            raise HTTPException(404)
        return call

    def worker_call(call_id, authorization):
        call = get_call(call_id)
        if not worker_token_ok(call, authorization):
            raise HTTPException(403, "bad token")
        return call

    def worker_token_ok(call, authorization):
        scheme, _, tok = (authorization or "").partition(" ")
        return scheme == "Bearer" and 1 <= len(tok) <= 256 and token_ok(tok, call["worker_hash"])

    def subject_of(request, audience, call_id=None):
        # audience: "caller" when the keypad token matched, "capability" when the worker token matched, None otherwise.
        # Task E swaps in per-audience credentials; until then these two checks are the authentication.
        s = decider.subject(request, audience=audience, bound_call=call_id if audience else None)
        # lenient mode with no peer is a test client: on the public listener the only identity is the browser
        return replace(s, identity="browser") if s.identity is None and s.listener == "public" else s

    def deny(d, authed=True, headers=None):
        """Raise today's refusal for a denied decision. A request with no valid credential always answers "bad token"."""
        status, detail = HTTP.get(d.reason, (403, d.reason)) if authed else (403, "bad token")
        raise HTTPException(status, detail, headers=headers)

    def worker_subject(request, call_id, authorization, action):
        """The worker's subject; a request with no valid worker token is decided (and audited) here, outside any lock."""
        call = get_call(call_id)
        # audience: "capability" when the worker token matched, None otherwise (Task E swaps in per-audience credentials)
        subject = subject_of(request, "capability" if worker_token_ok(call, authorization) else None, call_id)
        if subject.audience is None:
            deny(decider.decide(request, subject, action, Resource("call", call_id), decider.ctx(), call_id=call_id,
                                customer=call["customer_id"]), authed=False)
        return subject

    @contextmanager
    def recorded(request, subject, action, call_id, customer, resource_ref=None):
        """The outcome row for an allowed state-changing decision: ok when the act returns, error when it raises.
        The act sets `armed.on` once its decision allowed; a refusal before that writes no outcome."""
        armed = type("Armed", (), {"on": False})()
        try:
            yield armed
        except Exception as e:
            if armed.on and decider.actions[action].state_changing:
                decider.outcome(request, subject, action, ok=False, reason=getattr(e, "detail", ""), call_id=call_id, customer=customer,
                                resource_ref=resource_ref)
            raise
        if armed.on and decider.actions[action].state_changing:
            decider.outcome(request, subject, action, ok=True, call_id=call_id, customer=customer, resource_ref=resource_ref)

    def worker_gate(action, lapse=False):
        """A dependency: authenticate the worker, decide `action` on the call's facts, and record the outcome of the route
        around the handler. The handler's body is untouched. `lapse` first ends a call nobody joined in time."""
        def gate(call_id: str, request: Request, authorization: str = Header("")):
            subject = worker_subject(request, call_id, authorization, action)
            call = calls[call_id]
            if lapse:
                reap()
            customer = call["customer_id"]
            with recorded(request, subject, action, call_id, customer) as armed:
                with lock:
                    d = decider.decide(request, subject, action, Resource("call", call_id), decider.ctx(call_facts(call)),
                                       call_id=call_id, customer=customer)
                if not d.allow:
                    deny(d)
                armed.on = True
                yield
        return Depends(gate)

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

    def drop_verification(call, sid):
        """Another participant took the caller's identity: what the first one proved is not theirs. The verify failure
        counters stay as they are, so a rejoin cannot clear a lock. Caller persists `call`, then audits."""
        call["caller_sid"] = sid
        call.update(state="unverified", customer_id=None, handles={}, pending=None, pending_handoff=None, pending_at=0.0)
        call["record"].tier = "unverified"

    def check_caller(call, sid, read=False):
        """Worker requests carry the caller's current participant sid. Call it first in a `mutate` block: a change made
        here is kept when it refuses. A read with another sid is refused and changes nothing: only a report or a mutating
        request binds a new participant."""
        if call.get("caller_sid") is None:
            audit(call, "caller_check", "refused", "caller not joined")
            raise HTTPException(409, "caller not joined")
        if not sid or len(sid) > 64 or not sid.isprintable():  # the same bound as the body sid
            audit(call, "caller_check", "refused", "caller sid required")
            raise HTTPException(403, "caller sid required")
        if sid != call["caller_sid"]:
            if read:
                raise HTTPException(403, "caller sid mismatch")
            drop_verification(call, sid)
            audit(call, "caller_rejoined", "allowed", "new participant; verification dropped")
            raise Reverify(409, "reverify")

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
        origin_ok = request.headers.get("origin") in allowed_origins
        cid, refusal = None, None
        if origin_ok:  # the limiter is asked only for a call the origin check let through
            cid = secrets.token_hex(16)
            while cid in calls:  # never overwrite a live call
                cid = secrets.token_hex(16)
            reap()
            # the peer address only: nothing trusted sits in front, so X-Forwarded-For would be caller-controlled
            refusal = limiter.admit(client, clock(), cid)
        subject = subject_of(request, None)
        res = Resource("call", attrs={"origin_ok": origin_ok, "admit_refusal": refusal.reason if refusal else None})
        d = None
        try:
            d = decider.decide(request, subject, "call.create", res, decider.ctx(), call_id=cid,
                               on_deny=lambda denied: audit_refusal(client, denied.reason))
            if not d.allow:  # before any call, token or dispatch exists
                headers = None
                if refusal:
                    retry = str(max(1, math.ceil(min(refusal.retry_after, window))))  # a call-cap wait can be up to CALL_MAX_SECONDS; callers retry sooner
                    headers = {"Retry-After": retry}
                deny(d, headers=headers)
            out = start_call(cid)
        except Exception as e:
            if origin_ok and refusal is None:
                limiter.release(cid)
            if d is not None and d.allow:
                decider.outcome(request, subject, "call.create", ok=False, reason=getattr(e, "detail", ""), call_id=cid)
            raise
        decider.outcome(request, subject, "call.create", ok=True, call_id=cid)
        return out

    def start_call(cid):
        keypad_token, worker_token = secrets.token_urlsafe(24), secrets.token_urlsafe(24)
        # the plain tokens live in this process's dict only; the store keeps their hashes
        call = {"id": cid, "room": f"call-{cid}", "state": "unverified", "customer_id": None,
                "keypad_token": keypad_token, "worker_token": worker_token,
                "keypad_hash": hashlib.sha256(keypad_token.encode()).hexdigest(),
                "worker_hash": hashlib.sha256(worker_token.encode()).hexdigest(),
                "record": CallMemory(), "pending": None, "pending_handoff": None, "pending_at": 0.0,
                "handles": {},  # "card-1" -> bank card id, this call only
                "dispatches": 1, "agent_seen": False, "caller_seen": False, "created_at": time.time()}
        meta = json.dumps({"call_id": cid, "worker_token": call["worker_token"]})
        try:
            dispatcher.dispatch("agent", call["room"], meta)
        except Exception:
            raise HTTPException(502, "dispatch failed")  # call never registered, so nothing usable
        try:
            with lock, store.tx():
                store.save_call(call)
        except sqlite3.Error:
            raise HTTPException(503, "state unavailable") from None
        calls[cid] = call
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
        return {"call_id": cid, "room": call["room"], "token": jwt, "keypad_token": call["keypad_token"],
                "livekit": lk}

    @app.post("/calls/{call_id}/verify")
    def verify(call_id: str, body: VerifyBody, request: Request, x_keypad_token: str = Header("")):
        call = get_call(call_id)
        reap()
        # shortcut: per-call bearer tokens, not signed tickets; they cross plain HTTP on loopback until SYNAPSE_REQUIRE_TLS=1 at the cutover
        audience = "caller" if token_ok(x_keypad_token, call["keypad_hash"]) else None
        subject = subject_of(request, audience, call_id)
        if audience is None:  # decided outside the lock: a flood of bad tokens never holds it
            d = decider.decide(request, subject, "call.verify", Resource("call", call_id), decider.ctx(), call_id=call_id)
            deny(d, authed=False)
        allowed = False
        try:
            with mutate(call_id) as call:  # end and closed take the lock too, so the state cannot change between this check and the assignment below
                if call["state"] != "ended" and call.get("caller_sid") is None:  # no recorded participant to bind the verification to: a later joiner would count as the first
                    audit(call, "verify", "refused", "caller not joined")
                    raise HTTPException(409, "caller not joined")
                row = bank.execute("SELECT salt,pin_hash,failures FROM customers WHERE id=?",
                                   (body.customer_id,)).fetchone()
                known = body.customer_id if row else None  # an unknown id is probe text: never in a row
                res = Resource("call", call_id, owner=call["customer_id"], attrs={
                    "customer_id": body.customer_id, "locked": row is not None and row[2] >= MAX_FAILURES})
                d = decider.decide(request, subject, "call.verify", res, decider.ctx(call_facts(call)),
                                   call_id=call_id, customer=known)
                if not d.allow:
                    if d.reason == "already verified":
                        # no PIN check is made, so nothing counts toward a lockout; the record and handles stay the first customer's
                        audit(call, "verify", "refused", "already verified")
                    elif d.reason == "account locked":
                        audit({**call, "customer_id": None}, "verify", "refused", "account locked")
                    deny(d)
                allowed = True

                def bad_credentials():
                    audit(call, "verify", "refused", "bad credentials")
                    decider.outcome(request, subject, "call.verify", ok=False, reason="bad credentials", call_id=call_id, customer=known)
                    raise HTTPException(401, "verification failed")

                if row is None:
                    # unknown account: same answer as a wrong PIN, nothing to count against
                    bad_credentials()
                salt, pin_hash, _ = row
                ok = hmac.compare_digest(_scrypt(body.pin, salt), pin_hash)
                ok &= bank.execute("SELECT 1 FROM cards WHERE customer_id=? AND last4=?",
                                   (body.customer_id, body.card_last4)).fetchone() is not None
                if not ok:
                    bank.execute("UPDATE customers SET failures=failures+1 WHERE id=?", (body.customer_id,))
                    bad_credentials()
                bank.execute("UPDATE customers SET failures=0 WHERE id=?", (body.customer_id,))
                call["state"], call["customer_id"] = "verified", body.customer_id
                call["record"].tier = "strong_verified"  # the keypad checked three factors
                ids = [r[0] for r in bank.execute("SELECT card_id FROM cards WHERE customer_id=? ORDER BY card_id", (body.customer_id,))]
                call["handles"] = {f"card-{i}": card_id for i, card_id in enumerate(ids, 1)}
                audit(call, "verify", "allowed")
        except HTTPException as e:
            if allowed and e.status_code == 503:  # the commit failed after the attempt row
                decider.outcome(request, subject, "call.verify", ok=False, reason="state unavailable", call_id=call_id, customer=known)
            raise
        decider.outcome(request, subject, "call.verify", ok=True, call_id=call_id, customer=body.customer_id)
        return {"state": "verified"}

    @app.post("/calls/{call_id}/caller_joined")
    def caller_joined(call_id: str, body: CallerJoined, _gate=worker_gate("call.caller_joined", lapse=True)):
        # the worker reports the caller is in the room, so the call keeps its line for CALL_MAX_SECONDS, not CALL_TOKEN_TTL
        call = get_call(call_id)  # the worker is authenticated and the decision made by the gate
        reap()
        with lock:
            if call["state"] == "ended":
                raise HTTPException(409, "call ended")
            old = call.get("caller_sid")
            if old == body.sid:  # repeat reports change nothing and are not audited again
                return {"joined": True}
            work = copy.deepcopy(call)
            work["caller_sid"] = body.sid
            if old is not None:
                drop_verification(work, body.sid)
            try:  # durable before it takes effect: a restart must not bring the old verification back
                with store.tx():
                    store.save_call(work)
            except sqlite3.Error:
                raise HTTPException(503, "state unavailable") from None
            call.update(work)
            if old is not None:
                audit(call, "caller_rejoined", "allowed", "new participant; verification dropped")
                return {"joined": True, "reverify": True}
            if not call.get("caller_joined"):
                call["caller_joined"] = True
                limiter.mark_joined(call_id)
                audit(call, "caller_joined", "allowed")
        return {"joined": True}

    @app.get("/calls/{call_id}/state")
    def state(call_id: str, x_caller_sid: str = Header(""), _gate=worker_gate("call.read_state")):
        with mutate(call_id) as call:  # memory and knowledge forward the worker's sid, so a thief's request cannot read "verified"
            check_caller(call, x_caller_sid, read=True)
            out = {"state": call["state"]}
            if call["customer_id"]:  # kept after hang-up so the summary can still be saved
                out["customer_id"] = call["customer_id"]
            return out

    def expire_handoff(call):
        """A requested handoff that was never joined lapses after HANDOFF_TIMEOUT. Its hop stays counted. Caller holds the lock."""
        if call["pending_handoff"] and clock() - call["pending_at"] > handoff_timeout:
            audit(call, "handoff", "expired", call["pending_handoff"])
            system(call, "call.handoff", "expired")
            call["pending_handoff"] = None

    @app.get("/calls/{call_id}/record")
    def record(call_id: str, x_caller_sid: str = Header(""), _gate=worker_gate("call.read_record")):
        with mutate(call_id) as call:
            check_caller(call, x_caller_sid, read=True)
            return call["record"].model_dump()

    @app.post("/calls/{call_id}/handoff")
    def handoff(call_id: str, body: HandoffBody, request: Request, authorization: str = Header(""), x_caller_sid: str = Header("")):
        subject = worker_subject(request, call_id, authorization, "call.handoff")
        customer = calls[call_id]["customer_id"]
        # the slug of a known agent only: the body is model input and never goes into a row
        ref = f"agent:{body.to}" if body.to in specialist_names() | {FRONT_DOOR} else None
        with recorded(request, subject, "call.handoff", call_id, customer, ref) as armed, \
                mutate(call_id) as call:  # the check and the change are one step, so a refusal changes nothing and the hop count cannot race
            check_caller(call, x_caller_sid)
            expire_handoff(call)
            d = decider.decide(request, subject, "call.handoff", Resource("call", call_id, attrs={"to": body.to}),
                               decider.ctx(call_facts(call), hop_limit=hop_limit), call_id=call_id, customer=customer, resource_ref=ref)
            if not d.allow:
                audit(call, "handoff", "refused", d.reason)  # the target is model input: never in the row
                raise HTTPException(409 if d.reason == "handoff pending" else 403, d.reason)
            armed.on = True
            if call["pending_handoff"] == body.to:  # a repeat is the same request: no extra hop
                set_outcome("allowed")
                return {"allowed": True}
            call["record"].hops += 1  # counted at the request, so repeated interrupted attempts reach the limit
            call["pending_handoff"], call["pending_at"] = body.to, clock()
            audit(call, "handoff", "allowed", body.to)
        return {"allowed": True}

    @app.post("/calls/{call_id}/joined")
    def joined(call_id: str, body: JoinedBody, request: Request, authorization: str = Header(""), x_caller_sid: str = Header("")):
        subject = worker_subject(request, call_id, authorization, "call.joined")
        customer = calls[call_id]["customer_id"]
        # an unknown name is never echoed into the row or the answer; none can be pending, so it is always refused
        ref = f"agent:{body.agent}" if body.agent in specialist_names() | {FRONT_DOOR} else None
        with recorded(request, subject, "call.joined", call_id, customer, ref) as armed, mutate(call_id) as call:
            check_caller(call, x_caller_sid)
            expire_handoff(call)
            d = decider.decide(request, subject, "call.joined", Resource("call", call_id, attrs={"agent": body.agent}),
                               decider.ctx(call_facts(call)), call_id=call_id, customer=customer,
                               resource_ref=ref)
            if not d.allow:
                audit(call, "joined", "refused", d.reason)
                raise HTTPException(409, d.reason)
            armed.on = True
            rec = call["record"]
            rec.active, call["pending_handoff"] = body.agent, None
            rec.intent = "" if body.agent == FRONT_DOOR else get(body.agent).menu
            call["pending"], rec.pending = None, []  # a freeze the previous agent asked for does not follow the call
            audit(call, "joined", "allowed", body.agent)
            return rec.model_dump()

    def run_action(call_id, name, body, authorization, request, caller_sid):
        action = "bank." + name
        subject = worker_subject(request, call_id, authorization, action)
        customer = calls[call_id]["customer_id"]
        # the call's own handle names the card in a row; a made-up one or another call's is "unknown card", never the typed text
        ref = None if name == "list_cards" else (body.card if body.card in calls[call_id]["handles"] else "unknown card")
        with recorded(request, subject, action, call_id, customer, ref) as armed, mutate(call_id) as call:
            check_caller(call, caller_sid)
            # the handle map is per call, so another call's handle, a made-up one and the bank's own id all miss
            real = call["handles"].get(body.card)
            card = None if name == "list_cards" else (real or "unknown")  # the audit names a known bank card id, never model input

            def refuse(reason):
                audit(call, name, "refused", reason, card)
                raise HTTPException(403, reason)

            cust = call["customer_id"]
            owner = bank.execute("SELECT customer_id FROM cards WHERE card_id=?", (real,)).fetchone() if real else None
            res = Resource("call", call_id, attrs={"name": name, "card_real": real, "card_owner": owner[0] if owner else None})
            # one decision, checked under the lock so an end cannot land after it; its attempt row precedes any bank write
            d = decider.decide(request, subject, action, res, decider.ctx(call_facts(call), confirm_ttl=CONFIRM_TTL),
                               call_id=call_id, customer=customer, resource_ref=ref)
            if not d.allow:
                refuse(d.reason)
            armed.on = True
            rec = call["record"]
            if name == "list_cards":
                rows = bank.execute("SELECT card_id,kind,last4,status FROM cards WHERE customer_id=? ORDER BY card_id", (cust,)).fetchall()
                handle_of = {v: k for k, v in call["handles"].items()}
                # the last 4 is a keypad factor: it is given only here, after verification, and never stored (rec holds kind and status)
                result = {"cards": [{"card": handle_of[r[0]], "kind": r[1], "last4": r[2], "status": r[3]}
                                    for r in rows if r[0] in handle_of]}
            else:
                kind, last4, status = bank.execute("SELECT kind,last4,status FROM cards WHERE card_id=?", (real,)).fetchone()
                if name == "request_freeze" and status == "frozen":
                    refuse("already frozen")  # no read-back, no second allowed freeze in the audit
                if name == "request_freeze":
                    call["pending"] = {"card_id": real, "confirmed_at": None}
                    rec.set_fact("card", f"{kind} card")
                    rec.set_pending(f"freeze {kind} card")
                    result = {"card": body.card, "kind": kind, "last4": last4}
                elif name == "confirm_freeze":
                    call["pending"]["confirmed_at"] = time.monotonic()
                    result = {"confirmed": True}
                else:  # freeze_card runs only on a confirmation that worker code recorded, once (P7a checked it)
                    call["pending"] = None
                    bank.execute("UPDATE cards SET status='frozen' WHERE card_id=?", (real,))
                    rec.finish_pending(f"freeze {kind} card", f"froze {kind} card")
                    result = {"card": body.card, "status": "frozen"}
            audit(call, name, "allowed", card_id=card)
        return result

    @app.post("/calls/{call_id}/action/list_cards")
    def list_cards(call_id: str, body: ActionBody, request: Request, authorization: str = Header(""), x_caller_sid: str = Header("")):
        return run_action(call_id, "list_cards", body, authorization, request, x_caller_sid)

    @app.post("/calls/{call_id}/action/request_freeze")
    def request_freeze(call_id: str, body: ActionBody, request: Request, authorization: str = Header(""), x_caller_sid: str = Header("")):
        return run_action(call_id, "request_freeze", body, authorization, request, x_caller_sid)

    # worker code calls this after matching the caller's spoken yes; the model has no tool for it
    @app.post("/calls/{call_id}/action/confirm_freeze")
    def confirm_freeze(call_id: str, body: ActionBody, request: Request, authorization: str = Header(""), x_caller_sid: str = Header("")):
        return run_action(call_id, "confirm_freeze", body, authorization, request, x_caller_sid)

    @app.post("/calls/{call_id}/action/freeze_card")
    def freeze_card(call_id: str, body: ActionBody, request: Request, authorization: str = Header(""), x_caller_sid: str = Header("")):
        return run_action(call_id, "freeze_card", body, authorization, request, x_caller_sid)

    def finish(call, action):
        with mutate(call["id"]) as c:
            c["state"] = "ended"
            c["pending_handoff"] = c["pending"] = None  # a join after the end is refused; a confirmation never outlives its call
            audit(c, action, "allowed")
            if action == "expired":
                system(c, "call.end", "expired")
        limiter.release(call["id"])  # not reached when the write failed, so the line stays with the call that still exists
        return {"state": "ended"}

    @app.post("/calls/{call_id}/end")
    def end(call_id: str, request: Request, authorization: str = Header(""), x_keypad_token: str = Header("")):
        # worker token or the browser's keypad token (hang-up) may end a call
        call = get_call(call_id)
        audience = "caller" if token_ok(x_keypad_token, call["keypad_hash"]) else \
            "capability" if worker_token_ok(call, authorization) else None
        subject = subject_of(request, audience, call_id)
        d = decider.decide(request, subject, "call.end", Resource("call", call_id), decider.ctx(), call_id=call_id,
                           customer=call["customer_id"])
        if not d.allow:
            deny(d, authed=audience is not None)
        try:
            out = finish(call, "end")
        except Exception as e:
            decider.outcome(request, subject, "call.end", ok=False, reason=getattr(e, "detail", ""), call_id=call_id,
                            customer=call["customer_id"])
            raise
        decider.outcome(request, subject, "call.end", ok=True, call_id=call_id, customer=call["customer_id"])
        return out

    @app.post("/calls/{call_id}/closed")
    def closed(call_id: str, _gate=worker_gate("call.closed")):
        # the worker reports the call is over, so an abandoned tab cannot hold a line; repeat reports change nothing
        call = get_call(call_id)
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
                audit({"id": None, "customer_id": None}, "bank reset", "allowed", "ok")
            return {"reset": True}
    else:
        @app.exception_handler(405)
        async def not_here(request: Request, exc):  # the call page's static mount answers 405 to a POST: here that path is simply absent
            if request.url.path == "/test/reset_bank":
                return await http_exception_handler(request, StarletteHTTPException(404))  # the framework's own 404 body: no reason text of ours
            return await http_exception_handler(request, exc)

    sdk = os.environ.get("SDK_DIST")
    if sdk and Path(sdk).is_dir():  # before the "/" mount, which would shadow it
        app.mount("/sdk", StaticFiles(directory=sdk))
    web = Path(__file__).resolve().parent.parent / "web"
    if web.is_dir():
        app.mount("/", StaticFiles(directory=web, html=True))
    check_registered(app)
    return app
