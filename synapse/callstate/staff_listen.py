"""Supervisor listen-in and whisper: who may monitor which call, and the LiveKit tokens for it. Fail closed: any doubt refuses.

Listen: a hidden, subscribe-only token for the call room. Whisper: that, plus a publish-only token for the aside room, which the
caller and the AI hold no token for, so the routing is the tokens' and not the supervisor client's. A token is never stored or logged.

A token only limits joining, so every monitor is also a lease: it ends (the participant is removed from LiveKit) on stop, when the
call ends, or when the console stops renewing it (a closed browser, a supervisor whose role was removed). A removal that fails is never
forgotten: the entry stays, stops renewing and is retried with a backoff; LiveKit calls never run under the lock.
"""
import logging
import threading
from collections import deque

from synapse.livekit_grants import MONITOR_PREFIX, monitor_tokens

log = logging.getLogger(__name__)
MAX_MONITORS = 2
MAX_CALLS = 500  # calls with a monitor at once; more is refused, so the registry stays bounded
MAX_STAFF = 1000
MAX_PENDING = 2000
START_LIMIT, START_WINDOW = 6, 60  # starts per supervisor per window
LEASE = 90  # seconds a monitor lives without a renewal
TOMBSTONE = 65  # a token minted just before a stop can still join for 60 s: remove again after that
LATER = (TOMBSTONE, 660)  # and again after LiveKit's longer-lived reconnect token (not verified live: see the report)
BUDGET = 4  # removal attempts per sweep pass: a LiveKit outage cannot hold a pass for long


class Denied(Exception):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


class Monitors:
    def __init__(self, key, secret, clock, *, revoke, ended, note=lambda call_id, reason: None):
        """revoke(room, identity) removes a participant (raises when it cannot); ended(call_id) -> bool; note(call_id, reason) audits."""
        self.key, self.secret, self.clock = key, secret, clock
        self.revoke_one, self.ended, self.note = revoke, ended, note
        self.lock = threading.Lock()  # guards the dicts only: no LiveKit call is made while it is held
        self.sweeping = threading.Lock()
        self.open: dict[str, dict[str, dict]] = {}  # call id -> staff id -> {mode, since, n, agent, expires, stopping, fails, retry}
        self.pending: list[dict] = []  # removals still owed: {call, ident, mode, retry, fails, later}
        self.hits: dict[str, deque] = {}
        self.seq = 0

    def _try(self, call_id, ident, mode) -> bool:
        ok = True
        for room in (f"call-{call_id}", f"call-{call_id}-aside") if mode == "whisper" else (f"call-{call_id}",):
            try:
                self.revoke_one(room, ident)  # each room is tried: a failure in one must not leave the publisher in the other
            except Exception as exc:
                log.error("monitor removal failed: %s", type(exc).__name__)
                ok = False
        return ok

    @staticmethod
    def _ident(staff, e):
        return f"{MONITOR_PREFIX}{staff}-{e['n']}"

    def _owe(self, call_id, staff, e, now, later=LATER):
        """(under the lock) a removal is owed for this entry: tried at the next sweep, repeated after the token lifetimes."""
        self.pending.append({"call": call_id, "ident": self._ident(staff, e), "mode": e["mode"], "retry": now, "fails": 0, "later": list(later), "done": False})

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
        with self.lock:  # the checks and the registration are one step: concurrent starts cannot both pass a cap or orphan a session
            now = self.clock()
            for c, m in list(self.open.items()):  # lapsed monitors free their slots now; their removal is owed
                for s, e in list(m.items()):
                    if e["expires"] <= now and not e["stopping"]:
                        del m[s]
                        self._owe(c, s, e, now)
                if not m:
                    del self.open[c]
            if staff not in self.hits and len(self.hits) >= MAX_STAFF:
                raise Denied("rate_limited")
            q = self.hits.setdefault(staff, deque())
            while q and q[0] <= now - START_WINDOW:
                q.popleft()
            if len(q) >= START_LIMIT:
                raise Denied("rate_limited")
            mine = self.open.get(call_id, {})
            old = mine.get(staff)
            stuck = sum(1 for p in self.pending if p["call"] == call_id and not p["done"] and p["fails"] > 0)  # still in the room: LiveKit would not remove them
            live = len(mine) + stuck
            if live >= MAX_MONITORS and (old is None or stuck):  # a replacement is fine unless removals are already failing here
                raise Denied("monitor_busy")
            if call_id not in self.open and len(self.open) >= MAX_CALLS:
                raise Denied("monitor_busy")
            if len(self.pending) >= MAX_PENDING:
                raise Denied("unavailable")
            if old is not None:  # a new start replaces the old session, which is removed
                self._owe(call_id, staff, old, now)
            q.append(now)
            self.seq += 1
            n = self.seq
            self.open.setdefault(call_id, {})[staff] = {"mode": mode, "since": now, "n": n, "agent": human, "expires": now + LEASE,
                                                        "stopping": False, "fails": 0, "retry": now}
        try:
            return {"mode": mode, "tokens": monitor_tokens(self.key, self.secret, call_id, staff, n, mode)}
        except ValueError:
            with self.lock:
                self.open.get(call_id, {}).pop(staff, None)
            raise Denied("bad_request") from None

    def renew(self, call_id, staff, *, role):
        """Extend a live monitor's lease. Gone, expired, stopping or on an ended call: refused."""
        if role != "supervisor":
            raise Denied("forbidden")
        over = self._ended(call_id)  # outside the lock: it reads the call
        with self.lock:
            e = self.open.get(call_id, {}).get(staff)
            if e is None or e["stopping"] or e["expires"] <= self.clock():
                raise Denied("not_monitorable")
            if over:  # the sweep removes it; it is never extended
                e["stopping"] = True
                raise Denied("not_monitorable")
            e["expires"] = self.clock() + LEASE
        return True

    def _ended(self, call_id) -> bool:
        try:
            return bool(self.ended(call_id))
        except Exception:  # fail closed: a call that cannot be read is treated as over
            return True

    def stop(self, call_id, staff) -> bool:
        """End the monitor and remove it from LiveKit. Denied("unavailable") when LiveKit cannot be told: the entry stays, stops
        renewing, and the sweep retries."""
        with self.lock:
            e = self.open.get(call_id, {}).get(staff)
            if e is None:
                return False
            e["stopping"] = True
        if not self._try(call_id, self._ident(staff, e), e["mode"]):
            with self.lock:
                e["retry"] = self.clock()
            raise Denied("unavailable")
        with self.lock:
            self._forget(call_id, staff, e)
        return True

    def _forget(self, call_id, staff, e):
        """(under the lock) the entry is gone and was removed: only the repeat removals for late-joining tokens remain."""
        mine = self.open.get(call_id, {})
        if mine.get(staff) is e:
            del mine[staff]
        if not mine:
            self.open.pop(call_id, None)
        now = self.clock()
        later = list(LATER)
        self.pending.append({"call": call_id, "ident": self._ident(staff, e), "mode": e["mode"], "retry": now + later.pop(0), "fails": 0, "later": later, "done": True})

    def sweep(self):
        """Remove what lapsed, ended or is stopping, and the repeat removals that are due. A failure keeps the work with a backoff;
        one entry cannot block another; at most BUDGET LiveKit attempts a pass."""
        if not self.sweeping.acquire(False):
            return
        try:
            now, tries = self.clock(), 0
            with self.lock:
                todo = [(c, s, e) for c, m in self.open.items() for s, e in m.items()]
            for c, s, e in todo:
                if tries >= BUDGET:
                    break
                if e["retry"] > now:
                    continue
                lapsed = e["expires"] <= now or self._ended(c)
                if not (lapsed or e["stopping"]):
                    continue
                tries += 1
                if self._try(c, self._ident(s, e), e["mode"]):
                    with self.lock:
                        self._forget(c, s, e)
                    if lapsed and not e["stopping"]:
                        try:
                            self.note(c, "monitor stopped")
                        except Exception as exc:
                            log.error("monitor audit failed: %s", type(exc).__name__)
                else:
                    with self.lock:
                        e["fails"] += 1
                        e["retry"] = now + min(2 ** e["fails"], 30)
            with self.lock:
                due = [p for p in self.pending if p["retry"] <= now]
            for p in due:
                if tries >= BUDGET:
                    break
                tries += 1
                ok = self._try(p["call"], p["ident"], p["mode"])
                with self.lock:
                    self.pending.remove(p)
                    if not ok:
                        p["fails"] += 1
                        p["retry"] = now + min(2 ** p["fails"], 30)
                        self.pending.append(p)
                    else:
                        p["done"] = True
                    if ok and p["later"]:
                        p["retry"], p["fails"] = now + p["later"].pop(0), 0
                        self.pending.append(p)
            with self.lock:
                for staff in [k for k, q in self.hits.items() if not q or q[-1] <= now - START_WINDOW]:
                    del self.hits[staff]
        finally:
            self.sweeping.release()

    def whisper_open(self, call_id, agent) -> bool:
        """A whisper was opened toward this very person, has not lapsed and is not being stopped: a later agent on the same call does not inherit it."""
        with self.lock:
            now = self.clock()
            return any(m["mode"] == "whisper" and m["agent"] == agent and m["expires"] > now and not m["stopping"]
                       for m in self.open.get(call_id, {}).values())
