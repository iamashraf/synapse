"""Supervisor listen-in and whisper: who may monitor which call, and the LiveKit tokens for it. Fail closed: any doubt refuses.

Listen: a hidden, subscribe-only token for the call room. Whisper: that, plus a publish-only token for the aside room, which the
caller and the AI hold no token for, so the routing is the tokens' and not the supervisor client's. A token is never stored or logged.

A token only limits joining, so every monitor is also a lease: it ends (the participant is removed from LiveKit) on stop, when the
call ends, or when the console stops renewing it (a closed browser, a supervisor whose role was removed). A removal that fails is never
forgotten: the entry stays, stops renewing and is retried with a backoff; LiveKit calls never run under the lock.

Removing a participant once is not enough: LiveKit lets the same client rejoin with the join token (about 2 minutes) and with the
reconnect token it was handed (about 12 minutes). So every call that has had a monitor is watched: the sweep lists the participants of
its rooms every POLL seconds and removes any monitor-* identity that is not a live registered monitor, until WATCH seconds after the
last monitor left. Residual: a rejoined listener can hear audio until the next poll (at most POLL seconds). A failed list or removal
keeps the watch going. Identities carry a counter seeded from the clock, so a restart cannot reuse an identity the watch distrusts.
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
WATCH = 1000  # seconds a call stays watched after its last monitor left: longer than the reconnect-token chain (about 12.1 min, measured live)
POLL = 5  # seconds between looks at a watched call's rooms
MAX_WATCH = 200  # calls watched at once; more is refused, so the work per pass is bounded
BUDGET = 4  # removal attempts per sweep pass: a LiveKit outage cannot hold a pass for long
POLL_BUDGET = 10  # watched calls looked at per sweep pass


class Denied(Exception):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


class Monitors:
    def __init__(self, key, secret, clock, *, revoke, ended, list_room=lambda room: [], recent=lambda: [], note=lambda call_id, reason: None):
        """revoke(room, identity) removes a participant (raises when it cannot); list_room(room) -> identities (raises when it cannot);
        ended(call_id) -> bool; recent() -> the calls that may hold a monitor from before a restart; note(call_id, reason) audits."""
        self.key, self.secret, self.clock = key, secret, clock
        self.revoke_one, self.list_room, self.ended, self.recent, self.note = revoke, list_room, ended, recent, note
        self.lock = threading.Lock()  # guards the dicts only: no LiveKit call is made while it is held
        self.sweeping = threading.Lock()
        self.open: dict[str, dict[str, dict]] = {}  # call id -> staff id -> {mode, since, n, agent, expires, stopping, fails, retry}
        self.pending: list[dict] = []  # removals still owed: {call, ident, mode, retry, fails}
        self.watch: dict[str, dict] = {}  # call id -> {until, next, ok}: rooms looked at for strays
        self.hits: dict[str, deque] = {}
        self.taken: dict[tuple[str, str], float] = {}  # (call id, staff) -> until: a monitor ended by its own take-over; that page's late renew is ok
        self.seq = int(clock() * 1000)
        self.booted = False  # the first sweep watches the calls that may hold a monitor from before this process started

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

    def _watching(self, call_id, now):
        """(under the lock) the call's rooms are watched from now until WATCH seconds after this moment, at least."""
        w = self.watch.setdefault(call_id, {"until": 0, "next": now, "ok": True})
        w["until"] = max(w["until"], now + WATCH)

    def _owe(self, call_id, staff, e, now):
        """(under the lock) a removal is owed for this entry: tried at the next sweep (start keeps the call watched)."""
        self.pending.append({"call": call_id, "ident": self._ident(staff, e), "mode": e["mode"], "retry": now, "fails": 0})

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
            stuck = sum(1 for p in self.pending if p["call"] == call_id and p["fails"] > 0)  # still in the room: LiveKit would not remove them
            live = len(mine) + stuck
            if live >= MAX_MONITORS and (old is None or stuck):  # a replacement is fine unless removals are already failing here
                raise Denied("monitor_busy")
            if call_id not in self.open and len(self.open) >= MAX_CALLS:
                raise Denied("monitor_busy")
            if len(self.pending) >= MAX_PENDING or (call_id not in self.watch and sum(1 for w in self.watch.values() if not w.get("boot")) >= MAX_WATCH):
                raise Denied("unavailable")
            if old is not None:  # a new start replaces the old session, which is removed
                self._owe(call_id, staff, old, now)
            q.append(now)
            self.seq += 1
            n = self.seq
            self.open.setdefault(call_id, {})[staff] = {"mode": mode, "since": now, "n": n, "agent": human, "expires": now + LEASE,
                                                        "stopping": False, "fails": 0, "retry": now}
            self._watching(call_id, now)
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
            if e is None and self.taken.get((call_id, staff), 0) > self.clock():
                return True  # the supervisor now holds the call: answered ok, and nothing is extended or made again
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
        except Exception as e:  # fail closed: a call that cannot be read is treated as over
            log.warning("call %s: monitor: call unreadable, treated as over: %s", call_id, type(e).__name__)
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

    def taken_over(self, call_id, staff) -> bool:
        """The supervisor took this call over: their monitor identity leaves now, so a barge or whisper publisher is not left in
        the room next to their desk identity. The slot frees at once and the watch stays (a rejoin is a stray). A removal that
        fails is owed to the sweep. Their page's later stop finds nothing and a late renew is answered ok for a lease."""
        with self.lock:
            now = self.clock()
            for k in [k for k, until in self.taken.items() if until <= now]:
                del self.taken[k]
            e = self.open.get(call_id, {}).get(staff)
            if e is None:
                return False
            self._forget(call_id, staff, e)
            self.taken[(call_id, staff)] = now + LEASE
        if not self._try(call_id, self._ident(staff, e), e["mode"]):
            with self.lock:
                self._owe(call_id, staff, e, self.clock())
        return True

    def _forget(self, call_id, staff, e):
        """(under the lock) the entry is gone and was removed; the call stays watched for a rejoin."""
        mine = self.open.get(call_id, {})
        if mine.get(staff) is e:
            del mine[staff]
        if not mine:
            self.open.pop(call_id, None)
        self._watching(call_id, self.clock())

    def _boot(self, now):
        """After a restart the registry is empty, so every monitor-* identity found in a recent call's rooms is a stray and is removed:
        a pre-restart token can rejoin for minutes and a monitor live at the restart must not be orphaned. A supervisor just starts again.
        Retried on every pass until the call list can be read."""
        try:
            calls = list(self.recent())
        except Exception as exc:
            log.error("monitor boot watch failed: %s", type(exc).__name__)
            return
        with self.lock:
            for c in calls:
                fresh = c not in self.watch
                self._watching(c, now)
                if fresh:
                    self.watch[c]["boot"] = True  # these do not count against the cap on new monitors
        self.booted = True

    def _allowed(self, call_id, now):
        """(under the lock) the identities that may be in the call room and in the aside room right now."""
        live = [(s, e) for s, e in self.open.get(call_id, {}).items() if not e["stopping"] and e["expires"] > now]
        return {self._ident(s, e) for s, e in live}, {self._ident(s, e) for s, e in live if e["mode"] == "whisper"}

    def _enforce(self, call_id, now) -> bool:
        """Look at the call's rooms and remove every monitor identity that is not a live registered one. False if anything failed."""
        ok = True
        for which, room in enumerate((f"call-{call_id}", f"call-{call_id}-aside")):
            try:
                names = self.list_room(room)
            except Exception as exc:
                log.error("monitor room list failed: %s", type(exc).__name__)
                ok = False
                continue
            for name in names:
                if not name.startswith(MONITOR_PREFIX):
                    continue
                with self.lock:  # asked again just before removing: a monitor started since the list was taken is not a stray
                    if name in self._allowed(call_id, self.clock())[which]:
                        continue
                try:
                    self.revoke_one(room, name)
                except Exception as exc:
                    log.error("monitor removal failed: %s", type(exc).__name__)
                    ok = False
        return ok

    def sweep(self):
        """Remove what lapsed, ended or is stopping, then look at the watched rooms for strays. A failure keeps the work with a backoff;
        one entry cannot block another; at most BUDGET LiveKit attempts a pass."""
        if not self.sweeping.acquire(False):
            return
        try:
            now, tries = self.clock(), 0
            if not self.booted:
                self._boot(now)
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
            with self.lock:
                look = sorted((w["next"], c) for c, w in self.watch.items() if w["next"] <= now)
            for _, c in look[:POLL_BUDGET]:
                ok = self._enforce(c, now)
                with self.lock:
                    w = self.watch.get(c)
                    if w is None:
                        continue
                    w["ok"], w["next"] = ok, now + POLL
                    if ok and now >= w["until"] and not self.open.get(c) and not any(p["call"] == c for p in self.pending):
                        del self.watch[c]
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
