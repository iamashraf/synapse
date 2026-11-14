"""Polls LiveKit for who is in each live call's room and acts: redispatch a lost agent, end a call whose caller left.

It fails closed: a listing error skips the tick, and a call whose caller was never seen is left alone (the room token's
life and the limiter's reaper end it). Every state change runs in a thread, so the loop never waits on the lock or SQLite."""
import asyncio
import os
import time
from dataclasses import dataclass
from typing import Callable, Protocol

from livekit import api
from livekit.protocol import models


@dataclass(frozen=True)
class Participant:
    identity: str
    is_agent: bool


class RoomLister(Protocol):
    async def list(self, room: str) -> list[Participant]: ...


class LiveKitRoomLister:
    """One LiveKitAPI client for the process, 3 s per list call. A missing room is an empty room; any other error raises."""

    def __init__(self, key: str, secret: str, timeout: float = 3.0):
        self.key, self.secret, self.timeout, self._lk = key, secret, timeout, None

    async def list(self, room: str) -> list[Participant]:
        if self._lk is None:
            self._lk = api.LiveKitAPI(os.environ.get("LIVEKIT_URL", "http://127.0.0.1:7880"), self.key, self.secret)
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


class _Seen:
    """What the watcher remembers about one call. Memory only: after a restart the timers start again."""

    def __init__(self, call):
        self.agent_seen, self.caller_seen = call["agent_seen"], call["caller_seen"]
        self.agent_missing = self.caller_missing = None  # clock reading when the absence was first seen
        self.awaiting = False  # a redispatch was sent; give the new agent join_timeout to arrive
        self.failed = 0  # redispatches whose dispatch failed; they count toward the limit


class AgentWatcher:
    def __init__(self, app_state, lister: RoomLister, redispatch: Callable[[str, bool], bool], end_call: Callable[[str, str], None],
                 *, clock=time.monotonic, interval=2.0, gone_grace=4.0, join_timeout=10.0, caller_gone_grace=15.0, limit=2):
        self.state, self.lister, self.redispatch, self.end_call = app_state, lister, redispatch, end_call
        self.clock, self.interval, self.gone_grace, self.join_timeout = clock, interval, gone_grace, join_timeout
        self.caller_gone_grace, self.limit = caller_gone_grace, limit
        self._seen: dict[str, _Seen] = {}

    async def tick(self) -> None:
        with self.state.lock:
            live = [c for c in list(self.state.calls.values()) if c["state"] != "ended"]
        self._seen = {c["id"]: self._seen.get(c["id"]) or _Seen(c) for c in live}
        for call in live:
            try:
                parts = await self.lister.list(call["room"])
            except Exception:
                return  # fail closed: never act on a listing that did not happen
            await self._check(call, self._seen[call["id"]], parts)

    async def _check(self, call, s: _Seen, parts: list[Participant]) -> None:
        now = self.clock()
        caller = any(p.identity == f"caller-{call['id']}" for p in parts)
        agent = any(p.is_agent for p in parts)
        if agent:
            s.agent_seen, s.agent_missing, s.awaiting = True, None, False
        if caller:
            s.caller_seen, s.caller_missing = True, None
        if s.caller_seen and not caller:
            s.caller_missing = now if s.caller_missing is None else s.caller_missing
            if now - s.caller_missing >= self.caller_gone_grace:
                await asyncio.to_thread(self.end_call, call["id"], "caller left")
            return
        if not caller or agent:  # a caller never seen is left alone
            return
        s.agent_missing = now if s.agent_missing is None else s.agent_missing
        if now - s.agent_missing < (self.join_timeout if s.awaiting or not s.agent_seen else self.gone_grace):
            return
        if call["dispatches"] - 1 + s.failed >= self.limit:
            await asyncio.to_thread(self.end_call, call["id"], "no agent")
            return
        # the window restarts before the thread runs, so a second tick (or the next one) cannot dispatch again meanwhile
        s.agent_missing, s.awaiting = now, True
        if not await asyncio.to_thread(self.redispatch, call["id"], s.agent_seen):
            s.failed += 1

    async def run(self) -> None:
        while True:
            try:
                await self.tick()
            except Exception:
                pass  # one bad tick must not stop the watch; CancelledError is not an Exception and still ends it
            await asyncio.sleep(self.interval)
