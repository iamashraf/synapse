"""The durable usage ledger and the budgets charged against it (risk-containment T5, T6).

One SQLite file in WAL mode (USAGE_DB) holds the per-request events, the budgets and the reservations of paid requests in
flight. A SANDBOX request reserves its estimate on every matching budget in one transaction before it is sent, then settles
the real cost. A LIVE request never waits on the file: a background thread keeps a cached status and writes the events.
SPEND_ENFORCE is on (refuse), shadow (log the refusal, send) or off (no budget check; events are still recorded)."""
import json
import logging
import math
import os
import queue
import sqlite3
import threading
import time
import uuid
from collections.abc import Callable, Mapping
from contextlib import contextmanager

from synapse import otel, usage
from synapse.evals.client import BudgetExceeded
from synapse.providers.config import UNAVAILABLE_KIND

log = logging.getLogger("synapse.usage_store")
STALE_S = 15 * 60  # a reservation never settled counts at its estimate after this
KEEP_DAYS = 180
LIVE_STATUS_S = 10.0
QUEUE_MAX = 1000
BUSY_S = 5.0
RETRY_OPEN_S = 30.0
DEFAULT_MAX_TOKENS = 4096

SCHEMA = """
CREATE TABLE IF NOT EXISTS usage_events (id INTEGER PRIMARY KEY, at TEXT NOT NULL, role TEXT, entry TEXT, model TEXT, kind TEXT,
  mode TEXT, service TEXT, call_id TEXT, run_id TEXT, input INTEGER, cache_read INTEGER, cache_write INTEGER, output INTEGER,
  cost_micro INTEGER, seconds REAL, ttft_s REAL, batch INTEGER, outcome TEXT, tool_use INTEGER, turn INTEGER, prefix_sha TEXT);
CREATE INDEX IF NOT EXISTS usage_events_at ON usage_events (at);
CREATE TABLE IF NOT EXISTS budgets (key TEXT PRIMARY KEY, cap_micro INTEGER NOT NULL, period TEXT NOT NULL,
  period_start TEXT NOT NULL, spent_micro INTEGER NOT NULL DEFAULT 0, reserved_micro INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS reservations (id TEXT PRIMARY KEY, keys TEXT NOT NULL, est_micro INTEGER NOT NULL, at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS budget_changes (at TEXT NOT NULL, key TEXT NOT NULL, old_micro INTEGER, new_micro INTEGER NOT NULL);
"""
_EVENT_COLS = ("at", "role", "entry", "model", "kind", "mode", "service", "call_id", "run_id", "input", "cache_read", "cache_write",
               "output", "cost_micro", "seconds", "ttft_s", "batch", "outcome", "tool_use", "turn", "prefix_sha")


class StoreUnreadable(BudgetExceeded):
    """The ledger cannot be read or written, so a capped request is refused: no ledger, no spend."""


def _iso(t: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t))


class UsageStore:
    def __init__(self, path: str, clock: Callable[[], float] = time.time):
        self.path, self._clock, self._local, self._pruned = path, clock, threading.local(), 0.0
        self._db().executescript(SCHEMA)

    def _db(self) -> sqlite3.Connection:
        mine = getattr(self._local, "c", None)
        if mine is None or self._local.pid != os.getpid():  # a forked child never reuses its parent's connection
            c = sqlite3.connect(self.path, timeout=BUSY_S, isolation_level=None)
            c.execute("PRAGMA journal_mode=WAL")
            self._local.c, self._local.pid = c, os.getpid()
            mine = c
        return mine

    @contextmanager
    def _tx(self):
        db = self._db()
        db.execute("BEGIN IMMEDIATE")
        try:
            yield db
        except BaseException:
            db.execute("ROLLBACK")
            raise
        db.execute("COMMIT")

    def _today(self) -> str:
        return time.strftime("%Y-%m-%d", time.gmtime(self._clock()))

    def _roll_and_expire(self, db: sqlite3.Connection) -> None:
        """A day budget starts again on a new UTC day. A reservation older than STALE_S is settled at its estimate: a crash
        counts toward the cap rather than freeing it."""
        db.execute("UPDATE budgets SET spent_micro = 0, period_start = ? WHERE period = 'day' AND period_start != ?",
                   (self._today(), self._today()))
        for rid, keys, est in db.execute("SELECT id, keys, est_micro FROM reservations WHERE at < ?", (self._clock() - STALE_S,)).fetchall():
            self._apply(db, rid, json.loads(keys), est, est)

    @staticmethod
    def _apply(db: sqlite3.Connection, rid: str, keys: list[str], est: int, actual: int) -> None:
        for k in keys:
            db.execute("UPDATE budgets SET reserved_micro = MAX(0, reserved_micro - ?), spent_micro = spent_micro + ? WHERE key = ?",
                       (est, actual, k))
        db.execute("DELETE FROM reservations WHERE id = ?", (rid,))

    def ensure_budgets(self, budgets: Mapping[str, tuple[int, str]]) -> None:
        """Make the table match the config (key -> cap in micro-dollars, period). A new or changed cap writes a
        budget_changes row: the audited top-up."""
        with self._tx() as db:
            for key, (cap, period) in budgets.items():
                row = db.execute("SELECT cap_micro, period FROM budgets WHERE key = ?", (key,)).fetchone()
                if row is None:
                    db.execute("INSERT INTO budgets (key, cap_micro, period, period_start) VALUES (?, ?, ?, ?)",
                               (key, cap, period, self._today() if period == "day" else ""))
                elif row != (cap, period):
                    db.execute("UPDATE budgets SET cap_micro = ?, period = ?, period_start = ? WHERE key = ?",
                               (cap, period, self._today() if period == "day" else "", key))
                if row is None or row[0] != cap:
                    db.execute("INSERT INTO budget_changes VALUES (?, ?, ?, ?)", (_iso(self._clock()), key, row and row[0], cap))
                    log.warning("budget_changed key=%s old_micro=%s new_micro=%s", key, row and row[0], cap)

    def reserve(self, keys: list[str], est: int, *, enforce: bool = True) -> str:
        """Set aside `est` on every key, or on none: BudgetExceeded when any would pass its cap (never when not `enforce`)."""
        rid = uuid.uuid4().hex
        with self._tx() as db:
            self._roll_and_expire(db)
            for k in keys:
                if not enforce and (row := db.execute("SELECT spent_micro + reserved_micro + ? > cap_micro FROM budgets WHERE key = ?",
                                                      (est, k)).fetchone()) and row[0]:
                    log.warning("shadow: would refuse key=%s est_micro=%d", k, est)
                    _refused(k, "shadow")
                cap = "AND spent_micro + reserved_micro + ? <= cap_micro" if enforce else ""
                n = db.execute(f"UPDATE budgets SET reserved_micro = reserved_micro + ? WHERE key = ? {cap}",
                               (est, k, *((est,) if enforce else ()))).rowcount
                if n == 0:
                    row = db.execute("SELECT spent_micro, cap_micro FROM budgets WHERE key = ?", (k,)).fetchone()
                    log.warning("budget refusal key=%s spent_micro=%s cap_micro=%s est_micro=%d", k, *(row or (None, None)), est)
                    _refused(k)
                    for rest in keys[keys.index(k) + 1:]:  # the rest that are also over count too, as in shadow and LIVE
                        if (r := db.execute("SELECT spent_micro + reserved_micro + ? > cap_micro FROM budgets WHERE key = ?",
                                            (est, rest)).fetchone()) and r[0]:
                            _refused(rest)
                    raise BudgetExceeded(f"budget {k} would pass its cap" if row else f"budget {k} is not in the ledger")
            db.execute("INSERT INTO reservations VALUES (?, ?, ?, ?)", (rid, json.dumps(keys), est, self._clock()))
        return rid

    def settle(self, rid: str, actual: int) -> None:
        with self._tx() as db:  # a reservation already expired was settled at its estimate: nothing left to do
            if row := db.execute("SELECT keys, est_micro FROM reservations WHERE id = ?", (rid,)).fetchone():
                self._apply(db, rid, json.loads(row[0]), row[1], actual)

    def release(self, rid: str) -> None:
        with self._tx() as db:
            if row := db.execute("SELECT keys, est_micro FROM reservations WHERE id = ?", (rid,)).fetchone():
                self._apply(db, rid, json.loads(row[0]), row[1], 0)

    def charge(self, keys: list[str], micro: int) -> None:
        """Spend with no reservation: a LIVE request, or a voice request charged after it was made."""
        with self._tx() as db:
            self._roll_and_expire(db)
            for k in keys:
                db.execute("UPDATE budgets SET spent_micro = spent_micro + ? WHERE key = ?", (micro, k))

    def status(self, keys: list[str]) -> dict[str, tuple[int, int, int]]:
        """key -> (spent, reserved, cap) as of now, for the keys the table has."""
        with self._tx() as db:
            self._roll_and_expire(db)
            marks = ",".join("?" * len(keys))
            return {k: (s, r, c) for k, s, r, c in db.execute(
                f"SELECT key, spent_micro, reserved_micro, cap_micro FROM budgets WHERE key IN ({marks})", keys)}

    def add_event(self, e: usage.UsageEvent) -> None:
        row = {**usage.event_json(e), "batch": int(e.batch), "tool_use": int(e.tool_use)}
        with self._tx() as db:
            db.execute(f"INSERT INTO usage_events ({','.join(_EVENT_COLS)}) VALUES ({','.join('?' * len(_EVENT_COLS))})",
                       [row[c] for c in _EVENT_COLS])
            if self._clock() - self._pruned > 3600:
                db.execute("DELETE FROM usage_events WHERE at < ?", (_iso(self._clock() - KEEP_DAYS * 86400),))
                self._pruned = self._clock()


def estimate(kw: dict, model: str) -> tuple[int, int, int]:
    """(input tokens, output tokens, micro-dollars) worst case for one request: chars/4 in, max_tokens out. KeyError for an
    unpriced model."""
    p = usage.price_of(model)
    tin = len(json.dumps([kw.get("system"), kw.get("messages"), kw.get("tools")], default=str)) // 4 + 1
    tout = kw.get("max_tokens") or DEFAULT_MAX_TOKENS
    return tin, tout, math.ceil(tin * p.input + tout * p.output)


class Gate:
    """One request's hold on its budgets. `rid` is None for a LIVE request (nothing is reserved)."""

    def __init__(self, ledger: "Ledger", keys: list[str], rid: str | None, est: tuple[int, int, int]):
        self.ledger, self.keys, self.rid, self.est = ledger, keys, rid, est

    def settle(self, micro: int) -> None:
        if self.rid is not None:
            self.ledger.guarded(lambda s: s.settle(self.rid, micro))
        else:
            self.ledger.enqueue(("charge", self.keys, micro))

    def release(self) -> None:
        if self.rid is not None:
            self.ledger.guarded(lambda s: s.release(self.rid))


class Ledger:
    def __init__(self, path: str | None, budgets: Mapping, enforce: str = "on", clock: Callable[[], float] = time.time):
        self.path, self.budgets, self.enforce, self._clock = path, budgets, enforce, clock
        self._store: UsageStore | None = None
        self._retry_at, self._lock = 0.0, threading.Lock()
        self._q: queue.Queue | None = None
        self._pid = 0
        self._live: dict[str, bool | None] = {}  # LIVE budget key -> over its cap (None: unknown)
        self._live_at = 0.0
        self._dropped, self._drop_logged = 0, 0.0

    def store(self) -> UsageStore | None:
        with self._lock:
            if self._store is None and self.path and self._clock() >= self._retry_at:
                try:
                    s = UsageStore(self.path, self._clock)
                    s.ensure_budgets({k: (round(b.cap_usd * 1e6), b.period) for k, b in self.budgets.items()})
                    self._store = s
                except (sqlite3.Error, OSError) as e:
                    self._retry_at = self._clock() + RETRY_OPEN_S
                    log.error("usage ledger not usable: %s", type(e).__name__)
            return self._store

    def guarded(self, fn: Callable[[UsageStore], None]) -> None:
        """A store call after a request was sent: a failure is logged, never raised (the stale sweep settles it)."""
        try:
            if s := self.store():
                fn(s)
        except sqlite3.Error as e:
            log.error("usage ledger write failed: %s", type(e).__name__)

    def keys_for(self, mode: str, role: str, cloud: bool | None) -> list[str]:
        return [k for k, b in self.budgets.items() if b.matches(mode, role, cloud)]

    def gate(self, r, kw: dict) -> Gate | None:
        """Called before a request is sent. None when no budget applies. BudgetExceeded refuses the request."""
        if self.enforce == "off":
            return None
        mode = usage.current_scope().mode
        if not (keys := self.keys_for(mode.value, r.role, r.data_leaves_machine)):
            return None
        enforce = self.enforce == "on"
        try:
            est = estimate(kw, r.model)
        except KeyError:
            for k in keys:  # every budget that covers it refuses it
                _refused(k, None if enforce else "shadow")
            return self._refuse(keys, BudgetExceeded("unpriced model"), enforce)
        if mode is usage.ExecMode.LIVE:
            try:
                self._check_live(keys, enforce)
            except BudgetExceeded as e:
                self._refuse(keys, e, enforce)
            return Gate(self, keys, None, est)
        try:
            if (s := self.store()) is None:
                _refused(UNAVAILABLE_KIND, None if enforce else "shadow")
                raise StoreUnreadable("the usage ledger is not available")
            return Gate(self, keys, s.reserve(keys, est[2], enforce=enforce), est)
        except sqlite3.Error as e:
            _refused(UNAVAILABLE_KIND, None if enforce else "shadow")
            return self._refuse(keys, StoreUnreadable(f"the usage ledger cannot be used ({type(e).__name__})"), enforce)
        except BudgetExceeded as e:
            return self._refuse(keys, e, enforce)

    @staticmethod
    def _refuse(keys: list[str], err: BudgetExceeded, enforce: bool) -> None:
        if enforce:
            raise err
        _shadow_log(keys, err)

    def _check_live(self, keys: list[str], enforce: bool) -> None:
        self._ensure_thread()
        if self._live_at == 0.0:  # the first LIVE request reads once; the thread keeps it fresh after that
            self.refresh_live()
        first: BudgetExceeded | None = None
        unknown = False
        for k in keys:  # every over budget counts, as reserve does in shadow; the first one refuses
            if (over := self._live.get(k)) is None:
                if not unknown:  # an outage is one refusal, whatever the number of budgets
                    _refused(UNAVAILABLE_KIND, None if enforce else "shadow")
                unknown = True
                first = first or StoreUnreadable("the usage ledger status is unknown")
            elif over:
                _refused(k, None if enforce else "shadow")
                first = first or BudgetExceeded(f"budget {k} is at its cap")
        if first:
            raise first

    def refresh_live(self) -> None:
        keys = [k for k, b in self.budgets.items() if b.mode != "sandbox"]
        try:
            s = self.store()
            st = s.status(keys) if keys and s else {}
            self._live = {k: (st[k][0] + st[k][1] >= st[k][2]) if k in st else None for k in keys}
        except sqlite3.Error:
            self._live = dict.fromkeys(keys)
        self._live_at = time.monotonic()

    # LIVE writes go through a bounded queue and one thread per process: the call never waits on the file
    def _ensure_thread(self) -> None:
        with self._lock:
            if self._q is None or self._pid != os.getpid():  # a job process forked from a parent never has its parent's thread
                self._q, self._pid = queue.Queue(QUEUE_MAX), os.getpid()
                threading.Thread(target=self._run, args=(self._q,), daemon=True, name="usage-ledger").start()

    def enqueue(self, item: tuple) -> None:
        self._ensure_thread()
        try:
            self._q.put_nowait(item)
        except queue.Full:
            self._dropped += 1
            if time.monotonic() - self._drop_logged > 60:
                self._drop_logged = time.monotonic()
                log.error("usage queue full: %d dropped so far", self._dropped)

    def _run(self, q: queue.Queue) -> None:
        while True:
            try:
                item = q.get(timeout=LIVE_STATUS_S)
            except queue.Empty:
                item = None
            try:
                if item and item[0] == "event":
                    self.guarded(lambda s, e=item[1]: s.add_event(e))
                elif item:
                    self.guarded(lambda s, k=item[1], m=item[2]: s.charge(k, m))
                if item is None or time.monotonic() - self._live_at > 1.0:
                    self.refresh_live()
            except Exception as e:  # noqa: BLE001  the thread must outlive any one item
                log.error("usage writer: %s", type(e).__name__)
            finally:
                if item:
                    q.task_done()

    def flush(self) -> None:
        if self._q is not None:
            self._q.join()

    def record(self, e: usage.UsageEvent) -> None:
        """The emit sink: every event is kept. A voice (livekit) event has no gate, so it is charged here after the fact."""
        if not self.path:
            return
        charge = e.cost_micro if e.kind == "livekit" and e.cost_micro and self.enforce != "off" else None
        keys = self.keys_for(e.mode.value, e.role, None) if charge else []
        if e.mode is usage.ExecMode.LIVE:
            self.enqueue(("event", e))
            if keys:
                self.enqueue(("charge", keys, charge))
        else:
            self.guarded(lambda s: s.add_event(e))
            if keys:
                self.guarded(lambda s: s.charge(keys, charge))


_shown: dict[str, float] = {}


def _refused(key: str, outcome: str | None = None) -> None:
    """One refusal, by the budget's name from the config (letters, digits, _ and -) or `unavailable` (no budget may take it): the kind is never free text."""
    attrs = {"synapse.budget.kind": key, **({"synapse.outcome": outcome} if outcome else {})}
    otel.count(__name__, "synapse.budget.refusals", attrs=attrs, unit="{refusal}")


def _shadow_log(keys: list[str], err: Exception) -> None:
    now = time.monotonic()
    if now - _shown.get(str(keys), -61.0) > 60:
        _shown[str(keys)] = now
        log.warning("shadow: would refuse a request on %s: %s", ",".join(keys), err)


_LEDGER: Ledger | None = None
_GUARD = threading.Lock()


def ledger() -> Ledger:
    """The process's ledger, built once from USAGE_DB, SPEND_ENFORCE and the [budgets] table of the providers file."""
    global _LEDGER
    with _GUARD:
        if _LEDGER is None:
            from synapse.providers.config import load_config
            enforce = os.environ.get("SPEND_ENFORCE") or "on"
            if enforce not in ("on", "shadow", "off"):
                log.error("SPEND_ENFORCE is not on, shadow or off: using on")
                enforce = "on"
            try:
                budgets = load_config().budgets
            except Exception as e:  # noqa: BLE001  the factory reads the same file and refuses first; this is only a late read
                log.error("budgets not loaded: %s", type(e).__name__)
                budgets = {}
            _LEDGER = Ledger(os.environ.get("USAGE_DB") or None, budgets, enforce)
        return _LEDGER


def set_ledger(new: Ledger | None) -> None:
    """For tests and entry points that build their own."""
    global _LEDGER
    _LEDGER = new


def record(e: usage.UsageEvent) -> None:
    ledger().record(e)
