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
from math import ceil

from synapse.knowledge.docstore import DocStore
from synapse.knowledge.ground.ingest_client import IngestError
from synapse.knowledge.ground.ingest_wire import RemoteDoc
from synapse.knowledge.ground.router import GroundRouter, RemoteProvider
from synapse.knowledge.sync.desired import Want, desired_state
from synapse.knowledge.sync.outbox import (
    Outbox,
)
from synapse.knowledge.sync.plan import Plan
from synapse.knowledge.sync.reconcile import ReconcilePass
from synapse.knowledge.sync.send import Sender
from synapse.knowledge.sync.status import DocSync, doc_sync

log = logging.getLogger("synapse.knowledge.sync")
INTERVAL_S = 30.0   # how long a drift can last before the timer repairs it; a commit makes a pass at once
INLINE_WAIT_S = 2.0   # how long an approve waits for a provider's lock before it leaves the document pending for the timer
INLINE_BUDGET_S = 3.0   # how long an approve waits for all its inline attempts: past this it answers pending and a worker finishes
LIST_PAGE_ASSUMED = 50   # a provider's list page is at least this big when its declared max_documents sets the page cap
MIN_LIST_PAGES = 100
EVENT_RETENTION_DAYS = 30   # how long an acknowledged sync event is kept; the console has its own audit row by then
EVENT_RETENTION_BOUNDS = (1, 3650)


def event_retention_s(env=os.environ) -> float:
    """KNOWLEDGE_SYNC_EVENT_RETENTION_DAYS in seconds. A value that is not a whole number of days inside the bounds stops start-up."""
    raw = env.get("KNOWLEDGE_SYNC_EVENT_RETENTION_DAYS", str(EVENT_RETENTION_DAYS))
    lo, hi = EVENT_RETENTION_BOUNDS
    if not raw.isdecimal() or not lo <= int(raw) <= hi:
        raise ValueError(f"KNOWLEDGE_SYNC_EVENT_RETENTION_DAYS must be a whole number of days from {lo} to {hi}")
    return int(raw) * 86400.0


class SyncEngine(ReconcilePass):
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
        return [p for p in self.router.providers.values() if p.ingest is not None and p.store == p.name]

    def chain(self, want: Want) -> list[RemoteProvider]:
        """The store of every provider of every route the document belongs to, default route last: so the default's provider holds the whole corpus.
        Two entries on one store are that store once: it is written once, and a pass over it keeps what either entry serves."""
        names = dict.fromkeys(self.router.providers[n].store for r in self.router.routes_for_document(want.scope, want.tags) for n in (r.primary, *r.fallback))
        return [self.router.providers[n] for n in names]

    def _read(self) -> tuple[int, dict[str, Want]]:
        """The folders as one consistent read, with the epoch they were read at. The withdrawn ids a search must never return are assigned inside
        the lock: whoever reads later assigns later, so an older snapshot can never overwrite a newer one."""
        with self.store.lock:
            wants = desired_state(self.store, include_bank=self.include_bank)
            self.withdrawn = frozenset(i for i, w in wants.items() if w.op == "delete" and (not w.superseded_by or self.store.is_purged(i)))   # a replaced edition is kept for a past answer, unless it was purged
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
        return {self.router.providers[r.primary].store for r in self.router.routes_for_document(want.scope, want.tags)}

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
