"""In-memory customer sessions: cookie id -> one call. Nothing is persisted; a restart ends every session (the page says so)."""
import secrets
from dataclasses import dataclass

from synapse.envcfg import env_setting

IDLE = 15 * 60
ABSOLUTE = 1800
MAX_STREAMS = 2
CREATE_PER_MIN = env_setting("CUSTOMER_SESSIONS_PER_MIN", "6", int, 1)  # raise only for a load test: one address is one client


@dataclass
class Session:
    call_id: str
    keypad: str
    channel: str
    line: str
    created: float
    last_seen: float
    streams: int = 0
    ended: bool = False
    fed: bool = False
    fb_keypad: str = ""  # kept past the end for the one feedback post and the transcript download; the call is over, so it opens nothing else


class Sessions:
    def __init__(self, clock):
        self.clock, self.by_id, self.creates = clock, {}, {}

    def _live(self, s: Session, now: float) -> bool:
        return now - s.last_seen <= IDLE and now - s.created <= ABSOLUTE

    def create(self, **kw) -> tuple[str, Session]:
        now = self.clock()
        for k in [k for k, s in self.by_id.items() if not self._live(s, now)]:
            del self.by_id[k]
        sid = secrets.token_urlsafe(32)
        self.by_id[sid] = s = Session(created=now, last_seen=now, **kw)
        return sid, s

    def get(self, sid: str | None, touch: bool = True) -> Session | None:
        s = self.by_id.get(sid or "")
        if s is None:
            return None
        now = self.clock()
        if not self._live(s, now):
            del self.by_id[sid]
            return None
        if touch:
            s.last_seen = now
        return s

    def drop(self, sid: str | None) -> Session | None:
        return self.by_id.pop(sid or "", None)

    def admit(self, peer: str) -> bool:
        """At most CREATE_PER_MIN new sessions per peer per minute."""
        now = self.clock()
        recent = [t for t in self.creates.get(peer, []) if now - t < 60]
        if len(recent) >= CREATE_PER_MIN:
            self.creates[peer] = recent
            return False
        self.creates[peer] = recent + [now]
        if len(self.creates) > 1000:
            self.creates = {p: v for p, v in self.creates.items() if v and now - v[-1] < 60}
        return True
