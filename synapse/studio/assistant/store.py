"""Assistant sessions, messages and proposals, kept in the studio database. Message text lives only here and is
deleted after 30 days."""
import json
import secrets
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import Literal

from synapse.studio.blocks.common import canonical_json
from synapse.studio.store import MAX_BODY_BYTES, MAX_PAGE, Page, Store, StoreError

MAX_OPEN = 3
RETENTION_DAYS = 30
DEFAULT_PENDING_MAX = timedelta(minutes=10)  # an unanswered admin message older than this no longer holds the session
DEFAULT_IDLE = timedelta(hours=8)  # an open session with no message or model call for this long expires
_PURGED_KEY = "assistant_purged_at"
_COLS = "id, user, role, status, turns, tokens, created_at, last_at"


@dataclass(frozen=True)
class Session:
    id: str
    user: str
    role: str
    status: str  # open, or ended_misuse, limit, expired, closed
    turns: int
    tokens: int
    created_at: str
    last_at: str


class AssistantStore:
    def __init__(self, store: Store, *, clock: Callable[[], datetime] | None = None, idle: timedelta = DEFAULT_IDLE,
                 pending_max: timedelta = DEFAULT_PENDING_MAX):
        self._s, self._idle, self._pending_max = store, idle, pending_max
        self._clock = clock or store._clock
        self.purge_if_due(now=self._clock())

    def _now(self) -> str:
        return self._clock().isoformat()

    def _expire_idle(self) -> None:
        cut = (self._clock() - self._idle).isoformat()
        with self._s._lock:
            self._s._db.execute("UPDATE assistant_sessions SET status='expired' WHERE status='open' AND last_at < ?", (cut,))

    def create_session(self, user: str, role: str) -> Session:
        def go() -> Session:
            self._expire_idle()
            n = self._s._db.execute("SELECT count(*) FROM assistant_sessions WHERE user=? AND status='open'",
                                    (user,)).fetchone()[0]
            if n >= MAX_OPEN:
                raise StoreError("limit", "open sessions")
            sid, now = "s" + secrets.token_hex(8), self._now()  # a leading letter keeps the id out of the audit digit scan
            self._s._db.execute(f"INSERT INTO assistant_sessions ({_COLS}, misuse) VALUES (?,?,?,'open',0,0,?,?,0)",
                                (sid, user, role, now, now))
            return self._get(sid)

        return self._s._write(go)

    def _get(self, sid: str) -> Session | None:
        """A read writes nothing: an open session idle past the limit is shown as expired (create and close write it)."""
        with self._s._lock:
            r = self._s._db.execute(f"SELECT {_COLS} FROM assistant_sessions WHERE id=?", (sid,)).fetchone()
        if r is None:
            return None
        s = Session(*r)
        return replace(s, status="expired") if s.status == "open" and s.last_at < (self._clock() - self._idle).isoformat() else s

    def peek(self, sid: str) -> Session | None:
        """Read only, for an event feed that asks every second: an idle session reads as expired, and nothing is written."""
        with self._s._lock:
            r = self._s._db.execute(f"SELECT {_COLS} FROM assistant_sessions WHERE id=?", (sid,)).fetchone()
        if r is None:
            return None
        s = Session(*r)
        return replace(s, status="expired") if s.status == "open" and s.last_at < (self._clock() - self._idle).isoformat() else s

    def get_session(self, sid: str, *, user: str) -> Session | None:
        s = self._get(sid)
        return s if s and s.user == user else None  # another user's session looks like a missing one

    def add_message(self, sid: str, role: Literal["admin", "assistant", "tool"], payload: dict) -> int:
        text = canonical_json(payload)
        if len(text) > MAX_BODY_BYTES:
            raise StoreError("limit", "message over 64 KiB")

        def go() -> int:
            if self._get(sid) is None:
                raise StoreError("not_found", "session")
            cur = self._s._db.execute("INSERT INTO assistant_messages (session, role, payload, at) VALUES (?,?,?,?)",
                                      (sid, role, text.decode(), self._now()))
            self._s._db.execute("UPDATE assistant_sessions SET last_at=? WHERE id=?", (self._now(), sid))
            return cur.lastrowid

        return self._s._write(go)

    def messages(self, sid: str, *, after: int = 0, limit: int = 100, newest: bool = False) -> Page:
        """Dicts of id, role, payload, at. `next` is the last id, to pass as `after`. `newest` is the last `limit` rows, in order."""
        limit = max(1, min(MAX_PAGE, limit))
        with self._s._lock:
            if newest:
                rows = self._s._db.execute("SELECT id, role, payload, at FROM assistant_messages WHERE session=? "
                                           "ORDER BY id DESC LIMIT ?", (sid, limit)).fetchall()[::-1]
            else:
                rows = self._s._db.execute("SELECT id, role, payload, at FROM assistant_messages WHERE session=? AND id>? "
                                           "ORDER BY id LIMIT ?", (sid, after, limit + 1)).fetchall()
        items = tuple({"id": r[0], "role": r[1], "payload": json.loads(r[2]), "at": r[3]} for r in rows[:limit])
        return Page(items, str(items[-1]["id"]) if len(rows) > limit else None)

    def chat_messages(self, sid: str) -> list[dict]:
        """Every admin and assistant row of the session, in id order, as id, role, payload. Tool rows never: the 40-turn cap bounds it."""
        with self._s._lock:
            rows = self._s._db.execute("SELECT id, role, payload FROM assistant_messages WHERE session=? AND role IN ('admin', 'assistant') "
                                       "ORDER BY id", (sid,)).fetchall()
        return [{"id": r[0], "role": r[1], "payload": json.loads(r[2])} for r in rows]

    def compacted_through(self, sid: str) -> int:
        """The id of the last message the sticky compaction left out of the history; 0 when none."""
        with self._s._lock:
            r = self._s._db.execute("SELECT compacted_through FROM assistant_sessions WHERE id=?", (sid,)).fetchone()
        return r[0] if r else 0

    def set_compacted_through(self, sid: str, mid: int) -> None:
        """Only forward: a lapsed job that computes a smaller cut cannot move it back."""
        with self._s._lock:
            self._s._db.execute("UPDATE assistant_sessions SET compacted_through=? WHERE id=? AND compacted_through<?", (mid, sid, mid))

    def question_open(self, sid: str) -> bool:
        """The last assistant message asked the admin a question and no proposal was staged after it."""
        with self._s._lock:
            last = self._s._db.execute("SELECT id, payload FROM assistant_messages WHERE session=? AND role='assistant' "
                                       "ORDER BY id DESC LIMIT 1", (sid,)).fetchone()
            if last is None or not json.loads(last[1]).get("question"):
                return False
            return self._s._db.execute("SELECT 1 FROM assistant_messages WHERE session=? AND id>? AND role='tool' AND "
                                       "json_extract(payload, '$.staged') LIMIT 1", (sid, last[0])).fetchone() is None

    def session(self, sid: str) -> Session | None:
        """Any session, for the worker that holds the job; routes use get_session."""
        return self._get(sid)

    def _day_key(self, user: str) -> str:
        return f"assistant_day:{user}:{self._clock().date().isoformat()}"

    def daily_tokens(self, user: str) -> int:
        return int(self._s.meta_get(self._day_key(user)) or 0)

    def has_pending_turn(self, sid: str) -> bool:
        """True while the last admin or assistant message is the admin's: a turn is queued or running, nothing answered yet."""
        with self._s._lock:
            r = self._s._db.execute("SELECT role, at FROM assistant_messages WHERE session=? AND role IN ('admin', 'assistant') "
                                    "ORDER BY id DESC LIMIT 1", (sid,)).fetchone()
        # a worker that died leaves the last message the admin's: after pending_max it stops counting
        return bool(r and r[0] == "admin" and self._clock() - datetime.fromisoformat(r[1]) < self._pending_max)

    def add_admin_message_unless_pending(self, sid: str, payload: dict) -> int | None:
        """The pending check and the insert in one transaction: of two concurrent posts, one stores and one gets None."""
        def go() -> int | None:
            return None if self.has_pending_turn(sid) else self.add_message(sid, "admin", payload)

        return self._s.transaction(go)

    def add_usage(self, sid: str, tokens: int, turns: int = 1) -> Session:
        with self._s._lock:
            self._s._db.execute("UPDATE assistant_sessions SET tokens=tokens+?, turns=turns+?, last_at=? WHERE id=?",
                                (tokens, turns, self._now(), sid))
            s = self._get(sid)
            self._s.meta_add(self._day_key(s.user), tokens)
        return s

    def beat(self) -> None:
        """The worker's heartbeat; the studio service reads its age."""
        self._s.meta_set("assistant_heartbeat", self._now())
        self.purge_if_due(now=self._clock())  # a service that runs for months still keeps the 30 day limit

    def heartbeat_age(self, now: datetime) -> float | None:
        last = self._s.meta_get("assistant_heartbeat")
        return None if last is None else (now - datetime.fromisoformat(last)).total_seconds()

    def close(self, sid: str) -> Session:
        """The admin ends an open session; a session that already ended keeps its status (misuse, caps, expiry)."""
        self._expire_idle()
        with self._s._lock:
            self._s._db.execute("UPDATE assistant_sessions SET status='closed' WHERE id=? AND status='open'", (sid,))
        return self._get(sid)

    def set_status(self, sid: str, status: str) -> Session:
        self._expire_idle()
        with self._s._lock:
            self._s._db.execute("UPDATE assistant_sessions SET status=? WHERE id=? AND status='open'", (status, sid))
        return self._get(sid)

    def add_misuse(self, sid: str) -> int:
        """Count one off-list attempt; returns the session's total."""
        with self._s._lock:
            self._s._db.execute("UPDATE assistant_sessions SET misuse=misuse+1 WHERE id=?", (sid,))
            return self._s._db.execute("SELECT misuse FROM assistant_sessions WHERE id=?", (sid,)).fetchone()[0]

    def purge(self, *, older_than_days: int = RETENTION_DAYS, now: datetime) -> int:
        """Delete sessions (and their messages and proposals) last active before the cutoff; returns the session count."""
        cut = (now - timedelta(days=older_than_days)).isoformat()

        def go() -> int:
            db = self._s._db
            old = "(SELECT id FROM assistant_sessions WHERE last_at < ?)"
            db.execute(f"DELETE FROM assistant_messages WHERE session IN {old}", (cut,))
            db.execute(f"DELETE FROM assistant_proposals WHERE session IN {old}", (cut,))
            db.execute(f"DELETE FROM assistant_gate_requests WHERE session IN {old}", (cut,))
            db.execute("DELETE FROM meta WHERE key LIKE 'assistant_day:%' AND substr(key, -10) < ?", (cut[:10],))  # one key a day per admin
            return db.execute("DELETE FROM assistant_sessions WHERE last_at < ?", (cut,)).rowcount

        return self._s._write(go)

    def purge_if_due(self, *, now: datetime) -> int:
        """Purge at most once a day; the caller (the worker loop) calls this on every tick."""
        last = self._s.meta_get(_PURGED_KEY)
        if last and now - datetime.fromisoformat(last) < timedelta(days=1):
            return 0
        n = self.purge(now=now)
        self._s.meta_set(_PURGED_KEY, now.isoformat())
        return n
