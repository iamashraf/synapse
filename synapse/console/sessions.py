"""Server-side sessions. The cookie holds a random id; only its SHA-256 is stored."""
import hashlib
import secrets
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

from .store import connect, read, tx

IDLE = 15 * 60
ABSOLUTE = 8 * 3600
MAX_LIVE = 5
TOUCH = 60  # last_seen is written at most this often; PURGE_EVERY bounds how long a dead row stays
PURGE_EVERY = 60


@dataclass(frozen=True)
class Session:
    user_id: int
    csrf: str


def _h(sid: str) -> str:
    return hashlib.sha256(sid.encode()).hexdigest()


class Sessions:
    def __init__(self, path: Path, clock):
        self.path, self.clock = path, clock
        self._purged = 0.0

    def _purge(self, c, now: float) -> None:
        c.execute("DELETE FROM sessions WHERE last_seen < ? OR created_at < ?", (now - IDLE, now - ABSOLUTE))

    def create(self, user_id: int, replace: str | None = None, pwhash: str | None = None) -> tuple[str, str] | None:
        """A new session; with `pwhash`, only while the user is enabled and that is still their password (None otherwise)."""
        sid, csrf, now = secrets.token_urlsafe(32), secrets.token_urlsafe(32), self.clock()
        with tx(self.path) as c:
            if pwhash is not None and not c.execute("SELECT 1 FROM users WHERE id=? AND pwhash=? AND disabled=0",
                                                    (user_id, pwhash)).fetchone():
                return None
            self._purge(c, now)
            if replace:
                c.execute("DELETE FROM sessions WHERE id_hash=?", (_h(replace),))
            c.execute("INSERT INTO sessions VALUES(?,?,?,?,?)", (_h(sid), user_id, csrf, now, now))
            c.execute("DELETE FROM sessions WHERE user_id=? AND id_hash NOT IN "
                      "(SELECT id_hash FROM sessions WHERE user_id=? ORDER BY created_at DESC, rowid DESC LIMIT ?)",
                      (user_id, user_id, MAX_LIVE))
        return sid, csrf

    def lookup(self, sid: str) -> Session | None:
        """A read, so a request never queues on the write lock. It writes only to refresh a last_seen older than TOUCH, or to purge on a timer."""
        if not sid:
            return None
        now = self.clock()
        with read(self.path) as c:
            row = c.execute("SELECT user_id, csrf, last_seen FROM sessions WHERE id_hash=? AND last_seen>=? AND created_at>=?",
                            (_h(sid), now - IDLE, now - ABSOLUTE)).fetchone()
        touch = bool(row) and now - row[2] >= TOUCH
        if now - self._purged >= PURGE_EVERY or touch:
            with tx(self.path) as c:
                if now - self._purged >= PURGE_EVERY:
                    self._purge(c, now)
                    self._purged = now
                if touch:
                    c.execute("UPDATE sessions SET last_seen=? WHERE id_hash=? AND last_seen<?", (now, _h(sid), now))
        return Session(row[0], row[1]) if row else None

    def peek(self, sid: str) -> bool:
        """Is the session still valid? Unlike lookup it does not refresh last_seen, so an open stream cannot keep it alive."""
        now = self.clock()
        with closing(connect(self.path)) as c:  # a plain read: no write lock, so it never queues behind writers
            row = c.execute("SELECT 1 FROM sessions WHERE id_hash=? AND last_seen>=? AND created_at>=?",
                            (_h(sid), now - IDLE, now - ABSOLUTE)).fetchone()
        return row is not None

    def destroy(self, sid: str) -> None:
        with tx(self.path) as c:
            c.execute("DELETE FROM sessions WHERE id_hash=?", (_h(sid),))

    def destroy_user(self, user_id: int) -> None:
        with tx(self.path) as c:
            c.execute("DELETE FROM sessions WHERE user_id=?", (user_id,))
