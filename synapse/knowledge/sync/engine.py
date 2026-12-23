"""The sync engine: keeps every provider that takes documents in step with the store (contract v0.3 I8, level-triggered).

note() runs once a local approve or withdraw has committed, under the document lock: it writes the pending rows (durable) and nothing else.
attempt() runs after the lock is released: one short, time-boxed try at each provider. tick_provider() runs at start and on a timer: it lists
each provider's documents, diffs them against the folders (plan.py) and repairs drift. A provider that is down never undoes an approval: the
document stays pending and the next tick sends it.

Lock order, outermost first: a provider's lock, then the document lock (store.lock), then the outbox's own lock. Nothing holds the document lock
across provider I/O, so approve, withdraw, the list and the detail never wait on a provider. A pass snapshots the folders inside the provider's
lock, and before it writes a row or sends it checks that no commit has touched that document since (the epoch)."""
import asyncio
import concurrent.futures
import logging
import os
import threading
import time
from collections.abc import Iterable
from dataclasses import replace
from math import ceil

from synapse.knowledge.docstore import DocStore
from synapse.knowledge.ground.ingest_client import IngestError
from synapse.knowledge.ground.ingest_wire import RemoteDoc
from synapse.knowledge.ground.router import GroundRouter, RemoteProvider
from synapse.knowledge.sync.desired import Want, desired_state
from synapse.knowledge.sync.outbox import (
    CONFLICT,
    SYNCED,
    WAITING_CODE,
    WAITING_TIMEOUT_CODE,
    Outbox,
)
from synapse.knowledge.sync.plan import Plan, plan
from synapse.knowledge.sync.send import PENDING_MAX_S, RETRY_DOCUMENT_S, Sender
from synapse.knowledge.sync.status import DocSync, doc_sync

log = logging.getLogger("synapse.knowledge.sync")
INTERVAL_S = 30.0   # how long a drift can last before the timer repairs it; a commit makes a pass at once
INLINE_WAIT_S = 2.0   # how long an approve waits for a provider's lock before it leaves the document pending for the timer
INLINE_BUDGET_S = 3.0   # how long an approve waits for all its inline attempts: past this it answers pending and a worker finishes
LIST_PAGE_ASSUMED = 50   # a provider's list page is at least this big when its declared max_documents sets the page cap
MIN_LIST_PAGES = 100
EVENT_RETENTION_DAYS = 30   # how long an acknowledged sync event is kept; the console has its own audit row by then
EVENT_RETENTION_BOUNDS = (1, 3650)
MASS_UNROUTE_MIN, MASS_UNROUTE_FRACTION = 5, 0.25   # a full pass that would unroute at least this many documents, and more than this share of what the provider holds, is refused
ALLOW_SUPERSEDE = "KNOWLEDGE_SYNC_ALLOW_SUPERSEDE"   # set to 1 for one run to let an edition withdraw documents a front-matter link names: a tombstone is final
REFUSED = "supersede_refused"   # the fixed code of an edition (or a delete) held back for the allow
ALLOW_MASS_UNROUTE = "KNOWLEDGE_SYNC_ALLOW_MASS_UNROUTE"   # set to 1 to let one through, for a route change that is meant


def event_retention_s(env=os.environ) -> float:
    """KNOWLEDGE_SYNC_EVENT_RETENTION_DAYS in seconds. A value that is not a whole number of days inside the bounds stops start-up."""
    raw = env.get("KNOWLEDGE_SYNC_EVENT_RETENTION_DAYS", str(EVENT_RETENTION_DAYS))
    lo, hi = EVENT_RETENTION_BOUNDS
    if not raw.isdecimal() or not lo <= int(raw) <= hi:
        raise ValueError(f"KNOWLEDGE_SYNC_EVENT_RETENTION_DAYS must be a whole number of days from {lo} to {hi}")
    return int(raw) * 86400.0


class SyncEngine:
    def __init__(self, store: DocStore, router: GroundRouter, outbox: Outbox, *, interval_s: float = INTERVAL_S, clock=time.time,
                 sender: Sender | None = None, include_bank: bool = False, inline_budget_s: float = INLINE_BUDGET_S,
                 event_retention_s: float = EVENT_RETENTION_DAYS * 86400.0):
        self.store, self.router, self.outbox, self.interval_s, self.clock = store, router, outbox, interval_s, clock
        self.event_retention_s = event_retention_s
        self.sender, self.include_bank, self.inline_budget_s = sender or Sender(outbox, clock), include_bank, inline_budget_s
        self._locks = {name: threading.Lock() for name in router.providers}   # a provider's writes go one at a time: a withdraw never overtakes
        self._pool = concurrent.futures.ThreadPoolExecutor(max_workers=4, thread_name_prefix="doc-sync")   # inline attempts run here, so a slow provider is waited on only for the budget
        self.epoch = 0   # one more for each commit noted; changed only under store.lock
        self._touched: dict[str, int] = {}   # doc id -> the epoch of its last commit
        self.reconciler: dict[str, str] = {}   # provider -> ok, incomplete or unreachable: what its last full pass could do
        self.withdrawn: frozenset[str] = frozenset()
        self._hashes: dict[tuple[str, str], RemoteDoc] = {}   # (provider, id) -> the detail asked for a record hash, good for the revision it was read at: not asked again each pass
        self._refused: set[tuple] = set()   # the supersede refusals already logged: once per link and change, not per tick
        self._loop: asyncio.AbstractEventLoop | None = None
        self._wake: asyncio.Event | None = None

    @classmethod
    def open(cls, store: DocStore, router: GroundRouter) -> SyncEngine:
        """The engine of a running service: its outbox is a file beside the store's folders, in the same volume."""
        outbox = Outbox(store.approved.parent / "sync" / "ingest.db")
        outbox.prune(set(router.providers))
        return cls(store, router, outbox, event_retention_s=event_retention_s())

    def writers(self) -> list[RemoteProvider]:
        return [p for p in self.router.providers.values() if p.ingest is not None]

    def chain(self, want: Want) -> list[RemoteProvider]:
        """Every provider of every route the document belongs to, default route last: so the default's provider holds the whole corpus."""
        names = dict.fromkeys(n for r in self.router.routes_for_document(want.scope, want.tags) for n in (r.primary, *r.fallback))
        return [self.router.providers[n] for n in names]

    def _read(self) -> tuple[int, dict[str, Want]]:
        """The folders as one consistent read, with the epoch they were read at. The withdrawn ids a search must never return are assigned inside
        the lock: whoever reads later assigns later, so an older snapshot can never overwrite a newer one."""
        with self.store.lock:
            wants = desired_state(self.store, include_bank=self.include_bank)
            self.withdrawn = frozenset(i for i, w in wants.items() if w.op == "delete" and not w.superseded_by)
            return self.epoch, wants

    def snapshot(self) -> dict[str, Want]:
        return self._read()[1]

    def withdrawn_ids(self) -> frozenset[str]:
        return self.withdrawn

    def _stale(self, doc_id: str, epoch: int) -> bool:
        """A commit touched this document after the snapshot: the snapshot's want may be an older one."""
        return self._touched.get(doc_id, 0) > epoch

    def _note(self, p: RemoteProvider, want: Want, epoch: int) -> bool:
        """The pending row for a snapshot's want, unless a commit has replaced the want since. Under the document lock, like the commit's own note."""
        with self.store.lock:
            if self._stale(want.id, epoch):
                return False
            self.outbox.note(want.id, p.name, want.op, want.fingerprint)
            return True

    def primaries(self, want: Want) -> set[str]:
        """The names of the primaries of the routes the document belongs to: the providers whose read-only state keeps it from being synced."""
        return {r.primary for r in self.router.routes_for_document(want.scope, want.tags)}

    def _mass_unroute(self, p: RemoteProvider, pl: Plan, held: int) -> bool:
        """Whether a full pass would unroute so much that a wrong route table is likelier than a meant change. Refused loudly: nothing is deleted."""
        n = sum(1 for a in pl.actions if a.op == "unroute")
        if n < MASS_UNROUTE_MIN or n <= MASS_UNROUTE_FRACTION * held or os.environ.get(ALLOW_MASS_UNROUTE) == "1":
            return False
        log.error("document.sync provider=%s result=mass_unroute_refused unroutes=%d held=%d: nothing deleted; check the routes, or set %s=1 to allow it", p.name, n, held, ALLOW_MASS_UNROUTE)
        return True

    def unreviewed_withdrawals(self, want: Want, remote: dict) -> list[str]:
        """The ids this put, or this delete, would withdraw because of a front-matter link, that the provider does not hold withdrawn yet. A tombstone is
        final, so a run sends such an action only when ALLOW_SUPERSEDE is 1: the dry run listed the ids, and the person running it has looked."""
        if want.op == "put" and want.doc.keep_superseded:
            return []   # kept, not tombstoned: a retain can be undone, so no person has to allow it
        ids = want.front if want.op == "put" else ((want.id,) if want.by_link else ())
        return [] if os.environ.get(ALLOW_SUPERSEDE) == "1" else [i for i in ids if not (i in remote and remote[i].state == "withdrawn")]

    def _reconcile(self, p: RemoteProvider, wants: dict[str, Want], remote: dict, epoch: int, full: bool = False) -> Plan:
        mine = {i for i, w in wants.items() if p in self.chain(w)}
        remote = self._with_record_hashes(p, wants, remote)
        pl = plan(wants, mine, remote, p.retains(), self.outbox.modes(p.name), self.outbox.sent(p.name))
        for id, keep in pl.decided.items():   # keep or erase is decided once for an edition and a provider, and kept: a capabilities change later never changes it (E20)
            self.outbox.set_mode(id, p.name, keep)
        wants = pl.wants   # this provider's own records: the supersedes cut to what it holds
        if full and self._mass_unroute(p, pl, len(remote)):
            pl.actions = [a for a in pl.actions if a.op != "unroute"]   # withdrawals and puts still go
        now = self.clock()
        for id, held in pl.synced.items():
            row = self.outbox.get(id, p.name)
            if not (row and row.state == SYNCED and row.current(wants[id].op, wants[id].fingerprint)) and self._note(p, wants[id], epoch):
                self.outbox.synced(id, p.name, wants[id].op, wants[id].fingerprint, held.index_version, held.withdrawn_index_version or "")
        stored = self.outbox.sent(p.name)
        for id in pl.keeping & pl.synced.keys():   # in step with no stored list (an outbox that predates it): the list its record holds is stored, so it survives the old editions going
            if id not in stored and wants[id].doc.supersedes:
                self.outbox.set_sent(id, p.name, wants[id].doc.supersedes)
        for id in pl.not_held:   # nothing to withdraw there: synced, so the status reads "not held here", never pending
            row = self.outbox.get(id, p.name)
            if not (row and row.state == SYNCED and row.current(wants[id].op, wants[id].fingerprint)) and self._note(p, wants[id], epoch):
                self.outbox.synced(id, p.name, wants[id].op, wants[id].fingerprint, "")
        for id, code in pl.conflicts.items():   # the log line below is once per change: the row is current after the first pass
            row = self.outbox.get(id, p.name)
            if not (row and row.state == CONFLICT and row.current(wants[id].op, wants[id].fingerprint)) and self._note(p, wants[id], epoch):
                self.outbox.failed(id, p.name, wants[id].op, wants[id].fingerprint, code, now if code == "supersede_unconfirmed" else now + RETRY_DOCUMENT_S, conflict=True)   # unconfirmed: due when its edition is confirmed, as a refusal is when the allow comes
                log.error("document.sync provider=%s id=%s result=conflict code=%s: a person decides", p.name, id, code)
        for id in pl.waiting:
            if self._note(p, wants[id], epoch) and wants[id].op == "put":
                self.sender.wait(p, wants[id])   # an async provider's record: looked at again, and given up on after PENDING_MAX_S
        for id in pl.predecessor:   # its history is not indexed yet: not an async failure of the new edition, but not for ever either
            if self._note(p, wants[id], epoch):
                self._wait_for_predecessor(p, wants[id], now)
        for a in pl.actions:
            want = wants[a.id]
            if self._stale(a.id, epoch):
                continue   # a commit changed this document since the snapshot: the next pass plans it again
            if a.op != "unroute" and (ids := self.unreviewed_withdrawals(want, remote)) and self._note(p, want, epoch):
                self.outbox.failed(a.id, p.name, want.op, want.fingerprint, REFUSED, now)   # failed, so a stale synced row never hides it; due at once when the allow comes
                if (key := (p.name, a.id, want.fingerprint, tuple(ids))) not in self._refused:
                    self._refused.add(key)
                    log.error("document.sync provider=%s id=%s result=supersede_refused ids=%s: this edition is not sent; check the front-matter links, or set %s=1", p.name, a.id, ",".join(ids), ALLOW_SUPERSEDE)
                continue
            if a.op != "unroute":
                if not self._note(p, want, epoch):
                    continue
                row = self.outbox.get(a.id, p.name)
                if row and row.next_at > now:
                    continue   # backing off
            if a.plain:   # step one of a retain edition: its record is not in step yet, so the row stays pending until the next pass sends the history
                state = self.sender.send(p, replace(want, doc=replace(want.doc, supersedes=(), keep_superseded=False)), a)
                if state == "synced":
                    self.outbox.retry(a.id, p.name, want.op, want.fingerprint, "retain_pending", now)
            else:
                self.sender.send(p, want, a)
        return pl

    def _with_record_hashes(self, p: RemoteProvider, wants: dict[str, Want], remote: dict) -> dict:
        """A provider that leaves the record hash out of its list is asked for it once for each retain edition and revision: its history is part of that hash (v0.4 I2)."""
        if not p.retains():
            return remote
        out = dict(remote)
        for key in [k for k in self._hashes if k[0] == p.name and k[1] not in remote]:
            del self._hashes[key]
        for id, held in remote.items():
            if held.record_sha256 is None and held.state == "indexed" and (w := wants.get(id)) and w.op == "put" and w.doc.supersedes:
                if (got := self._hashes.get((p.name, id))) and got.revision == held.revision:
                    out[id] = replace(held, record_sha256=got.record_sha256)
                    continue
                try:
                    out[id] = self._hashes[p.name, id] = p.ingest.get(id) or held
                except IngestError:
                    pass   # the next pass asks again: the edition stays unconfirmed meanwhile
        return out

    def _wait_for_predecessor(self, p: RemoteProvider, want: Want, now: float) -> None:
        """A retain edition waits for its old editions to be indexed (E4). One that never are is a conflict for a person after PENDING_MAX_S, not a silent wait."""
        if self.outbox.gave_up(want.id, p.name, "put", want.fingerprint):
            return   # given up on: the conflict stays until the old edition's state changes and the plan sends the PUT, so the console never flips back to pending
        self.outbox.retry(want.id, p.name, "put", want.fingerprint, WAITING_CODE, now)
        row = self.outbox.get(want.id, p.name)
        if row and row.since and now - row.since > PENDING_MAX_S:
            self.outbox.failed(want.id, p.name, "put", want.fingerprint, WAITING_TIMEOUT_CODE, now, conflict=True)   # due at once: the PUT goes the pass the old edition is indexed
            log.error("document.sync provider=%s id=%s result=conflict code=%s: an old edition is not indexed there; a person decides", p.name, want.id, WAITING_TIMEOUT_CODE)

    def _passes(self, p: RemoteProvider, wants: dict[str, Want], epoch: int, fetch, full: bool = False) -> Plan:
        """Fetch what the provider holds, reconcile, and once more when sending something let a waiting old edition go (its edition's PUT withdrew it)."""
        for _ in range(2):
            pl = self._reconcile(p, wants, fetch(), epoch, full)
            if not (pl.waiting and pl.actions):
                break
        return pl

    def _pages(self, p: RemoteProvider) -> int:
        """How many list pages a pass reads: enough for the provider's declared max_documents, never fewer than MIN_LIST_PAGES."""
        limits = p.caps.get("limits")
        top = limits.get("max_documents") if isinstance(limits, dict) else None
        return max(MIN_LIST_PAGES, ceil(top / LIST_PAGE_ASSUMED) + 2) if type(top) is int and top > 0 else MIN_LIST_PAGES

    def tick_provider(self, p: RemoteProvider) -> None:
        """One full pass over one provider: list, diff, repair. Never raises for a provider's answer."""
        if p.takes_documents() is not True or not p.write_breaker.allow():
            return
        with self._locks[p.name]:
            epoch, wants = self._read()   # inside the provider's lock: a pass never works from a snapshot older than the one before it
            try:
                pl = self._passes(p, wants, epoch, lambda: {d.id: d for d in p.ingest.list_documents(max_pages=self._pages(p))}, full=True)
            except IngestError as e:
                self.sender.fault(p, e)
                self.reconciler[p.name] = "incomplete" if e.code == "too_many_pages" else "unreachable"
                (log.error if e.code == "too_many_pages" else log.warning)("document.sync provider=%s list failed code=%s reconciler=%s", p.name, e.code, self.reconciler[p.name])
                return
        self.reconciler[p.name] = "ok"
        if pl.unknown or pl.conflicts:
            log.info("document.sync provider=%s drift unknown_ids=%d conflicts=%d", p.name, pl.unknown, len(pl.conflicts))

    def _related(self, ids: Iterable[str], wants: dict[str, Want]) -> dict[str, Want]:
        related: dict[str, Want] = {}
        for id in ids:
            if want := wants.get(id):
                related |= {i: wants[i] for i in {id, want.superseded_by, *(want.doc.supersedes if want.doc else ())} if i in wants}
        return related

    def note(self, ids: Iterable[str]) -> None:
        """After a local approve or withdraw committed, under the document lock: the pending rows, durably. No provider I/O. Never raises."""
        try:
            with self.store.lock:
                _, wants = self._read()
                self.epoch += 1
                related = self._related(ids, wants)
                for id in related:
                    self._touched[id] = self.epoch
                for w in related.values():
                    for p in self.chain(w):
                        if p.takes_documents() is not False:
                            self.outbox.note(w.id, p.name, w.op, w.fingerprint)
        except Exception as e:   # the approval has committed: a bug here is repaired by the next tick, never an error to the caller
            log.error("document.sync note failed type=%s", type(e).__name__)
        self.kick()

    def attempt(self, ids: Iterable[str]) -> None:
        """After the document lock is released: one try at each provider, for at most inline_budget_s. A slow provider is left to the worker that
        holds it: the caller answers with the sync pending, and the row is sent by that worker or the next tick. Never raises."""
        future = self._pool.submit(self._attempt, tuple(ids))
        try:
            future.result(timeout=self.inline_budget_s)
        except concurrent.futures.TimeoutError:
            log.info("document.sync inline attempt over %.1f s: left pending for the worker", self.inline_budget_s)

    def _attempt(self, ids: tuple[str, ...]) -> None:
        try:
            _, wants = self._read()
            related = self._related(ids, wants)
            for p in {p.name: p for w in related.values() for p in self.chain(w) if p.ingest is not None}.values():
                self._inline(p, ids)
        except Exception as e:
            log.error("document.sync inline attempt failed type=%s", type(e).__name__)

    def _inline(self, p: RemoteProvider, ids: tuple[str, ...]) -> None:
        if p.takes_documents() is not True or not p.write_breaker.allow() or not self._locks[p.name].acquire(timeout=INLINE_WAIT_S):
            return
        try:
            epoch, wants = self._read()
            related = self._related(ids, wants)
            self._passes(p, related, epoch, lambda: {id: held for id in related if (held := p.ingest.get(id))})
        except IngestError as e:   # one bounded failure, then the timer takes over
            self.sender.fault(p, e)
        finally:
            self._locks[p.name].release()

    def status(self) -> dict[str, DocSync]:
        """Per document, from the folders and the outbox. Never touches a provider or its lock."""
        wants = self.snapshot()
        rows = {(r.doc_id, r.provider): r for r in self.outbox.rows()}
        return {id: doc_sync(w, self.chain(w), rows, self.primaries(w)) for id, w in wants.items()}

    def reconciler_status(self) -> dict[str, str]:
        """provider -> ok, incomplete (its list outgrew the page cap: drift is not repaired), unreachable or starting."""
        return {p.name: self.reconciler.get(p.name, "starting") for p in self.writers()}

    def close(self) -> None:
        self._pool.shutdown(wait=False, cancel_futures=True)

    def housekeeping(self) -> None:
        """Forget sync events the console has acknowledged and that are past the retention. A failure is logged by type: it must never stop the reconciler."""
        try:
            if n := self.outbox.prune_events(self.event_retention_s):
                log.info("document.sync events pruned count=%d", n)
        except Exception as e:  # noqa: BLE001 - a locked or full outbox file is retried on the next pass
            log.error("document.sync event pruning failed type=%s", type(e).__name__)

    def kick(self) -> None:
        if self._loop and self._wake:
            self._loop.call_soon_threadsafe(self._wake.set)

    async def run(self) -> None:
        """Start and then on a timer; also woken by kick(). A failed pass is logged by type and the loop goes on."""
        self._loop, self._wake = asyncio.get_running_loop(), asyncio.Event()
        while True:
            await asyncio.to_thread(self.housekeeping)
            for p in self.writers():
                try:
                    if p.caps_due():
                        await p.refresh_caps()
                    await asyncio.to_thread(self.tick_provider, p)
                except Exception as e:
                    log.error("document.sync pass failed provider=%s type=%s", p.name, type(e).__name__)
            try:
                await asyncio.wait_for(self._wake.wait(), self.interval_s)
            except TimeoutError:
                pass
            self._wake.clear()
