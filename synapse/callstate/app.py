import asyncio
import base64
import binascii
import concurrent.futures
import contextvars
import copy
import hashlib
import hmac
import json
import logging
import math
import re
import os
import secrets
import signal
import sqlite3
import threading
import time
from contextlib import asynccontextmanager, contextmanager, nullcontext
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Callable, Literal, NamedTuple, Protocol

import httpx
from fastapi import Depends, FastAPI, Header, HTTPException, Path as PathParam, Query, Request
from fastapi.exception_handlers import http_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException
from livekit import api
from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider
import numpy as np
from starlette.concurrency import run_in_threadpool
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from synapse.ids import STAFF_ID
from synapse.versioned import iso_z
from synapse.audit.chain import AuditUnavailable, Chain
from synapse.sqlsafe import ident
from synapse.providers.secrets import read_secret_file, secret_from_env
from synapse.audit.keys import KeyRing
from synapse.audit.row import AuditEvent, RegisteredRef, SubjectRef
from synapse.bodylimit import BodyLimit
from synapse.callstate.actions import read_actions
from synapse.callstate.breaker import Breaker
from synapse.tools.spec import builtin_specs
from synapse.callstate import graphexec, graphhost, staff_monitor, timedlock
from synapse.callstate.explain import read_call_explain
from synapse.callstate.refusals import read_call_refusals, read_refusals
from synapse.callstate.health_calls import read_call_health
from synapse.callstate.prompt_usage import read_prompt_usage
from synapse.callstate.staff_auth import read_token
from synapse.callstate.service_alerts import ServiceAlerts, Settings as AlertSettings, tools_export_age
from synapse.providers.config import ConfigError
from synapse.callmemory import CallMemory
from synapse.guard import RULE_IDS as GUARD_RULE_IDS, cue_state
from synapse.policy.rules import policy_sha256
from synapse.guard.floor import Profile as GuardProfile
from synapse.guard.profile import RUNTIME as RUNTIME_GUARD, effective
from synapse.studio.blocks.guardrail import GuardrailDef, to_profile
from synapse.studio.blocks.tool import KINDS, ToolDef, check_args, spec_of
from synapse.demo_secrets import DEMO_DOBS
from synapse.voiceprint import EMBEDDING_DIM
from synapse.policy.model import CallFacts, Resource
from synapse.policy.conditions import CARDLESS, DISPUTE
from synapse.policy.routes import CALLSTATE_ROUTES, ESCALATION_ROUTES, RouteSpec
from synapse import interventions
from synapse.policy import agent_identity
from synapse.policy.service import PEER_AGENT, Decider, DecisionGuard, check_alignment, check_routes
from synapse.tls import policies
from synapse.tls.clients import _check, livekit_session
from synapse.envcfg import env_setting
from .limits import HOST, ORIGIN, CallLimiter, InMemoryCallLimiter, env_list
from . import bankdata
from . import customer_refs as refs
from . import flowstate, pgconn
from .flowsnap import Flows
from .narrowing import narrow_pinned
from .studiopin import PinError, call_vocab
from .studiosnap import StudioSnapshot
from synapse.policy.agent_view import NO_AGENTS, AgentView
from .otp_sender import DEMO_CONTACTS, CodeSender, sender_from_env
from .scores import Score, ScoreSink, score_sink as langfuse_score_sink
from .store import DB_ERRORS, END_REASONS, WORKER_END_REASONS, StaleCall, Store
from synapse.escalation.store import default_queue

from .transcript import add_line, kept_numbers, mask, person_of, sources as transcript_sources, tool_results
from .transcript_routes import Window
from . import chat_routes, feed, flow_admin, hitl, intervention_routes, observer_routes, review_routes, review_rules, signals, staff, staff_escalation, staff_state, transcript_routes
from .ctx import Ctx
from .staff_auth import staff_auth
from .voiceprints import (DEFAULT_THRESHOLD, REASON_CALL_ENDED, REASON_DOB_LOCKED, REASON_DOB_UNAVAILABLE, REASON_NO_MATCH,
                          REASON_OTP_DEAD, REASON_OTP_EXPIRED, REASON_OTP_WRONG, REASON_TIER_TOO_LOW, REASON_TOO_MANY_ATTEMPTS, VoicePrints)
from .watcher import CALLER_GONE_S, AgentWatcher, LiveKitRoomLister, RoomLister
from synapse.policy.calls import flow_handoff_refusal, flow_refusal
from synapse.flow.catalogue import DEFAULT as FLOW_CATALOGUE
from synapse.guard import chat_secret, mask_display
from synapse.flow.graphview import graph_view
from synapse.flow.lines import UNAVAILABLE, LineUnavailable
from synapse.flow.machine import Refused
from synapse.flow.model import EVENT_ID, STEP_ID, ActionStep
from synapse.flow.store import FLOWS_ROOT
from synapse.flow.validate import validate
from synapse.prompts.registry import PROMPTS_ROOT, prompt_pin

from synapse.entry_agent import FRONT_DOOR
from synapse.tiers import voice_as_strong, admitted_by_flag, meets_tier, tier_ok
from synapse import otel
from synapse.tracing import (AGENT_HEADER, CALL_AUTHED, IDENTITY_HEADER, adopt_live_roots, emit_span, forget_call_identity, identity_header,
                             make_provider, note_call_identity, root_handed_out, set_call, set_outcome, stored_root, trace_requests, use_moments)

log = logging.getLogger("synapse.callstate")
LOCK_WAIT_S = 10.0  # lock-design D6: the longest a request waits for the app lock at mutate entry and the gates
MODEL_HEADER = "X-Synapse-Model"
COST_HEADER, COST_USD = "X-Synapse-Cost", re.compile(r"[0-9]{1,4}(\.[0-9]{1,9})?")
MODEL_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,79}")
# closed list of refusals the worker may report: wire code -> (audit action, audit reason). verify_first is a hand-off the
# worker answered "verify first" without asking call-state: a hand-off row, not a policy denial
# (audit action, outcome, reason). reply_guard rows are the output checks of a studio guardrail (rule id as the reason, never the
# matched or masked text): a blocked topic is a refusal, a mask or a cap changes the reply
WORKER_REFUSALS = {"call_locked": ("tool_refused", "refused", "call locked"), "step_refused": ("tool_refused", "refused", "tool_not_in_step"),
                   "verify_first": ("handoff", "refused", "verify first"),
                   "input_over_limit": ("tool_refused", "refused", "input over its limit"),
                   "result_withheld": ("tool_refused", "refused", "a tool result was withheld by the screen"),
                   "topic_blocked": ("reply_guard", "refused", "topic_blocked"), "reply_masked": ("reply_guard", "changed", "reply_masked"),
                   "reply_capped": ("reply_guard", "changed", "reply_capped")}
# worker refusal rows written per call; past it they are counted and folded into one row at the call's end, so a caller
# who provokes refusals cannot push real ones past the 100-row read cap of Refused attempts (callstate/refusals.py)
WORKER_REFUSAL_ROWS = 20
MAX_FAILURES = 3
PIN_LOCK_DECAY = 86400.0  # wall-clock seconds after the last wrong PIN that the keypad lock and its count end
VERIFY_FAILED = "verification failed"  # the keypad route's 401 detail; the customer gateway tells it from a missing peer identity by this text
MAX_VOICE_ATTEMPTS = 3  # per call
MAX_VOICE_FAILURES = 5  # per customer, across calls, inside VOICE_LOCK_WINDOW
MAX_DOB_FAILURES = 3  # wrong dates one call may try
FAILURE_KINDS = ("voice", "dob")  # the <kind>_failures columns of customers
OTP_TTL, MAX_OTP_ATTEMPTS, MAX_OTP_ISSUES = 300.0, 3, 3  # seconds a code lives; wrong codes it tolerates; codes one call may be sent
MAX_DOB_FAILURES_PER_CUSTOMER, DOB_WINDOW = 5, 86400.0  # inside a rolling day, then locked until staff unlock; no decay
MAX_VOICE_BODY = 65536  # a probe is 256 floats and an enrolment up to five; only the voice routes get this cap
VOICE_ROUTE = re.compile(r"/calls/[^/]+/voice/(verify|enrol)")
ENDED_REASONS = frozenset(END_REASONS)  # store.py's closed vocabulary: the staff routes return it unmasked
MAX_BODY = 4096  # the largest legitimate body is a verify of about 100 bytes
VOICE_DEPARTURE_S = 4 * CALLER_GONE_S  # LiveKit backstop: a voice room closes this long after the last caller leaves, after call-state's own caller-gone end
ESCALATE_MAX_BODY = 16384  # attachment up to 12288 bytes plus the trigger and reason
CHAT_VOICE_RATE = 16000  # a spoken chat answer: 16 kHz mono PCM16, from 0.5 s to 8 s
CHAT_VOICE_MIN, CHAT_VOICE_MAX = CHAT_VOICE_RATE, 8 * 2 * CHAT_VOICE_RATE
CHAT_VOICE_MAX_BODY = CHAT_VOICE_MAX * 4 // 3 + 64  # base64 of the longest clip plus the JSON around it
TRANSCRIPT_MAX_BODY = 12288  # a transcript line is up to 2000 characters, 4 bytes each in UTF-8, plus the JSON around it
FORGET_TOOL = "forget_me"  # the catalogue tool the forget routes run (studio.catalogue IMPLS); rules may hold it
CONFIRM_TTL = 120  # seconds a confirmed freeze stays usable
CALLER_ENDED_TOKEN_SECONDS_DEFAULT = "600"  # how long a caller's keypad token still works after the call ends; the caller page's download copy pins to it
BUILTIN_SPECS = builtin_specs()
# the call-state action a model's built-in tool call starts with (its only action, or its request_ one), from the catalogue,
# for the tool's per-call cap: the yes and the run that follow it are not counted again
TOOL_OF_REQUEST = {a: t.name for t in FLOW_CATALOGUE.tools if t.name in BUILTIN_SPECS
                   for a in t.call_actions if len(t.call_actions) == 1 or a.startswith("request_")}
HOLDABLE = review_rules.reviewable(FLOW_CATALOGUE)  # every tool a rule may hold: catalogue metadata, never a list here
REVIEWABLE = {t: acts for t, acts in HOLDABLE.items() if acts}  # tool -> (request, confirm, run): held through run_action
REVIEW_TOOL = {a: t for t, acts in REVIEWABLE.items() for a in acts}  # action -> its tool
REFUSED = {"rate_limit": "too many calls", "client_cap": "too many calls", "peer_cap": "too many live calls", "concurrent_cap": "all lines are busy"}
# a denied decision's reason -> today's status and detail; any other reason answers 403 with the reason itself
HTTP = {"origin": (403, "forbidden"), **{k: (429, v) for k, v in REFUSED.items()}, "bad token": (403, "bad token"),
        "call ended": (409, "call ended"), "already verified": (409, "already verified"), "account locked": (401, VERIFY_FAILED)}  # a locked id reads as a wrong PIN: no account oracle
# chat, per call: 5 messages in 10 s, 500 characters each, 200 in all, 10 min idle (from the last accepted message), 2 h from the first message
CHAT_RATE, CHAT_WINDOW, CHAT_MAX_CHARS, CHAT_MAX_MESSAGES, CHAT_IDLE = 5, 10.0, 500, 200, 600.0
# LiveKit backstop for a chat room: the agent is not counted as a participant, so a chat-only room is "empty" from creation. Only delete_room ends the room
CHAT_ROOM_TIMEOUT_S = 86400
CHAT_LINES = {"rate": "Please wait a moment before sending another message.",
              "too_long": "Please keep each message under 500 characters.",
              "session_cap": "This chat has reached its message limit.",
              "ended": "This chat has ended.",
              "pin_or_card": "Please never type your PIN or card number in the chat. Use the PIN field instead.",
              "not_chat": "This call does not take chat messages."}
CHAT_HELD = {"id": "[customer ID withheld]", "dob": "[date of birth withheld]", "code": "[code withheld]"}  # what is stored for a secret
CHAT_EXPECT_TTL = 360.0  # seconds an ask (and the raw text it took) lives
CHAT_GONE = 120.0  # seconds a chat lives once its caller's last stream closed (tab closed without End chat); a reload is back in seconds
CHAT_STATUS = {"rate": 429, "session_cap": 429, "too_long": 413, "pin_or_card": 422}


class ChatRefused(HTTPException):
    """A fixed chat line for the caller, and a registered code (never the line or any caller text) for the audit row."""

    def __init__(self, status: int, reason: str):
        super().__init__(status, CHAT_LINES[reason])
        self.audit_reason = reason
# refusals per call and reason: the first CHAT_AUDITED each get rows, the rest are folded into one row per CHAT_FOLD and at call end
CHAT_AUDITED, CHAT_FOLD = 5, 100



class Dispatcher(Protocol):
    def dispatch(self, agent_name: str, room: str, metadata: str) -> None: ...
    def create_room(self, room: str, empty_timeout: int) -> None: ...
    def delete_room(self, room: str) -> None: ...
    def set_room_metadata(self, room: str, metadata: str) -> None: ...


LIVEKIT_DEFAULT = "http://127.0.0.1:7880"
DELETE_AT_ONCE = 8  # room deletes in flight on the LiveKit loop; the rest wait their turn


class LiveKitDispatcher:
    def __init__(self, key: str, secret: str):
        _check(os.environ.get("LIVEKIT_URL", LIVEKIT_DEFAULT))
        self.key, self.secret = key, secret
        self._guard, self._thread, self._loop, self._sem, self._lk, self._session = threading.Lock(), None, None, None, None, None

    def _loop_up(self) -> asyncio.AbstractEventLoop:
        """The one loop thread that owns the one LiveKitAPI, started on first use."""
        with self._guard:
            if self._thread is None:
                self._loop = asyncio.new_event_loop()
                self._thread = threading.Thread(target=self._loop.run_forever, name="livekit-loop", daemon=True)
                self._thread.start()
            return self._loop

    def healthy(self) -> bool:
        """False once the loop thread has died: nothing could reach LiveKit, and /healthz says so."""
        return self._thread is None or self._thread.is_alive()

    async def _client(self):
        if self._lk is None:
            url = os.environ.get("LIVEKIT_URL", LIVEKIT_DEFAULT)
            self._session = livekit_session(url)  # verify-only: LiveKit's proxy listener is shared with browsers, so no client certificate
            self._lk = api.LiveKitAPI(url, self.key, self.secret, **({"session": self._session} if self._session else {}))
        return self._lk

    def _run(self, use):
        """`await use(lk)` on the loop thread's shared client, 3 s at most. Called from a threadpool worker, so no running loop here."""
        async def go():
            await asyncio.wait_for(use(await self._client()), 3.0)

        fut = asyncio.run_coroutine_threadsafe(go(), self._loop_up())
        try:
            fut.result(timeout=4.0)
        except concurrent.futures.TimeoutError:
            fut.cancel()
            raise

    def close(self) -> None:
        async def shut():
            if self._lk is not None:
                await self._lk.aclose()
                self._lk = None
            if self._session is not None:  # livekit's aclose leaves a session it was given
                await self._session.close()
                self._session = None
        if self._thread is not None:
            asyncio.run_coroutine_threadsafe(shut(), self._loop).result(timeout=4.0)
            self._loop.call_soon_threadsafe(self._loop.stop)
            self._thread.join(timeout=4.0)
            self._thread = None

    def delete_room_later(self, room, call_id, *, attempts=3, sleeps=(0.5, 1.5)) -> None:
        """Delete a room on the loop and return at once: at most DELETE_AT_ONCE run together, each retried like _best_effort."""
        async def go():
            if self._sem is None:
                self._sem = asyncio.Semaphore(DELETE_AT_ONCE)
            for i in range(attempts):
                try:
                    async with self._sem:
                        await asyncio.wait_for(self._delete(await self._client(), room), 3.0)
                    return
                except Exception as e:  # the type only
                    if i == attempts - 1:
                        log.warning("call %s: room not deleted after %d tries: %s", call_id, attempts, type(e).__name__)
                    else:
                        await asyncio.sleep(sleeps[min(i, len(sleeps) - 1)])

        asyncio.run_coroutine_threadsafe(go(), self._loop_up())

    def dispatch(self, agent_name, room, metadata):
        async def cleanup(lk):  # a timed-out attempt may still have created its dispatch: remove it before the next attempt
            for d in await lk.agent_dispatch.list_dispatch(room):
                if d.agent_name == agent_name and d.metadata == metadata:  # only this attempt's own: the live worker's stays
                    try:
                        await lk.agent_dispatch.delete_dispatch(d.id, room)
                    except Exception as e:
                        log.warning("%s: could not delete a dispatch: %s", room, type(e).__name__)

        try:
            self._run(lambda lk: lk.agent_dispatch.create_dispatch(
                api.CreateAgentDispatchRequest(agent_name=agent_name, room=room, metadata=metadata)))
        except Exception:
            try:
                self._run(cleanup)
            except Exception as e:  # best effort: the type only
                log.warning("%s: could not clean up after a failed dispatch: %s", room, type(e).__name__)
            raise

    def remove_participant(self, room, identity):
        """End a participant's session (a monitor). A room or person that is already gone is success; any other error raises."""
        async def use(lk):
            try:
                await lk.room.remove_participant(api.RoomParticipantIdentity(room=room, identity=identity))
            except api.TwirpError as e:
                if e.code != "not_found":
                    raise
        self._run(use)

    def create_room(self, room, empty_timeout):
        """Create a room with its own empty timeout (0: the server default) and a departure timeout as long as a chat may last.
        A chat's room has only the agent, which LiveKit does not count as a participant, so the server defaults (300 s from
        creation; 20 s after the last caller leaves, as on Continue in chat) would close a live chat. LiveKit applies the
        timeouts only when it creates the room, so this must come before the dispatch. call-state ends a call whose caller has
        gone, and the worker closes a voice-only call on the caller's disconnect, so the long departure is only a backstop."""
        self._run(lambda lk: lk.room.create_room(api.CreateRoomRequest(name=room, empty_timeout=empty_timeout, departure_timeout=CHAT_ROOM_TIMEOUT_S if empty_timeout else VOICE_DEPARTURE_S)))

    @staticmethod
    async def _delete(lk, room):
        try:
            await lk.room.delete_room(api.DeleteRoomRequest(room=room))
        except api.TwirpError as e:
            if e.code != "not_found":
                raise

    def delete_room(self, room):
        """Delete a room, disconnecting everyone in it. A room that is already gone is success; any other error raises."""
        self._run(lambda lk: self._delete(lk, room))

    def list_participants(self, room):
        """Identities in a room, hidden ones included. A room that does not exist is empty; any other error raises."""
        names = []
        async def use(lk):
            try:
                res = await lk.room.list_participants(api.ListParticipantsRequest(room=room))
            except api.TwirpError as e:
                if e.code != "not_found":
                    raise
                return
            names.extend(p.identity for p in res.participants)
        self._run(use)
        return names

    def set_room_metadata(self, room, metadata):
        self._run(lambda lk: lk.room.update_room_metadata(api.UpdateRoomMetadataRequest(room=room, metadata=metadata)))



def _best_effort(fn, room, call_id, *, attempts=3, sleeps=(0.5, 1.5), sleep=time.sleep) -> None:
    """Delete the room, retrying after each failure; the last failure is a warning with the call id, never an error to the end."""
    for i in range(attempts):
        try:
            return fn(room)
        except Exception as e:  # the type only
            if i == attempts - 1:
                log.warning("call %s: room not deleted after %d tries: %s", call_id, attempts, type(e).__name__)
            else:
                sleep(sleeps[min(i, len(sleeps) - 1)])


def dispatch_with_retry(dispatcher, agent_name, room, metadata, *, attempts=3, sleeps=(0.3, 0.9), sleep=time.sleep) -> None:
    """Dispatch, retrying after each failure. `metadata` is a string or a function called once per attempt, so a caller can
    give every attempt its own token. Raises the last error after the final attempt."""
    for i in range(attempts):
        try:
            return dispatcher.dispatch(agent_name, room, metadata() if callable(metadata) else metadata)
        except Exception as e:
            if i == attempts - 1:
                raise
            log.warning("%s: dispatch try %d failed: %s", room, i + 1, type(e).__name__)
            sleep(sleeps[min(i, len(sleeps) - 1)])


def _scrypt(pin: str, salt: bytes) -> bytes:
    return hashlib.scrypt(pin.encode(), salt=salt, n=2**14, r=8, p=1)


def _dob_hash(dob_iso: str, salt: bytes, pepper: str) -> bytes:
    return hmac.new(pepper.encode(), _scrypt(dob_iso, salt), "sha256").digest()


@contextmanager
def _immediate(db: sqlite3.Connection):
    """One BEGIN IMMEDIATE transaction: a second process starting on the same file waits, then sees this one's work."""
    db.execute("BEGIN IMMEDIATE")
    try:
        yield
    except BaseException:
        if db.in_transaction:  # SQLite may have rolled back already: a second ROLLBACK would raise and hide the real error
            db.execute("ROLLBACK")
        raise
    db.execute("COMMIT")


def _migrate(db: sqlite3.Connection, pepper: str | None, now: float | None = None):
    """Idempotent, in one transaction. Adds the voice columns to a bank file from before voice login, and fills any missing
    date-of-birth hash for the demo customers when a pepper is given. A later start with a pepper fills what an earlier start
    without one left. Wrong PINs from before pin_failure_at count from `now` (the wall clock), so an old lock ends PIN_LOCK_DECAY after it."""
    with _immediate(db):
        _migrate_in_tx(db, pepper, now)


def _migrate_in_tx(db: sqlite3.Connection, pepper: str | None, now: float | None) -> None:
    have = set(pgconn.columns(db, "customers"))
    for col, decl in (("dob_salt", "BLOB"), ("dob_hash", "BLOB"), ("voice_failures", "INT DEFAULT 0"),
                      ("dob_failures", "INT DEFAULT 0"), ("voice_failure_at", "REAL"), ("dob_failure_at", "REAL"),
                      ("dob_locked_at", "REAL"), ("contact", "TEXT"), ("pin_failure_at", "REAL"),
                      ("added_demo", "INT")):  # 1 only on add-customer's rows: the only ones remove-customer takes
        if col not in have:
            try:
                db.execute(f"ALTER TABLE customers ADD COLUMN {col} {decl}")
            except sqlite3.OperationalError as e:  # an opener that does not take the lock (an older build) added it first
                if "duplicate column" not in str(e):
                    raise
    db.execute("UPDATE customers SET pin_failure_at=? WHERE failures>0 AND pin_failure_at IS NULL", (time.time() if now is None else now,))
    db.execute("CREATE TABLE IF NOT EXISTS dob_failure_log(customer_id TEXT, call_id TEXT, at REAL)")  # wall-clock seconds
    # a log from before typed unknown ids were stored as NULL: the row still counts, the typed text goes
    db.execute("UPDATE dob_failure_log SET customer_id=NULL WHERE customer_id IS NOT NULL AND customer_id NOT IN (SELECT id FROM customers)")
    db.execute("CREATE TABLE IF NOT EXISTS voice_consent(customer_id TEXT, call_id TEXT, granted_at REAL, revoked_at REAL)")  # wall-clock seconds; no audio or embedding
    db.execute("CREATE TABLE IF NOT EXISTS voice_optout(customer_id TEXT PRIMARY KEY, status TEXT, at REAL)")  # declined | erased; a tombstone, never a template, audio or feature, never consent
    db.execute("CREATE TABLE IF NOT EXISTS otp(call_id TEXT, customer_id TEXT, code_hash BLOB, expires_at REAL, attempts INT DEFAULT 0, used INT DEFAULT 0)")
    pgconn.add_rowid(db, "otp")
    pgconn.add_unique(db, "otp_one_live", "otp", "call_id", "used = 0")  # one live code per call (I6)
    pgconn.add_check(db, "otp", "otp_attempts_nonneg", "attempts >= 0")
    for k in ("failures", "voice_failures", "dob_failures"):  # the lockout counters (I3, I4)
        pgconn.add_check(db, "customers", f"customers_{k}_nonneg", f"{k} >= 0")
    for cid, contact in DEMO_CONTACTS.items():
        db.execute("UPDATE customers SET contact=? WHERE id=? AND contact IS NULL", (contact, cid))
    refs.create_table(db)  # no backfill: refs are minted at creation; an old bank is wiped (scripts/scratch_reset), not migrated
    if pepper:
        for cid, dob in DEMO_DOBS.items():
            if db.execute("SELECT 1 FROM customers WHERE id=? AND dob_hash IS NULL", (cid,)).fetchone():
                salt = secrets.token_bytes(16)
                db.execute("UPDATE customers SET dob_salt=?, dob_hash=? WHERE id=?", (salt, _dob_hash(dob.isoformat(), salt, pepper), cid))


def _bank_tables(db: sqlite3.Connection) -> None:
    """The bank's tables, empty: what _seed fills, and what a one-shot copy into a new database writes into."""
    db.execute("CREATE TABLE IF NOT EXISTS customers(id TEXT PRIMARY KEY, salt BLOB, pin_hash BLOB, failures INT DEFAULT 0)")
    refs.create_table(db)
    db.execute("CREATE TABLE IF NOT EXISTS cards(card_id TEXT PRIMARY KEY, customer_id TEXT, last4 TEXT, kind TEXT, status TEXT)")
    for ddl in ACCOUNT_TABLES:
        db.execute(ddl)
    pgconn.add_unique(db, "card_orders_one_per_card", "card_orders", "card_id")  # "open" is "a row exists" (I5)
    pgconn.add_unique(db, "disputes_one_per_txn", "disputes", "txn_id")  # one dispute per transaction, past the route's check too


def _seed(db: sqlite3.Connection, creds: "SeedCredentials | None" = None):
    """The tables always; the sample customers only when `creds` is given, which only a hermetic in-process app does (tests, the
    simulator). A started service always begins empty: `python -m synapse.callstate seed-bank` inserts the bank."""
    with _immediate(db):  # the counts are read under the lock: two starts at once seed once
        _bank_tables(db)
        if db.execute("SELECT COUNT(*) FROM customers").fetchone()[0]:  # a restart: the bank on disk is the bank
            if creds and not db.execute("SELECT COUNT(*) FROM accounts").fetchone()[0]:  # a bank from before the account tables
                _insert_accounts(db)
            return
        if creds:
            _insert_seed(db, creds)


CUSTOMERS = bankdata.customers()  # the sample bank, from seed/sample-bank/customers.json
SEED_CARD_PLAN = bankdata.card_plan(CUSTOMERS)


class SeedCredentials(NamedTuple):
    """The keypad factors of the seeded customers: customer id -> PIN, and card id -> last four. Never logged."""
    pins: dict[str, str]
    last4: dict[str, str]


def new_seed_credentials(rows: list[dict] = CUSTOMERS) -> SeedCredentials:
    """Fresh random PINs and distinct card endings, one set per seeded bank."""
    plan = bankdata.card_plan(rows)
    last4: dict[str, str] = {}
    for card_id, _, _ in plan:
        while (v := f"{secrets.randbelow(10000):04d}") in last4.values():
            pass
        last4[card_id] = v
    return SeedCredentials({r["id"]: f"{secrets.randbelow(10000):04d}" for r in rows}, last4)


def seed_credentials(demo: bool) -> SeedCredentials | None:
    """None: a started service holds no customer, PIN or card nobody chose. Tests patch this to the simulator's fixture."""
    return None


DEMO_CALLERS = {r["id"]: r["name"] for r in CUSTOMERS}  # the demo simulator's names for the seed customers


ACCOUNT_TABLES = (
    "CREATE TABLE IF NOT EXISTS accounts(account_id TEXT PRIMARY KEY, customer_id TEXT, balance_cents INT)",
    "CREATE TABLE IF NOT EXISTS transactions(txn_id TEXT PRIMARY KEY, customer_id TEXT, posted TEXT, amount_cents INT, description TEXT)",
    "CREATE TABLE IF NOT EXISTS disputes(dispute_id INTEGER PRIMARY KEY AUTOINCREMENT, txn_id TEXT, customer_id TEXT, reason TEXT)",
    "CREATE TABLE IF NOT EXISTS card_orders(order_id INTEGER PRIMARY KEY AUTOINCREMENT, card_id TEXT, customer_id TEXT)")


def _insert_accounts(db: sqlite3.Connection, rows: list[dict] = CUSTOMERS):
    db.executemany("INSERT INTO accounts VALUES(?,?,?)", [(r["account"]["id"], r["id"], r["account"]["balance_cents"]) for r in rows])
    db.executemany("INSERT INTO transactions VALUES(?,?,?,?,?)",
                   [(t["id"], r["id"], t["posted"], t["amount_cents"], t["description"]) for r in rows for t in r["transactions"]])


def _insert_seed(db: sqlite3.Connection, creds: SeedCredentials, rows: list[dict] = CUSTOMERS):
    """The bank's seed rows, inside the caller's transaction: the seed-bank one-shot and the test reset share them."""
    seeded = []
    for cid, pin in creds.pins.items():
        salt = secrets.token_bytes(16)
        seeded.append((cid, salt, _scrypt(pin, salt)))
    db.executemany("INSERT INTO customers(id,salt,pin_hash) VALUES(?,?,?)", seeded)
    db.executemany("INSERT INTO cards VALUES(?,?,?,?,?)", [(card_id, cid, creds.last4[card_id], kind, "active") for card_id, cid, kind in bankdata.card_plan(rows)])
    _insert_accounts(db, rows)
    refs.ensure(db, {r["id"]: r["name"] for r in rows})  # a test reset keeps the refs it finds: the audit trail stays joinable


class SidRequired(HTTPException):
    """A worker request on a voice or chat+voice call carried no participant sid. The answer has a code a worker can match."""


class NotFound(HTTPException):
    """The plain 404 a caller route gives for a call it cannot serve; its chain outcome row says the registered "not found"."""
    audit_reason = "not found"

    def __init__(self):
        super().__init__(404)


class ConnectorRefused(HTTPException):
    """A connector gate refusal. `code` is the worker's reason (tool_cap, tool_tier ...): the worker reads it, never the words."""

    def __init__(self, detail: str, code: str):
        super().__init__(403, detail)
        self.code = code


class Reverify(HTTPException):
    """A request carried a new participant's sid: the verification is dropped and the answer says so."""


def http_memory_delete(base_url: str | None = None, transport: httpx.BaseTransport | None = None) -> Callable[[str], int]:
    """Delete one customer's saved memory through the memory service; returns the row count, raises on any failure.
    Over mutual TLS when TLS_CLIENT_DIR names this service's client identity, as the stack runs it."""
    base_url = base_url or os.environ.get("MEMORY_URL", "http://127.0.0.1:8801")
    headers = {"X-Staff-Token": token} if (token := read_token()) else {}  # none: memory answers 503, the forget stays partial
    cache = []  # the client, built on first use: startup never fails on the TLS client folder

    def client() -> httpx.Client:
        if not cache:
            t = transport
            if t is None and os.environ.get("TLS_CLIENT_DIR"):  # mutual TLS stays required: a bad folder raises, never plain
                from synapse.tls.client import ClientTls, RotatingTransport
                t = RotatingTransport(ClientTls.from_env())
            cache.append(httpx.Client(base_url=base_url, transport=t, timeout=5.0))
        return cache[0]
    try:
        client()
    except Exception as e:  # warn only; the first delete tries again and fails closed
        log.warning("memory delete client unavailable at startup (%s); forget will fail until TLS_CLIENT_DIR is usable",
                    type(e).__name__)

    def delete(customer_id: str) -> int:
        r = client().delete(f"/customers/{customer_id}/memory", headers=headers)
        r.raise_for_status()
        return int(r.json()["deleted"])
    return delete


class ClosedBody(BaseModel):
    """Why the worker's call ended. Only the worker's own reasons: never the caller's hang-up or the observer's end."""
    reason: str = Field(max_length=32)

    @field_validator("reason")
    @classmethod
    def _known(cls, v: str) -> str:
        if v not in WORKER_END_REASONS:
            raise ValueError("not a worker end reason")
        return v


class VerifyBody(BaseModel):
    customer_id: str = Field(max_length=64)
    pin: str = Field(max_length=64)
    card_last4: str = Field(max_length=16)


class RefBody(BaseModel):
    """Exactly one of a bank id or an opaque ref."""
    model_config = ConfigDict(extra="forbid")
    customer_id: str | None = Field(None, pattern=r"^C[0-9]{4}$")
    ref: str | None = Field(None, pattern=f"^{refs.REF.pattern}$")

    @model_validator(mode="after")
    def _one(self):
        if (self.customer_id is None) == (self.ref is None):
            raise ValueError("one of customer_id or ref")
        return self


class VoiceBody(BaseModel):
    customer_id: str = Field(pattern=r"^C[0-9]{4}$")
    embedding: list[float] = Field(min_length=EMBEDDING_DIM, max_length=EMBEDDING_DIM)

    @field_validator("embedding")
    @classmethod
    def _usable(cls, v):
        if not all(math.isfinite(x) for x in v) or not any(v):
            raise ValueError("invalid")  # the 422 handler answers with fixed text, never the value
        return v


class EnrolBody(BaseModel):
    consent: bool  # the spoken yes, classified by code in the worker; False is recorded as a decline and stores nothing
    embeddings: list[list[float]] = Field(default_factory=list, max_length=5)

    @field_validator("embeddings")
    @classmethod
    def _usable(cls, v):
        if any(len(e) != EMBEDDING_DIM or not all(math.isfinite(x) for x in e) or not any(e) for e in v):
            raise ValueError("invalid")  # fixed 422 text, never the value
        return v


class DobBody(BaseModel):
    dob: str = Field(pattern=r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")


class ChatStartBody(DobBody):
    customer_id: str = Field(pattern=r"^C[0-9]{4}$")


class ChatCodeBody(BaseModel):
    code: str = Field(pattern=r"^[0-9]{6}$")


class CallerChatStartBody(ChatStartBody):  # the caller page's routes refuse a field the page never sends
    model_config = ConfigDict(extra="forbid")


class CallerChatCodeBody(ChatCodeBody):
    model_config = ConfigDict(extra="forbid")


class ChatExpectBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["id", "dob", "code", "none"]


class VoiceClipBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    audio: str = Field(min_length=1)  # base64 PCM16; the body limit caps it


class MessageBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str = Field(min_length=1)  # the body limit caps it; past CHAT_MAX_CHARS the caller gets the fixed line, not a 422


class FeedbackBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    rating: int = Field(ge=1, le=5)
    comment: str = Field("", max_length=500)


class HandoffBody(BaseModel):
    to: str = Field(max_length=40)
    reason: Literal["caller_asked", "caller_need", "out_of_scope", "task_done", "other"] | None = None  # why the agent routed: a closed code


class JoinedBody(BaseModel):
    agent: str = Field(max_length=40)


class CallerJoined(BaseModel):
    sid: str = Field(min_length=1, max_length=64)  # the LiveKit participant sid the worker saw


class EntryBody(BaseModel):
    """Which line a call is for. The line decides the flow and its version, so a body that names `entry`, `flow`,
    `version` or `sha256` is refused (422). Other keys are still ignored: tests/test_callstate.py::
    test_create_call_ignores_a_body_that_names_a_room_an_agent_and_attributes and the red-team S11 probe send room
    and agent names on purpose and need them dropped, not refused."""
    model_config = ConfigDict(extra="ignore")
    line: str | None = Field(None, max_length=24, pattern=r"^[a-z][a-z0-9_]{0,23}$")
    to_number: str | None = Field(None, max_length=16, pattern=r"^\+[1-9][0-9]{6,14}$")  # the dialed number; picks a public line
    test: bool = False
    channel: Literal["voice", "chat"] = "voice"  # chat+voice only comes from the voice-leg route

    @model_validator(mode="before")
    @classmethod
    def no_flow_selector(cls, data):
        if isinstance(data, dict) and (bad := {"entry", "flow", "version", "sha256"} & data.keys()):
            raise ValueError(f"not a field of this request: {sorted(bad)[0]}")
        return data

    @model_validator(mode="after")
    def one_selector(self):
        if self.to_number is not None and self.line is not None:
            raise ValueError("name a line or a dialed number, not both")
        return self


class FlowEventBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    event: str = Field(max_length=48, pattern=f"^{EVENT_ID.pattern}$")  # anchored: pydantic searches, it does not fullmatch
    from_step: str = Field(max_length=24, pattern=f"^{STEP_ID.pattern}$")
    seq: int = Field(ge=0, le=100_000)
    away: bool = False  # the caller stayed silent after the worker asked if they were still there


class FlowHoldBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    reason: Literal[*flowstate.HOLD_REASONS]


class FlowStepBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    step: str = Field(max_length=24, pattern=f"^{STEP_ID.pattern}$")


class FlowEnteredBody(FlowStepBody):
    started: bool = False  # True: the step's line has started playing (its effects are not done yet)


class FlowSpokenBody(FlowStepBody):
    interrupted: bool
    chars: int = Field(ge=0, le=1_000_000)  # a count; the spoken text never reaches call-state
    offered: bool = False  # the caller heard the offer of a person that code says (flowstate.spoken)


READS = {"list_cards", "get_balance", "list_transactions"}  # actions that return data and move no flow


class ForgetConfirmBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    scope: Literal["voice", "everything"]


class ActionBody(BaseModel):
    model_config = ConfigDict(extra="forbid")  # an unknown key is a 422, never silently dropped
    # a per-call handle ("card-1"), checked against the call's own map, never the bank's card id; "" for list_cards
    card: str = Field("", max_length=64)  # wide enough that a probe is audited as an unknown card, not a 422
    txn: str = Field("", max_length=64)  # open_dispute: a "txn-N" handle from this call's list_transactions
    reason: str = Field("", max_length=200)  # open_dispute: the caller's words, stored as data


EXPORT_MAX_AGE = 120  # seconds; same as workers.connector_tools


_UNREAD = object()


def export_view():
    """The console's tools-only export, or None when it is unset, unreadable, malformed or stale. One age rule for every reader
    (a dead console's export is not trusted); a request reads it once and hands the view to the helpers below."""
    try:
        d = json.loads(Path(os.environ["TOOLS_EXPORT"]).read_text())
        if not -5 <= time.time() - float(d["exported_at"]) <= EXPORT_MAX_AGE:
            log.warning("tools export stale or from the future: its tools fall to the floor")
            return None
        if not (isinstance(d["tools"], list) and all(isinstance(t, dict) for t in d["tools"])):
            return None
        return d
    except (OSError, ValueError, KeyError, TypeError):
        return None


def _row(tool: str, view):
    """The export's row for a registered tool, or None. `view` is an export_view() result; left out, the export is read now."""
    d = export_view() if view is _UNREAD else view
    return next((t for t in d["tools"] if t.get("name") == tool), None) if d else None


def tool_ref(tool: str, view=_UNREAD) -> str:
    """The audit ref for a connector tool: its name only when the console export registers it, else the wildcard.
    The body is model input: an unregistered name never goes into a row."""
    return RegisteredRef(f"tool:{tool}") if _row(tool, view) else "tool:*"


def owner_need(tool: str, view=_UNREAD) -> str:
    """The owner's min_tier for a registered tool: tool -> connector from the tools-only export, tier from the owner connectors file.
    Anything missing or unreadable is "" (the table's strong_verified), never a worker's word."""
    try:
        from synapse.console.tools_api import load_connectors  # lazy: the console package stays out of call-state start-up
        return load_connectors(os.environ.get("CONSOLE_CONNECTORS_FILE"))[_row(tool, view)["connector"]].min_tier
    except (OSError, ValueError, KeyError, TypeError):  # unset env, unreadable export or file, unknown tool or connector
        return ""


def owner_class(tool: str, view=_UNREAD) -> str:
    """The owner's data_class for a registered tool, by owner_need's rule; anything missing or unreadable is personal."""
    try:
        from synapse.console.tools_api import load_connectors
        return load_connectors(os.environ.get("CONSOLE_CONNECTORS_FILE"))[_row(tool, view)["connector"]].data_class
    except (OSError, ValueError, KeyError, TypeError):
        return "personal"


def tool_connector(tool: str, view=_UNREAD) -> str | None:
    """The connector id behind a registered tool, from the tools-only export: the breaker key, never the worker's word. None
    when unset, unreadable, unknown or stale (a dead console's export is not trusted)."""
    row = _row(tool, view)
    return row.get("connector") if row else None


REQ = r"^[0-9a-f]{32}$"  # the worker's id for one logical connector call: its gate's grant and its report are matched by it


class ResultBody(BaseModel):
    tool: str = Field(max_length=64, pattern=r"^[a-z][a-z0-9_]*$")
    # unavailable: a transient fault only (connect, timeout, 502/503/504, deadline); cancelled: no verdict on the host (a barge-in,
    # or a gate whose answer never came back), never counted
    outcome: Literal["ok", "unavailable", "cancelled"]
    req: str = Field(pattern=REQ)


class ToolWriteBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    tool: str = Field(max_length=64, pattern=r"^[a-z][a-z0-9_]*$")
    version: str = Field(max_length=16)
    args: dict[str, str | int] = Field(max_length=6)  # checked against the pinned tool's params (check_args)


class ToolConfirmBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    pending: str = Field(pattern=r"^[0-9a-f]{16}$")


class ToolEventBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    tool: str = Field(max_length=64, pattern=r"^[a-z][a-z0-9_]*$")
    version: str = Field(max_length=16, pattern=r"^[a-z0-9]+$")
    outcome: Literal["ok", "refused", "bad_params", "rate_limited", "failed", "unavailable", "unknown", "over_limit"]
    latency_ms: int = Field(ge=0, le=600_000)


class ConnectorBody(BaseModel):
    tool: str = Field(max_length=64, pattern=r"^[a-z][a-z0-9_]*$")  # the registered tool's name
    need: str = Field("", max_length=32)  # accepted for old workers, ignored: the tier comes from owner_need()
    req: str = Field(pattern=REQ)


def call_facts(call: dict, studio: "StudioSnapshot | None" = None) -> CallFacts:
    return CallFacts(call["state"], call["customer_id"], call["pending_handoff"], call["pending"], call["handles"], call["record"],
                     bool(call.get("guard_locked")), agents=agent_view(call, studio), flow=(call.get("flow") or {}).get("name"),
                     calls_by_action=call.get("tool_calls") or {})


def pin_file_flow(resolved, studio: "StudioSnapshot | None"):
    """A flows/ line's agents, pinned from the bundle (file_flow_pins)."""
    return replace(resolved, agents=file_flow_pins(resolved.doc, studio) or None)


def file_flow_pins(doc, studio: "StudioSnapshot | None") -> dict:
    """A flows/ document's agents, pinned from the bundle as a studio flow's locks pin them: each agent the bundle holds
    active, after the document is checked against the bundle's agents. An agent it lacks makes the flow unable to run, and
    that fault goes to a person (LineUnavailable)."""
    names = {s.agent for s in doc.steps.values() if s.type == "agent"}
    cat = studio.flow_catalogue() if studio is not None else None
    if cat is not None and not validate(doc, cat).ok:  # what its agents may do, as the bundle defines them now
        raise LineUnavailable("flow does not validate")
    try:
        pins = studio.pin_named(names) if studio is not None else {}
    except (PinError, KeyError, ValueError) as e:  # an agent the bundle cannot pin: the line cannot run
        raise LineUnavailable("agent not pinned") from e
    if names - pins.keys():
        raise LineUnavailable("agent not pinned")
    return pins


def hop_target(flow: str, studio: "StudioSnapshot | None", flows: Flows):
    """A call step's target, (version, sha256, doc, pin), in flow.store.call_targets' order: the studio's active flow with
    its own pin, then flows/, whose agents are pinned from the bundle as a flows/ line's are at start. None: the handoff
    cannot start (the step's error edge)."""
    found = getattr(studio, "call_target", lambda f: None)(flow)
    if found is not None:
        return found[1]
    if not (active := flows.active(flow)):
        return None
    try:
        pins = file_flow_pins(active[2], studio)
    except LineUnavailable:
        return None
    return (*active, {"agents": pins} if pins else None)


def pinned_agents(call: dict) -> dict:
    return ((call.get("flow") or {}).get("studio") or {}).get("agents") or {}


def agent_ref(call: dict, name: str) -> str | None:
    """The audit ref of an agent pinned on this call. Any other name is model input: no ref."""
    return RegisteredRef(f"agent:{name}") if name in pinned_agents(call) else None


def routing_queue(call: dict, name: str) -> str | None:
    """The queue the agent's pinned definition names."""
    d = (pinned_agents(call).get(name) or {}).get("definition") or {}
    return (d.get("routing") or {}).get("queue")


def intent_of(call: dict, name: str) -> str:
    """What the call is now about: the agent's menu."""
    if name == FRONT_DOOR:
        return ""
    d = (pinned_agents(call).get(name) or {}).get("definition") or {}
    return (d.get("routing") or {}).get("menu") or d.get("title") or name


def defined_pin(call: dict, name: str) -> dict:
    """The audit's prompt fields for an agent pinned from the studio; empty when the call pinned none of that name."""
    p = pinned_agents(call).get(name)
    return {} if p is None else {"prompt_id": name, "prompt_version": p["version"], "prompt": f"{name}/{p['version']}",
                                 "prompt_sha256": p["sha256"], "system_sha256": p["system_sha256"]}


def agent_view(call: dict, studio: "StudioSnapshot | None") -> AgentView | None:
    """The call's pinned agents for the policy; None (no agent at all) for a call that pinned none. The kill switch
    and a disabled agent version apply at the next request (studiokill), read from the live snapshot."""
    pinned = pinned_agents(call)
    if not pinned:
        return None
    if studio is not None:
        studio.check_reload()
    return AgentView(pinned, studio.disabled_agents(pinned) if studio is not None else frozenset(pinned))


PURGE_BATCH = 50  # calls per app-lock hold
MAX_RETENTION_DAYS = 36500  # 100 years: effectively never, and far from datetime overflow


def blank_cached(store: Store, call_id: str, call: dict) -> None:
    """Blank the cached copy of every transcript line the DB purge just blanked (same seq, text now empty), so a later save
    cannot write purged text back. Driven by the DB row, not by re-judging each cached `at`: a bad cached `at` cannot leave text."""
    row = store.conn.execute("SELECT transcript FROM calls WHERE id=?", (call_id,)).fetchone()
    gone = {l["seq"] for l in json.loads(row[0]) if "seq" in l and l.get("text") == ""} if row else set()
    for l in call.get("transcript") or []:
        if l.get("seq") in gone and l.get("text"):
            l["text"] = ""


async def purge_loop(store: Store, lock, audit, calls: dict, now=lambda: datetime.now(timezone.utc)) -> None:
    """Daily retention purge of chat text (CHAT_RETENTION_DAYS, an int >= 1, else 30; capped at MAX_RETENTION_DAYS). Runs in a thread, PURGE_BATCH calls per
    app-lock hold (the store's one connection is shared with the request threads) and blanks the in-memory `calls` cache in the
    same step, so a later save cannot write the text back. `audit` takes a row: counts only, none when all are 0."""
    def run():
        try:
            days = int(os.environ.get("CHAT_RETENTION_DAYS", "30"))
        except ValueError:
            days = 0
        if days < 1:  # 0 or less would wipe live chat
            logging.getLogger(__name__).warning("CHAT_RETENTION_DAYS must be an integer >= 1: using 30")
            days = 30
        if days > MAX_RETENTION_DAYS:  # a huge value overflows the date maths and the purge would never run
            logging.getLogger(__name__).warning("CHAT_RETENTION_DAYS above %d: using %d", MAX_RETENTION_DAYS, MAX_RETENTION_DAYS)
            days = MAX_RETENTION_DAYS
        n = {"chat_inbound": 0, "transcript_lines": 0, "events": 0}
        # failed: calls, batches or sweeps that raised (a poison row must not stop the rest). malformed: chat lines/events kept because
        # their `at` is missing or not a timestamp. A permanent malformed row is not a failure, so it does not make the outcome "error".
        failed = malformed = 0

        def purge(ids) -> int | None:  # one batch under one lock hold. None: the DB step failed, nothing changed. Else the cached calls not blanked
            nonlocal malformed
            with lock:
                try:
                    got = store.purge_chat_text(now(), days, ids)
                except Exception as e:  # counted and audited by the caller; the class is logged here
                    log.warning("chat purge: batch failed: %s", type(e).__name__)
                    return None
                malformed += got.pop("malformed")
                try:  # retention: an ended call's graph threads (its replay history) go once it is past the window
                    store.drop_checkpoints(store.ended_ids(ids, now().timestamp() - days * 86400))
                except Exception as e:
                    log.warning("chat purge: checkpoints not dropped: %s", type(e).__name__)
                for k, v in got.items():  # the DB step committed: count it whatever the cache step does
                    n[k] += v
                bad = 0
                for cid in ids:
                    if c := calls.get(cid):
                        try:
                            blank_cached(store, cid, c)
                        except Exception as e:
                            log.warning("chat purge: cached call %s not blanked: %s", cid, type(e).__name__)
                            bad += 1
                return bad
        with lock:
            try:
                n["chat_inbound"] += store.purge_old_inbound(now(), days)  # first: every old row, orphans included
                store.purge_old_tries(now(), days)  # same window, one sweep: no call row retention exists to follow
                store.purge_old_review_payloads(now(), days)  # a review's read-back and the caller's words: same window
            except Exception as e:
                log.warning("chat purge: old rows not swept: %s", type(e).__name__)
                failed += 1
            try:
                ids = store.call_ids()
            except Exception as e:  # the sweep above may have committed: still audit it
                log.warning("chat purge: call list unreadable: %s", type(e).__name__)
                ids, failed = [], failed + 1
        for i in range(0, len(ids), PURGE_BATCH):  # the lock is free between batches
            batch = ids[i:i + PURGE_BATCH]
            if (bad := purge(batch)) is None:  # retry call by call so one bad row costs only its own call
                bad = sum(1 if (r := purge([cid])) is None else r for cid in batch)
            failed += bad
        if failed or malformed:  # counts only, never text
            logging.getLogger(__name__).warning("chat purge: %d call(s) or sweep(s) failed; %d chat line(s) or event(s) kept for a missing or malformed timestamp",
                                                failed, malformed)
        if any(n.values()) or failed or malformed:
            with lock:
                audit([{"ts": datetime.now(timezone.utc).isoformat(timespec="seconds"), "call_id": None, "customer_id": None,
                        "action": "chat_purge", "outcome": "error" if failed else "ok",
                        "reason": " ".join(f"{k}={v}" for k, v in n.items()) + (f" failed={failed}" if failed else "") + (f" malformed={malformed}" if malformed else "")}])
    while True:
        try:
            await asyncio.to_thread(run)
        except Exception as e:  # try again tomorrow; the class only, a database message can quote a row
            log.error("chat purge failed: %s", type(e).__name__)
        await asyncio.sleep(86400)


def _chan(line: dict) -> dict:
    return {"channel": line["channel"]} if line.get("channel") else {}  # a turn's own channel (chat+voice calls) beats its call's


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
    out += [("call.transcript", {"who": l["who"], "text": l["text"], "seq": l["seq"], "final": l.get("final", True), **_chan(l),
                                 **({"seg": l["seg"]} if l.get("seg") else {}), **({"truncated": True} if l.get("truncated") else {}),
                                 **({"tools": t} if (t := tool_results(l)) else {}), **transcript_sources(l), **person_of(l)})
            for l in work.get("transcript") or [] if l["seq"] > last]
    was = {l["seq"]: bool(l.get("truncated")) for l in before.get("transcript") or []}
    out += [("call.transcript_cut", {"who": l["who"], "seq": l["seq"]}) for l in work.get("transcript") or []
            if l.get("truncated") and was.get(l["seq"]) is False]
    old = {l["seq"]: (l["text"], l.get("final", True)) for l in before.get("transcript") or []}
    out += [("call.transcript_update", {"who": l["who"], "seq": l["seq"], "text": l["text"], "final": l.get("final", True), **_chan(l)})
            for l in work.get("transcript") or [] if l["seq"] in old and old[l["seq"]] != (l["text"], l.get("final", True))]
    if work["state"] == "ended" and before["state"] != "ended":
        cue_state.end(work["id"])  # the call's cue window goes with it
        out.append(("call.ended", {"reason": work.get("ended_reason")}))
    return out


def token_ok(presented: str, stored_hash: str) -> bool:
    return hmac.compare_digest(hashlib.sha256(presented.encode()).hexdigest(), stored_hash)


# call id -> the worker credential this request passed the token check with; mutate checks it again under the lock
WORKER_AUTH: contextvars.ContextVar[dict | None] = contextvars.ContextVar("worker_auth", default=None)


class WorkerAuthBox:
    """ASGI: one WORKER_AUTH box per request, made on the loop so the threadpool copies of the context share it."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        token = WORKER_AUTH.set({})
        try:
            await self.app(scope, receive, send)
        finally:
            WORKER_AUTH.reset(token)


ENROL_SAMPLES = 3  # clips averaged into one template
FLAG_ROWS = {"POST /test/reset_bank", "GET /demo/simulator", "GET /staff/simulator/phone/{call_id}", "POST /calls/{call_id}/chat/expect", "POST /calls/{call_id}/chat/voice",
             "POST /calls/{call_id}/caller/chat/verify/start", "POST /calls/{call_id}/caller/chat/verify/code", "GET /calls/{call_id}/caller/demo-phone"}  # rows whose route exists only behind an env flag


def policy_for(app) -> dict:
    """The shared table, minus a MOUNT entry for a mount this app does not have (no SDK_DIST) and the test-posture route when absent."""
    mounts = {f"MOUNT {r.path or '/'}" for r in app.routes if type(r).__name__ == "Mount"}
    return {k: v for k, v in policies.CALLSTATE.items()
            if (not k.startswith("MOUNT ") or k in mounts) and (k not in FLAG_ROWS or k in app.state.routes)
            and (k not in ESCALATION_ROUTES or k in app.state.routes)}


def check_registered(app) -> None:
    """Startup refuses a route with no policy row (or a row with no route), in every mode; names the routes."""
    present = policy_for(app)
    routes = {k: v for k, v in app.state.routes.items() if k in present or not k.startswith("MOUNT ")}
    check_routes(app, routes)
    check_alignment(routes, present)  # a route the identity table lacks must show here, so it is not filtered by `present`


def create_app(dispatcher: Dispatcher | None = None, audit_path: str | None = None,
               hop_limit: int | None = None, limiter: CallLimiter | None = None,
               clock: Callable[[], float] = time.monotonic,
               tracer_provider: TracerProvider | None = None, state_db: str | None = None, *,
               audit_chain: Chain | None = None, strict_identity: bool = False,
               flows_root: Path | None = None, prompts_root: Path | None = None,
               lister: RoomLister | None = None, watch: bool = True, dispatch_sleep: Callable[[float], None] = time.sleep,
               voiceprints: VoicePrints | None = None, voice_threshold: float | None = None,
               dob_pepper: str | None = None, memory_delete: Callable[[str], int] | None = None,
               guard_profile: GuardProfile = RUNTIME_GUARD, wall_clock: Callable[[], float] = time.time,
               otp_sender: CodeSender | None = None, studio_snapshot: "StudioSnapshot | None" = None,
               score_sink: ScoreSink | None = None,
               store_backend: str | None = None, seed_creds: SeedCredentials | None = None) -> FastAPI:
    lk_key = os.environ.get("LIVEKIT_API_KEY")  # the key id: config, not a credential
    lk_secret = (lk := secret_from_env("LIVEKIT_API_SECRET", required=False)) and lk.reveal()
    if not lk_key or not lk_secret:
        raise ValueError("LIVEKIT_API_KEY and LIVEKIT_API_SECRET must be set")
    if len(lk_secret) < 32:
        raise ValueError("LIVEKIT_API_SECRET must be at least 32 characters")
    dispatcher = dispatcher or LiveKitDispatcher(lk_key, lk_secret)
    audit_path = Path(audit_path or os.environ.get("AUDIT_LOG", "results/audit.jsonl"))
    audit_path.parent.mkdir(parents=True, exist_ok=True)
    if audit_path.exists():
        audit_path.chmod(0o600)  # customer ids sit in clear: owner-only, also for a file an older version made 0644
    if hop_limit is None:
        hop_limit = env_setting("HANDOFF_HOP_LIMIT", "6", int, 1)
    elif hop_limit < 1:
        raise ValueError("hop_limit must be at least 1")
    handoff_timeout = env_setting("HANDOFF_TIMEOUT", "10", float, 0)  # seconds a requested handoff may wait for its join
    service = ServiceAlerts.create(AlertSettings.from_env(), clock)  # whether call starts get an agent, for the staff alerts

    if dob_pepper is not None and len(dob_pepper) < 32:
        raise ValueError("DOB_PEPPER must be at least 32 characters")  # the value is never echoed
    if voice_threshold is None:
        voice_threshold = env_setting("VOICEPRINT_THRESHOLD", str(DEFAULT_THRESHOLD), float, 0, 1)
    if not 0 < voice_threshold < 1:
        raise ValueError("the voiceprint threshold must be between 0 and 1")
    log.info("voiceprint threshold %.2f (%s)", voice_threshold, "default, untuned" if voice_threshold == DEFAULT_THRESHOLD else "configured")
    lock_window = env_setting("VOICE_LOCK_WINDOW", "900", float, 0)  # seconds until a failure count lapses
    seeded = voiceprints is None
    if voiceprints is None:
        voiceprints = VoicePrints()  # fails closed: nobody is enrolled unless the sealed seed loads
        seed, key_file = os.environ.get("VOICEPRINT_SEED"), os.environ.get("VOICEPRINT_KEY_FILE")
        if seed:
            # bound to the file even when it is absent or refused: a store written later is read, and an erasure acts on the
            # file (a file that still does not open fails the erasure as partial, never a false "done")
            voiceprints = VoicePrints(path=Path(seed), key_file=key_file)
            if Path(seed).exists():
                try:
                    voiceprints = VoicePrints.load(Path(seed), key_file)
                except Exception as e:
                    log.error("voiceprint seed refused: %s; nobody matches and an erasure ends partial until it opens", type(e).__name__)

    memory_delete = memory_delete or http_memory_delete()

    transport = os.environ.get("CALLER_TRANSPORT", "webrtc")
    if transport not in ("webrtc", "moq"):
        raise ValueError(f"CALLER_TRANSPORT must be webrtc or moq, got {transport!r}")

    rate = env_setting("CALL_RATE_LIMIT", "20", int, 1)
    window = env_setting("CALL_RATE_WINDOW", "60", float, 0)
    cap = env_setting("MAX_CONCURRENT_CALLS", "12", int, 1)
    max_clients = env_setting("CALL_LIMIT_MAX_CLIENTS", "10000", int, 1)
    per_client = env_setting("MAX_CALLS_PER_CLIENT", "3", int, 1)
    per_peer = env_setting("MAX_CALLS_PER_PEER", "3", int, 1)  # live calls per customer-gateway peer
    escalations_per_hour = env_setting("ESCALATIONS_PER_PEER_HOUR", "10", int, 1)  # new escalations per peer per hour; sized for a shared (NAT) address
    escalations_global = env_setting("ESCALATIONS_GLOBAL_HOUR", "120", int, 1)  # new escalations per hour across everyone: the ceiling
    token_ttl = env_setting("CALL_TOKEN_TTL", "600", float, 60, 3600)
    connector_cap = env_setting("CONNECTOR_MAX_CALLS", "5", int, 1)  # connector tool calls one call may make
    rules = review_rules.load()  # a malformed rules file stops the start: a dropped rule would let an action run unreviewed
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
    chat_verify = os.environ.get("SYNAPSE_CHAT_VERIFY") == "1"  # the worker may ask for a secret in chat; off: a number is always refused
    sender = otp_sender if otp_sender is not None else sender_from_env(os.environ)  # tests inject one
    if chat_verify and sender is None:  # fail closed: a code nobody can receive is a dead verification path
        raise ValueError("SYNAPSE_CHAT_VERIFY=1 needs a one-time code sender: set OTP_SENDER (demo_phone in the demo stack)")
    chat_raw: dict[tuple[str, int], tuple[str, str | bytes, float]] = {}  # (call, row id) -> (kind, raw text or spoken PCM, expiry); memory only, never stored
    demo_seed = os.environ.get("SYNAPSE_DEMO_SEED") == "1"  # likewise: without it /demo/simulator does not exist
    seed_creds = seed_creds or seed_credentials(demo_seed)  # explicit only for a hermetic in-process app (tests, the simulator)
    voice_enrol = os.environ.get("SYNAPSE_VOICE_ENROL") == "1"  # off by default: the route answers 404 without it
    simulator = os.environ.get("SYNAPSE_SIMULATOR") == "1"  # demo only: the phone panel route
    reset_token = ((rt := secret_from_env("TEST_RESET_TOKEN", required=False)) and rt.reveal() or "") if test_posture else ""
    if test_posture and len(reset_token) < 32:
        raise ValueError("TEST_RESET_TOKEN must be set to at least 32 characters when SYNAPSE_TEST_POSTURE=1")
    # test posture only: a bank read (list_cards, balance, transactions) answers this many seconds late, so the slow-tool filler
    # can be measured end to end. Set without the posture it refuses to start; an unset value is no delay.
    read_delay_raw = os.environ.get("TEST_READ_DELAY", "")
    read_delay = 0.0
    if read_delay_raw:
        try:
            read_delay = float(read_delay_raw)
        except ValueError:
            read_delay = math.nan
        if not test_posture or not 0 < read_delay <= 10:
            raise ValueError("TEST_READ_DELAY is a number of seconds from 0 to 10 and needs SYNAPSE_TEST_POSTURE=1")
    limiter = limiter or InMemoryCallLimiter(rate, window, cap, token_ttl, max_clients, per_client,
                                             max_per_peer=per_peer, escalations_per_hour=escalations_per_hour,
                                             escalations_global_hour=escalations_global)
    if live := getattr(limiter, "live", None):  # concurrency against MAX_CONCURRENT_CALLS for Grafana
        otel.gauge(__name__, "synapse.calls.active", live, unit="{call}")
        otel.gauge(__name__, "synapse.calls.capacity", lambda: getattr(limiter, "max_concurrent", None), unit="{call}")
    # the customer gateway names its real client in X-Synapse-Peer; only a request carrying this shared token is believed. It
    # reaches call-state as `browser` (no client certificate, compose.demo-mtls.yaml), so mTLS cannot tell it apart
    peer_want = None
    if peer_file := os.environ.get("CUSTOMER_PEER_TOKEN_FILE", ""):
        try:
            peer_want = read_secret_file(peer_file, entry="CUSTOMER_PEER_TOKEN_FILE").reveal().encode()
        except ConfigError as e:
            log.warning("peer keys ignored: CUSTOMER_PEER_TOKEN_FILE %s", getattr(e, "why", "cannot be read"))
        if peer_want is not None and len(peer_want) < 32:
            peer_want = None
            log.warning("peer keys ignored: CUSTOMER_PEER_TOKEN_FILE is shorter than 32 characters")
    peer_salt = secrets.token_bytes(32)  # per process: a peer key means nothing outside this process and is never stored

    def peer_key(request):
        """The keyed hash of the gateway's client, or None (header absent, token wrong or unset): then today's key alone."""
        tok, peer = request.headers.get("x-synapse-peer-token", ""), request.headers.get("x-synapse-peer", "")
        if peer_want is None or not 1 <= len(peer) <= 64 or len(tok) > 256 or not hmac.compare_digest(tok.encode(), peer_want):
            return None
        return hmac.new(peer_salt, peer.encode(), hashlib.sha256).hexdigest()

    lister = lister or LiveKitRoomLister(lk_key, lk_secret)

    @asynccontextmanager
    async def lifespan(_):
        timedlock.register_pool_gauges()
        task = asyncio.create_task(app.state.watcher.run()) if watch else None
        if (eng := getattr(app.state, "escalation", None)) is not None:  # only with ESCALATION_HUMANS=1
            app.state.stop_ticker = staff_escalation.start_ticker(eng, alerts=lambda: staff_monitor.view(ctx, eng))
        purge = asyncio.create_task(purge_loop(store, lock, lambda rows: write_rows(rows), calls))
        drain = asyncio.create_task(scores.run()) if hasattr(scores, "run") else None
        try:
            yield
        finally:
            purge.cancel()
            if drain:
                drain.cancel()
                await scores.aclose()
            if hasattr(app.state, "stop_ticker"):  # a lifespan replaces on_startup/on_shutdown handlers, so the ticker lives here
                app.state.stop_ticker()
            if task:
                task.cancel()
            if hasattr(lister, "aclose"):
                await lister.aclose()
            if hasattr(dispatcher, "close"):
                await asyncio.to_thread(dispatcher.close)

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
    decider = Decider("callstate", chain=audit_chain, strict_identity=strict_identity, narrow=narrow_pinned)
    id_mode = agent_identity.settings()  # off | log | strict (default), read once: a bad value stops startup
    observer_kinds = interventions.allowed_kinds(os.environ.get("OBSERVER_INTERVENTIONS", ""))  # read once; a bad list stops startup

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.decider, app.state.chain = decider, audit_chain  # exposed for tests
    routes = {**CALLSTATE_ROUTES, **(ESCALATION_ROUTES if os.environ.get("ESCALATION_HUMANS") == "1" else {}), **({"POST /test/reset_bank": RouteSpec("test.reset_bank", frozenset({"internal"}), static=True)} if test_posture else {}),
              **({"GET /demo/simulator": RouteSpec("staff.demo_simulator", frozenset({"internal"}), static=True)} if demo_seed else {}),
              **({"GET /staff/simulator/phone/{call_id}": RouteSpec("staff.simulator_phone", frozenset({"internal"}), static=True)} if simulator else {}),
              **({"POST /calls/{call_id}/chat/expect": RouteSpec("call.chat_expect", frozenset({"internal"})),
                  "POST /calls/{call_id}/caller/chat/verify/start": RouteSpec("call.caller_verify_start", frozenset({"public"})),
                  "POST /calls/{call_id}/caller/chat/verify/code": RouteSpec("call.caller_verify_code", frozenset({"public"})),
                  "POST /calls/{call_id}/chat/voice": RouteSpec("call.chat_send", frozenset({"public"}))} if chat_verify else {}),
              **({"GET /calls/{call_id}/caller/demo-phone": RouteSpec("call.demo_phone", frozenset({"public"}))} if simulator else {})}
    app.state.routes = routes  # the shared table plus the posture route only while it exists
    app.add_middleware(DecisionGuard, starlette_app=app, routes=routes, decider=decider)
    app.add_middleware(BodyLimit, limit=MAX_BODY, wide=(VOICE_ROUTE, MAX_VOICE_BODY),
                       overrides={("POST", r"/calls/(?P<call_id>[0-9a-f]{32})/transcript"): TRANSCRIPT_MAX_BODY,
                                  ("PATCH", r"/calls/(?P<call_id>[0-9a-f]{32})/transcript/\d+"): TRANSCRIPT_MAX_BODY,
                                  ("POST", r"/calls/(?P<call_id>[0-9a-f]{32})/escalate"): ESCALATE_MAX_BODY,
                                  ("POST", r"/calls/(?P<call_id>[0-9a-f]{32})/chat/voice"): CHAT_VOICE_MAX_BODY},
                       on_refused=lambda m, size, h: refuse_oversize(m["call_id"], size, h.get(b"authorization", b"").decode("latin-1")))
    app.add_middleware(WorkerAuthBox)  # outside every route and the body cap
    app.add_middleware(timedlock.SiteScope)  # the lock metrics name the route that took the lock
    scores = score_sink or langfuse_score_sink()  # the observer's signals, forwarded as Langfuse scores with this service's key
    if provider := tracer_provider or make_provider("callstate"):
        trace_requests(app, "callstate", provider, stored_trace=lambda cid: stored_trace(cid), adopt=lambda *a: adopt_trace(*a))
        use_moments(provider, lambda cid: stored_trace(cid))  # escalation.move / escalation.route run here, the tick off any request

    @app.exception_handler(RequestValidationError)
    def invalid(request, exc):  # fixed text: a 422 never echoes the caller's or the model's input
        set_outcome("refused", "invalid request")
        return JSONResponse({"detail": "invalid request"}, status_code=422)

    @app.exception_handler(staff_escalation.Refused)
    def esc_refused(request, exc):
        return staff_escalation._fail(exc.detail)

    @app.exception_handler(ConnectorRefused)
    def connector_refused(request, exc):
        return JSONResponse({"detail": exc.detail, "code": exc.code}, status_code=403)

    @app.exception_handler(SidRequired)
    def sid_required(request, exc):
        return JSONResponse({"detail": "caller sid required", "code": "caller_sid_required"}, status_code=403)

    @app.exception_handler(Reverify)
    def reverify(request, exc):
        return JSONResponse({"detail": "reverify", "reverify": True}, status_code=409)

    @app.middleware("http")
    async def reported_model(request: Request, call_next):
        """The model id the worker runs its agents on (X-Synapse-Model, a checked shape): a label on the graph engine's
        call.delta rows and node spans only. It grants nothing and is never stored anywhere else."""
        m = request.headers.get(MODEL_HEADER, "")
        token = graphexec.MODEL.set(m if MODEL_ID.fullmatch(m) else None)
        k = request.headers.get(COST_HEADER, "")  # the call's spend so far: a label on the same rows, never a grant
        cost = graphexec.COST.set(float(k) if COST_USD.fullmatch(k) and float(k) <= 1000 else None)
        try:
            return await call_next(request)
        finally:
            graphexec.MODEL.reset(token)
            graphexec.COST.reset(cost)

    @app.middleware("http")
    async def only_known_hosts(request: Request, call_next):
        # stops DNS rebinding: a rebound name reaches this service with its own Host. Starlette's TrustedHostMiddleware
        # drops the port before comparing, so it cannot check the port; this compares the whole header.
        if request.headers.get("host", "").lower() not in allowed_hosts:
            return JSONResponse({"detail": "forbidden"}, status_code=403)
        return await call_next(request)

    store = Store(state_db or os.environ.get("STATE_DB", "results/state.db"), store_backend)
    flow_exec = os.environ.get("FLOW_EXEC")
    if flow_exec == "graph" and store.backend != "postgres":
        store.close()
        raise RuntimeError("FLOW_EXEC=graph needs STORE_BACKEND=postgres: the graph engine keeps its checkpoints in the "
                           "store's own transaction, and SQLite has no saver that can join it")
    # the graph engine: one compiled graph per (flow, sha256), shared by every call; None while FLOW_EXEC is not graph
    graphs = app.state.graphs = graphhost.GraphCache(hosted=True) if flow_exec == "graph" else None
    lock = store.lock  # one RLock for the one shared connection: writes that take only store.tx() (signals, interventions) serialise with the routes too
    bank = store.conn
    with store.migrating():  # Postgres: one startup at a time across processes (K_MIGRATE); each step is its own K_WRITE transaction
        hitl.init(bank)
        _seed(bank, seed_creds)
        _migrate(bank, dob_pepper, wall_clock())
    if seeded:  # the operator's sealed seed is the demo roster's enrolment: it carries consent, once (an erased customer has no template to re-consent)
        with store.tx():
            for (cid,) in bank.execute("SELECT id FROM customers").fetchall():
                if voiceprints.has(cid) and not bank.execute("SELECT 1 FROM voice_consent WHERE customer_id=?", (cid,)).fetchone():
                    bank.execute("INSERT INTO voice_consent(customer_id, call_id, granted_at) VALUES (?,?,?)", (cid, "seed", time.time()))
    calls: dict[str, dict] = store.load_calls()  # a cache of the store; the store is the record

    def note_identity(call_id: str, cid: str | None) -> None:
        """The verified customer's name and registered contact, for this call's trace export to mask. Export only: nothing
        here changes the call. A read that fails marks the call so its caller text is withheld from export."""
        if not cid:
            return
        try:
            row = bank.execute("SELECT contact FROM customers WHERE id=?", (cid,)).fetchone()
            items = [("name", next((c.get("name") for c in CUSTOMERS if c.get("id") == cid), None)), ("phone", row[0] if row else None)]
        except Exception as e:
            log.error("trace identity read failed: %s", type(e).__name__)
            items = None
        note_call_identity(call_id, items)

    for c in calls.values():  # a restarted call-state masks its live calls' callers too
        note_identity(c["id"], c["customer_id"])
    # each cached call's row version: a change claims the next one (store.claim), so a row written by anything but this cache is
    # refused, not overwritten. The retention purge does not count: it blanks the cache in the same lock hold
    vers: dict[str, int] = store.vers()
    for c in calls.values():  # a handoff that was waiting gets a fresh window: the old clock reading died with the process
        c["pending_at"] = clock()
        if c.get("channel") == "chat":  # a chat keeps the time since its last accepted line (or since it opened) across a restart
            c["chat_ok"] = clock() - max(0.0, time.time() - (c.get("last_message_at") or c["created_at"]))
    # a customer row read that a write follows (PIN, voice and DOB counters): locked on Postgres. Today K_WRITE already orders
    # every write; the row lock is what keeps these counters right once calls run in parallel (lock-design ladder rung 2)
    for_update = " FOR UPDATE" if store.backend == "postgres" else ""
    suspect: dict[str, tuple[dict, int]] = {}  # call id -> (copy, version) of a change whose COMMIT reply was lost
    app.state.suspect = suspect  # exposed for tests
    deferred: list[dict] | None = None  # audit rows held until the write that they describe has committed
    moved: list[str] = []  # steps an action just moved its call to; the action's audit row takes it (under the lock)
    app.state.bank, app.state.calls, app.state.lock = bank, calls, lock  # exposed for tests
    app.state.limiter, app.state.vers = limiter, vers  # exposed for tests
    breaker = app.state.breaker = Breaker()  # one per call-state process, memory only; exposed for tests and the console read
    service.breakers, service.connector_reports, service.export_age = breaker.states, breaker.recent, tools_export_age
    # the limiter forgets a restart, so refill it from the stored calls, oldest first; each keeps its remaining life
    for c in calls.values():
        limiter.restore(c["id"], c["client"], clock() - max(0.0, time.time() - c["created_at"]), c["caller_joined"])
    app.state.store = store
    store.secrets_of = lambda cid: (calls[cid].get("keypad_token") or "", calls[cid].get("worker_token") or "") if cid in calls else ()
    store.vocab_of = lambda cid: call_vocab(calls[cid]) if cid in calls else None
    app.state.finish = lambda *a: finish(*a)  # exposed for tests
    app.state.chat_raw = chat_raw  # exposed for tests
    raw_lock = threading.Lock()
    chat_left: dict[str, float] = {}  # call id -> clock time its caller's last chat stream closed (chat_routes); memory only
    chat_streams: dict[str, int] = {}  # call id -> its open caller chat streams (chat_routes); memory only

    def chat_open(cid) -> bool:
        """The caller's chat page is there: a stream open, or closed less than CHAT_GONE ago (a reload). Memory only, so after
        a restart a page that does not reconnect counts as gone."""
        return bool(chat_streams.get(cid)) or clock() - chat_left.get(cid, -math.inf) <= CHAT_GONE

    def cref(cid):
        """The opaque ref an audit row carries for a bank id; None when it has none, never the clear id. No cache: seed-callers
        writes the same file from another process."""
        with lock:  # the shared connection (RLock: audit runs inside and outside it)
            return refs.ref_of(bank, cid)

    if audit_chain is not None:  # chain rows carry the ref too: one wrap covers the Decider, system and fold rows
        chain_write = audit_chain.write
        audit_chain.write = lambda e, known=frozenset(): chain_write(e.model_copy(update={"customer": cref(e.customer)}) if e.customer else e, known)

    def audit(call, action, outcome, reason="", card_id=None, suppressed=0, size=None, actor=None, staff=None, admitted_by=None, customer_class=None, rules=None, policy=None, turn=None, evidence=None, rule=None, route_reason=None, fields=None):
        set_outcome(outcome, reason)
        row = {"ts": datetime.now(timezone.utc).isoformat(timespec="seconds"), "call_id": call["id"],
               "customer_id": cref(call["customer_id"]), "action": action, "outcome": outcome, "reason": reason}
        if call["id"] is not None:  # a row about a call carries that call's trace id (null when untraced); refusal rows keep their shape
            row["trace_id"] = call.get("trace_id")
        if card_id is not None:  # the bank's internal card id, never a card number
            row["card_id"] = card_id
        if size is not None:  # bytes of a refused body; the body itself is never kept
            row["size"] = size
        if actor:  # a staff identity acting outside any call
            row["actor"] = actor
        if staff:  # the staff member the console vouched for (staff id, role): checked shapes only
            row.update(staff)
        if customer_class:  # a staff-typed id no customer has: the class, never the text
            row["customer_class"] = customer_class
        if who := (PEER_AGENT.get() or {}).get("agent"):  # the certificate's identity (`agent`), never the X-Synapse-Agent claim
            row["agent"] = who
            if via := PEER_AGENT.get().get("via"):  # the certificate that relayed it (`mcp`): a closed identity, never erased
                row["via"] = via
            if (acting := getattr(call.get("record"), "active", None)) and isinstance(acting, str):  # the specialist active now; `agent` stays the certificate's name
                row["acting_agent"] = acting
                row.update(prompt_pin(acting, Path(prompts_root or PROMPTS_ROOT)) or defined_pin(call, acting))  # prompt id/version + hashes, never text
                if (fl := call.get("flow")) and fl.get("name"):
                    row["flow_version"] = f"{fl['name']}@{fl['version']}"
        if rules:  # the guard's closed rule ids that fired (never the caller's text)
            row["rules"] = rules
        if policy:
            row["policy_sha256"] = policy
        if rule:  # the policy rule id that decided this act (P..), never a reason text
            row["rule"] = rule
        if turn is not None:
            row["turn"] = turn
        if evidence:  # the signal event seqs an observer intervention cited
            row["evidence"] = evidence
        if fields:  # closed values only (an http tool's version, outcome code and latency), never an argument or a result
            row.update(fields)
        if route_reason:  # a handoff's closed route code (HandoffBody.reason), never model text
            row["route_reason"] = route_reason
        if admitted_by:  # SYNAPSE_VOICE_AS_STRONG let a voice_verified caller past a strong_verified requirement
            row["admitted_by"] = admitted_by
        if suppressed:  # refusals folded into this row since the last one for the same client and reason
            row["suppressed"] = suppressed
        with lock:  # deferred and moved belong to the thread in mutate: an outside row waits, never joins its batch
            if moved and action != "flow":  # the step this action moved the call to rides on the action's own row
                row["step"] = moved.pop()
            if deferred is not None:
                deferred.append(row)
                return
        write_rows([row])

    def write_rows(rows):
        with lock, os.fdopen(os.open(audit_path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600), "a") as f:
            f.writelines(json.dumps(r) + "\n" for r in rows if isinstance(r, dict))
        for r in rows:  # chain rows held with the legacy ones; the act is committed, so a failed write degrades the chain and raises nothing
            if not isinstance(r, dict) and audit_chain is not None:
                try:
                    audit_chain.write(r)
                except Exception as e:
                    decider.degrade(e)

    def outbox_of(rows):
        """A change's audit rows as outbox entries: a JSONL row as it is, a chain row as its event with the customer's ref, never
        the bank id (the drain's chain wrap takes a ref as it is)."""
        return [("legacy", json.dumps(r)) if isinstance(r, dict) else
                ("chain", (r.model_copy(update={"customer": cref(r.customer)}) if r.customer else r).model_dump_json()) for r in rows]

    def drain():
        """Write the committed audit rows to the JSONL file and the chain, oldest first, then delete them (lock-design D5).
        One drainer: under the app lock. A failed row (the chain unavailable) and the rows after it stay for the next drain; a
        crash after the write and before the delete writes that batch again once (rows repeat, never vanish)."""
        with lock:
            try:
                pending = store.outbox_rows()
            except DB_ERRORS as e:
                log.error("audit outbox unreadable: %s", type(e).__name__)
                return
            done = None
            try:
                for i, k, r in pending:  # in order: a row that fails stays, with every row after it
                    if k == "legacy":
                        write_rows([json.loads(r)])
                    elif audit_chain is not None:
                        try:
                            audit_chain.write(AuditEvent.model_validate_json(r))
                        except Exception as e:
                            decider.degrade(e)
                            if isinstance(e, AuditUnavailable):  # the chain is down now; a row it refuses would be refused forever
                                raise
                    done = i
            except Exception as e:  # kept: the next change or the next start drains it again
                log.error("audit outbox not drained: %s", type(e).__name__)
            if done is not None:
                try:
                    store.outbox_done(done)
                except Exception as e:  # the next drain writes those rows again: they repeat, never vanish
                    log.error("audit outbox not drained: %s", type(e).__name__)

    drain()  # a start after a crash: rows a committed change left behind

    def system(call, action, reason):
        """A chain row for a change no request made (a lapse). Held with the legacy rows until the write it describes commits."""
        row = AuditEvent(kind="system", action=action, decision="ok", rule_id="P-SYS", reason=reason,
                         subject=SubjectRef(listener="internal"), call_id=call["id"], customer=call["customer_id"])
        with lock:  # as in audit: only the thread in mutate may add to its batch
            deferred.append(row) if deferred is not None else write_rows([row])

    def fold_chat(call, reason, count):
        """One row for `count` chat refusals past the audited ones: the reason and the count, never the text."""
        audit(call, "message", "refused", reason, suppressed=count)
        row = AuditEvent(kind="system", action="call.chat_send", decision="error", rule_id="P-SYS", reason=reason,
                         subject=SubjectRef(listener="internal"), call_id=call["id"], customer=call["customer_id"],
                         suppressed=count)
        with lock:  # as in audit: only the thread in mutate may add to its batch
            deferred.append(row) if deferred is not None else write_rows([row])

    def fold_left(n):  # refusals folded since the last fold row, for a reason refused n times in all
        return (n - CHAT_AUDITED) % CHAT_FOLD if n > CHAT_AUDITED else 0

    # the verified, in-memory flows/; it audits every load with the chain head it verified against
    loads: list[str] = []  # chain heads of loads not yet written: they are written when the flows are first used

    def store_row(outcome, reason):
        # a row about the files, not about the request that happens to notice it: it leaves the request's span alone
        write_rows([{"ts": datetime.now(timezone.utc).isoformat(timespec="seconds"), "call_id": None, "customer_id": None,
                     "action": "flow_store", "outcome": outcome, "reason": reason}])

    def flow_store_audit(action, outcome, reason):
        if outcome == "loaded":
            loads.append(reason)
            if getattr(app.state, "studio", None) is not None:  # unset during the first load: the start passes the shell itself
                shell_to(app.state.studio)
            if (warm := getattr(app.state, "warm_graphs", None)) is not None:  # a reload, after boot's own warm-up
                warm()
        else:
            store_row(outcome, reason)

    def flush_loads():
        while True:
            try:  # no check-then-pop: another request may take the last row in between
                head = loads.pop(0)
            except IndexError:
                return
            store_row("loaded", head)

    flows = Flows(Path(flows_root or os.environ.get("FLOWS_ROOT") or FLOWS_ROOT), flow_store_audit)
    allow_test_lines = os.environ.get("CALL_ALLOW_TEST_LINES") == "1"
    app.state.flows = flows  # exposed for tests

    def shell_to(snap):  # flows/ wins a line id or number it shares with a studio line (start_call); the studio says so
        s = flows.snapshot
        snap.set_shell(s.lines if s else (), s.numbers if s else {})

    def studio_store_audit(action, outcome, reason):  # one row per load or per changed refusal or shadow, never per call
        if outcome == "loaded" and (warm := getattr(app.state, "warm_graphs", None)) is not None:
            warm()
        write_rows([{"ts": datetime.now(timezone.utc).isoformat(timespec="seconds"), "call_id": None, "customer_id": None,
                     "action": action, "outcome": outcome, "reason": reason}])

    # the studio's published bundle, verified, beside flows/; unset STUDIO_PUBLISHED means flows/ alone
    studio = studio_snapshot or StudioSnapshot.from_env(prompts_root=Path(prompts_root or PROMPTS_ROOT),
                                                         audit=studio_store_audit, clock=clock)
    app.state.studio = studio
    shell_to(studio)
    service.studio = studio.adopted  # a refused bundle, a dropped item or a shadowed line is a staff service alert
    for c in calls.values():  # a restart: a stored flow must still be what it was pinned as; its window starts again
        if c.get("flow") is not None:
            if flowstate.verified(c["flow"]):
                flowstate.rearm(c["flow"], clock())
                if c["pending"]:  # a yes does not survive a restart (the store drops it), so the flow waits for it again
                    flowstate.unconfirm(c["flow"], clock())
            else:
                audit(c, "flow", "refused", "stored flow failed verification")
                c["flow"] = None  # no flow: every action is refused
    def warm_graphs(pinned=()):
        """Compile every flow a new call can start on, so no first call pays the compile under the app lock."""
        try:  # runs inside a reload's audit hook: a fault here must not fail the reload
            for refused in graphs.warm_all([*graphhost.served_flows(flows, studio), *pinned]):
                log.error("flow graph not compiled: %s", refused.reason)
        except Exception:
            log.exception("flow graph warm-up failed")

    if graphs is not None:  # boot: also every flow a live call is pinned to; a reload warms again (flow_store_audit, studio_store_audit)
        warm_graphs([(flowstate.doc_of(c["flow"]), c["flow"]["sha256"]) for c in calls.values()
                     if c.get("flow") is not None and c["flow"].get("exec") == "graph"])
        app.state.warm_graphs = warm_graphs

    def graph_host(call_id):
        return graphexec.Host(call_id, graphexec.PgBinder(store.conn), graphs, lambda flow: hop_target(flow, studio, flows),
                              lambda agent: prompt_pin(agent, Path(prompts_root or PROMPTS_ROOT)),
                              stage=lambda pins, test: studio.stage(pins, call_id, test))

    def hosting(call_id):
        """The graph engine's context for one transaction of one call; nothing while FLOW_EXEC is not graph."""
        return graphexec.hosting(graph_host(call_id)) if graphs is not None else nullcontext(None)

    def delta_rows(call, host):
        """One `call.delta` event row per graph node run (and per thread start or rebuild), in the move's transaction."""
        at = iso_z(time.time())
        return [{"call_id": call["id"], "trace_id": call.get("trace_id"), "at": at, "kind": "call.delta",
                 "data": {"channel": call.get("channel", "voice"), **r}}  # every event row carries its call's channel
                for r in (host.rows if host is not None else ())]

    def graph_timeline(call_id):
        """The graph engine's node records for Explain, the newest rows when there are too many (graph_truncated says so);
        None for a call that never ran on the graph or a store that failed."""
        try:
            with lock:
                rows, cut = graphexec.timeline_cut(store.conn, call_id)
        except DB_ERRORS:
            return {"graph": None}
        return {"graph": rows or None, **({"graph_truncated": True} if cut else {})}

    def emit_node_spans(call_id, host):
        for attrs in (host.spans if host is not None else ()):
            emit_span("flow.node", attrs, call_id)

    def graph_fault(call, fault):
        """A graph move failed and its whole transaction rolled back: the call goes to a person (errors never end a call).
        Without the humans engine the worker's own fault handoff takes the 503."""
        log.error("call %s: flow graph fault: %s", call["id"], fault.reason)
        audit(call, "flow", "refused", "graph_failed")
        to_person(call, "graph_failed")

    def to_person(call, why):
        """The escalation the worker raises for a fault (trigger ai_flag, reason cannot_help), raised by call-state itself
        after the refusing change is done. Never fails the original answer."""
        log.warning("call %s: handed to a person: %s", call["id"], why)
        if (eng := getattr(app.state, "escalation", None)) is not None:
            try:
                m = eng.trigger(call["id"], call["record"].active, "ai_flag", "cannot_help", kind=escalation_kind(call["id"]),
                                admit=lambda: limiter.admit_escalation(call["id"], clock()) is None)
                if m.eid is None:
                    capped_row(call["id"])
            except Exception as e:
                log.error("call %s: the fault escalation failed: %s", call["id"], type(e).__name__)

    def flow_audit(call, quiet=False):
        """Where a move is audited. `quiet`: the move belongs to an action, whose own row says where it went."""
        return lambda outcome, reason: (moved.append(reason) if quiet and outcome == "enter"
                                        else audit(call, "flow", outcome, reason))

    def spend_yes_if_left(call, was_action):
        """A yes buys one run of the action step: once the position has left that step without the run (timeout,
        error, refusal) the yes is gone and the caller must confirm again."""
        if was_action and call.get("pending") and not isinstance(flowstate.step_of(call["flow"]), ActionStep):
            call["pending"]["confirmed_at"] = None

    def escalated_back(call):
        """The position sits on an escalate step and nobody is queued for, or talking with, the caller any more."""
        part, eng = call.get("flow"), getattr(app.state, "escalation", None)
        return bool(part and part.get("resume") and eng and flowstate.step_of(part).type == "escalate" and eng.mode(call["id"]) == "active")

    def flow_expire(call):
        """Lazy expiry: the clock moves a position whose time is up, before any route reads or changes it."""
        part, eng = call.get("flow"), getattr(app.state, "escalation", None)
        if part is not None and eng is not None:
            if eng.mode(call["id"]) != "active":
                part["held_since"] = part.get("held_since") or time.time()  # the key name stays so stored flows load
                flowstate.rearm(part, clock())  # a person has the call: the step's window waits; the escalation engine bounds the wait
                return
            elif part.pop("held_since", None) is not None:
                flowstate.rearm(part, clock())  # back with the agent: a fresh window, not the one that ran out meanwhile
        if escalated_back(call):
            flowstate.resume(call["flow"], clock(), time.time(), flow_audit(call))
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

    # --- staff review of a pending action (HITL): one record in hitl_reviews, one gate here, one invariant in mutate

    def review_step(call, tool):
        """The pinned flow's review step for `tool`: (step id, timeout_s), or None."""
        part = call.get("flow")
        if part is None:
            return None
        return next(((sid, s.timeout_s) for sid, s in flowstate.doc_of(part).steps.items()
                     if s.type == "review" and s.action == tool), None)

    def review_need(call, tool):
        rs = review_step(call, tool)
        return rules.need(tool, rs[1] if rs else None) if tool in HOLDABLE else None

    def review_held(call, tool):
        """The position still waits on this tool's review or confirmation (the flow has not moved on by itself)."""
        part = call.get("flow")
        if part is None or review_step(call, tool) is None and not any(
                s.type == "confirm" and s.action == tool for s in flowstate.doc_of(part).steps.values()):
            return True  # the flow has no step for this tool (a front-door forget): only the pending action holds it
        step = flowstate.step_of(part)
        return step.type in ("review", "confirm") and getattr(step, "action", None) == tool

    def release(call, event):
        """The pending action will not run (rejected, timed out, cancelled): drop it and move the flow off the hold, on the review
        step's own edge (`rejected` or `timeout`) or, on a confirm step, its `failed` edge. Caller holds the lock."""
        part = call.get("flow")
        call["pending"], call["record"].pending = None, []
        if part is None:
            return
        step = flowstate.step_of(part)
        try:
            if step.type == "review":
                if event == "timeout":  # the record's wall clock owns the deadline; the step's monotonic one re-arms on a restart
                    part["pos"]["deadline_at"] = min(part["pos"]["deadline_at"], clock())
                flowstate.enter(part, event, clock(), time.time(), flow_audit(call))
            elif step.type == "confirm":
                flowstate.enter(part, "failed", clock(), time.time(), flow_audit(call))
        except Refused:
            pass  # audited by enter; the pending action is gone either way, so nothing can run

    def hold_for_review(call, tool, card_id, result, payload=None):
        """A request whose tool needs a person: open its review (a repeat of the same payload keeps the open one) and name it in
        the pending action, so the yes and the run wait for the decision. The worker learns it from `review` in the answer.
        `card_id` is what the run acts on (a card, a transaction, a forget scope); the review row keeps the exact payload the
        reviewer approves: the read-back (never the keypad's last 4) and the caller's own words when the run stores them."""
        need = review_need(call, tool)
        if need is None:
            return
        if payload is None:
            payload = {k: v for k, v in result.items() if k != "last4"} | (
                {"reason": r} if (r := (call.get("pending") or {}).get("reason")) else {})
        now, old = time.time(), hitl.open_for(bank, call["id"])
        same = old and old["tool"] == tool and old["card_id"] == card_id and old["args"].get("payload") == payload
        if old and not same and hitl.close(bank, old["id"], "superseded", now):  # one open review per call: the old one never lingers
            audit(call, "review", "allowed", hitl.REASON["superseded"])
        rev = old if same else hitl.open_review(bank, call["id"], tool, card_id, {"payload": payload}, list(need.approvers),
                                                list(need.edit), now, need.deadline_s, need.lease_s)
        call["pending"]["review"] = rev["id"]
        if rev is not old:
            audit(call, "review", "allowed", "review opened", card_id=card_id)
        result["review"] = {"id": rev["id"], "deadline_in": round(max(0.0, rev["deadline"] - now), 1)}

    def review_cards(call, tool):
        """The caller's cards a reviewer may pick, by handle: kind, status and whether this tool may act on it. Never the last 4."""
        handle_of = {v: k for k, v in call["handles"].items()}
        ordered = {r[0] for r in bank.execute("SELECT card_id FROM card_orders WHERE customer_id=?", (call["customer_id"],))}
        rows = bank.execute("SELECT card_id, kind, status FROM cards WHERE customer_id=? ORDER BY card_id", (call["customer_id"],)).fetchall()
        def ok(cid, status):
            return status in ("active", "frozen") and cid not in ordered if tool == "order_replacement_card" else status != "frozen"
        return [{"card": handle_of[c], "kind": k, "status": s, "eligible": ok(c, s), "card_id": c} for c, k, s in rows if c in handle_of]

    def decided(call, rev, outcome, card_id=None):
        """After a staff decision is stored: rejected drops the pending action; approved or edited moves the review step on its own
        edge to the confirm step (or gives a confirm step a fresh window), so the caller hears a new read-back. Caller holds the lock."""
        if outcome == "rejected":
            release(call, "rejected")
            return
        if (yes := call.get("forget_yes")) and yes["scope"] == call["pending"].get("card_id"):
            yes["at"] = clock()  # a forget's yes came before the review: its window runs from the approval
        if card_id is not None and card_id != call["pending"]["card_id"]:  # edited: the read-back and the run name the new card
            (kind,) = bank.execute("SELECT kind FROM cards WHERE card_id=?", (card_id,)).fetchone()
            call["pending"]["card_id"] = card_id
            verb = "replace" if call["pending"]["action"] == "order_card" else "freeze"
            call["record"].set_pending(f"{verb} {kind} card")
        part = call.get("flow")
        if part is None:
            return
        step = flowstate.step_of(part)
        if step.type == "review":
            flowstate.enter(part, outcome, clock(), time.time(), flow_audit(call))
        elif step.type == "confirm":
            flowstate.rearm(part, clock())

    def settle_reviews(call):
        """The one invariant, checked at the end of every mutate: a review stays open only while the call's pending action names it,
        the call is live, the deadline has not passed and the flow still waits on it. Every path that drops `pending` is covered."""
        now, p = time.time(), call.get("pending") or {}
        rev = hitl.open_for(bank, call["id"])
        if rev is not None:
            why = ("abandoned" if call["state"] == "ended" else "superseded" if p.get("review") != rev["id"]
                   else "timeout" if now >= rev["deadline"] else None)
            if why is None and not review_held(call, rev["tool"]):  # the flow moved without a decision (its own timer, a handoff)
                last = (call["flow"]["trace"] or [{}])[-1].get("event")
                why = "timeout" if last == "timeout" else "superseded"
            if why and hitl.close(bank, rev["id"], why, now):
                if p.get("review") == rev["id"]:
                    release(call, "timeout" if why == "timeout" else "rejected")
                audit(call, "review", "allowed", hitl.REASON[why])
                if why == "timeout":
                    audit(call, "review", "allowed", "callback needed")
        for rid in hitl.unused_for(bank, call["id"]):  # a decided approval whose action is gone can never be used
            if rid != p.get("review"):
                hitl.void_unused(bank, rid, now)
        # a field correction lasts while the pending action still names the corrected card (the caller's yes then uses it)
        if (fix := hitl.open_fix(bank, call["id"])) is not None and p.get("card_id") != fix["card_id"]:
            hitl.void_unused(bank, fix["id"], now)
        # a take-over claim lasts while its taker holds the call: a caller hang-up, a lost room, a transfer or a hand-back with
        # no summary closes it (the escalation's own grace bounds how long a taker who never joins can hold it)
        if (tk := hitl.open_for(bank, call["id"], "takeover")) is not None:
            eng = getattr(app.state, "escalation", None)
            e = eng.store.open_escalation_of(call["id"]) if eng is not None else None
            why = "abandoned" if call["state"] == "ended" else None if e is not None and e.state == "live" else "superseded"
            if why and hitl.close(bank, tk["id"], why, now):
                audit(call, "take_over", "allowed", "take-over closed")

    # --- a person holds the call (HITL phase 3) and a person corrects a captured field (phase 4)

    def person_holds(call_id) -> bool:
        """A person is live on the call (accepted, or taken over): the assistant's tools are refused here, on the server."""
        eng = getattr(app.state, "escalation", None)
        return eng is not None and eng.mode(call_id) == "passive"

    def refuse_while_held(call, action, card=None):
        if person_holds(call["id"]):
            audit(call, action, "refused", "person on call", card)
            raise HTTPException(403, "person on call")

    def taken_from_ai(call):
        """A take-over: a confirmation the assistant was waiting on ends (its `failed` edge) and the pending action is dropped,
        so a yes given now can never run it. An open review is then superseded by the invariant. Caller holds the lock."""
        part = call.get("flow")
        if part is not None and flowstate.step_of(part).type == "review":
            release(call, "rejected")  # a review step leaves on its own `rejected` edge, back to the agent step
        else:
            flow_abandon(call, "failed")
        call["pending"], call["record"].pending = None, []

    FIXABLE = {"freeze_card": ("card",), "order_card": ("card",)}  # pending action -> the fields a person may correct

    def fix_check(call, field=None):
        """None when a person may correct the pending action's `field` now, else (status, reason). The same holds the AI path
        keeps: no correction while a person holds the call, under a review (its own edit), after the caller's yes, or off the
        confirm step for that action."""
        p = call.get("pending") or {}
        tool = REVIEW_TOOL.get(p.get("action"))
        if call["state"] == "ended" or not p or tool is None:
            return 409, "fix not allowed"
        if person_holds(call["id"]):
            return 409, "person on call"
        if field is not None and field not in FIXABLE.get(p["action"], ()):
            return 422, "fix not allowed"
        if p.get("review"):
            return 409, "review open"
        if p.get("confirmed_at") is not None:
            return 409, "already confirmed"
        part = call.get("flow")
        if part is not None and not ((s := flowstate.step_of(part)).type == "confirm" and s.action == tool):
            return 409, "not at confirm"
        if hitl.fixes(bank, call["id"]) >= hitl.FIX_LIMIT:
            return 409, "fix limit"
        return None

    def fix_view(call) -> dict | None:
        """What the desk may correct on this call: the pending action, its card and the caller's other eligible cards (handles,
        kinds and statuses; never the last 4). None when nothing can be corrected now."""
        if fix_check(call) is not None:
            return None
        p = call["pending"]
        own = review_cards(call, REVIEW_TOOL[p["action"]])
        cur = next((c for c in own if c["card_id"] == p["card_id"]), None)
        if cur is None:
            return None
        return {"action": REVIEW_TOOL[p["action"]], "field": "card", "current": {k: cur[k] for k in ("card", "kind", "status")},
                "options": [{k: c[k] for k in ("card", "kind", "status")} for c in own if c["eligible"] and c["card_id"] != p["card_id"]]}

    def fix_field(call, field, value, current, actor, staff):
        """Correct the pending action's field: validated as the AI path's request is (the caller's own card, eligible for this
        action), compared with what the person saw, then the yes window starts again so the caller hears a fresh read-back
        before anything runs. Raises HTTPException with a registered reason. Caller holds the lock."""
        def no(status, reason):
            audit(call, "field_fix", "refused", reason, actor=actor, staff=staff)
            raise HTTPException(status, reason)
        if (why := fix_check(call, field)) is not None:
            no(*why)
        p = call["pending"]
        own = review_cards(call, REVIEW_TOOL[p["action"]])
        cur = next((c for c in own if c["card_id"] == p["card_id"]), None)
        if cur is None or cur["card"] != current:
            no(409, "fix stale")
        pick = next((c for c in own if c["card"] == value), None)
        if pick is None or not pick["eligible"] or pick["card_id"] == p["card_id"]:
            no(422, "fix not allowed")
        p["card_id"], p["confirmed_at"] = pick["card_id"], None
        verb = "replace" if p["action"] == "order_card" else "freeze"
        call["record"].set_pending(f"{verb} {pick['kind']} card")
        if p["action"] == "freeze_card":
            call["record"].set_fact("card", f"{pick['kind']} card")
        if call.get("flow") is not None:
            flowstate.rearm(call["flow"], clock())  # the same confirm step, a fresh window: no graph event, both engines agree
        hitl.add_fix(bank, call["id"], REVIEW_TOOL[p["action"]], pick["card_id"],
                     {"field": field, "old": cur["card"], "new": pick["card"]}, actor, time.time())
        audit(call, "field_fix", "allowed", "field corrected", card_id=pick["card_id"], actor=actor, staff=staff)
        return {"field": field, "old": {k: cur[k] for k in ("card", "kind")}, "new": {k: pick[k] for k in ("card", "kind")}}

    def consume_fix(call):
        """The caller said yes to the corrected card: the correction is used, once."""
        if (fix := hitl.open_fix(bank, call["id"])) is not None and fix["card_id"] == call["pending"]["card_id"]:
            hitl.consume(bank, fix["id"], time.time())

    def corrected_refusal(call, name, body_card):
        """The caller's yes (or the run) for the card a person has just corrected away: refused, so worker code reads the new
        card back first. Never a default: the corrected card still needs its own yes."""
        if name in ("confirm_freeze", "confirm_order_card", "freeze_card", "order_card") \
                and (fix := hitl.open_fix(bank, call["id"])) is not None and fix["args"].get("old") == body_card \
                and (call.get("pending") or {}).get("card_id") == fix["card_id"]:
            audit(call, name, "refused", "detail corrected")
            raise HTTPException(403, "detail corrected")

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
                return None
            refusals.pop(key, None)
            refusals[key] = [now, 0]
            carried = entry[1] if entry else 0
            audit({"id": call_id, "customer_id": None}, action, "refused", reason, suppressed=carried, size=size)
            return carried  # the chain row carries the same count; None above means it is folded and gets no row

    holds: dict[tuple[str, str], list] = {}  # (call id, reason) -> [window start, holds folded since the last row]; capped like refusals

    def get_call(call_id):
        call = calls.get(call_id)
        if not call:
            raise HTTPException(404)
        return call

    def worker_call(call_id, authorization):
        call = get_call(call_id)
        if not worker_token_ok(call, authorization):
            raise HTTPException(403, "bad token")
        passed_as_worker(call_id, authorization)
        return call

    def passed_as_worker(call_id, authorization):
        """Remember the credential this request passed the worker token check with: every mutate of the call checks it again."""
        if (box := WORKER_AUTH.get()) is not None:
            box[call_id] = authorization

    def worker_token_ok(call, authorization):
        scheme, _, tok = (authorization or "").partition(" ")
        return scheme == "Bearer" and 1 <= len(tok) <= 256 and token_ok(tok, call["worker_hash"])

    def still_worker(call, authorization):
        """In mutate, under the lock: a redispatch since this request's token check fenced its worker out."""
        if not worker_token_ok(call, authorization):
            raise HTTPException(403, "bad token")

    def worker_fence():
        """Under the lock, before an escalation move: every call this request passed the worker check for still has its worker."""
        for cid, auth in list((WORKER_AUTH.get() or {}).items()):
            if (c := calls.get(cid)) is not None:
                still_worker(c, auth)

    def subject_of(request, audience, call_id=None):
        # audience: "caller" when the keypad token matched, "capability" when the worker token matched, None otherwise.
        # these two checks are the authentication.
        s = decider.subject(request, audience=audience, bound_call=call_id if audience else None)
        if audience and call_id:
            request.scope[CALL_AUTHED] = call_id  # the tracing middleware joins the call's trace for a request that got this far
        # lenient mode with no peer is a test client: on the public listener the only identity is the browser
        return replace(s, identity="browser") if s.identity is None and s.listener == "public" else s

    def identity_gate(request, subject, action, call_id, call, incoming=None):
        """The agent a worker request claims (X-Synapse-Agent) against the call's active agent (policy/agent_identity.py), under
        the call's lock, before the decision. `log` audits the mismatch and goes on; `strict` audits it and refuses with 403."""
        if id_mode == "off":
            return
        rec = call["record"]
        # the peer, not subject.identity: a lenient no-peer test client is named by its audience, not by a certificate
        peer, claim = request.scope.get("state", {}).get("peer"), request.headers.get(AGENT_HEADER)
        if agent_identity.redacted(peer, claim, action, rec.active):
            request.scope["state"]["redact_secrets"] = True  # read by the chat inbound route
        want = agent_identity.mismatch(peer, claim, action, rec.active, call["pending_handoff"], incoming=incoming)
        if want is None:
            return
        decider.identity_mismatch(subject, action, want, enforced=id_mode == "strict", call_id=call_id, customer=call["customer_id"])
        if id_mode == "strict":
            raise HTTPException(403, "identity not allowed")

    def deny(d, authed=True, headers=None):
        """Raise today's refusal for a denied decision. A request with no valid credential always answers "bad token"."""
        status, detail = HTTP.get(d.reason, (403, d.reason)) if authed else (403, "bad token")
        raise HTTPException(status, detail, headers=headers)

    def worker_subject(request, call_id, authorization, action):
        """The worker's subject; a request with no valid worker token is decided (and audited) here, outside any lock."""
        call = get_call(call_id)
        # audience: "capability" when the worker token matched, None otherwise
        subject = subject_of(request, "capability" if worker_token_ok(call, authorization) else None, call_id)
        if subject.audience is not None:
            passed_as_worker(call_id, authorization)
        if subject.audience is None:
            deny(decider.decide(request, subject, action, Resource("call", call_id), decider.ctx(), call_id=call_id,
                                customer=call["customer_id"]), authed=False)
        return subject

    @contextmanager
    def recorded(request, subject, action, call_id, customer, resource_ref=None):
        """The outcome row for an allowed state-changing decision: ok when the act returns, error when it raises.
        The act sets `armed.on` once its decision allowed; a refusal before that writes no outcome."""
        armed = SimpleNamespace(on=False)
        try:
            yield armed
        except Exception as e:
            if armed.on and decider.actions[action].state_changing:
                decider.outcome(request, subject, action, ok=False, reason=getattr(e, "audit_reason", getattr(e, "detail", "")) or staff_escalation.reason_of(e),
                                call_id=call_id, customer=customer, resource_ref=resource_ref)
            raise
        if armed.on and decider.actions[action].state_changing:  # an act that answered but did not finish sets act_failed to say why
            state = request.scope.get("state", {})  # act_reason: a finished act's registered reason (a capped escalate)
            failed = state.get("act_failed")
            decider.outcome(request, subject, action, ok=not failed, reason=failed or state.get("act_reason", ""), call_id=call_id, customer=customer,
                            resource_ref=resource_ref)

    def worker_gate(action, lapse=False, attrs=None):
        """A dependency: authenticate the worker, decide `action` on the call's facts, and record the outcome of the route
        around the handler. The handler's body is untouched. `lapse` first ends a call nobody joined in time.
        `attrs` (call_id -> dict) gives the resource facts the action's conditions read, taken under the lock."""
        def gate(call_id: str, request: Request, authorization: str = Header("")):
            with timedlock.gate_time(action) as gate_done:
                subject = worker_subject(request, call_id, authorization, action)
                call = get_call(call_id)
                if lapse:
                    reap()
                customer = call["customer_id"]
                with recorded(request, subject, action, call_id, customer) as armed:
                    with bounded():  # lock-design D6: a gate waits at most LOCK_WAIT_S, and a refusal here changes nothing
                        identity_gate(request, subject, action, call_id, call)
                        d = decider.decide(request, subject, action, Resource("call", call_id, attrs=attrs(call_id) if attrs else {}),
                                           decider.ctx(call_facts(call, studio)), call_id=call_id, customer=customer)
                    if not d.allow:
                        if d.reason == "no escalation to cancel":  # the route's own answer for a cancel with nothing queued
                            raise staff_escalation.Refused("conflict")
                        deny(d)
                    armed.on = True
                    gate_done()
                    yield
        return Depends(gate)
    def _ended_ttl() -> float:
        try:
            ttl = float(os.environ.get("CALLER_ENDED_TOKEN_SECONDS", CALLER_ENDED_TOKEN_SECONDS_DEFAULT))
            if math.isfinite(ttl) and ttl >= 0:  # 0 closes the token when the call ends; not "inf", not negative
                return ttl
        except ValueError:
            pass
        return float(CALLER_ENDED_TOKEN_SECONDS_DEFAULT)

    def caller_gate(action):
        """A dependency: the call's browser caller (keypad token) is decided for `action` on the call's facts. An ended call
        evicted from memory is read from the store, so its stream can still replay."""
        def gate(call_id: str, request: Request, x_keypad_token: str = Header("")):
            with timedlock.gate_time(action) as gate_done:
                call = calls.get(call_id) or store.get_ended(call_id)
                if call is None:
                    raise HTTPException(404)
                audience = "caller" if token_ok(x_keypad_token, call["keypad_hash"]) else None
                end = call.get("ended_at")
                if call["state"] == "ended" and (end is None or time.time() - end > _ended_ttl()):  # no end time (an older row): closed, not open for ever
                    audience = None  # the keypad token of an ended call stops working a while after the end
                subject = subject_of(request, audience, call_id)
                with bounded():
                    d = decider.decide(request, subject, action, Resource("call", call_id), decider.ctx(call_facts(call, studio)),
                                       call_id=call_id, customer=call["customer_id"])
                if not d.allow:
                    deny(d, authed=audience is not None)
                with recorded(request, subject, action, call_id, call["customer_id"]) as armed:  # a state-changing act's outcome row
                    armed.on = True
                    gate_done()
                    yield
        return Depends(gate)

    def refuse_oversize(call_id, size, authorization):
        """An oversized transcript body is audited (call id and size, never the text) only for the call's own worker;
        any other caller gets the plain 413 and leaves no row and no table entry."""
        try:
            worker_call(call_id, authorization)
        except HTTPException:
            return
        audit_refusal(call_id, "body_too_large", action="transcript", call_id=call_id, size=size)

    def resolve_suspect(call_id, before):
        """A change whose COMMIT reply was lost: its row's version says whether it landed. Landed: the cache takes its copy and
        its audit rows are written once. Not landed: both are dropped. The database still down: 503, and it stays held."""
        work, ver = suspect[call_id]
        try:
            now = store.ver_of(call_id)
        except DB_ERRORS:
            raise HTTPException(503, "state unavailable") from None
        del suspect[call_id]
        if now == ver:
            calls[call_id], vers[call_id] = work, ver
            drain()  # its audit rows landed in the outbox with it
            log.warning("call %s: the change whose commit reply was lost had landed", call_id)
            return work
        log.warning("call %s: the change whose commit reply was lost had not landed", call_id)
        return before

    @contextmanager
    def bounded():
        """The app lock with a bounded wait (lock-design D6): a holder stuck past LOCK_WAIT_S turns the waiting request into a
        503 that changed nothing, instead of a request that hangs. The same thread re-enters at once (RLock)."""
        if not lock.acquire(timeout=LOCK_WAIT_S):
            log.error("the app lock was not free within %ss: refused before any change", LOCK_WAIT_S)
            set_outcome("refused", "lock busy")
            raise HTTPException(503, "lock busy")
        try:
            yield
        finally:
            lock.release()

    @contextmanager
    def mutate(call_id):
        """Change a call and the bank in one transaction. The body works on a copy; the cache takes it only after the commit.

        A deliberate refusal (HTTPException) keeps the changes made before it, as the in-memory service did (a failed PIN
        counts, an expired handoff lapses). Any other error rolls everything back; a database error answers 503."""
        nonlocal deferred
        with bounded():  # D6: at mutate entry only (nothing has changed yet); never at a post-commit site
            before = get_call(call_id)  # 404 for a call dropped since the route looked it up
            if call_id in suspect:
                before = resolve_suspect(call_id, before)
            if (auth := (WORKER_AUTH.get() or {}).get(call_id)) is not None:
                still_worker(before, auth)  # before any change: a fenced worker's request changes nothing
            work, deferred, refusal, fault = copy.deepcopy(before), [], None, None
            moved.clear()
            try:
                with store.tx(), hosting(call_id) as host:
                    ver = store.claim(call_id, vers[call_id])  # first: a stale cache stops here, before the handler runs
                    try:
                        yield work
                    except HTTPException as e:
                        refusal = e
                    settle_reviews(work)  # in the same transaction: a review never outlives the pending action it holds
                    if work != before:
                        wall = time.time()
                        store.add_events([{"call_id": call_id, "trace_id": work.get("trace_id"), "at": iso_z(wall),
                                           "kind": k, "data": {"channel": work.get("channel", "voice"), **d}, **({"replaces": "seq"} if k == "call.transcript_update" else {})}
                                          for k, d in new_events(before, work)] + delta_rows(work, host))
                        store.save_call(work, ver)
                        if work["state"] == "ended" and before["state"] != "ended":
                            store.drop_partials(call_id)  # a live line with no final yet is gone with the call
                    store.outbox_put(outbox_of(deferred))  # last in the transaction: the audit rows commit with the change
            except graphexec.GraphFault as e:  # the transaction rolled back, graph writes and all: nothing of the move stays
                fault = e
            except StaleCall:
                log.error("call %s: its row changed outside this process's cache (another writer?): refused", call_id)
                set_outcome("refused", "state unavailable")
                raise HTTPException(503, "state unavailable") from None
            except pgconn.CommitUnknown:  # the change may have landed: the next change of this call reads its version first
                suspect[call_id] = (work, ver)  # its audit rows sit in the outbox if it landed
                log.error("call %s: the commit reply was lost; the call is held until its version tells", call_id)
                set_outcome("refused", "state unavailable")
                raise HTTPException(503, "state unavailable") from None
            except DB_ERRORS:
                set_outcome("refused", "state unavailable")
                raise HTTPException(503, "state unavailable") from None
            finally:
                deferred = None
                moved.clear()  # a step no row took must not ride on the next outside row
            if fault is not None:
                graph_fault(before, fault)
                raise HTTPException(503, "flow fault")
            calls[call_id], vers[call_id] = work, ver
            drain()  # the audit rows this change committed with it
            emit_node_spans(call_id, host)
            if refusal:
                raise refusal

    def drop_verification(call, sid):
        """Another participant took the caller's identity: what the first one proved is not theirs. The verify failure
        counters stay as they are, so a rejoin cannot clear a lock. Caller persists `call`, then audits."""
        call["caller_sid"] = sid
        call.update(state="unverified", customer_id=None, handles={}, pending=None, pending_handoff=None, pending_at=0.0)
        call["record"].tier = "unverified"
        call["record"].summary = ""  # the first participant's conversation is not handed to the next agent as theirs
        call["record"].recall = []  # nor the first participant's earlier calls

    def check_caller(call, sid, read=False, chat_ok=False):
        """Worker requests carry the caller's current participant sid. Call it first in a `mutate` block: a change made
        here is kept when it refuses. A read with another sid is refused and changes nothing: only a report or a mutating
        request binds a new participant."""
        if chat_ok and call.get("caller_sid") is None and call.get("channel") == "chat":
            return  # a pure chat call never has a participant sid; chat+voice and voice keep the gate
        if call.get("caller_sid") is None:
            audit(call, "caller_check", "refused", "caller not joined")
            raise HTTPException(409, "caller not joined")
        if not sid or len(sid) > 64 or not sid.isprintable():  # the same bound as the body sid
            audit(call, "caller_check", "refused", "caller sid required")
            raise SidRequired(403, "caller sid required")
        if sid != call["caller_sid"]:
            if read:
                raise HTTPException(403, "caller sid mismatch")
            drop_verification(call, sid)
            audit(call, "caller_rejoined", "allowed", "new participant; verification dropped")
            raise Reverify(409, "reverify")

    def reap():
        """End the calls nobody joined within the room token's life; their line is already free, and a late join must not use them.
        A joined call is never ended by elapsed time: the room decides (the watcher), or a supervisor."""
        for cid in limiter.take_lapsed(clock()):
            if (call := calls.get(cid)) and call["state"] != "ended":
                finish(call, "expired", "expired")
                call_ended(cid)
        now = clock()
        for call in list(calls.values()):  # a chat nobody has written to for CHAT_IDLE is ended, like a lapsed token
            if call["state"] != "ended" and call.get("channel") == "chat" and now - call.get("chat_ok", now) > CHAT_IDLE:
                finish(call, "idle", "expired")
                call_ended(call["id"])
        for cid, left in list(chat_left.items()):  # a chat whose caller's page is gone: its agent job is freed, not held to CHAT_IDLE
            call = calls.get(cid)
            if call is None or call["state"] == "ended":
                chat_left.pop(cid, None)
            elif call.get("channel") == "chat" and now - left > CHAT_GONE:
                chat_left.pop(cid, None)
                finish(call, "caller_gone", "caller_left")
                call_ended(cid)
        with lock:  # an ended call is read from the store once its keypad token has stopped working (see caller_gate)
            for cid in [cid for cid, c in calls.items() if c["state"] == "ended" and c.get("ended_at") is not None and time.time() - c["ended_at"] > _ended_ttl()]:
                if cid in suspect:  # a change whose commit reply was lost: its version says if it landed; unsure (db down), keep the call
                    try:
                        resolve_suspect(cid, calls[cid])
                    except HTTPException:
                        continue
                del calls[cid]
                vers.pop(cid, None)

    @app.get("/healthz")
    def healthz():
        try:
            if not store.ready():  # Postgres: the singleton connection is down; it re-takes K_SINGLETON on the next probe
                raise HTTPException(503, "state unavailable")
        except pgconn.SecondProcess:  # another call-state took the database while this one's connection was down
            log.critical("another call-state process holds the database: stopping")
            os.kill(os.getpid(), signal.SIGTERM)
            raise HTTPException(503, "state unavailable") from None
        if not getattr(dispatcher, "healthy", lambda: True)():
            raise HTTPException(503, "livekit loop stopped")
        return {"status": "ok"}

    @app.post("/calls")
    def create_call(request: Request, body: EntryBody | None = None):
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
            refusal = limiter.admit(client, clock(), cid, peer=peer_key(request))
        subject = subject_of(request, None)
        res = Resource("call", attrs={"origin_ok": origin_ok, "admit_refusal": refusal.reason if refusal else None})
        d = None
        try:
            d = decider.decide(request, subject, "call.create", res, decider.ctx(), call_id=cid,
                               on_deny=lambda denied: audit_refusal(client, denied.reason))
            if not d.allow:  # before any call, token or dispatch exists
                headers = None
                if refusal:
                    retry = str(max(1, math.ceil(refusal.retry_after)))  # at most one window
                    headers = {"Retry-After": retry}
                deny(d, headers=headers)
            out = start_call(cid, client, body)
        except Exception as e:
            if origin_ok and refusal is None:
                limiter.release(cid)
            if d is not None and d.allow:
                decider.outcome(request, subject, "call.create", ok=False, reason=getattr(e, "detail", ""), call_id=cid)
            raise
        decider.outcome(request, subject, "call.create", ok=True, call_id=cid)
        return out

    def dispatch_call(cid, resume):
        """Dispatch the agent, a fresh worker token per attempt. Each attempt's hash is stored BEFORE its dispatch, so the
        worker's first request is never refused. An attempt that timed out may still have created its dispatch: the next
        attempt's hash replaces its hash, which fences it out."""
        used = []

        def meta():
            used.append(secrets.token_urlsafe(24))
            with mutate(cid) as c:
                set_worker(c, used[-1])
            m = {"call_id": cid, "worker_token": used[-1], "resume": resume, "channel": calls[cid].get("channel", "voice")}
            if calls[cid].get("start_fault"):  # the line could not run: the worker holds the caller and hands over at once
                m["fault"] = True
            if (t := stored_trace(cid)) and all(t):  # the worker parents its session span here: one trace per call
                m["traceparent"] = f"00-{t[0]}-{t[1]}-01"
                root_handed_out()
            return json.dumps(m)

        if create := getattr(dispatcher, "create_room", None):
            try:  # before the dispatch, whose implicit room would get LiveKit's default timeouts; best effort: without it the call still runs
                create(f"call-{cid}", CHAT_ROOM_TIMEOUT_S if calls[cid].get("channel", "voice") != "voice" else 0)
            except Exception as e:
                log.warning("call %s: chat room not created: %s", cid, type(e).__name__)
        dispatch_with_retry(dispatcher, "agent", f"call-{cid}", meta, sleep=dispatch_sleep)

    def set_worker(c, token):
        c["worker_token"], c["worker_hash"] = token, hashlib.sha256(token.encode()).hexdigest()

    def trace_now():
        ctx = trace.get_current_span().get_span_context()
        # an unsampled creation span has no trace to join: later spans would claim a sampled parent that was never exported
        return (format(ctx.trace_id, "032x"), format(ctx.span_id, "016x")) if ctx.is_valid and ctx.trace_flags.sampled else (None, None)

    # ended call -> its adopted root span id, exported but not written to its row: Langfuse keeps a second export of one span
    # id as a second observation (live check 2026-12-14), so the next request must not adopt again
    kept_roots: dict[str, str] = {}

    def stored_trace(cid):
        """(trace id, creation span id) of a call, live or ended; None when unknown. Either part may be None (old rows)."""
        if call := calls.get(cid):
            return call.get("trace_id"), call.get("trace_span")
        t = store.trace_of(cid)
        return (t[0], kept_roots[cid]) if t and cid in kept_roots else t

    def adopt_trace(cid, span, keep, export):
        """An old row (trace id, no root span id) whose root span id still holds `keep` ("" or None for none): `export()`
        runs, then its id `span` is stored (cache, row). Returns the exported root. Under the app lock throughout, so no
        reader sees the id before the root has left, and a raised export stores nothing. A busy lock (bounded wait) or
        another request that adopted first: None, nothing exported. A failed row write after the export is tried once more;
        if that fails too, a live call's cache keeps the id (its next save writes the row) and an ended call's is kept here.
        Only a crash or restart before the write re-exports the root (same id: tracing._call_root)."""
        if not lock.acquire(timeout=LOCK_WAIT_S):
            log.warning("call %s: root span id not kept: the app lock was busy", cid)
            return None
        try:
            if ((stored_trace(cid) or (None, None))[1] or "") != (keep or ""):
                return None
            root = export()  # an enqueue on the BatchSpanProcessor (make_provider), never a network call under the app lock
            written = None
            for _ in range(2):
                try:
                    with store.tx():
                        written = store.set_trace_span(cid, span, keep)
                    break
                except DB_ERRORS as e:
                    log.warning("call %s: root span id not written to the row: %s", cid, type(e).__name__)
            if written is False:
                # the check above passed under the app lock, so only another call-state process on the same database can
                # have changed the row; call-state runs one process, so this should never happen. The row's value stands.
                log.error("call %s: root span id not written: another writer changed the row", cid)
            elif cid in calls:
                calls[cid]["trace_span"] = span
            elif written is None:
                kept_roots[cid] = span
            return root
        finally:
            lock.release()

    def caller_jwt(call):
        return (api.AccessToken(lk_key, lk_secret)
               .with_identity(f"caller-{call['id']}")
               .with_ttl(timedelta(seconds=token_ttl))
               # exactly what the call page does: join this room, publish the microphone, hear the agent. It sends no data
               # over LiveKit (the keypad uses HTTP), so no data publishing, metadata, admin, list or record rights.
               .with_grants(api.VideoGrants(room_join=True, room=call["room"], can_publish=True, can_subscribe=True,
                                            can_publish_data=False, can_publish_sources=["microphone"],
                                            can_update_own_metadata=False))
               .to_jwt())

    def livekit_info():
        return {"ws_url": os.environ.get("LIVEKIT_WS_URL"), "wt_port": os.environ.get("LIVEKIT_WT_PORT"),
                "cert_hash": os.environ.get("LIVEKIT_WT_CERT_HASH"), "transport": transport}

    def start_call(cid, client, body=None):
        # the line decides the flow, from the verified copy in memory. Nothing is dispatched for a refused call
        flows.kick_reload()  # a changed set is adopted on a thread: a call never waits for the flows lock
        studio.check_reload()
        flush_loads()
        try:
            line = body.line if body else None
            if body and body.to_number is not None:  # a dialed number: unknown, unbound and test-only look the same as a bad line
                line = flows.line_for_number(body.to_number) or studio.line_for_number(body.to_number)
                if line is None:
                    raise LineUnavailable(UNAVAILABLE)
            test = bool(body and body.test and allow_test_lines)
            # a studio binding first; a line flows/ binds stays the shell's, and any studio fault falls back to flows/ alone
            shell = flows.snapshot.lines if flows.snapshot else {}
            resolved = studio.resolve(line, test, shell) or flows.resolve(line, test)
        except LineUnavailable:  # no such line for this caller: not a fault, and nothing to hand over
            audit({"id": None, "customer_id": None}, "flow", "refused", "line unavailable")
            raise HTTPException(503, "line unavailable") from None
        # A line that exists but cannot run is a fault, and faults go to a person: the call starts with no flow and the
        # start fault stored, so every dispatch tells the worker to hold the caller and hand over (start_fault_handoff)
        fault = False
        try:
            if resolved.source == "shell":  # a flows/ line pins its agents from the bundle too: one pin path
                resolved = pin_file_flow(resolved, studio)
            resolved = replace(resolved, agents=studio.stage(resolved.agents, cid, test))  # test and canary versions
            flow = flowstate.new(resolved, clock(), time.time())
            if test:
                flow["test"] = True  # a handoff to another flow stages the same way
            if not flowstate.verified(flow):  # the pin is checked again, whatever the snapshot says
                raise LineUnavailable("flow does not validate")
            # the engine is pinned for the life of the call; a graph-only flow never runs without its state
            engine = graphhost.engine_for(resolved.doc, flow_exec)
        except (graphhost.HostRefused, LineUnavailable):
            flow, engine, fault = None, None, True
        keypad_token = secrets.token_urlsafe(24)
        trace_id, trace_span = trace_now()
        set_call(cid, body.channel if body else "voice")  # the creation span names its call: it exports only if this call is stored with its ids
        # the plain tokens live in this process's dict only; the store keeps their hashes. Until a dispatch is attempted,
        # the worker hash is of a token nobody holds
        call = {"id": cid, "room": f"call-{cid}", "state": "unverified", "customer_id": None,
                "keypad_token": keypad_token, "worker_token": None,
                "keypad_hash": hashlib.sha256(keypad_token.encode()).hexdigest(),
                "worker_hash": hashlib.sha256(secrets.token_bytes(24)).hexdigest(),
                "record": CallMemory(active=flowstate.start_agent(flow)), "pending": None, "pending_handoff": None, "pending_at": 0.0,
                "handles": {},  # "card-1" -> bank card id, this call only
                "flow": flow,  # pinned for the life of the call: a later publish, rebind or rollback never reaches it
                "dispatches": 1, "voice_attempts": 0, "agent_seen": False, "caller_seen": False, "caller_joined": False,
                "client": client, "created_at": time.time(),
                "channel": body.channel if body else "voice", "chat_consumed": 0, "chat_ok": clock(),  # a chat's idle clock starts when it opens
                "transcript": [], "trace_id": trace_id, "trace_span": trace_span, "ended_reason": None, "ended_at": None,  # the last two are memory only
                "start_fault": fault}
        host = None

        def save():
            nonlocal host
            with bounded(), store.tx(), hosting(cid) as host:
                if engine == "graph":  # the call's first thread runs to the start step's wait, in this same transaction
                    graphexec.start(call["flow"], clock(), time.time(), lambda outcome, reason: None)  # the trace and the delta rows say it
                f = call["flow"] or {}
                store.add_events([{"call_id": cid, "trace_id": call["trace_id"], "at": iso_z(call["created_at"]),
                                   "kind": "call.started", "data": {"channel": call["channel"], "line": f.get("line"), "flow": f.get("name"),
                                                                     "version": f.get("version")}}] + delta_rows(call, host))
                store.save_call(call)  # no version: a new row
                vers[cid] = 0
        try:  # save first: a crash after the dispatch must not leave a worker for a call nobody stored
            try:
                save()
            except graphexec.GraphFault as e:  # rolled back, graph writes and all: the call starts again for a person
                log.error("call %s: the flow graph could not start: %s", cid, e.reason)
                call["flow"], call["start_fault"], engine = None, True, None
                save()
        except DB_ERRORS as e:
            if isinstance(e, pgconn.CommitUnknown):  # the row may exist: remove it if the database is back, else the reaper ends it
                try:
                    with lock, store.tx():
                        store.delete_call(cid)
                except DB_ERRORS:
                    pass
            raise HTTPException(503, "state unavailable") from None
        calls[cid] = call
        if call["start_fault"]:
            audit(call, "flow", "refused", "line unavailable")  # the line refused; the call itself goes to a person
        try:
            dispatch_call(cid, False)
        except Exception as e:
            with lock:
                calls.pop(cid, None)
                try:
                    with store.tx():
                        store.delete_call(cid)
                except DB_ERRORS:
                    pass  # the row stays and the reaper ends it after token_ttl
            service.starts.dispatch_failed()  # the row is gone, so only this counts the start that got no agent
            if isinstance(e, HTTPException) and e.status_code == 503:  # the store, not the dispatcher: say so
                raise HTTPException(503, "state unavailable") from None
            raise HTTPException(502, "dispatch failed") from e
        otel.count(__name__, "synapse.call.events", attrs={"synapse.call.event": "started"}, unit="{call}")  # the call stored and dispatched
        emit_node_spans(cid, host)  # the start step's node runs, as every later move's
        # worker_token stays server-side; workers get it only in dispatch metadata
        if call["channel"] == "chat":  # no room token (it carries mic rights): POST /calls/{id}/voice-leg is the only source
            return {"call_id": cid, "room": call["room"], "keypad_token": keypad_token}
        return {"call_id": cid, "room": call["room"], "token": caller_jwt(call), "keypad_token": keypad_token,
                "livekit": livekit_info()}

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
        with lock:  # the salt alone: the PIN hash is slow and must not hold every call's lock
            srow = bank.execute("SELECT salt FROM customers WHERE id=?", (body.customer_id,)).fetchone()
        pre_salt = srow[0] if srow else bytes(16)
        pre_hash = _scrypt(body.pin, pre_salt)  # one PIN hash on every path (known, locked, unknown id): no timing tells them apart
        try:
            with escalate_after(call_id) as fire, mutate(call_id) as call:  # end and closed take the lock too, so the state cannot change between this check and the assignment below
                if call["state"] != "ended" and call.get("caller_sid") is None:  # no recorded participant to bind the verification to: a later joiner would count as the first
                    audit(call, "verify", "refused", "caller not joined")
                    raise HTTPException(409, "caller not joined")
                row = bank.execute("SELECT salt,pin_hash,failures,pin_failure_at FROM customers WHERE id=?" + for_update,
                                   (body.customer_id,)).fetchone()
                if row and row[2] and not pin_failures(row[2], row[3]):  # lapsed: written back, so the next miss counts from one
                    bank.execute("UPDATE customers SET failures=0, pin_failure_at=NULL WHERE id=?", (body.customer_id,))
                    row = (*row[:2], 0, None)
                known = body.customer_id if row else None  # an unknown id is probe text: never in a row
                def keypad_miss(klass):
                    """The one customer-visible trace of a keypad miss: a per-call count, a person after the third. What the id was
                    (real, invented, locked) goes to staff in the attachment alone, as a class and never as the typed text."""
                    call["keypad_misses"] = call.get("keypad_misses", 0) + 1
                    if call["keypad_misses"] == MAX_FAILURES:
                        fire.append((call["record"].active, "account_locked", "account_locked", {"keypad_misses": klass}))

                res = Resource("call", call_id, owner=call["customer_id"], attrs={
                    "customer_id": body.customer_id, "locked": row is not None and row[2] >= MAX_FAILURES})
                d = decider.decide(request, subject, "call.verify", res, decider.ctx(call_facts(call, studio)),
                                   call_id=call_id, customer=known)
                if not d.allow:
                    if d.reason == "already verified":
                        # no PIN check is made, so nothing counts toward a lockout; the record and handles stay the first customer's
                        audit(call, "verify", "refused", "already verified")
                    elif d.reason == "account locked":
                        audit({**call, "customer_id": None}, "verify", "refused", "account locked")
                        tried(call_id, known)
                        keypad_miss("account locked")
                    deny(d)
                allowed = True

                def bad_credentials():
                    audit(call, "verify", "refused", "bad credentials")
                    decider.outcome(request, subject, "call.verify", ok=False, reason="bad credentials", call_id=call_id, customer=known)
                    raise HTTPException(401, VERIFY_FAILED)

                if row is None:
                    # unknown account: same answer, same cost (pre_hash above) and same third-miss escalation as a known one (no account oracle)
                    keypad_miss("id not verified")
                    bad_credentials()
                salt, pin_hash, _, _ = row
                ok = hmac.compare_digest(pre_hash if salt == pre_salt else _scrypt(body.pin, salt), pin_hash)  # a salt changed since the read: rehash
                ok &= bank.execute("SELECT 1 FROM cards WHERE customer_id=? AND last4=?",
                                   (body.customer_id, body.card_last4)).fetchone() is not None
                if not ok:
                    bank.execute("UPDATE customers SET failures=failures+1, pin_failure_at=? WHERE id=?", (wall_clock(), body.customer_id))
                    tried(call_id, known)
                    keypad_miss("id verified")
                    bad_credentials()
                bank.execute("UPDATE customers SET failures=0, pin_failure_at=NULL, voice_failures=0, voice_failure_at=NULL WHERE id=?",
                             (body.customer_id,))  # the keypad is the honest customer's way past a voice lock
                call["state"], call["customer_id"] = "verified", body.customer_id
                note_identity(call_id, body.customer_id)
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

    def tried(call_id, cid):
        if cid:  # a known id only: an unknown one is probe text
            bank.execute("INSERT INTO call_tries VALUES(?,?) ON CONFLICT DO NOTHING", (call_id, cid))

    def pin_failures(count, last_at):
        """Wrong PINs that still count: all of them lapse PIN_LOCK_DECAY after the last one. A try while locked checks no PIN
        and moves nothing, so nobody can hold a customer's lock open by trying. A count with no time (a bank the migration
        has not seen) still counts."""
        return 0 if count and last_at is not None and wall_clock() - last_at >= PIN_LOCK_DECAY else count

    def pin_locked(cid) -> bool:
        row = bank.execute("SELECT failures,pin_failure_at FROM customers WHERE id=?", (cid,)).fetchone()
        return bool(row) and pin_failures(*row) >= MAX_FAILURES

    def live_failures(count, first_at):
        """A failure count lapses VOICE_LOCK_WINDOW seconds after its first failure, so a stranger cannot lock the honest
        customer out for good. A first_at in the future (the monotonic clock restarted) counts as lapsed."""
        now = clock()
        return 0 if not count or first_at is None or now < first_at or now - first_at >= lock_window else count

    def failures(cid, kind):  # kind is "voice" or "dob", never caller input
        k = ident(kind, FAILURE_KINDS)
        row = bank.execute(f"SELECT {k}_failures,{k}_failure_at FROM customers WHERE id=?", (cid,)).fetchone()
        return live_failures(*row) if row else 0

    def note_failure(cid, kind):
        k = ident(kind, FAILURE_KINDS)
        row = bank.execute(f"SELECT {k}_failures,{k}_failure_at FROM customers WHERE id=?" + for_update, (cid,)).fetchone()
        live = live_failures(*row)
        bank.execute(f"UPDATE customers SET {k}_failures=?,{k}_failure_at=? WHERE id=?",
                     (live + 1, row[1] if live else clock(), cid))

    def has_consent(cid) -> bool:
        return bank.execute("SELECT 1 FROM voice_consent WHERE customer_id=? AND revoked_at IS NULL", (cid,)).fetchone() is not None

    def voice_status(cid) -> str:
        if voiceprints.has(cid) and has_consent(cid):
            return "enrolled"
        return "opted_out" if bank.execute("SELECT 1 FROM voice_optout WHERE customer_id=?", (cid,)).fetchone() else "not_enrolled"

    def tombstone(cid, status) -> None:
        bank.execute("INSERT INTO voice_optout(customer_id, status, at) VALUES (?,?,?) "
                     "ON CONFLICT(customer_id) DO UPDATE SET status=excluded.status, at=excluded.at", (cid, status, time.time()))

    @app.post("/calls/{call_id}/voice/verify")
    def voice_verify(call_id: str, body: VoiceBody, x_caller_sid: str = Header(""), _gate=worker_gate("call.voice_verify")):
        with mutate(call_id) as call:
            if call["state"] == "ended":
                raise HTTPException(409, REASON_CALL_ENDED)
            check_caller(call, x_caller_sid)  # a probe from a participant that is no longer the caller proves nothing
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
            consented = has_consent(body.customer_id)
            if known and not locked and consented and score is not None and score >= voice_threshold:
                bank.execute("UPDATE customers SET voice_failures=0, voice_failure_at=NULL WHERE id=?", (body.customer_id,))
                rec = call["record"]
                call["state"], call["customer_id"] = "verified", body.customer_id
                note_identity(call_id, body.customer_id)
                if not meets_tier(rec.tier, "voice_verified"):
                    rec.tier = "voice_verified"
                ids = [r[0] for r in bank.execute("SELECT card_id FROM cards WHERE customer_id=? ORDER BY card_id", (body.customer_id,))]
                call["handles"] = {f"card-{i}": card_id for i, card_id in enumerate(ids, 1)}
                audit(call, "voice_verify", "allowed")
                return {"verified": True}
            # a wrong probe, an unenrolled or unknown customer and a locked customer give the same answer and the same row
            if known and not locked and consented and score is not None:  # only a live template with consent: a stranger's probes for others lock nobody
                note_failure(body.customer_id, "voice")
            audit(call, "voice_verify", "refused", REASON_NO_MATCH)
            return {"verified": False, "attempts_left": MAX_VOICE_ATTEMPTS - call["voice_attempts"]}

    def dob_locked(cid) -> bool:
        row = bank.execute("SELECT dob_locked_at FROM customers WHERE id=?", (cid,)).fetchone()
        return bool(row and row[0])

    def dob_count(col, val, since=0.0) -> int:  # col is "customer_id" or "call_id", never caller input
        return bank.execute(f"SELECT COUNT(*) FROM dob_failure_log WHERE {ident(col, ('customer_id', 'call_id'))}=? AND at>?",
                            (val, since)).fetchone()[0]

    @app.post("/calls/{call_id}/dob")
    def dob(call_id: str, body: DobBody, x_caller_sid: str = Header(""), _gate=worker_gate("call.dob_verify")):
        pre = None  # (customer, salt, hash): the date hash is slow and runs before the app lock; the locked part re-checks both ids
        if (peek := get_call(call_id)["customer_id"]) and dob_pepper is not None:
            with lock:
                got = bank.execute("SELECT dob_salt FROM customers WHERE id=?", (peek,)).fetchone()
            if got and got[0] is not None:
                pre = (peek, got[0], _dob_hash(body.dob, got[0], dob_pepper))
        with mutate(call_id) as call:
            if call["state"] == "ended":
                raise HTTPException(409, REASON_CALL_ENDED)
            check_caller(call, x_caller_sid)
            cid = call["customer_id"]
            if not cid or not meets_tier(call["record"].tier, "voice_verified"):
                audit(call, "dob_verify", "refused", REASON_TIER_TOO_LOW)
                raise HTTPException(403, REASON_TIER_TOO_LOW)
            if dob_locked(cid) or dob_count("call_id", call_id) >= MAX_DOB_FAILURES:
                audit(call, "dob_verify", "refused", REASON_DOB_LOCKED)
                raise HTTPException(403, REASON_DOB_LOCKED)
            salt, stored = bank.execute("SELECT dob_salt,dob_hash FROM customers WHERE id=?", (cid,)).fetchone() or (None, None)  # a customer erased mid-call has no row
            if dob_pepper is None or stored is None:  # no hash can exist: refuse closed in the wrong-date shape, count nothing
                audit(call, "dob_verify", "refused", REASON_DOB_UNAVAILABLE)
                return {"verified": False, "attempts_left": MAX_DOB_FAILURES - dob_count("call_id", call_id)}
            if hmac.compare_digest(pre[2] if pre and pre[:2] == (cid, salt) else _dob_hash(body.dob, salt, dob_pepper), stored):
                bank.execute("DELETE FROM dob_failure_log WHERE customer_id=?", (cid,))
                call["record"].tier = "strong_verified"
                audit(call, "dob_verify", "allowed")
                return {"verified": True}
            now = time.time()  # wall clock: the rolling day and the lock outlive a restart
            bank.execute("INSERT INTO dob_failure_log VALUES(?,?,?)", (cid, call_id, now))
            audit(call, "dob_verify", "refused", REASON_NO_MATCH)
            if dob_count("customer_id", cid, now - DOB_WINDOW) >= MAX_DOB_FAILURES_PER_CUSTOMER:
                bank.execute("UPDATE customers SET dob_locked_at=? WHERE id=?", (now, cid))
                audit(call, "dob_locked", "allowed", "locked until staff unlock")
                return {"verified": False, "attempts_left": 0}
            return {"verified": False, "attempts_left": MAX_DOB_FAILURES - dob_count("call_id", call_id)}

    app.state.otp_outbox = getattr(sender, "outbox", {})  # the demo sender's: call id -> the code last sent. Memory only: no db, log, audit row or trace sees it

    def dob_miss(call, cid, call_id):
        """A wrong date, an unknown or locked customer: one answer, one row, one count (the S3 counters, as /dob)."""
        now = time.time()
        known = bank.execute("SELECT 1 FROM customers WHERE id=?", (cid,)).fetchone() is not None
        bank.execute("INSERT INTO dob_failure_log VALUES(?,?,?)", (cid if known else None, call_id, now))  # a typed unknown id is never stored
        tried(call_id, cid if known else None)
        audit(call, "chat_verify_start", "refused", REASON_NO_MATCH)
        if known and not dob_locked(cid) and dob_count("customer_id", cid, now - DOB_WINDOW) >= MAX_DOB_FAILURES_PER_CUSTOMER:
            bank.execute("UPDATE customers SET dob_locked_at=? WHERE id=?", (now, cid))
            audit(call, "dob_locked", "allowed", "locked until staff unlock")
        # the lock is silent: the per-call count, as an unknown id gets, so the lock moment is no account oracle
        return {"verified": False, "attempts_left": MAX_DOB_FAILURES - dob_count("call_id", call_id)}

    def kill_code(call_id) -> None:
        """A code is dead (expired, used up, replaced, locked out or consumed): the demo phone must stop showing it."""
        if sender is not None:
            try:
                sender.withdraw(call_id)
            except Exception as exc:  # a provider's failure must not abort a call's end; its text may hold the code
                log.error("code withdraw failed: %s", type(exc).__name__)

    def otp_hash(call_id, cid, code) -> bytes:
        return hmac.new(dob_pepper.encode(), f"{call_id}:{cid}:{code}".encode(), "sha256").digest()

    # The send runs inside the mutate on purpose. A failed send marks the new row used: it counts toward MAX_OTP_ISSUES,
    # is never live, and the caller may ask again. If the mutate fails after a good send (a database error), the
    # rollback drops the row: the code reached the phone but nothing can match it, and the issue is not counted.
    # So a code is never live without its stored hash. Moving the send out of the mutate was considered and left as is.
    def do_chat_verify_start(call_id, body, sid):
        cid = body.customer_id
        with lock:  # a read of the shared connection; the date hash below is slow, so it runs before the call's mutate
            row = bank.execute("SELECT dob_salt,dob_hash,contact FROM customers WHERE id=?", (cid,)).fetchone()
        on_file = bool(row and row[0] is not None and row[1] is not None)
        # one date hash on every path, against a dummy when no date is on file: an unknown id costs what a wrong date costs
        match = hmac.compare_digest(_dob_hash(body.dob, row[0] if on_file else bytes(16), dob_pepper or ""),
                                    row[1] if on_file else bytes(32))
        with mutate(call_id) as call:
            if call["state"] == "ended":
                raise HTTPException(409, REASON_CALL_ENDED)
            if not (chat_verify and call.get("channel") == "chat"):  # a pure chat call has no participant sid only with SYNAPSE_CHAT_VERIFY on; else the check stays (the caller page sends no sid: it gets the refusal)
                check_caller(call, sid)
            if call["customer_id"]:
                audit(call, "chat_verify_start", "refused", "already verified")
                raise HTTPException(409, "already verified")
            if sender is None:  # no code can go out: refuse before a date is tried or an issue is spent
                audit(call, "chat_verify_start", "refused", "code not sent")
                return {"sent": False, "unavailable": True}
            spent = dob_count("call_id", call_id) >= MAX_DOB_FAILURES or bank.execute(
                "SELECT COUNT(*) FROM otp WHERE call_id=?", (call_id,)).fetchone()[0] >= MAX_OTP_ISSUES
            if spent:  # nothing counted, nothing revealed: the wrong-date shape
                audit(call, "chat_verify_start", "refused", REASON_TOO_MANY_ATTEMPTS)
                return {"verified": False, "attempts_left": max(0, MAX_DOB_FAILURES - dob_count("call_id", call_id))}
            if not (on_file and match) or row[2] is None or dob_pepper is None or dob_locked(cid):
                return dob_miss(call, cid, call_id)
            code = f"{secrets.randbelow(10**6):06d}"
            bank.execute("UPDATE otp SET used=1 WHERE call_id=?", (call_id,))  # one live code per call
            kill_code(call_id)  # the old code is gone even if the insert below fails
            bank.execute("INSERT INTO otp(call_id,customer_id,code_hash,expires_at) VALUES(?,?,?,?)",
                         (call_id, cid, otp_hash(call_id, cid, code), wall_clock() + OTP_TTL))  # wall clock: the row outlives a restart
            audit(call, "chat_verify_start", "allowed")
            failed = None
            try:
                sender.send(call_id, row[2], code)
            except Exception as e:  # any failure, a provider bug too. Only the type leaves this block: an error raised later
                failed = type(e).__name__  # inside it would chain this one, and its message may hold the code
            if failed:  # the row counts as an issue (MAX_OTP_ISSUES) but is never live
                bank.execute("UPDATE otp SET used=1 WHERE call_id=?", (call_id,))
                log.warning("chat verify: code not sent: %s", failed)
                audit(call, "otp_issued", "refused", "code not sent")
                kill_code(call_id)
                return {"sent": False, "unavailable": True}
            log.info("chat verify: code sent to registered contact %s", "*" * (len(row[2]) - 2) + row[2][-2:])
            audit(call, "otp_issued", "allowed")
            return {"sent": True}

    @app.post("/calls/{call_id}/chat/verify/start")
    def chat_verify_start(call_id: str, body: ChatStartBody, x_caller_sid: str = Header(""), _gate=worker_gate("call.chat_verify_start")):
        return do_chat_verify_start(call_id, body, x_caller_sid)

    def do_chat_verify_code(call_id, body, sid):
        with mutate(call_id) as call:
            if call["state"] == "ended":
                raise HTTPException(409, REASON_CALL_ENDED)
            if not (chat_verify and call.get("channel") == "chat"):  # a pure chat call has no participant sid only with SYNAPSE_CHAT_VERIFY on; else the check stays (the caller page sends no sid: it gets the refusal)
                check_caller(call, sid)
            row = bank.execute("SELECT rowid,customer_id,code_hash,expires_at,attempts FROM otp WHERE call_id=? AND used=0",
                               (call_id,)).fetchone()
            dead = {"verified": False, "attempts_left": 0}
            if not row:
                audit(call, "otp_verify", "refused", REASON_OTP_DEAD)
                return dead
            rid, cid, stored, expires, attempts = row
            if wall_clock() >= expires or dob_locked(cid):
                bank.execute("UPDATE otp SET used=1 WHERE rowid=?", (rid,))
                kill_code(call_id)
                audit(call, "otp_verify", "refused", REASON_OTP_EXPIRED)
                return dead
            if not hmac.compare_digest(otp_hash(call_id, cid, body.code), stored):
                attempts += 1
                bank.execute("UPDATE otp SET attempts=?, used=? WHERE rowid=?", (attempts, attempts >= MAX_OTP_ATTEMPTS, rid))
                if attempts >= MAX_OTP_ATTEMPTS:
                    kill_code(call_id)
                audit(call, "otp_verify", "refused", REASON_OTP_WRONG)
                return {"verified": False, "attempts_left": MAX_OTP_ATTEMPTS - attempts}
            bank.execute("UPDATE otp SET used=1 WHERE rowid=?", (rid,))
            bank.execute("DELETE FROM dob_failure_log WHERE customer_id=?", (cid,))
            kill_code(call_id)
            rec = call["record"]
            call["state"], call["customer_id"] = "verified", cid
            note_identity(call_id, cid)
            call.pop("chat_expect", None)  # verified by this route (the page's own form): no secret is wanted any more
            if rec.tier != "strong_verified":
                rec.tier = "strong_verified"
            ids = [r[0] for r in bank.execute("SELECT card_id FROM cards WHERE customer_id=? ORDER BY card_id", (cid,))]
            call["handles"] = {f"card-{i}": card_id for i, card_id in enumerate(ids, 1)}
            audit(call, "otp_verify", "allowed")
            return {"verified": True}

    @app.post("/calls/{call_id}/chat/verify/code")
    def chat_verify_code(call_id: str, body: ChatCodeBody, x_caller_sid: str = Header(""), _gate=worker_gate("call.chat_verify_code")):
        return do_chat_verify_code(call_id, body, x_caller_sid)

    if chat_verify:  # the caller page's own routes: the same logic, the call's keypad token, per-call windows; absent without the flag, as chat/expect
        verify_w = Window(10, 60.0)

        @app.post("/calls/{call_id}/caller/chat/verify/start")
        def caller_chat_verify_start(call_id: str, body: CallerChatStartBody, _gate=caller_gate("call.caller_verify_start")):
            budget(verify_w, call_id)
            return do_chat_verify_start(call_id, body, "")

        @app.post("/calls/{call_id}/caller/chat/verify/code")
        def caller_chat_verify_code(call_id: str, body: CallerChatCodeBody, _gate=caller_gate("call.caller_verify_code")):
            budget(verify_w, call_id)
            return do_chat_verify_code(call_id, body, "")

    @app.post("/calls/{call_id}/reset_verification")
    def reset_verification(call_id: str, x_caller_sid: str = Header(""), _gate=worker_gate("call.reset_verification")):
        with mutate(call_id) as call:
            if call["state"] == "ended":  # a hang-up keeps the customer: the memory save at close needs it
                raise HTTPException(409, REASON_CALL_ENDED)
            check_caller(call, x_caller_sid)
            audit(call, "reset_verification", "allowed")
            rec = call["record"]
            call["state"], call["customer_id"], rec.tier = "unverified", None, "unverified"
            call["pending"], rec.pending, call["handles"] = None, [], {}  # voice_attempts is kept
            rec.summary, rec.recall = "", []
        return {"state": "unverified"}

    @app.post("/calls/{call_id}/voice/enrol")
    def voice_enrol_route(call_id: str, body: EnrolBody, x_caller_sid: str = Header(""), _gate=worker_gate("call.voice_enrol")):
        """Enrol the caller's voice: only on this call's strong verification, only with a spoken yes, only into the sealed
        store. Nothing is kept unless every check passes; consent is recorded with the server's wall time."""
        if not voice_enrol:
            raise HTTPException(404, "not found")
        with mutate(call_id) as call:
            if call["state"] == "ended":
                raise HTTPException(409, REASON_CALL_ENDED)
            check_caller(call, x_caller_sid)
            cid = call["customer_id"]
            if not cid or not tier_ok(call["record"].tier, "voice.enrol"):
                audit(call, "voice_enrol", "refused", REASON_TIER_TOO_LOW)
                raise HTTPException(403, REASON_TIER_TOO_LOW)
            if not body.consent:
                audit(call, "voice_enrol_declined", "allowed")  # no consent row, no template; only the tombstone
                tombstone(cid, "declined")
                return {"enrolled": False}
            if len(body.embeddings) < ENROL_SAMPLES:
                audit(call, "voice_enrol", "refused", "too few samples")
                raise HTTPException(422, "too few samples")
            if voiceprints.has(cid):
                audit(call, "voice_enrol", "refused", "already enrolled")
                raise HTTPException(409, "already enrolled")
            bank.execute("INSERT INTO voice_consent(customer_id, call_id, granted_at) VALUES (?,?,?)", (cid, call_id, time.time()))
            audit(call, "voice_enrol_consent", "allowed")
            try:
                voiceprints.enrol(cid, body.embeddings)
            except Exception as e:  # the type only; the consent row goes too, so nothing is half-enrolled
                log.warning("voice enrol failed: %s", type(e).__name__)
                bank.execute("DELETE FROM voice_consent WHERE customer_id=? AND call_id=?", (cid, call_id))
                audit(call, "voice_enrol", "refused", "store unavailable")
                raise HTTPException(503, "store unavailable") from None
            bank.execute("DELETE FROM voice_optout WHERE customer_id=?", (cid,))  # only now: a fresh consent row and a stored template exist
            audit(call, "voice_enrol", "allowed")
        return {"enrolled": True}

    def revoke_consent(cid, call=None) -> None:  # erase: the consent rows are deleted with the template, not just marked
        n = bank.execute("DELETE FROM voice_consent WHERE customer_id=?", (cid,)).rowcount
        if n and call is not None:
            audit(call, "voice_consent_revoked", "allowed")

    def erase_voice(cid, call) -> bool:
        """The one erase: template, then consent rows (the audit row names no biometric content)."""
        deleted = voiceprints.delete(cid)
        revoke_consent(cid, call)
        tombstone(cid, "erased")
        return deleted

    forget_w = Window(5, 60.0)  # the caller page's forget: per call id, apart from every staff route

    @app.post("/calls/{call_id}/voice/forget")
    def voice_forget(call_id: str, _gate=caller_gate("call.voice_forget")):
        """The caller page deletes the caller's own voiceprint; only a strong-verified call may, and a repeat deletes nothing."""
        if not forget_w.admit(call_id, clock()):
            raise HTTPException(429, "too many requests", headers={"Retry-After": "60"})
        with mutate(call_id) as call:
            if call["state"] == "ended":
                raise HTTPException(409, REASON_CALL_ENDED)
            if not call["customer_id"] or not tier_ok(call["record"].tier, "forget_voiceprint"):
                audit(call, "forget_voiceprint", "refused", REASON_TIER_TOO_LOW)  # 409, not 403: the page reads 403 as an expired session
                raise HTTPException(409, REASON_TIER_TOO_LOW)
            deleted = erase_voice(call["customer_id"], call)
            audit(call, "forget_voiceprint", "allowed")
        return {"deleted": deleted}

    def forget_approved(rid, scope) -> bool:
        """An unused approval of this forget scope, decided at most CONFIRM_TTL ago: a stale one never runs a forget (a new yes
        asks a person again, and the invariant voids the old one)."""
        rev = hitl.get(bank, rid) if rid else None
        return hitl.usable(rev, scope) and 0 <= time.time() - rev["decided_at"] <= CONFIRM_TTL

    def spend_forget_yes(call, scope, action):
        """A forget destroys data: it runs only on the caller's spoken yes that worker code recorded here for this scope
        (POST /forget/confirm), at most CONFIRM_TTL old, once. Memory only: a yes never survives a restart (ruling 2).
        With a review rule, also only on a person's approval of this scope, spent with it."""
        p = call.get("pending") or {}
        rid = p.get("review") if p.get("action") == FORGET_TOOL else None
        if review_need(call, FORGET_TOOL) and not forget_approved(rid, scope):
            audit(call, action, "refused", "review pending")
            raise HTTPException(403, "review pending")
        yes = call.pop("forget_yes", None)
        if not yes or yes["scope"] != scope or not 0 <= clock() - yes["at"] <= CONFIRM_TTL:
            audit(call, action, "refused", "not confirmed")
            raise HTTPException(403, "not confirmed")
        if rid:
            hitl.consume(bank, rid, time.time())
            call["pending"] = None

    @app.post("/calls/{call_id}/forget/confirm")
    def forget_confirm(call_id: str, body: ForgetConfirmBody, x_caller_sid: str = Header(""), _gate=worker_gate("call.forget_confirm")):
        """Worker code matched the caller's spoken yes to the forget read-back: the next forget of that scope may run."""
        action = "forget_me" if body.scope == "everything" else "forget_voiceprint"
        with mutate(call_id) as call:
            if call["state"] == "ended":
                raise HTTPException(409, REASON_CALL_ENDED)
            check_caller(call, x_caller_sid)
            if not call["customer_id"] or not tier_ok(call["record"].tier, action):
                audit(call, action, "refused", REASON_TIER_TOO_LOW)
                raise HTTPException(403, REASON_TIER_TOO_LOW)
            call["forget_yes"] = {"scope": body.scope, "at": clock()}
            audit(call, "forget_confirm", "allowed", body.scope)  # the yes, apart from the forget that may follow it
            out = {"confirmed": True}
            p = call.get("pending") or {}
            if review_need(call, FORGET_TOOL) and not (p.get("action") == FORGET_TOOL and p.get("card_id") == body.scope
                                                         and forget_approved(p.get("review"), body.scope)):
                if p and p.get("action") != FORGET_TOOL:
                    release(call, "rejected")  # another action waited on the caller or a person: it is over, as a new request ends it
                call["pending"] = {"action": FORGET_TOOL, "card_id": body.scope, "confirmed_at": None}  # what the review holds
                hold_for_review(call, FORGET_TOOL, body.scope, out, {"scope": body.scope})
        return out

    @app.delete("/calls/{call_id}/voiceprint")
    def forget_voiceprint(call_id: str, x_caller_sid: str = Header(""), _gate=worker_gate("call.forget_voiceprint")):
        with mutate(call_id) as call:
            if call["state"] == "ended":
                raise HTTPException(409, REASON_CALL_ENDED)
            check_caller(call, x_caller_sid)
            if not call["customer_id"] or not tier_ok(call["record"].tier, "forget_voiceprint"):
                audit(call, "forget_voiceprint", "refused", REASON_TIER_TOO_LOW)
                raise HTTPException(403, REASON_TIER_TOO_LOW)
            spend_forget_yes(call, "voice", "forget_voiceprint")
            deleted = erase_voice(call["customer_id"], call)
            audit(call, "forget_voiceprint", "allowed")
        return {"deleted": deleted}

    def forget_customer(cid):
        """Memory first, then the voiceprint (the caller's way back in): a failure leaves everything after it in place.
        Every step is idempotent, so a retry repeats only what remains. Returns the answer and the audit reason."""
        with lock:  # first, and kept on a partial: a summary in flight on a live call of this customer must not land after it
            for live in [c["id"] for c in calls.values() if c["customer_id"] == cid and c["state"] != "ended"]:
                with mutate(live) as c:
                    c["record"].summary, c["record"].recall, c["summary_off"] = "", [], True  # stored: a restart keeps the fence
        deleted = None
        for _ in range(2):  # one retry
            try:
                deleted = memory_delete(cid)
                break
            except Exception as e:  # the type only: never the text
                log.warning("forget: memory delete failed: %s", type(e).__name__)
        if deleted is None:
            return {"done": False, "remaining": ["memory"]}, "partial: memory"
        with lock:  # the lock the enrol and in-call forget routes hold (mutate): no enrol lands between the delete and the consent rows
            try:
                had_voiceprint = voiceprints.delete(cid)
            except Exception as e:
                log.warning("forget: voiceprint delete failed: %s", type(e).__name__)
                return {"done": False, "remaining": ["voiceprint"]}, "partial: voiceprint"
            with store.tx():  # the rows together, in one transaction (before: three autocommitted deletes)
                revoke_consent(cid)  # after the template is gone; the admin route's own audit row covers it
                bank.execute("DELETE FROM voice_optout WHERE customer_id=?", (cid,))  # a full erase keeps nothing of the caller
                bank.execute("DELETE FROM call_tries WHERE customer_id=?", (cid,))  # the ids a call typed and missed
                bank.execute("DELETE FROM disputes WHERE customer_id=?", (cid,))  # they hold the caller's own words
                hitl.drop_payloads(bank, "call_id IN (SELECT id FROM calls WHERE customer_id=?)", (cid,))  # a review's copy of them
                # the graph threads of every call of this customer; a live call's head is rebuilt from its position on its next move
                store.drop_checkpoints([r[0] for r in bank.execute("SELECT id FROM calls WHERE customer_id=?", (cid,)).fetchall()])
                refs.erase(bank, cid)  # the mapping goes last: rows holding the old ref no longer lead here; the bank row gets a fresh ref
        held = " and ".join(n for n, had in (("memory", deleted), ("voiceprint", had_voiceprint)) if had) or "nothing held"
        return {"done": True}, f"forgotten: {held}"  # what was held, never a count: a registered reason has no digit

    @app.post("/calls/{call_id}/forget")
    def forget_me(call_id: str, request: Request, x_caller_sid: str = Header(""), _gate=worker_gate("call.forget_me")):
        with mutate(call_id) as call:
            if call["state"] == "ended":
                raise HTTPException(409, REASON_CALL_ENDED)
            check_caller(call, x_caller_sid)
            if not call["customer_id"] or not tier_ok(call["record"].tier, "forget_me"):
                audit(call, "forget_me", "refused", REASON_TIER_TOO_LOW)  # it destroys data: a voice match alone is not enough
                raise HTTPException(403, REASON_TIER_TOO_LOW)
            spend_forget_yes(call, "everything", "forget_me")
            cid, snapshot = call["customer_id"], {"id": call["id"], "customer_id": cref(call["customer_id"])}  # the row keeps the erased ref
        result, reason = forget_customer(cid)  # outside the lock: it waits on another service
        audit(snapshot, "forget_me", "allowed" if result["done"] else "refused", reason)
        if not result["done"]:
            request.scope.setdefault("state", {})["act_failed"] = reason  # the chain outcome says error, not ok
        return result

    def staff_typed(cid):
        """The row subject for an id staff typed: its ref when a customer has it, else no id and the class unknown."""
        with lock:  # the shared connection: another route's write on it at the same moment raises InterfaceError
            known = bank.execute("SELECT 1 FROM customers WHERE id=?", (cid,)).fetchone() and refs.ref_of(bank, cid)
        if known:
            return {"id": None, "customer_id": known}, None
        return {"id": None, "customer_id": None}, "unknown"

    def not_own_customer(request, customer_id, user, action):
        """Separation of duties: the console names its supervisor by staff id, and one who ever owned an escalation of a call
        verified as this customer cannot lift its lock. The retention identity names nobody. A lookup that fails refuses."""
        peer = request.scope.get("state", {}).get("peer")
        if not user:
            if peer == "console":  # the console always names its user: a request without one is not the console's
                raise staff_escalation.Refused("bad_request")
            return
        if not STAFF_ID.fullmatch(user):
            raise staff_escalation.Refused("bad_request")
        if (eng := getattr(app.state, "escalation", None)) is None:
            return  # no person desk: nobody can have handled a call
        try:
            with lock:  # the shared connection, as staff_typed
                mine = eng.store.handled_customer(user, customer_id)
        except Exception as e:
            log.warning("unlock: separation of duties lookup failed: %s", type(e).__name__)
            raise staff_escalation.Refused("unavailable") from None
        if mine:
            row, klass = staff_typed(customer_id)
            audit(row, action, "refused", "own call unlock refused", actor=peer or "admin", customer_class=klass)
            raise staff_escalation.Refused("separation_of_duties")

    @app.post("/admin/customers/{customer_id}/dob_unlock")
    def admin_dob_unlock(request: Request, customer_id: str = PathParam(pattern=r"^C[0-9]{4}$"), x_staff_token: str = Header(""),
                         x_staff_id: str = Header("")):
        # the mTLS route policy names the staff identity; this handler also checks the credential, whatever the transport
        with recorded(request, subject_of(request, None), "staff.dob_unlock", None, None) as armed:  # the chain's customer field takes a whole id only
            armed.on = True  # the decision allowed it; a bad token is an error outcome
            staff_check(x_staff_token)
            not_own_customer(request, customer_id, x_staff_id, "dob_unlock")
            with lock, store.tx():  # the same lock and transaction as a call's mutate: a rollback there cannot undo the unlock
                was = dob_locked(customer_id)
                if was:  # a refused unlock changes nothing: the failure log still counts toward a later lock
                    bank.execute("UPDATE customers SET dob_locked_at=NULL WHERE id=?", (customer_id,))
                    bank.execute("DELETE FROM dob_failure_log WHERE customer_id=?", (customer_id,))
            row, klass = staff_typed(customer_id)
            audit(row, "dob_unlock", "allowed" if was else "refused", "unlocked" if was else "was not locked",
                  actor=request.scope.get("state", {}).get("peer") or "admin", customer_class=klass)
            if not was:
                request.scope.setdefault("state", {})["act_failed"] = "was not locked"
            return {"unlocked": was}

    @app.post("/admin/customers/{customer_id}/pin_unlock")
    def admin_pin_unlock(request: Request, customer_id: str = PathParam(pattern=r"^C[0-9]{4}$"), x_staff_token: str = Header(""),
                         x_staff_id: str = Header("")):
        # as dob_unlock: the mTLS route policy names the identities (retention, console); this handler checks the credential
        with recorded(request, subject_of(request, None), "staff.pin_unlock", None, None) as armed:  # the chain's customer field takes a whole id only
            armed.on = True  # the decision allowed it; a bad token is an error outcome
            staff_check(x_staff_token)
            not_own_customer(request, customer_id, x_staff_id, "pin_unlock")
            with lock, store.tx():  # the verify route's lock and transaction: a miss cannot land between the check and the reset
                was = pin_locked(customer_id)  # an unknown id, a lapsed lock and a few misses all answer "was not locked"
                if was:  # the keypad count only: the date-of-birth lock, voice counts and cards are other locks
                    bank.execute("UPDATE customers SET failures=0, pin_failure_at=NULL WHERE id=?", (customer_id,))
            row, klass = staff_typed(customer_id)
            audit(row, "pin_unlock", "allowed" if was else "refused", "unlocked" if was else "was not locked",
                  actor=request.scope.get("state", {}).get("peer") or "admin", customer_class=klass)
            if not was:
                request.scope.setdefault("state", {})["act_failed"] = "was not locked"
            return {"unlocked": was}

    @app.post("/admin/customers/{customer_id}/forget")
    def admin_forget(request: Request, customer_id: str = PathParam(pattern=r"^C[0-9]{4}$"), x_staff_token: str = Header("")):
        # the mTLS route policy names the staff identity; this handler also checks the credential, whatever the transport
        with recorded(request, subject_of(request, None), "staff.customer_forget", None, None) as armed:  # the chain's customer field takes a whole id only
            armed.on = True  # the decision allowed it; a bad token is an error outcome
            staff_check(x_staff_token)
            row, klass = staff_typed(customer_id)  # before the act: what the id was, not what is left of it
            result, reason = forget_customer(customer_id)
            audit(row, "forget_me", "allowed" if result["done"] else "refused", reason,
                  actor=request.scope.get("state", {}).get("peer") or "admin", customer_class=klass)
            if not result["done"]:
                request.scope.setdefault("state", {})["act_failed"] = reason
            return result

    @app.get("/staff/customers/{customer_id}/voice")
    def staff_voice_status(customer_id: str = PathParam(pattern=r"^C[0-9]{4}$"), x_staff_token: str = Header("")):
        """The admin console's view of a customer's voice opt-in: two booleans, never a template."""
        staff_check(x_staff_token)
        with lock:  # the shared connection, as staff_typed: a write on it at the same moment raises InterfaceError
            return {"enrolled": voiceprints.has(customer_id), "consent": has_consent(customer_id)}

    @app.get("/staff/customers/{customer_id}/locks")
    def staff_customer_locks(customer_id: str = PathParam(pattern=r"^C[0-9]{4}$"), x_staff_token: str = Header("")):
        """The console's lock view for an id staff typed: two booleans. An unknown id reads as not locked, so it tells nothing."""
        staff_check(x_staff_token)
        with lock:  # the shared connection, as staff_typed
            return {"pin_locked": pin_locked(customer_id), "dob_locked": dob_locked(customer_id)}

    @app.post("/staff/customers/ref")
    def staff_customer_ref(body: RefBody, x_staff_token: str = Header("")):
        """The ref store for the console: a bank id answers its active ref (null when none), a ref answers who it is (an erased
        one names nobody). The console checks the role and writes the audit row; both values travel in the body only."""
        staff_check(x_staff_token)
        with lock:  # the shared connection, as staff_typed
            if body.customer_id is not None:
                return {"ref": refs.ref_of(bank, body.customer_id)}
            found = refs.resolve(bank, body.ref)
        if found is None:
            raise HTTPException(404, "not found")
        return found

    @app.get("/staff/voice/summary")
    def staff_voice_summary(x_staff_token: str = Header("")):
        """Aggregate counts for the admin console; no customer id, no per-customer row."""
        staff_check(x_staff_token)
        n = lambda st: bank.execute("SELECT COUNT(*) FROM voice_optout WHERE status=?", (st,)).fetchone()[0]  # noqa: E731
        with lock:  # the shared connection, as staff_typed
            return {"enrolled": sum(has_consent(c) for c in voiceprints._t), "opted_out": n("declined"), "erased": n("erased")}

    @app.get("/staff/connectors/breakers")
    def staff_breakers(x_staff_token: str = Header("")):
        """{key: state} for every connector breaker this process has seen; a key not listed is closed."""
        staff_check(x_staff_token)
        return {"breakers": breaker.states()}

    @app.post("/calls/{call_id}/caller_joined")
    def caller_joined(call_id: str, body: CallerJoined, _gate=worker_gate("call.caller_joined", lapse=True)):
        # the worker reports the caller is in the room, so the call keeps its line until it ends, not for CALL_TOKEN_TTL
        call = get_call(call_id)  # the worker is authenticated and the decision made by the gate
        reap()
        first = False
        with mutate(call_id) as c:
            if c["state"] == "ended":
                raise HTTPException(409, "call ended")
            old = c.get("caller_sid")
            if old == body.sid:  # repeat reports change nothing and are not audited again
                return {"joined": True}
            c["caller_sid"] = body.sid  # saved with the call by mutate: a restart must not bring the old verification back
            if old is not None:
                drop_verification(c, body.sid)
                audit(c, "caller_rejoined", "allowed", "new participant; verification dropped")
                return {"joined": True, "reverify": True}
            if not c["caller_joined"]:
                c["caller_joined"] = first = True
                audit(c, "caller_joined", "allowed")
        if first:
            limiter.mark_joined(call_id)
        return {"joined": True}

    @app.get("/calls/{call_id}/state")
    def state(call_id: str, x_caller_sid: str = Header(""), _gate=worker_gate("call.read_state")):
        with mutate(call_id) as call:  # memory and knowledge forward the worker's sid, so a thief's request cannot read "verified"
            check_caller(call, x_caller_sid, read=True, chat_ok=True)
            out = {"state": call["state"], "tier": call["record"].tier, "agent": call["record"].active}  # knowledge scopes a search by the agent named here
            if call.get("guard_locked"):  # the memory service refuses a recall on a locked call
                out["guard_locked"] = True
            if voice_as_strong():  # memory and knowledge honour the demo switch only when this service has it on too
                out["voice_as_strong"] = True
            if (t := stored_trace(call_id)) and all(t):  # memory's spans for this call hang on its root (tracing.join_call)
                out["traceparent"] = f"00-{t[0]}-{t[1]}-01"
            if call["customer_id"]:  # kept after hang-up so the summary can still be saved
                out["customer_id"] = call["customer_id"]
                if "forget_me" in (agent_view(call, studio) or NO_AGENTS).impls(call["record"].active):
                    out["forget_ok"] = True  # the memory service forgets only for an active agent whose pin grants forget_me
                # the memory service's episode row, from the record's code-written fields; present before the end too,
                # since the worker's hang-up save can reach memory before the call is marked ended
                rec = call["record"]
                out["episode"] = {"intent": rec.intent, "done": rec.done, "pending": rec.pending, "hops": rec.hops,
                                  **({"ended_reason": call["ended_reason"]} if call.get("ended_reason") else {})}
            return out

    escalating: set[str] = set()  # calls whose guard escalation is between its claim and its mark (memory only, under the lock)

    def guard_escalate(call_id, agent, label) -> bool:
        """A locked call asks for a person, once per call (the worker's guard flag and an observer lock). The caller has
        claimed `call_id` in `escalating` under the call's lock. False when the engine failed, so the next flag retries; the
        lock is never undone and the call never ends here. Blocking."""
        eng = getattr(app.state, "escalation", None)
        try:
            m = eng.trigger(call_id, agent, "ai_flag", "guard_flag", kind=escalation_kind(call_id),  # a repeat on an open escalation adds none (engine R18)
                            admit=lambda: limiter.admit_escalation(call_id, clock()) is None)  # counted like every trigger
            if m.eid is None:
                capped_row(call_id)
            with mutate(call_id) as call:  # the once-per-call mark only after the engine took it: a failure is retried by the next flag
                call["guard_escalated"] = True
                audit(call, "guard_flag", "allowed", "guard escalation requested")
            if m.mode == "waiting":
                staff_escalation.enter_escalate_step(ctx, call_id)
            else:  # R1 unstaffed, R2 outside hours or R18 repeat: the flow is not moved; leave a trace (class and engine row only)
                log.warning("guard flag kind=%s row=%s mode=%s: not queued", label, m.row, m.mode)
                with mutate(call_id) as call:
                    audit(call, "guard_flag", "allowed", "guard escalation not queued")
        except Exception as e:
            log.error("guard escalation failed: %s", type(e).__name__)
            return False
        finally:
            escalating.discard(call_id)  # the mark is set, or the engine failed and the next flag retries
        return True

    def guard_of(call) -> GuardProfile:
        """The active agent's pinned guardrail over what call-state always runs with."""
        g = (pinned_agents(call).get(call["record"].active) or {}).get("guardrail")
        try:
            return effective(guard_profile, to_profile(GuardrailDef.model_validate(g))) if g else guard_profile
        except ValueError:  # an error here would roll back the lock being written: take the strictest gate instead
            log.error("call %s: pinned guardrail unreadable", call["id"])
            return replace(guard_profile, verdict_gate="every_turn")

    def second_time(call_id, key, trigger) -> None:
        """Count one `key` on the call; from the second, a guardrail that names `trigger` asks for a person."""
        with mutate(call_id) as call:
            if call["state"] == "ended" or trigger not in guard_of(call).escalate_on:
                return
            counts = call.setdefault("tool_calls", {})
            counts[key] = counts.get(key, 0) + 1
            twice = counts[key] >= 2
        if twice and getattr(app.state, "escalation", None) is not None:
            observer_asks_person(call_id)

    def tool_refused(call_id, authorization, e: HTTPException) -> None:
        if e.status_code == 403 and worker_token_ok(get_call(call_id), authorization):  # a stranger's request counts nothing
            second_time(call_id, "refused", "tool_refused_twice")

    def on_signal(call_id, name, value, prev=None) -> None:
        if name == "sentiment" and value != "calm" and prev in (None, "calm"):  # a turn already counted is not counted again
            second_time(call_id, "negative", "sentiment_negative_twice")

    def observer_asks_person(call_id) -> None:
        """An observer lock asks for a person as the worker's guard flag does (the route refuses a lock with no engine)."""
        agent = None
        with mutate(call_id) as call:
            if call["state"] != "ended" and not call.get("guard_escalated") and call_id not in escalating:
                agent = call["record"].active
                escalating.add(call_id)  # claimed under the lock, as the guard flag claims it
        if agent is not None:
            guard_escalate(call_id, agent, "observer")

    @app.post("/calls/{call_id}/guard_flag", status_code=204)
    async def guard_flag(call_id: str, request: Request, _gate=worker_gate("call.guard_flag")):
        """The worker's guard flagged a caller turn: lock the call for the rest of its life. The body is the class enum, never
        text; a repeat changes nothing. An injection-class flag also escalates to a person, once per call, decided here."""
        try:  # lenient on purpose: a malformed body must never skip the lock. Only the exact word "injection" counts; nothing else is kept or echoed
            raw = await request.json()
            kind = "injection" if isinstance(raw, dict) and raw.get("kind") == "injection" else "other"
            rules = sorted({r for r in raw.get("rules", []) if isinstance(r, str) and r in GUARD_RULE_IDS}) if isinstance(raw, dict) and isinstance(raw.get("rules"), list) else []
            refused = raw.get("refused") if isinstance(raw, dict) and raw.get("refused") in WORKER_REFUSALS else None  # closed list; anything else is dropped
            turn = raw.get("turn") if isinstance(raw, dict) and type(raw.get("turn")) is int and 0 <= raw["turn"] < 100_000 else None
        except Exception as e:  # broad on purpose: whatever the body did, the lock below still happens
            log.warning("call %s: guard flag body unreadable: %s", call_id, type(e).__name__)
            kind, rules, refused, turn = "other", [], None, None
        def verdict(v: str, trace_id: str | None) -> None:  # the guard's decision as a span and a Langfuse score: the first rule that tripped, or the flag's class
            emit_span("guard.verdict", {"synapse.guard.verdict": v, "synapse.guard.check": rules[0] if rules else kind}, call_id)
            scores.put(Score(call_id, turn or 0, "guard_verdict", v, trace_id, key=v,
                             metadata={"revision": 1, "supersedes": None, "source": "call-state guard_flag"}))

        def work():
            eng, agent = getattr(app.state, "escalation", None), None
            with mutate(call_id) as call:
                trace_id = call.get("trace_id")
                # no check_caller: the flag carries no caller text, and a stale sid must never leave a flag unlocked
                if call["state"] == "ended":
                    raise HTTPException(409, "call ended")
                if refused:  # a refusal the worker made on its own (no call-state action ran): one row, the lock is untouched
                    action, outcome, reason = WORKER_REFUSALS[refused]
                    key = "reply_guard_rows" if action == "reply_guard" else "worker_refusals"  # own budget: a chatty reply check never hides a real refusal
                    call[key] = call.get(key, 0) + 1
                    if call[key] <= WORKER_REFUSAL_ROWS:
                        audit(call, action, outcome, reason, **{} if turn is None else {"turn": turn})
                    return
                if not call.get("guard_locked"):
                    call["guard_locked"] = True
                    audit(call, "guard_flag", "allowed", "guard lock engaged", rules=rules, policy=policy_sha256())
                    verdict("lock", trace_id)
                profile = guard_of(call)
                if (kind == "injection" and "prompt_injection" in profile.escalate_on or profile.verdict_gate == "every_turn") and eng is not None \
                        and not call.get("guard_escalated") and call_id not in escalating:
                    agent = call["record"].active
                    escalating.add(call_id)  # claimed under the lock: a racing flag leaves the escalation to this one
            if agent is not None:  # after the lock is committed: an engine failure never undoes it
                if not guard_escalate(call_id, agent, kind):  # it releases the claim either way
                    return True
                verdict("escalate", trace_id)

        retry = await run_in_threadpool(work)  # the store and the engine block: not on the event loop
        if retry:  # the lock holds but the escalation did not queue: 202 tells the worker not to treat this kind as done
            return Response(status_code=202)

    def expire_handoff(call):
        """A requested handoff that was never joined lapses after HANDOFF_TIMEOUT. Its hop stays counted. Caller holds the lock."""
        if call["pending_handoff"] and clock() - call["pending_at"] > handoff_timeout:
            audit(call, "handoff", "expired", call["pending_handoff"])
            system(call, "call.handoff", "expired")
            call["pending_handoff"] = None

    def record_writes(call, sid):
        """A record read has something to write, so it runs as a change (mutate): a refusal to audit, a flow position the clock
        or an escalation moves, a review to settle, a commit whose reply was lost, a row version the cache does not hold, or
        audit rows an earlier drain left in the outbox.
        Every test is a read; a store fault says True, and the change path answers 503 as it does for any other."""
        cid, part, eng = call["id"], call.get("flow"), getattr(app.state, "escalation", None)
        if cid in suspect or (call.get("channel") != "chat" and (not sid or sid != call.get("caller_sid"))):  # check_caller refuses
            return True
        if part is not None and (escalated_back(call) or flowstate.due_event(part, clock()) is not None
                                 or eng is not None and ("held_since" in part or eng.mode(cid) != "active")):
            return True  # flow_expire would move or re-arm the position
        try:  # settle_reviews changes nothing while the call has no open review, unused approval, correction or take-over
            return (store.ver_of(cid) != vers[cid] or hitl.open_for(bank, cid) is not None or bool(hitl.unused_for(bank, cid))
                    or hitl.open_fix(bank, cid) is not None or hitl.open_for(bank, cid, "takeover") is not None
                    or bool(store.outbox_rows()))
        except DB_ERRORS:
            return True

    def record_view(call_id, call):
        extra = ({"voice_enrolled": voiceprints.has(call["customer_id"]),
                  "voice_optin": voiceprints.has(call["customer_id"]) and has_consent(call["customer_id"]),
                  "voice_status": voice_status(call["customer_id"])}  # status only, never a template
                 if voice_enrol and call["customer_id"] else {})  # only with the flag: the shape is unchanged without it
        # a fresh coach code, only while no review holds the call: the worker adds its fixed note once (the key is absent otherwise)
        if not hitl.open_for(bank, call_id) and (coach := hitl.latest_coach(bank, call_id, time.time())):
            extra["coach"] = coach
        if (hb := hitl.latest_hand_back(bank, call_id)) is not None:  # the newest hand-back: the worker adds its fixed note once
            extra["handback"] = {"id": hb["id"], **{k: hb["args"][k] for k in ("done", "todo", "mood", "identity_checked")}}
        if (fix := hitl.open_fix(bank, call_id)) is not None:  # a person corrected the pending card: the worker reads it back
            extra["correction"] = {"id": fix["id"]}
        if studio is not None and any((a.get("sensitivity") or {}).get("policy") for a in pinned_agents(call).values()):
            studio.check_reload()  # a disable or tightening of the caller-data policy reaches this call at its next turn
            extra["sensitivity_live"] = studio.sensitivity_live()
        return {**call["record"].model_dump(), **extra, "dob_locked": bool(call["customer_id"] and dob_locked(call["customer_id"])),
                "chat_consumed": call.get("chat_consumed", 0),
                "directive_after": eng.directive_cursor(call_id) if (eng := getattr(app.state, "escalation", None)) is not None else 0,
                "transcript_next_seq": (call["transcript"][-1]["seq"] + 1) if call.get("transcript") else 0}

    @app.get("/calls/{call_id}/record")
    def record(call_id: str, response: Response, x_caller_sid: str = Header(""), _gate=worker_gate("call.read_record")):
        """Read-only under the app lock while nothing is due (no transaction, no copy of the call); a change otherwise. The
        verified identity rides a header for the worker's trace export only (tracing.IDENTITY_HEADER), never the body it reads."""
        if (h := identity_header(call_id)) is not None:
            response.headers[IDENTITY_HEADER] = h
        with bounded():
            call = get_call(call_id)
            if not record_writes(call, x_caller_sid):
                if (auth := (WORKER_AUTH.get() or {}).get(call_id)) is not None:
                    still_worker(call, auth)  # as mutate does: a fenced worker reads nothing
                try:
                    return record_view(call_id, call)
                except DB_ERRORS:
                    set_outcome("refused", "state unavailable")
                    raise HTTPException(503, "state unavailable") from None
            with mutate(call_id) as call:
                if call.get("channel") != "chat":  # a chat call has no participant sid; voice and chat+voice keep the check
                    check_caller(call, x_caller_sid, read=True)
                flow_expire(call)  # a read that may write a system flow row: lazy expiry
                return record_view(call_id, call)

    @app.post("/calls/{call_id}/handoff")
    def handoff(call_id: str, body: HandoffBody, request: Request, authorization: str = Header(""), x_caller_sid: str = Header("")):
        subject = worker_subject(request, call_id, authorization, "call.handoff")
        customer = get_call(call_id)["customer_id"]
        # the slug of a known agent only: the body is model input and never goes into a row
        ref = agent_ref(get_call(call_id), body.to)
        with recorded(request, subject, "call.handoff", call_id, customer, ref) as armed, escalate_after(call_id) as fire, \
                mutate(call_id) as call:  # the check and the change are one step, so a refusal changes nothing and the hop count cannot race
            check_caller(call, x_caller_sid, chat_ok=True)
            flow_expire(call)
            expire_handoff(call)
            identity_gate(request, subject, "call.handoff", call_id, call)
            d = decider.decide(request, subject, "call.handoff", Resource("call", call_id, attrs={"to": body.to}),
                               decider.ctx(call_facts(call, studio), hop_limit=hop_limit), call_id=call_id, customer=customer, resource_ref=ref)
            if not d.allow:
                audit(call, "handoff", "refused", d.reason, route_reason=body.reason)  # the target is model input: never in the row
                log.warning("handoff refused: %s (call %s)", d.reason, call_id[:8])  # the reason is a closed set; never the body
                if d.reason == "hop limit reached":
                    fire.append((call["record"].active, "hop_limit", "hop_limit"))
                raise HTTPException(409 if d.reason == "handoff pending" else 403, d.reason)
            armed.on = True
            refuse_while_held(call, "handoff")
            if call["pending_handoff"] == body.to:  # a repeat is the same request: no extra hop
                set_outcome("allowed")
                return {"allowed": True, "record": call["record"].model_dump()}
            undo = abandon_undoably(call, "failed")  # a handoff ends a confirmation that is still waiting
            if reason := flow_handoff_refusal(flowstate.step_info(call.get("flow")), body.to):
                undo()  # a refused handoff leaves the position where it was
                audit(call, "handoff", "refused", reason, route_reason=body.reason)  # the target is model input: never in the row
                log.warning("handoff refused: %s (call %s)", reason, call_id[:8])
                raise HTTPException(403, reason)
            call["record"].hops += 1  # counted at the request, so repeated interrupted attempts reach the limit
            call["pending_handoff"], call["pending_at"] = body.to, clock()
            audit(call, "handoff", "allowed", body.to, route_reason=body.reason,
                  admitted_by="voice_only" if admitted_by_flag(call["record"].tier, "handoff", (agent_view(call, None) or NO_AGENTS).entry_tier(body.to)) else None)
            # the record at the allow, so the worker builds the hand-off without a second read. call.handoff (P5) is narrower
            # than call.read_record (P4): it shows the worker nothing it could not read
            record = call["record"].model_dump()
        return {"allowed": True, "record": record}

    @app.post("/calls/{call_id}/joined")
    def joined(call_id: str, body: JoinedBody, request: Request, authorization: str = Header(""), x_caller_sid: str = Header(""),
               flow: bool = False):
        subject = worker_subject(request, call_id, authorization, "call.joined")
        customer = get_call(call_id)["customer_id"]
        # an unknown name is never echoed into the row or the answer; none can be pending, so it is always refused
        ref = agent_ref(get_call(call_id), body.agent)
        with recorded(request, subject, "call.joined", call_id, customer, ref) as armed, mutate(call_id) as call:
            check_caller(call, x_caller_sid, chat_ok=True)
            flow_expire(call)
            expire_handoff(call)
            identity_gate(request, subject, "call.joined", call_id, call, incoming=body.agent)
            d = decider.decide(request, subject, "call.joined", Resource("call", call_id, attrs={"agent": body.agent}),
                               decider.ctx(call_facts(call, studio)), call_id=call_id, customer=customer,
                               resource_ref=ref)
            if not d.allow:
                audit(call, "joined", "refused", d.reason)
                raise HTTPException(409, d.reason)
            armed.on = True

            def refuse_join(why):
                audit(call, "joined", "refused", why)
                raise HTTPException(409, why)

            flow_move(call, f"handoff_{body.agent}", refuse_join)  # the position moves with the active agent
            rec = call["record"]
            rec.active, call["pending_handoff"] = body.agent, None
            rec.intent = intent_of(call, body.agent)
            call["pending"], rec.pending = None, []  # a freeze the previous agent asked for does not follow the call
            audit(call, "joined", "allowed", body.agent)
            return {**rec.model_dump(), "flow": flow_view(call)} if flow else rec.model_dump()

    def run_action(call_id, name, body, authorization, request, caller_sid, flow=False):
        capped = []  # set when this request met its tool's per-call cap: the call then goes to a person
        try:
            return run_counted(call_id, name, body, authorization, request, caller_sid, flow, capped)
        except HTTPException as e:
            if capped:
                to_person(get_call(call_id), "call cap reached")
            tool_refused(call_id, authorization, e)
            raise

    def run_counted(call_id, name, body, authorization, request, caller_sid, flow, capped):
        if read_delay and name in READS:
            time.sleep(read_delay)  # a sync route on a worker thread: the delay holds no lock
        action = "bank." + name
        subject = worker_subject(request, call_id, authorization, action)
        customer = get_call(call_id)["customer_id"]
        # the call's own handle names the card in a row; a made-up one or another call's is "unknown card", never the typed text
        ref = None if name in CARDLESS else (body.card if body.card in get_call(call_id)["handles"] else "unknown card")
        with recorded(request, subject, action, call_id, customer, ref) as armed, mutate(call_id) as call:
            check_caller(call, caller_sid, chat_ok=True)
            flow_expire(call)
            # the handle map is per call, so another call's handle, a made-up one and the bank's own id all miss
            real = call["handles"].get(body.card)
            card = None if name in CARDLESS else (real or "unknown")  # the audit names a known bank card id, never model input
            if name not in READS:
                refuse_while_held(call, name, card)  # a person holds the call: the assistant changes nothing, before any decision
            if name not in CARDLESS:
                corrected_refusal(call, name, body.card)

            undo = d = None

            def refuse(reason):
                if undo:
                    undo()  # a request refused after it ended a waiting confirmation leaves the position alone
                flow_settle(call, name, "refused")  # a refused run is the action step's `refused` edge
                audit(call, name, "refused", reason, card, rule=None if d is None or d.allow else d.rule_id)
                raise HTTPException(403, reason)

            cust = call["customer_id"]
            owner = bank.execute("SELECT customer_id FROM cards WHERE card_id=?", (real,)).fetchone() if real else None
            identity_gate(request, subject, action, call_id, call)
            txn_real = (call.get("txns") or {}).get(body.txn) if name in DISPUTE else None  # this call's handle, never model text
            res = Resource("call", call_id, attrs={"name": name, "card_real": real, "card_owner": owner[0] if owner else None,
                                                   "txn_real": txn_real})
            # one decision, checked under the lock so an end cannot land after it; its attempt row precedes any bank write
            d = decider.decide(request, subject, action, res, decider.ctx(call_facts(call, studio), confirm_ttl=CONFIRM_TTL),
                               call_id=call_id, customer=customer, resource_ref=ref)
            if not d.allow:
                # the decision and its row stand. The flow's refusal comes after the shared conditions (state, agent, tier, card)
                # and before the confirmation conditions (P7/P7a), as it did before the policy library: a step that does
                # not grant the action is "not in this step", not "no pending freeze" or "not confirmed"
                if d.reason in ("no pending freeze for this card", "no pending order for this card", "no pending dispute for this transaction", "not confirmed") and call.get("flow") is not None \
                        and (why := flow_refusal(flowstate.step_info(call["flow"]), name, FLOW_CATALOGUE)):
                    refuse(why)
                refuse(d.reason)
            armed.on = True
            rec = call["record"]
            info = flowstate.step_info(call.get("flow"))
            if info and info["type"] in ("confirm", "action") and name not in flowstate.continuing(info, FLOW_CATALOGUE):
                undo = abandon_undoably(call, "unclear")  # a new request while a confirmation waits: that one is over
                info = flowstate.step_info(call.get("flow"))
            if reason := flow_refusal(info, name, FLOW_CATALOGUE):  # extra, never instead of the library's decision
                refuse(reason)
            if (counted := TOOL_OF_REQUEST.get(name)) is not None:  # the built-in tool's own per-call cap (ToolSpec.max_calls)
                used = call.setdefault("tool_calls", {})
                if used.get(counted, 0) >= BUILTIN_SPECS[counted].max_calls:
                    capped.append(counted)
                    refuse("call cap reached")
            tool, rid = REVIEW_TOOL.get(name), (call.get("pending") or {}).get("review")
            if tool and name != REVIEWABLE[tool][0] and (rid or review_need(call, tool)) \
                    and not hitl.usable(hitl.get(bank, rid) if rid else None, txn_real if name in DISPUTE else real):
                refuse("review pending")  # the yes and the run wait for a person's approval of this very card; never a default
            def shown(last4):  # a keypad factor: below strong_verified (a voice match) the caller sees it masked
                return last4 if tier_ok(rec.tier, "card.last4") else "****"
            if name == "get_balance":
                (cents,) = bank.execute("SELECT CAST(COALESCE(SUM(balance_cents),0) AS BIGINT) FROM accounts WHERE customer_id=?", (cust,)).fetchone()
                result = {"balance": f"{cents / 100:,.2f}"}
            elif name == "list_transactions":
                rows = bank.execute("SELECT txn_id,posted,amount_cents,description FROM transactions WHERE customer_id=? "
                                    "ORDER BY posted DESC, txn_id DESC LIMIT 10", (cust,)).fetchall()
                call["txns"] = {f"txn-{i}": r[0] for i, r in enumerate(rows, 1)}  # this call's handles; the bank's id stays here
                result = {"transactions": [{"txn": f"txn-{i}", "posted": r[1], "amount": f"{r[2] / 100:,.2f}", "description": r[3]}
                                           for i, r in enumerate(rows, 1)]}
            elif name == "list_cards":
                rows = bank.execute("SELECT card_id,kind,last4,status FROM cards WHERE customer_id=? ORDER BY card_id", (cust,)).fetchall()
                ordered = {r[0] for r in bank.execute("SELECT card_id FROM card_orders WHERE customer_id=?", (cust,))}
                handle_of = {v: k for k, v in call["handles"].items()}
                # the last 4 is a keypad factor: it is given only here, after verification, and never stored (rec holds kind and status)
                result = {"cards": [{"card": handle_of[r[0]], "kind": r[1], "last4": shown(r[2]), "status": r[3], "ordered": r[0] in ordered}
                                    for r in rows if r[0] in handle_of]}
            elif name in DISPUTE:  # as an order: one pending record, the yes recorded by worker code, then open_dispute runs once
                if name != "confirm_dispute" and bank.execute("SELECT 1 FROM disputes WHERE txn_id=?", (txn_real,)).fetchone():
                    refuse("already disputed")  # one dispute per transaction: a replay or a double submit writes nothing
                if name == "request_dispute":
                    flow_move(call, "confirm_open_dispute", refuse)
                    cents, description, posted = bank.execute("SELECT amount_cents, description, posted FROM transactions WHERE txn_id=?",
                                                              (txn_real,)).fetchone()
                    call["pending"] = {"card_id": None, "txn_id": txn_real, "confirmed_at": None, "action": "open_dispute",
                                       "reason": " ".join(mask_display(body.reason).split())[:200]}  # the caller's words, stored as data
                    rec.set_pending("dispute a payment")
                    result = {"txn": body.txn, "amount": f"{cents / 100:,.2f}", "description": description, "posted": posted}
                    hold_for_review(call, tool, txn_real, result)
                elif name == "confirm_dispute":
                    flow_move(call, "yes", refuse)
                    call["pending"]["confirmed_at"] = time.monotonic()
                    result = {"confirmed": True}
                else:  # on a confirmation worker code recorded for this transaction, once (P7a checked it)
                    p, call["pending"] = call["pending"], None
                    if rid:
                        hitl.consume(bank, rid, time.time())
                    bank.execute("INSERT INTO disputes(txn_id, customer_id, reason) VALUES(?,?,?)", (txn_real, cust, p["reason"]))
                    rec.finish_pending("dispute a payment", "opened a dispute")
                    result = {"txn": body.txn, "opened": True}
                    flow_settle(call, name, "ok")
            else:
                kind, last4, status = bank.execute("SELECT kind,last4,status FROM cards WHERE card_id=?", (real,)).fetchone()
                if name == "request_freeze" and status == "frozen":
                    refuse("already frozen")  # no read-back, no second allowed freeze in the audit
                if name in ("request_order_card", "order_card"):
                    if status not in ("active", "frozen"):
                        refuse("card not eligible")
                    if bank.execute("SELECT 1 FROM card_orders WHERE card_id=?", (real,)).fetchone():
                        refuse("already ordered")  # one open order per card: a replay or a double submit writes nothing
                if name == "request_order_card":  # the freeze's own record, naming the order: one pending action per call
                    flow_move(call, "confirm_order_replacement_card", refuse)
                    call["pending"] = {"card_id": real, "confirmed_at": None, "action": "order_card"}
                    rec.set_pending(f"replace {kind} card")
                    result = {"card": body.card, "kind": kind, "last4": shown(last4)}
                    hold_for_review(call, tool, real, result)
                elif name == "confirm_order_card":
                    flow_move(call, "yes", refuse)
                    call["pending"]["confirmed_at"] = time.monotonic()
                    consume_fix(call)
                    result = {"confirmed": True}
                elif name == "order_card":  # on a confirmation worker code recorded for this card, once (P7a checked it)
                    call["pending"] = None
                    if rid:
                        hitl.consume(bank, rid, time.time())  # single use, in the same transaction as the order
                    bank.execute("INSERT INTO card_orders(card_id, customer_id) VALUES(?,?)", (real, cust))
                    rec.finish_pending(f"replace {kind} card", f"ordered a replacement {kind} card")
                    result = {"card": body.card, "ordered": True}
                    flow_settle(call, name, "ok")
                elif name == "request_freeze":
                    flow_move(call, "confirm_request_freeze", refuse)  # before anything changes
                    call["pending"] = {"card_id": real, "confirmed_at": None, "action": "freeze_card"}
                    rec.set_fact("card", f"{kind} card")
                    rec.set_pending(f"freeze {kind} card")
                    result = {"card": body.card, "kind": kind, "last4": shown(last4)}
                    hold_for_review(call, tool, real, result)
                elif name == "confirm_freeze":
                    flow_move(call, "yes", refuse)  # before the yes is recorded
                    call["pending"]["confirmed_at"] = time.monotonic()
                    consume_fix(call)
                    result = {"confirmed": True}
                elif name == "freeze_card":  # runs only on a confirmation that worker code recorded, once (P7a checked it)
                    call["pending"] = None
                    if rid:
                        hitl.consume(bank, rid, time.time())
                    bank.execute("UPDATE cards SET status='frozen' WHERE card_id=?", (real,))
                    rec.finish_pending(f"freeze {kind} card", f"froze {kind} card")
                    result = {"card": body.card, "status": "frozen"}
                    flow_settle(call, name, "ok")
                else:  # an action with no branch of its own (open_dispute): never a catch-all write
                    refuse("not available")
            if (counted := TOOL_OF_REQUEST.get(name)) is not None:  # a run that went through counts; a refusal does not
                call.setdefault("tool_calls", {})[counted] = call["tool_calls"].get(counted, 0) + 1
            # per action too ("bank.<name>", never a tool name), persisted with tool_calls: a policy block's max_calls
            call.setdefault("tool_calls", {})[action] = call["tool_calls"].get(action, 0) + 1
            audit(call, name, "allowed", card_id=card, rule=d.rule_id,
                  admitted_by="voice_only" if admitted_by_flag(rec.tier, name, (agent_view(call, None) or NO_AGENTS).action_tier(rec.active, name)) else None)
            if flow and name not in READS:
                result = {**result, "flow": flow_view(call)}
        return result

    @app.post("/calls/{call_id}/action/connector_call")
    def connector_call(call_id: str, body: ConnectorBody, request: Request, authorization: str = Header(""), x_caller_sid: str = Header("")):
        """The gate for a registered connector tool, before the worker fetches: the tier policy, then the per-call cap."""
        action = "tool.connector_call"
        subject = worker_subject(request, call_id, authorization, action)
        customer = get_call(call_id)["customer_id"]
        view = export_view()  # once per request: the ref, the tier, the breaker key and the class all read the same export
        ref = tool_ref(body.tool, view)
        taken = []  # the breaker key whose grant (or probe slot) this gate took: freed when the change does not commit
        try:
            return connector_gate(call_id, body, request, subject, action, customer, ref, x_caller_sid, taken, view)
        except HTTPException as e:
            if taken and e.status_code >= 500:  # the worker gets no grant and never reports: release the slot now
                breaker.record(taken[0], call_id, False, cancelled=True, req=body.req)
            tool_refused(call_id, authorization, e)
            raise

    def connector_gate(call_id, body, request, subject, action, customer, ref, x_caller_sid, taken, view):
        with recorded(request, subject, action, call_id, customer, ref) as armed, mutate(call_id) as call:
            check_caller(call, x_caller_sid, chat_ok=True)
            identity_gate(request, subject, action, call_id, call)
            d = decider.decide(request, subject, action, Resource("call", call_id, attrs={"need": owner_need(body.tool, view)}),
                               decider.ctx(call_facts(call, studio)), call_id=call_id, customer=customer, resource_ref=ref)
            if not d.allow:
                audit(call, action, "refused", d.reason, rule=d.rule_id)
                raise ConnectorRefused(d.reason, "tool_tier") if d.reason.startswith("tier too low") else HTTPException(403, d.reason)
            armed.on = True
            refuse_while_held(call, action)
            if ref == "tool:*":  # unregistered: refused without the name
                audit(call, action, "refused", "unknown tool")
                raise HTTPException(403, "unknown tool")
            if call.get("flow") is None:  # no flow position, so no step lists the tool
                audit(call, action, "refused", "no flow")
                raise ConnectorRefused("no flow", "tool_no_flow")
            try:
                flow_expire(call)  # an overdue step moves on first, as on the other routes
                info = flowstate.step_info(call.get("flow"))
            except Exception as e:  # a damaged position: no step can be shown to list the tool
                log.warning("call %s: flow position unreadable: %s", call["id"], type(e).__name__)
                info = None
            if body.tool not in (info or {}).get("tools", ()):
                audit(call, action, "refused", "not in step")
                raise ConnectorRefused("not in step", "tool_not_in_step")
            if body.tool not in (agent_view(call, studio) or NO_AGENTS).connectors(call["record"].active):  # the step AND the definition
                audit(call, action, "refused", "not granted")
                raise HTTPException(403, "not granted")
            if call.get("connector_calls", 0) >= connector_cap:  # before the breaker: a capped call never takes the probe slot
                audit(call, action, "refused", "call cap reached")
                raise ConnectorRefused("call cap reached", "tool_cap")
            key = f"connector:{c}" if (c := tool_connector(body.tool, view)) else None
            slot = breaker.allow(key, call_id, body.req) if key else "closed"
            if slot is None:  # not counted: an open breaker's refusal is not a fetch outcome
                audit(call, action, "refused", "breaker open")
                raise ConnectorRefused("breaker open", "tool_breaker_open")
            if key:
                taken.append(key)
            if slot == "probe":
                audit(call, "tool.breaker", "changed", "breaker half open")
            call["connector_calls"] = call.get("connector_calls", 0) + 1
            audit(call, action, "allowed", body.tool, rule=d.rule_id)
            # a personal connector reads the verified caller's own record: call-state names whose, never the model
            return {"ok": True, **({"customer": call["customer_id"]} if owner_class(body.tool, view) == "personal" else {})}

    def http_tool(call, tool, version, refuse) -> tuple[dict, bool]:
        """The pinned body of an http tool this call may run now, and whether it reads the caller's own record: the same checks
        when a write is asked for and when the MCP server asks before running any tool."""
        flow_expire(call)
        rec, view = call["record"], agent_view(call, studio)
        pin = pinned_agents(call).get(rec.active) or {}
        body = (pin.get("tools") or {}).get(tool) or {}
        if body.get("backend") not in KINDS or rec.active in view.disabled:
            refuse("not granted")
        if (pin.get("tool_versions") or {}).get(tool) != version:
            refuse("wrong version")
        if tool not in (flowstate.step_info(call.get("flow")) or {}).get("tools", ()):
            refuse("not in step")
        config, spec = body["config"], spec_of(ToolDef.model_validate(body))
        if not meets_tier(rec.tier, config["min_tier"]):  # the owner's tier for this tool, never lowered by the voice demo switch
            refuse("tier too low")
        own = spec.own
        if own and not (call["state"] == "verified" and call["customer_id"]):
            refuse("caller not verified")
        if call.get("tool_calls", {}).get(tool, 0) >= config["max_calls"]:
            refuse("call cap reached")
        return body, own

    def refuser(call, action):
        def refuse(reason):
            audit(call, action, "refused", reason)
            raise HTTPException(403, reason)
        return refuse

    @app.get("/calls/{call_id}/tool-check")
    def tool_check(call_id: str, request: Request, tool: str = Query(max_length=64), version: str = Query(max_length=16),
                   pending: str = Query("", max_length=32)):
        """The MCP server's question before it runs an http tool, once per tool call (a read's retry does not ask again).
        Everything is judged on what call-state holds; the customer id is the verified caller's, never an argument. A write
        runs only the arguments the caller confirmed, and only once."""
        action = "tool.check"
        customer = get_call(call_id)["customer_id"]
        subject = subject_of(request, None, call_id)
        with recorded(request, subject, action, call_id, customer) as armed, mutate(call_id) as call:
            d = decider.decide(request, subject, action, Resource("call", call_id), decider.ctx(call_facts(call, studio)),
                               call_id=call_id, customer=customer)
            if not d.allow:
                audit(call, action, "refused", d.reason, rule=d.rule_id)
                raise HTTPException(403, d.reason)
            armed.on = True
            refuse_while_held(call, action)
            refuse = refuser(call, action)
            body, own = http_tool(call, tool, version, refuse)
            spec, args = body[body["backend"]], None
            if spec_of(ToolDef.model_validate(body)).writes:
                w = call.get("tool_write") or {}
                if not (pending and w.get("id") == pending and (w.get("tool"), w.get("version")) == (tool, version)
                        and w.get("confirmed_at") is not None and time.monotonic() - w["confirmed_at"] <= CONFIRM_TTL):
                    refuse("not confirmed")
                call["tool_write"], args = None, w["args"]  # single use: a replay finds nothing
            used = call.setdefault("tool_calls", {})
            used[tool] = used.get(tool, 0) + 1
            audit(call, action, "allowed", tool, rule=d.rule_id)
            grant = {"ok": True, "customer": call["customer_id"] if own else None, "pending": args, "spec": spec, "backend": body["backend"]}
        if (t := stored_trace(call_id)) and all(t):  # the MCP server's span for this hop hangs on the call's root (tracing.join_call); read outside the call lock: an old row falls back to the store
            grant["traceparent"] = f"00-{t[0]}-{t[1]}-01"
        return grant

    @app.post("/calls/{call_id}/action/tool_write")
    def tool_write(call_id: str, body: ToolWriteBody, request: Request, authorization: str = Header(""), x_caller_sid: str = Header("")):
        """The worker asks for an http write the model called: the tool's checks run now, so the caller is never read back a
        write that will be refused, and the checked arguments are kept as the call's one pending write. Nothing changes yet."""
        return tool_write_step(call_id, "tool.write", body, request, authorization, x_caller_sid)

    @app.post("/calls/{call_id}/action/tool_confirm")
    def tool_confirm(call_id: str, body: ToolConfirmBody, request: Request, authorization: str = Header(""), x_caller_sid: str = Header("")):
        """Worker code heard the caller's yes to the read-back: the pending write may run, once, within the confirm window."""
        return tool_write_step(call_id, "tool.confirm", body, request, authorization, x_caller_sid)

    def tool_write_step(call_id, action, body, request, authorization, x_caller_sid):
        subject = worker_subject(request, call_id, authorization, action)
        customer = get_call(call_id)["customer_id"]
        with recorded(request, subject, action, call_id, customer) as armed, mutate(call_id) as call:
            check_caller(call, x_caller_sid, chat_ok=True)
            identity_gate(request, subject, action, call_id, call)
            d = decider.decide(request, subject, action, Resource("call", call_id), decider.ctx(call_facts(call, studio)),
                               call_id=call_id, customer=customer)
            if not d.allow:
                audit(call, action, "refused", d.reason, rule=d.rule_id)
                raise HTTPException(403, d.reason)
            armed.on = True
            refuse_while_held(call, action)
            refuse = refuser(call, action)
            if action == "tool.confirm":
                w = call.get("tool_write")
                if not w or w["id"] != body.pending or w["confirmed_at"] is not None:
                    refuse("no pending write")
                w["confirmed_at"] = time.monotonic()
                audit(call, action, "allowed", w["tool"], rule=d.rule_id)
                return {"confirmed": True}
            tool, _ = http_tool(call, body.tool, body.version, refuse)
            spec = spec_of(ToolDef.model_validate(tool))
            if not spec.writes:
                refuse("not available")
            if (args := check_args(spec, body.args)) is None:
                refuse("bad arguments")
            call["tool_write"] = {"id": secrets.token_hex(8), "tool": body.tool, "version": body.version, "args": args,
                                  "confirmed_at": None}  # replaces any earlier one: a new ask drops an unconfirmed write
            audit(call, action, "allowed", body.tool, rule=d.rule_id)
            return {"pending": call["tool_write"]["id"]}

    @app.post("/calls/{call_id}/tool-event")
    def tool_event(call_id: str, body: ToolEventBody, request: Request):
        """The MCP server's record of one tool call for the call story: tool, version, outcome and latency, never a value."""
        action = "tool.event"
        customer = get_call(call_id)["customer_id"]
        subject = subject_of(request, None, call_id)
        with mutate(call_id) as call:
            d = decider.decide(request, subject, action, Resource("call", call_id), decider.ctx(call_facts(call, studio)),
                               call_id=call_id, customer=customer)
            if not d.allow:
                audit(call, action, "refused", d.reason, rule=d.rule_id)
                raise HTTPException(403, d.reason)
            audit(call, action, "allowed", body.tool, rule=d.rule_id,
                  fields={"tool_version": body.version, "tool_outcome": body.outcome, "latency_ms": body.latency_ms})
            if body.outcome == "over_limit":  # memory only, as the staff monitor reads it: the alert is for a live call
                call["over_limit"], call["over_limit_at"] = call.get("over_limit", 0) + 1, time.time()
            if body.outcome == "over_limit" and (part := call.get("flow")) is not None and "over_limit" in flowstate.step_of(part).on:
                if flowstate.offers_person(part):  # the caller is offered a person: the edge is taken on their yes (escalate)
                    flowstate.offer_person(part)
                    return Response(status_code=204)
                try:  # an edge to no person (another agent's step) is taken now; no edge, nothing moves
                    flowstate.enter(part, "over_limit", clock(), time.time(), flow_audit(call, quiet=True))
                except Refused:
                    pass  # audited by enter; the position stays
        return Response(status_code=204)

    @app.post("/calls/{call_id}/action/connector_result")
    def connector_result(call_id: str, body: ResultBody, request: Request, authorization: str = Header("")):
        """The worker's report of one allowed connector call's fetch, for the breaker. No caller-sid or lock check: a report
        changes no call state, and a lost report would hold a probe slot. One report per allowed gate (Breaker grants). A
        cancel with no grant releases nothing and is answered as done, unaudited: the worker sends one whenever a gate's answer
        was lost, and most of those gates never reached call-state."""
        action = "tool.connector_result"
        subject = worker_subject(request, call_id, authorization, action)
        with lock:  # the identity check reads the active agent under the call's lock, as on the other routes
            call = get_call(call_id)
            identity_gate(request, subject, action, call_id, call)
        view = export_view()
        d = decider.decide(request, subject, action, Resource("call", call_id), decider.ctx(call_facts(call, studio)),
                           call_id=call_id, customer=call["customer_id"], resource_ref=tool_ref(body.tool, view))
        if not d.allow:
            raise HTTPException(403, d.reason)
        c = tool_connector(body.tool, view)
        with lock:  # audit() reads the lock-guarded deferred and moved batches: record and audit inside one hold
            cancelled = body.outcome == "cancelled"
            accepted, change = breaker.record(f"connector:{c}", call_id, body.outcome == "ok", cancelled, body.req) if c else (False, None)
            if not accepted and cancelled:
                return {"ok": True}
            if not accepted:
                audit(call, action, "refused", "not found")
                raise HTTPException(403, "not found")
            if change == "opened":  # each reason a literal, so the registry scan sees what is written
                audit(call, "tool.breaker", "changed", "breaker opened")
            elif change == "closed":
                audit(call, "tool.breaker", "changed", "breaker closed")
        return {"ok": True}

    # confirm_freeze: worker code calls it after matching the caller's spoken yes; the model has no tool for it
    for _name in ("list_cards", "request_freeze", "confirm_freeze", "freeze_card", "get_balance", "list_transactions", "request_dispute", "confirm_dispute", "open_dispute", "request_order_card", "confirm_order_card", "order_card"):
        def _route(call_id: str, body: ActionBody, request: Request, authorization: str = Header(""), x_caller_sid: str = Header(""),
                   flow: bool = False, _name=_name):
            return run_action(call_id, _name, body, authorization, request, x_caller_sid, flow)
        app.post(f"/calls/{{call_id}}/action/{_name}", name=_name)(_route)

    def flow_read(call_id, authorization, sid, read):
        """The call as the flow routes read it: the participant check (as /record and /handoff do), expired first, then no
        call left behind that cannot be read. A read (`read`) is refused on another sid; a report binds the new participant."""
        worker_call(call_id, authorization)
        with mutate(call_id) as c:
            check_caller(c, sid, read=read, chat_ok=True)
        call = get_call(call_id)
        flush_loads()
        if call.get("flow") is not None and (flowstate.due_event(call["flow"], clock()) or escalated_back(call) or call["flow"].get("held_since")):
            with mutate(call_id) as c:
                flow_expire(c)
        call = get_call(call_id)
        if call.get("flow") is None:
            raise HTTPException(404, "no flow")
        return call

    @app.get("/calls/{call_id}/flow")
    def flow_position(call_id: str, authorization: str = Header(""), x_caller_sid: str = Header(""),
                      _gate=worker_gate("call.flow_read")):
        call = flow_read(call_id, authorization, x_caller_sid, True)
        with lock:
            return flow_view(calls[call["id"]])

    @app.get("/calls/{call_id}/flow/graph")
    def flow_graph(call_id: str, authorization: str = Header(""), x_caller_sid: str = Header(""),
                   _gate=worker_gate("call.flow_graph_read")):
        """For the console: where the call is, drawn on the pinned flow's graph."""
        call = flow_read(call_id, authorization, x_caller_sid, True)
        with lock:
            call = calls[call["id"]]
            return {"position": flow_view(call), "graph": graph_view(flowstate.doc_of(call["flow"]))}

    def flow_change(call_id, authorization, sid, change):
        """One locked, stored change of the position: expire, check the call is live, then `change(call)`."""
        flow_read(call_id, authorization, sid, False)
        with mutate(call_id) as call:
            flow_expire(call)
            if call["state"] == "ended":
                raise HTTPException(409, "call ended")
            change(call, call["flow"])
            return flow_view(call)

    @app.post("/calls/{call_id}/flow/event")
    def flow_event(call_id: str, body: FlowEventBody, authorization: str = Header(""), x_caller_sid: str = Header(""),
                   _gate=worker_gate("call.flow_event")):
        def change(call, part):
            # call-state settles an action step itself (flow_settle after the real run): the worker never reports its outcome
            action_outcome = isinstance(flowstate.step_of(part), ActionStep) and body.event in ("ok", "refused", "error")
            if action_outcome or not flowstate.worker_deliverable(body.event):  # handoff_*, confirm_* and yes are call-state's own
                audit(call, "flow", "refused", "not a worker event")
                raise HTTPException(403, "not a worker event")
            if part["last"] == {"from_step": body.from_step, "seq": body.seq, "event": body.event}:
                return  # a repeat of the move just made (or made by the clock): nothing changes
            pos = flowstate.position(part)
            if (body.from_step, body.seq) != (pos.step, pos.transitions):
                audit(call, "flow", "refused", "stale position")
                raise HTTPException(409, "stale position")
            if body.event == "timeout" and flowstate.offer_open(part):
                # no answer to the offer of a person: a fresh window and the offer once more, then the worker queues a person
                o = flowstate.offer(part)
                o["lapses"] += 1
                flowstate.rearm(part, clock())
                audit(call, "flow", "refused", "offer of a person unanswered")
                raise HTTPException(409, "offer_pending" if o["lapses"] == 1 else "offer_lapsed")
            if body.away:  # the step's timeout edge before its deadline, and only into an end step: it ends the call, nothing else
                step = flowstate.step_of(part)
                to = step.on.get("timeout") if body.event == "timeout" else None
                if to is None or flowstate.doc_of(part).steps[to].type != "end":
                    audit(call, "flow", "refused", "not_due")
                    raise HTTPException(409, "not_due")
                part["pos"]["deadline_at"] = min(part["pos"]["deadline_at"], clock())  # as release() does for a review timeout
            was_action = isinstance(flowstate.step_of(part), ActionStep)
            try:
                flowstate.enter(part, body.event, clock(), time.time(), flow_audit(call))
            except Refused as e:
                raise HTTPException(409, e.reason) from None
            if body.away:
                audit(call, "flow", "away", "caller away")
            spend_yes_if_left(call, was_action)  # leaving the action step without its run spends the yes
        return flow_change(call_id, authorization, x_caller_sid, change)

    @app.post("/calls/{call_id}/flow/hold", status_code=204)
    def flow_hold(call_id: str, body: FlowHoldBody, authorization: str = Header(""), x_caller_sid: str = Header(""),
                  _gate=worker_gate("call.flow_hold")):
        """The worker's engine put the call on hold. One audit row, nothing else changes. Call-state does not count
        holds or enforce hold_limit: the engine does, and only reports it here."""
        call = flow_read(call_id, authorization, x_caller_sid, False)
        with lock:
            if call["state"] == "ended":
                raise HTTPException(409, "call ended")
            now, key = clock(), (call_id, body.reason)
            while len(holds) >= max_clients and next(iter(holds.values()))[0] <= now - window:
                del holds[next(iter(holds))]  # the oldest expired entry goes first; shortcut: a table full of live windows shares one key per reason
            key = key if key in holds or len(holds) < max_clients else ("*", body.reason)
            entry = holds.get(key)
            if entry and now - entry[0] < window:  # same call, same reason, same window: counted, carried by the next row
                entry[1] += 1
                return
            holds.pop(key, None)
            holds[key] = [now, 0]
            audit(call, "flow", "hold", body.reason, suppressed=entry[1] if entry else 0)

    @app.post("/calls/{call_id}/flow/turn")
    def flow_turn(call_id: str, authorization: str = Header(""), x_caller_sid: str = Header(""),
                  _gate=worker_gate("call.flow_turn")):
        return flow_change(call_id, authorization, x_caller_sid,
                           lambda call, part: flowstate.turn(part, clock(), time.time(), flow_audit(call)))

    @app.post("/calls/{call_id}/flow/entered")
    def flow_entered(call_id: str, body: FlowEnteredBody, authorization: str = Header(""), x_caller_sid: str = Header(""),
                     _gate=worker_gate("call.flow_entered")):
        def change(call, part):
            if body.step != part["pos"]["step"]:
                raise HTTPException(409, "not the current step")
            (flowstate.started if body.started else flowstate.entered)(part)
        return flow_change(call_id, authorization, x_caller_sid, change)

    @app.post("/calls/{call_id}/flow/spoken")
    def flow_spoken(call_id: str, body: FlowSpokenBody, authorization: str = Header(""), x_caller_sid: str = Header(""),
                    _gate=worker_gate("call.flow_spoken")):
        def change(call, part):
            if not flowstate.spoken_step_ok(part, body.step):
                raise HTTPException(409, "not the current step")
            flowstate.spoken(part, body.step, body.interrupted, body.chars, time.time(), body.offered)
        return flow_change(call_id, authorization, x_caller_sid, change)

    def finish(call, action, reason, detail=""):  # detail: free text for the audit row (the watcher's why)
        if reason not in ENDED_REASONS:
            raise ValueError("ended reason must be one of " + ", ".join(sorted(ENDED_REASONS)))
        with mutate(call["id"]) as c:
            if c["state"] == "ended":  # one end per call: the first reason stands and a later end changes nothing
                return {"state": "ended"}
            c["state"], c["ended_reason"], c["ended_at"] = "ended", reason, time.time()
            forget_call_identity(call["id"])
            c["record"].summary, c["record"].recall = "", []  # nothing reads them after the end: the stored row never keeps them
            c.pop("chat_expect", None)
            with raw_lock:
                for k in [k for k in chat_raw if k[0] == call["id"]]:  # a secret never outlives its call
                    del chat_raw[k]
            kill_code(call["id"])  # nor does a code: the demo phone stops showing it
            c["pending_handoff"] = c["pending"] = None  # a join after the end is refused; a confirmation never outlives its call
            for r, n in (c.get("chat") or {}).pop("refused", {}).items():  # before the end's own row, which sets the span outcome
                if fold_left(n):
                    fold_chat(c, r, fold_left(n))
            if (over := c.get("worker_refusals", 0) - WORKER_REFUSAL_ROWS) > 0:  # the refusals past the cap: one row, the count
                audit(c, "tool_refused", "refused", "too many requests", suppressed=over)
            audit(c, action, "allowed", detail or reason)
            try:  # the chain's one row per end: who ended the call and why
                system(c, "call.end", reason)
            except ValueError as e:  # a row its own checks refuse (an id outside the bank's form) never keeps a call open
                log.error("call %s: end row refused: %s", call["id"], type(e).__name__)
        otel.count(__name__, "synapse.call.events", attrs={"synapse.call.event": "ended", "synapse.outcome": reason}, unit="{call}")
        otel.observe(__name__, "synapse.call.duration", c["ended_at"] - c["created_at"], {"synapse.outcome": reason}, unit="s",
                     context=stored_root(c["trace_id"], c["trace_span"]))  # the exemplar is the call's trace; after the commit: a rolled-back end counts when it is retried
        store.wake_inbound(call["id"])  # the worker's parked chat poll answers 409 now: its job ends with the call
        # every channel: a chat room has no end of its own, and a voice caller whose agent is gone hears silence
        # until they hang up. The delete ends the page's call (its one rejoin is refused, the call being ended). Off the
        # request (some callers hold the lock), never failing the end
        if later := getattr(dispatcher, "delete_room_later", None):  # on the dispatcher's loop: no thread per end
            later(call["room"], call["id"])
        elif delete := getattr(dispatcher, "delete_room", None):
            threading.Thread(target=_best_effort, args=(delete, call["room"], call["id"]), daemon=True).start()
        limiter.release(call["id"])  # not reached when the write failed, so the line stays with the call that still exists
        return {"state": "ended"}

    def escalation_kind(call_id) -> str:
        """"chat" for a pure chat call, else "voice" (chat+voice has a room once its voice leg is up), as the manual escalate route does."""
        return "chat" if calls.get(call_id, {}).get("channel") == "chat" else "voice"

    def capped_row(call_id):
        """The cap opened no row: the same legacy row a capped /escalate writes, with no customer and no row id."""
        write_rows([{"ts": datetime.now(timezone.utc).isoformat(timespec="seconds"), "call_id": call_id, "customer_id": None,
                     "action": "escalation.raise", "outcome": "ok", "reason": "escalation limit", "resource": None}])

    @contextmanager
    def escalate_after(call_id):
        """Yields a list of (agent, trigger, reason[, attachment]) to raise once the handler's change and audit row are done, refusal or not.
        An engine failure is logged by class and never changes the original answer."""
        fire: list[tuple] = []
        try:
            yield fire
        finally:
            if (eng := getattr(app.state, "escalation", None)) is not None:
                for agent, trig, why, *attach in fire:
                    try:
                        m = eng.trigger(call_id, agent, trig, why, kind=escalation_kind(call_id), **({"attachment": attach[0]} if attach else {}),
                                        admit=lambda: limiter.admit_escalation(call_id, clock()) is None)  # capped per peer like /escalate
                        if m.eid is None:
                            capped_row(call_id)
                    except Exception as e:
                        log.error("escalation trigger failed: %s", type(e).__name__)

    def call_ended(call_id):
        if (eng := getattr(app.state, "escalation", None)) is not None:  # only with ESCALATION_HUMANS=1
            try:  # the hang-up has already happened; an engine failure must not fail its answer
                eng.call_ended(call_id)
            except Exception as e:
                log.error("escalation call_ended failed: %s", type(e).__name__)

    @app.post("/calls/{call_id}/end")
    def end(call_id: str, request: Request, authorization: str = Header(""), x_keypad_token: str = Header("")):
        # worker token or the browser's keypad token (hang-up) may end a call
        call = get_call(call_id)
        audience = "caller" if token_ok(x_keypad_token, call["keypad_hash"]) else \
            "capability" if worker_token_ok(call, authorization) else None
        subject = subject_of(request, audience, call_id)
        if audience == "capability":
            with lock:
                identity_gate(request, subject, "call.end", call_id, call)
        d = decider.decide(request, subject, "call.end", Resource("call", call_id), decider.ctx(), call_id=call_id,
                           customer=call["customer_id"])
        if not d.allow:
            deny(d, authed=audience is not None)
        try:
            out = finish(call, "end", "hangup" if audience == "caller" else "closed")
        except Exception as e:
            decider.outcome(request, subject, "call.end", ok=False, reason=getattr(e, "detail", ""), call_id=call_id,
                            customer=call["customer_id"])
            raise
        call_ended(call_id)
        decider.outcome(request, subject, "call.end", ok=True, call_id=call_id, customer=call["customer_id"])
        return out

    # the caller page's routes: the call's keypad token (caller audience) decides, and each has its own per-call budget,
    # keyed by call id (never by peer, which behind the gateway is every customer) and apart from every staff route
    export_w, leg_w, feedback_w = Window(5, 60.0), Window(5, 60.0), Window(3, 60.0)

    def budget(w, call_id):
        if not w.admit(call_id, clock()):
            raise HTTPException(429, "too many requests", headers={"Retry-After": "60"})

    WHO = {"caller": "Caller", "agent": "Assistant", "person": "Person"}

    @app.get("/calls/{call_id}/transcript/export")
    def transcript_export(call_id: str, _gate=caller_gate("call.transcript_export")):
        """The caller's own transcript as a text attachment: final lines of both channels in order, masked again here."""
        budget(export_w, call_id)
        call = fresh(call_id)
        secret = (call.get("keypad_token", ""), call.get("worker_token", ""))
        text = "".join(f"{WHO[l['who']]}: {mask(l['text'], secret, keep=kept_numbers(l))}\n" for l in call.get("transcript") or [] if l.get("final", True))
        audit(call, "transcript_export", "allowed")
        return Response(text, media_type="text/plain; charset=utf-8")

    @app.get("/calls/{call_id}/caller/verification")
    def caller_verification(call_id: str, _gate=caller_gate("call.caller_verification")):
        """The caller's own coarse tier, the same word the chat stream's state frame carries. Nothing else about the call."""
        return {"verification": getattr(fresh(call_id).get("record"), "tier", "unverified")}

    @app.post("/calls/{call_id}/chat-leg")
    def chat_leg(call_id: str, _gate=caller_gate("call.chat_leg")):
        """A voice caller adds a chat leg to the same call: the channel becomes chat+voice. A chat call stays as it is."""
        budget(leg_w, call_id)
        call = get_call(call_id)
        if call["state"] == "ended":
            raise HTTPException(409, "call ended")
        if call.get("channel", "voice") == "voice":
            try:  # before any state changes: a failure leaves the call a voice call
                dispatcher.set_room_metadata(call["room"], json.dumps({"channel": "chat+voice"}))
            except Exception:
                raise HTTPException(502, "chat unavailable") from None
        with mutate(call_id) as c:
            if c["state"] == "ended":
                raise HTTPException(409, "call ended")
            if c["channel"] == "voice":
                c["channel"] = "chat+voice"
            audit(c, "chat_leg", "allowed")
            return {"channel": c["channel"]}

    @app.post("/calls/{call_id}/feedback")
    def feedback(call_id: str, body: FeedbackBody, _gate=caller_gate("call.feedback")):
        """One rating and a short comment after the call; the comment is masked before it is stored, and no row carries it."""
        budget(feedback_w, call_id)
        if call_id not in calls:  # an ended call that left memory (restart): the gate read it from the store, mutate cannot
            raise NotFound()
        with mutate(call_id) as call:
            if call["state"] != "ended":
                raise HTTPException(409, "call not ended")
            if call.get("feedback_done"):
                raise HTTPException(409, "already sent")
            call["feedback_done"] = True
            at = iso_z(time.time())
            store.add_events([{"call_id": call_id, "trace_id": call.get("trace_id"), "at": at, "kind": "call.feedback",
                               "data": {"rating": body.rating, "comment": mask_display(body.comment)}}])
            audit(call, "feedback", "allowed")
        return {"state": "thanks"}

    @app.post("/calls/{call_id}/voice-leg")
    def voice_leg(call_id: str, request: Request, x_keypad_token: str = Header("")):
        """A chat caller adds a voice leg to the same call: the channel becomes chat+voice, the room says so, and the caller
        gets a token for the same room. The caller has no participant sid yet (the worker binds the first joiner)."""
        call = get_call(call_id)
        audience = "caller" if token_ok(x_keypad_token, call["keypad_hash"]) else None
        subject = subject_of(request, audience, call_id)
        with lock:
            d = decider.decide(request, subject, "call.voice_leg", Resource("call", call_id), decider.ctx(call_facts(call, studio)),
                               call_id=call_id, customer=call["customer_id"])
        if not d.allow:
            deny(d, authed=audience is not None)
        try:
            if call.get("channel", "voice") not in ("chat", "chat+voice"):
                raise HTTPException(409, "not a chat call")
            leg_id = f"{call_id}:leg:{secrets.token_hex(4)}"  # admit records a live call: a throwaway id, released at once
            r = limiter.admit(request.client.host if request.client else "unknown", clock(), leg_id)
            if r is None:
                limiter.release(leg_id)
            elif r.reason == "rate_limit":  # the live caps do not apply: this call already holds its line
                raise HTTPException(429, REFUSED["rate_limit"], headers={"Retry-After": str(max(1, math.ceil(min(r.retry_after, window))))})
            if call.get("channel") == "chat":  # already chat+voice: the room says so, no second LiveKit call
                try:  # before any state changes: a failure leaves the call a chat call
                    dispatcher.set_room_metadata(call["room"], json.dumps({"channel": "chat+voice"}))
                except Exception:
                    raise HTTPException(502, "voice unavailable") from None
            with mutate(call_id) as c:
                if c["state"] == "ended":
                    raise HTTPException(409, "call ended")
                was, c["channel"] = c["channel"], "chat+voice"
                if was == "chat" and bank.execute("UPDATE otp SET used=1 WHERE call_id=? AND used=0", (call_id,)).rowcount:
                    kill_code(call_id)  # a chat code no longer counts once the call has a voice leg: the call verifies by voice or keypad
                for l in (c.get("transcript") or []) if was == "chat" else ():  # every line so far was chat; from here an untagged line is voice-era (a repeat leg stamps nothing)
                    l.setdefault("channel", "chat")
                audit(c, "voice_leg", "allowed", was)  # the chat's story goes on as a call under the same id
                out = {"call_id": call_id, "room": c["room"], "token": caller_jwt(c), "livekit": livekit_info()}
        except Exception as e:
            decider.outcome(request, subject, "call.voice_leg", ok=False, reason=getattr(e, "detail", ""), call_id=call_id,
                            customer=call["customer_id"])
            raise
        decider.outcome(request, subject, "call.voice_leg", ok=True, call_id=call_id, customer=call["customer_id"])
        return out

    token_w = Window(5, 60.0)  # rejoins: per call id, apart from every other caller route

    @app.post("/calls/{call_id}/token")
    def caller_token(call_id: str, _gate=caller_gate("call.token_refresh")):
        """A fresh room token for the caller of a live voice call: the identity and grants POST /calls gave. Nothing on the
        call changes and the limiter is not touched, so a rejoin is never a second live call."""
        reap()  # a call whose unjoined token life has passed ends here, not after one more token
        with lock:
            call = calls.get(call_id)
            if call is None or call["state"] == "ended" or call.get("channel", "voice") == "chat":
                raise NotFound()  # unknown, ended or chat only: one answer; a chat call's voice token comes from voice-leg
            budget(token_w, call_id)
            return {"token": caller_jwt(call), "livekit": livekit_info()}

    if chat_verify:
        @app.post("/calls/{call_id}/chat/expect")
        def chat_expect(call_id: str, body: ChatExpectBody, _gate=worker_gate("call.chat_expect")):
            """The worker is about to ask for a secret: the caller's next message is taken as `kind` (or `none` to stop)."""
            with mutate(call_id) as call:
                if call["state"] == "ended":
                    raise HTTPException(409, "call ended")
                if call.get("channel", "voice") not in ("chat", "chat+voice"):
                    raise HTTPException(409, "not a chat call")
                if body.kind == "none":
                    call.pop("chat_expect", None)
                else:
                    call["chat_expect"] = {"kind": body.kind, "until": clock() + CHAT_EXPECT_TTL}
            return {"kind": body.kind}

    @app.post("/calls/{call_id}/messages")
    def message(call_id: str, body: MessageBody, request: Request, x_keypad_token: str = Header("")):
        # order: token, channel, limits, then the PIN and card guard, then the masked turn is stored for the worker's long-poll
        call = get_call(call_id)
        reap()
        audience = "caller" if token_ok(x_keypad_token, call["keypad_hash"]) else None
        subject = subject_of(request, audience, call_id)
        customer = call["customer_id"]
        with recorded(request, subject, "call.chat_send", call_id, customer) as armed:
            with lock:  # an allow's row is held back: a refused message past the first few must not grow the chain
                d = decider.decide(request, subject, "call.chat_send", Resource("call", call_id), decider.ctx(call_facts(call, studio)),
                                   call_id=call_id, customer=customer, defer=True)
            if not d.allow:
                deny(d, authed=audience is not None)
            armed.on = True
            if call.get("channel", "voice") not in ("chat", "chat+voice"):
                decider.attempt(subject, d, call_id=call_id, customer=customer)
                raise ChatRefused(409, "not_chat")
            now = clock()
            with lock:
                chat = call.get("chat")
                lapsed = chat and now - chat["last"] > CHAT_IDLE
                if lapsed and call["state"] != "ended":
                    finish(call, "message", "expired")
            joined_now = False
            with mutate(call_id) as call:  # a refusal keeps the counts taken before it
                if call["state"] == "ended":
                    decider.attempt(subject, d, call_id=call_id, customer=customer)
                    raise ChatRefused(409, "ended")
                chat = call.setdefault("chat", {"last": now, "count": 0, "recent": []})
                chat["recent"] = [t for t in chat["recent"] if now - t < CHAT_WINDOW]
                reason = ("rate" if len(chat["recent"]) >= CHAT_RATE else "session_cap" if chat["count"] >= CHAT_MAX_MESSAGES
                          else "too_long" if len(body.text) > CHAT_MAX_CHARS else None)
                ask = call.get("chat_expect") if chat_verify else None
                ask = ask["kind"] if ask and now < ask["until"] else None
                guarded = reason is None and not ask and chat_secret(body.text)  # only a plausible secret; the store still masks every 4+ digit run
                if not reason and not guarded:  # written before the counts and the store, so a failed write leaves both alone
                    decider.attempt(subject, d, call_id=call_id, customer=customer)
                if not reason:  # a guarded message counts toward the limits, as an accepted one does
                    chat["recent"].append(now)
                    chat["count"] += 1
                    chat["last"] = now
                    reason = "pin_or_card" if guarded else None
                if reason:  # the first few per reason are audited; the rest are counted and folded, never with the text
                    armed.on = False  # this route writes the refusal's row itself, with the reason and not the caller's line
                    n = chat.setdefault("refused", {}).get(reason, 0) + 1
                    chat["refused"][reason] = n
                    set_outcome("refused", reason)
                    if n <= CHAT_AUDITED:
                        audit(call, "message", "refused", reason)
                        decider.outcome(request, subject, "call.chat_send", ok=False, reason=reason, call_id=call_id, customer=customer)
                    elif fold_left(n) == 0:
                        fold_chat(call, reason, CHAT_FOLD)
                    raise HTTPException(CHAT_STATUS[reason], CHAT_LINES[reason])
                try:  # in the counters' transaction; the store masks again, but only this call knows its own tokens
                    with raw_lock:  # the insert wakes the worker's long-poll: it must not read the row before its raw slot exists
                        row = store.add_inbound_chat(call_id, CHAT_HELD[ask] if ask else mask(body.text, (call.get("keypad_token", ""), call.get("worker_token", ""))))
                        for k in [k for k, v in chat_raw.items() if v[2] <= now]:
                            del chat_raw[k]
                        if ask:
                            call.pop("chat_expect", None)  # one message per ask: the worker asks again before each
                            chat_raw[(call_id, row["id"])] = (ask, body.text, now + CHAT_EXPECT_TTL)
                except ValueError as e:
                    if str(e) == "unknown call":
                        raise HTTPException(404) from None
                    raise (ChatRefused(429, "session_cap") if str(e) == "too many messages" else ChatRefused(409, "ended")) from None
                call["chat_ok"], call["last_message_at"] = now, time.time()  # the idle clock counts accepted lines only; the wall time survives a restart
                if not call["caller_joined"]:  # a chat never joins a room: its first accepted message, once stored, is the join
                    call["caller_joined"] = joined_now = True
                    audit(call, "caller_joined", "allowed")
            if joined_now:
                limiter.mark_joined(call_id)
        return {"state": "sent"}

    if chat_verify:
        voice_w = Window(10, 60.0)

        @app.post("/calls/{call_id}/chat/voice")
        def chat_voice(call_id: str, body: VoiceClipBody, _gate=caller_gate("call.chat_send")):
            """The caller spoke the answer to the open ask: the clip is held in memory for the worker's gate, which transcribes it
            with its own speech-to-text. Only while an ask is open, so a clip never becomes an ordinary message."""
            budget(voice_w, call_id)
            try:
                pcm = base64.b64decode(body.audio, validate=True)
            except (binascii.Error, ValueError):
                raise HTTPException(422, "not a clip") from None
            if len(pcm) % 2 or not CHAT_VOICE_MIN <= len(pcm) <= CHAT_VOICE_MAX:
                raise HTTPException(422, "not a clip")
            now = clock()
            with mutate(call_id) as call:
                ask = call.get("chat_expect")
                if call["state"] == "ended" or call.get("channel") != "chat" or not ask or now >= ask["until"]:
                    raise HTTPException(409, "nothing asked")
                with raw_lock:  # as the message route: the worker must not read the row before its slot exists
                    row = store.add_inbound_chat(call_id, CHAT_HELD[ask["kind"]])
                    for k in [k for k, v in chat_raw.items() if v[2] <= now]:
                        del chat_raw[k]
                    call.pop("chat_expect", None)
                    chat_raw[(call_id, row["id"])] = (ask["kind"], pcm, now + CHAT_EXPECT_TTL)
            return {"state": "sent"}

    @app.post("/calls/{call_id}/closed")
    def closed(call_id: str, body: ClosedBody | None = None, _gate=worker_gate("call.closed")):
        # the worker reports the call is over (and why), so an abandoned tab cannot hold a line; repeat reports change nothing
        call = get_call(call_id)
        with lock:
            if call["state"] == "ended":
                return {"state": "ended"}
            out = finish(call, "closed", body.reason if body is not None else "closed")
        call_ended(call_id)  # after the lock is released: the engine takes it itself and runs its media hooks outside it
        return out

    def fresh(call_id):
        """A deep copy of the call after lazy flow expiry (only a live call expires), safe to read without the lock."""
        if call_id not in calls and (gone := store.get_ended(call_id)):  # after a restart ended calls are only in the store
            return gone
        call = get_call(call_id)
        if call["state"] != "ended" and call.get("flow") is not None and (flowstate.due_event(call["flow"], clock()) or escalated_back(call) or call["flow"].get("held_since")):
            with mutate(call_id) as c:
                flow_expire(c)
        with lock:
            return copy.deepcopy(get_call(call_id))  # 404, not KeyError, for a call dropped since the lookup

    def snapshot(call_id):
        """fresh without the lazy expiry: a deep copy of the call as it is, so a poll that repeats never writes."""
        if call_id not in calls and (gone := store.get_ended(call_id)):
            return gone
        with lock:
            return copy.deepcopy(get_call(call_id))

    def fresh_all():
        reap()  # the idle and lapse ends, on a read too: on a quiet stack nothing else would run them
        live = []
        for cid in list(calls):
            try:
                live.append(fresh(cid))
            except HTTPException:  # dropped since the snapshot (a failed dispatch, a bank reset): not listed
                pass
        with lock:  # the shared connection: a threadpool reader must not interleave with another
            ended = store.load_ended(200)
        return live + [c for c in ended if c["id"] not in calls]

    def staff_audit(call, action, outcome, reason, **kw):
        # no call: the folded refusal table, so a flood of bad staff tokens cannot fill the audit file
        audit_refusal("staff", reason, action) if call is None else audit(call, action, outcome, reason, **kw)

    if not (os.environ.get("TLS_SERVER_DIR") or os.environ.get("TLS_CLIENT_DIR")):
        log.warning("staff routes are served without TLS: loopback and the shared staff token are the only protection")
    def observed_locked(call_id):
        with lock:
            return observer_routes.observed(store, call_id)

    ctx = Ctx(store=store, mutate=mutate, worker_call=worker_call, fresh=fresh, snapshot=snapshot, stored_trace=stored_trace,
              fresh_all=fresh_all, flow_view=flow_view, audit=staff_audit, caller_gate=caller_gate,
              wall=lambda: time.time(), gate=worker_gate, check_caller=check_caller, clock=clock, chat_raw=chat_raw, raw_lock=raw_lock, lock=lock, chat_left=chat_left, chat_streams=chat_streams,
              voice_status=voice_status if voice_enrol else None, call_actions=lambda cid: read_actions(audit_path, cid),
              call_refusals=lambda cid: read_call_refusals(audit_path, cid), call_explain=lambda cid: {**read_call_explain(audit_path, cid), "observers": observer_routes.read(store.conn, cid), **graph_timeline(cid)}, refusals=lambda n: read_refusals(audit_path, n),
              prompt_usage=lambda cid=None: read_prompt_usage(audit_path, Path(prompts_root or PROMPTS_ROOT), lambda cid: (calls.get(cid) or store.get_ended(cid) or {}).get("ended_reason"), lambda c: bool(ctx.call_handlers(c)), cid),
              call_health=lambda: read_call_health(audit_path, fresh_all(), observed_locked),
              call_owner=lambda cid: e.store.owner_of_call(cid) if (e := getattr(app.state, "escalation", None)) is not None else None,
              call_handlers=lambda cid: e.store.handlers_of(cid) if (e := getattr(app.state, "escalation", None)) is not None else [],
              call_live_readers=lambda cid: e.store.live_readers_of(cid) if (e := getattr(app.state, "escalation", None)) is not None else [],
              directive_state=lambda cid, n: e.directive_state(cid, n) if (e := getattr(app.state, "escalation", None)) is not None else None,
              take_directive=lambda cid, n: e.take_person_directive(cid, n) if (e := getattr(app.state, "escalation", None)) is not None else False,
              person_state=lambda cid: e.person_state(cid) if (e := getattr(app.state, "escalation", None)) is not None else None,
              escalation_gate=lambda cid: limiter.admit_escalation(cid, clock()) is None, scores=scores, service=service, on_signal=on_signal)
    # the staff token file is read once, here; a file created later gives 503 on the staff routes until restart
    app.state.ctx, app.state.chat_raw, app.state.service = ctx, chat_raw, service  # exposed for tests
    staff_check = staff_auth(ctx)  # the admin routes above look it up when called
    for module in (transcript_routes, chat_routes, staff, staff_state, feed, signals, observer_routes):  # before the "/" mount, which would shadow them
        # not include_router: FastAPI's lazy _IncludedRouter has no `.path`, which the mTLS route policy reads on every route
        app.router.routes.extend(module.router(ctx).routes)
    app.router.routes.extend(flow_admin.router(ctx, flows, studio, store_row).routes)

    def person_waited_for(call_id):
        eng = getattr(app.state, "escalation", None)
        if eng is None:
            return False
        with eng.lock:
            e = eng.store.open_escalation_of(call_id)
        return e is not None  # queued, offered, connecting or live: the assistant is not the one answering

    app.router.routes.extend(intervention_routes.router(ctx, waiting=person_waited_for, allowed=observer_kinds,
                                                        ask_person=lambda cid: observer_asks_person(cid),
                                                        can_ask_person=lambda: getattr(app.state, "escalation", None) is not None).routes)
    app.router.routes.extend(review_routes.router(
        ctx, cards=review_cards, decided=decided, release=release,
        audit_as=lambda call, action, outcome, reason, actor: audit(call, action, outcome, reason, actor=actor),
        shown=lambda call, last4: last4 if tier_ok(call["record"].tier, "card.last4") else "****",
        fix_view=fix_view, fix_field=fix_field).routes)

    if simulator:
        def phone_peek(call_id):
            """The demo phone: the code last sent for this call and the contact it went to. The audit row names neither."""
            code, call = getattr(sender, "peek", lambda _: None)(call_id), calls.get(call_id)
            # a live row only: unused, unexpired, on a call that has not ended. Anything else is "nothing sent" (404), never a 500
            row = bank.execute("SELECT c.contact, o.expires_at FROM otp o JOIN customers c ON c.id=o.customer_id WHERE o.call_id=? AND o.used=0",
                               (call_id,)).fetchone()
            if code is None or call is None or call["state"] == "ended" or row is None or row[0] is None or wall_clock() >= row[1]:
                kill_code(call_id)
                raise HTTPException(404, "nothing sent")
            audit(call, "simulator_phone", "allowed", "pending code read")
            return code, row[0]

        @app.get("/staff/simulator/phone/{call_id}", dependencies=[Depends(staff_auth(ctx))])
        def simulator_phone(call_id: str):
            code, contact = phone_peek(call_id)
            return {"code": code, "contact": contact}

        phone_w = Window(30, 60.0)  # the page polls; per call id, apart from the staff route

        @app.get("/calls/{call_id}/caller/demo-phone")
        def caller_demo_phone(call_id: str, _gate=caller_gate("call.demo_phone")):
            """The caller page's own demo phone: its call's code and the last two characters of the contact, never the whole number."""
            budget(phone_w, call_id)
            code, contact = phone_peek(call_id)
            return {"code": code, "contact_last2": contact[-2:]}

    if os.environ.get("ESCALATION_HUMANS") == "1":  # human agents: off unless set
        esc_router, app.state.escalation = staff_escalation.router(ctx, store=store, lock=lock, write_rows=write_rows, decider=decider,
                                                                    lk_key=lk_key, lk_secret=lk_secret, dispatcher=dispatcher,
                                                                    taken=taken_from_ai, fence=worker_fence,
                                                                    queue_of=lambda cid, agent: routing_queue(calls.get(cid) or {}, agent),
                                                                    end_call=lambda cid: finish(get_call(cid), "end", "staff_end"))
        app.router.routes.extend(esc_router.routes)
        if demo_seed:  # the demo's second queue, so a transfer has somewhere to go; no agent maps to it
            with app.state.escalation.store.tx():
                app.state.escalation.store.ensure_queue(default_queue("default", "Default"))

    if test_posture:
        @app.post("/test/reset_bank")
        def reset_bank(x_test_reset_token: str = Header("")):
            """Test posture only: the bank back to its seed data and no calls, in one transaction. Audit log and memory untouched."""
            if not hmac.compare_digest(x_test_reset_token.encode(), reset_token.encode()):
                raise HTTPException(403, "forbidden")
            with lock:
                try:
                    with store.tx():
                        for table in ("customers", "cards", "calls", "call_tries", "accounts", "transactions", "disputes", "card_orders", "otp", "dob_failure_log"):
                            bank.execute(f"DELETE FROM {table}")
                        if seed_creds:  # no flag, no demo customers: the reset leaves the bank empty
                            _insert_seed(bank, seed_creds)
                except DB_ERRORS:
                    set_outcome("refused", "state unavailable")
                    raise HTTPException(503, "state unavailable") from None
                calls.clear()
                limiter.clear()
                refusals.clear()
                audit({"id": None, "customer_id": None}, "bank reset", "allowed", "ok")
            return {"reset": True}

    if demo_seed:
        @app.get("/demo/simulator")
        def demo_simulator(_=Depends(staff_auth(ctx))):
            """Demo seed only, console identity plus the staff token: who the simulator may call as. Names, ids and card endings; never a PIN or a date of birth."""
            last4 = {}
            with lock:
                for cid, l4 in bank.execute("SELECT customer_id, last4 FROM cards WHERE customer_id IN (?,?) ORDER BY card_id", tuple(DEMO_CALLERS)).fetchall():
                    last4.setdefault(cid, l4)
            return {"callers": [{"name": n, "customer_id": cid, "card_last4": last4[cid]} for cid, n in DEMO_CALLERS.items() if cid in last4]}

    absent = {p for p, on in (("/test/reset_bank", test_posture), ("/demo/simulator", demo_seed)) if not on}
    if absent:
        @app.exception_handler(405)
        async def not_here(request: Request, exc):  # the call page's static mount answers 405 to a POST: here that path is simply absent
            if request.url.path in absent:
                return await http_exception_handler(request, StarletteHTTPException(404))  # the framework's own 404 body: no reason text of ours
            return await http_exception_handler(request, exc)

    def redispatch(call_id, resume):
        """Send a new agent. The new token's hash replaces the old one, so a stale worker is fenced out, and what the dead
        worker heard is void: its confirmation, and a handoff it was waiting on. Returns False when no dispatch got through."""
        call = calls.get(call_id)
        if not call or call["state"] == "ended":
            return True
        old = (call.get("worker_token"), call["worker_hash"])  # no plain token after a restart
        try:
            dispatch_call(call_id, resume)
        except Exception:
            with lock:
                try:
                    with mutate(call_id) as c:  # nothing got through: the worker that is still there keeps its token
                        c["worker_token"], c["worker_hash"] = old
                except Exception as e:
                    log.warning("call %s: could not restore the worker token: %s", call_id, type(e).__name__)
                audit(call, "redispatch", "refused", "dispatch failed")
            return False
        with mutate(call_id) as c:
            if c["state"] == "ended":
                return True
            c["dispatches"] += 1
            c["agent_seen"] = c["agent_seen"] or resume
            if c["pending"]:
                c["pending"]["confirmed_at"] = None
            c["tool_write"] = None  # an http write's yes and a forget's yes were given to the dead worker too
            c.pop("forget_yes", None)
            if c["pending_handoff"]:  # its hop stays counted
                audit(c, "handoff", "expired", c["pending_handoff"])
                c["pending_handoff"] = None
            audit(c, "redispatch", "allowed", str(c["dispatches"]))
        return True

    def end_call(call_id, detail):
        with lock:  # the check and the end in one hold: a hang-up that wins is not counted as a start that failed
            if not ((call := calls.get(call_id)) and call["state"] != "ended"):
                return
            # the watcher's end: the caller left (the worker reports the same end as caller_left), or no agent came (expired)
            if detail == "no agent" and call.get("channel", "voice") != "voice":  # a chat's caller reads why, not just "timed out"
                from synapse.workers.lines import CHAT  # lazy, as service_alerts: the worker's chat line text
                with mutate(call_id) as c:
                    lines = c.setdefault("transcript", [])
                    if line := add_line(lines, "agent", CHAT.FAULT_NO_TEAM, lines[-1]["seq"] + 1 if lines else 0, iso_z(time.time()),
                                        call_id=call_id):
                        line["channel"] = "chat"
            finish(call, "end", "caller_left" if detail == "caller left" else "expired", detail)
        if detail == "no agent":
            service.starts.no_agent(call_id)
        call_ended(call_id)  # after the lock is released: the engine takes it itself and runs its media hooks outside it

    def watcher_error(call_id, error_type):
        if call := calls.get(call_id):
            with lock:
                audit(call, "watcher", "refused", f"error {error_type}")

    def person_on(call_id) -> bool:  # with ESCALATION_HUMANS only: an open escalation (queued, offered, connecting, live)
        return (eng := getattr(app.state, "escalation", None)) is not None and eng.mode(call_id) != "active"

    def hand_over(call_id) -> bool:
        """No assistant can come (every worker full or down): queue the call for a person, as any call error is."""
        if (call := calls.get(call_id)) is None or call["state"] == "ended":
            return False
        to_person(call, "no agent")
        return person_on(call_id)

    app.state.watcher = AgentWatcher(app.state, lister, redispatch, end_call, on_error=watcher_error, clock=clock, starts=service.starts, caller_gone_grace=CALLER_GONE_S,
                                     person=person_on, hand_over=hand_over, chat_open=chat_open, reap=reap)
    if provider:  # before the watcher's first tick: a call live across a deploy has its root before any redispatch
        adopt_live_roots(provider, "callstate", {cid: c.get("created_at") for cid, c in calls.items()}, stored_trace, adopt_trace)


    sdk = os.environ.get("SDK_DIST")
    if sdk and Path(sdk).is_dir():  # before the "/" mount, which would shadow it
        app.mount("/sdk", StaticFiles(directory=sdk))
    web = Path(__file__).resolve().parent.parent / "web"
    if web.is_dir():
        app.mount("/", StaticFiles(directory=web, html=True))
    check_registered(app)
    return app
