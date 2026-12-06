"""Login lockout and device cookies, kept in SQLite so a restart does not reset them.

5 failures inside a 900 s window lock a bucket for 900 s. A bucket is one user on one device (a `syn_dev` cookie
the user earned by signing in) or, for everyone without such a cookie, the user's `anon` bucket. A locked attempt
is not counted and does not extend the lock.
"""
import hashlib
import math
import secrets
import threading
from collections import deque
from pathlib import Path

from .store import tx

LIMIT = 5
WINDOW = 900
LOCK = 900
DEVICE_TTL = 90 * 86400
ANON = "anon"


def _h(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


class Throttle:
    def __init__(self, path: Path, clock):
        self.path, self.clock = path, clock

    def retry_after(self, user: str, dev: str) -> int:
        """Seconds until this bucket allows a try (0 if it does now)."""
        with tx(self.path) as c:
            row = c.execute("SELECT until FROM lockout WHERE user=? AND dev=?", (user, dev)).fetchone()
        return max(math.ceil(row[0] - self.clock()), 0) if row else 0

    def fail(self, user: str, dev: str) -> None:
        now = self.clock()
        with tx(self.path) as c:
            c.execute("DELETE FROM lockout WHERE until < ? AND window_start < ?", (now, now - WINDOW))  # lazy purge
            row = c.execute("SELECT fails, window_start, until FROM lockout WHERE user=? AND dev=?", (user, dev)).fetchone()
            if row and row[2] > now:
                return  # locked: not counted, not extended
            fresh = not row or row[2] > 0 or now - row[1] > WINDOW  # none yet, a lock just ran out, or the window is over
            fails, start = (1, now) if fresh else (row[0] + 1, row[1])
            c.execute("INSERT OR REPLACE INTO lockout VALUES(?,?,?,?,?)",
                      (user, dev, fails, start, now + LOCK if fails >= LIMIT else 0))

    def clear(self, user: str, dev: str) -> bool:
        """After a right password. False, and nothing cleared, when a lock was set meanwhile (a parallel wrong guess)."""
        with tx(self.path) as c:
            if c.execute("SELECT 1 FROM lockout WHERE user=? AND dev=? AND until > ?", (user, dev, self.clock())).fetchone():
                return False
            c.execute("DELETE FROM lockout WHERE user=? AND dev=?", (user, dev))
            return True

    def unlock(self, user_id: int) -> None:
        """Clear every bucket of one user (the `users unlock` command)."""
        with tx(self.path) as c:
            c.execute("DELETE FROM lockout WHERE user IN (?,?)", (str(user_id), "inv:" + str(user_id)))  # sign-in and activation buckets

    # device cookies: only the hash is stored
    def new_device(self, user_id: int, old: str = "") -> str:
        token, now = secrets.token_urlsafe(32), self.clock()
        with tx(self.path) as c:
            c.execute("DELETE FROM devices WHERE created_at < ?", (now - DEVICE_TTL,))
            if old:
                c.execute("DELETE FROM devices WHERE dev_hash=? AND user_id=?", (_h(old), user_id))
            c.execute("INSERT INTO devices VALUES(?,?,?)", (_h(token), user_id, now))
        return token

    def device_bucket(self, user_id: int, token: str) -> str:
        """The bucket name for this device: its hash if the cookie is a live one earned by this user, else anon."""
        if not token:
            return ANON
        with tx(self.path) as c:
            row = c.execute("SELECT 1 FROM devices WHERE dev_hash=? AND user_id=? AND created_at >= ?",
                            (_h(token), user_id, self.clock() - DEVICE_TTL)).fetchone()
        return _h(token) if row else ANON


class RateLimit:
    """At most `limit` hits per `window` seconds per key, in memory (a restart forgets it), at most `cap` keys."""

    def __init__(self, clock, limit: int = 30, window: int = 60, cap: int = 10_000):
        self.clock, self.limit, self.window, self.cap = clock, limit, window, cap
        self._hits: dict[str, deque] = {}
        self._lock = threading.Lock()

    def full(self, key: str) -> bool:
        """True when `allow` would refuse now; spends nothing."""
        now = self.clock()
        with self._lock:
            return len([t for t in self._hits.get(key, ()) if t > now - self.window]) >= self.limit

    def allow(self, key: str) -> bool:
        now = self.clock()
        with self._lock:
            q = self._hits.get(key)
            if q is None:
                if len(self._hits) >= self.cap:
                    self._hits = {k: v for k, v in self._hits.items() if v and v[-1] > now - self.window}
                    while len(self._hits) >= self.cap:  # still full of live keys: the oldest key goes
                        del self._hits[next(iter(self._hits))]
                q = self._hits[key] = deque()
            while q and q[0] <= now - self.window:
                q.popleft()
            if len(q) >= self.limit:
                return False
            q.append(now)
            return True
