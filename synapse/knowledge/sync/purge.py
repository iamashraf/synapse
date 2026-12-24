"""Purge: destroy a withdrawn document at every provider that can, and prove it (contract rev 8 proposal).

request() runs in a console action: it reads each provider's record hash, writes the ledger rows (durable), hollows the local file and answers the caller. It
never waits for a provider to finish. tick() runs on a timer and after a request: it finishes any host copy a crash left, then the worker (purge_run) sends and
proves the purges. A provider that cannot be read at the request gets its row anyway, to be read at the first pass: one provider down holds nobody else. A provider
without `supports.purge`, or without a purge client, is a manual step and never sent anything. One lock keeps two passes from running together."""
import asyncio
import concurrent.futures
import logging
import threading
import time

from synapse.knowledge.answerlog import AnswerLog
from synapse.knowledge.docstore import DocRefused, DocStore
from synapse.knowledge.ground.ingest_client import IngestError
from synapse.knowledge.ground.ingest_wire import RemoteDoc
from synapse.knowledge.ground.purge_client import PurgeClient
from synapse.knowledge.ground.purge_wire import REASONS, Receipt
from synapse.knowledge.ground.router import RemoteProvider
from synapse.knowledge.sync.engine import SyncEngine
from synapse.knowledge.sync.outbox import CONFLICT, SYNCED
from synapse.knowledge.sync.purge_ledger import (
    COMPLETE,
    DOC_PURGED,
    HOST,
    MANUAL,
    PENDING,
    VERIFIED,
    PurgeLedger,
    stamp,
)
from synapse.knowledge.sync.purge_local import (
    count_answers,
    hollow,
    scrub_answers,
    title_of,
)
from synapse.knowledge.sync.purge_run import (
    PurgeWorker,
    is_overdue,
    limit,
    live_again,
    read_sha,
    supports_purge,
)

log = logging.getLogger("synapse.knowledge.sync")
INTERVAL_S = 30.0
INLINE_BUDGET_S = 3.0


class PurgeRefused(Exception):
    """.code is a fixed word the route answers with."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


class PurgeEngine:
    def __init__(self, store: DocStore, sync: SyncEngine, clients: dict[str, PurgeClient], ledger: PurgeLedger, answers: AnswerLog | None = None, *,
                 clock=time.time, interval_s: float = INTERVAL_S, inline_budget_s: float = INLINE_BUDGET_S):
        self.store, self.sync, self.clients, self.ledger, self.answers = store, sync, clients, ledger, answers
        self.clock, self.interval_s, self.inline_budget_s = clock, interval_s, inline_budget_s
        self.worker = PurgeWorker(clients, ledger, sync.router, sync.sender.rng, clock)
        self._pool = concurrent.futures.ThreadPoolExecutor(max_workers=2, thread_name_prefix="doc-purge")
        self._tick_lock, self._closed = threading.Lock(), False
        self._loop: asyncio.AbstractEventLoop | None = None
        self._wake: asyncio.Event | None = None

    @classmethod
    def open(cls, store: DocStore, sync: SyncEngine, clients: dict[str, PurgeClient], answers: AnswerLog | None = None) -> PurgeEngine:
        engine = cls(store, sync, clients, PurgeLedger(store.approved.parent / "sync" / "purge.db"), answers)
        engine.finish_host()   # a crash between the ledger write and the host copies is finished now, with or without a provider to send to
        return engine

    def _split(self, want) -> tuple[list[RemoteProvider], list[str], list[str]]:
        """The providers of the document's routes: where a purge goes, the manual steps (no purge client, or capabilities loaded without purge), and those whose capabilities are not loaded yet."""
        targets, manual, unknown = [], [], []
        for p in self.sync.chain(want):
            if p.name not in self.clients:
                manual.append(p.name)
            elif p.caps is None:
                unknown.append(p.name)
            elif supports_purge(p):
                targets.append(p)
            else:
                manual.append(p.name)
        return targets, manual, unknown

    def _targets(self, doc_id: str) -> tuple[list[RemoteProvider], list[str], bool]:
        """The providers a purge goes to, the manual steps, and whether the document is a replaced edition. The document must be withdrawn here, and every provider must hold the
        withdrawal confirmed. A replaced edition is history a provider keeps (retain): its sync row may be a conflict (retained_orphaned, retained_unrouted), so only the provider's own record decides."""
        try:
            status = self.store.get(doc_id)
        except DocRefused:
            raise PurgeRefused("not_found") from None
        if status["status"] != "withdrawn":
            raise PurgeRefused("current" if status["status"] == "approved" else "not_withdrawn")
        want = self.sync.snapshot().get(doc_id)
        if want is None or want.op != "delete":
            raise PurgeRefused("not_withdrawn")
        targets, manual, unknown = self._split(want)
        if unknown:
            raise PurgeRefused("provider_unreachable")   # whether it can purge is not known yet: not a manual step, and nothing is sent
        for p in targets:
            row = self.sync.outbox.get(doc_id, p.name)
            if not want.superseded_by and not (row and row.state == SYNCED and row.op == "delete"):
                raise PurgeRefused("withdraw_pending")
        return targets, manual, bool(want.superseded_by)

    def _read(self, p: RemoteProvider, doc_id: str, replaced: bool) -> tuple[str, str, str]:
        """(the record hash to send, the row's first state, an audit note) for one target. The provider must hold it withdrawn, or kept as a replaced edition (indexed, linked to its
        successor). A replaced edition the provider still serves as current, with no link, is refused as supersede_pending: the edition's own PUT has not landed there yet,
        or as sync_conflict when that PUT is a conflict, which waiting does not clear."""
        try:
            held = self.clients[p.name].state(doc_id)
        except IngestError:
            raise PurgeRefused("provider_unreachable") from None
        if isinstance(held, Receipt):
            return "", COMPLETE if held.complete else VERIFIED, ""
        if live_again(held):
            if replaced and held.state == "indexed":
                row = self.sync.outbox.get(doc_id, p.name)
                raise PurgeRefused("sync_conflict" if row and row.state == CONFLICT else "supersede_pending")
            raise PurgeRefused("not_withdrawn_remote")
        try:
            sha, note = read_sha(held)   # a provider that never saw the id still takes a tombstone, so a late PUT cannot land
        except IngestError as e:
            raise PurgeRefused(e.code) from None   # no_record_hash: a kept edition that shows no hash
        return sha, PENDING, note

    def dry_run(self, doc_id: str, reason: str) -> dict:
        """What a purge would remove, per provider and at the host. Changes nothing anywhere."""
        if reason not in REASONS:
            raise PurgeRefused("invalid")
        if self.ledger.purged(doc_id):
            raise PurgeRefused("already_purged")
        targets, manual, replaced = self._targets(doc_id)
        out = []
        for p in targets:
            entry = {"provider": p.name, "state": PENDING, "purge_complete_days": limit(p, "purge_complete_days")}
            try:
                sha, state, _ = self._read(p, doc_id, replaced)
                entry["state"] = state
                if state == PENDING:
                    dry = self.clients[p.name].purge(doc_id, purge_request_id=f"dry-{int(self.clock() * 1000):x}", expected_record_sha256=sha, reason=reason, dry_run=True,
                                                     audit_id="dry-run", approved_by="dry-run").dry
                    entry |= {"artifacts": [{"store": s, "count": n} for s, n in dry.artifacts], "editions": list(dry.editions),
                              "caches": [{"store": s, "count": n} for s, n in dry.caches], "backup_retention_days": dry.backup_retention_days}
            except (IngestError, PurgeRefused) as e:
                if isinstance(e, PurgeRefused) and e.code != "provider_unreachable":
                    raise
                entry["error"] = e.code if isinstance(e, IngestError) else "provider_unreachable"
            out.append(entry)
        return {"id": doc_id, "ready": all("error" not in e for e in out), "providers": out, "manual": manual,
                "host": {"files": 1, "answers": count_answers(self.answers, doc_id, title_of(self.store, doc_id)), "scrubbed_answers": reason == "erasure"}}

    def request(self, doc_id: str, request_id: str, reason: str, approved_by: str, audit_id: str) -> dict:
        """The real purge. The same request again changes nothing and returns the same status; the same id with another body is refused."""
        if reason not in REASONS:
            raise PurgeRefused("invalid")
        known = self.ledger.rows(request_id=request_id)
        replayed = bool(known)
        if known:
            host = next(r for r in known if r.provider == HOST)
            if (host.doc_id, host.reason, host.approved_by, host.audit_id) != (doc_id, reason, approved_by, audit_id):
                raise PurgeRefused("request_id_used")
        else:
            if self.ledger.purged(doc_id):
                raise PurgeRefused("already_purged")
            targets, manual, replaced = self._targets(doc_id)
            rows = {name: ("", MANUAL, "manual") for name in manual}
            for p in targets:
                try:
                    rows[p.name] = self._read(p, doc_id, replaced)
                except PurgeRefused as e:
                    if e.code != "provider_unreachable":
                        raise
                    rows[p.name] = ("", PENDING, "unread")   # read at the first pass: one provider down holds nobody else
            if self.ledger.add(doc_id, request_id, reason, approved_by, audit_id, rows) == DOC_PURGED:
                raise PurgeRefused("already_purged")   # another request for this document won the race
        self.finish_host(doc_id)
        self.kick()
        self.attempt()
        return self.status(doc_id) | {"replayed": replayed}

    def finish_host(self, doc_id: str | None = None) -> None:
        """The host's own copies of every purge whose HOST row is not complete: scrub the answers of an erasure, hollow the file, then mark the row. The scrub goes first,
        because it matches an old answer by the title the hollow destroys. Every step can be repeated. Then the sync engine's withdrawn set is read again, since it
        holds a purged replaced edition."""
        worked = False
        for row in self.ledger.rows(provider=HOST):
            if row.state == COMPLETE or doc_id not in (None, row.doc_id):
                continue
            worked = True
            try:
                if row.reason == "erasure":
                    scrub_answers(self.answers, row.doc_id, title_of(self.store, row.doc_id))
                with self.store.lock:
                    hollow(self.store, row.doc_id)
                self.ledger.host_done(row)
            except Exception as e:  # noqa: BLE001 - one document's copies must not stop another's
                log.error("document.purge host copies failed id=%s type=%s", row.doc_id, type(e).__name__)
        if worked:
            self.sync.snapshot()

    def status(self, doc_id: str) -> dict:
        """What the console shows: the request, and one entry per provider with its state, its stores and whether it is past its own window."""
        rows, now = self.ledger.rows(doc_id=doc_id), self.clock()
        host = next((r for r in rows if r.provider == HOST), None)
        providers = self.sync.router.providers
        return {"id": doc_id, "purged": host is not None, "purge_request_id": host.purge_request_id if host else None, "reason": host.reason if host else None,
                "requested_at": stamp(host.requested_at) if host else None,
                "providers": [{"provider": r.provider, "state": r.state, "code": r.code or None, "stores": r.stores, "backups_expire_on": r.backups_expire_on or None,
                               "overdue": is_overdue(r, providers.get(r.provider), now)} for r in rows if r.provider != HOST and r.state != MANUAL],
                "manual": [r.provider for r in rows if r.state == MANUAL]}

    def attempt(self) -> None:
        """One try at every provider with work, for at most inline_budget_s. A slow provider is left to the timer."""
        if self._closed:   # a request in flight at shutdown: the pool is shut, and the timer is gone too
            return
        future = self._pool.submit(self.tick)
        try:
            future.result(timeout=self.inline_budget_s)
        except concurrent.futures.TimeoutError:
            log.info("document.purge inline attempt over %.1f s: left to the timer", self.inline_budget_s)

    def tick(self) -> None:
        """One pass: the host copies a crash left, then every provider row that is due. A pass already running means this one is not needed."""
        if self._closed or not self._tick_lock.acquire(blocking=False):
            return
        try:
            if self._closed:   # close() took the lock between the check and here
                return
            self.finish_host()
            self.worker.tick()
        finally:
            self._tick_lock.release()

    def kick(self) -> None:
        if self._loop and self._wake:
            self._loop.call_soon_threadsafe(self._wake.set)

    async def run(self) -> None:
        self._loop, self._wake = asyncio.get_running_loop(), asyncio.Event()
        while True:
            try:
                await asyncio.to_thread(self.tick)
            except Exception as e:  # noqa: BLE001
                log.error("document.purge loop failed type=%s", type(e).__name__)
            try:
                await asyncio.wait_for(self._wake.wait(), self.interval_s)
            except TimeoutError:
                pass
            self._wake.clear()

    def close(self) -> None:
        """Stop, wait for the pass in flight (each call in it has its own time limit), then close the clients and the ledger."""
        self._closed = True
        self._pool.shutdown(wait=False, cancel_futures=True)
        with self._tick_lock:
            for client in self.clients.values():
                client.close()
            self.ledger.close()
