"""The job queue (piece 37) of the builder assistant: one job is one turn of one session. A job is queued, claimed by the
worker, and ends in one of the worker's statuses. Every transition writes one audit row in the same transaction as the
change, so no row means no change. A claimed job that is not reported within LEASE is claimed again."""
import secrets
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta

from synapse.audit.row import AuditEvent, SubjectRef
from synapse.studio.store import Store, StoreError

KIND = "assistant_turn"
LEASE = timedelta(seconds=300)  # the turn's wall limit is 120 s; a worker silent for longer has died
FINAL = {"said": "job said", "limit": "job limit", "unavailable": "job unavailable", "ended": "job ended",
         "done": "job done", "abandoned": "job abandoned"}


@dataclass(frozen=True)
class JobRow:
    id: str
    session: str
    message_id: int
    status: str
    attempt: int


class JobStore:
    def __init__(self, store: Store, chain, *, clock: Callable[[], datetime] | None = None):
        self._s, self._chain, self._clock = store, chain, clock or store._clock

    def _row(self, r) -> JobRow | None:
        return JobRow(*r) if r else None

    def _audit(self, reason: str, identity: str) -> None:
        self._chain.write(AuditEvent(kind="system", action="studio.job", decision="ok", rule_id="P-SYS", reason=reason,
                                     subject=SubjectRef(identity=identity, listener="internal")))

    def _get(self, jid: str) -> JobRow | None:
        return self._row(self._s._db.execute(
            "SELECT id, session, message_id, status, attempt FROM studio_jobs WHERE id=?", (jid,)).fetchone())

    def get(self, jid: str) -> JobRow | None:
        with self._s._lock:
            return self._get(jid)

    def enqueue(self, session: str, message_id: int, *, identity: str = "studio") -> str:
        """The job of this admin message; a second call for the same message returns the first job."""
        def go() -> str:
            old = self._s._db.execute("SELECT id FROM studio_jobs WHERE session=? AND message_id=?",
                                      (session, message_id)).fetchone()
            if old:
                return old[0]
            jid, now = "j" + secrets.token_hex(8), self._clock().isoformat()
            self._audit("job queued", identity)
            self._s._db.execute("INSERT INTO studio_jobs (id, session, message_id, kind, status, created_at, updated_at) "
                                "VALUES (?,?,?,?,'queued',?,?)", (jid, session, message_id, KIND, now, now))
            return jid

        return self._s._write(go)

    def running(self, session: str) -> bool:
        with self._s._lock:
            return self._s._db.execute("SELECT 1 FROM studio_jobs WHERE session=? AND status='running'",
                                       (session,)).fetchone() is not None

    def claim(self, kind: str, *, identity: str) -> JobRow | None:
        def go() -> JobRow | None:
            lapsed = (self._clock() - LEASE).isoformat()
            r = self._s._db.execute(
                "SELECT id, status FROM studio_jobs WHERE kind=? AND (status='queued' OR (status='running' AND updated_at < ?)) "
                "ORDER BY created_at, rowid LIMIT 1", (kind, lapsed)).fetchone()
            if r is None:
                return None
            self._audit("job reclaimed" if r[1] == "running" else "job claimed", identity)
            self._s._db.execute("UPDATE studio_jobs SET status='running', attempt=attempt+1, updated_at=? WHERE id=?",
                                (self._clock().isoformat(), r[0]))
            return self._get(r[0])

        return self._s._write(go)

    def report(self, jid: str, status: str, *, identity: str, attempt: int | None = None) -> JobRow:
        if status not in FINAL:
            raise StoreError("bad_request", "status")

        def go() -> JobRow:
            j = self._get(jid)
            if j is None:
                raise StoreError("not_found", "job")
            if j.status != "running":
                raise StoreError("state", "job is not running")
            if attempt is not None and attempt != j.attempt:
                raise StoreError("state", "job was claimed again")  # a lapsed worker's report
            self._audit(FINAL[status], identity)
            self._s._db.execute("UPDATE studio_jobs SET status=?, updated_at=? WHERE id=?",
                                (status, self._clock().isoformat(), jid))
            return self._get(jid)

        return self._s._write(go)
