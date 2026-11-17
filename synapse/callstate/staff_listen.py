"""Supervisor listen-in and whisper: who may monitor which call, and the LiveKit tokens for it. Fail closed: any doubt refuses.

Listen: a hidden, subscribe-only token for the call room. Whisper: that, plus a publish-only token for the aside room, which the
caller and the AI hold no token for, so the routing is the tokens' and not the supervisor client's. A token is never stored or logged.
"""
import threading
from collections import deque

from synapse.livekit_grants import monitor_tokens

MAX_MONITORS = 2
START_LIMIT, START_WINDOW = 6, 60  # starts per supervisor per window


class Denied(Exception):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


class Monitors:
    def __init__(self, key, secret, clock):
        self.key, self.secret, self.clock = key, secret, clock
        self.lock = threading.Lock()
        self.open: dict[str, dict[str, dict]] = {}  # call id -> staff id -> {mode, since, n}
        self.hits: dict[str, deque] = {}
        self.seq = 0

    def start(self, call_id, staff, mode, *, role, live, human):
        """-> {mode, tokens: {room: jwt}}, or Denied(code). `live`: a voice call that has not ended. `human`: the staff id of the person live on it, or None."""
        if role != "supervisor":
            raise Denied("forbidden")
        if mode not in ("listen", "whisper"):  # barge is not built: an unknown mode never falls through to a wider grant
            raise Denied("bad_request")
        if not live:
            raise Denied("not_monitorable")
        if mode == "whisper" and not human:
            raise Denied("no_human_agent")
        with self.lock:
            now = self.clock()
            q = self.hits.setdefault(staff, deque())
            while q and q[0] <= now - START_WINDOW:
                q.popleft()
            if len(q) >= START_LIMIT:
                raise Denied("rate_limited")
            mine = self.open.setdefault(call_id, {})
            if staff not in mine and len(mine) >= MAX_MONITORS:
                raise Denied("monitor_busy")
            q.append(now)
            self.seq += 1
            mine[staff] = {"mode": mode, "since": now, "n": self.seq, "agent": human}
            n = self.seq
        try:
            return {"mode": mode, "tokens": monitor_tokens(self.key, self.secret, call_id, staff, n, mode)}
        except ValueError:
            self.stop(call_id, staff)
            raise Denied("bad_request") from None

    def stop(self, call_id, staff) -> bool:
        with self.lock:
            mine = self.open.get(call_id, {})
            gone = mine.pop(staff, None) is not None
            if not mine:
                self.open.pop(call_id, None)
            return gone

    def whisper_open(self, call_id, agent) -> bool:
        """A whisper was opened toward this very person: a later agent on the same call does not inherit it."""
        with self.lock:
            return any(m["mode"] == "whisper" and m["agent"] == agent for m in self.open.get(call_id, {}).values())
