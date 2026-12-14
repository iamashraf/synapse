"""What create_app hands to the routers that live in their own files (transcript_routes, staff, feed).

Each such module offers `router(ctx: Ctx) -> APIRouter`; create_app includes it with one line. A router never reaches
into app.py: it uses only these members, so it can be built and tested with a fake Ctx."""
from collections.abc import Callable
from contextlib import AbstractContextManager
import threading
import time
from dataclasses import dataclass, field
from typing import Any

from .scores import DropSink


@dataclass(frozen=True)
class Ctx:
    store: Any  # synapse.callstate.store.Store
    # `with ctx.mutate(call_id) as call:` is the ONE write path for a call (locked, one transaction, events written by
    # create_app); a deliberate HTTPException inside keeps the changes made before it. Unknown id: HTTPException 404.
    mutate: Callable[[str], AbstractContextManager[dict]]
    # (call_id, Authorization header) -> the call dict; HTTPException 404 unknown id, 403 bad worker token.
    worker_call: Callable[[str, str], dict]
    # call_id -> a snapshot (deep copy) of the call after lazy flow expiry, safe to read without the lock; 404 unknown id.
    fresh: Callable[[str], dict]
    # () -> snapshots of every call, each after lazy flow expiry (the staff list).
    fresh_all: Callable[[], list[dict]]
    # (call snapshot) -> the worker/console flow view (flowstate.view) or None for a call with no flow.
    flow_view: Callable[[dict], dict | None]
    # (call snapshot or None, action, outcome, reason) -> one audit row for the call (call id and trace id attached).
    audit: Callable[[dict | None, str, str, str], None]
    wall: Callable[[], float]  # wall-clock seconds (time.time); tests inject a fixed one
    # (action) -> the FastAPI dependency that authenticates the worker and decides `action` (create_app's worker_gate).
    gate: Callable[..., Any]  # also takes lapse= and attrs= (call_id -> resource facts for the action's conditions)
    # (call, sid, read=False) -> None, or HTTPException: the participant check, called first inside a `mutate` block.
    check_caller: Callable[..., None]
    # (action) -> the FastAPI dependency for a call's browser caller: 404 unknown id (ended calls included), 403 bad token or
    # denied, else the keypad-token decision on the call's facts. Order: 404, then 403.
    caller_gate: Callable[[str], Any] | None = None
    snapshot: Callable[[str], dict] | None = None  # call_id -> a deep copy of the call as it is, no lazy flow expiry (no write): for a poll that repeats; None: fresh is used
    chat_raw: dict | None = None  # (call, inbound row id) -> (kind, raw text, expiry on `clock`): a secret the caller typed, memory only
    lock: Any = field(default_factory=threading.RLock)  # the app's RLock over the shared SQLite connection: a sync route's reads outside `mutate` take it
    chat_left: dict | None = None  # call id -> clock time its caller's last chat stream closed; reap ends the chat after CHAT_GONE
    chat_streams: dict | None = None  # call id -> its open caller chat streams (chat_routes; event loop only); None: the router's own
    raw_lock: Any = None  # a threading lock: a typed secret's row and its raw slot appear together for a reader (message route, chat inbound)
    voice_status: Callable[[str], str] | None = None  # customer id -> enrolled | not_enrolled | opted_out; None without SYNAPSE_VOICE_ENROL
    call_actions: Callable[[str], dict] | None = None  # call id -> {"items", "truncated"} (actions.read_actions); None: staff route answers 503
    call_refusals: Callable[[str], dict] | None = None  # call id -> {"items", "truncated"} (refusals.read_call_refusals); None: 503
    call_explain: Callable[[str], dict] | None = None  # call id -> {"items", "truncated"} (explain.read_call_explain); None: 503
    refusals: Callable[[int], dict] | None = None  # limit -> {"items"} across calls (refusals.read_refusals); None: 503
    prompt_usage: Callable[[str | None], dict] | None = None  # per prompt version counts and the image's active versions (prompt_usage.py); None: 503
    call_health: Callable[[], dict] | None = None  # -> {"items"}: per call day, agent, version, counts and turn timings (health_calls.py); None: 503
    stored_trace: Callable[[str], Any] | None = None  # call id -> (trace id, root span id) or None, as the tracing middleware reads it
    call_owner: Callable[[str], str | None] | None = None  # call id -> the staff user who took it (internal; the console never forwards it)
    call_live_readers: Callable[[str], list[str]] | None = None  # call id -> who may follow it live now: the offered agent, the holder (internal)
    call_handlers: Callable[[str], list[str]] | None = None  # call id -> every staff user who ever owned a row of it (internal, as call_owner)
    # (call id, directive seq) -> None | "open" | "taken" | "stale" (its author no longer holds the row) for a person_say; and the call-state side of a person line's
    # delivery: (call id, seq) -> True once. Both None without ESCALATION_HUMANS.
    directive_state: Callable[[str, int], str | None] | None = None
    take_directive: Callable[[str, int], bool] | None = None
    # call id -> "queued" | "person_joined" | "person_left" | None: what the customer's chat says about a person. None without ESCALATION_HUMANS.
    person_state: Callable[[str], str | None] | None = None
    clock: Callable[[], float] = time.monotonic  # for rate windows; create_app passes its injectable clock
    # call id -> True and one new escalation counted for the call's peer, or False at the per-peer hourly cap
    escalation_gate: Callable[[str], bool] | None = None
    on_signal: Callable[[str, str, str, str | None], None] | None = None  # (call id, signal name, value, the value this turn had before or None), after the event is stored
    scores: Any = field(default_factory=DropSink)  # scores.ScoreSink: each observer signal, forwarded to Langfuse
    service: Any = None  # synapse.callstate.service_alerts.ServiceAlerts: the staff alerts' service checks; None: none shown
