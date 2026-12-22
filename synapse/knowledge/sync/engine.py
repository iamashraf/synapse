"""The sync engine: keeps every provider that takes documents in step with the store (contract v0.3 I8, level-triggered).

committed() runs once a local approve or withdraw has committed, under the document lock: it notes the want in the outbox (durable) and makes
one short attempt. tick() runs at start and on a timer: it lists each provider's documents, diffs them against the folders (plan.py) and
repairs drift. A provider that is down never undoes an approval: the document stays pending and the next tick sends it."""
import asyncio
import logging
import threading
import time
from collections.abc import Iterable

from synapse.knowledge.docstore import DocStore
from synapse.knowledge.ground.ingest_client import IngestError
from synapse.knowledge.ground.router import GroundRouter, RemoteProvider
from synapse.knowledge.sync.desired import Want, desired_state
from synapse.knowledge.sync.outbox import CONFLICT, SYNCED, Outbox
from synapse.knowledge.sync.plan import Plan, plan
from synapse.knowledge.sync.send import RETRY_DOCUMENT_S, Sender
from synapse.knowledge.sync.status import DocSync, doc_sync

log = logging.getLogger("synapse.knowledge.sync")
INTERVAL_S = 30.0   # how long a drift can last before the timer repairs it; a commit makes a pass at once
INLINE_WAIT_S = 2.0   # how long an approve waits for a provider's lock before it leaves the document pending for the timer


class SyncEngine:
    def __init__(self, store: DocStore, router: GroundRouter, outbox: Outbox, *, interval_s: float = INTERVAL_S, clock=time.time,
                 sender: Sender | None = None, include_bank: bool = False):
        self.store, self.router, self.outbox, self.interval_s, self.clock = store, router, outbox, interval_s, clock
        self.sender, self.include_bank = sender or Sender(outbox, clock), include_bank
        self._locks = {name: threading.Lock() for name in router.providers}   # a provider's writes go one at a time: a withdraw never overtakes
        self.withdrawn: frozenset[str] = frozenset()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._wake: asyncio.Event | None = None

    @classmethod
    def open(cls, store: DocStore, router: GroundRouter) -> "SyncEngine":
        """The engine of a running service: its outbox is a file beside the store's folders, in the same volume."""
        return cls(store, router, Outbox(store.approved.parent / "sync" / "ingest.db"))

    def writers(self) -> list[RemoteProvider]:
        return [p for p in self.router.providers.values() if p.ingest is not None]

    def chain(self, want: Want) -> list[RemoteProvider]:
        route = self.router.route_for(want.scope, set(want.tags))
        return [self.router.providers[n] for n in (route.primary, *route.fallback)]

    def snapshot(self) -> dict[str, Want]:
        """The folders as one consistent read; the withdrawn ids a search must never return are refreshed with it."""
        with self.store.lock:
            wants = desired_state(self.store, include_bank=self.include_bank)
        self.withdrawn = frozenset(i for i, w in wants.items() if w.op == "delete")
        return wants

    def withdrawn_ids(self) -> frozenset[str]:
        return self.withdrawn

    def _reconcile(self, p: RemoteProvider, wants: dict[str, Want], remote: dict) -> Plan:
        mine = {i for i, w in wants.items() if p in self.chain(w)}
        pl = plan(wants, mine, remote)
        now = self.clock()
        for id, held in pl.synced.items():
            row = self.outbox.get(id, p.name)
            if not (row and row.state == SYNCED and row.current(wants[id].op, wants[id].fingerprint)):
                self.outbox.synced(id, p.name, wants[id].op, wants[id].fingerprint, held.index_version, held.withdrawn_index_version or "")
        for id, code in pl.conflicts.items():
            row = self.outbox.get(id, p.name)
            if not (row and row.state == CONFLICT and row.current(wants[id].op, wants[id].fingerprint)):
                self.outbox.note(id, p.name, wants[id].op, wants[id].fingerprint)
                self.outbox.failed(id, p.name, wants[id].op, wants[id].fingerprint, code, now + RETRY_DOCUMENT_S, conflict=True)
                log.error("document.sync provider=%s id=%s result=conflict code=%s: the provider holds a tombstone under an approved id", p.name, id, code)
        for id in pl.waiting:
            self.outbox.note(id, p.name, wants[id].op, wants[id].fingerprint)
        for a in pl.actions:
            want = wants[a.id]
            if a.op != "unroute":
                self.outbox.note(a.id, p.name, want.op, want.fingerprint)
                row = self.outbox.get(a.id, p.name)
                if row and row.next_at > now:
                    continue   # backing off
            self.sender.send(p, want, a)
        return pl

    def _passes(self, p: RemoteProvider, wants: dict[str, Want], fetch) -> Plan:
        """Fetch what the provider holds, reconcile, and once more when sending something let a waiting old edition go (its edition's PUT withdrew it)."""
        for _ in range(2):
            pl = self._reconcile(p, wants, fetch())
            if not (pl.waiting and pl.actions):
                break
        return pl

    def tick_provider(self, p: RemoteProvider) -> None:
        """One full pass over one provider: list, diff, repair. Never raises for a provider's answer."""
        if p.takes_documents() is not True or not p.write_breaker.allow():
            return
        wants = self.snapshot()
        with self._locks[p.name]:
            try:
                pl = self._passes(p, wants, lambda: {d.id: d for d in p.ingest.list_documents()})
            except IngestError as e:
                self.sender.fault(p, e)
                log.warning("document.sync provider=%s list failed code=%s", p.name, e.code)
                return
        if pl.unknown or pl.conflicts:
            log.info("document.sync provider=%s drift unknown_ids=%d conflicts=%d", p.name, pl.unknown, len(pl.conflicts))

    def committed(self, ids: Iterable[str]) -> None:
        """After a local approve or withdraw committed, under the document lock: note it, then one short attempt per provider. Never raises."""
        try:
            wants = self.snapshot()
            related: dict[str, Want] = {}
            for id in ids:
                if want := wants.get(id):
                    related |= {i: wants[i] for i in {id, want.superseded_by, *(want.doc.supersedes if want.doc else ())} if i in wants}
            providers = {p.name: p for w in related.values() for p in self.chain(w) if p.ingest is not None}.values()
            for w in related.values():
                for p in self.chain(w):
                    if p.takes_documents() is not False:
                        self.outbox.note(w.id, p.name, w.op, w.fingerprint)
            for p in providers:
                self._inline(p, related)
        except Exception as e:   # the approval has committed: a bug here is repaired by the next tick, never an error to the caller
            log.error("document.sync note failed type=%s", type(e).__name__)
        self.kick()

    def _inline(self, p: RemoteProvider, related: dict[str, Want]) -> None:
        if p.takes_documents() is not True or not p.write_breaker.allow() or not self._locks[p.name].acquire(timeout=INLINE_WAIT_S):
            return
        try:
            self._passes(p, related, lambda: {id: held for id in related if (held := p.ingest.get(id))})
        except IngestError as e:   # one bounded failure, then the timer takes over
            self.sender.fault(p, e)
        finally:
            self._locks[p.name].release()

    def status(self) -> dict[str, DocSync]:
        wants = self.snapshot()
        rows = {(r.doc_id, r.provider): r for r in self.outbox.rows()}
        return {id: doc_sync(w, self.chain(w), rows) for id, w in wants.items()}

    def kick(self) -> None:
        if self._loop and self._wake:
            self._loop.call_soon_threadsafe(self._wake.set)

    async def run(self) -> None:
        """Start and then on a timer; also woken by kick(). A failed pass is logged by type and the loop goes on."""
        self._loop, self._wake = asyncio.get_running_loop(), asyncio.Event()
        while True:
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
