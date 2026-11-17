"""Supervisor listen-in and whisper: who may monitor which call, and the LiveKit tokens for it. Fail closed: any doubt refuses.

Listen: a hidden, subscribe-only token for the call room. Whisper: that, plus a publish-only token for the aside room, which the
caller and the AI hold no token for, so the routing is the tokens' and not the supervisor client's. A token is never stored or logged.

A token only limits joining, so every monitor is also a lease: it ends (the participant is removed from LiveKit) on stop, when the
call ends, or when the console stops renewing it (a closed browser, a supervisor whose role was removed).
"""
import logging
import threading
from collections import deque

from synapse.livekit_grants import MONITOR_PREFIX, monitor_tokens

log = logging.getLogger(__name__)
MAX_MONITORS = 2
MAX_CALLS = 500  # calls with a monitor at once; more is refused, so the registry stays bounded
MAX_STAFF = 1000
START_LIMIT, START_WINDOW = 6, 60  # starts per supervisor per window
LEASE = 90  # seconds a monitor lives without a renewal
TOMBSTONE = 65  # a token minted just before a stop can still join for 60 s: remove again after that


class Denied(Exception):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


class Monitors:
    def __init__(self, key, secret, clock, *, revoke, ended, note=lambda call_id, reason: None):
        """revoke(room, identity) removes a participant (raises when it cannot); ended(call_id) -> bool; note(call_id, reason) audits."""
        self.key, self.secret, self.clock = key, secret, clock
        self.revoke_one, self.ended, self.note = revoke, ended, note
        self.lock = threading.Lock()
        self.open: dict[str, dict[str, dict]] = {}  # call id -> staff id -> {mode, since, n, agent, expires}
        self.tombs: deque = deque(maxlen=1000)  # (call id, identity, mode, remove after)
        self.hits: dict[str, deque] = {}
        self.seq = 0

    def _identity(self, staff, e):
        return f"{MONITOR_PREFIX}{staff}-{e['n']}"

    def _remove(self, call_id, identity, mode):
        self.revoke_one(f"call-{call_id}", identity)
        if mode == "whisper":
            self.revoke_one(f"call-{call_id}-aside", identity)

    def _drop(self, call_id, staff, e, strict):
        """Remove the participant, then forget the entry. On a removal failure the entry stays (a sweep retries) and strict raises."""
        ident = self._identity(staff, e)
        try:
            self._remove(call_id, ident, e["mode"])
        except Exception as exc:
            log.error("monitor removal failed: %s", type(exc).__name__)
            if strict:
                raise Denied("unavailable") from None
            return False
        with self.lock:
            mine = self.open.get(call_id, {})
            if mine.get(staff) is e:
                del mine[staff]
            if not mine:
                self.open.pop(call_id, None)
            self.tombs.append((call_id, ident, e["mode"], self.clock() + TOMBSTONE))
        return True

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
        self.sweep()
        with self.lock:
            now = self.clock()
            if staff not in self.hits and len(self.hits) >= MAX_STAFF:
                raise Denied("rate_limited")
            q = self.hits.setdefault(staff, deque())
            while q and q[0] <= now - START_WINDOW:
                q.popleft()
            if len(q) >= START_LIMIT:
                raise Denied("rate_limited")
            mine = self.open.get(call_id, {})
            if staff not in mine and len(mine) >= MAX_MONITORS:
                raise Denied("monitor_busy")
            if call_id not in self.open and len(self.open) >= MAX_CALLS:
                raise Denied("monitor_busy")
            old = mine.get(staff)
        if old is not None:
            self._drop(call_id, staff, old, strict=True)  # a new start replaces the old session: that one is removed first
        with self.lock:
            self.hits[staff].append(now)
            self.seq += 1
            n = self.seq
            self.open.setdefault(call_id, {})[staff] = {"mode": mode, "since": now, "n": n, "agent": human, "expires": now + LEASE}
        try:
            return {"mode": mode, "tokens": monitor_tokens(self.key, self.secret, call_id, staff, n, mode)}
        except ValueError:
            with self.lock:
                self.open.get(call_id, {}).pop(staff, None)
            raise Denied("bad_request") from None

    def renew(self, call_id, staff, *, role):
        """Extend a live monitor's lease. Gone, expired or on an ended call: refused, and the participant removed."""
        if role != "supervisor":
            raise Denied("forbidden")
        with self.lock:
            e = self.open.get(call_id, {}).get(staff)
        if e is None or e["expires"] <= self.clock():
            raise Denied("not_monitorable")
        if self.ended(call_id):
            self._drop(call_id, staff, e, strict=False)
            raise Denied("not_monitorable")
        with self.lock:
            e["expires"] = self.clock() + LEASE
        return True

    def stop(self, call_id, staff) -> bool:
        """End the monitor and remove it from LiveKit. Denied("unavailable") when LiveKit cannot be told: the entry stays and a sweep retries."""
        with self.lock:
            e = self.open.get(call_id, {}).get(staff)
        if e is None:
            return False
        return self._drop(call_id, staff, e, strict=True)

    def sweep(self):
        """Drop what expired or whose call ended; re-remove after a token's own life has passed. Safe to call often."""
        now = self.clock()
        with self.lock:
            todo = [(c, s, e) for c, m in self.open.items() for s, e in m.items()]
        for c, s, e in todo:
            if e["expires"] <= now or self.ended(c):
                if self._drop(c, s, e, strict=False):
                    self.note(c, "monitor stopped")
        with self.lock:
            due = [t for t in self.tombs if t[3] <= now]
            for t in due:
                self.tombs.remove(t)
            for staff in [s for s, q in self.hits.items() if not q or q[-1] <= now - START_WINDOW]:
                del self.hits[staff]
        for c, ident, mode, _ in due:
            try:
                self._remove(c, ident, mode)
            except Exception as exc:
                log.error("monitor removal failed: %s", type(exc).__name__)

    def whisper_open(self, call_id, agent) -> bool:
        """A whisper was opened toward this very person and has not lapsed: a later agent on the same call does not inherit it."""
        with self.lock:
            now = self.clock()
            return any(m["mode"] == "whisper" and m["agent"] == agent and m["expires"] > now for m in self.open.get(call_id, {}).values())
