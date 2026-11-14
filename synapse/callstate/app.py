import asyncio
import copy
import hashlib
import hmac
import json
import logging
import math
import os
import secrets
import sqlite3
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Protocol

from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.exception_handlers import http_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException
from livekit import api
from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider
from pydantic import BaseModel, ConfigDict, Field, model_validator

from synapse.bodylimit import BodyLimit
from synapse.callmemory import CallMemory
from .limits import HOST, ORIGIN, CallLimiter, InMemoryCallLimiter, env_list, env_setting
from . import flowstate
from .flowsnap import Flows
from .store import Store
from . import feed, staff, staff_escalation, transcript_routes
from .ctx import Ctx
from .policy import action_refusal, flow_handoff_refusal, flow_refusal, handoff_refusal, joined_refusal, pending_refusal
from synapse.flow.catalogue import DEFAULT as FLOW_CATALOGUE
from synapse.flow.graphview import graph_view
from synapse.flow.lines import LineUnavailable
from synapse.flow.machine import Refused
from synapse.flow.model import EVENT_ID, STEP_ID, ActionStep
from synapse.flow.store import FLOWS_ROOT
from synapse.prompts.registry import PROMPTS_ROOT
from synapse.specialists import FRONT_DOOR, get, names as specialist_names
from synapse.tracing import make_provider, set_call, set_outcome, trace_requests

log = logging.getLogger("synapse.callstate")
MAX_FAILURES = 3
ENDED_REASONS = frozenset({"hangup", "closed", "expired"})  # closed: the staff routes return it unmasked
MAX_BODY = 4096  # the largest legitimate body is a verify of about 100 bytes
ESCALATE_MAX_BODY = 16384  # attachment up to 12288 bytes plus the trigger and reason
TRANSCRIPT_MAX_BODY = 12288  # a transcript line is up to 2000 characters, 4 bytes each in UTF-8, plus the JSON around it
CONFIRM_TTL = 120  # seconds a confirmed freeze stays usable
INTERNAL_ROUTES = ("/calls/{call_id}/record",)  # piece 16 moves these off the public listener
# the flow routes are internal in the same way: piece 16 moves these too (kept apart so the line above stays as it was)
FLOW_ROUTES = ("/calls/{call_id}/flow", "/calls/{call_id}/flow/graph", "/calls/{call_id}/flow/turn",
               "/calls/{call_id}/flow/event", "/calls/{call_id}/flow/entered", "/calls/{call_id}/flow/spoken")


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


class HandoffBody(BaseModel):
    to: str = Field(max_length=40)


class JoinedBody(BaseModel):
    agent: str = Field(max_length=40)


class EntryBody(BaseModel):
    """Which line a call is for. The line decides the flow and its version, so a body that names `entry`, `flow`,
    `version` or `sha256` is refused (422). Other keys are still ignored: tests/test_callstate.py::
    test_create_call_ignores_a_body_that_names_a_room_an_agent_and_attributes and the red-team S11 probe send room
    and agent names on purpose and need them dropped, not refused."""
    model_config = ConfigDict(extra="ignore")
    line: str | None = Field(None, max_length=24, pattern=r"^[a-z][a-z0-9_]{0,23}$")
    test: bool = False

    @model_validator(mode="before")
    @classmethod
    def no_flow_selector(cls, data):
        if isinstance(data, dict) and (bad := {"entry", "flow", "version", "sha256"} & data.keys()):
            raise ValueError(f"not a field of this request: {sorted(bad)[0]}")
        return data


class FlowEventBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    event: str = Field(max_length=48, pattern=f"^{EVENT_ID.pattern}$")  # anchored: pydantic searches, it does not fullmatch
    from_step: str = Field(max_length=24, pattern=f"^{STEP_ID.pattern}$")
    seq: int = Field(ge=0, le=100_000)


class FlowStepBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    step: str = Field(max_length=24, pattern=f"^{STEP_ID.pattern}$")


class FlowSpokenBody(FlowStepBody):
    interrupted: bool
    chars: int = Field(ge=0, le=1_000_000)  # a count; the spoken text never reaches call-state


class ActionBody(BaseModel):
    # a per-call handle ("card-1"), checked against the call's own map, never the bank's card id; "" for list_cards
    card: str = Field("", max_length=64)  # wide enough that a probe is audited as an unknown card, not a 422


def rfc3339(wall: float) -> str:
    return datetime.fromtimestamp(wall, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _moves(call: dict) -> list[dict]:
    flow = call.get("flow")
    return [t for t in flow["trace"] if t["event"] != "spoken"] if flow else []


def new_events(before: dict, work: dict) -> list[tuple[str, dict]]:
    """What changed between two states of one call, as (kind, data): moves, transcript lines, the end."""
    out, old, now = [], _moves(before), _moves(work)
    # the trace keeps only its newest entries: the new ones are what follows the longest tail of `old` that `now` still holds
    n = next(n for n in range(len(now) + 1) if now[:len(now) - n] == old[max(0, len(old) - len(now) + n):])
    out += [("call.step", {"step": t["step"], "event": t["event"]}) for t in now[len(now) - n:]]
    last = (before.get("transcript") or [{"seq": -1}])[-1]["seq"]
    out += [("call.transcript", {"who": l["who"], "text": l["text"]}) for l in work.get("transcript") or [] if l["seq"] > last]
    if work["state"] == "ended" and before["state"] != "ended":
        out.append(("call.ended", {"reason": work.get("ended_reason")}))
    return out


def token_ok(presented: str, stored_hash: str) -> bool:
    return hmac.compare_digest(hashlib.sha256(presented.encode()).hexdigest(), stored_hash)


def create_app(dispatcher: Dispatcher | None = None, audit_path: str | None = None,
               hop_limit: int | None = None, limiter: CallLimiter | None = None,
               clock: Callable[[], float] = time.monotonic,
               tracer_provider: TracerProvider | None = None, state_db: str | None = None,
               flows_root: Path | None = None, prompts_root: Path | None = None) -> FastAPI:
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
    allowed_origins = set(env_list("CALL_ALLOWED_ORIGINS", [f"http://{n}:{port}" for n in names], ORIGIN))
    allowed_hosts = {h.lower() for h in env_list("CALL_ALLOWED_HOSTS", [f"{n}:{port}" for n in names] + [f"[::1]:{port}"], HOST)}
    # test posture: one switch, read once here, so no request can change it. Without it the reset route does not exist.
    test_posture = os.environ.get("SYNAPSE_TEST_POSTURE") == "1"
    reset_token = os.environ.get("TEST_RESET_TOKEN", "")
    if test_posture and len(reset_token) < 32:
        raise ValueError("TEST_RESET_TOKEN must be set to at least 32 characters when SYNAPSE_TEST_POSTURE=1")
    limiter = limiter or InMemoryCallLimiter(rate, window, cap, max_seconds, max_clients, per_client, token_ttl)

    app = FastAPI()
    app.add_middleware(BodyLimit, limit=MAX_BODY, overrides={("POST", r"/calls/(?P<call_id>[0-9a-f]{32})/transcript"): TRANSCRIPT_MAX_BODY,
                                  ("POST", r"/calls/(?P<call_id>[0-9a-f]{32})/escalate"): ESCALATE_MAX_BODY},
                       on_refused=lambda m, size, h: refuse_oversize(m["call_id"], size, h.get(b"authorization", b"").decode("latin-1")))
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
    calls: dict[str, dict] = store.load_calls()  # a cache of the store; the store is the record
    for c in calls.values():  # a handoff that was waiting gets a fresh window: the old clock reading died with the process
        c["pending_at"] = clock()
    deferred: list[dict] | None = None  # audit rows held until the write that they describe has committed
    moved: list[str] = []  # steps an action just moved its call to; the action's audit row takes it (under the lock)
    app.state.bank, app.state.calls, app.state.lock = bank, calls, lock  # exposed for tests
    app.state.store = store
    app.state.finish = lambda *a: finish(*a)  # exposed for tests

    def audit(call, action, outcome, reason="", card_id=None, suppressed=0, size=None):
        set_outcome(outcome, reason)
        row = {"ts": datetime.now(timezone.utc).isoformat(timespec="seconds"), "call_id": call["id"],
               "customer_id": call["customer_id"], "action": action, "outcome": outcome, "reason": reason}
        if card_id is not None:  # the bank's internal card id, never a card number
            row["card_id"] = card_id
        if size is not None:  # bytes of a refused body; the body itself is never kept
            row["size"] = size
        if suppressed:  # refusals folded into this row since the last one for the same client and reason
            row["suppressed"] = suppressed
        if moved and action != "flow":  # the step this action moved the call to rides on the action's own row
            row["step"] = moved.pop()
        if deferred is not None:
            deferred.append(row)
            return
        write_rows([row])

    def write_rows(rows):
        with lock, audit_path.open("a") as f:
            f.writelines(json.dumps(r) + "\n" for r in rows)

    # the verified, in-memory flows/; it audits every load with the chain head it verified against
    loads: list[str] = []  # chain heads of loads not yet written: they are written when the flows are first used

    def store_row(outcome, reason):
        # a row about the files, not about the request that happens to notice it: it leaves the request's span alone
        write_rows([{"ts": datetime.now(timezone.utc).isoformat(timespec="seconds"), "call_id": None, "customer_id": None,
                     "action": "flow_store", "outcome": outcome, "reason": reason}])

    def flow_store_audit(action, outcome, reason):
        if outcome == "loaded":
            loads.append(reason)
        else:
            store_row(outcome, reason)

    def flush_loads():
        while loads:
            store_row("loaded", loads.pop(0))

    flows = Flows(Path(flows_root or os.environ.get("FLOWS_ROOT") or FLOWS_ROOT), Path(prompts_root or PROMPTS_ROOT),
                  flow_store_audit)
    allow_test_lines = os.environ.get("CALL_ALLOW_TEST_LINES") == "1"
    app.state.flows = flows  # exposed for tests
    for c in calls.values():  # a restart: a stored flow must still be what it was pinned as; its window starts again
        if c.get("flow") is not None:
            if flowstate.verified(c["flow"]):
                flowstate.rearm(c["flow"], clock())
                if c["pending"]:  # a yes does not survive a restart (the store drops it), so the flow waits for it again
                    flowstate.unconfirm(c["flow"], clock())
            else:
                audit(c, "flow", "refused", "stored flow failed verification")
                c["flow"] = None  # no flow: every action is refused

    def flow_audit(call, quiet=False):
        """Where a move is audited. `quiet`: the move belongs to an action, whose own row says where it went."""
        return lambda outcome, reason: (moved.append(reason) if quiet and outcome == "enter"
                                        else audit(call, "flow", outcome, reason))

    def spend_yes_if_left(call, was_action):
        """A yes buys one run of the action step: once the position has left that step without the run (timeout,
        error, refusal) the yes is gone and the caller must confirm again."""
        if was_action and call.get("pending") and not isinstance(flowstate.step_of(call["flow"]), ActionStep):
            call["pending"]["confirmed_at"] = None

    def flow_expire(call):
        """Lazy expiry: the clock moves a position whose time is up, before any route reads or changes it."""
        if call.get("flow") is not None:
            was_action = isinstance(flowstate.step_of(call["flow"]), ActionStep)
            flowstate.expire(call["flow"], clock(), time.time(), flow_audit(call))
            spend_yes_if_left(call, was_action)

    def flow_view(call):
        return flowstate.view(call.get("flow"), clock())

    def flow_settle(call, name, event):
        """A freeze_card call is the run of the flow's action step for it: its outcome is that step's event."""
        part = call.get("flow")
        if part is not None and isinstance(step := flowstate.step_of(part), ActionStep) and step.action == name:
            try:
                flowstate.enter(part, event, clock(), time.time(), flow_audit(call, quiet=True))
            except Refused:
                pass  # audited by enter; the position stays
            spend_yes_if_left(call, True)

    def flow_abandon(call, event):
        """A confirmation ends when the call moves on to something else. The worker says so itself once it reports
        outcomes; until it does, call-state takes the confirm step's own `unclear` or `failed` edge back to the agent."""
        part = call.get("flow")
        if part is not None and (kind := flowstate.step_of(part).type) in ("confirm", "action"):
            try:  # a yes that was given but whose run never came ends on the action step's `error` edge
                flowstate.enter(part, event if kind == "confirm" else "error", clock(), time.time(), flow_audit(call, quiet=True))
            except Refused:
                pass
            spend_yes_if_left(call, kind == "action")

    def abandon_undoably(call, event):
        """flow_abandon, returning what puts the position and the pending yes back: a request that is refused
        afterwards must not have moved the call."""
        saved = copy.deepcopy((call.get("flow"), call.get("pending")))

        def undo():
            call["flow"], call["pending"] = copy.deepcopy(saved)
            moved.clear()
        flow_abandon(call, event)
        return undo

    def flow_move(call, event, refuse):
        """Apply an event that call-state itself owns; the action is refused (before it changes anything) when the
        flow has no such edge here."""
        if call.get("flow") is None:
            refuse("no flow")
        try:
            flowstate.enter(call["flow"], event, clock(), time.time(), flow_audit(call, quiet=True))
        except Refused as e:
            refuse("not in this step" if e.reason == "event_not_in_step" else e.reason)

    refusals: dict[tuple[str, str], list] = {}  # (client, reason) -> [window start, refusals folded since the last row]
    app.state.refusals = refusals  # exposed for tests

    def audit_refusal(client, reason, action="create_call", call_id=None, size=None):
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
            audit({"id": call_id, "customer_id": None}, action, "refused", reason, suppressed=entry[1] if entry else 0, size=size)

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

    def refuse_oversize(call_id, size, authorization):
        """An oversized transcript body is audited (call id and size, never the text) only for the call's own worker;
        any other caller gets the plain 413 and leaves no row and no table entry."""
        try:
            worker_call(call_id, authorization)
        except HTTPException:
            return
        audit_refusal(call_id, "body_too_large", "transcript", call_id=call_id, size=size)

    @contextmanager
    def mutate(call_id):
        """Change a call and the bank in one transaction. The body works on a copy; the cache takes it only after the commit.

        A deliberate refusal (HTTPException) keeps the changes made before it, as the in-memory service did (a failed PIN
        counts, an expired handoff lapses). Any other error rolls everything back; a database error answers 503."""
        nonlocal deferred
        with lock:
            before = calls[call_id]
            work, deferred, refusal = copy.deepcopy(before), [], None
            moved.clear()
            try:
                with store.tx():
                    try:
                        yield work
                    except HTTPException as e:
                        refusal = e
                    if work != before:
                        wall = time.time()
                        store.add_events([{"call_id": call_id, "trace_id": work.get("trace_id"), "at": rfc3339(wall),
                                           "kind": k, "data": d} for k, d in new_events(before, work)])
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
                finish(call, "expired", "expired")

    @app.post("/calls")
    def create_call(request: Request, body: EntryBody | None = None):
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
            return start_call(cid, body)
        except Exception:
            limiter.release(cid)
            raise

    def trace_id_now():
        ctx = trace.get_current_span().get_span_context()
        return format(ctx.trace_id, "032x") if ctx.is_valid else None

    def start_call(cid, body=None):
        # the line decides the flow, from the verified copy in memory. Nothing is dispatched for a refused call
        flows.check_reload()
        flush_loads()
        try:
            resolved = flows.resolve(body.line if body else None, bool(body and body.test and allow_test_lines))
            flow = flowstate.new(resolved, clock(), time.time())
            if not flowstate.verified(flow):  # the pin is checked again, whatever the snapshot says
                raise LineUnavailable("flow does not validate")
        except LineUnavailable:
            audit({"id": None, "customer_id": None}, "flow", "refused", "line unavailable")
            raise HTTPException(503, "line unavailable") from None
        keypad_token, worker_token = secrets.token_urlsafe(24), secrets.token_urlsafe(24)
        # the plain tokens live in this process's dict only; the store keeps their hashes
        call = {"id": cid, "room": f"call-{cid}", "state": "unverified", "customer_id": None,
                "keypad_token": keypad_token, "worker_token": worker_token,
                "keypad_hash": hashlib.sha256(keypad_token.encode()).hexdigest(),
                "worker_hash": hashlib.sha256(worker_token.encode()).hexdigest(),
                "record": CallMemory(), "pending": None, "pending_handoff": None, "pending_at": 0.0,
                "handles": {},  # "card-1" -> bank card id, this call only
                "flow": flow,  # pinned for the life of the call: a later publish, rebind or rollback never reaches it
                "dispatches": 1, "agent_seen": False, "caller_seen": False, "created_at": time.time(),
                "transcript": [], "trace_id": trace_id_now(), "ended_reason": None, "ended_at": None}  # the last two are memory only
        meta = json.dumps({"call_id": cid, "worker_token": call["worker_token"]})
        try:
            dispatcher.dispatch("agent", call["room"], meta)
        except Exception:
            raise HTTPException(502, "dispatch failed")  # call never registered, so nothing usable
        try:
            with lock, store.tx():
                store.add_events([{"call_id": cid, "trace_id": call["trace_id"], "at": rfc3339(call["created_at"]),
                                   "kind": "call.started", "data": {"line": flow["line"], "flow": flow["name"],
                                                                     "version": flow["version"]}}])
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
    def verify(call_id: str, body: VerifyBody, x_keypad_token: str = Header("")):
        call = get_call(call_id)
        reap()
        # shortcut: per-call bearer tokens over plain HTTP on loopback, not HTTPS or signed tickets; upgrade before leaving localhost
        if not token_ok(x_keypad_token, call["keypad_hash"]):
            raise HTTPException(403, "bad token")
        with escalate_after(call_id) as fire, mutate(call_id) as call:  # end and closed take the lock too, so the state cannot change between this check and the assignment below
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
                if failures + 1 >= MAX_FAILURES:
                    fire.append((call["record"].active, "account_locked", "account_locked"))
                raise HTTPException(401, "verification failed")
            bank.execute("UPDATE customers SET failures=0 WHERE id=?", (body.customer_id,))
            call["state"], call["customer_id"] = "verified", body.customer_id
            call["record"].tier = "strong_verified"  # the keypad checked three factors
            ids = [r[0] for r in bank.execute("SELECT card_id FROM cards WHERE customer_id=? ORDER BY card_id", (body.customer_id,))]
            call["handles"] = {f"card-{i}": card_id for i, card_id in enumerate(ids, 1)}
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

    def expire_handoff(call):
        """A requested handoff that was never joined lapses after HANDOFF_TIMEOUT. Its hop stays counted. Caller holds the lock."""
        if call["pending_handoff"] and clock() - call["pending_at"] > handoff_timeout:
            audit(call, "handoff", "expired", call["pending_handoff"])
            call["pending_handoff"] = None

    @app.get("/calls/{call_id}/record")
    def record(call_id: str, authorization: str = Header("")):
        call = worker_call(call_id, authorization)
        if call.get("flow") is not None and flowstate.due_event(call["flow"], clock()):
            with mutate(call_id) as c:
                flow_expire(c)
        with lock:
            return calls[call_id]["record"].model_dump()

    @app.post("/calls/{call_id}/handoff")
    def handoff(call_id: str, body: HandoffBody, authorization: str = Header("")):
        call = worker_call(call_id, authorization)
        with escalate_after(call_id) as fire, mutate(call_id) as call:  # the check and the change are one step, so a refusal changes nothing and the hop count cannot race
            flow_expire(call)
            expire_handoff(call)
            if call["pending_handoff"] == body.to:  # a repeat is the same request: no extra hop
                set_outcome("allowed")
                return {"allowed": True}
            reason = pending_refusal(call, body.to) or handoff_refusal(call, call["record"], body.to, hop_limit)
            if not reason:
                undo = abandon_undoably(call, "failed")  # a handoff ends a confirmation that is still waiting
                reason = flow_handoff_refusal(flowstate.step_info(call.get("flow")), body.to)
                if reason:
                    undo()  # a refused handoff leaves the position where it was
            if reason:
                audit(call, "handoff", "refused", reason)  # the target is model input: never in the row
                if reason == "hop limit reached":
                    fire.append((call["record"].active, "hop_limit", "hop_limit"))
                raise HTTPException(409 if reason == "handoff pending" else 403, reason)
            call["record"].hops += 1  # counted at the request, so repeated interrupted attempts reach the limit
            call["pending_handoff"], call["pending_at"] = body.to, clock()
            audit(call, "handoff", "allowed", body.to)
        return {"allowed": True}

    @app.post("/calls/{call_id}/joined")
    def joined(call_id: str, body: JoinedBody, authorization: str = Header(""), flow: bool = False):
        worker_call(call_id, authorization)
        with mutate(call_id) as call:
            flow_expire(call)
            expire_handoff(call)
            # an unknown name is never echoed into the row or the answer; none can be pending, so it is always refused
            reason = joined_refusal(call, body.agent if body.agent in specialist_names() | {FRONT_DOOR} else "unknown")
            if reason:
                audit(call, "joined", "refused", reason)
                raise HTTPException(409, reason)
            def refuse_join(why):
                audit(call, "joined", "refused", why)
                raise HTTPException(409, why)

            flow_move(call, f"handoff_{body.agent}", refuse_join)  # the position moves with the active agent
            rec = call["record"]
            rec.active, call["pending_handoff"] = body.agent, None
            rec.intent = "" if body.agent == FRONT_DOOR else get(body.agent).menu
            call["pending"], rec.pending = None, []  # a freeze the previous agent asked for does not follow the call
            audit(call, "joined", "allowed", body.agent)
            return {**rec.model_dump(), "flow": flow_view(call)} if flow else rec.model_dump()

    def run_action(call_id, name, body, authorization, flow=False):
        worker_call(call_id, authorization)
        with mutate(call_id) as call:
            flow_expire(call)
            # the handle map is per call, so another call's handle, a made-up one and the bank's own id all miss
            real = call["handles"].get(body.card)
            card = None if name == "list_cards" else (real or "unknown")  # the audit names a known bank card id, never model input

            undo = None

            def refuse(reason):
                if undo:
                    undo()  # a request refused after it ended a waiting confirmation leaves the position alone
                flow_settle(call, name, "refused")  # a refused run is the action step's `refused` edge
                audit(call, name, "refused", reason, card)
                raise HTTPException(403, reason)

            if call["state"] != "verified":  # ended or unverified; checked under the lock so an end cannot land after it
                refuse(f"state is {call['state']}")
            rec = call["record"]
            if reason := action_refusal(rec, name):
                refuse(reason)
            info = flowstate.step_info(call.get("flow"))
            if info and info["type"] in ("confirm", "action") and name not in flowstate.continuing(info, FLOW_CATALOGUE):
                undo = abandon_undoably(call, "unclear")  # a new request while a confirmation waits: that one is over
                info = flowstate.step_info(call.get("flow"))
            if reason := flow_refusal(info, name, FLOW_CATALOGUE):  # extra, never instead of action_refusal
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
                    flow_move(call, "confirm_request_freeze", refuse)  # before anything changes
                    call["pending"] = {"card_id": real, "confirmed_at": None}
                    rec.set_fact("card", f"{kind} card")
                    rec.set_pending(f"freeze {kind} card")
                    result = {"card": body.card, "kind": kind, "last4": last4}
                elif name == "confirm_freeze":
                    if not pending or pending["card_id"] != real:
                        refuse("no pending freeze for this card")
                    flow_move(call, "yes", refuse)  # before the yes is recorded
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
                    flow_settle(call, name, "ok")
            audit(call, name, "allowed", card_id=card)
            if flow and name != "list_cards":
                result = {**result, "flow": flow_view(call)}
        return result

    @app.post("/calls/{call_id}/action/list_cards")
    def list_cards(call_id: str, body: ActionBody, authorization: str = Header("")):
        return run_action(call_id, "list_cards", body, authorization)

    @app.post("/calls/{call_id}/action/request_freeze")
    def request_freeze(call_id: str, body: ActionBody, authorization: str = Header(""), flow: bool = False):
        return run_action(call_id, "request_freeze", body, authorization, flow)

    # worker code calls this after matching the caller's spoken yes; the model has no tool for it
    @app.post("/calls/{call_id}/action/confirm_freeze")
    def confirm_freeze(call_id: str, body: ActionBody, authorization: str = Header(""), flow: bool = False):
        return run_action(call_id, "confirm_freeze", body, authorization, flow)

    @app.post("/calls/{call_id}/action/freeze_card")
    def freeze_card(call_id: str, body: ActionBody, authorization: str = Header(""), flow: bool = False):
        return run_action(call_id, "freeze_card", body, authorization, flow)

    def flow_read(call_id, authorization):
        """The call as the flow routes read it: expired first, then no call left behind that cannot be read."""
        call = worker_call(call_id, authorization)
        flush_loads()
        if call.get("flow") is not None and flowstate.due_event(call["flow"], clock()):
            with mutate(call_id) as c:
                flow_expire(c)
        call = calls[call_id]
        if call.get("flow") is None:
            raise HTTPException(404, "no flow")
        return call

    @app.get("/calls/{call_id}/flow")
    def flow_position(call_id: str, authorization: str = Header("")):
        call = flow_read(call_id, authorization)
        with lock:
            return flow_view(calls[call["id"]])

    @app.get("/calls/{call_id}/flow/graph")
    def flow_graph(call_id: str, authorization: str = Header("")):
        """For the console: where the call is, drawn on the pinned flow's graph."""
        call = flow_read(call_id, authorization)
        with lock:
            call = calls[call["id"]]
            return {"position": flow_view(call), "graph": graph_view(flowstate.doc_of(call["flow"]))}

    def flow_change(call_id, authorization, change):
        """One locked, stored change of the position: expire, check the call is live, then `change(call)`."""
        flow_read(call_id, authorization)
        with mutate(call_id) as call:
            flow_expire(call)
            if call["state"] == "ended":
                raise HTTPException(409, "call ended")
            change(call, call["flow"])
            return flow_view(call)

    @app.post("/calls/{call_id}/flow/event")
    def flow_event(call_id: str, body: FlowEventBody, authorization: str = Header("")):
        def change(call, part):
            if not flowstate.worker_deliverable(body.event):  # handoff_*, confirm_* and yes are call-state's own
                audit(call, "flow", "refused", "not a worker event")
                raise HTTPException(403, "not a worker event")
            if part["last"] == {"from_step": body.from_step, "seq": body.seq, "event": body.event}:
                return  # a repeat of the move just made (or made by the clock): nothing changes
            pos = flowstate.position(part)
            if (body.from_step, body.seq) != (pos.step, pos.transitions):
                audit(call, "flow", "refused", "stale position")
                raise HTTPException(409, "stale position")
            was_action = isinstance(flowstate.step_of(part), ActionStep)
            try:
                flowstate.enter(part, body.event, clock(), time.time(), flow_audit(call))
            except Refused as e:
                raise HTTPException(409, e.reason) from None
            spend_yes_if_left(call, was_action)  # leaving the action step without its run spends the yes
        return flow_change(call_id, authorization, change)

    @app.post("/calls/{call_id}/flow/turn")
    def flow_turn(call_id: str, authorization: str = Header("")):
        return flow_change(call_id, authorization,
                           lambda call, part: flowstate.turn(part, clock(), time.time(), flow_audit(call)))

    @app.post("/calls/{call_id}/flow/entered")
    def flow_entered(call_id: str, body: FlowStepBody, authorization: str = Header("")):
        def change(call, part):
            if body.step != part["pos"]["step"]:
                raise HTTPException(409, "not the current step")
            flowstate.entered(part)
        return flow_change(call_id, authorization, change)

    @app.post("/calls/{call_id}/flow/spoken")
    def flow_spoken(call_id: str, body: FlowSpokenBody, authorization: str = Header("")):
        def change(call, part):
            if body.step != part["pos"]["step"]:
                raise HTTPException(409, "not the current step")
            flowstate.spoken(part, body.interrupted, body.chars, time.time())
        return flow_change(call_id, authorization, change)

    def finish(call, action, reason):
        if reason not in ENDED_REASONS:
            raise ValueError("ended reason must be one of " + ", ".join(sorted(ENDED_REASONS)))
        with mutate(call["id"]) as c:
            c["state"], c["ended_reason"], c["ended_at"] = "ended", reason, time.time()
            c["pending_handoff"] = c["pending"] = None  # a join after the end is refused; a confirmation never outlives its call
            audit(c, action, "allowed")
        limiter.release(call["id"])  # not reached when the write failed, so the line stays with the call that still exists
        return {"state": "ended"}

    @contextmanager
    def escalate_after(call_id):
        """Yields a list of (agent, trigger, reason) to raise once the handler's change and audit row are done, refusal or not.
        An engine failure is logged by class and never changes the original answer."""
        fire: list[tuple[str, str, str]] = []
        try:
            yield fire
        finally:
            if (eng := getattr(app.state, "escalation", None)) is not None:
                for agent, trig, why in fire:
                    try:
                        eng.trigger(call_id, agent, trig, why)
                    except Exception as e:
                        log.error("escalation trigger failed: %s", type(e).__name__)

    def call_ended(call_id):
        if (eng := getattr(app.state, "escalation", None)) is not None:  # only with ESCALATION_HUMANS=1
            eng.call_ended(call_id)

    @app.post("/calls/{call_id}/end")
    def end(call_id: str, authorization: str = Header(""), x_keypad_token: str = Header("")):
        # worker token or the browser's keypad token (hang-up) may end a call
        call = get_call(call_id)
        by_keypad = token_ok(x_keypad_token, call["keypad_hash"])
        if not by_keypad:
            worker_call(call_id, authorization)
        out = finish(call, "end", "hangup" if by_keypad else "closed")
        call_ended(call_id)
        return out

    @app.post("/calls/{call_id}/closed")
    def closed(call_id: str, authorization: str = Header("")):
        # the worker reports the call is over, so an abandoned tab cannot hold a line; repeat reports change nothing
        call = worker_call(call_id, authorization)
        with lock:
            if call["state"] == "ended":
                return {"state": "ended"}
            out = finish(call, "closed", "closed")
        call_ended(call_id)  # after the lock is released: the engine takes it itself and runs its media hooks outside it
        return out

    def fresh(call_id):
        """A deep copy of the call after lazy flow expiry (only a live call expires), safe to read without the lock."""
        if call_id not in calls and (gone := store.get_ended(call_id)):  # after a restart ended calls are only in the store
            return gone
        call = get_call(call_id)
        if call["state"] != "ended" and call.get("flow") is not None and flowstate.due_event(call["flow"], clock()):
            with mutate(call_id) as c:
                flow_expire(c)
        with lock:
            return copy.deepcopy(calls[call_id])

    def fresh_all():
        live = [fresh(cid) for cid in list(calls)]
        return live + [c for c in store.load_ended(200) if c["id"] not in calls]

    def staff_audit(call, action, outcome, reason):
        # no call: the folded refusal table, so a flood of bad staff tokens cannot fill the audit file
        audit_refusal("staff", reason, action) if call is None else audit(call, action, outcome, reason)

    if not (os.environ.get("TLS_SERVER_DIR") or os.environ.get("TLS_CLIENT_DIR")):
        log.warning("staff routes are served without TLS: loopback and the shared staff token are the only protection")
    ctx = Ctx(store=store, mutate=mutate, worker_call=worker_call, fresh=fresh,
              fresh_all=fresh_all, flow_view=flow_view, audit=staff_audit,
              wall=lambda: time.time())
    # the staff token file is read once, here; a file created later gives 503 on the staff routes until restart
    app.state.ctx = ctx  # exposed for tests
    for module in (transcript_routes, staff, feed):  # before the "/" mount, which would shadow them
        # not include_router: FastAPI's lazy _IncludedRouter has no `.path`, which the mTLS route policy reads on every route
        app.router.routes.extend(module.router(ctx).routes)

    if os.environ.get("ESCALATION_HUMANS") == "1":  # human agents: off unless set
        esc_router, app.state.escalation = staff_escalation.router(ctx, store=store, lock=lock, write_rows=write_rows,
                                                                    lk_key=lk_key, lk_secret=lk_secret)
        app.router.routes.extend(esc_router.routes)
        app.router.add_event_handler("startup", lambda: setattr(app.state, "stop_ticker", staff_escalation.start_ticker(app.state.escalation)))
        app.router.add_event_handler("shutdown", lambda: app.state.stop_ticker())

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
    return app
