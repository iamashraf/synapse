import asyncio
import hashlib
import hmac
import json
import math
import os
import secrets
import sqlite3
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Protocol

from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from livekit import api
from opentelemetry.sdk.trace import TracerProvider
from pydantic import BaseModel, Field

from synapse.bodylimit import BodyLimit
from .limits import HOST, ORIGIN, CallLimiter, InMemoryCallLimiter, env_list, env_setting
from synapse.tracing import make_provider, set_call, set_outcome, trace_requests

TARGETS = {"lost_card", "balance", "dispute", "loans"}
MAX_FAILURES = 3
MAX_BODY = 4096  # the largest legitimate body is a verify of about 100 bytes
CONFIRM_TTL = 120  # seconds a confirmed freeze stays usable


REFUSED = {"rate_limit": "too many calls", "client_cap": "too many calls", "concurrent_cap": "all lines are busy"}


class Dispatcher(Protocol):
    def dispatch(self, agent_name: str, room: str, metadata: str) -> None: ...


class LiveKitDispatcher:
    def __init__(self, key: str, secret: str):
        self.key, self.secret = key, secret

    def dispatch(self, agent_name, room, metadata):
        async def go():
            lk = api.LiveKitAPI(
                os.environ.get("LIVEKIT_URL", "http://127.0.0.1:7880"),
                self.key,
                self.secret,
            )
            try:
                await lk.agent_dispatch.create_dispatch(
                    api.CreateAgentDispatchRequest(agent_name=agent_name, room=room, metadata=metadata)
                )
            finally:
                await lk.aclose()

        asyncio.run(go())  # called from a threadpool worker, so no running loop here


def _scrypt(pin: str, salt: bytes) -> bytes:
    return hashlib.scrypt(pin.encode(), salt=salt, n=2**14, r=8, p=1)


def _seed(db: sqlite3.Connection):
    db.executescript(
        """CREATE TABLE customers(id TEXT PRIMARY KEY, salt BLOB, pin_hash BLOB, failures INT DEFAULT 0);
           CREATE TABLE cards(card_id TEXT PRIMARY KEY, customer_id TEXT, last4 TEXT, kind TEXT, status TEXT);"""
    )
    for cid, pin in [("C1001", "4821"), ("C1002", "7305")]:
        salt = secrets.token_bytes(16)
        db.execute("INSERT INTO customers(id,salt,pin_hash) VALUES(?,?,?)", (cid, salt, _scrypt(pin, salt)))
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


class HandoffBody(BaseModel):
    to: str = Field(max_length=64)


class ActionBody(BaseModel):
    card_id: str = Field(max_length=64)


def create_app(dispatcher: Dispatcher | None = None, audit_path: str | None = None,
               handoff_timeout: float | None = None, limiter: CallLimiter | None = None,
               clock: Callable[[], float] = time.monotonic,
               tracer_provider: TracerProvider | None = None) -> FastAPI:
    lk_key, lk_secret = os.environ.get("LIVEKIT_API_KEY"), os.environ.get("LIVEKIT_API_SECRET")
    if not lk_key or not lk_secret:
        raise ValueError("LIVEKIT_API_KEY and LIVEKIT_API_SECRET must be set")
    if len(lk_secret) < 32:
        raise ValueError("LIVEKIT_API_SECRET must be at least 32 characters")
    dispatcher = dispatcher or LiveKitDispatcher(lk_key, lk_secret)
    audit_path = Path(audit_path or os.environ.get("AUDIT_LOG", "results/audit.jsonl"))
    audit_path.parent.mkdir(parents=True, exist_ok=True)
    if handoff_timeout is None:
        handoff_timeout = float(os.environ.get("HANDOFF_TIMEOUT", "10"))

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
    allowed_origins = set(env_list("CALL_ALLOWED_ORIGINS", [f"http://{n}:{port}" for n in names], ORIGIN))
    allowed_hosts = {h.lower() for h in env_list("CALL_ALLOWED_HOSTS", [f"{n}:{port}" for n in names] + [f"[::1]:{port}"], HOST)}
    limiter = limiter or InMemoryCallLimiter(rate, window, cap, max_seconds, max_clients, per_client, token_ttl)

    app = FastAPI()
    app.add_middleware(BodyLimit, limit=MAX_BODY)
    if provider := tracer_provider or make_provider("callstate"):
        trace_requests(app, "callstate", provider)

    @app.middleware("http")
    async def only_known_hosts(request: Request, call_next):
        # stops DNS rebinding: a rebound name reaches this service with its own Host. Starlette's TrustedHostMiddleware
        # drops the port before comparing, so it cannot check the port; this compares the whole header.
        if request.headers.get("host", "").lower() not in allowed_hosts:
            return JSONResponse({"detail": "forbidden"}, status_code=403)
        return await call_next(request)

    lock = threading.RLock()
    bank = sqlite3.connect(":memory:", check_same_thread=False)
    _seed(bank)
    calls: dict[str, dict] = {}
    app.state.bank, app.state.calls, app.state.lock = bank, calls, lock  # exposed for tests

    def audit(call, action, outcome, reason="", card_id=None, suppressed=0):
        set_outcome(outcome, reason)
        row = {"ts": datetime.now(timezone.utc).isoformat(timespec="seconds"), "call_id": call["id"],
               "customer_id": call["customer_id"], "action": action, "outcome": outcome, "reason": reason}
        if card_id is not None:  # the bank's internal card id, never a card number
            row["card_id"] = card_id
        if suppressed:  # refusals folded into this row since the last one for the same client and reason
            row["suppressed"] = suppressed
        with lock, audit_path.open("a") as f:
            f.write(json.dumps(row) + "\n")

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
        if scheme != "Bearer" or not 1 <= len(tok) <= 256 or not hmac.compare_digest(tok.encode(), call["worker_token"].encode()):
            raise HTTPException(403, "bad token")
        return call

    def reap():
        """End the calls nobody joined within the room token's life; their line is already free, and a late join must not use them."""
        for cid in limiter.take_lapsed(clock()):
            if (call := calls.get(cid)) and call["state"] != "ended":
                finish(call, "expired")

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
            return start_call(cid)
        except Exception:
            limiter.release(cid)
            raise

    def start_call(cid):
        call = {"id": cid, "room": f"call-{cid}", "state": "unverified", "customer_id": None,
                "keypad_token": secrets.token_urlsafe(24), "worker_token": secrets.token_urlsafe(24),
                "handoff": None}
        meta = json.dumps({"call_id": cid, "worker_token": call["worker_token"]})
        try:
            dispatcher.dispatch("front_door", call["room"], meta)
        except Exception:
            raise HTTPException(502, "dispatch failed")  # call never registered, so nothing usable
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
    def verify(call_id: str, body: VerifyBody, x_keypad_token: str = Header("")):
        call = get_call(call_id)
        reap()
        # shortcut: per-call bearer tokens over plain HTTP on loopback, not HTTPS or signed tickets; upgrade before leaving localhost
        if not hmac.compare_digest(x_keypad_token.encode(), call["keypad_token"].encode()):
            raise HTTPException(403, "bad token")
        with lock:  # end and closed take this lock too, so the state cannot change between this check and the assignment below
            if call["state"] == "ended":
                raise HTTPException(409, "call ended")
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
            bank.execute("UPDATE customers SET failures=0 WHERE id=?", (body.customer_id,))
            call["state"], call["customer_id"] = "verified", body.customer_id
            audit(call, "verify", "allowed")
        return {"state": "verified"}

    @app.post("/calls/{call_id}/caller_joined")
    def caller_joined(call_id: str, authorization: str = Header("")):
        # the worker reports the caller is in the room, so the call keeps its line for CALL_MAX_SECONDS, not CALL_TOKEN_TTL
        call = worker_call(call_id, authorization)
        reap()
        with lock:
            if call["state"] == "ended":
                raise HTTPException(409, "call ended")
            if not call.get("caller_joined"):  # repeat reports change nothing and are not audited again
                call["caller_joined"] = True
                limiter.mark_joined(call_id)
                audit(call, "caller_joined", "allowed")
        return {"joined": True}

    @app.get("/calls/{call_id}/state")
    def state(call_id: str, authorization: str = Header("")):
        call = worker_call(call_id, authorization)
        out = {"state": call["state"]}
        if call["customer_id"]:  # kept after hang-up so the summary can still be saved
            out["customer_id"] = call["customer_id"]
        return out

    @app.post("/calls/{call_id}/handoff")
    def handoff(call_id: str, body: HandoffBody, authorization: str = Header("")):
        call = worker_call(call_id, authorization)
        if body.to not in TARGETS:
            raise HTTPException(422, "unknown target")
        meta = json.dumps({"call_id": call_id, "worker_token": call["worker_token"]})
        try:
            dispatcher.dispatch(body.to, call["room"], meta)
        except Exception:
            call["handoff"] = {"to": body.to, "t0": time.monotonic(), "joined": False, "failed": True}
            audit(call, "handoff", "refused", f"dispatch failed: {body.to}")
            raise HTTPException(502, "dispatch failed")
        call["handoff"] = {"to": body.to, "t0": time.monotonic(), "joined": False, "failed": False}
        audit(call, "handoff", "allowed", body.to)
        return {"dispatched": True}

    @app.post("/calls/{call_id}/joined")
    def joined(call_id: str, authorization: str = Header("")):
        call = worker_call(call_id, authorization)
        if not call["handoff"]:
            raise HTTPException(409, "no handoff pending")
        call["handoff"]["joined"] = True
        audit(call, "joined", "allowed", call["handoff"]["to"])
        return {"joined": True}

    @app.get("/calls/{call_id}/handoff")
    def handoff_status(call_id: str, authorization: str = Header("")):
        h = worker_call(call_id, authorization)["handoff"]
        if not h:
            raise HTTPException(404, "no handoff")
        if h["joined"]:
            status = "joined"
        elif h["failed"] or time.monotonic() - h["t0"] > handoff_timeout:
            status = "failed"
        else:
            status = "pending"
        return {"status": status, "to": h["to"]}

    def run_action(call_id, name, body, authorization):
        call = worker_call(call_id, authorization)
        card = None  # list_cards' card_id is unused; the others log a known bank card id, else "unknown" (model input)
        if name != "list_cards":
            with lock:
                known = bank.execute("SELECT 1 FROM cards WHERE card_id=?", (body.card_id,)).fetchone()
            card = body.card_id if known else "unknown"

        def refuse(reason):
            audit(call, name, "refused", reason, card)
            raise HTTPException(403, reason)

        with lock:
            if call["state"] != "verified":  # ended or unverified; checked under the lock so an end cannot land after it
                refuse(f"state is {call['state']}")
            cust = call["customer_id"]
            if name == "list_cards":
                rows = bank.execute("SELECT card_id,kind,status FROM cards WHERE customer_id=?", (cust,)).fetchall()
                result = {"cards": [{"card_id": r[0], "kind": r[1], "status": r[2]} for r in rows]}
            else:
                owner = bank.execute("SELECT customer_id FROM cards WHERE card_id=?", (body.card_id,)).fetchone()
                if owner is None or owner[0] != cust:
                    refuse("card does not belong to caller")
                kind = bank.execute("SELECT kind,last4 FROM cards WHERE card_id=?", (body.card_id,)).fetchone()
                pending = call.get("pending")
                if name == "request_freeze":
                    call["pending"] = {"card_id": body.card_id, "confirmed_at": None}
                    result = {"card_id": body.card_id, "kind": kind[0], "last4": kind[1]}
                elif name == "confirm_freeze":
                    if not pending or pending["card_id"] != body.card_id:
                        refuse("no pending freeze for this card")
                    pending["confirmed_at"] = time.monotonic()
                    result = {"confirmed": True}
                else:  # freeze_card runs only on a confirmation that worker code recorded, once
                    ok = pending and pending["card_id"] == body.card_id and pending["confirmed_at"] is not None \
                        and time.monotonic() - pending["confirmed_at"] <= CONFIRM_TTL
                    if not ok:
                        refuse("not confirmed")
                    call["pending"] = None
                    bank.execute("UPDATE cards SET status='frozen' WHERE card_id=?", (body.card_id,))
                    result = {"card_id": body.card_id, "status": "frozen"}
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

    def finish(call, action):
        with lock:
            call["state"] = "ended"
            limiter.release(call["id"])
            audit(call, action, "allowed")
        return {"state": "ended"}

    @app.post("/calls/{call_id}/end")
    def end(call_id: str, authorization: str = Header(""), x_keypad_token: str = Header("")):
        # worker token or the browser's keypad token (hang-up) may end a call
        call = get_call(call_id)
        if not hmac.compare_digest(x_keypad_token.encode(), call["keypad_token"].encode()):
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

    sdk = os.environ.get("SDK_DIST")
    if sdk and Path(sdk).is_dir():  # before the "/" mount, which would shadow it
        app.mount("/sdk", StaticFiles(directory=sdk))
    web = Path(__file__).resolve().parent.parent / "web"
    if web.is_dir():
        app.mount("/", StaticFiles(directory=web, html=True))
    return app
