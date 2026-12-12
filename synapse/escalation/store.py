"""Escalation tables in call-state's SQLite file. Takes a connection; every statement is parameterised."""
import json
import logging
import sqlite3
from collections.abc import Callable, Sequence
from contextlib import contextmanager
from dataclasses import astuple

from synapse.entry_agent import FRONT_DOOR

from synapse.callstate import pgconn
from synapse.callstate.store import DB_ERRORS

from .model import Directive, Escalation, Presence, Queue, Snapshot


class EscalationUnavailable(Exception):
    pass


SKILL_FALLBACK_S = 60  # how long a queued escalation waits for a skilled agent before any agent may take it


def default_queue(qid: str, name: str) -> Queue:
    return Queue(qid, name, (), 0, 20, 180, 30, 120, "always", "UTC", "", 0.0)

log = logging.getLogger(__name__)


def _guard(fn: Callable) -> Callable:
    def wrapped(*a, **kw):
        try:
            return fn(*a, **kw)
        except DB_ERRORS as e:
            raise EscalationUnavailable(type(e).__name__) from None
    return wrapped


def _queue(r) -> Queue:
    return Queue(r[0], r[1], tuple(json.loads(r[2])), r[3], r[4], r[5], r[6], r[7], json.loads(r[8]), r[9], r[10],
                 r[11])


def _esc(r) -> Escalation:
    snap = json.loads(r[19])
    snap["skills"] = tuple(snap["skills"])
    return Escalation(*r[:17], tuple(json.loads(r[17])), None if r[18] is None else json.loads(r[18]),
                      Snapshot(**snap), *r[20:])


def _presence(r) -> Presence:
    return Presence(*r[:6], tuple(json.loads(r[6])), *r[7:9], bool(r[9]), r[10], tuple(r[11].split(",")) if r[11] else (), r[12])


def _presence_columns(conn) -> None:
    cols = pgconn.columns(conn, "presence")
    if "left_at" not in cols:
        conn.execute("ALTER TABLE presence ADD COLUMN left_at REAL")
        conn.execute("ALTER TABLE presence ADD COLUMN left_page TEXT")
    if "wrapup_expired" not in cols:
        conn.execute("ALTER TABLE presence ADD COLUMN wrapup_expired TEXT")


def _directive_columns(conn) -> None:
    have = pgconn.columns(conn, "directives")
    if "text" not in have:
        conn.execute("ALTER TABLE directives ADD COLUMN text TEXT")
    if "taken" not in have:
        conn.execute("ALTER TABLE directives ADD COLUMN taken INT NOT NULL DEFAULT 0")
        conn.execute("UPDATE directives SET taken = 1")
    if "author" not in have:
        conn.execute("ALTER TABLE directives ADD COLUMN author TEXT")


def _presence_no_name(conn) -> None:
    # rows read and written by position: a stale name column would shift every field after it; it held login names
    if "display_name" in pgconn.columns(conn, "presence"):
        conn.execute("ALTER TABLE presence DROP COLUMN display_name")


# Append-only. Entry N upgrades a database at schema_version N+1 to N+2 (version 1 is the CREATE TABLE block in _init). Each step
# checks the columns first, because databases at version 1 were upgraded by hand-written checks before versions were read.
MIGRATIONS: list[Callable] = [_presence_columns, _directive_columns, _presence_no_name]
SCHEMA_VERSION = 1 + len(MIGRATIONS)


class EscalationStore:
    def __init__(self, conn: sqlite3.Connection):
        self.conn = conn
        self._init()

    @_guard
    def _init(self) -> None:
        with self.tx():
            self.conn.execute("CREATE TABLE IF NOT EXISTS schema_version(version INT)")
            self.conn.execute("""CREATE TABLE IF NOT EXISTS queues(qid TEXT PRIMARY KEY, name TEXT, skills TEXT, priority INT, ring_s INT,
        max_wait_s INT, sl_target_s INT, wrapup_s INT, hours TEXT, tz TEXT, changed_by TEXT, changed_at REAL)""")
            self.conn.execute("CREATE TABLE IF NOT EXISTS queue_map(agent_name TEXT PRIMARY KEY, qid TEXT)")
            self.conn.execute("CREATE TABLE IF NOT EXISTS routing_settings(key TEXT PRIMARY KEY, value INT)")
            self.conn.execute("""CREATE TABLE IF NOT EXISTS routing_changes(id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL, actor TEXT,
        field TEXT, old TEXT, new TEXT, reason TEXT)""")
            self.conn.execute("""CREATE TABLE IF NOT EXISTS escalations(eid TEXT PRIMARY KEY, call_id TEXT, kind TEXT, qid TEXT, state TEXT,
        priority TEXT, trigger TEXT, reason TEXT, queued_at REAL, offered_to TEXT, offer_expires REAL, owner TEXT,
        accepted_at REAL, connect_deadline REAL, live_at REAL, ended_at REAL, outcome TEXT, declined_by TEXT,
        attachment TEXT, snapshot TEXT, max_wait_at REAL, last_directive_at REAL, media_lost_since REAL)""")
            self.conn.execute("""CREATE TABLE IF NOT EXISTS presence(\"user\" TEXT PRIMARY KEY, state TEXT, reason TEXT, since REAL,
        last_heartbeat REAL, last_idle_at REAL, skills TEXT, team TEXT, wrapup_until REAL,
        wrapup_extended INT, left_at REAL, left_page TEXT, wrapup_expired TEXT)""")
            # every user who ever owned a row: separation of duties needs them all
            self.conn.execute("CREATE TABLE IF NOT EXISTS escalation_owners(eid TEXT, call_id TEXT, \"user\" TEXT, PRIMARY KEY(eid, \"user\"))")
            self.conn.execute("CREATE INDEX IF NOT EXISTS esc_owner_user ON escalation_owners(\"user\")")
            self.conn.execute("CREATE INDEX IF NOT EXISTS esc_owner_call ON escalation_owners(call_id)")
            if "owner" in pgconn.columns(self.conn, "escalations"):
                self.conn.execute("INSERT INTO escalation_owners SELECT eid, call_id, owner FROM escalations WHERE owner IS NOT NULL ON CONFLICT DO NOTHING")
                self.conn.execute("CREATE INDEX IF NOT EXISTS esc_owner ON escalations(owner, queued_at)")
            self.conn.execute("CREATE INDEX IF NOT EXISTS esc_queued_at ON escalations(queued_at)")
            self.conn.execute("CREATE INDEX IF NOT EXISTS esc_call_id ON escalations(call_id, queued_at)")
            # one open escalation per call (I8; a transfer closes the old row before it inserts the new one), one offer per agent
            pgconn.add_unique(self.conn, "esc_one_open_per_call", "escalations", "call_id", "state IN ('queued','offered','connecting','live')")
            pgconn.add_unique(self.conn, "esc_one_offer_per_agent", "escalations", "offered_to", "state = 'offered'")
            self.conn.execute("""CREATE TABLE IF NOT EXISTS directives(call_id TEXT, seq INT, eid TEXT, key TEXT, ts REAL,
        text TEXT, PRIMARY KEY(call_id, seq))""")
            self._migrate()
            if not self.conn.execute("SELECT 1 FROM queues").fetchone():
                self.put_queues([default_queue("general", "General")], {FRONT_DOOR: "general"})
                self.set_setting("skill_fallback_s", SKILL_FALLBACK_S)

    def _migrate(self) -> None:
        row = self.conn.execute("SELECT version FROM schema_version").fetchone()
        have = row[0] if row else 1
        if have > SCHEMA_VERSION:
            raise EscalationUnavailable(f"schema {have} is newer than this code")
        for step in MIGRATIONS[have - 1:]:
            step(self.conn)
        if row is None:
            self.conn.execute("INSERT INTO schema_version VALUES(?)", (SCHEMA_VERSION,))
        elif have != SCHEMA_VERSION:
            self.conn.execute("UPDATE schema_version SET version = ?", (SCHEMA_VERSION,))

    @contextmanager
    def tx(self):
        """BEGIN IMMEDIATE, or a SAVEPOINT inside an outer transaction (call-state's)."""
        nested = self.conn.in_transaction
        try:
            self.conn.execute("SAVEPOINT esc" if nested else "BEGIN IMMEDIATE")
        except DB_ERRORS as e:
            raise EscalationUnavailable(type(e).__name__) from None
        try:
            yield
        except BaseException:
            try:
                if nested:
                    self.conn.execute("ROLLBACK TO esc")
                    self.conn.execute("RELEASE esc")
                else:
                    self.conn.execute("ROLLBACK")
            except DB_ERRORS:
                pass
            raise
        try:
            self.conn.execute("RELEASE esc" if nested else "COMMIT")
        except DB_ERRORS as e:
            raise EscalationUnavailable(type(e).__name__) from None

    @_guard
    def queues(self) -> list[Queue]:
        return [_queue(r) for r in self.conn.execute("SELECT * FROM queues ORDER BY qid")]

    @_guard
    def put_queues(self, queues: Sequence[Queue], queue_map: dict[str, str]) -> None:
        """Replace all queues and the map; call inside tx() when the caller also logs changes."""
        self.conn.execute("DELETE FROM queues")
        self.conn.execute("DELETE FROM queue_map")
        for q in queues:
            self.conn.execute("INSERT INTO queues VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                              (q.qid, q.name, json.dumps(q.skills), q.priority, q.ring_s, q.max_wait_s,
                               q.sl_target_s, q.wrapup_s, json.dumps(q.hours), q.tz, q.changed_by, q.changed_at))
        for agent, qid in queue_map.items():
            self.conn.execute("INSERT INTO queue_map VALUES(?,?)", (agent, qid))

    @_guard
    def ensure_queue(self, q: Queue) -> bool:
        """Adds q when no queue has its qid; an existing one and the agent map stay as they are. True when added."""
        return self.conn.execute("INSERT INTO queues VALUES(?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT DO NOTHING",
                                 (q.qid, q.name, json.dumps(q.skills), q.priority, q.ring_s, q.max_wait_s, q.sl_target_s,
                                  q.wrapup_s, json.dumps(q.hours), q.tz, q.changed_by, q.changed_at)).rowcount == 1

    @_guard
    def queue_map(self) -> dict[str, str]:
        mapped = {FRONT_DOOR}  # the default queue; an agent names its own in its definition (routing.queue)
        return {a: q for a, q in self.conn.execute("SELECT agent_name, qid FROM queue_map").fetchall() if a in mapped}

    @_guard
    def queue_for(self, agent_name: str, wanted: str | None = None) -> Queue:
        """`wanted` is the definition's routing.queue; none, or one that does not exist, takes the default (Welcome) queue."""
        if wanted and (r := self.conn.execute("SELECT * FROM queues WHERE qid = ?", (wanted,)).fetchone()):
            return _queue(r)
        r = self.conn.execute("SELECT q.* FROM queues q JOIN queue_map m ON m.qid = q.qid WHERE m.agent_name IN (?, ?) "
                              "ORDER BY m.agent_name = ? DESC LIMIT 1", (agent_name, FRONT_DOOR, agent_name)).fetchone()
        if r is None:
            raise EscalationUnavailable("no queue for agent")
        return _queue(r)

    @_guard
    def setting(self, key: str) -> int | None:
        r = self.conn.execute("SELECT value FROM routing_settings WHERE key = ?", (key,)).fetchone()
        return r[0] if r else None

    @_guard
    def set_setting(self, key: str, value: int) -> None:
        self.conn.execute("INSERT INTO routing_settings VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, value))

    @_guard
    def log_change(self, ts: float, actor: str, field: str, old, new, reason: str) -> None:
        self.conn.execute("INSERT INTO routing_changes(ts, actor, field, old, new, reason) VALUES(?,?,?,?,?,?)",
                          (ts, actor, field, json.dumps(old), json.dumps(new), reason))

    @_guard
    def last_change(self, field: str) -> tuple[int, str | None, float | None]:
        """(version, actor, ts) of a setting: the version counts its recorded changes, so it only moves when the value does."""
        n, = self.conn.execute("SELECT COUNT(*) FROM routing_changes WHERE field = ?", (field,)).fetchone()
        r = self.conn.execute("SELECT actor, ts FROM routing_changes WHERE field = ? ORDER BY id DESC LIMIT 1", (field,)).fetchone()
        return (n, r[0], r[1]) if r else (0, None, None)

    @_guard
    def changes(self) -> list[tuple]:
        return [(ts, a, f, json.loads(o), json.loads(n), r) for ts, a, f, o, n, r in self.conn.execute(
            "SELECT ts, actor, field, old, new, reason FROM routing_changes ORDER BY id")]

    @_guard
    def get(self, eid: str) -> Escalation | None:
        r = self.conn.execute("SELECT * FROM escalations WHERE eid = ?", (eid,)).fetchone()
        return _esc(r) if r else None

    @_guard
    def open_escalation_of(self, call_id: str) -> Escalation | None:
        r = self.conn.execute("SELECT * FROM escalations WHERE call_id = ? AND state IN ('queued','offered','connecting','live')",
                              (call_id,)).fetchone()
        return _esc(r) if r else None

    @_guard
    def owner_of_call(self, call_id: str) -> str | None:
        """The staff user who last accepted an escalation of this call, open or finished; None if no one did."""
        r = self.conn.execute("SELECT owner FROM escalations WHERE call_id = ? AND owner IS NOT NULL ORDER BY accepted_at DESC LIMIT 1",
                              (call_id,)).fetchone()
        return r[0] if r else None

    @_guard
    def live_readers_of(self, call_id: str) -> list[str]:
        """The staff users who may follow this call live now: the one an open offer rings, and the one who holds an
        accepted row (connecting or live). Nobody once the row is handed back, transferred away, declined or rang out."""
        rows = self.conn.execute("SELECT state, offered_to, owner FROM escalations WHERE call_id = ? AND state IN ('offered', 'connecting', 'live')",
                                 (call_id,)).fetchall()
        return sorted({u for state, offered, owner in rows for u in [offered if state == "offered" else owner] if u})

    @_guard
    def handlers_of(self, call_id: str) -> list[str]:
        """Every staff user who owned an escalation row of this call, by accept or take-over, whatever happened after."""
        return [r[0] for r in self.conn.execute("SELECT DISTINCT \"user\" FROM escalation_owners WHERE call_id = ? ORDER BY \"user\"", (call_id,))]

    @_guard
    def handled_customer(self, user: str, customer_id: str) -> bool:
        """Whether `user` owned (in the history, or as the row's current owner) an escalation of a call verified as this
        customer or that typed this customer's id and missed. Reads call-state's calls and call_tries, which share this connection."""
        return self.conn.execute(
            "SELECT 1 FROM (SELECT call_id FROM escalation_owners WHERE \"user\" = ? UNION SELECT call_id FROM escalations WHERE owner = ?) o "
            "WHERE EXISTS (SELECT 1 FROM calls c WHERE c.id = o.call_id AND c.customer_id = ?) "
            "OR EXISTS (SELECT 1 FROM call_tries t WHERE t.call_id = o.call_id AND t.customer_id = ?) LIMIT 1",
            (user, user, customer_id, customer_id)).fetchone() is not None

    @_guard
    def handled_by(self, user: str, limit: int, offset: int) -> tuple[list[tuple[Escalation, str | None]], int]:
        """The escalations `user` owned (in the history, or as the row's current owner), newest accept first, each with its
        call's flow line, and how many there are. Reads call-state's calls, which share this connection."""
        total = self.conn.execute("SELECT COUNT(*) FROM (SELECT eid FROM escalation_owners WHERE \"user\" = ? "
                                  "UNION SELECT eid FROM escalations WHERE owner = ?)", (user, user)).fetchone()[0]
        rows = self.conn.execute(
            "SELECT e.*, CASE WHEN json_valid(c.flow) THEN json_extract(c.flow, '$.line') END FROM escalations e "
            "LEFT JOIN calls c ON c.id = e.call_id WHERE e.eid IN (SELECT eid FROM escalation_owners WHERE \"user\" = ? "
            "UNION SELECT eid FROM escalations WHERE owner = ?) "
            "ORDER BY COALESCE(e.accepted_at, e.queued_at) DESC, e.eid LIMIT ? OFFSET ?", (user, user, limit, offset)).fetchall()
        return [(_esc(r[:-1]), r[-1]) for r in rows], total

    @_guard
    def last_of_call(self, call_id: str) -> Escalation | None:
        """The call's newest escalation, in any state."""
        r = self.conn.execute("SELECT * FROM escalations WHERE call_id = ? ORDER BY queued_at DESC LIMIT 1", (call_id,)).fetchone()
        return _esc(r) if r else None

    @_guard
    def last_final_owned_by(self, user: str) -> Escalation | None:
        r = self.conn.execute("SELECT * FROM escalations WHERE owner=? AND state IN ('returned','closed') "
                              "ORDER BY ended_at DESC LIMIT 1", (user,)).fetchone()
        return _esc(r) if r else None

    @_guard
    def open_owned_by(self, user: str) -> Escalation | None:
        r = self.conn.execute("SELECT * FROM escalations WHERE owner=? AND state IN ('connecting','live') "
                              "ORDER BY queued_at DESC LIMIT 1", (user,)).fetchone()
        return _esc(r) if r else None

    @_guard
    def transfer_of(self, eid: str) -> Escalation | None:
        """The row a transfer of escalation `eid` opened, in any state: its attachment links back to `eid`."""
        r = self.conn.execute("SELECT * FROM escalations WHERE trigger = 'transfer' AND json_extract(attachment, '$.transfer_of') = ?",
                              (eid,)).fetchone()
        return _esc(r) if r else None

    @_guard
    def transfers_of(self, call_id: str) -> int:
        return self.conn.execute("SELECT COUNT(*) FROM escalations WHERE call_id = ? AND trigger = 'transfer'",
                                 (call_id,)).fetchone()[0]

    @_guard
    def closed_in(self, qid: str) -> list[Escalation]:
        return [_esc(r) for r in self.conn.execute("SELECT * FROM escalations WHERE state = 'closed' AND qid = ?", (qid,))]

    @_guard
    def queued_since(self, t: float) -> list[Escalation]:
        return [_esc(r) for r in self.conn.execute("SELECT * FROM escalations WHERE queued_at >= ?", (t,))]

    @_guard
    def all_open(self) -> list[Escalation]:
        out = []
        for r in self.conn.execute("SELECT * FROM escalations WHERE state IN ('queued','offered','connecting','live') ORDER BY queued_at, eid").fetchall():
            try:
                out.append(_esc(r))
            except (ValueError, TypeError, KeyError) as e:  # one unreadable row must not stop the queue for every other call
                log.error("escalation %s: row unreadable, skipped: %s", r[0], type(e).__name__)
        return out

    @_guard
    def put(self, e: Escalation) -> None:
        v = list(astuple(e))
        s = e.snapshot
        v[17] = json.dumps(e.declined_by)
        v[18] = None if e.attachment is None else json.dumps(e.attachment)
        v[19] = json.dumps({"ring_s": s.ring_s, "max_wait_s": s.max_wait_s, "sl_target_s": s.sl_target_s,
                            "wrapup_s": s.wrapup_s, "skills": list(s.skills),
                            "skill_fallback_s": s.skill_fallback_s, "hours_open": s.hours_open, "hold": s.hold})
        self.conn.execute(  # INSERT OR REPLACE, in SQL both backends read
            'INSERT INTO escalations VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(eid) DO UPDATE SET '
            'call_id=excluded.call_id, kind=excluded.kind, qid=excluded.qid, state=excluded.state, '
            'priority=excluded.priority, trigger=excluded.trigger, reason=excluded.reason, '
            'queued_at=excluded.queued_at, offered_to=excluded.offered_to, offer_expires=excluded.offer_expires, '
            'owner=excluded.owner, accepted_at=excluded.accepted_at, connect_deadline=excluded.connect_deadline, '
            'live_at=excluded.live_at, ended_at=excluded.ended_at, outcome=excluded.outcome, '
            'declined_by=excluded.declined_by, attachment=excluded.attachment, snapshot=excluded.snapshot, '
            'max_wait_at=excluded.max_wait_at, last_directive_at=excluded.last_directive_at, '
            'media_lost_since=excluded.media_lost_since', v)
        if e.owner is not None:  # in the same transaction as the row: an owner is never set without its history
            self.conn.execute("INSERT INTO escalation_owners VALUES(?,?,?) ON CONFLICT DO NOTHING", (e.eid, e.call_id, e.owner))

    @_guard
    def presence(self, user: str) -> Presence | None:
        r = self.conn.execute("SELECT * FROM presence WHERE \"user\" = ?", (user,)).fetchone()
        return _presence(r) if r else None

    @_guard
    def all_presence(self) -> list[Presence]:
        return [_presence(r) for r in self.conn.execute("SELECT * FROM presence ORDER BY \"user\"")]

    @_guard
    def put_presence(self, p: Presence) -> None:
        v = list(astuple(p))
        v[6] = json.dumps(p.skills)
        v[9] = int(p.wrapup_extended)
        v[11] = ",".join(p.left_pages) or None
        self.conn.execute(  # "user" is a reserved word in Postgres
            'INSERT INTO presence VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT("user") DO UPDATE SET '
            'state=excluded.state, reason=excluded.reason, since=excluded.since, '
            'last_heartbeat=excluded.last_heartbeat, last_idle_at=excluded.last_idle_at, skills=excluded.skills, '
            'team=excluded.team, wrapup_until=excluded.wrapup_until, '
            'wrapup_extended=excluded.wrapup_extended, left_at=excluded.left_at, left_page=excluded.left_page, '
            'wrapup_expired=excluded.wrapup_expired', v)

    @_guard
    def add_directive(self, call_id: str, eid: str, key: str, ts: float, text: str | None = None, author: str | None = None) -> int:
        r = self.conn.execute(
            "INSERT INTO directives(call_id, seq, eid, key, ts, text, author) SELECT ?, COALESCE(MAX(seq), 0) + 1, ?, ?, ?, ?, ? "
            "FROM directives WHERE call_id = ? RETURNING seq", (call_id, eid, key, ts, text, author, call_id)).fetchone()
        return r[0]

    @_guard
    def directives_after(self, call_id: str, seq: int) -> list[Directive]:
        return [Directive(*r) for r in self.conn.execute(
            "SELECT call_id, seq, eid, key, ts, text, author FROM directives WHERE call_id = ? AND seq > ? ORDER BY seq",
            (call_id, seq))]

    @_guard
    def directive_state(self, call_id: str, seq: int) -> str | None:
        """'open' or 'taken' for a person_say of this call; 'stale' for an open one whose row is no longer connecting or live, or
        no longer owned by its author (a hand-back, a transfer, a takeover); None for anything else."""
        r = self.conn.execute("SELECT d.taken, d.author, e.owner, e.state FROM directives d LEFT JOIN escalations e ON e.eid = d.eid "
                              "WHERE d.call_id = ? AND d.seq = ? AND d.key = 'person_say'", (call_id, seq)).fetchone()
        if r is None:
            return None
        taken, author, owner, state = r
        return "taken" if taken else "open" if state in ("connecting", "live") and author is not None and owner == author else "stale"

    @_guard
    def take_person_directive(self, call_id: str, seq: int) -> bool:
        """The person turn is in the transcript. True once; False when it was already taken or is no person turn of this call."""
        return self.conn.execute("UPDATE directives SET taken = 1 WHERE call_id = ? AND seq = ? AND key = 'person_say' AND taken = 0",
                                 (call_id, seq)).rowcount == 1

    @_guard
    def directive_cursor(self, call_id: str) -> int:
        """Where a new worker polls from: before the oldest person turn not yet in the transcript (one whose text is gone cannot
        be delivered), else before the newest directive, so the newest status line is said once more and nothing older."""
        r = self.conn.execute("SELECT MIN(seq) FROM directives WHERE call_id = ? AND key = 'person_say' AND taken = 0 AND text IS NOT NULL",
                              (call_id,)).fetchone()[0]
        if r is None:
            r = self.conn.execute("SELECT MAX(seq) FROM directives WHERE call_id = ?", (call_id,)).fetchone()[0]
        return max(0, (r or 0) - 1)

    @_guard
    def purge_directives(self, older_than: float) -> int:
        # the newest row of each call stays: add_directive numbers from it, and a seq must never be reused
        return self.conn.execute("DELETE FROM directives WHERE ts < ? AND seq < (SELECT MAX(d.seq) FROM directives d WHERE d.call_id = directives.call_id)",
                                 (older_than,)).rowcount

    @_guard
    def purge_directive_text(self, older_than: float) -> int:
        """Chat text keeps 30 days; the row stays. Returns how many were blanked."""
        return self.conn.execute("UPDATE directives SET text = NULL WHERE ts < ? AND text IS NOT NULL",
                                 (older_than,)).rowcount
