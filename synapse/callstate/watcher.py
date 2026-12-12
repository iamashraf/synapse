"""Polls LiveKit for who is in each live call's room and acts: redispatch a lost agent, end a call whose caller left.

It fails closed: an error on one call (a listing, a redispatch) skips that call for the tick and is logged by type and
audited once per type, and a voice call whose caller was never seen is left alone (the room token's life and the limiter's
reaper end it). A chat's caller never joins the room: the watcher counts them present. Every state change runs in a thread, so the loop never waits on the lock or SQLite."""
import asyncio
import logging
import os
import time
from dataclasses import dataclass
from typing import Callable, Protocol

from livekit import api
from livekit.protocol import models

from synapse.callstate.service_alerts import AgentStarts
from synapse.tls.clients import livekit_session

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Participant:
    identity: str
    is_agent: bool


class RoomLister(Protocol):
    async def list(self, room: str) -> list[Participant]: ...


class LiveKitRoomLister:
    """One LiveKitAPI client for the process, 3 s per list call. A missing room is an empty room; any other error raises."""

    def __init__(self, key: str, secret: str, timeout: float = 3.0):
        self.key, self.secret, self.timeout, self._lk, self._session = key, secret, timeout, None, None

    async def list(self, room: str) -> list[Participant]:
        if self._lk is None:
            url = os.environ.get("LIVEKIT_URL", "http://127.0.0.1:7880")
            self._session = livekit_session(url)  # https needs the stack CA; None for plain http
            self._lk = api.LiveKitAPI(url, self.key, self.secret, **({"session": self._session} if self._session else {}))
        try:
            res = await asyncio.wait_for(self._lk.room.list_participants(api.ListParticipantsRequest(room=room)), self.timeout)
        except api.TwirpError as e:
            if e.code == "not_found":
                return []
            raise
        return [Participant(p.identity, p.kind == models.ParticipantInfo.AGENT) for p in res.participants]

    async def aclose(self) -> None:
        if self._lk is not None:
            await self._lk.aclose()
            self._lk = None
        if self._session is not None:  # livekit's aclose leaves a session it was given
            await self._session.close()
            self._session = None


LISTS_AT_ONCE = 8  # room listings in flight in one tick
CALLER_GONE_S = 15  # a caller missing from the room this long ends the call


class _Seen:
    """What the watcher remembers about one call. Memory only: after a restart the timers start again."""

    def __init__(self, call):
        self.agent_seen, self.caller_seen = call["agent_seen"], call["caller_seen"]
        self.agent_missing = self.caller_missing = None  # clock reading when the absence was first seen
        self.awaiting = False  # a redispatch was sent; give the new agent join_timeout to arrive
        self.failed = 0  # redispatches whose dispatch failed; they count toward the limit
        self.held, self.base = False, 0  # held at the limit for a person; dispatches before the hold ended (not counted again)
        self.reported: set[str] = set()  # error types already audited for this call


class AgentWatcher:
    def __init__(self, app_state, lister: RoomLister, redispatch: Callable[[str, bool], bool], end_call: Callable[[str, str], None],
                 *, on_error: Callable[[str, str], None] | None = None, clock=time.monotonic, interval=2.0, gone_grace=4.0, join_timeout=10.0, caller_gone_grace=CALLER_GONE_S, limit=2,
                 starts: AgentStarts | None = None, person: Callable[[str], bool] | None = None,
                 hand_over: Callable[[str], bool] | None = None, chat_open: Callable[[str], bool] | None = None,
                 reap: Callable[[], None] | None = None):
        self.state, self.lister, self.redispatch, self.end_call = app_state, lister, redispatch, end_call
        self.chat_open = chat_open  # call id -> its caller's chat page is there (call-state's chat streams); None: never
        self.person = person  # call id -> a person has the call or is coming to it (the escalation engine); None: never
        self.hand_over = hand_over  # call id -> queued it for a person (True) or nobody can take it (False); None: never
        self.reap = reap  # call-state's lapse sweep, so a stack nobody calls still ends a lapsed call; None: never
        self.on_error = on_error
        self.clock, self.interval, self.gone_grace, self.join_timeout = clock, interval, gone_grace, join_timeout
        self.caller_gone_grace, self.limit = caller_gone_grace, limit
        self.starts = starts  # told what each look found, so a fleet that never takes a job raises a service alert
        self._seen: dict[str, _Seen] = {}

    async def tick(self) -> None:
        if self.reap:
            try:
                await asyncio.to_thread(self.reap)  # takes the app lock: never on the loop
            except Exception as e:
                log.warning("watcher reap failed: %s", type(e).__name__)
        live = await asyncio.to_thread(self._live)  # the app lock can be held for a whole request: never wait for it on the loop
        self._seen = {c["id"]: self._seen.get(c["id"]) or _Seen(c) for c in live}
        if self.starts:
            self.starts.keep(self._seen)
        gate = asyncio.Semaphore(LISTS_AT_ONCE)

        async def look(call):
            async with gate:
                try:
                    return await self.lister.list(call["room"])
                except Exception as e:  # kept for this call's own turn below
                    return e
        listings = await asyncio.gather(*(look(c) for c in live))  # the lists overlap; the checks below stay in order
        for call, parts in zip(live, listings):
            s = self._seen[call["id"]]
            try:
                if isinstance(parts, Exception):  # a listing that did not happen is never acted on
                    raise parts
                await self._check(call, s, parts)
            except Exception as e:  # this call waits for the next tick; the calls after it still run
                await self._report(call["id"], s, type(e).__name__)

    def _live(self) -> list[dict]:
        with self.state.lock:
            return [c for c in list(self.state.calls.values()) if c["state"] != "ended"]

    async def _report(self, call_id: str, s: _Seen, error_type: str) -> None:
        log.warning("call %s: watcher error: %s", call_id, error_type)  # the type only: never the text
        if self.on_error and error_type not in s.reported:  # one audit row per type, so a loop cannot flood the log
            s.reported.add(error_type)
            try:
                await asyncio.to_thread(self.on_error, call_id, error_type)
            except Exception as e:
                log.warning("call %s: watcher error not audited: %s", call_id, type(e).__name__)

    async def _check(self, call, s: _Seen, parts: list[Participant]) -> None:
        now = self.clock()
        caller = any(p.identity == f"caller-{call['id']}" for p in parts)
        agent = any(p.is_agent for p in parts)
        if self.starts:
            self.starts.seen(call["id"], agent)
        if agent:
            s.agent_seen, s.agent_missing, s.awaiting = True, None, False
        if caller:
            s.caller_seen = True
        # a chat+voice caller who left the room for the chat page is still on the call: the chat page's own rule ends it
        on_chat = not caller and call.get("channel") == "chat+voice" and self.chat_open is not None and self.chat_open(call["id"])
        if caller or on_chat:
            s.caller_missing = None
        elif s.caller_seen:
            s.caller_missing = now if s.caller_missing is None else s.caller_missing
            if now - s.caller_missing >= self.caller_gone_grace:
                await asyncio.to_thread(self.end_call, call["id"], "caller left")
            return
        # a voice caller never seen is left alone. A chat's caller is on its page, never in the room (nor a chat+voice call's
        # whose voice leg has not joined): present, so a lost job gets a new assistant and the limit ends the call
        if not (caller or call.get("channel", "voice") != "voice") or agent:
            return
        s.agent_missing = now if s.agent_missing is None else s.agent_missing
        if now - s.agent_missing < (self.join_timeout if s.awaiting or not s.agent_seen else self.gone_grace):
            return
        spent = call["dispatches"] - 1 + s.failed
        if spent - s.base >= self.limit:
            # no assistant can come: a call a person has, or is queued for, stays theirs (owner rule: errors go to a person)
            if self.person is not None and await asyncio.to_thread(self.person, call["id"]):
                s.held = True
                return
            if not s.held:
                # every worker full or down is a call error: it goes to a person; it ends only when nobody can take it
                if self.hand_over is not None and await asyncio.to_thread(self.hand_over, call["id"]):
                    s.held = True
                    return
                await asyncio.to_thread(self.end_call, call["id"], "no agent")
                return
            s.held, s.base = False, spent - self.limit + 1  # the person is done with it: one more assistant is tried first
        # the window restarts before the thread runs, so a second tick (or the next one) cannot dispatch again meanwhile
        s.agent_missing, s.awaiting = now, True
        try:
            ok = await asyncio.to_thread(self.redispatch, call["id"], s.agent_seen)
        except Exception:
            s.failed += 1  # counts toward the limit, so "no agent" is reached
            raise
        if not ok:
            s.failed += 1

    async def run(self) -> None:
        while True:
            try:
                await self.tick()
            except Exception as e:  # one bad tick must not stop the watch; CancelledError is not an Exception and still ends it
                log.warning("watcher error: %s", type(e).__name__)
            await asyncio.sleep(self.interval)
